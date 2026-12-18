"""studio.py — local living storyboard & QC sign-off board (127.0.0.1 only).

Reads state.db and projects/<name>/ directly so there is no second schema to maintain.
Shows library cards, final cut player, source clips filmstrip, script/shotlist/publishing
details, eye-review artifacts, and a 1-click sign-off action.

    python3 automation/studio.py [port]          # default port 4750, opens browser
    python3 automation/studio.py --no-open 4750
    python3 automation/studio.py --selfcheck
"""
import glob
import json
import mimetypes
import os
import sys
import threading
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_DIR)
if _DIR not in sys.path:
    sys.path.insert(0, _DIR)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from state import State  # noqa: E402
import qc                # noqa: E402

PROJECTS_DIR = os.path.join(ROOT, "projects")


def _safe_name(name: str) -> str:
    if not name or "/" in name or "\\" in name or ".." in name:
        return ""
    p = os.path.join(PROJECTS_DIR, name)
    return name if os.path.isdir(p) else ""


def _read_json(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _read_text(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except Exception:
        return ""


def list_projects() -> list:
    st = State()
    try:
        qcs = {q["project"]: q for q in st.qc_verdicts()}
        eyes = {}
        for r in st.db.execute("SELECT project, fp, by, note, at FROM eye_review"):
            eyes[r["project"]] = dict(r)
    finally:
        st.close()

    out = []
    if not os.path.isdir(PROJECTS_DIR):
        return out
    for name in sorted(os.listdir(PROJECTS_DIR)):
        pdir = os.path.join(PROJECTS_DIR, name)
        if not os.path.isdir(pdir):
            continue
        q = qcs.get(name)
        has_veo = os.path.exists(os.path.join(pdir, "final_veo.mp4"))
        has_hd = os.path.exists(os.path.join(pdir, "final_hd.mp4"))
        has_fin = has_veo or os.path.exists(os.path.join(pdir, "final.mp4"))
        ident = _read_json(os.path.join(pdir, "identity.json"), {}) or {}
        shot = _read_json(os.path.join(pdir, "shotlist.json"), {}) or {}
        out.append({
            "name": name,
            "title": shot.get("title") or name,
            "has_final": has_fin,
            "has_hd": has_hd,
            "has_cover": os.path.exists(os.path.join(pdir, "cover.png")),
            "qc": "pass" if (q and q["ok"]) else "held" if q else "unchecked",
            "block": q["block_n"] if q else 0,
            "gate": q["gate_n"] if q else 0,
            "signed_by": (eyes.get(name) or {}).get("by"),
            "speed": ident.get("speed"),
            "moral": ident.get("moral") or "",
        })
    return out


def project_detail(name: str) -> dict:
    safe = _safe_name(name)
    if not safe:
        return {}
    pdir = os.path.join(PROJECTS_DIR, safe)
    clips_proj = sorted(glob.glob(os.path.join(pdir, "clips", "clip_*.mp4")))
    clips_root = sorted(glob.glob(os.path.join(ROOT, "clips", safe, "clip_*.mp4")))
    clips = clips_proj or clips_root

    finals = [f for f in ("final_hd.mp4", "final_veo.mp4", "final.mp4")
              if os.path.exists(os.path.join(pdir, f))]

    st = State()
    try:
        qcs = st.qc_verdicts(safe)
        eye_row = st.eye_review(safe)
        eye_sig = dict(eye_row) if eye_row else None
    finally:
        st.close()

    return {
        "name": safe,
        "finals": finals,
        "clips": [{"idx": i, "src": f"/media/{safe}/clip/{os.path.basename(c)}"} for i, c in enumerate(clips)],
        "script": _read_text(os.path.join(pdir, "script.md")),
        "publishing": _read_text(os.path.join(pdir, "publishing.md")),
        "shotlist": _read_json(os.path.join(pdir, "shotlist.json"), {}),
        "identity": _read_json(os.path.join(pdir, "identity.json"), {}),
        "captions": _read_json(os.path.join(pdir, "captions.json"), {}),
        "eye_review": _read_json(os.path.join(pdir, "eye_review.json"), {}),
        "eye_signed": eye_sig,
        "qc": dict(qcs[0]) if qcs else None,
        "has_cover": os.path.exists(os.path.join(pdir, "cover.png")),
        "has_sheet": os.path.exists(os.path.join(pdir, "eye_review_sheet.png")),
    }


_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AI Video Gen Lab — Living Storyboard</title>
<style>
:root{--bg:#0d1017;--card:#151a24;--muted:#8a94a6;--fg:#eef2f7;--acc:#f59e0b;--ok:#22c55e;--held:#ef4444;--line:#242c3c}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif}
header{display:flex;align-items:center;justify-content:space-between;padding:14px 22px;border-bottom:1px solid var(--line);background:#10141d;position:sticky;top:0;z-index:10}
header h1{margin:0;font-size:16px;letter-spacing:.3px}header span{color:var(--acc)}
main{display:grid;grid-template-columns:300px 1fr;min-height:calc(100vh - 52px)}
aside{border-right:1px solid var(--line);padding:12px;overflow-y:auto;max-height:calc(100vh - 52px)}
.proj{padding:10px 12px;border:1px solid var(--line);border-radius:10px;margin-bottom:8px;cursor:pointer;background:var(--card)}
.proj:hover,.proj.active{border-color:var(--acc)}
.proj .t{font-weight:600;display:flex;justify-content:space-between;gap:8px}
.badge{font-size:11px;padding:1px 7px;border-radius:999px;font-weight:600}
.b-pass{background:#14532d;color:#86efac}.b-held{background:#7f1d1d;color:#fca5a5}.b-unchecked{background:#1e293b;color:#cbd5e1}
section#detail{padding:20px 26px;overflow-y:auto}
.row{display:flex;gap:20px;flex-wrap:wrap;align-items:flex-start}
.panel{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px;flex:1;min-width:260px}
video{border-radius:10px;background:#000;max-height:540px;width:auto;max-width:100%}
.strip{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:10px;margin-top:10px}
.clip-card{background:#0f131b;border:1px solid var(--line);border-radius:8px;padding:8px}
.clip-card video{width:100%;max-height:240px}
pre{white-space:pre-wrap;word-break:break-word;background:#0b0e14;border:1px solid var(--line);padding:10px;border-radius:8px;max-height:300px;overflow:auto;font-size:12px}
button{background:var(--acc);color:#111;border:0;border-radius:8px;padding:8px 14px;font-weight:700;cursor:pointer}
button:disabled{opacity:.5;cursor:wait}
input{background:#0b0e14;color:var(--fg);border:1px solid var(--line);border-radius:8px;padding:7px 10px}
</style>
</head>
<body>
<header>
  <h1><span>●</span> AI Video Gen Lab — Living Storyboard</h1>
  <div id="status" style="color:var(--muted);font-size:12px">Loading…</div>
</header>
<main>
  <aside id="list"></aside>
  <section id="detail"><p style="color:var(--muted)">Select a reel from the left rail.</p></section>
</main>
<script>
let current = null;
async function loadList(){
  const res = await fetch('/api/projects').then(r=>r.json());
  document.getElementById('status').textContent = res.length + ' projects on disk';
  const el = document.getElementById('list');
  el.innerHTML = '';
  for(const p of res){
    const div = document.createElement('div');
    div.className = 'proj' + (current === p.name ? ' active' : '');
    div.innerHTML = `<div class="t"><span>${p.name}</span><span class="badge b-${p.qc}">${p.qc.toUpperCase()}</span></div>
      <div style="font-size:12px;color:var(--muted);margin-top:4px">${p.has_hd?'1080p HD · ':''}${p.has_final?'Final Ready':'No final cut'}${p.signed_by?' · Signed: '+p.signed_by:''}</div>`;
    div.onclick = ()=>openProj(p.name);
    el.appendChild(div);
  }
  if(!current && res.length) openProj((res.find(x=>x.has_final)||res[0]).name);
}
async function openProj(name){
  current = name;
  const d = await fetch('/api/project/' + encodeURIComponent(name)).then(r=>r.json());
  const det = document.getElementById('detail');
  const finOpts = (d.finals||[]).map(f=>`<option value="${f}">${f}</option>`).join('');
  const firstFin = (d.finals||[])[0];
  det.innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:14px;flex-wrap:wrap;gap:10px">
      <h2 style="margin:0">${d.shotlist?.title || name} <small style="color:var(--muted);font-weight:400">(${name})</small></h2>
      <div style="display:flex;gap:8px;align-items:center">
        <input id="who" value="${d.eye_signed?.by || 'Cherish'}" placeholder="Reviewer name" style="width:130px">
        <input id="note" placeholder="Sign-off note (optional)" style="width:220px">
        <button id="signBtn" onclick="signOff('${name}')">Sign Off Cut</button>
      </div>
    </div>
    <div id="signMsg" style="margin-bottom:10px;color:var(--acc)"></div>
    <div class="row">
      <div class="panel" style="max-width:340px">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
          <strong>Final Cut</strong>
          ${finOpts ? `<select id="finSel" onchange="document.getElementById('mainVid').src='/media/${name}/'+this.value">${finOpts}</select>` : ''}
        </div>
        ${firstFin ? `<video id="mainVid" controls src="/media/${name}/${firstFin}"></video>` : '<p style="color:var(--muted)">No final video built yet.</p>'}
      </div>
      <div class="panel">
        <strong>Identity & QC</strong>
        <pre>${JSON.stringify({identity:d.identity, captions:d.captions, qc:d.qc, eye_signed:d.eye_signed}, null, 2)}</pre>
        ${d.has_cover ? `<strong>Cover Art</strong><br><img src="/media/${name}/cover.png" style="max-height:220px;border-radius:8px;margin-top:6px">` : ''}
      </div>
    </div>
    <div class="panel" style="margin-top:16px">
      <strong>Source Clips Filmstrip (${(d.clips||[]).length} clips)</strong>
      <div class="strip">${(d.clips||[]).map(c=>`<div class="clip-card"><div style="font-size:11px;color:var(--muted);margin-bottom:4px">Clip ${c.idx}</div><video controls src="${c.src}"></video></div>`).join('')}</div>
    </div>
    <div class="row" style="margin-top:16px">
      <div class="panel"><strong>Script (script.md)</strong><pre>${(d.script||'').replace(/</g,'&lt;')}</pre></div>
      <div class="panel"><strong>Publishing Sheet (publishing.md)</strong><pre>${(d.publishing||'').replace(/</g,'&lt;')}</pre></div>
    </div>`;
}
async function signOff(name){
  const btn = document.getElementById('signBtn');
  btn.disabled = true;
  const body = {who: document.getElementById('who').value || 'Reviewer', note: document.getElementById('note').value || ''};
  const r = await fetch('/api/signoff/' + encodeURIComponent(name), {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)}).then(x=>x.json());
  document.getElementById('signMsg').textContent = r.ok ? `Signed off (live=${r.live}, blocks=${r.block_n}, gates=${r.gate_n})` : (r.error || 'Error');
  btn.disabled = false;
  loadList();
}
loadList();
</script>
</body>
</html>
"""


class StudioHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        return host in ("127.0.0.1", "localhost", "")

    def _send_json(self, code: int, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _serve_file(self, path: str):
        if not os.path.isfile(path):
            self.send_error(404)
            return
        size = os.path.getsize(path)
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        status = 200
        if rng and rng.startswith("bytes="):
            parts = rng[6:].split("-", 1)
            start = int(parts[0] or 0)
            end = int(parts[1]) if parts[1] else size - 1
            end = min(end, size - 1)
            status = 206
        length = max(0, end - start + 1)
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with open(path, "rb") as f:
            f.seek(start)
            rem = length
            while rem > 0:
                chunk = f.read(min(65536, rem))
                if not chunk:
                    break
                self.wfile.write(chunk)
                rem -= len(chunk)

    def do_GET(self):
        if not self._host_ok():
            self.send_error(400, "local host only")
            return
        path = urllib.parse.unquote(self.path.split("?", 1)[0])
        if path == "/":
            b = _HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        if path == "/api/projects":
            self._send_json(200, list_projects())
            return
        if path.startswith("/api/project/"):
            name = path[len("/api/project/"):]
            d = project_detail(name)
            self._send_json(200 if d else 404, d or {"error": "not found"})
            return
        if path.startswith("/media/"):
            parts = [p for p in path[len("/media/"):].split("/") if p]
            if len(parts) < 2 or any(".." in p for p in parts):
                self.send_error(403)
                return
            name = _safe_name(parts[0])
            if not name:
                self.send_error(404)
                return
            if parts[1] == "clip" and len(parts) == 3 and ".." not in parts[2]:
                p1 = os.path.join(PROJECTS_DIR, name, "clips", parts[2])
                p2 = os.path.join(ROOT, "clips", name, parts[2])
                self._serve_file(p1 if os.path.isfile(p1) else p2)
                return
            if len(parts) == 2 and parts[1] in ("final_veo.mp4", "final_hd.mp4", "final.mp4", "cover.png", "eye_review_sheet.png"):
                self._serve_file(os.path.join(PROJECTS_DIR, name, parts[1]))
                return
            self.send_error(403)
            return
        self.send_error(404)

    def do_POST(self):
        if not self._host_ok():
            self.send_error(400, "local host only")
            return
        path = urllib.parse.unquote(self.path.split("?", 1)[0])
        if path.startswith("/api/signoff/"):
            name = _safe_name(path[len("/api/signoff/"):])
            if not name:
                self._send_json(404, {"ok": False, "error": "project not found"})
                return
            n = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(n).decode("utf-8") or "{}") if n else {}
            who = (payload.get("who") or "Reviewer").strip()
            note = (payload.get("note") or "").strip() or None
            pdir = os.path.join(PROJECTS_DIR, name)
            r = qc.Reel(pdir)
            if not r.final:
                self._send_json(400, {"ok": False, "error": "no final cut on disk"})
                return
            st = State()
            try:
                st.record_eye_review(r.name, r.fp, who, note)
                v = qc.run(pdir, st=st)
                self._send_json(200, {
                    "ok": True, "live": v.get("live"),
                    "block_n": len(v.get("block") or []), "gate_n": len(v.get("gate") or []),
                })
            finally:
                st.close()
            return
        self.send_error(404)


def serve(port: int = 4750, open_browser: bool = True):
    srv = ThreadingHTTPServer(("127.0.0.1", port), StudioHandler)
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    print(f"[studio] Living Storyboard running at {url}  (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[studio] stopped")
    finally:
        srv.server_close()


if __name__ == "__main__":
    if "--selfcheck" in sys.argv:
        import urllib.request
        srv = ThreadingHTTPServer(("127.0.0.1", 0), StudioHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            html_body = urllib.request.urlopen(base + "/", timeout=5).read().decode()
            assert "Living Storyboard" in html_body
            projs = json.loads(urllib.request.urlopen(base + "/api/projects", timeout=5).read().decode())
            assert isinstance(projs, list)
            if projs:
                det = json.loads(urllib.request.urlopen(base + "/api/project/" + projs[0]["name"], timeout=5).read().decode())
                assert det["name"] == projs[0]["name"]
            # Path traversal must be rejected
            try:
                urllib.request.urlopen(base + "/media/dadaji-ki-yadein/../../.env", timeout=5)
                raise AssertionError("traversal should not succeed")
            except urllib.error.HTTPError as e:
                assert e.code in (403, 404)
            print(f"OK: studio HTTP server verified ({len(projs)} project(s), traversal blocked)")
        finally:
            srv.shutdown()
            srv.server_close()
        raise SystemExit(0)

    open_br = "--no-open" not in sys.argv
    port_arg = next((int(a) for a in sys.argv[1:] if a.isdigit()), 4750)
    serve(port=port_arg, open_browser=open_br)
