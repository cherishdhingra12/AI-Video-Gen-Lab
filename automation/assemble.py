"""assemble.py — the ONE assembler. clips -> a finished reel, with nothing hand-tuned per video.

Replaces the copy-per-video craft scripts (`projects/*/assemble_veo.py`). What it does:

  * joins the clips with cross-dissolves (a reel whose motif wants hard cuts sets XFADE=0)
  * finds the logo the site baked into the frame and inpaints it away, whatever site that was
  * adds the caption cards, each one PLACED by `caption.find_empty_band` over the frames it
    actually covers — the card goes where there is no face and no busy detail
  * lays an instrumental bed UNDER the clips' own audio
  * verifies the result actually plays, and heals the encode if it does not

It adds **no voiceover**: narration comes out of the generated clips (WAVELENGTH.md §3).

    python3 assemble.py projects/<name>
    XFADE=0 python3 assemble.py projects/<name>         # hard cuts

Cards come from an optional `captions.json` in the project:

    {"font": "rounded"|"serif",
     "hook":  {"lines": ["..."]},
     "moral": {"lines": ["..."]},
     "cta":   {"lines": ["..."]}}

Language follows WAVELENGTH.md: Devanagari or Roman Hinglish, whichever reads better.
"""
import glob
import json
import os
import re
import subprocess
import sys
import tempfile

import numpy as np
from PIL import Image, ImageFilter

_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_DIR)
sys.path.insert(0, _DIR)

import caption                                                   # noqa: E402
import music as musiclib                                      # noqa: E402

W, H = 720, 1280                             # the 9:16 canvas every clip is fitted onto
FIT = f"scale={W}:{H}:force_original_aspect_ratio=decrease," \
      f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=black"

# Every free site burns a small logo into the frame. It is the SAME mark in the SAME place for
# every clip of one reel (the fleet fails a whole reel over to the next site, never one clip) and
# the same overlay in every frame of it — which makes it FINDABLE instead of hard-coded: a static
# semi-transparent overlay compresses a pixel's temporal range by (1-alpha), so it sits in the
# range image as a dark blob of the mark's own shape. This replaces a box measured for one site
# only, which on another site smudged an innocent 72x74 patch while that site's own mark — a
# different place, a different size — survived untouched.
WM_ROI = (0.72, 0.78)      # x,y fraction: a baked logo lives in the bottom-right corner
WM_MIN_A = 0.12            # peak alpha below this = no mark, leave the clip alone
WM_MAX_PX = 4000           # a logo is small; a bigger "blob" is scene content, not an overlay
WM_FLAT = 0.45             # alpha inside the blob must be one flat plate, not an object's shading
WM_SHAPE = 0.5             # and it must be compact — reject tall vertical wall stripes
WM_MAX_RATIO = 3.5         # horizontal corner wordmarks (e.g. "Veo" ~ 2.5:1)

MUS_VOL = float(os.environ.get("MUS_VOL", "0.30"))
# Where a bed should sit IN THE MIX (dBFS), not a fixed multiplier: MUS_VOL=0.30 under the fleet's
# tracks (mastered near -21 dB) landed them near -31.5, so that is the target a bed is normalised
# to — a quietly-mastered track is lifted to it instead of landing doubly quiet. The gain is
# clamped, so an oddly-mastered track is nudged rather than blown up or buried.
BED_TARGET_DB = float(os.environ.get("BED_TARGET_DB", "-31.5"))
TAIL_FADE = float(os.environ.get("TAIL_FADE", "0.50"))
# Pace the whole reel. Generated motion often runs a touch slower than life, and 1.0833x maps
# 24 fps -> exact 26 fps 1:1 cadence with zero frame-duplication judder (WAVELENGTH.md §5).
# Video and audio are sped by the SAME factor, so lip-sync stays locked; atempo preserves pitch.
SPEED = float(os.environ.get("SPEED", "1.0"))
HOUSE_SPEED = float(os.environ.get("HOUSE_SPEED", "1.0833"))
CARD_STYLE = dict(size=36, color="#FFFFFF", bg="radial")
CARD_WIDTH = int(os.environ.get("CARD_WIDTH", "600"))
BURNED_SUBS = os.environ.get("BURNED_SUBS", "1") != "0"

# Vocal clarity & color grading (FFmpeg-native, deterministic, zero-latency).
# Applied only to clips detected as speaking (_has_voice), keeping wordless ambience intact.
VOICE_CLARITY = os.environ.get("VOICE_CLARITY", "1") != "0"
VOICE_CLARITY_AF = (
    "highpass=f=80,equalizer=f=220:t=q:w=1.4:g=-2,"
    "equalizer=f=3200:t=q:w=1.1:g=2.5,"
    "acompressor=threshold=-20dB:ratio=2.5:attack=10:release=100:makeup=1.5"
)

COLOR_GRADES = {
    "cinematic_warm": (
        "colorbalance=rs=0.05:gs=0.01:bs=-0.04:rh=0.04:gh=0.01:bh=-0.03,"
        "curves=all='0/0.02 0.25/0.24 0.5/0.50 0.75/0.77 1/0.98',"
        "eq=contrast=1.04:saturation=1.08"
    ),
    "bright_clean": (
        "curves=all='0/0.03 0.25/0.28 0.5/0.53 0.75/0.78 1/1.0',"
        "eq=contrast=1.02:saturation=1.10:brightness=0.015"
    ),
    "cinematic_cool": (
        "colorbalance=rs=-0.02:gs=-0.02:bs=0.06:rh=0.04:gh=-0.01:bh=-0.04,"
        "eq=contrast=1.05:saturation=1.04"
    ),
    "vintage_film": (
        "colorbalance=rs=0.07:gs=0.03:bs=-0.04:rm=0.03:bh=-0.02,"
        "curves=all='0/0.05 0.25/0.25 0.5/0.50 0.75/0.74 1/0.94',"
        "eq=saturation=0.84:contrast=0.96"
    ),
}

# The edit is ONE span per clip, anchored on the voice (owner rule 2026-10-11: "start the video a
# little late ... a little bit before the vocals and a little bit after the vocals"). What this
# replaced returned the complement of every silence — 2-4 windows per clip — and spliced the
# picture at each seam; nine splices across five clips is what the owner saw as "very abrupt
# back-to-back cuts". Nothing inside the span is cut, however silent it measures: the picture
# decides that, not the sound, and measured on the dadi reel the "silent" hole in clip_000 is
# three seconds of her smiling straight at camera. TRIM=0 disables all of it.
TRIM = os.environ.get("TRIM", "1") != "0"
TRIM_DB = -35
PRE = float(os.environ.get("PRE", "0.42"))       # the beat kept before the first spoken line
POST = float(os.environ.get("POST", "0.35"))     # ... and after the last one
SILENT_BEAT_MAX = float(os.environ.get("SILENT_BEAT_MAX", "3.2"))  # cap >5.5s silent B-roll beats
# 250-3500 Hz carries a human voice; a clip's own dynamic range in that band says whether it
# SPEAKS. The dadi reel measured 26.1-39.9 dB on its four spoken clips and 16.5 on the wordless
# sunrise sweep — and level alone cannot tell them apart, because the sweep's ambience bridges a
# -35dB silence gate and its loud fraction matches a spoken clip's.
#
# RAISED from 20 to 30 dB (2026-10-22). Measured on the dadi reel's six clips, the split is not
# marginal: the three SPEAKING clips ran 36.2 / 40.5 / 47.5 dB and the three WORDLESS ones
# 12.9 / 24.0 / 24.1. At the old 20 dB gate the courtyard (24.0) and the pull-back (24.1) both
# counted as SPEAKING, so the sound was allowed to trim them — and it cut the courtyard clip to
# 2.93s, which DELETED the framed photograph appearing on the wall at 6.5-9.8s, the exact beat
# the hook card names ("फिर दीवार पर एक फ़ोटो दिखी"). A clip with no voice must never be cut by
# the sound (WAVELENGTH §5), so the gate has to sit in the measured GAP, not at its edge.
VOICE_RANGE = float(os.environ.get("VOICE_RANGE", "28"))


def _run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def _silences(p):
    """The quiet windows of an audio file: [(start, end)] at TRIM_DB. The signal the whole
    trim/gap layer is built on — a silence is a fact about the sound, not an edit decision."""
    out = _run(["ffmpeg", "-hide_banner", "-i", p, "-af",
                f"silencedetect=noise={TRIM_DB}dB:d=0.30", "-f", "null", "-"]).stderr
    st = [float(m) for m in re.findall(r"silence_start: ([\d.]+)", out)]
    en = [float(m) for m in re.findall(r"silence_end: ([\d.]+)", out)]
    return list(zip(st, en))


def _merge(sil, bridge=0.50):
    """Silences with less than `bridge` of sound between them are ONE hole. Measured on clip_002,
    the sounds this bridges over are 19-29 dB below that clip's own line — room tone and creaks,
    not words. ponytail: a genuinely short (sub-0.5s) word spoken in a quiet passage would be
    bridged away with them; the fix is a level-aware bridge, and it needs a second clip that
    actually has one."""
    out = []
    for s, e in sil:
        if out and s - out[-1][1] <= bridge:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [(s, e) for s, e in out]


def _src_fps(path):
    """Exact rational or rounded source frame rate of a clip (default 24 on probe error)."""
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                        "-show_entries", "stream=r_frame_rate", "-of", "csv=p=0", path],
                       capture_output=True, text=True).stdout.strip()
    if "/" in r:
        a, b = r.split("/", 1)
        try:
            return round(float(a) / float(b))
        except (ValueError, ZeroDivisionError):
            pass
    try:
        return round(float(r)) if r else 24
    except ValueError:
        return 24


def _has_voice(p):
    """Does this clip SPEAK? Answered by dynamic range in the voice band (0.1s windows), with an
    ASR fallback when soft-spoken Veo dialogue sits between 18 dB and VOICE_RANGE."""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", p, "-af",
                          "highpass=f=250,lowpass=f=3500", "-f", "s16le", "-ac", "1", "-ar",
                          "16000", "-"], capture_output=True).stdout
    a = np.frombuffer(raw, "<i2").astype(np.float32) / 32768.0
    n, k = 1600, len(raw) // 2 // 1600                 # 0.1s windows at 16kHz
    if k < 5:
        return False
    db = 20 * np.log10(np.sqrt((a[:k * n].reshape(k, n) ** 2).mean(1)) + 1e-12)
    vr = float(np.percentile(db, 95) - np.percentile(db, 10))
    if vr >= VOICE_RANGE:
        return True
    if vr >= 18.0:
        segs = _transcribe(p)
        words = [w for s in (segs or []) for w in (s.get("text") or "").split()]
        if len(words) >= 3 and len(set(words)) / len(words) >= 0.35:
            return True
    return False


def _voiced_mask_16k(p):
    """Return (0.05s bin duration, per-bin voice-band dB array, threshold dB) or (0.05, None, -40.0)."""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", p, "-af",
                          "highpass=f=250,lowpass=f=3500", "-f", "s16le", "-ac", "1", "-ar",
                          "16000", "-"], capture_output=True).stdout
    a = np.frombuffer(raw, "<i2").astype(np.float32) / 32768.0
    step = 800  # 0.05s at 16kHz
    k = len(a) // step
    if k < 4:
        return 0.05, None, -40.0
    db = 20 * np.log10(np.sqrt((a[:k * step].reshape(k, step) ** 2).mean(1)) + 1e-12)
    thr = max(-42.0, float(np.percentile(db, 95)) - 18.0)
    return 0.05, db, thr


def _clamp_tokens(clip_path: str, tokens: list) -> list:
    """Clamp Whisper words that stretch over long internal silences (e.g. a 4.5s silent walk)."""
    if not tokens:
        return tokens
    bin_s, db, thr = _voiced_mask_16k(clip_path)
    if db is None:
        return tokens
    out = []
    for s, e, txt in tokens:
        s0, e0 = float(s), float(e)
        if e0 - s0 > 0.70:
            i0 = max(0, int(s0 / bin_s))
            i1 = min(len(db), int(np.ceil(e0 / bin_s)))
            sub = db[i0:i1]
            if len(sub) >= 6:
                v_idx = np.where(sub >= thr)[0]
                if len(v_idx):
                    # Split silent head if a trailing burst sits at the end of a long word stretch.
                    breaks = np.where(np.diff(v_idx) > 8)[0]  # >0.4s silent gap inside word
                    seg_start = v_idx[breaks[-1] + 1] if len(breaks) else v_idx[0]
                    seg_end = v_idx[-1]
                    vs = s0 + seg_start * bin_s
                    ve = min(e0, s0 + (seg_end + 1) * bin_s + 0.06)
                    if vs - s0 >= 0.35:
                        s0 = max(s0, vs - 0.06)
                    if e0 - ve >= 0.40 and ve > s0 + 0.12:
                        e0 = ve
        out.append([round(s0, 3), round(max(s0 + 0.08, e0), 3), txt])
    return out


def _keep_windows(p):
    """The ONE span of a clip to keep, in the clip's own time: from PRE before its first line to
    POST after its last, and nothing else. Uses silencedetect plus VAD-clamped ASR word bounds
    so Veo Foley noise and stretched silence tokens cannot trap a reel in >2s of dead air."""
    if not _has_voice(p):
        return None
    d = _dur(p)
    sil = _merge(_silences(p))
    a = max(0.0, sil[0][1] - PRE) if (sil and sil[0][0] <= 0.15) else 0.0
    b = min(d, sil[-1][0] + POST) if (sil and sil[-1][1] >= d - 0.15) else d
    # Foley/ambience louder than TRIM_DB hides unvoiced heads and tails from silencedetect;
    # VAD-clamped Whisper word bounds recover the true speech window without cutting words.
    try:
        segs = _transcribe(p)
        raw_words = [[float(w["start"]), float(w["end"]), (w.get("word") or "").strip()]
                     for s in (segs or []) for w in (s.get("words") or []) if (w.get("word") or "").strip()]
        words = _clamp_tokens(p, raw_words)
        if words:
            # If 1-2 brief head tokens precede a >=2.2s dead-air silent gap, trim to the main spoken phrase.
            gap_idx = next((i for i in range(len(words) - 1) if words[i + 1][0] - words[i][1] >= 2.2), None)
            if gap_idx is not None and gap_idx <= 1 and words[gap_idx][1] - words[0][0] <= 0.85 and len(words) - (gap_idx + 1) >= 3:
                w0 = words[gap_idx + 1][0]
                a = max(a, max(0.0, w0 - PRE))
            else:
                w0 = min(w[0] for w in words)
                if a == 0.0 and w0 > 1.2:
                    a = max(0.0, w0 - PRE)
            w1 = max(w[1] for w in words)
            if b >= d - 0.15 and w1 < d - (POST + 0.40):
                b = min(b, w1 + POST)
    except Exception:  # noqa: BLE001 — ASR unavailable falls back to silencedetect only
        pass
    if (cut := _junk_tail(p)):                     # a repeat or a hallucination at the end
        b = min(b, cut)
    if (not sil and a == 0.0 and b >= d - 0.05) or b - a < 0.30 or (a <= 0.05 and b >= d - 0.05):
        return None
    return [(a, b)]


def _junk_tail(p) -> float:
    """Where the REAL speech ends in this clip, or 0 when the whole clip is real speech.

    A generated clip's tail is junk in two shapes, both measured on the dadi reel:
      * a REPEAT — the same sentence spoken again (clip_004: the blessing said twice, the plan
        asked once), and
      * a HALLUCINATION — Veo continuing with an unrelated line, in English, after the scene's
        line was finished (clip_001: "अगर आपको इसे आई वीडियो को विश्वास करते हैं…").

    How the real end is found is the whole problem, and it is answered by WORD-LEVEL
    transcription: whisper says exactly where the last real word ENDS (clip_001: 6.48s,
    clip_002: 9.14s, clip_004: 5.06s). Everything after that point is the junk. The cut then
    lands at the silence just after the last word, so a line is never clipped mid-word and the
    picture is never spliced.

    The judgement that matters: is what follows the tail REPEATED or something else?
      * a segment whose words match an earlier segment -> a REPEAT -> cut it.
      * a segment that is not Hindi at all -> a HALLUCINATION -> cut it.
      * anything else -> UNKNOWN -> cut nothing. An unknown answer must never cut a line.

    Returns 0 when there is no junk, or when the ASR could not run — a check that could not run
    is not a finding (the outage rule)."""
    try:
        segs = _transcribe(p)
    except Exception:                                             # noqa: BLE001
        return 0.0                                                # no ASR -> cut nothing
    segs = [s for s in segs if s.get("words")]
    if not segs:
        return 0.0

    def norm(t):
        return re.sub(r"[^\wऀ-ॿ ]", "", t).lower().split()

    # the last word of the FIRST segment is the end of the real speech, unless a later segment
    # repeats it (a repeat comes after, so it is the junk)
    first = segs[0]
    real_end = max(w["end"] for w in first["words"])
    seen = [norm(" ".join(w["word"] for w in first["words"]))]
    junk_words = []
    for s in segs[1:]:
        w = norm(" ".join(x["word"] for x in s["words"]))
        if not w:
            continue
        latin = sum(1 for c in s["text"] if c.isascii() and c.isalpha())
        hindi = sum(1 for c in s["text"] if "ऀ" <= c <= "ॿ")
        repeat = any(_same_words(w, prev) for prev in seen)
        not_hindi = latin > 8 and hindi == 0
        if repeat or not_hindi:
            junk_words = s["words"]
            break
        seen.append(w)
        real_end = max(real_end, max(x["end"] for x in s["words"]))
    if not junk_words:
        return 0.0
    # the junk starts where the REPEAT or HALLUCINATION starts; the cut goes just after real speech
    real_end = min(w["start"] for w in junk_words) - 0.05
    if real_end <= 0.0:
        return 0.0
    d = _dur(p)
    if real_end >= d - 0.30:
        return 0.0                                                # nothing after the line: keep all
    # the cut lands in the silence just after the last real word, so no word is ever clipped
    for s, e in _merge(_silences(p)):
        if e >= real_end - 0.05 and e - real_end < 1.2:
            return e
    return real_end


def _same_words(a, b) -> bool:
    """Do two transcripts say the same thing? Overlap, not equality — whisper transcribes the
    same sentence slightly differently each time it hears it."""
    if not a or not b:
        return False
    sa, sb = set(a), set(b)
    inter = len(sa & sb)
    return inter >= max(2, int(0.6 * min(len(sa), len(sb))))


def _transcribe(p) -> list:
    """Whisper segments for a clip, with word timings: [{'start','end','text','words'}].
    Returns [] when no ASR is available.

    mlx-whisper on Apple silicon is the fast path (the whole dadi reel transcribes in seconds);
    faster-whisper is the fallback. Neither is REQUIRED: the trim works without them, it just
    cannot spot a repeat or a hallucination."""
    import json as _json
    cache = p + ".asr.json"
    if os.path.exists(cache) and os.path.getmtime(cache) >= os.path.getmtime(p):
        try:
            return _json.load(open(cache, encoding="utf-8"))
        except Exception:                                         # noqa: BLE001
            pass
    segs = []
    try:
        import mlx_whisper
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", p, "-f", "s16le", "-ac", "1",
                              "-ar", "16000", "-"], capture_output=True).stdout
        audio = np.frombuffer(raw, "<i2").astype(np.float32) / 32768.0
        r = mlx_whisper.transcribe(audio, path_or_hf_repo="mlx-community/whisper-large-v3-mlx",
                                   language="hi", word_timestamps=True, verbose=False,
                                   no_speech_threshold=1.0, condition_on_previous_text=False,
                                   hallucination_silence_threshold=None)
        segs = [{"start": float(s["start"]), "end": float(s["end"]), "text": s["text"],
                 "words": [{"start": float(w["start"]), "end": float(w["end"]),
                            "word": w["word"]} for w in (s.get("words") or [])]}
                for s in r["segments"]]
    except Exception:                                             # noqa: BLE001
        try:
            from faster_whisper import WhisperModel
            m = WhisperModel("large-v3", device="cpu", compute_type="int8")
            rs, _ = m.transcribe(p, language="hi", vad_filter=False,
                                 no_speech_threshold=1.0, condition_on_previous_text=False)
            segs = [{"start": float(s.start), "end": float(s.end), "text": s.text, "words": []}
                    for s in rs]
        except Exception:                                         # noqa: BLE001
            return []
    if segs:
        try:
            with open(cache, "w", encoding="utf-8") as f:
                _json.dump(segs, f, ensure_ascii=False)
        except OSError:
            pass
    return segs


def compress_gaps(clips, keep_windows=None, src_fps=None, trims=None):
    """Rebuild each clip from its keep-window — the head, the tail and any long hole in ONE pass —
    and return (shortened clips, total cut seconds, [(head offset, new length)], wordless clips).

    Kept atoms are concatenated without time-stretching, so lip-sync cannot move and a line is
    never clipped mid-word. Doing it here is what lets the xfade chain and the card windows stay
    simple downstream — a clip is just a clip with a real length again, instead of a length plus a
    trim offset to track. A clip the sound may not cut comes back in `wordless` so the caller can
    say so out loud: "we could not decide this one, look at it"."""
    if not TRIM:
        return list(clips), 0.0, [(0.0, _dur(c)) for c in clips], []
    out, cut, info, wordless = [], 0.0, [], []
    for i_c, c in enumerate(clips):
        c_base = os.path.basename(c)
        m_idx = re.search(r"clip_(\d+)", c_base)
        clip_idx = int(m_idx.group(1)) if m_idx else i_c
        t_spec = (trims or {}).get(c_base) or (trims or {}).get(f"clip_{clip_idx:03d}.mp4") or (trims or {}).get(str(clip_idx))
        if isinstance(t_spec, dict) and isinstance(t_spec.get("trim"), (list, tuple)) and len(t_spec["trim"]) == 2:
            wins = [(float(t_spec["trim"][0]), float(t_spec["trim"][1]))]
        else:
            wins = keep_windows(c) if keep_windows else _keep_windows(c)
        d = _dur(c)
        if not wins:
            has_v = _has_voice(c)
            if not has_v:
                wordless.append(c)
                if keep_windows is None and SILENT_BEAT_MAX > 0 and d > max(SILENT_BEAT_MAX + 0.5, 5.5):
                    s0 = round(0.35 * (d - SILENT_BEAT_MAX), 3)
                    wins = [(s0, round(s0 + SILENT_BEAT_MAX, 3))]
                else:
                    out.append(c); info.append((0.0, d)); continue
            else:
                out.append(c); info.append((0.0, d)); continue
        fps_c = src_fps or _src_fps(c)
        v = "+".join(f"between(t,{s:.3f},{e:.3f})" for s, e in wins)
        a = v
        tmp = c + ".gap.mp4"
        r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", c, "-filter_complex",
                            f"[0:v]select='{v}',setpts=N/FRAME_RATE/TB,fps={fps_c}[v];"
                            f"[0:a]aselect='{a}',asetpts=N/SR/TB[a]",
                            "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-profile:v",
                            "high", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                            "-ar", "48000", "-ac", "2", "-movflags", "+faststart", tmp],
                           capture_output=True, text=True)
        nd = _dur(tmp) if r.returncode == 0 and os.path.exists(tmp) else d
        if nd >= d - 0.05:                     # nothing gained: keep the original, drop the copy
            if os.path.exists(tmp):
                os.remove(tmp)
            out.append(c); info.append((0.0, d)); continue
        cut += d - nd
        out.append(tmp)
        info.append((wins[0][0], nd))          # the head that was dropped, and the new length
    return out, cut, info, wordless


def _dur(p):
    out = _run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                "-of", "json", p]).stdout
    return float(json.loads(out)["format"]["duration"])


def _has_audio(p):
    return "audio" in _run(["ffprobe", "-v", "error", "-select_streams", "a",
                            "-show_entries", "stream=codec_type", "-of", "csv=p=0", p]).stdout


def _mean_db(p, ss=None, dur=None):
    """Mean level in dBFS (ffmpeg volumedetect), whole file or one window. Recorded as a
    checkable artifact so QC can prove the score reached the mix, not just the disk."""
    cmd = ["ffmpeg", "-hide_banner"]
    if ss is not None:
        cmd += ["-ss", f"{ss:.3f}"]
    if dur is not None:
        cmd += ["-t", f"{dur:.3f}"]
    for ln in _run(cmd + ["-i", p, "-af", "volumedetect", "-f", "null", "-"]).stderr.splitlines():
        if "mean_volume:" in ln:
            try:
                return float(ln.split("mean_volume:")[1].split("dB")[0])
            except ValueError:
                return None
    return None


def _audio_floor(path, step=1.0):
    """The quietest 1s window's mean level — the reel's audio floor. A bed playing throughout
    keeps this up (a music bed sits ~-20..-30 dBFS, mixed ~-30..-40); a reel whose bed is absent
    or silent for a long stretch drops it far below the narration. Measured across the fleet
    2026-10-10: every healthy reel floors at -29..-41 dB, darzi (silent-intro bed) at -50.2, a
    no-bed build at -56.3. The gap is wide, so a floor threshold is a robust defect signal."""
    d = _dur(path)
    if not d:
        return None
    vals, t = [], 1.0
    while t < d - 1.2:
        lv = _mean_db(path, ss=t, dur=step)
        if lv is not None:
            vals.append(lv)
        t += step
    return round(min(vals), 2) if vals else None


def _frames_differ(p, d):
    import hashlib
    seen = set()
    for t in (d * 0.1, d * 0.35, d * 0.6, d * 0.85):
        r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", p, "-frames:v", "1",
                            "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True)
        seen.add(hashlib.md5(r.stdout).hexdigest())
    return len(seen) >= 2


def verify_playable(path, expect):
    probs = []
    d = _dur(path)
    if abs(d - expect) > 0.75:
        probs.append(f"duration {d:.2f}s != expected {expect:.2f}s")
    if not _frames_differ(path, d):
        probs.append("video is a frozen still (all sampled frames identical)")
    if not _has_audio(path):
        probs.append("no audio stream")
    elif _mean_db(path) < -60:
        probs.append("audio track is silent")
    return probs


def _sample(clip, fps=4.0):
    """A handful of frames from one clip, already FITTED to the reel canvas — the same FIT the
    filter graph applies, so a pixel here is the pixel `removelogo` will see."""
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", clip,
                        "-vf", f"{FIT},fps={fps}", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"],
                       capture_output=True)
    a = np.frombuffer(r.stdout, np.uint8)
    k = len(a) // (W * H * 3)
    return a[:k * W * H * 3].reshape(k, H, W, 3).astype(np.float32) if k else None


def _mark_mask(clips, work):
    """Find the logo the site baked into these clips. -> (pgm_path, info) or (None, None).

    Frames from EVERY clip are pooled into one temporal range image: the mark is static, so it is
    the same suppression in each of them, and pooling makes the range — and the alpha it implies —
    steadier than any single clip could.

    Removal is an INPAINT (`removelogo`), not an exact un-blend. An un-blend needs alpha and the
    mark's colour, and where the mark straddles a strong spatial edge — this reel's sparkle sits
    on the table leg — alpha, colour and the unknown background are not separable from one view:
    the least-squares fit of them was tried against the real clip and is ill-conditioned. The
    inpaint invents the ~800 px under the mark; a motion-compensated temporal fill would use real
    pixels instead and is the upgrade if this ever shows.
    """
    x0, y0 = int(W * WM_ROI[0]), int(H * WM_ROI[1])
    lo = hi = None
    for c in clips:
        f = _sample(c)
        if f is None or not len(f):
            continue
        lo = f.min(0) if lo is None else np.minimum(lo, f.min(0))
        hi = f.max(0) if hi is None else np.maximum(hi, f.max(0))
    if lo is None:
        return None, None
    rng = (hi - lo).mean(-1)
    # the background's OWN range, from a median far wider than the mark: read on a 4x downscale so
    # the ~124px box costs nothing and can never sit entirely inside a ~55px logo.
    ref = np.asarray(Image.fromarray(rng, "F").resize((W // 4, H // 4), Image.BOX)
                     .filter(ImageFilter.MedianFilter(31)).resize((W, H), Image.BILINEAR), np.float32)
    # ref < 3 is a background that does not move; a still background cannot tell us alpha, and
    # guessing one there would invent a mark in an empty corner.
    a = np.where(ref < 3.0, 0.0, np.clip(1.0 - rng / np.maximum(ref, 1e-3), 0.0, 0.95))
    # Strip non-overlay wall edges from roi and inspect up to 3 candidate peaks for the corner mark.
    work_a = a.copy()
    yy, xx = np.mgrid[0:H, 0:W]
    for _attempt in range(3):
        roi = work_a[y0:, x0:]
        if roi.size == 0:
            return None, None
        py, px = np.unravel_index(np.argmax(roi), roi.shape)
        peak, cy, cx = float(roi[py, px]), y0 + int(py), x0 + int(px)
        if peak < WM_MIN_A:
            return None, None
        m = (work_a > peak / 2) & ((xx - cx) ** 2 + (yy - cy) ** 2 <= 50 ** 2)
        m = np.asarray(Image.fromarray(m.astype(np.float32), "F")
                       .filter(ImageFilter.MaxFilter(5)), np.float32) > 0.5
        ys, xs = np.where(m)
        if not len(ys):
            return None, None
        w_, h_ = xs.max() - xs.min() + 1, ys.max() - ys.min() + 1
        r = 0.5 * float(np.std(work_a[m])) / peak
        if len(ys) > WM_MAX_PX or r > WM_FLAT or not WM_SHAPE <= w_ / h_ <= WM_MAX_RATIO:
            print(f"  bottom-right blob at ({cx},{cy}) is not an overlay "
                  f"({w_}x{h_}px {len(ys)}px alpha {peak:.2f} spread {r:.2f}) — left alone")
            work_a[m] = 0.0
            continue
        cx, cy = int(xs.min() + w_ // 2), int(ys.min() + h_ // 2)
        m[:2, :] = m[-2:, :] = m[:, :2] = m[:, -2:] = False
        pgm = os.path.join(work, "wm_mask.pgm")
        with open(pgm, "wb") as fh:
            fh.write(b"P5\n%d %d\n255\n" % (W, H))
            fh.write((m * 255).astype(np.uint8).tobytes())
        return pgm, {"cx": cx, "cy": cy, "alpha": round(peak, 3), "px": int(len(ys)),
                     "box": [int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())]}
    return None, None


def _wm_filter(pgm, wm=None):
    box = (wm or {}).get("box") or []
    if len(box) == 4 and (box[2] >= W - 8 or box[3] >= H - 8):
        x0, y0, x1, y1 = box
        bx0, by0 = max(1, x0 - 4), max(1, y0 - 4)
        bx1, by1 = min(W - 2, x1 + 4), min(H - 2, y1 + 4)
        if bx1 > bx0 and by1 > by0:
            return f"delogo=x={bx0}:y={by0}:w={bx1 - bx0}:h={by1 - by0}"
    # a filter argument list is ':'-separated, so a colon in the path has to be escaped
    return "removelogo=filename=" + pgm.replace("\\", "\\\\").replace(":", "\\:")


def _heal(path):
    tmp = path + ".heal.mp4"
    fps = _src_fps(path)
    subprocess.run(["ffmpeg", "-y", "-i", path, "-c:v", "libx264", "-profile:v", "high",
                    "-level", "4.0", "-pix_fmt", "yuv420p", "-fps_mode", "cfr", "-r", str(fps),
                    "-video_track_timescale", "90000", "-c:a", "aac", "-b:a", "192k",
                    "-ar", "48000", "-ac", "2", "-movflags", "+faststart", tmp],
                   check=True, capture_output=True)
    os.replace(tmp, path)


_CONS = {"क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n", "च": "ch", "छ": "chh",
         "ज": "j", "झ": "jh", "ञ": "ny", "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
         "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n", "प": "p", "फ": "ph", "ब": "b",
         "भ": "bh", "म": "m", "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh", "ष": "sh",
         "स": "s", "ह": "h", "क़": "q", "ख़": "kh", "ग़": "gh", "ज़": "z", "ड़": "d",
         "ढ़": "dh", "फ़": "f", "ळ": "l"}
_VOWEL = {"अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo", "ऋ": "ri",
          "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au"}
_MATRA = {"ा": "a", "ि": "i", "ी": "i", "ु": "u", "ू": "oo", "ृ": "ri",
          "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ॉ": "o", "ं": "n", "ँ": "n", "ः": "h"}
_DEVA_WORDS = {"हैं": "hain", "है": "hai", "हूँ": "hoon", "नहीं": "nahi", "मैं": "main",
               "में": "mein", "और": "aur", "भी": "bhi", "तो": "toh", "क्यों": "kyun",
               "क्या": "kya", "आप": "aap", "आपका": "aapka", "आपने": "aapne", "कोई": "koi",
               "कुछ": "kuch", "ख़ुद": "khud", "खुद": "khud", "दादी": "Dadi", "दादाजी": "Dadaji",
               "बाबूजी": "Babuji", "बाबुजी": "Babuji", "बेटा": "beta", "तुम्हारा": "tumhara",
               "मेरा": "mera", "हमारा": "hamara", "यह": "yeh", "वह": "woh", "कहाँ": "kahan",
               "यहाँ": "yahan", "वहाँ": "wahan", "गया": "gaya", "गई": "gayi", "दिया": "diya",
               "लिया": "liya", "किया": "kiya", "हो": "ho", "था": "tha", "थी": "thi",
               "रहे": "rahe", "रहा": "raha", "रही": "rahi", "चश्मा": "chashma", "डॉक्टर": "doctor",
               "मिनट": "minute", "बिल्कुल": "bilkul", "साफ़": "saaf", "साफ": "saaf", "जब": "jab",
               "तक": "tak", "सब": "sab", "हँसता": "hansta", "दर्द": "dard"}


def _to_hinglish(text: str) -> str:
    """Convert any remaining Devanagari tokens into clean Roman Hinglish (no external deps)."""
    if not text or not re.search(r"[ऀ-ॿ]", text):
        return text
    out_words = []
    for raw in text.split():
        core = raw.strip("।?!,.")
        trail = raw[len(raw.rstrip("।?!,.")):].replace("।", ".")
        if core in _DEVA_WORDS:
            out_words.append(_DEVA_WORDS[core] + trail)
            continue
        if not re.search(r"[ऀ-ॿ]", raw):
            out_words.append(raw)
            continue
        buf, i = [], 0
        while i < len(core):
            ch = core[i]
            nxt = core[i + 1] if i + 1 < len(core) else ""
            if ch in _VOWEL:
                buf.append(_VOWEL[ch])
            elif ch in _CONS or (nxt == "़" and (ch + nxt) in _CONS):
                c = _CONS.get(ch + "़", _CONS.get(ch, "")) if nxt == "़" else _CONS[ch]
                if nxt == "़":
                    i += 1
                    nxt = core[i + 1] if i + 1 < len(core) else ""
                buf.append(c)
                if nxt == "्":
                    i += 1
                elif nxt in _MATRA:
                    if nxt in ("ं", "ँ"):
                        buf.append("a")
                    buf.append(_MATRA[nxt])
                    i += 1
                    # Keep nasalization cleanly attached without extra schwa inside clusters.
                    if nxt in ("ं", "ँ") and i + 1 < len(core) and core[i + 1] in _MATRA:
                        buf.append(_MATRA[core[i + 1]])
                        i += 1
                elif nxt and nxt not in (" ",) and i + 1 < len(core):
                    buf.append("a")
            elif ch in _MATRA:
                buf.append(_MATRA[ch])
            elif ch.isalnum():
                buf.append(ch)
            i += 1
        out_words.append(("".join(buf) or core) + trail)
    return " ".join(out_words)


def _clip_dialogues(project_dir):
    """Map clip idx -> Roman Hinglish subtitle line (prefer shotlist.subtitle, else transliterate Devanagari dialogue)."""
    p = os.path.join(project_dir, "shotlist.json")
    if not os.path.exists(p):
        return {}
    try:
        data = json.load(open(p, encoding="utf-8"))
        return {int(c.get("idx", i)): _to_hinglish((c.get("subtitle") or c.get("dialogue") or "").strip())
                for i, c in enumerate(data.get("clips") or [])}
    except Exception:
        return {}


def _phrase_chunks(tokens, max_words=5):
    """Group [(start, end, word), ...] into natural readable 3-5 word phrase chunks without orphans."""
    if not tokens:
        return []
    raw_chunks, cur = [], []
    for i, tok in enumerate(tokens):
        cur.append(tok)
        w = tok[2].strip()
        gap = (tokens[i + 1][0] - tok[1]) if (i + 1 < len(tokens)) else 9.0
        punct = w.endswith(("।", "?", "!", ",", "..."))
        if gap >= 0.65 or len(cur) >= max_words or (len(cur) >= 2 and (punct or gap >= 0.32)):
            raw_chunks.append(cur)
            cur = []
    if cur:
        raw_chunks.append(cur)
    # Merge or rebalance a 1-2 word orphan chunk only when adjacent words are not separated by a >=1.0s silence.
    i = 0
    while i < len(raw_chunks):
        if len(raw_chunks[i]) <= 2 and len(raw_chunks) > 1:
            gap_prev = (raw_chunks[i][0][0] - raw_chunks[i - 1][-1][1]) if i > 0 else 9.0
            gap_next = (raw_chunks[i + 1][0][0] - raw_chunks[i][-1][1]) if i + 1 < len(raw_chunks) else 9.0
            if i > 0 and gap_prev < 1.0 and len(raw_chunks[i - 1]) + len(raw_chunks[i]) <= 6:
                raw_chunks[i - 1].extend(raw_chunks.pop(i))
                continue
            elif i > 0 and gap_prev < 1.0:
                merged = raw_chunks[i - 1] + raw_chunks.pop(i)
                mid = len(merged) // 2
                raw_chunks[i - 1:i] = [merged[:mid], merged[mid:]]
                continue
            elif i + 1 < len(raw_chunks) and gap_next < 1.0 and len(raw_chunks[i]) + len(raw_chunks[i + 1]) <= 6:
                raw_chunks[i].extend(raw_chunks.pop(i + 1))
                continue
        i += 1
    return raw_chunks


def _map_script_to_voiced_tokens(script_words: list, tokens: list) -> list:
    """Align canonical Hinglish words across clamped voiced spans without stretching over internal silences."""
    if not tokens:
        return []
    if len(script_words) == len(tokens):
        return [[t[0], t[1], _to_hinglish(sw)] for t, sw in zip(tokens, script_words)]
    # Group tokens into continuous voiced phrases split at pauses >= 0.85s
    spans = [[tokens[0][0], tokens[0][1], 1]]
    for t in tokens[1:]:
        if t[0] - spans[-1][1] >= 0.85:
            spans.append([t[0], t[1], 1])
        else:
            spans[-1][1] = max(spans[-1][1], t[1])
            spans[-1][2] += 1
    tot_w = sum(sp[2] for sp in spans)
    n_sw = len(script_words)
    out = []
    pos = 0
    for idx, (s0, e0, cnt) in enumerate(spans):
        take = (n_sw - pos) if idx == len(spans) - 1 else max(1, round(n_sw * cnt / tot_w))
        slice_w = script_words[pos:pos + take]
        pos += take
        if not slice_w:
            continue
        dur = max(0.25, e0 - s0)
        for j, sw in enumerate(slice_w):
            ws = round(s0 + (j / len(slice_w)) * dur, 3)
            we = round(s0 + ((j + 1) / len(slice_w)) * dur, 3)
            out.append([ws, max(ws + 0.08, we), _to_hinglish(sw)])
    return out


def _render_sub_cards(clips, starts, eff, placed, project_dir, font):
    """Burn crisp dialogue subtitles locked to Whisper word timestamps in the lower-third zone."""
    for old in glob.glob(os.path.join(project_dir, "sub_*.png")):
        try:
            os.remove(old)
        except OSError:
            pass
    if not BURNED_SUBS:
        return []
    subs = []
    last_ce = 0.0
    dlg_map = _clip_dialogues(project_dir)
    # Track lower cards so subtitles stay clear without dropping opening spoken lines.
    lower_cards = [(float(w["start"]), float(w["end"]), int(w.get("y0", 0)), int(w.get("y1", 0)))
                   for k, w in placed.items() if int(w.get("y1", 0)) >= 720]
    for ci, clip_path in enumerate(clips):
        if not _has_voice(clip_path):
            continue
        segs = [s for s in (_transcribe(clip_path) or []) if (s.get("text") or "").strip()]
        if not segs or sum(len(s["text"].split()) for s in segs) < 3:
            continue
        tokens = []
        for seg in segs:
            ws = seg.get("words") or []
            if ws:
                for w in ws:
                    wt = (w.get("word") or "").strip()
                    if wt:
                        tokens.append([float(w["start"]), float(w["end"]), wt])
            else:
                parts = seg["text"].strip().split()
                s0, e0 = float(seg["start"]), float(seg["end"])
                if parts and e0 > s0:
                    step = (e0 - s0) / len(parts)
                    for idx, wt in enumerate(parts):
                        tokens.append([s0 + idx * step, s0 + (idx + 1) * step, wt])
        if len(tokens) < 3:
            continue
        tokens = _clamp_tokens(clip_path, tokens)
        # Align canonical shotlist Hinglish words across clamped voiced spans (no stretch over pauses).
        m_idx = re.search(r"clip_(\d+)", os.path.basename(clip_path))
        orig_idx = int(m_idx.group(1)) if m_idx else ci
        script_words = (dlg_map.get(orig_idx) or "").split()
        if script_words and len(script_words) >= 3:
            tokens = _map_script_to_voiced_tokens(script_words, tokens)
        else:
            for k in range(len(tokens)):
                tokens[k][2] = _to_hinglish(tokens[k][2])

        y_sub = caption.find_empty_band(clip_path, 0.0, max(0.2, eff[ci]), 84,
                                        lo_frac=0.64, hi_frac=0.82)
        if y_sub is None:
            y_sub = 896
        clip_t0, clip_t1 = starts[ci], starts[ci] + eff[ci]
        sub_busy = []
        for bs, be, cy0, cy1 in lower_cards:
            if clip_t0 < be and clip_t1 > bs and y_sub < cy1 + 12 and (y_sub + 92) > cy0:
                above_y = cy0 - 210
                if above_y >= 640:
                    y_sub = min(y_sub, above_y)
                else:
                    sub_busy.append((bs, be))
        chunks = _phrase_chunks(tokens, max_words=5)
        for idx, ch in enumerate(chunks):
            cs = max(last_ce + 0.02, starts[ci] + max(0.0, ch[0][0] - 0.04))
            next_s = (starts[ci] + chunks[idx + 1][0][0] - 0.06) if (idx + 1 < len(chunks)) else (starts[ci] + eff[ci])
            ce = min(starts[ci] + eff[ci] - 0.02, next_s, starts[ci] + ch[-1][1] + 0.10)
            # Clip cleanly before any truly colliding lower card / CTA window.
            for bs, be in sub_busy:
                if cs < be and ce > bs:
                    if cs < bs:
                        ce = bs - 0.04
                    else:
                        cs = be + 0.04
            if ce - cs < 0.25:
                continue
            last_ce = ce
            words_txt = [t[2] for t in ch]
            line = " ".join(words_txt)
            lines = [line]
            if len(words_txt) >= 4 and len(line) > 24:
                mid_w = len(words_txt) // 2
                lines = [" ".join(words_txt[:mid_w]), " ".join(words_txt[mid_w:])]
            png = os.path.join(project_dir, f"sub_{len(subs):03d}.png")
            caption.render(lines, png, y=y_sub, font=font, size=28,
                           color="#FFFFFF", bg="radial", width=CARD_WIDTH)
            subs.append((png, round(cs, 3), round(ce, 3), line))
    return subs


def _vision():
    import vision
    return vision


class StyleDrift(Exception):
    """A build STOPPED because named clips do not match the reel's look.

    It carries the clip paths and the reason because the caller's job is NOT to try the same build
    again — that was the old behaviour and it livelocked: assemble raised, the stitch loop deleted
    the partial cut and rebuilt the identical cut from the identical clips, forever. The caller
    re-shoots THESE clips, so the finding has to leave the build with the names on it."""

    def __init__(self, bad):
        self.bad = list(bad)                       # [(clip_path, reason)]
        self.reason = "; ".join(f"{os.path.basename(p)} {r}" for p, r in self.bad)
        super().__init__(f"BUILD REJECTED — style drift; requeue {len(self.bad)} clip(s): "
                         f"{self.reason}")


def style_preflight(clips):
    """The prompt saying '3-D' is not evidence — the RENDERED frame is. One ambiguous frame (an
    AR filter over a face, a phone-screen inset) must not burn a re-render, while a real
    photoreal clip is always caught.

    Returns [] when the look holds, else [(clip_path, reason)] naming the clips to re-shoot
    (raise StyleDrift on it, don't guess which clip the message meant).

    TWO questions, because they fail separately: (1) is each clip the house medium, classified
    per clip; (2) do the clips match EACH OTHER, asked pairwise against the first clip. (2) is
    not redundant — `medium_of` buckets a frame four ways and read a whole photoreal clip as '3d'
    next to 3-D neighbours, which is how a reel arrived at the gate carrying three different
    renders (dadi-ki-dhansuchi, 2026-10-12). The first frame of each clip is asked both questions,
    so the second one costs no extra ffmpeg call.
    """
    if os.environ.get("STYLE_CHECK") == "0":
        print("style pre-flight skipped (STYLE_CHECK=0)")
        return []
    vis = _vision()
    bad, frames = [], []
    for p in clips:
        samples, first = [], None
        for frac in (0.35, 0.7):
            r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{_dur(p) * frac:.2f}", "-i", p,
                                "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                               capture_output=True)
            if r.stdout:
                samples.append(vis.medium_of(r.stdout))
                first = first or r.stdout
        verdict, ev = vis.medium_verdict(samples, expected="3d")
        print(f"  {os.path.basename(p)} -> {verdict} ({samples})")
        if verdict in ("drift", "wrong-medium"):
            bad.append((p, ev))
        elif verdict == "unknown":
            print(f"  WARNING: {os.path.basename(p)} could not be classified — check it by eye")
        if first:
            frames.append((p, first))
    try:
        if len(frames) >= 2:
            dists = vis.feature_distances([f for _, f in frames])
            if dists and any(d is not None and d > 0.95 for d in dists[1:]):
                outs = ", ".join(f"{os.path.basename(frames[i][0])}={dists[i]:.2f}"
                                 for i in range(1, len(dists)) if dists[i] is not None and dists[i] > 0.95)
                print(f"  Apple Vision feature-distance note: {outs}")
            scan = vis.style_scan([f for _, f in frames])
            if scan is None:
                print("  WARNING: clip-against-clip look could not be reviewed — check it by eye")
            elif scan["whole_reel"]:
                # MORE than half differ from clip 0, so clip 0 is the odd one out — re-shooting the
                # rest would be re-shooting the reel. Never auto-rejected: that is the owner's call.
                print(f"  NOTE: every clip differs from the first ({scan['detail']}) — that is the "
                      "whole reel's look, not one bad clip; building, the owner settles this")
            else:
                for i in scan.get("unreviewed") or []:
                    # a clip whose sampled frame holds no person: the look check had nothing to
                    # compare, which is not a pass — say so, and let the eye be the backstop.
                    print(f"  WARNING: clip {i} could not be compared to clip 0 (no person in its "
                          f"frame) — check it by eye")
                for i in scan["flagged"]:
                    bad.append((frames[i][0], f"does not match the reel's look ({scan['detail']})"))
    finally:
        vis.unload_local()
    if bad:
        print("STYLE DRIFT — refusing to build: "
              + "; ".join(f"{os.path.basename(p)}: {e}" for p, e in bad))
    else:
        print("style pre-flight OK — one look across every clip")
    return bad


def _absorb(project_dir):
    """Re-audit what actually shipped and execute a cyclic learning pulse.
    Fail-open: bookkeeping must never turn a finished build into a failed one."""
    try:
        sys.path.insert(0, ROOT)          # brain.py lives at the project root, not here — the
        import brain                      # import has to come AFTER the path is set, or a build
        b = brain.LocalBrain()
        r = b.cycle(project_dir)
        b.close()
        if r.get("ok"):
            active = r.get("active_lessons", "?")
            print(f"  brain cyclic learning: pulse complete (active craft rules: {active})")
    except Exception as e:  # noqa: BLE001
        print(f"  brain cyclic learning skipped ({str(e)[:110]})")


def _card_height(lines, font, width):
    """The card's real ink height — shared with publishing.cover, which places a card over a
    single frame and must ask for the band with the same number the reel did."""
    return caption.card_height(lines, font, width, **CARD_STYLE)


def _place(lines, font, width, src_clip, t0, t1):
    """Write the card into an empty spot over `src_clip` between t0 and t1, and return the PNG.
    Falls back to the top strip when the frames cannot be read at all."""
    h = _card_height(lines, font, width)
    y = None
    if os.path.exists(src_clip):
        cd = _dur(src_clip)
        if cd > 0.2:
            s1 = min(t1, max(0.25, cd - 0.08))
            s0 = min(t0, max(0.0, s1 - 0.35))
            y = caption.find_empty_band(src_clip, s0, s1, h)
    if y is None:
        print("    placement fell back to the top strip (frames unreadable)")
        y = 96
    print(f"    placed at y={y} (card {h}px tall)")
    return y, h


def _spec(project_dir):
    p = os.path.join(project_dir, "captions.json")
    if not os.path.exists(p):
        return {}, "rounded"
    d = json.load(open(p, encoding="utf-8"))
    return d, d.get("font", "rounded")


def _speed(project_dir, pre_trim_len=None):
    """The reel's own pace, if it declared one. An env override wins (hand-tuning a single
    reel); otherwise `speed` from identity.json; otherwise HOUSE_SPEED (1.06x default for
    engagement, WAVELENGTH.md §5); otherwise 1.0, i.e. leave the pace alone.

    When `target_duration` is set in identity.json AND speed is unset, auto-calculate
    speed = pre_trim_len / target_duration so the reel lands near the intended length
    without hardcoding a specific value."""
    if os.environ.get("SPEED"):
        return SPEED
    try:
        ident = json.load(open(os.path.join(project_dir, "identity.json"),
                               encoding="utf-8"))
    except Exception:  # noqa: BLE001 — no identity: keep the native pace (e.g. self-checks)
        return 1.0

    if "speed" in ident:
        try:
            s = float(ident.get("speed") or 1.0)
            return s if 0.5 <= s <= 2.0 else 1.0
        except (ValueError, TypeError):
            return 1.0

    td = ident.get("target_duration")
    if td and pre_trim_len and pre_trim_len > 0:
        calc = pre_trim_len / float(td)
        return min(2.0, max(1.0, calc))

    # Reel declared an identity but no specific speed -> use craft-approved house pace
    return HOUSE_SPEED


def _load_crops(project_dir: str) -> dict:
    """Load per-clip crop/punch-in definitions for zero-credit healing of edge defects."""
    cp = os.path.join(project_dir, "crops.json")
    if not os.path.exists(cp):
        return {}
    try:
        with open(cp, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _crop_filter(spec) -> str:
    """Turn a crop/punch-in spec into an ffmpeg filter string."""
    if isinstance(spec, str):
        return spec
    if not isinstance(spec, dict):
        return ""
    if spec.get("delogo"):
        return str(spec["delogo"])
    if spec.get("crop"):
        scale = spec.get("scale", "720:1280")
        return f"crop={spec['crop']},scale={scale}"
    if "punch_in" in spec:
        p = float(spec.get("punch_in") or 1.10)
        w = int(720 / p) // 2 * 2
        h = int(1280 / p) // 2 * 2
        x_align = spec.get("x_align", "center")
        if "x" in spec:
            x = int(spec["x"]) // 2 * 2
        elif x_align == "left":
            x = 0
        elif x_align == "right":
            x = (720 - w) // 2 * 2
        else:
            x = int((720 - w) / 2) // 2 * 2
        align = spec.get("align", "center")
        if align == "top":
            y = int(spec.get("y", 0)) // 2 * 2
        elif align == "bottom":
            y = int(spec.get("y", 1280 - h)) // 2 * 2
        else:
            y = int(spec.get("y", (1280 - h) / 2)) // 2 * 2
        scale = spec.get("scale", "720:1280")
        return f"crop={w}:{h}:{x}:{y},scale={scale}"
    return ""


def _load_inserts(project_dir: str) -> dict:
    """Load per-clip graphic insert specs from inserts.json (WAVELENGTH §4b veo-text-is-subject)."""
    ip = os.path.join(project_dir, "inserts.json")
    if not os.path.exists(ip):
        return {}
    try:
        return json.load(open(ip, encoding="utf-8"))
    except Exception:
        return {}


def render_insert(spec: dict, duration: float, project_dir: str, out_mp4: str) -> str:
    """Render a crisp legible 720x1280 HTML/HyperFrames graphic insert MP4 (`duration`s).

    Uses `npx hyperframes render` when requested or when the HTML uses HyperFrames `data-*`
    composition markers; otherwise renders the HTML via headless Chrome -> ffmpeg zoompan."""
    import shutil
    html_src = spec.get("html") or ""
    if not html_src and spec.get("file"):
        fp = os.path.join(project_dir, spec["file"])
        if os.path.exists(fp):
            html_src = open(fp, encoding="utf-8").read()
    if not html_src and spec.get("lines"):
        import html as _html
        rows = "".join(f"<div class='line'>{_html.escape(str(ln))}</div>" for ln in spec["lines"])
        bg = spec.get("bg", "#f7efe1")
        fg = spec.get("fg", "#2b1d12")
        title = _html.escape(str(spec.get("title") or ""))
        html_src = (
            "<!doctype html><html><head><meta charset='utf-8'><style>"
            f"body{{margin:0;width:720px;height:1280px;display:flex;flex-direction:column;"
            f"justify-content:center;align-items:center;background:{bg};color:{fg};"
            "font-family:'Baloo 2','Kohinoor Devanagari',sans-serif;padding:72px;box-sizing:border-box}"
            ".card{width:100%;border:3px solid rgba(43,29,18,.22);border-radius:24px;padding:48px;"
            "background:rgba(255,255,255,.72);box-shadow:0 20px 50px rgba(0,0,0,.08)}"
            ".title{font-size:32px;opacity:.7;margin-bottom:26px;font-weight:700}"
            ".line{font-size:44px;line-height:1.45;margin:14px 0;font-weight:600}"
            "</style></head><body><div class='card'>"
            + (f"<div class='title'>{title}</div>" if title else "")
            + rows + "</div></body></html>"
        )
    if not html_src:
        raise ValueError("insert spec has no html, file, or lines")

    work = tempfile.mkdtemp(prefix="ins_")
    html_path = os.path.join(work, "index.html")
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html_src)

    use_hf = (spec.get("engine") == "hyperframes" or "data-duration" in html_src) and shutil.which("npx")
    if use_hf:
        r = subprocess.run(["npx", "--yes", "hyperframes", "render", html_path, "-o", out_mp4],
                           capture_output=True, text=True, timeout=180)
        if r.returncode == 0 and os.path.exists(out_mp4):
            return out_mp4

    chrome = caption._find_chrome()
    if not chrome:
        raise RuntimeError("Chromium/Chrome not found to render HTML insert")
    png = os.path.join(work, "plate.png")
    subprocess.run([chrome, "--headless=new", "--disable-gpu", "--hide-scrollbars",
                    f"--window-size={W},{H}", f"--screenshot={png}", f"file://{html_path}"],
                   check=True, capture_output=True, timeout=60)
    frames = max(30, int(round(duration * 30)))
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-loop", "1", "-i", png,
         "-vf", f"scale=1440:2560,zoompan=z='min(zoom+0.0008,1.08)':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={W}x{H}:fps=30,trim=duration={duration:.3f}",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30", out_mp4],
        check=True, capture_output=True, timeout=120,
    )
    return out_mp4


def _flashback_indices(project_dir: str) -> set:
    """Indices of clips declared as flashbacks in shotlist.json (reuses agents.declares_flashback)."""
    sp = os.path.join(project_dir, "shotlist.json")
    if not os.path.exists(sp):
        return set()
    try:
        clips = json.load(open(sp, encoding="utf-8")).get("clips") or []
    except Exception:
        return set()
    try:
        if ROOT not in sys.path:
            sys.path.insert(0, ROOT)
        import agents
        is_fb = agents.declares_flashback
    except Exception:
        is_fb = lambda t: "flashback" in (t or "").lower()
    out = set()
    for c in clips:
        txt = " ".join(str(c.get(k) or "") for k in ("prompt", "dialogue", "visual", "note"))
        if is_fb(txt):
            try:
                out.add(int(c["idx"]))
            except (KeyError, TypeError, ValueError):
                pass
    return out


def _reel_grade(project_dir: str) -> str:
    """Declared color grade preset from env COLOR_GRADE or identity.json['grade']."""
    env_g = os.environ.get("COLOR_GRADE", "").strip()
    if env_g in ("0", "none", "off"):
        return "none"
    if env_g in COLOR_GRADES:
        return env_g
    try:
        ident = json.load(open(os.path.join(project_dir, "identity.json"), encoding="utf-8"))
        g = str(ident.get("grade") or "").strip()
        if g in COLOR_GRADES:
            return g
    except Exception:
        pass
    return ""


def upscale_hd(src: str, dst: str, width: int = 1080, height: int = 1920) -> str:
    """Export a 1080x1920 HD master from `src` (FFmpeg Lanczos+unsharp, audio copied bit-exact)."""
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", src,
         "-vf", f"scale={width}:{height}:flags=lanczos,unsharp=3:3:0.35:3:3:0.0",
         "-c:v", "libx264", "-profile:v", "high", "-level", "4.1",
         "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "copy",
         "-movflags", "+faststart", dst],
        check=True, capture_output=True,
    )
    return dst


def _clips(clips_dir):
    """The reel's clips, in order — and NOT the intermediates we park beside them.
    `compress_gaps` writes `clip_00N.mp4.gap.mp4` next to its source (line ~176) and removes it
    only if the build reaches cleanup. A build that dies earlier (a card render, a Chrome exit)
    leaves the temp behind, and the bare `clip_*.mp4` glob then read it as one more clip: the
    reel came out 6 clips / 51.47s with the moral card sitting "over clip 5". The suffix is
    never a clip, whatever is on disk."""
    return sorted(c for c in glob.glob(os.path.join(clips_dir, "clip_*.mp4"))
                  if not c.endswith(".gap.mp4"))


def build(project_dir, clips_dir=None, absorb=True):
    project_dir = os.path.abspath(project_dir)
    name = os.path.basename(project_dir)
    clips_dir = clips_dir or os.path.join(ROOT, "clips", name)
    clips = _clips(clips_dir)
    if not clips and os.path.isdir(os.path.join(project_dir, "clips")):
        clips_dir = os.path.join(project_dir, "clips")
        clips = _clips(clips_dir)
    if not clips:
        raise RuntimeError(f"no clips in {clips_dir}")
    out = os.path.join(project_dir, "final_veo.mp4")
    n = len(clips)
    durs = [_dur(c) for c in clips]
    src_fps = max(24, _src_fps(clips[0]))
    xf = float(os.environ.get("XFADE", "0.12"))

    print("style pre-flight…")
    drift = style_preflight(clips)
    if drift:
        raise StyleDrift(drift)

    # ---- one pass turns each generated clip into what it should have been: the ends trimmed and
    #      the dead air between spoken lines compressed. `clips` becomes the shortened files and
    #      every downstream window is in this new timeline, so nothing has to carry a trim offset.
    crops = _load_crops(project_dir)
    clips, cut, winfo, wordless = compress_gaps(clips, src_fps=src_fps, trims=crops)
    durs = [_dur(c) for c in clips]
    eff = list(durs)
    if cut:
        print(f"  dead air: cut {cut:.2f}s (started late, ended early — no splice inside a clip)")
    if wordless:
        print(f"  no vocals in {len(wordless)} clip(s) — left whole, because there the picture "
              f"decides and not the sound: {', '.join(os.path.basename(w) for w in wordless)}")

    work = tempfile.mkdtemp(prefix="reelwm-")
    wm_pgm, wm = _mark_mask(clips, work)
    if wm:
        print(f"  baked logo at ({wm['cx']},{wm['cy']}) alpha {wm['alpha']}, {wm['px']}px, "
              f"box {wm['box']} — inpainted away")
    else:
        print("  no baked logo found — clips left untouched")

    fc, inputs = [], []
    inserts = _load_inserts(project_dir)
    ins_map = {}
    for i, c in enumerate(clips):
        inputs += ["-i", c]
        c_base = os.path.basename(c)
        m_idx = re.search(r"clip_(\d+)", c_base)
        c_key = str(int(m_idx.group(1))) if m_idx else str(i)
        ins_spec = inserts.get(c_base) or inserts.get(c_key) or inserts.get(str(i))
        if isinstance(ins_spec, dict):
            ins_mp4 = os.path.join(work, f"insert_{i}.mp4")
            try:
                render_insert(ins_spec, eff[i], project_dir, ins_mp4)
                ins_map[i] = len(inputs) // 2
                inputs += ["-i", ins_mp4]
                print(f"  clip {i} ({c_base}): HTML/HyperFrames graphic insert muxed under scene audio")
            except Exception as e:
                print(f"  clip {i} insert skipped ({str(e)[:80]})")
    # `offset` is where the dissolve STARTS in the accumulated stream, so the FIRST clip
    # contributes its full length — only the joins shorten the reel. Subtracting xf from the
    # first segment too (as this did) started every dissolve xf too early: the xfade video chain
    # then ran xf short PER JOIN while the acrossfade audio chain did not, so a 6-clip reel ended
    # ~2s of picture before its sound, and every card window was timed against a reel that did
    # not exist. Verified against ffprobe: 3 clips of 5s, xf 0.4 -> 14.2s on both streams.
    # Self-healing zero-credit OCR pass: detect stray baked Veo lettering on non-phone clips and delogo it.
    _ocr_heal = os.environ.get("AUTO_OCR_HEAL", "1") != "0" and os.environ.get("STYLE_CHECK", "1") != "0"
    _shot_prompts = {}
    try:
        _sp_data = json.load(open(os.path.join(project_dir, "shotlist.json"), encoding="utf-8"))
        _shot_prompts = {int(c.get("idx", idx)): (c.get("prompt") or "")
                         for idx, c in enumerate(_sp_data.get("clips") or [])}
    except Exception:
        pass
    fb_clips = _flashback_indices(project_dir)
    base_grade = _reel_grade(project_dir)
    seg = [eff[0]] + [eff[i] - xf for i in range(1, n)]
    for i in range(n):
        # FIT is an identity for a clip that is already 9:16, and saves the reel when a site
        # returns a square or 16:9 generation — a mixed-size join otherwise mis-frames silently.
        c_base = os.path.basename(clips[i])
        m_idx = re.search(r"clip_(\d+)", c_base)
        clip_idx = int(m_idx.group(1)) if m_idx else i
        v_in = ins_map.get(i, i)
        crop_spec = (crops.get(c_base) or crops.get(c_base.removesuffix(".gap.mp4"))
                     or crops.get(f"clip_{clip_idx:03d}.mp4") or crops.get(str(clip_idx)) or crops.get(str(i)))
        cf = _crop_filter(crop_spec) if (crop_spec and i not in ins_map) else ""
        if not cf and _ocr_heal and i not in ins_map:
            _cp = _shot_prompts.get(clip_idx, "")
            if not re.search(r"\b(?:phone|smartphone|mobile|tablet|screen)\b", _cp, re.I):
                try:
                    _vmod = _vision()
                    _fr_bytes = []
                    for _frac in (0.10, 0.25, 0.45, 0.65, 0.85):
                        _r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{eff[i] * _frac:.3f}",
                                             "-i", clips[i], "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                                            capture_output=True)
                        if _r.stdout:
                            _fr_bytes.append(_r.stdout)
                    _hits = []
                    for _bxs in _vmod.ocr_boxes(_fr_bytes):
                        for _x, _y, _bw, _bh, _conf, _txt in _bxs:
                            if (wm_pgm and _x >= 600 and _y >= 1180) or _conf < 0.85 or _bw < 24 or _bh < 12:
                                continue
                            if _bw <= 260 and _bh <= 80 and re.search(r"[A-Za-zऀ-ॿ]{2,}", _txt):
                                _hits.append((_x, _y, _bw, _bh, _txt))
                    if _hits:
                        import io as _io
                        _iw, _ih = Image.open(_io.BytesIO(_fr_bytes[0])).size
                        _clusters = []
                        for _hx, _hy, _hw, _hh, _ht in _hits:
                            _placed = False
                            for _cl in _clusters:
                                _cx0 = min(c[0] for c in _cl)
                                _cy0 = min(c[1] for c in _cl)
                                _cx1 = max(c[0] + c[2] for c in _cl)
                                _cy1 = max(c[1] + c[3] for c in _cl)
                                if _hx <= _cx1 + 60 and _hx + _hw >= _cx0 - 60 and _hy <= _cy1 + 30 and _hy + _hh >= _cy0 - 30:
                                    _cl.append((_hx, _hy, _hw, _hh, _ht))
                                    _placed = True
                                    break
                            if not _placed:
                                _clusters.append([(_hx, _hy, _hw, _hh, _ht)])
                        _dels = []
                        for _cl in _clusters:
                            _x0 = max(2, min(h[0] for h in _cl) - 6)
                            _y0 = max(2, min(h[1] for h in _cl) - 6)
                            _x1 = min(_iw - 2, max(h[0] + h[2] for h in _cl) + 6)
                            _y1 = min(_ih - 2, max(h[1] + h[3] for h in _cl) + 6)
                            if 0 < (_x1 - _x0) <= 280 and 0 < (_y1 - _y0) <= 95:
                                _dels.append(f"delogo=x={_x0}:y={_y0}:w={_x1 - _x0}:h={_y1 - _y0}")
                        if _dels:
                            cf = ",".join(_dels)
                            print(f"  clip {i} ({c_base}): autonomous OCR healed baked text '{_hits[0][4]}' -> {cf}")
                except Exception:
                    pass
        if cf:
            vf = f"{cf},{FIT},format=yuv420p,fps={src_fps},setsar=1"
            reason = (crop_spec.get("reason") if isinstance(crop_spec, dict) else "boundary anomaly heal")
            print(f"  clip {i} ({c_base}): zero-credit edge auto-crop applied ({reason})")
        else:
            vf = f"{FIT},format=yuv420p,fps={src_fps},setsar=1"
        if base_grade != "none":
            grade_name = "vintage_film" if clip_idx in fb_clips else base_grade
            if grade_name in COLOR_GRADES:
                vf += "," + COLOR_GRADES[grade_name]
                if clip_idx in fb_clips:
                    print(f"  clip {i} ({c_base}): flashback grade '{grade_name}' applied")
        if wm_pgm and i not in ins_map:
            vf += "," + _wm_filter(wm_pgm, wm)
        fc.append(f"[{v_in}:v]{vf}[v{i}]")
        af = "aformat=sample_rates=48000:channel_layouts=stereo"
        if _has_audio(clips[i]):
            if VOICE_CLARITY and _has_voice(clips[i]):
                af += "," + VOICE_CLARITY_AF
            af += ",asetpts=PTS-STARTPTS"
            fc.append(f"[{i}:a]{af}[a{i}]")
        else:
            fc.append("anullsrc=channel_layout=stereo:sample_rate=48000,"
                      f"atrim=duration={eff[i]:.3f},asetpts=PTS-STARTPTS[a{i}]")
    vprev, aprev, L = "v0", "a0", seg[0]
    starts = [0.0]
    for i in range(1, n):
        off = L - xf
        fc.append(f"[{vprev}][v{i}]xfade=transition=fade:duration={xf}:offset={off:.3f}[vx{i}]")
        fc.append(f"[{aprev}][a{i}]acrossfade=d={xf}:c1=tri:c2=tri[ax{i}]")
        vprev, aprev = f"vx{i}", f"ax{i}"
        starts.append(off)
        L += seg[i]
    total = L

    # Measure last spoken word in the closing clip so hero speech isn't cut off or buried under a CTA URL.
    last_spoken_end = 0.0
    if clips and _has_voice(clips[-1]):
        try:
            _lsegs = _transcribe(clips[-1]) or []
            _lraw = [[float(w["start"]), float(w["end"]), (w.get("word") or "").strip()]
                     for s in _lsegs for w in (s.get("words") or []) if (w.get("word") or "").strip()]
            _lwords = _clamp_tokens(clips[-1], _lraw)
            if _lwords:
                last_spoken_end = starts[-1] + max(w[1] for w in _lwords)
            elif _lsegs:
                last_spoken_end = starts[-1] + max(float(s.get("end") or 0.0) for s in _lsegs)
        except Exception:  # noqa: BLE001
            pass
    hold_pad = 0.0
    if n >= 2 and "windows" not in _spec(project_dir)[0] and last_spoken_end >= total - 1.8:
        # Leave ~3.8s after closing speech so Moral (post-payoff) and CTA sit sequentially without spoiling earlier clips
        hold_pad = round(min(3.85, max(2.2, (last_spoken_end + 3.85) - total)), 3)
        if hold_pad > 0.15:
            new_total = total + hold_pad
            fc.append(f"[{vprev}]tpad=stop_mode=clone:stop_duration={hold_pad:.3f},trim=duration={new_total:.3f},setpts=PTS-STARTPTS[vhold]")
            fc.append(f"[{aprev}]apad=pad_dur={hold_pad:.3f},atrim=duration={new_total:.3f},asetpts=PTS-STARTPTS[ahold]")
            vprev, aprev, total = "vhold", "ahold", new_total
            print(f"  outro: +{hold_pad:.2f}s held pause so closing speech breathes before CTA")

    # ---- cards: hook over the opener, moral AFTER the closer lands, and CTA last ----
    spec, font = _spec(project_dir)
    windows = []
    if "windows" in spec:
        for w in spec["windows"]:
            windows.append((w["kind"], int(w.get("clip", n - 1)), float(w["start"]), float(w["end"]), w.get("y")))
    elif n >= 2:
        windows.append(("hook", 0, 0.05, min(starts[1] - 0.12, 4.5), None))
        cta_len = min(2.0, max(1.6, total * 0.12)) if hold_pad > 0.15 else min(3.4, max(1.6, total * 0.22))
        c1 = total - 0.20 if hold_pad > 0.15 else (total - 0.35)
        c0 = max(last_spoken_end + 0.15, c1 - cta_len) if hold_pad > 0.15 else (c1 - cta_len)
        if c1 - c0 < 1.5:
            c0 = max(0.5, c1 - 1.5)
        # Land moral on the closing clip right as/after closer speech resolves — never spoil Clip n-2 unless n-1 has no room.
        if hold_pad > 0.15 and last_spoken_end > starts[-1] + 0.2 and (c0 - (last_spoken_end + 0.05)) >= 1.50:
            mi = n - 1
            m0 = last_spoken_end + 0.05
            m1 = min(m0 + 2.0, c0 - 0.10)
        elif hold_pad > 0.15 and total - starts[-1] >= 4.0:
            mi = n - 1
            m0 = max(starts[-1] + 0.45, last_spoken_end - 1.5)
            m1 = min(m0 + 2.0, c0 - 0.12)
        else:
            mi, m0 = n - 1, max(starts[-1] + 0.55, 0.5)
            m1 = min(m0 + 6.4, c0 - 0.6)
            if m1 - m0 < 1.8 and n >= 3:
                mi, m0 = n - 2, starts[-2] + 0.55
                m1 = min(m0 + 4.2, starts[-1] - 0.12)
        windows.append(("moral", mi, m0, m1, None))
        windows.append(("cta", n - 1, c0, c1, None))

    vmap, ninp, cards = vprev, len(inputs) // 2, []
    placed = {}
    for item in windows:
        kind, ci, cs, ce = item[0], item[1], item[2], item[3]
        y_ov = item[4] if len(item) > 4 else None
        lines = (spec.get(kind) or {}).get("lines") or []
        if ce <= cs or not lines:
            continue
        print(f"  card {kind}: {cs:.2f}-{ce:.2f}s (over clip {ci})")
        # the window is in REEL time; the clip it sits over has already been trimmed in this
        # timeline, so the sample window is just the offset back into that clip
        if y_ov is not None:
            y = int(y_ov)
            h = _card_height(lines, font, CARD_WIDTH)
            print(f"    placed at y={y} (card {h}px tall, manual override)")
        else:
            y, h = _place(lines, font, CARD_WIDTH, clips[ci], max(0.0, cs - starts[ci]),
                          max(0.1, ce - starts[ci]))
        png = os.path.join(project_dir, f"caption_{kind}.png")
        caption.render(lines, png, y=y, font=font, width=CARD_WIDTH, **CARD_STYLE)
        # Wik the card's real ink box and the window it occupies so QC can re-ask "is there a face
        # under this?" against the shipped cut, without guessing where the card is.
        _ink = np.asarray(Image.open(png).convert("RGBA").getchannel("A"))
        _ys, _xs = np.where(_ink > 150)
        if len(_ys):
            placed[kind] = {"start": round(cs, 3), "end": round(ce, 3),
                            "y0": int(_ys.min()), "y1": int(_ys.max()),
                            "x0": int(_xs.min()), "x1": int(_xs.max())}
        fade_d = 0.15 if kind == "hook" else 0.20
        inputs += ["-loop", "1", "-t", f"{total:.3f}", "-i", png]
        oi = ninp
        ninp += 1
        fc.append(f"[{oi}:v]format=rgba,fade=t=in:st={cs:.3f}:d={fade_d:.2f}:alpha=1,"
                  f"fade=t=out:st={ce - fade_d:.3f}:d={fade_d:.2f}:alpha=1[capv{oi}]")
        fc.append(f"[{vmap}][capv{oi}]overlay=0:0:enable='between(t,{cs:.3f},{ce:.3f})'[vo{oi}]")
        vmap = f"vo{oi}"
        cards.append(kind)

    subs = _render_sub_cards(clips, starts, eff, placed, project_dir, font)
    for png, cs, ce, _txt in subs:
        inputs += ["-loop", "1", "-t", f"{total:.3f}", "-i", png]
        oi = ninp
        ninp += 1
        fc.append(f"[{oi}:v]format=rgba,fade=t=in:st={cs:.3f}:d=0.05:alpha=1,"
                  f"fade=t=out:st={max(cs, ce - 0.06):.3f}:d=0.06:alpha=1[subv{oi}]")
        fc.append(f"[{vmap}][subv{oi}]overlay=0:0:enable='between(t,{cs:.3f},{ce:.3f})'[vos{oi}]")
        vmap = f"vos{oi}"
    if subs:
        print(f"  subtitles: burned {len(subs)} spoken Hindi line(s)")

    if placed:                       # where each card landed, for QC to re-check by face
        # The window is in PRE-speed reel time; QC samples these times against the SHIPPED cut,
        # so divide by the pace (below) before writing or the check reads the wrong frames.
        try:
            _sp = _speed(project_dir, pre_trim_len=total)
            conv = {k: {**w, "start": round(w["start"] / _sp, 3), "end": round(w["end"] / _sp, 3)}
                    for k, w in placed.items()}
            with open(os.path.join(project_dir, "caption_place.json"), "w") as f:
                json.dump(conv, f, ensure_ascii=False, indent=1)
        except OSError:
            pass
    if subs:
        try:
            _sp = _speed(project_dir, pre_trim_len=total)
            sub_meta = [{"start": round(cs / _sp, 3), "end": round(ce / _sp, 3), "text": txt}
                        for _, cs, ce, txt in subs]
            with open(os.path.join(project_dir, "sub_intervals.json"), "w", encoding="utf-8") as f:
                json.dump(sub_meta, f, ensure_ascii=False, indent=1)
        except OSError:
            pass

    # ---- gentle fade-out so the closing shot never just stops ----
    if TAIL_FADE > 0:
        st = total - TAIL_FADE
        fc.append(f"[{vmap}]fade=t=out:st={st:.3f}:d={TAIL_FADE:g}[vout]")
        fc.append(f"[{aprev}]afade=t=out:st={st:.3f}:d={TAIL_FADE:g}[atail]")
        vmap, aprev = "vout", "atail"

    # ---- the bed sits UNDER the clips' own audio (which carries the narration), never
    #      instead of it ----
    amap, scored = aprev, False
    music = os.path.join(project_dir, "music_raw.mp3")
    if os.path.exists(music):
        # Placement is MEASURED, not assumed. A slow intro (a raga's alap) is silence for many
        # seconds — starting there plays the reel's hook with no music (the darzi-ka-tukda
        # defect: ~14s inaudible). music.analyse measures where the track reaches its body and
        # music_meta.json carries it; old projects without the sidecar fall back to t=0.
        skip = 0.0
        bed_mean = None
        try:
            with open(os.path.join(project_dir, "music_meta.json")) as f:
                meta = json.load(f)
            skip = max(0.0, float(meta.get("level_start") or 0.0))
            bed_mean = meta.get("mean_db")
        except (OSError, ValueError, TypeError):
            # No sidecar (a project from before it existed, or a hand-installed bed): MEASURE the
            # track rather than falling back to t=0. Falling back is what shipped darzi silent —
            # the sidecar was absent, so nothing knew the track opens on a 16.5s alap.
            try:
                m = musiclib.analyse(music)
                skip = max(0.0, float(m.get("level_start") or 0.0))
                bed_mean = m.get("mean_db")
            except Exception:  # noqa: BLE001 — an unreadable bed still mixes, from its head
                pass
        # Feed forward from the skip point; if the skip point alone cannot fill the reel (the
        # body is shorter than the reel), start at 0 instead of running the tail dry.
        mi = ninp
        inputs += ["-i", music]
        ninp += 1
        if skip >= 0.2 and (_dur(music) - skip) < total:
            skip = 0.0
        # Normalise the bed to a TARGET level in the mix rather than a fixed multiplier: a
        # quietly-mastered track must not land doubly quiet under a fixed 0.30. Clamped, because
        # a measured -40 dB bed would otherwise be pushed to a level that swamps the narration.
        vol = MUS_VOL
        if isinstance(bed_mean, (int, float)):
            vol = min(0.60, max(0.06, 10 ** ((BED_TARGET_DB - float(bed_mean)) / 20)))
        if skip >= 0.2:
            print(f"  bed: skipping the track's {skip:.1f}s quiet intro")
        if abs(vol - MUS_VOL) > 1e-3:
            print(f"  bed: level {vol:.2f} (track measures {bed_mean:+.1f} dB, "
                  f"target {BED_TARGET_DB:+.0f})")
        fc.append(f"[{mi}:a]atrim={skip:.3f}:{skip + total:.3f},asetpts=PTS-STARTPTS,"
                  "aformat=sample_rates=48000:channel_layouts=stereo,"
                  "equalizer=f=2800:t=q:w=0.9:g=-3.5,"
                  f"volume={vol:g},afade=t=in:st=0:d=1.4,"
                  f"afade=t=out:st={max(0.0, total - 1.6):.3f}:d=1.6[bed]")
        fc.append(f"[{aprev}][bed]amix=inputs=2:normalize=0:dropout_transition=0[scored]")
        amap, scored = "scored", True

    # ---- pace, last: every window above is in REEL time, and speeding the finished composite
    #      keeps them all valid (a card simply stays up for (ce-cs)/speed seconds). Video and
    #      audio move together, so lip-sync is untouched; atempo holds the pitch. ----
    speed = _speed(project_dir, pre_trim_len=total)
    out_len = total
    if abs(speed - 1.0) > 1e-6:
        fc.append(f"[{vmap}]setpts=(PTS-STARTPTS)/{speed:g}[vsp]")
        # `amap` (post-mix), not `aprev`: the bed is already folded into the mix by this point,
        # so speeding the mix keeps speech and score locked together instead of desyncing them
        fc.append(f"[{amap}]atempo={speed:g}[asp]")
        vmap, amap = "vsp", "asp"
        out_len = total / speed
        print(f"  pace: {speed:g}x -> {out_len:.2f}s")

    out_fps = max(24, int(round(src_fps * speed)))
    subprocess.run(["ffmpeg", "-y", *inputs, "-filter_complex", ";".join(fc),
                    "-map", f"[{vmap}]", "-map", f"[{amap}]",
                    "-c:v", "libx264", "-profile:v", "high", "-level", "4.0",
                    "-pix_fmt", "yuv420p", "-fps_mode", "cfr", "-r", str(out_fps),
                    "-video_track_timescale", "90000", "-c:a", "aac", "-b:a", "192k",
                    "-ar", "48000", "-ac", "2", "-movflags", "+faststart", out],
                   check=True, capture_output=True)
    for c in clips:                       # the compressed temp copies are scratch, always
        if c.endswith(".gap.mp4"):
            for scratch in (c, c + ".asr.json"):
                if os.path.exists(scratch):
                    os.remove(scratch)

    probs = verify_playable(out, out_len)
    if probs:
        print("verify FAILED:", "; ".join(probs), "\n  -> healing (QuickTime-safe re-mux)…")
        _heal(out)
        probs = verify_playable(out, out_len)
        if probs:
            raise RuntimeError("BUILD REJECTED — still broken after heal: " + "; ".join(probs))
        print("  healed OK.")
    layers = [f"captions x{len(cards)}", "score" if scored else "NO SCORE",
              "no VO (narration is in the clips)"]
    if cut:
        layers.append(f"dead-air trimmed {cut:.2f}s")
    if abs(speed - 1.0) > 1e-6:
        layers.append(f"{speed:g}x pace")
    # Always, bed or no bed: the floor is a property of the FINAL, and QC now measures it on
    # every cut. The existence of music_raw.mp3 said nothing about whether a score is audible
    # (the hole that let darzi's silent-intro bed ship), and since 2026-10-18 a reel may carry no
    # bed at all — the score rides in the generated clips. QC reads this instead of guessing.
    try:
        with open(os.path.join(project_dir, "music_bed.json"), "w") as f:
            json.dump({"mean_db": _mean_db(out), "floor": _audio_floor(out)}, f)
    except OSError:
        pass
    print(f"OK -> {out}  ({_dur(out):.2f}s, {n} clips, {', '.join(layers)})  VERIFIED")
    if os.environ.get("HD_UPSCALE", "1") != "0":
        hd_out = os.path.join(project_dir, "final_hd.mp4")
        try:
            upscale_hd(out, hd_out)
            print(f"OK -> {hd_out}  (1080x1920 HD master)")
        except Exception as e:  # noqa: BLE001 — HD upscale must never break the verified cut
            print(f"  HD upscale skipped ({str(e)[:90]})")
    # ---- the folder is the deliverable: the cover and the publishing sheet are part of the
    #      build, so the next reel has them because the pipeline wrote them (see publishing.py).
    #      Never fatal and never silent: the cut, the gate and the sign-off are unaffected.
    try:
        import publishing
        publishing.pack(project_dir)
        publishing.export_bundle(project_dir)
    except Exception as e:  # noqa: BLE001 — a missing pack must not cost a finished cut
        print(f"  publishing pack skipped ({str(e)[:90]}) — write it later with "
              f"python3 automation/publishing.py {project_dir}")
    if absorb:
        _absorb(project_dir)
    return out


if __name__ == "__main__":
    if "--selfcheck" in sys.argv:
        os.environ["STYLE_CHECK"] = "0"                 # offline: no vision gateway
        os.environ["PUBLISH_LLM"] = "0"                 # offline: no LLM for the publish sheet
        os.environ["HD_UPSCALE"] = "0"                  # tested explicitly once below (keep build fast)
        os.environ["SUBTITLES_ASR"] = "0"               # avoid running Whisper again on final_veo in test
        BURNED_SUBS = False                             # synthetic sine clips lack Hindi speech
        _absorb = lambda _d: None                       # never touch the real brain from a test
        d = tempfile.mkdtemp()
        pdir, cdir = os.path.join(d, "demo"), os.path.join(d, "clips", "demo")
        xdir = os.path.join(d, "trim")                  # trim fixtures: NOT clips of the reel
        os.makedirs(pdir)
        os.makedirs(cdir)
        os.makedirs(xdir)
        for i in range(3):
            subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=s=720x1280:d=5",
                            "-f", "lavfi", "-i", "sine=frequency=440:d=5",
                            "-pix_fmt", "yuv420p", "-shortest",
                            os.path.join(cdir, f"clip_{i:03d}.mp4")],
                           check=True, capture_output=True)

        def _clip(name, secs, af):
            p = os.path.join(xdir, name)
            subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"testsrc=s=720x1280:d={secs}",
                            "-f", "lavfi", "-i", af, "-pix_fmt", "yuv420p", "-shortest",
                            "-c:a", "aac", p], check=True, capture_output=True)
            return p

        # clip 0 of the reel is shaped like a generated clip really ships: 1.2s of nothing at the
        # head, a line, a 0.95s pause, a second line, 3.4s of nothing at the tail. The head and
        # the tail go; the pause between the two lines is a breath and MUST survive — the rule
        # this replaced spliced it, 2-4 times per clip, and the owner saw "abrupt back-to-back
        # cuts" (nine of them across one reel).
        say = ("0.5*sin(2*PI*300*t)*(between(mod(t\\,9)\\,1.2\\,2.6)"
               "+between(mod(t\\,9)\\,3.55\\,5.0))")
        subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=s=720x1280:d=9",
                        "-f", "lavfi", "-i", f"aevalsrc={say}:d=9",
                        "-pix_fmt", "yuv420p", "-shortest",
                        os.path.join(cdir, "clip_000.mp4")],
                       check=True, capture_output=True)
        kw = _keep_windows(os.path.join(cdir, "clip_000.mp4"))
        assert kw and len(kw) == 1, f"ONE span per clip, never a splice inside it ({kw})"
        assert 0.4 <= kw[0][0] <= 0.8, f"must start ~PRE before the line, got {kw[0][0]:.2f}"
        assert 5.3 <= kw[0][1] <= 5.9, f"must end ~POST after the line, got {kw[0][1]:.2f}"
        assert kw[0][0] < 1.2 and kw[0][1] > 5.0, \
            f"the span must RUN THROUGH both lines and the pause between them, got {kw[0]}"
        # A clip that speaks and has no dead air at all is left whole too (dadi clip_001): the
        # gate opens and shuts faster than silencedetect's 0.30s, so there is nothing to find.
        solid = _clip("solid.mp4", 5, "aevalsrc=0.5*sin(2*PI*300*t)*between(mod(t\\,0.4)\\,0.0\\,0.2):d=5")
        assert _has_voice(solid), "a gated line must still read as a voice"
        assert _keep_windows(solid) is None, \
            "a clip that speaks with no dead air must be left completely alone"
        # No voice at all: steady ambience, no line. The sound must not cut it — there the picture
        # decides and a human's eye settles it (owner: "taken care of by seeing the video"). Level
        # alone cannot tell these apart, so the dynamic range of the voice band must.
        wordless = _clip("wordless.mp4", 5, "anoisesrc=c=pink:a=0.02:d=5")
        assert not _has_voice(wordless), "steady ambience is not a voice, however loud it is"
        assert _has_voice(os.path.join(cdir, "clip_000.mp4")), "a spoken clip must read as spoken"
        assert _keep_windows(wordless) is None, "a clip with no voice must never be cut by the sound"
        assert len(compress_gaps([wordless])[3]) == 1, \
            "a wordless clip must be reported, not silently left whole"
        print("OK: one span per clip — start late, end early, the pause inside left alone, and a "
              "wordless clip untouched")
        # ---- the baked site logo is FOUND, never hard-coded (and a clean corner is left alone).
        # A scrolling ramp gives every pixel a wide, uniform temporal range; a translucent star is
        # drawn over the corner a site burns its mark into, then the detector must place it there.
        yy, xx = np.mgrid[0:H, 0:W]
        star = ((np.abs(xx - 600) / 26.0) ** (2 / 3)
                + (np.abs(yy - 1150) / 26.0) ** (2 / 3)) <= 1.0

        def _ramp(name, alpha):
            p = os.path.join(d, name)
            enc = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo",
                                    "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", "25",
                                    "-i", "-", "-crf", "10", "-pix_fmt", "yuv420p", p],
                                   stdin=subprocess.PIPE)
            for t in range(40):
                base = (255.0 * ((np.arange(W) + t * 18) % W) / W)[None, :, None]
                fr = base * np.ones(3)[None, None, :] * (1 - alpha * star[..., None])
                enc.stdin.write(np.clip(fr, 0, 255).astype(np.uint8).tobytes())
            enc.stdin.close()
            enc.wait()
            return p

        _, wm = _mark_mask([_ramp("wm.mp4", 0.40)], d)
        assert wm and abs(wm["cx"] - 600) <= 6 and abs(wm["cy"] - 1150) <= 6, \
            f"the baked logo was not found where it was drawn: {wm}"
        assert abs(wm["alpha"] - 0.40) < 0.10, f"the logo's alpha was misread: {wm['alpha']}"
        assert 500 < wm["px"] < 1600, f"the logo's silhouette is the wrong size: {wm['px']}px"
        print(f"OK: the baked logo is found from the clips alone — ({wm['cx']},{wm['cy']}) "
              f"alpha {wm['alpha']}, {wm['px']}px, box {wm['box']} — not a hard-coded box")
        assert _mark_mask([_ramp("plain.mp4", 0.0)], d) == (None, None), \
            "a corner with nothing static in it must NOT be inpainted"
        print("OK: a clean corner yields no mask, so the clip is passed through untouched")
        subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=220:d=20",
                        "-c:a", "libmp3lame", os.path.join(pdir, "music_raw.mp3")],
                       check=True, capture_output=True)
        with open(os.path.join(pdir, "captions.json"), "w", encoding="utf-8") as f:
            json.dump({"font": "rounded",
                       "hook": {"lines": ["हर हफ़्ते की लिस्ट पर", "एक ही चीज़…"]},
                       "moral": {"lines": ["वो तोहफ़े नहीं,", "आपका वक़्त"]},
                       "cta": {"lines": ["Standard Sunrise Foundation"]}}, f)

        out = build(pdir, clips_dir=cdir)
        assert os.path.exists(out), "no reel built"
        assert not verify_playable(out, _dur(out)), "the built reel must actually play"
        # the trimmed reel must be shorter than the naive join of the untrimmed clips
        naive = sum(_dur(c) for c in _clips(cdir)) - 2 * 0.40
        assert _dur(out) < naive - 1.2, \
            f"dead air was not cut: reel {_dur(out):.2f}s vs untrimmed {naive:.2f}s"
        got = sorted(f for f in os.listdir(pdir)
                   if f.startswith("caption_") and f.endswith(".png"))
        assert got == ["caption_cta.png", "caption_hook.png", "caption_moral.png"], got
        for f in got:
            a = np.asarray(Image.open(os.path.join(pdir, f)).convert("RGBA"))[..., 3]
            assert a.max() == 255, f"{f}: the card did not render"
            assert a[int(0.85 * 1280):].max() == 0, f"{f} leaks into the bottom 15%"
        print(f"OK: 3 clips -> a reel that plays ({_dur(out):.2f}s, dead air cut), "
              "three auto-placed cards, none in the bottom 15%")

        # ---- the bed: offline QC used to see only that music_raw.mp3 exists, which passed a
        # reel whose bed was silent through its hook (darzi-ka-tukda). Two things must hold, and
        # only a real build proves them: a bed placed with NO sidecar is MEASURED (not started
        # blindly at t=0), and the finished reel carries its own audibility proof — a floor.
        def _bedfloor(path_):
            import qc
            return qc._audio_floor(path_)

        plain_floor = _bedfloor(out)
        assert plain_floor is not None and plain_floor > -46, \
            f"a reel with a real bed must floor above the defect threshold: {plain_floor}"
        assert os.path.exists(os.path.join(pdir, "music_bed.json")), \
            "the build must record the bed's floor for QC to read"

        # now the defect itself: a bed that opens on a long quiet intro (a raga's alap). With no
        # music_meta.json the assembler must MEASURE where the track reaches its body and skip the
        # intro — the old code started at t=0 and played the reel's whole hook in silence.
        #
        # The reel's own narration has to have GAPS for this to be provable. The source clips above
        # carry a continuous tone, so a bed covering the first three seconds is indistinguishable
        # from one covering the hook. Real narration is spoken lines with silence between them, and
        # the silence must sit in the MIDDLE of a clip — trailing silence is dead air and gets cut.
        # This narration speaks 0-1.25s and 3.75-5s, leaving a 2.5s hole the bed has to fill.
        _gate = "0.5*sin(2*PI*440*t)*(lt(mod(t\\,5)\\,1.25)+gt(mod(t\\,5)\\,3.75))"
        subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=220:d=3",
                        "-f", "lavfi", "-i", "sine=frequency=330:d=25", "-filter_complex",
                        "[0:a]volume=0.004[quiet];[quiet][1:a]concat=n=2:v=0:a=1[out]",
                        "-map", "[out]", "-c:a", "libmp3lame",
                        os.path.join(pdir, "music_raw.mp3")], check=True, capture_output=True)
        os.remove(os.path.join(pdir, "music_meta.json")) \
            if os.path.exists(os.path.join(pdir, "music_meta.json")) else None
        for _i in range(3):
            subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=s=720x1280:d=5",
                            "-f", "lavfi", "-i", f"aevalsrc={_gate}:d=5", "-pix_fmt", "yuv420p",
                            "-shortest", os.path.join(cdir, f"clip_{_i:03d}.mp4")],
                           check=True, capture_output=True)
        alap = build(pdir, clips_dir=cdir)
        m = musiclib.analyse(os.path.join(pdir, "music_raw.mp3"))
        assert m["level_start"] >= 2.0, \
            f"the fixture's quiet intro must be measured (got {m['level_start']}s)"
        assert _bedfloor(alap) > -46, \
            f"a reel whose bed has a quiet intro must still floor above the threshold — the " \
            f"intro should have been skipped, not played: {_bedfloor(alap)}"
        print(f"OK: the bed's audibility is measured from the FINAL (floor {plain_floor:.1f} dB); "
              f"a {m['level_start']:.1f}s quiet intro is skipped, not played through the hook")

        # ---- pace: the reel's own declared speed shortens the reel and keeps every card ------
        json.dump({"opener": "a held breath", "font": "rounded", "quote": "Kabir",
                   "structure": "bookend", "speed": 1.25},
                  open(os.path.join(pdir, "identity.json"), "w", encoding="utf-8"))
        plain = _dur(out)
        fast = build(pdir, clips_dir=cdir)
        assert abs(_dur(fast) - plain / 1.25) < 1.2, \
            f"1.25x pace did not shorten the reel: {_dur(fast):.2f}s vs {plain:.2f}s"
        assert not verify_playable(fast, _dur(fast)), "a paced reel must still play"
        got = sorted(f for f in os.listdir(pdir)
                   if f.startswith("caption_") and f.endswith(".png"))
        assert got == ["caption_cta.png", "caption_hook.png", "caption_moral.png"], got
        # ...and a speed outside what atempo can do in one stage is ignored, not obeyed blindly
        assert _speed(pdir) == 1.25, "the reel's declared speed must be read"
        # the recorded card windows are what QC samples against the SHIPPED cut, so a paced reel
        # must record POST-speed times — a pre-speed window can name a moment past the reel's end
        place = json.load(open(os.path.join(pdir, "caption_place.json"), encoding="utf-8"))
        for k, w in place.items():
            assert w["end"] <= _dur(fast) + 0.2, \
                f"caption_place {k} ends at {w['end']}s, past the paced reel ({_dur(fast):.2f}s)"
        json.dump({"speed": 9.0}, open(os.path.join(pdir, "identity.json"), "w"))
        assert _speed(pdir) == 1.0, "an unusable speed must fall back to the native pace"
        print(f"OK: declared pace applied ({plain:.2f}s -> {_dur(fast):.2f}s), "
              "cards intact, an out-of-range speed ignored")
        hd_test = os.path.join(pdir, "final_hd.mp4")
        upscale_hd(fast, hd_test)
        dims = _run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                     "-show_entries", "stream=width,height", "-of", "csv=p=0", hd_test]).stdout.strip()
        assert dims == "1080,1920", f"HD upscale wrong dimensions: {dims!r}"
        print(f"OK: HD master upscale verified ({dims})")
        assert "crop=" in _crop_filter({"punch_in": 1.1}), "_crop_filter must build punch-in filter"
        # Verify 24fps * 1.0833 -> exact 26fps parity & >5.5s silent beat trim cap
        s8 = os.path.join(xdir, "silent_8s.mp4")
        subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=s=720x1280:r=24:d=8",
                        "-f", "lavfi", "-i", "anoisesrc=c=pink:a=0.002:d=8",
                        "-pix_fmt", "yuv420p", "-shortest", s8], check=True, capture_output=True)
        sc_clips, sc_cut, _, sc_wordless = compress_gaps([s8], src_fps=24)
        assert len(sc_wordless) == 1 and 2.8 <= _dur(sc_clips[0]) <= SILENT_BEAT_MAX + 0.3, \
            f"8s silent beat was not capped to ~{SILENT_BEAT_MAX}s (got {_dur(sc_clips[0]):.2f}s)"
        for _tmp in sc_clips:
            if _tmp.endswith(".gap.mp4") and os.path.exists(_tmp):
                os.remove(_tmp)
        f24 = os.path.join(d, "f24")
        os.makedirs(f24)
        for _i in range(2):
            subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=s=720x1280:r=24:d=4",
                            "-f", "lavfi", "-i", "sine=frequency=440:d=4",
                            "-pix_fmt", "yuv420p", "-shortest",
                            os.path.join(f24, f"clip_{_i:03d}.mp4")], check=True, capture_output=True)
        json.dump({"hook": {"lines": ["टेस्ट"]}, "cta": {"lines": ["पूछिए"]}},
                  open(os.path.join(f24, "captions.json"), "w", encoding="utf-8"))
        json.dump({"speed": 1.0833}, open(os.path.join(f24, "identity.json"), "w"))
        out26 = build(f24, clips_dir=f24)
        assert _src_fps(out26) == 26, f"expected 26 fps for 24*1.0833, got {_src_fps(out26)}"
        ins_mp4 = os.path.join(pdir, "ins_test.mp4")
        render_insert({"title": "बाज़ार की लिस्ट", "lines": ["१. दूध", "२. दवाई"]}, 2.0, pdir, ins_mp4)
        assert os.path.exists(ins_mp4) and _dur(ins_mp4) >= 1.8, "HTML insert plate failed to render"
        print(f"OK: 24->26fps zero-judder verified, 8s silent beat capped to {SILENT_BEAT_MAX}s, "
              f"HTML insert rendered ({_dur(ins_mp4):.2f}s)")

        # ---- Edge cases: horizontal corner wordmark beside a taller wall stripe + CTA EOF clamp ---
        e_dir = os.path.join(d, "edge")
        os.makedirs(e_dir)
        e_clip = os.path.join(e_dir, "edge.mp4")
        veo_box = (xx >= 638) & (xx <= 704) & (yy >= 1245) & (yy <= 1271)   # 67x27 horizontal wordmark (~2.5:1)
        stripe = (xx >= 580) & (xx <= 591) & (yy >= 1040) & (yy <= 1140)    # narrow vertical door/wall trim (high alpha, w_/h_ < 0.5)
        enc_e = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo",
                                  "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", "25",
                                  "-i", "-", "-crf", "10", "-pix_fmt", "yuv420p", e_clip],
                                 stdin=subprocess.PIPE)
        busy_top = np.where((yy < 450) & (((xx // 8 + yy // 8) % 2) == 0), 210.0, 24.0)[..., None]
        for _t in range(40):
            base = (255.0 * ((np.arange(W) + _t * 18) % W) / W)[None, :, None]
            att = np.where(veo_box, 0.50, np.where(stripe, 0.65, 0.0))
            fr_roi = base * np.ones(3)[None, None, :] * (1 - att[..., None])
            fr = np.where((yy >= 990)[..., None], fr_roi, busy_top * np.ones(3)[None, None, :])
            enc_e.stdin.write(np.clip(fr, 0, 255).astype(np.uint8).tobytes())
        enc_e.stdin.close()
        enc_e.wait()
        pgm_e, wm_e = _mark_mask([e_clip], e_dir)
        assert wm_e and 630 <= wm_e["cx"] <= 712 and 1235 <= wm_e["cy"] <= 1279, \
            f"horizontal corner wordmark beside vertical stripe was missed: {wm_e}"
        edge_wm = {"box": [638, 1252, 718, 1279]}
        wmf = _wm_filter(pgm_e, edge_wm)
        assert wmf.startswith("delogo="), f"border-adjacent watermark must use delogo (not removelogo): {wmf}"
        eof_y, _ = _place(["Call elders tonight"], "editorial", W, e_clip, 8.0, 10.0)
        assert eof_y != 96, f"post-outro EOF clamp fell back to y=96: got {eof_y}"
        print(f"OK: edge cases passed — horizontal corner wordmark detected at ({wm_e['cx']},{wm_e['cy']}), "
              f"border filter={wmf}, & EOF card window clamped cleanly (y={eof_y})")
        raise SystemExit(0)

    if len(sys.argv) < 2:
        raise SystemExit("usage: python3 assemble.py projects/<name>")
    build(sys.argv[1])
