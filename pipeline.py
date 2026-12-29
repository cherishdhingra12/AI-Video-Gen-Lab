"""
pipeline.py — kickoff. One command: idea -> queued clips -> the runner takes over.

    python3 pipeline.py "a lantern drifting through a misty bamboo forest at night"

Agents 1 & 2 run locally (seconds) against the LLM gateways: script, then a shot
list of standalone per-clip prompts sharing one locked 'world'. Each clip becomes a
row in state.db. The runner (`python3 automation/runner.py`, started by hand when you
need a reel — there is no daemon) then drives
them across the frontier sites, learns from walls, resumes across reboots, and
stitches the finished clips into projects/<slug>/final.mp4.

Feed the WHOLE story in one prompt — agent 2 derives the world anchor + shot list
from the complete arc. Scene-by-scene breaks the shared-world continuity.
"""

import hashlib
import json
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "automation"))

import agents
import music
from state import State

_DIR = os.path.dirname(os.path.abspath(__file__))

# Vids primary, everything else as overflow (owner's call, 2026-10-08): one model means one look
# — the only way "complete character consistency" holds across scenes — plus native in-scene
# Hindi and the cheapest credit. Brain.pick floats this to the front and reroutes only when Vids
# is cooling or dry, so the multi-site waterfall still exists, used as a fallback.
PRIMARY_SITE = os.environ.get("PRIMARY_SITE", "googlevids")


def _slug(title: str) -> str:
    """The reel's folder name. Every shipped reel is titled in Hindi (WAVELENGTH.md audience
    rules), and Hindi is not in a-z0-9 — so a title-only slug stripped to "", fell back to
    "project", and would have put EVERY Hindi-titled reel in projects/project/, each one
    overwriting the last. The name is hashed when nothing ASCII survives, so two different
    Hindi titles can never collide."""
    s = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")
    if s:
        return s[:48]
    raw = (title or "project").encode("utf-8")
    return "reel-" + hashlib.sha1(raw).hexdigest()[:8]


def main(st=None):
    args = list(sys.argv[1:])
    ref_src = None
    from_plan = None
    target_site = PRIMARY_SITE
    if "--site" in args:
        i = args.index("--site")
        if i + 1 >= len(args):
            sys.exit("--site requires a site name (e.g. flow, googlevids)")
        target_site = args[i + 1]
        del args[i:i + 2]
    if "--from-plan" in args:
        i = args.index("--from-plan")
        if i + 1 >= len(args):
            sys.exit("--from-plan requires a project directory path")
        from_plan = args[i + 1]
        del args[i:i + 2]
    if "--ref" in args:
        i = args.index("--ref")
        if i + 1 >= len(args):
            sys.exit("--ref requires a video path or URL")
        ref_src = args[i + 1]
        del args[i:i + 2]
    idea = " ".join(args).strip()
    if not from_plan:
        idea = idea or input("Idea: ").strip()
        if not idea:
            sys.exit("need an idea")

    ref_brief = ""
    if ref_src and not from_plan:
        import reference
        print(f"reference — analyzing pacing of {ref_src}...")
        ref_info = reference.analyze(ref_src)
        ref_brief = reference.brief_text(ref_info)
        print(f"  found {ref_info['shot_count']} shots (~{ref_info['avg_shot_s']}s avg) across {ref_info['duration_s']}s")

    st = st or State()
    # The brain fires BEFORE anything is written: its learned craft rules are put in front of all
    # three agents (agents._brief), and re-seeding here means a lesson added to qc.LESSONS since
    # the last run reaches this one. This is the pre-generation trigger the owner asked for — the
    # brain used to be consulted only AFTER a reel shipped, so it could fail a reel but never
    # steer it.
    try:
        import qc as _qc
        _qc.seed(st)
        _n = len(st.film_lessons())
        print(f"brain — {_n} learned craft rule(s) primed into every agent")
    except Exception as e:  # noqa: BLE001 — no brain must never cost a reel
        print(f"brain preflight skipped ({str(e)[:100]})")

    if from_plan:
        pdir = os.path.abspath(from_plan)
        sp_json = os.path.join(pdir, "shotlist.json")
        sc_md = os.path.join(pdir, "script.md")
        if not os.path.exists(sp_json):
            st.close()
            raise SystemExit(f"--from-plan missing {sp_json}")
        shot = json.load(open(sp_json, encoding="utf-8"))
        script = open(sc_md, encoding="utf-8").read() if os.path.exists(sc_md) else ""
        slug = _slug(shot.get("slug") or os.path.basename(pdir.rstrip("/")))
        idea = idea or shot.get("title") or slug
        prompts = agents.clip_prompts(shot, target_site)
        print(f"orchestrator plan loaded: projects/{slug}/ ({len(prompts)} clip prompts compiled for {target_site})")
    else:
        gw_ok, gw_msg = agents.preflight_gateway()
        if not gw_ok:
            import crisis
            crisis.gateway_down(RuntimeError(gw_msg), subject=idea[:60], st=st)
            st.close()
            raise SystemExit(2)

        print("agent 1 — writing script...")
        try:
            script = agents.write_script(idea, ref_brief=ref_brief)
            print("agent 2 — building shot list...")
            shot = agents.build_shotlist(script)
        except RuntimeError as e:
            # Every route down is not a bad idea — it is the machine out of options, and re-running
            # the kickoff cannot fix it. Stop loudly, with the record a person needs, instead of
            # dying as a traceback that says nothing about what to bring back up.
            import crisis
            crisis.gateway_down(e, subject=idea[:60], st=st)
            st.close()
            raise SystemExit(2)
        # Shaped for the site this reel opens its bid on (Vids/Flow get a labelled brief, the rest the
        # plain paragraph). A failover moves the WHOLE reel to one site — one reel, one source — so
        # whichever site ends up rendering it gets the same words either way.
        prompts = agents.clip_prompts(shot, PRIMARY_SITE)

        # the model writes an ASCII slug (it can transliterate; _slug cannot) — fall back to the
        # title for an older plan that predates the field, and to a hash for a Hindi-only title.
        slug = _slug(shot.get("slug") or "") if (shot.get("slug") or "").strip() else ""
        if not slug or slug == "project":
            slug = _slug(shot.get("title"))
        pdir = os.path.join(_DIR, "projects", slug)
        os.makedirs(pdir, exist_ok=True)
        with open(os.path.join(pdir, "script.md"), "w") as f:
            f.write(f"# {shot.get('title')}\n\nIDEA: {idea}\n\n{script}")
        with open(os.path.join(pdir, "shotlist.json"), "w") as f:
            json.dump(shot, f, indent=2)
        # WHAT THE CRITIC SAID, kept beside the script it judged.
        try:
            with open(os.path.join(pdir, "script_critique.json"), "w") as f:
                json.dump(agents.LAST_CRITIQUE, f, indent=2, ensure_ascii=False)
        except Exception as e:  # noqa: BLE001 — the record must never cost the reel
            print(f"  ! could not write script_critique.json ({str(e)[:80]})")

    # THE PLAN LINT — the last gate before a credit is committed (owner fix, 2026-10-14). Until
    # now a plan that could not be filmed was found by watching the finished reel: four to six
    # generations, all of them paid for. The prompts linted here are the ones that would be
    # pasted into a site, so nothing is queued that has lost a guarantee — and the plan is on
    # disk first, so a refusal leaves the evidence in front of whoever re-runs it.
    plan = agents.validate_plan(shot, prompts)

    try:
        import script_enforcer
        enf = script_enforcer.check(script, idea, require_critic=False)
        with open(os.path.join(pdir, "script_enforcer.json"), "w", encoding="utf-8") as f:
            json.dump(enf, f, indent=2, ensure_ascii=False)
        for p in enf.get("problems", []):
            plan["warn"].append(f"script-enforcer: {p}")
        if enf.get("status") == "held":
            print(f"  ! script-enforcer: {len(enf['problems'])} rule violation(s) flagged")
    except Exception as e:  # noqa: BLE001
        print(f"  ! could not run script_enforcer ({str(e)[:80]})")
    # A script that arrived incomplete (the writer ran out of room and the one continuation call did
    # not close it) is a defect in the WRITING, not in the filmability — so it warns here, where the
    # plan's own warnings are read, rather than stopping a reel that can still be filmed. It used to
    # pass in silence: dadi-ki-bucket-list shipped a script cut off mid-table.
    miss = agents._script_complete(script)
    if miss:
        plan["warn"] += [f"the script is INCOMPLETE ({'; '.join(miss)}) — it was queued anyway"]
    for w in plan["warn"]:
        print(f"  ! {w}")
    if plan["bad"]:
        import crisis
        print("\nthe shot list cannot be filmed as written — nothing was queued:")
        for b in plan["bad"]:
            print(f"   - {b}")
        crisis.raise_crisis(
            "bad-plan", subject=shot.get("title") or idea[:40],
            detail="; ".join(plan["bad"])[:480],
            tried=[f"{len(shot.get('clips') or [])} clips",
                   f"style: {(shot.get('style') or 'none')[:60]}"],
            check="a shot list the model can actually film",
            needs=f"re-run the kickoff, or fix projects/{slug}/shotlist.json and queue it "
                  f"yourself — no credit has been spent either way",
            st=st)
        st.close()
        raise SystemExit(2)

    # agent 3 — the reel's identity + its caption cards. If --from-plan already supplied valid
    # identity.json and captions.json, keep those orchestrator-curated cards untouched.
    _id_p = os.path.join(pdir, "identity.json")
    _cap_p = os.path.join(pdir, "captions.json")
    if from_plan and os.path.exists(_id_p) and os.path.exists(_cap_p):
        print("agent 3 — keeping orchestrator identity.json + captions.json")
    else:
        print("agent 3 — art direction (identity + caption cards)...")
        try:
            prior = [json.loads(r["fp"]) for r in st.other_identities(slug)]
        except Exception:  # noqa: BLE001 — a first reel has nothing to compare against
            prior = []
        try:
            pres = agents.presentation(script, shot, prior=prior, brief=idea, project_dir=pdir)
            pres["identity"]["reel"] = slug
            if "speed" not in pres["identity"] or float(pres["identity"].get("speed") or 1.0) == 1.0:
                pres["identity"]["speed"] = 1.06
            with open(_id_p, "w", encoding="utf-8") as f:
                json.dump(pres["identity"], f, indent=2, ensure_ascii=False)
            with open(_cap_p, "w", encoding="utf-8") as f:
                json.dump(pres["captions"], f, indent=2, ensure_ascii=False)
            print(f"  identity: {pres['identity']['opener'][:70]}")
            print(f"  hook card: {' / '.join(pres['captions']['hook']['lines'])}")
        except Exception as e:  # noqa: BLE001 — a reel with no cards still renders, and the craft
            print(f"  art direction skipped ({str(e)[:130]})")   # gate will HELD it for the layer

    # The score is chosen NOW, from the reel's own mood (agents.py _SCHEMA writes music_mood /
    # music_want), so the search query is written for this reel rather than guessed — and so it
    # is on the shelf before the clips land. Library first; a search only when nothing fits.
    # Never fatal: a reel that cannot find music still ships.
    print("score — matching the bed to the reel...")
    try:
        music.choose({"mood": shot.get("music_mood")
                      or f"soft instrumental for {shot.get('title') or 'a short reel'}",
                      "want": shot.get("music_want") or "warm",
                      "title": shot.get("title") or "",
                      "story": idea,
                      "min_seconds": 30}, project_dir=pdir)
    except Exception as e:  # noqa: BLE001 — a missing score must not cost the reel
        print(f"  score skipped ({str(e)[:120]})")

    # enqueue one job per clip — the durable brain owns them from here
    for i, prompt in enumerate(prompts):
        st.add_job(slug, i, prompt, site=target_site)
    sync = st.sync_prompts(slug, prompts) if hasattr(st, "sync_prompts") else {"stale_done": []}
    if sync.get("stale_done"):
        print(f"  ! WARNING: done clip(s) {sync['stale_done']} have stale world/speaker prompts vs shotlist — requeue them before stitching")
    st.close()

    print(f"  '{shot.get('title')}': {len(prompts)} clips queued  (projects/{slug}/)")
    print(f"  primary source: {target_site} (other sites only as fallback)")
    if target_site == "flow":
        print("\nRun Flow's 4-step Character/Keyframe-locked workflow when ready:")
        print(f"    python3 automation/flow_worker.py {slug} --clip0-only   # 0-cr Characters & Keyframes -> Clip 0 gate")
        print(f"    python3 automation/flow_worker.py {slug}                # Frames-locked Clips 1-N -> assemble -> QC")
        print(f"\nFinished HD master lands at: projects/{slug}/final_hd.mp4")
    else:
        print("\nStart the render loop when you're ready (you run it — nothing runs on its own):")
        print("    python3 automation/runner.py            # headless")
        print("    python3 automation/runner.py --headed   # watch it drive the browser")
        print(f"\nThe runner assembles the finished reel itself: projects/{slug}/final_veo.mp4")


if __name__ == "__main__":
    if "--selfcheck" in sys.argv:
        # Every reel is titled in Hindi, and Hindi does not survive an a-z0-9 strip — the bug
        # this guards is that two different Hindi titles both became projects/project/.
        assert _slug("The Tailor's Thread") == "the-tailor-s-thread"
        assert _slug("Mixed हिंदी Title 2026") == "mixed-title-2026"
        a, b = _slug("स्मृतियों का धागा"), _slug("एक और कहानी")
        assert a.startswith("reel-") and len(a) == 13, a
        assert a != b, "two different Hindi titles must not share a folder"
        assert a == _slug("स्मृतियों का धागा"), "the fallback must be stable across runs"
        assert _slug("") != _slug("   "), "even empty titles must not collide"
        print("OK: a Hindi title gets a stable unique folder, never the shared 'project'")

        # THE PLAN LINT RUNS BEFORE THE ENQUEUE. The kickoff is driven end to end with the LLM
        # stubbed and a one-clip shot list, so the only acceptable outcome is a refusal with
        # NOTHING queued — the whole point is that this costs no generation.
        import tempfile
        import crisis as _crisis
        class _St:
            def __init__(self):
                self.queued = []
            def film_lessons(self):
                return []
            def learn_lesson(self, *a, **k):
                return []
            def other_identities(self, slug):
                return []
            def propose_lesson(self, **k):
                pass
            def add_job(self, *a, **k):
                self.queued.append(a)
            def close(self):
                pass
        _bad = {"title": "एक", "slug": "lint-check", "aspect": "9:16",
                "world": "A room at night. BABUJI sits alone.",
                "style": "soft stylized 3-D animation, rounded shapes",
                "clips": [{"idx": 0, "prompt": "He smiles.", "dialogue": ""}]}
        _tmp, _dir, _argv = tempfile.mkdtemp(), _DIR, sys.argv
        _orig = agents.write_script, agents.build_shotlist, music.choose, _crisis.CRISES
        _st = _St()
        try:
            globals()["_DIR"] = _tmp                     # never litter the real projects/
            _crisis.CRISES = os.path.join(_tmp, "crises")
            sys.argv = ["pipeline.py", "a test reel"]
            agents.write_script = lambda idea, **k: "script"
            agents.build_shotlist = lambda script: _bad
            music.choose = lambda *a, **k: None
            try:
                main(st=_st)
                raise AssertionError("a one-clip plan must be refused, never queued")
            except SystemExit as e:
                assert e.code == 2, f"a bad plan exits 2, got {e.code}"
            assert not _st.queued, "nothing may be queued for a plan that cannot be filmed"
            assert os.path.exists(os.path.join(_tmp, "projects", "lint-check", "shotlist.json")), \
                "the bad plan is left on disk — a refusal nobody can inspect is just a crash"
        finally:
            globals()["_DIR"] = _dir
            sys.argv = _argv
            agents.write_script, agents.build_shotlist, music.choose, _crisis.CRISES = _orig
        print("OK: a shot list that cannot be filmed is refused by name, before anything is queued")

        # Verify --from-plan orchestrator mode queues cleanly with zero LLM calls and keeps curated cards
        _plan_dir = os.path.join(_tmp, "projects", "orch-plan-test")
        os.makedirs(_plan_dir, exist_ok=True)
        _good_shot = {
            "title": "Orch Test", "slug": "orch-plan-test", "aspect": "9:16",
            "world": "Warm Indian living room. BABUJI (cream kurta, bare eyes NO glasses) and AARAV (olive sweater).",
            "style": "3-D animation, rounded shapes, soft global illumination",
            "music_mood": "tender Indian flute", "music_want": "tender",
            "clips": [
                {"idx": 0, "speaker": "Aarav", "prompt": "Wide shot slow push-in Aarav asks Babuji.", "dialogue": "पापा, ये क्या है?"},
                {"idx": 1, "speaker": "Babuji", "prompt": "Medium shot Babuji smiles calmly and replies.", "dialogue": "कुछ नहीं बेटा।"},
                {"idx": 2, "speaker": "Babuji", "prompt": "Close-up Babuji delivers final warm line.", "dialogue": "बस तेरे लिए है।"},
            ],
        }
        json.dump(_good_shot, open(os.path.join(_plan_dir, "shotlist.json"), "w"))
        json.dump({"reel": "orch-plan-test"}, open(os.path.join(_plan_dir, "identity.json"), "w"))
        json.dump({"font": "rounded", "hook": {"lines": ["Test?"]}, "moral": {"lines": ["Ok."]}, "cta": {"lines": ["standardsunrisefoundation.org"]}},
                  open(os.path.join(_plan_dir, "captions.json"), "w"))
        with open(os.path.join(_plan_dir, "script.md"), "w") as _sf:
            _sf.write("# Orch Test\n\nLOGLINE\nTest.\n\nVISUAL STYLE\n3-D animation.\n\nBEATS\n1\n\nMORAL\nOk.\n")
        _st2 = _St()
        try:
            sys.argv = ["pipeline.py", "--from-plan", _plan_dir]
            agents.write_script = lambda *a, **k: (_ for _ in ()).throw(AssertionError("LLM writer must not run under --from-plan"))
            music.choose = lambda *a, **k: None
            main(st=_st2)
            assert len(_st2.queued) == 3, f"expected 3 queued jobs under --from-plan, got {_st2.queued}"
        finally:
            sys.argv = _argv
            agents.write_script, agents.build_shotlist, music.choose, _crisis.CRISES = _orig
        print("OK: --from-plan orchestrator path bypasses LLM gateways cleanly and queues validated prompts")
    else:
        main()
