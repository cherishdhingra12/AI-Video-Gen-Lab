"""
flow_worker.py — Autonomous generator for Google Flow clips via the live authenticated Chrome tab.
Drives prompt insertion, generation, progress polling, download capture, and SQLite status updates.
"""

import os
import sys
import time
import json
import glob
import shutil
import sqlite3
import subprocess

_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_DIR)
sys.path.insert(0, _DIR)
sys.path.insert(0, ROOT)

from state import State

def exec_js(js_code: str, match_url: str = None) -> str:
    escaped_js = js_code.replace('\\', '\\\\').replace('"', '\\"')
    pin = match_url or os.environ.get("FLOW_PROJECT_URL", "project/")
    apple_script = f'''
    tell application "Google Chrome"
        repeat with w in windows
            repeat with t in tabs of w
                if (URL of t) contains "{pin}" then
                    try
                        return execute t javascript "{escaped_js}"
                    end try
                end if
            end repeat
        end repeat
    end tell
    '''
    res = subprocess.run(['osascript', '-'], input=apple_script, capture_output=True, text=True)
    return res.stdout.strip()

def ensure_in_project():
    res = exec_js('location.href')
    if not res:
        home_url = exec_js('location.href', match_url='flow.google.com')
        if home_url and 'flow.google.com' in home_url:
            clicked = exec_js('''(function(){
                const b = Array.from(document.querySelectorAll("button")).find(el => (el.innerText||"").includes("New project"));
                if (b) { b.click(); return "clicked"; }
                return "none";
            })()''', match_url='flow.google.com')
            if "clicked" in clicked:
                for _ in range(15):
                    time.sleep(1.0)
                    res = exec_js('location.href')
                    if res and 'project/' in res:
                        break
    if not res or 'project/' not in res:
        raise RuntimeError(f"Chrome tab is not inside a Flow project: {res}")
    return res

def dismiss_modals():
    js = '''(function(){
        const closeBtns = Array.from(document.querySelectorAll("button")).filter(b => 
            (b.innerText||"").trim().toLowerCase() === "close" || 
            (b.getAttribute("aria-label")||"").toLowerCase().includes("close")
        );
        closeBtns.forEach(b => b.click());
        return closeBtns.length;
    })()'''
    return exec_js(js)

def get_posters() -> list:
    js = '''(function(){
        const posters = Array.from(document.querySelectorAll("img")).filter(im => 
            (im.src && im.src.includes("flow-content.google")) || (im.height > 150 && im.height > im.width)
        );
        return JSON.stringify(posters.map(p => p.src));
    })()'''
    raw = exec_js(js)
    try:
        return json.loads(raw)
    except Exception:
        return []

def ensure_settings(outputs: str = "x1", model: str = "Veo 3.1 - Lite"):
    """Self-heal Flow generation controls before submitting prompts so x2/wrong-model credits are never burned."""
    dismiss_modals()
    js_chk = f'''(function(){{
        const body = document.body.innerText || "";
        const wantOut = {json.dumps(outputs)};
        const wantMod = {json.dumps(model)};
        return JSON.stringify({{
            ok_out: body.includes(wantOut),
            ok_mod: body.includes(wantMod)
        }});
    }})()'''
    try:
        cur = json.loads(exec_js(js_chk))
        if cur.get("ok_out") and cur.get("ok_mod"):
            return
    except Exception:
        return
    # Open Flow settings pill (shows model / x1-x4 pill in bottom bar) and enforce x1 + Lite
    js_open = '''(function(){
        const els = Array.from(document.querySelectorAll("button, [role='button']"));
        const pill = els.find(el => /Veo\\s*3\\.1/i.test(el.innerText || "") || /\\bx[1-4]\\b/.test(el.innerText || ""));
        if (pill) { pill.click(); return "opened"; }
        return "no_pill";
    })()'''
    if "opened" not in exec_js(js_open):
        return
    time.sleep(0.7)
    js_pick = f'''(function(){{
        const c = document.querySelector(".cdk-overlay-container") || document.body;
        const hits = [];
        for (const el of c.querySelectorAll("button, [role='option'], [role='menuitem'], [role='tab'], div, span")) {{
            const t = (el.innerText || "").trim();
            if (t === {json.dumps(outputs)} || t === {json.dumps(model)}) {{
                el.click();
                hits.push(t);
            }}
        }}
        return hits.join(",") || "unchanged";
    }})()'''
    print(f"  [Flow Worker] settings check -> {exec_js(js_pick)}")
    time.sleep(0.4)
    exec_js('document.body.click()')


def clear_ingredients():
    """Remove any attached prompt ingredient chips before starting a fresh un-anchored shot."""
    exec_js('''(function(){
        const btn = document.querySelector('button[aria-label="Clear prompt"]');
        if (btn) btn.click();
        document.querySelectorAll('button[aria-label="Ingredient"]').forEach(b => b.click());
    })()''')


def attach_anchor(img_path: str) -> bool:
    """Upload & attach a visual reference frame JPG as a Flow Ingredient chip for cross-clip consistency."""
    if not img_path or not os.path.exists(img_path):
        return False
    import base64
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", img_path, "-vf", "scale=360:-1",
         "-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", "5", "-"],
        capture_output=True,
    ).stdout
    if not raw:
        return False
    b64 = base64.b64encode(raw).decode("ascii")
    name = os.path.basename(img_path).rsplit(".", 1)[0] + ".jpg"
    js_up = f'''(function(){{
        const bin = atob({json.dumps(b64)});
        const arr = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
        const f = new File([arr], {json.dumps(name)}, {{type: 'image/jpeg'}});
        const dt = new DataTransfer();
        dt.items.add(f);
        const pm = document.querySelector('div.ProseMirror');
        if (!pm) return 'no_pm';
        pm.focus();
        pm.dispatchEvent(new ClipboardEvent('paste', {{clipboardData: dt, bubbles: true, cancelable: true}}));
        pm.dispatchEvent(new DragEvent('drop', {{dataTransfer: dt, bubbles: true, cancelable: true}}));
        return 'dropped';
    }})()'''
    if "dropped" not in exec_js(js_up):
        return False
    for _ in range(8):
        time.sleep(0.8)
        has_chip = exec_js('''(function(){
            return document.querySelector('button[aria-label="Ingredient"]') ? 'yes' : 'no';
        })()''')
        if has_chip == "yes":
            return True
    exec_js('''document.querySelector('button[aria-label="Add ingredients to the prompt box"]')?.click()''')
    time.sleep(0.8)
    picked = exec_js(f'''(function(){{
        const it = Array.from(document.querySelectorAll('button.asset-item')).find(b => (b.innerText||'').includes({json.dumps(name)}));
        if (it) {{ it.click(); return 'picked'; }}
        return 'miss';
    }})()''')
    time.sleep(1.5)
    exec_js('document.body.click()')
    return "picked" in picked or exec_js('''document.querySelector('button[aria-label="Ingredient"]') ? "yes" : "no"''') == "yes"


def submit_prompt(prompt: str, anchor_path: str = None) -> bool:
    dismiss_modals()
    clear_ingredients()
    time.sleep(0.4)
    if anchor_path:
        if attach_anchor(anchor_path):
            print(f"    attached visual reference ingredient: {os.path.basename(anchor_path)}")
        else:
            print(f"    warning: visual reference upload failed for {os.path.basename(anchor_path)}, submitting text-only")
    js_type = f'''(function(){{
        const pm = document.querySelector("div.ProseMirror");
        if (!pm) return "no ProseMirror";
        pm.focus();
        document.execCommand("selectAll", false, null);
        document.execCommand("delete", false, null);
        document.execCommand("insertText", false, {json.dumps(prompt)});
        return "typed";
    }})()'''
    res = exec_js(js_type)
    if "typed" not in res:
        raise RuntimeError(f"Failed to type prompt: {res}")
    
    time.sleep(1.2)
    js_click = '''(function(){
        const btn = document.querySelector(".generate-icon-button") ||
                    document.querySelector('button[aria-label="Start generation"]');
        if (btn && !btn.disabled) {
            btn.click();
            return "clicked";
        }
        return btn ? ("btn disabled: " + btn.disabled) : "no btn";
    })()'''
    res = exec_js(js_click)
    if "clicked" not in res:
        raise RuntimeError(f"Failed to click generate button: {res}")
    return True

def error_count() -> int:
    raw = exec_js('''(function(){
        const m = (document.body.innerText || "").match(/Sorry, this video failed to generate|We noticed some unusual activity/gi);
        return m ? m.length : 0;
    })()''')
    try:
        return int(raw)
    except Exception:
        return 0


def poll_render(initial_posters: set, initial_errors: int = 0, timeout: float = 240.0) -> str:
    start = time.time()
    last_pct = ""

    while time.time() - start < timeout:
        js = f'''(function(){{
            const body = document.body.innerText || "";
            const pcts = (body.match(/\\b([1-9]?\\d)%/g) || []).filter(p => p !== "100%");
            const errMatches = body.match(/Sorry, this video failed to generate|We noticed some unusual activity/gi);
            const hasNewError = (errMatches ? errMatches.length : 0) > {initial_errors};
            return JSON.stringify({{
                pct: pcts.length ? pcts[0] : null,
                hasError: hasNewError
            }});
        }})()'''
        info_raw = exec_js(js)
        try:
            info = json.loads(info_raw)
        except Exception:
            info = {}

        if info.get("hasError"):
            raise RuntimeError("Flow reported: Sorry, this video failed to generate.")

        pct = info.get("pct")
        if pct and pct != last_pct:
            print(f"    progress: {pct}")
            last_pct = pct

        current_posters = set(get_posters())
        diff = current_posters - initial_posters
        if len(diff) > 0:
            time.sleep(1.5)
            new_poster_src = sorted(diff)[0]
            print(f"    render completed! New poster: {new_poster_src[:60]}...")
            return new_poster_src

        time.sleep(3)

    raise TimeoutError(f"Flow render timed out after {timeout}s")

def download_poster(poster_src: str, dest: str, timeout: float = 60.0) -> str:
    dl_dir = os.path.expanduser('~/Downloads')
    before = set(os.listdir(dl_dir))

    # Click the specific new poster
    js_click_poster = f'''(function(){{
        const poster = Array.from(document.querySelectorAll("img")).find(im => 
            im.src === {json.dumps(poster_src)}
        );
        if (poster) {{
            poster.click();
            return "clicked poster";
        }}
        // Fallback to first portrait poster
        const fallback = Array.from(document.querySelectorAll("img")).find(im => 
            im.height > 150 && im.height > im.width
        );
        if (fallback) {{
            fallback.click();
            return "clicked fallback";
        }}
        return "no poster";
    }})()'''
    res = exec_js(js_click_poster)
    if "clicked" not in res:
        raise RuntimeError(f"Could not click poster: {res}")

    time.sleep(2.5)

    # Click download button (either direct or inside More options)
    js_click_dl = '''(function(){
        const dl = Array.from(document.querySelectorAll("button")).find(b => 
            (b.innerText||"").toLowerCase().includes("download") || 
            (b.getAttribute("aria-label")||"").toLowerCase().includes("download")
        );
        if (dl) {
            dl.click();
            return "clicked dl";
        }
        const more = Array.from(document.querySelectorAll("button")).find(b => 
            (b.getAttribute("aria-label")||"").toLowerCase().includes("more options")
        );
        if (more) {
            more.click();
            return "clicked more";
        }
        return "no dl";
    })()'''
    dl_res = exec_js(js_click_dl)
    time.sleep(1.2)
    if "clicked more" in dl_res:
        js_menu_dl = '''(function(){
            const item = Array.from(document.querySelectorAll("[role=menuitem], .mat-mdc-menu-item, button")).find(b => 
                (b.innerText||"").toLowerCase().includes("download")
            );
            if (item) {
                item.click();
                return "clicked menu dl";
            }
            return "no menu dl";
        })()'''
        exec_js(js_menu_dl)
        time.sleep(1.2)

    # Click 720p Original size
    js_click_orig = '''(function(){
        const item = Array.from(document.querySelectorAll(".mat-mdc-menu-item, [role=menuitem], button")).find(b => 
            (b.innerText||"").includes("Original size") || (b.innerText||"").includes("720p")
        );
        if (item) {
            item.click();
            return "clicked orig";
        }
        return "no orig";
    })()'''
    exec_js(js_click_orig)

    # Wait for file in ~/Downloads
    start = time.time()
    downloaded_file = None
    while time.time() - start < timeout:
        after = set(os.listdir(dl_dir))
        diff = after - before
        candidates = [f for f in diff if f.endswith('.mp4')]
        if candidates:
            cand_path = os.path.join(dl_dir, candidates[0])
            s1 = os.path.getsize(cand_path)
            time.sleep(1)
            s2 = os.path.getsize(cand_path)
            if s1 == s2 and s1 > 1000:
                downloaded_file = cand_path
                break
        time.sleep(1)

    # Return back to project view
    js_back = '''(function(){
        const back = Array.from(document.querySelectorAll("button")).find(b => 
            (b.innerText||"").includes("arrow_back") || 
            (b.getAttribute("aria-label")||"").toLowerCase().includes("back")
        );
        if (back) back.click();
    })()'''
    exec_js(js_back)
    time.sleep(2)

    if not downloaded_file or not os.path.exists(downloaded_file):
        raise RuntimeError("Download did not complete in time")

    import hashlib
    def _fmd5(p):
        h = hashlib.md5()
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()

    new_hash = _fmd5(downloaded_file)
    clips_dir = os.path.dirname(dest)
    if os.path.exists(clips_dir):
        import glob
        for existing in glob.glob(os.path.join(clips_dir, "clip_*.mp4")):
            if os.path.abspath(existing) != os.path.abspath(dest):
                if _fmd5(existing) == new_hash:
                    os.remove(downloaded_file)
                    raise RuntimeError(f"Duplicate download detected! Downloaded clip matches existing {os.path.basename(existing)} (MD5: {new_hash})")

    os.makedirs(os.path.dirname(dest), exist_ok=True)
    shutil.move(downloaded_file, dest)
    print(f"    saved {dest} ({os.path.getsize(dest)} bytes)")
    return dest

def _early_look_clip0(project: str, dest: str) -> list:
    """Run runner._early_look on Clip 0 before spending credits on Clips 1-4."""
    if not dest or not os.path.exists(dest):
        return []
    try:
        from runner import _early_look
        return _early_look(project, dest)
    except Exception as e:
        print(f"  [Flow Worker] early look skipped ({str(e)[:80]})")
        return []


def run_pipeline(project: str = "javni-ki-dhun", clip0_only: bool = False):
    ensure_in_project()
    ensure_settings("x1", "Veo 3.1 - Lite")
    st = State()
    shot_p = os.path.join(ROOT, "projects", project, "shotlist.json")
    if os.path.exists(shot_p):
        try:
            import agents
            with open(shot_p, encoding="utf-8") as f:
                shot = json.load(f)
            canon = agents.clip_prompts(shot, site="flow")
            sync = st.sync_prompts(project, canon)
            if sync["updated"]:
                print(f"  [Flow Worker] synced {len(sync['updated'])} queued job prompt(s) to current shotlist: {sync['updated']}")
            if sync["stale_done"]:
                print(f"  [Flow Worker] WARNING: rendered clip(s) {sync['stale_done']} have stale world/speaker prompts vs shotlist.json")
        except Exception as e:
            print(f"  [Flow Worker] prompt sync skipped ({e})")
    clips = st.project_clips(project)
    anchor_supported = os.environ.get("AIVGL_FLOW_ANCHOR", "0") == "1"

    for job in clips:
        idx = job["idx"]
        dest = os.path.join(ROOT, "projects", project, "clips", f"clip_{idx:03d}.mp4")

        # Check if already downloaded and valid
        if os.path.exists(dest) and os.path.getsize(dest) > 100_000:
            print(f"Clip {idx} already exists on disk — marking done.")
            st.set_status(job["id"], "done", video_path=dest)
            continue

        print(f"\n[Flow Worker] Rendering {project} Clip {idx}...")
        initial_posters = set(get_posters())
        initial_errs = error_count()
        print(f"  existing posters before submit: {len(initial_posters)}")

        anchor_p = job["first_png"] if "first_png" in job.keys() else None
        if not anchor_p and idx > 0 and anchor_supported:
            c0 = os.path.join(ROOT, "projects", project, "clips", "clip_000.mp4")
            ref_jpg = os.path.join(ROOT, "projects", project, "clips", "anchor_clip0.jpg")
            if os.path.exists(c0):
                subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", "1.5", "-i", c0,
                                "-frames:v", "1", "-q:v", "2", ref_jpg], check=False)
                if os.path.exists(ref_jpg):
                    anchor_p = ref_jpg
        st.set_status(job["id"], "submitting", site="flow", account="a1")
        submit_prompt(job["prompt"], anchor_path=anchor_p)

        st.set_status(job["id"], "rendering", site="flow", account="a1")
        try:
            new_poster = poll_render(initial_posters, initial_errors=initial_errs, timeout=180.0)
        except RuntimeError as e:
            if anchor_p and "failed to generate" in str(e).lower():
                print("    [Flow Worker] anchored Ingredient upload rejected by Flow — falling back to text-only prompt cleanly")
                anchor_supported = False
                clear_ingredients()
                initial_posters = set(get_posters())
                initial_errs = error_count()
                submit_prompt(job["prompt"], anchor_path=None)
                new_poster = poll_render(initial_posters, initial_errors=initial_errs, timeout=180.0)
            else:
                raise
        
        st.set_status(job["id"], "downloading", site="flow", account="a1")
        download_poster(new_poster, dest)
        
        st.set_status(job["id"], "done", video_path=dest)
        print(f"Clip {idx} successfully generated and recorded!")
        if idx == 0:
            probs = _early_look_clip0(project, dest)
            if probs:
                msg = "Clip 0 early look rejected: " + "; ".join(probs)
                st.set_status(job["id"], "failed", error=msg[:300])
                st.close()
                raise RuntimeError(msg)
        if clip0_only and idx == 0:
            print("  [Flow Worker] --clip0-only gate: stopping after Clip 0 for visual check before Clips 1-4.")
            st.close()
            return
        time.sleep(2)
        
    st.close()
    print("\nAll clips for project finished! Now triggering assembly & craft QC...")
    from runner import stitch_done_projects
    st2 = State()
    stitch_done_projects(st2)
    st2.close()

def _selfcheck():
    """Offline unit + edge-case tests for flow_worker (tab nav, stale error delta, clip0 gate)."""
    import tempfile
    orig_exec = exec_js
    try:
        # Edge case 1: Home URL auto-clicks New project and resolves project URL
        calls = []
        def _fake_exec_home(js, match_url=None):
            calls.append((match_url, js[:40]))
            if "location.href" in js and match_url is None:
                return "" if len(calls) < 3 else "https://flow.google.com/project/abc-123"
            if "location.href" in js and match_url == "flow.google.com":
                return "https://flow.google.com/"
            if "New project" in js:
                return "clicked"
            return ""
        globals()["exec_js"] = _fake_exec_home
        assert "project/abc-123" in ensure_in_project()

        # Edge case 2: Missing tab must raise RuntimeError clearly
        globals()["exec_js"] = lambda js, match_url=None: ""
        try:
            ensure_in_project()
            raise AssertionError("ensure_in_project should fail when no Flow tab exists")
        except RuntimeError:
            pass

        # Edge case 3: poll_render ignores stale initial errors, fails on new errors, captures new poster
        def _fake_poll(js, match_url=None):
            if "errMatches" in js:
                has_new = "> 1" not in js  # simulate 1 stale error already on page when initial_errors=1
                return json.dumps({"pct": None, "hasError": has_new})
            return ""
        globals()["exec_js"] = _fake_poll
        orig_posters = globals()["get_posters"]
        globals()["get_posters"] = lambda: ["https://flow.google.com/asb/new_poster"]
        try:
            got = poll_render(set(), initial_errors=1, timeout=2.0)
            assert got == "https://flow.google.com/asb/new_poster", got
            try:
                poll_render(set(), initial_errors=0, timeout=1.0)
                raise AssertionError("poll_render must fail when error count exceeds initial_errors")
            except RuntimeError:
                pass
        finally:
            globals()["get_posters"] = orig_posters

        # Edge case 4: --clip0-only stops right after clip 0 without touching clip 1
        # Edge case 5: Clip 0 early look defect aborts before clip 1 spends any credits
        with tempfile.TemporaryDirectory() as td:
            dbp = os.path.join(td, "test.db")
            st = State(path=dbp)
            st.add_job("edge-proj", 0, "p0", site="flow")
            st.add_job("edge-proj", 1, "p1", site="flow")
            st.close()
            orig_funcs = {k: globals()[k] for k in ("ensure_in_project", "ensure_settings", "error_count", "submit_prompt", "poll_render", "download_poster", "State", "_early_look_clip0")}
            submitted = []
            globals()["ensure_in_project"] = lambda: "https://flow.google.com/project/test"
            globals()["ensure_settings"] = lambda *a, **kw: None
            globals()["error_count"] = lambda: 0
            globals()["submit_prompt"] = lambda p, anchor_path=None: submitted.append((p, anchor_path))
            globals()["poll_render"] = lambda *a, **kw: "https://flow.google.com/asb/p0"
            globals()["download_poster"] = lambda u, d: d
            globals()["State"] = lambda path=dbp: __import__("state").State(path=dbp)
            globals()["_early_look_clip0"] = lambda proj, d: []
            try:
                run_pipeline("edge-proj", clip0_only=True)
                assert len(submitted) == 1, f"clip0_only must stop after clip 0, submitted={submitted}"
                # Reset clip 0 to queued and simulate style drift on Clip 0 in full mode
                st_r = __import__("state").State(path=dbp)
                st_r.requeue("edge-proj", [0], prompt="p0")
                st_r.close()
                submitted.clear()
                globals()["_early_look_clip0"] = lambda proj, d: ["clip 0 looks photoreal"]
                try:
                    run_pipeline("edge-proj", clip0_only=False)
                    raise AssertionError("run_pipeline must abort before Clip 1 when Clip 0 fails _early_look")
                except RuntimeError as e:
                    assert "photoreal" in str(e), e
                assert len(submitted) == 1, f"Clip 1 must never submit after Clip 0 drift, submitted={submitted}"
            finally:
                globals().update(orig_funcs)
        print("OK: flow_worker selfcheck & edge cases passed (home nav, missing tab, stale error delta, clip0 & early_look gates)")
    finally:
        globals()["exec_js"] = orig_exec


if __name__ == "__main__":
    if "--selfcheck" in sys.argv:
        _selfcheck()
        raise SystemExit(0)
    clip0_only = "--clip0-only" in sys.argv
    args = [a for a in sys.argv[1:] if a != "--clip0-only"]
    proj = args[0] if args else "dadaji-ki-yadein"
    run_pipeline(proj, clip0_only=clip0_only)
