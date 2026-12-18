"""reference.py — local reference-video pacing & hook analyzer (zero paid APIs).

Given a local clip or URL (YouTube Short, Reel, TikTok), extracts:
  * duration, aspect, cut timestamps & average shot length (ffmpeg scene detect)
  * perceptual audio energy profile (music._ebur128_timeline)
  * optional speech transcript (mlx_whisper / faster_whisper)
and compiles a compact pacing blueprint (`brief_text`) for `agents.write_script`.

    python3 automation/reference.py <url_or_mp4>
    python3 automation/reference.py --selfcheck
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

_DIR = os.path.dirname(os.path.abspath(__file__))
if _DIR not in sys.path:
    sys.path.insert(0, _DIR)


def _run(cmd, timeout=180):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def fetch(source: str, work_dir: str) -> str:
    """Return local video path for a file path or URL (downloads via yt-dlp when URL)."""
    if os.path.exists(source):
        return os.path.abspath(source)
    if not re.match(r"^https?://", source, re.I):
        raise FileNotFoundError(f"reference not found: {source}")
    ytdlp = shutil.which("yt-dlp")
    if not ytdlp:
        raise RuntimeError("yt-dlp not on PATH — cannot download reference URL")
    out_tpl = os.path.join(work_dir, "ref.%(ext)s")
    r = _run([ytdlp, "-f", "mp4/bestvideo[ext=mp4]+bestaudio[ext=m4a]/best",
              "--merge-output-format", "mp4", "-o", out_tpl, "--no-warnings", source])
    if r.returncode != 0:
        raise RuntimeError(f"yt-dlp failed: {r.stderr.strip()[:200]}")
    for f in os.listdir(work_dir):
        if f.startswith("ref.") and f.endswith((".mp4", ".mov", ".mkv", ".webm")):
            return os.path.join(work_dir, f)
    raise RuntimeError("yt-dlp completed but no video file was produced")


def _probe(path: str) -> dict:
    r = _run(["ffprobe", "-v", "error", "-show_entries",
              "format=duration:stream=codec_type,width,height", "-of", "json", path])
    try:
        d = json.loads(r.stdout)
        vs = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"), {})
        return {
            "duration": round(float(d.get("format", {}).get("duration") or 0.0), 2),
            "width": int(vs.get("width") or 0),
            "height": int(vs.get("height") or 0),
        }
    except Exception:
        return {"duration": 0.0, "width": 0, "height": 0}


def detect_cuts(path: str, threshold: float = 0.28) -> list:
    """Return sorted timestamps (seconds) where scene changes exceed `threshold`."""
    r = _run(["ffmpeg", "-hide_banner", "-i", path,
              "-vf", f"select='gt(scene,{threshold})',showinfo", "-f", "null", "-"])
    cuts = [round(float(m), 2) for m in re.findall(r"pts_time:\s*([\d.]+)", r.stderr)]
    # Collapse double-triggers within 0.4s
    dedup = []
    for t in sorted(cuts):
        if not dedup or t - dedup[-1] >= 0.4:
            dedup.append(t)
    return dedup


def _transcribe(path: str) -> str:
    """Best-effort local transcript via assemble._whisper or faster_whisper (empty when skipped)."""
    if os.environ.get("REF_NO_ASR") == "1":
        return ""
    try:
        import assemble
        segs = assemble._whisper(path)
        return " ".join(s.get("text", "").strip() for s in segs if s.get("text")).strip()
    except Exception:
        return ""


def analyze(source: str, threshold: float = 0.28) -> dict:
    """Analyze a local video or URL and return its pacing, energy, and transcript blueprint."""
    tmp = tempfile.mkdtemp(prefix="ref_")
    path = fetch(source, tmp)
    meta = _probe(path)
    dur = meta["duration"]
    cuts = detect_cuts(path, threshold=threshold)
    shot_bounds = [0.0] + [c for c in cuts if 0.2 < c < max(0.2, dur - 0.2)] + ([dur] if dur > 0 else [])
    shot_lens = [round(shot_bounds[i + 1] - shot_bounds[i], 2) for i in range(len(shot_bounds) - 1)]

    import music
    pts = music._ebur128_timeline(path, max_scan=max(60.0, dur + 5))
    peak_t = music.best_window(pts, window_secs=min(8.0, max(2.0, dur * 0.25))) if pts else 0.0
    transcript = _transcribe(path)

    return {
        "source": source,
        "duration_s": dur,
        "resolution": f"{meta['width']}x{meta['height']}",
        "cut_timestamps": cuts,
        "shot_count": len(shot_lens) or 1,
        "shot_durations_s": shot_lens,
        "avg_shot_s": round(sum(shot_lens) / len(shot_lens), 2) if shot_lens else dur,
        "peak_energy_at_s": peak_t,
        "transcript": transcript[:1200],
    }


def brief_text(info: dict) -> str:
    """Format an analyzed reference dict as a concise pacing blueprint for Agent 1."""
    lines = [
        f"- Target duration: ~{info.get('duration_s', 30)}s across {info.get('shot_count', 5)} shots "
        f"(avg shot {info.get('avg_shot_s', 5)}s).",
        f"- Cut timestamps: {info.get('cut_timestamps') or 'continuous / dissolve'}.",
        f"- Peak audio energy lands near {info.get('peak_energy_at_s', 0)}s.",
    ]
    if info.get("transcript"):
        lines.append(f"- Reference hook/transcript rhythm (style reference only): {info['transcript'][:400]}")
    return "\n".join(lines)


if __name__ == "__main__":
    if "--selfcheck" in sys.argv:
        os.environ["REF_NO_ASR"] = "1"
        d = tempfile.mkdtemp()
        v = os.path.join(d, "sample.mp4")
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error",
             "-f", "lavfi", "-i", "color=c=red:s=360x640:d=2",
             "-f", "lavfi", "-i", "color=c=blue:s=360x640:d=2",
             "-f", "lavfi", "-i", "color=c=green:s=360x640:d=2",
             "-f", "lavfi", "-i", "sine=frequency=440:d=6",
             "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
             "-map", "[v]", "-map", "3:a", "-pix_fmt", "yuv420p", v],
            check=True,
        )
        info = analyze(v, threshold=0.20)
        assert abs(info["duration_s"] - 6.0) < 0.3, f"bad duration: {info}"
        assert info["shot_count"] >= 3, f"expected >=3 shots from 3 hard color cuts: {info}"
        bt = brief_text(info)
        assert "Target duration" in bt and "Cut timestamps" in bt
        print(f"OK: reference analyzer detected {info['shot_count']} shots across {info['duration_s']}s ({info['cut_timestamps']})")
        raise SystemExit(0)

    if len(sys.argv) < 2:
        raise SystemExit("usage: python3 automation/reference.py <url_or_mp4>")
    res = analyze(sys.argv[1])
    print(json.dumps(res, indent=2, ensure_ascii=False))
    print("\n--- PACING BRIEF ---\n" + brief_text(res))
