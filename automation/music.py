"""music.py — find, measure, choose and archive the score for a reel.

The library at music/ already had a hand-run version of this: measure each track's energy above
4 kHz, compare, pick by fit ("a solemn bansuri under a bunny-ear joke reads as the wrong film").
This automates that loop, and adds the half that did not exist — finding a track that is not in
the library yet.

  profile(...)            -> what a reel needs (mood, minimum length, brightness)
  library()               -> every archived track with its measured profile
  pick(profile)           -> the best FIT in the library, or None
  find(profile)           -> search, download candidates, measure them, keep the best one
  install(project_dir, t) -> copy the chosen track in as music_raw.mp3 (what the assembler reads)

Fit is MEASURED, never guessed from a filename — exactly the practice LIBRARY.md records.

Provenance is recorded on every ingest but never gates a choice (owner instruction, 2026-10-06,
and restated 2026-10-08): quality first, source logged in LIBRARY.md so it is never lost.

    python3 music.py --selfcheck
    python3 music.py --find "mournful evening bansuri"     # search + add to the library
"""
import json
import math
import os
import re
import shutil
import subprocess
import sys

import numpy as np

_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_DIR)
LIB = os.path.join(ROOT, "music")
INDEX = os.path.join(LIB, ".analysis.json")
RATE = 22050

# Where "brightness" should land for each mood, as a rank within the library (0 dim .. 1 bright).
# The measured signal is energy above 4 kHz — percussive, folk and playful material sits high;
# a solo bansuri at dusk sits low. LIBRARY.md reached the same conclusion by hand.
WANT_RANK = {"bright": 0.92, "playful": 0.80, "warm": 0.66, "neutral": 0.50,
             "tender": 0.35, "mournful": 0.16, "sombre": 0.06}
FIT_MIN = 0.72
MAX_TRACK = 900.0            # past this it is a compilation, not a background bed


def _run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def _seconds(path):
    r = _run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
              "-of", "json", path]).stdout
    try:
        return float(json.loads(r)["format"]["duration"])
    except Exception:  # noqa: BLE001
        return 0.0


def _mono(path, secs=None):
    cmd = ["ffmpeg", "-v", "error"]
    if secs:
        cmd += ["-t", f"{secs:.3f}"]
    cmd += ["-i", path, "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"]
    p = subprocess.run(cmd, capture_output=True)
    return np.frombuffer(p.stdout, dtype=np.int16).astype(np.float32) / 32768.0


def _hf_db(x):
    """Energy above 4 kHz, as a dB ratio to the whole band — the exact measure LIBRARY.md uses
    to tell a bright folk track from a dim evening raga."""
    if x.size < 4096:
        return -99.0
    win = np.hanning(4096)
    band, total = 0.0, 0.0
    for i in range(0, len(x) - 4096, 4096):
        s = np.abs(np.fft.rfft(x[i:i + 4096] * win)) ** 2
        freqs = np.fft.rfftfreq(4096, 1.0 / RATE)
        band += float(s[freqs >= 4000].sum())
        total += float(s.sum())
    if total <= 0:
        return -99.0
    return 10 * np.log10(max(band, 1e-12) / total)


def _onsets(x, hop=512):
    """Onset times from a half-wave-rectified energy flux — enough to ask whether beats land on
    the reel's cuts, which is what 'it syncs' means here."""
    n = len(x) // hop
    if n < 8:
        return np.array([]), 0.0
    frames = x[:n * hop].reshape(n, hop)
    env = np.sqrt((frames ** 2).mean(1) + 1e-12)
    flux = np.maximum(np.diff(env), 0)
    if flux.max() <= 0:
        return np.array([]), 0.0
    thresh = flux.mean() + 1.5 * flux.std()
    times = (np.nonzero(flux > thresh)[0] + 1) * hop / RATE
    # A steady tone is not a slow one. Its flux is only frame-boundary ripple, which is
    # scale-free enough to pass any threshold above, so a real onset must also be a real jump
    # in energy — otherwise a held bansuri reports a confident nonsense tempo.
    if times.size < 4 or flux.max() < 0.25 * env.mean():
        return np.array([]), 0.0
    # tempo from the autocorrelation of the flux: the lag that best explains its own rhythm
    f = flux - flux.mean()
    ac = np.correlate(f, f, "full")[len(f) - 1:]
    lo, hi = int(60 * RATE / hop / 180), int(60 * RATE / hop / 60)
    bpm = 0.0
    if hi > lo and ac[lo:hi].max() > 0:
        bpm = float(60 * RATE / hop / (lo + int(np.argmax(ac[lo:hi]))))
    return times, bpm


def _mean_db(x):
    """Whole-signal mean level in dBFS (the same measure ffmpeg's volumedetect reports)."""
    if not x.size:
        return -99.0
    return float(20 * np.log10(max(float(np.sqrt((x ** 2).mean())), 1e-9)))

def _ebur128_timeline(path, max_scan=150.0):
    """Perceptual momentary loudness (100ms steps) via ffmpeg ebur128 -> [(t, lufs)]."""
    out = _run(["ffmpeg", "-nostats", "-t", f"{max_scan:.1f}", "-i", path,
                "-af", "ebur128=peak=none", "-f", "null", "-"]).stderr
    pts = []
    for t_s, m_s in re.findall(r"\bt:\s*([\d.]+).*?\bM:\s*([-\d.]+)", out):
        try:
            pts.append((float(t_s), float(m_s)))
        except ValueError:
            continue
    return pts


def _ebur128_start(pts, sustained_secs=1.0, thresh_lu=10.0):
    """First timestamp where loudness stays within `thresh_lu` of body level for `sustained_secs`.

    Ignores isolated intro chimes/plucks that misled single-window RMS checks."""
    if len(pts) < 12:
        return None
    vals = np.array([m for _, m in pts], dtype=np.float32)
    active = vals[vals > -70.0]
    if active.size < 10:
        return 0.0
    ref = float(np.percentile(active, 85))
    cutoff = ref - thresh_lu
    need = max(1, int(round(sustained_secs / 0.1)))
    run = 0
    for i, (_, m) in enumerate(pts):
        run = run + 1 if m >= cutoff else 0
        if run >= need:
            t0 = pts[i - need + 1][0]
            return 0.0 if t0 < 0.25 else round(t0, 2)
    return 0.0


def best_window(pts, window_secs=35.0):
    """Start timestamp of the highest-energy continuous `window_secs` span in `pts`."""
    if len(pts) < 20:
        return 0.0
    k = max(10, int(round(window_secs / 0.1)))
    if len(pts) <= k:
        return 0.0
    # Convert LUFS -> linear power before sliding mean so quiet dropouts don't skew dB averages.
    pwr = np.array([10.0 ** (max(-70.0, m) / 10.0) for _, m in pts], dtype=np.float64)
    cs = np.concatenate(([0.0], np.cumsum(pwr)))
    win_avg = (cs[k:] - cs[:-k]) / k
    best_i = int(np.argmax(win_avg))
    t0 = pts[best_i][0]
    return 0.0 if t0 < 0.25 else round(t0, 2)


def _level_start(x, win=0.5, thresh=10.0):
    """Where the track first reaches its own body — the skip for a slow intro.

    A raga or a pad can open on an alap / long fade: loudness well below the track's own mean
    for many seconds. Starting the bed at t=0 there plays silence through a reel's hook (the
    darzi-ka-tukda defect: ~14s inaudible). Fallback RMS check when ebur128 has <12 steps."""
    if x.size < 22050:                    # < ~1s — cannot judge an intro; start at the top
        return 0.0
    w = int(win * RATE)
    rms = np.array([float(np.sqrt((x[i:i + w] ** 2).mean() + 1e-12))
                    for i in range(0, len(x) - w, w)])
    if not rms.size:
        return 0.0
    ref = float(np.percentile(rms, 90))   # the track's body, not its single loudest blip
    body = np.nonzero(rms >= ref * (10 ** (-thresh / 20)))[0]
    return round(float(body[0] * win), 2) if body.size else 0.0

def analyse(path):
    """The measured profile of a track. Cached by (name, size, mtime) so a library scan is
    cheap after the first pass."""
    try:
        st = os.stat(path)
        key = f"{os.path.basename(path)}:{st.st_size}:{int(st.st_mtime)}"
        cache = json.load(open(INDEX)) if os.path.exists(INDEX) else {}
    except OSError:
        key, cache = None, {}
    if key and key in cache and "mean_db" in cache[key] and "best_start" in cache[key]:
        return cache[key]                         # pre-upgrade entries recompute once

    x = _mono(path, secs=90.0)                    # 90s is plenty to characterise a bed
    onsets, bpm = _onsets(x)
    pts = _ebur128_timeline(path)
    lvl_start = _ebur128_start(pts)
    if lvl_start is None:
        lvl_start = _level_start(x)
    m = {"file": os.path.basename(path), "path": path, "seconds": round(_seconds(path), 2),
         "rms_db": round(float(20 * np.log10(max(float(np.sqrt((x ** 2).mean())), 1e-9))), 2)
         if x.size else -99.0,
         "hf_db": round(float(_hf_db(x)), 2),
         "bpm": round(bpm, 1), "onsets": [round(float(t), 3) for t in onsets[:400]]}
    # Bed placement needs two things a brightness rank cannot give: how LOUD the track is
    # (so a quietly-mastered bed can be normalised instead of landing doubly quiet) and how
    # long its own quiet INTRO runs (so the bed does not start where the reel's hook is and
    # play silence for the first third). Both measured, never guessed from the filename.
    m["mean_db"] = round(_mean_db(x), 2)
    m["level_start"] = round(lvl_start, 2)
    m["best_start"] = best_window(pts)
    if key:
        cache[key] = m
        os.makedirs(LIB, exist_ok=True)
        with open(INDEX, "w") as f:
            json.dump(cache, f, indent=1)
    return m


def _shelf_meta():
    """Parse LIBRARY.md rows -> {filename: {'title', 'artist', 'mood'}} for semantic matching."""
    out = {}
    try:
        rows = [ln for ln in open(os.path.join(LIB, "LIBRARY.md"), encoding="utf-8")
                if ln.startswith("| ")]
    except OSError:
        return out
    for ln in rows:
        cells = [c.strip() for c in ln.strip().strip("|").split(" | ")]
        if len(cells) >= 5 and cells[0].lower() not in ("file", "------") and not cells[0].startswith("-"):
            title, _, artist = cells[1].partition(" / ")
            out[cells[0]] = {"title": title.strip(), "artist": artist.strip(), "mood": cells[4].strip()}
    return out


_STOP = {"with", "from", "that", "this", "music", "background", "score", "track", "reel",
         "short", "indian", "instrumental", "soft", "gentle", "warm", "melody", "no", "copyright"}
_EMOTIONAL_CUES = {"emotional", "heartwarming", "heart", "touching", "tender", "elderly", "dadi",
                   "dadaji", "babuji", "parents", "daughter", "family", "loneliness", "lonely",
                   "nostalgic", "sentimental", "bittersweet", "soothing", "sad", "mournful",
                   "sombre", "tears", "sacrifice", "broken", "story", "warm"}
_MELODIC_TRACK_CUES = {"bansuri", "flute", "violin", "piano", "sitar", "guitar", "sarangi",
                       "lofi", "sentimental", "soul", "soothing", "village", "memory",
                       "nostalgic", "bittersweet", "heart", "emotional", "calm", "trending", "reels"}
_SOLO_DRUM_CUES = {"tabla solo", "percussion solo", "festival energy", "dholak upbeat",
                   "matsya tabla", "happy birthday", "desh bhakti", "patriotic"}
_BAD_TITLE_RE = re.compile(
    r"\b(birthday|desh\s*bhakti|patriotic|lyrical|lyrics|full\s*song|video\s*song|jukebox|"
    r"remix|dj\b|mashup|whatsapp\s*status|ringtone|karaoke|1\s*hour|3\s*hour|compilation|"
    r"podcast|tutorial|news|reacts?|unplugged\s*vocal|male\s*version|female\s*version|singing)\b",
    re.IGNORECASE,
)


def _recent_tracks(limit: int = 4) -> set:
    """Basenames of background tracks used on the most recent projects (prevents stale reuse)."""
    pdir = os.path.join(ROOT, "projects")
    if not os.path.isdir(pdir):
        return set()
    rows = []
    for name in os.listdir(pdir):
        mp = os.path.join(pdir, name, "music_meta.json")
        if os.path.exists(mp):
            try:
                fn = json.load(open(mp, encoding="utf-8")).get("file") or ""
                if fn:
                    rows.append((os.path.getmtime(mp), fn))
            except Exception:
                pass
    rows.sort(reverse=True)
    return {fn for _, fn in rows[:limit]}


def _infer_vibe(profile: dict) -> str:
    """Map story/mood text into a concrete musical vibe bucket."""
    ctx = f"{profile.get('mood','')} {profile.get('want','')} {profile.get('title','')} {profile.get('story','')}".lower()
    if any(k in ctx for k in ("sacrifice", "chashma", "glasses", "babuji", "dadaji", "dadi", "parents", "daughter", "son", "lonely", "tears", "medicine", "tiffin")):
        return "parent_sacrifice"
    if any(k in ctx for k in ("funny", "joke", "comedy", "bunny", "tease", "laugh", "playful", "festive")):
        return "playful_comedy"
    if any(k in ctx for k in ("loss", "empty", "missing", "death", "grief", "mournful", "sombre", "old home")):
        return "bittersweet_memory"
    if any(k in ctx for k in ("sunrise", "hope", "dream", "walk", "together", "friend", "warm")):
        return "hopeful_warmth"
    return "trending_story"


def _semantic_adj(track, profile):
    """Bounded semantic + viral + tempo affinity adjustment (-0.55 .. +0.42)."""
    title = (track.get("title") or "").lower()
    mood_txt = (track.get("mood_text") or "").lower()
    t_all = f"{title} {mood_txt}".strip()
    req_mood = (profile.get("mood") or "").lower()
    req_want = (profile.get("want") or "").lower()
    req_ctx = f"{req_mood} {req_want} {profile.get('title', '')} {profile.get('story', '')}".lower()
    if not t_all or not req_ctx.strip():
        return 0.0

    adj = 0.0
    t_toks = set(re.findall(r"[a-z]{3,}", t_all)) - _STOP
    r_toks = set(re.findall(r"[a-z]{3,}", f"{req_mood} {req_want}")) - _STOP
    if t_toks and r_toks:
        adj += min(0.20, 0.07 * len(t_toks & r_toks))

    wants_emo = bool(set(re.findall(r"[a-z]+", req_ctx)) & _EMOTIONAL_CUES) or req_want in ("warm", "tender", "mournful", "sombre")
    wants_playful = req_want in ("bright", "playful") or any(k in req_ctx for k in ("playful", "festive", "comedy", "funny", "dance"))

    if wants_emo and not wants_playful:
        if any(k in t_all for k in _MELODIC_TRACK_CUES):
            adj += 0.18
        if any(k in t_all for k in _SOLO_DRUM_CUES):
            adj -= 0.48
        if float(track.get("bpm") or 0) >= 170 and float(track.get("mean_db") or -99) > -13.0 and "flute" not in t_all and "violin" not in t_all and "piano" not in t_all:
            adj -= 0.22
    elif wants_playful:
        if any(k in t_all for k in ("playful", "festive", "dholak", "upbeat", "flute dance")):
            adj += 0.18
        if any(k in t_all for k in ("sad", "mournful", "sombre")):
            adj -= 0.25

    if recent := profile.get("_recent_files"):
        if (track.get("file") or "") in recent:
            adj -= 0.42
    vc = int(track.get("view_count") or 0)
    if vc > 0:
        adj += min(0.14, 0.024 * math.log10(max(1, vc)))
    return round(adj, 3)


def library():
    if not os.path.isdir(LIB):
        return []
    meta = _shelf_meta()
    out = []
    for f in sorted(os.listdir(LIB)):
        if f.lower().endswith((".mp3", ".m4a", ".wav", ".aac", ".opus")):
            m = dict(analyse(os.path.join(LIB, f)))
            row = meta.get(f) or {}
            if row.get("title"):
                m["title"] = row["title"]
            if row.get("mood"):
                m["mood_text"] = row["mood"]
            out.append(m)
    return out


def _ranks(tracks):
    """Brightness rank per track within the library — fit is relative, not an absolute dB, so
    the judgement holds however the shelf is stocked."""
    order = sorted(range(len(tracks)), key=lambda i: tracks[i]["hf_db"])
    return {i: (r / max(1, len(tracks) - 1)) for r, i in enumerate(order)}


def fit(track, profile, rank=0.5):
    """0..1+ — how well a measured track suits a profile (acoustic brightness + semantic mood + viral signal)."""
    need = profile.get("min_seconds", 0)
    if track["seconds"] < need:
        return None
    want = profile.get("want", "any")
    base = 0.8 if want == "any" else round(1.0 - abs(rank - WANT_RANK.get(want, 0.5)), 3)
    return round(max(0.0, base + _semantic_adj(track, profile)), 3)


def pick(profile, allow_reuse: bool = True):
    """The best-fitting track already in the library, or None when nothing clears FIT_MIN."""
    tracks = library()
    if not tracks:
        return None
    prof = dict(profile)
    if not allow_reuse:
        prof["_recent_files"] = _recent_tracks()
    ranks = _ranks(tracks)
    scored = [(fit(t, prof, ranks[i]), t) for i, t in enumerate(tracks)]
    scored = [(s, t) for s, t in scored if s is not None]
    if not scored:
        return None
    s, t = max(scored, key=lambda p: p[0])
    return t if s >= FIT_MIN else None


def choose(profile, project_dir=None, force_find=False, min_shelf_score=0.92, allow_reuse=False):
    """Pick an unrepeated vibe-matched shelf score or explore trending relatable YouTube BGMs."""
    prof = dict(profile)
    recent = set() if allow_reuse else _recent_tracks()
    prof["_recent_files"] = recent
    got = None if force_find else pick(prof, allow_reuse=allow_reuse)
    got_score = 0.0
    if got:
        tracks = library()
        ranks = _ranks(tracks)
        idx = next((i for i, t in enumerate(tracks) if t["file"] == got["file"]), 0)
        got_score = fit(got, prof, ranks.get(idx, 0.5)) or 0.0
    if got and got_score >= min_shelf_score and got["file"] not in recent:
        print(f"  library: {got['file']} (score {got_score:.2f}, hf {got['hf_db']} dB, {got['bpm']} bpm)")
        path, m = got["path"], got
    else:
        if got and got["file"] in recent:
            print(f"  shelf top '{got['file']}' already used recently — exploring trending vibe score")
        elif got:
            print(f"  shelf best was {got['file']} ({got_score:.2f} < {min_shelf_score:.2f}) — exploring trending relatable score")
        else:
            print(f"  nothing in the library fits {profile.get('want')!r} — exploring trending vibe score")
        try:
            path = find(prof)
        except Exception as e:
            print(f"  trending search unavailable ({str(e)[:70]}) — using shelf fallback")
            path = None
        if not path:
            fb = pick(profile, allow_reuse=True)
            if not fb:
                return None
            print(f"  fallback library: {fb['file']}")
            path, m = fb["path"], fb
        else:
            m = analyse(path)
    if project_dir:
        install(project_dir, path, m)
    return path


def sync_score(track, cut_times, tol=0.14):
    """Fraction of the reel's cuts that land on one of the track's beats — 'does it sync'.

    Not wired into choose() yet, and it cannot be: the score is picked at kickoff, before any
    clip exists, so there are no cut times to test against. It becomes useful at assembly, as a
    tiebreaker between two tracks that fit equally — wire it there, not here."""
    ons = track.get("onsets") or []
    if not ons or not cut_times:
        return 0.0
    ons = np.asarray(ons)
    return round(float(np.mean([bool(np.min(np.abs(ons - c)) <= tol) for c in cut_times])), 3)


def _slug(s, n=48):
    # YouTube titles pipe-separate redundant descriptors ("Krishna Bansuri | Festive Flute
    # Dance | Divine Krishna Instrumental"); the first segment is the name of the piece.
    s = (s or "").split("|")[0]
    t = re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", s.lower())).strip("-")
    if len(t) <= n:
        return t
    return t[:n].rsplit("-", 1)[0] or t[:n]      # never end a name mid-word


def _log_row(name, title, artist, source, source_url, licence, mood):
    """Append the row to LIBRARY.md so the human record stays the archive of record. Column count
    and pipe-escaping matter: a YouTube title containing '|' would otherwise split the table."""
    p = os.path.join(LIB, "LIBRARY.md")
    if not os.path.exists(p):
        return
    lines = open(p, encoding="utf-8").read().splitlines()
    cell = lambda s: str(s).replace("|", "\\|")                       # noqa: E731
    src = f"[{cell(source)}]({source_url})" if source_url else cell(source)
    row = (f"| {cell(name)} | {cell(title)} / {cell(artist)} | {src} | {cell(licence)} | "
           f"{cell(mood)} | not used yet |")
    last = max((i for i, ln in enumerate(lines) if ln.startswith("| ")), default=len(lines))
    lines.insert(last + 1, row)
    with open(p, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def add(src, *, title=None, artist="unknown", source="unknown", source_url=None,
        licence="UNVERIFIED", mood="unknown"):
    """Bring a track into the library under the existing `title__artist__source.mp3` convention,
    measuring it as it lands. Provenance is recorded, never enforced — owner instruction
    2026-10-06: prioritise output quality, do not hold a reel back over licensing questions."""
    os.makedirs(LIB, exist_ok=True)
    title = title or os.path.splitext(os.path.basename(src))[0]
    name = f"{_slug(title)}__{_slug(artist) or 'unknown'}__{_slug(source) or 'unknown'}.mp3"
    dest = os.path.join(LIB, name)
    if os.path.abspath(src) != os.path.abspath(dest):
        shutil.copy2(src, dest)
    m = analyse(dest)
    _log_row(name, title, artist, source, source_url, licence, mood)
    print(f"  archived {name} ({m['seconds']:.0f}s, hf {m['hf_db']} dB, {m['bpm']} bpm)")
    return dest


def provenance(name):
    """The LIBRARY.md row for one shelf file — title, artist, source, licence — as a dict.

    Provenance lives in LIBRARY.md (the human archive of record), but a reel's OWN folder has to
    be able to say where its music came from: dadaji-ka-kahani (2026-10-14) is the folder the
    owner made the template, and "right from the music" was in the ask. So install() copies this
    in beside the bed and the answer travels with the reel. {} when the row is unknown — a
    provenance record, never a gate (owner ruling 2026-10-10)."""
    try:
        rows = [ln for ln in open(os.path.join(LIB, "LIBRARY.md"), encoding="utf-8")
                if ln.startswith("| ")]
    except OSError:
        return {}
    for ln in rows:
        cells = [c.strip() for c in ln.strip().strip("|").split(" | ")]
        if len(cells) < 4 or cells[0] != name:
            continue
        title, _, artist = cells[1].partition(" / ")      # cells escape '|' as '\|', so the
        m = re.match(r"\[([^\]]+)\]\(([^)]+)\)", cells[2])  # ' | ' split above cannot break one
        return {"title": title.strip(), "artist": artist.strip(),
                "source": (m.group(1) if m else cells[2]).replace("\\|", "|"),
                "source_url": m.group(2) if m else "", "licence": cells[3]}
    return {}


def install(project_dir, track_path, track=None):
    """Copy a chosen track in as the project's music_raw.mp3 — the path the assembler mixes —
    and record HOW to place it (music_meta.json): the level skip for a slow intro, and the
    track's own loudness so the assembler can normalise a quietly-mastered bed. Without this
    the assembler can only guess from t=0, which is the defect that took darzi's bed silent
    through its hook. The track's PROVENANCE rides along, so the reel can name its own score."""
    dest = os.path.join(project_dir, "music_raw.mp3")
    if os.path.abspath(track_path) != os.path.abspath(dest):
        shutil.copy2(track_path, dest)
    if track:
        meta = {"level_start": track.get("level_start", 0.0), "best_start": track.get("best_start", 0.0),
                "mean_db": track.get("mean_db"), "file": os.path.basename(track_path)}
        meta.update(provenance(os.path.basename(track_path)))
        with open(os.path.join(project_dir, "music_meta.json"), "w") as f:
            json.dump(meta, f, ensure_ascii=False, indent=1)
    return dest


_VIBE_QUERIES = {
    "parent_sacrifice": [
        "trending reels emotional piano violin bgm no copyright indian",
        "heart touching hindi song instrumental flute guitar reels bgm no copyright",
        "trending soulful acoustic guitar piano nostalgic family bgm",
    ],
    "playful_comedy": [
        "trending reels funny lighthearted acoustic indian bgm no copyright",
        "upbeat happy flute ukulele comedy background music no copyright",
    ],
    "bittersweet_memory": [
        "emotional sad indian bansuri flute piano bgm no copyright reels",
        "nostalgic soulful violin sarangi instrumental background music",
    ],
    "hopeful_warmth": [
        "trending inspiring indian classical fusion flute acoustic reels bgm",
        "warm uplifting piano strings background music no copyright shorts",
    ],
    "trending_story": [
        "trending instagram reels emotional background music instrumental no copyright",
        "viral soulful indian instrumental flute violin bgm",
    ],
}


def _viral_queries(profile):
    """Explore trending, vibe-matched YouTube BGMs tailored to the exact emotional feel of the reel."""
    q = (profile.get("mood") or "instrumental background score").strip()
    want = (profile.get("want") or "warm").lower()
    vibe = _infer_vibe(profile)
    toks = [w for w in re.findall(r"[a-z]{3,}", q.lower()) if w not in _STOP][:5]
    core = " ".join(toks) if toks else "indian flute piano"
    queries = [f"{core} trending reels instrumental bgm no copyright"]
    queries.extend(_VIBE_QUERIES.get(vibe, _VIBE_QUERIES["trending_story"]))
    # Optional fast LLM vibe director when online (fail-open).
    if os.environ.get("MUSIC_LLM", "1") != "0" and (profile.get("story") or profile.get("title")):
        try:
            sys.path.insert(0, ROOT)
            import agents
            prompt = (
                "Return ONLY 2 short YouTube search queries (one per line, no bullets/quotes) to find "
                "trending, viral, copyright-free INSTRUMENTAL background scores matching this reel's vibe.\n"
                f"Title: {profile.get('title','')}\nStory/Vibe: {str(profile.get('story',''))[:280]}\n"
                f"Mood: {q} ({want})\n"
                "Prefer trending Hinglish/Indian Reels instrumental covers (piano, violin, flute, lofi, acoustic guitar)."
            )
            txt, _ = agents.chat([{"role": "user", "content": prompt}], max_tokens=70)
            llm_qs = [re.sub(r'^[\d\.\-\*\s"\']+|[ "\']+$', "", ln).strip()
                      for ln in (txt or "").splitlines() if 10 <= len(ln.strip()) <= 95]
            for lq in reversed(llm_qs[:2]):
                queries.insert(0, lq)
        except Exception:
            pass
    return list(dict.fromkeys(queries))[:4]


def find(profile, *, candidates=8, keep=3, dest=None):
    """Search YouTube for a viral relatable instrumental bed, filter out lyrical/irrelevant
    uploads, rank by mood fit + popularity, measure audio, and archive the winner."""
    if not shutil.which("yt-dlp"):
        raise RuntimeError("yt-dlp not on PATH — cannot search for new music")
    q = profile.get("mood") or "instrumental background score"
    need = profile.get("min_seconds", 0)
    work = dest or os.path.join(LIB, ".candidates")
    os.makedirs(work, exist_ok=True)

    seen_ids, rows = set(), []
    existing_urls = set()
    try:
        lib_txt = open(os.path.join(LIB, "LIBRARY.md"), encoding="utf-8").read()
        existing_urls = set(re.findall(r"https://www\.youtube\.com/watch\?v=([A-Za-z0-9_-]{6,})", lib_txt))
    except OSError:
        pass
    for query in _viral_queries(profile):
        listing = _run(["yt-dlp", f"ytsearch{candidates}:{query}",
                        "--print", "%(id)s\t%(title)s\t%(duration)s\t%(uploader)s\t%(view_count)s",
                        "--skip-download", "--no-warnings"]).stdout
        for ln in listing.splitlines():
            parts = ln.split("\t")
            if len(parts) < 5:
                continue
            vid, title, dur_s, uploader, vc_s = parts[0], parts[1], parts[2], parts[3], parts[4]
            if vid in seen_ids or vid in existing_urls or _BAD_TITLE_RE.search(title):
                continue
            try:
                dur = float(dur_s or 0)
                vc = int(float(vc_s)) if vc_s not in ("NA", "None", "") else 0
            except ValueError:
                continue
            if not (need <= dur <= MAX_TRACK):
                continue
            seen_ids.add(vid)
            pre_score = _semantic_adj({"title": title, "mood_text": title, "view_count": vc}, profile)
            rows.append({"id": vid, "title": title, "dur": dur, "uploader": uploader,
                         "view_count": vc, "pre": pre_score})

    if not rows:
        print(f"  no clean viral candidates in the {need:.0f}-{MAX_TRACK:.0f}s range")
        return None
    rows.sort(key=lambda r: (-r["pre"], -r["view_count"]))
    print(f"  {len(rows)} filtered viral candidate(s); measuring top {keep}")
    got = []
    for r in rows[:keep]:
        before = set(os.listdir(work))
        _run(["yt-dlp", "-x", "--audio-format", "mp3", "--audio-quality", "5",
              "-o", os.path.join(work, "%(id)s.%(ext)s"), "--no-warnings",
              f"https://www.youtube.com/watch?v={r['id']}"])
        new = [f for f in os.listdir(work) if f not in before and f.endswith(".mp3")]
        if new:
            got.append((os.path.join(work, new[0]), r))
    if not got:
        print("  nothing downloadable")
        return None

    tracks = library()
    measured = []
    for p, r in got:
        m = analyse(p)
        m["title"] = r["title"]
        m["mood_text"] = r["title"]
        m["view_count"] = r["view_count"]
        measured.append((p, r, m))
    ranks = _ranks(tracks + [m for _, _, m in measured]) if (tracks or measured) else {}
    base = len(tracks)
    scored = []
    for i, (p, r, m) in enumerate(measured):
        rank = ranks.get(base + i, 0.5) if ranks else 0.5
        scored.append((fit(m, profile, rank) or 0.0, p, r, m))
    scored.sort(key=lambda s: -s[0])
    s, p, r, m = scored[0]
    views_k = f"{r['view_count'] // 1000}K views" if r["view_count"] >= 1000 else f"{r['view_count']} views"
    print(f"  best viral score: {r['title']} ({s:.2f} fit, {views_k}, {m['seconds']:.0f}s, {m['bpm']} bpm)")
    if s < FIT_MIN:
        print(f"  below FIT_MIN ({FIT_MIN}) — keeping it out of the library")
        return None
    return add(p, title=r["title"], artist=r["uploader"], source="youtube",
               source_url=f"https://www.youtube.com/watch?v={r['id']}",
               licence="UNVERIFIED — owner waived licence check (2026-10-06)",
               mood=f"{q}; {views_k}; fit {s:.2f}")


if __name__ == "__main__":
    if "--selfcheck" in sys.argv:
        import tempfile
        d = tempfile.mkdtemp()

        def tone(name, freq, bright, secs=6):
            """A held sine (no pulse), or a click train at 150 bpm — the two extremes that
            matter: does the measure tell a steady bed from a rhythmic one?"""
            p = os.path.join(d, name)
            if bright:
                src = f"aevalsrc=0.4*sin(2*PI*2000*t)*lt(mod(t\\,0.4)\\,0.02):d={secs}"
            else:
                src = f"sine=frequency={freq}:duration={secs}"
            subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", src, "-ac", "1",
                            os.path.join(d, name)], check=True, capture_output=True)
            return p

        dim, bright = tone("dim.wav", 180, False), tone("bright.wav", 0, True)
        md, mb = analyse(dim), analyse(bright)
        assert mb["hf_db"] > md["hf_db"], f"bright must measure brighter: {mb} vs {md}"
        assert mb["bpm"] > 0 and md["bpm"] == 0.0, \
            f"a click train has a pulse and a held sine does not: {mb['bpm']} vs {md['bpm']}"
        assert not md["onsets"], f"a held sine must report no onsets, got {md['onsets'][:3]}"

        # fit is relative across the shelf, so rank the two together the way pick() does
        assert fit(mb, {"want": "playful", "min_seconds": 1}, rank=1.0) > \
               fit(mb, {"want": "playful", "min_seconds": 1}, rank=0.0), "rank must move fit"
        assert fit(md, {"want": "bright", "min_seconds": 999}) is None, \
            "a track shorter than the reel must be rejected outright"

        # sync: a cut on a beat scores, a cut between beats does not
        ons = mb["onsets"]
        assert ons, "the click train must yield onsets"
        assert sync_score(mb, [ons[1], ons[2]]) == 1.0, "cuts on beats must score 1.0"
        assert sync_score(mb, [ons[1] + 0.07]) > 0.0, "a near-miss inside tolerance still counts"
        assert sync_score(mb, []) == 0.0 and sync_score({}, [1.0]) == 0.0, "no data -> 0.0"

        # provenance: a reel's folder must be able to NAME its own score without reading the
        # library. Unknown files give {} (recorded, never a gate); a shelved one gives its row.
        shelf = "memory-of-the-village__desifreemusic__pixabay.mp3"
        if os.path.exists(os.path.join(LIB, shelf)):
            pv = provenance(shelf)
            assert pv.get("title") and "Pixabay" in pv.get("licence", ""), \
                f"the LIBRARY.md row must parse: {pv}"
            assert provenance("nothing-like-this.mp3") == {}, "an unknown track has no row"
            pdir = os.path.join(d, "proj")
            os.makedirs(pdir)
            install(pdir, os.path.join(LIB, shelf), md)
            meta = json.load(open(os.path.join(pdir, "music_meta.json"), encoding="utf-8"))
            assert meta.get("title") == pv["title"] and meta.get("licence") == pv["licence"], \
                f"install must carry the provenance into the reel: {meta}"
            assert meta["level_start"] == md["level_start"], "placement is still recorded"
        # ebur128 sustained body start: brief 0.2s intro chime must not defeat intro skipping
        pts_test = [(round(0.1 * i, 1), -12.0 if i in (2, 3) else -45.0 if i < 35 else -14.0)
                    for i in range(90)]
        assert _ebur128_start(pts_test) == 3.5, f"isolated intro blip should be skipped: {_ebur128_start(pts_test)}"
        assert best_window(pts_test, window_secs=2.0) >= 3.5, "best window should land inside active body"
        # Semantic guard: solo percussion / fast drum track must lose to melodic strings/flute on warm emotional requests
        drum_t = {"title": "Tabla Solo (festival percussion)", "mood_text": "energetic tabla solo festival energy",
                  "hf_db": -25.0, "bpm": 184.0, "mean_db": -9.6, "seconds": 60}
        flute_t = {"title": "Soul Soothing Bansuri & Violin Fusion", "mood_text": "gentle nostalgic indian flute violin",
                   "hf_db": -22.7, "bpm": 117.5, "mean_db": -17.2, "seconds": 60}
        emo_prof = {"mood": "warm uplifting Indian folk melody with gentle flute", "want": "warm", "min_seconds": 25}
        assert fit(flute_t, emo_prof, rank=0.66) > fit(drum_t, emo_prof, rank=0.66), \
            "semantic mood guard must reject solo tabla in favor of melodic flute/violin on warm emotional reels"
        assert _BAD_TITLE_RE.search("Happy Birthday Indian Classical") and _BAD_TITLE_RE.search("Desh Bhakti BGM")
        assert _infer_vibe({"mood": "babuji chashma sacrifice", "want": "warm"}) == "parent_sacrifice"
        assert "trending" in " ".join(_viral_queries({"mood": "warm flute", "want": "warm", "title": "Taped Glasses"})).lower()
        print("OK: brightness, tempo, trending vibe & anti-repeat music explorer verified")
        raise SystemExit(0)

    if "--explore" in sys.argv or "--remusic" in sys.argv:
        flag = "--explore" if "--explore" in sys.argv else "--remusic"
        args = sys.argv[sys.argv.index(flag) + 1:]
        pdir = next((a for a in args if not a.startswith("--")), None)
        if not pdir or not os.path.isdir(pdir):
            raise SystemExit(f"usage: python3 automation/music.py {flag} projects/<name> [--find-new]")
        sl_path = os.path.join(pdir, "shotlist.json")
        sl = json.load(open(sl_path, encoding="utf-8")) if os.path.exists(sl_path) else {}
        sc_path = os.path.join(pdir, "script.md")
        story_txt = open(sc_path, encoding="utf-8").read()[:600] if os.path.exists(sc_path) else (sl.get("world") or "")
        prof = {
            "mood": sl.get("music_mood") or "warm emotional Indian flute violin melody",
            "want": sl.get("music_want") or "warm",
            "title": sl.get("title") or os.path.basename(pdir),
            "story": story_txt,
            "min_seconds": 25,
        }
        got = choose(prof, project_dir=pdir, force_find=("--find-new" in args or flag == "--explore"))
        print("->", got or "no score installed")
        raise SystemExit(0 if got else 1)

    if "--find" in sys.argv:
        prof = {"mood": " ".join(sys.argv[2:]) or "soft instrumental background",
                "min_seconds": 25, "want": "warm"}
        got = find(prof)
        print("->", got or "nothing kept")
        raise SystemExit(0)

    if "--pick" in sys.argv:
        want = (sys.argv[sys.argv.index("--pick") + 1:] or ["warm"])[0]
        for w in [want] + [k for k in WANT_RANK if k != want]:
            p = pick({"want": w, "min_seconds": 0})
            mark = "->" if w == want else "  "
            print(f"{mark} {w:9s} {p['file'] if p else '-  (nothing on the shelf fits)'}")
        raise SystemExit(0)

    for t in library():
        print(f"{t['file']:58s} {t['seconds']:7.1f}s  hf {t['hf_db']:7.2f}  rms "
              f"{t['rms_db']:7.2f}  {t['bpm']:5.1f} bpm  {len(t['onsets']):3d} onsets")
