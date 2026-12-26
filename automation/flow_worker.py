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

def exec_js(js_code: str) -> str:
    escaped_js = js_code.replace('\\', '\\\\').replace('"', '\\"')
    pin = os.environ.get("FLOW_PROJECT_URL", "project/")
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
    })()''')


def attach_anchor(img_path: str) -> bool:
    """Upload & attach a visual reference frame PNG/JPG as a Flow Ingredient chip for cross-clip consistency."""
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
        pm.dispatchEvent(new DragEvent('drop', {{dataTransfer: dt, bubbles: true, cancelable: true}}));
        return 'dropped';
    }})()'''
    if "dropped" not in exec_js(js_up):
        return False
    time.sleep(2.2)
    # Verify chip attached in bar; if uploaded to Recent list only, pick it from Add ingredients
    has_chip = exec_js(f'''(function(){{
        return Array.from(document.querySelectorAll('button')).some(b => (b.getAttribute('aria-label')||'').includes({json.dumps(name)})) ? 'yes' : 'no';
    }})()''')
    if has_chip == "yes":
        return True
    exec_js('''document.querySelector('button[aria-label="Add ingredients to the prompt box"]')?.click()''')
    time.sleep(0.8)
    picked = exec_js(f'''(function(){{
        const it = Array.from(document.querySelectorAll('button.asset-item')).find(b => (b.innerText||'').includes({json.dumps(name)}));
        if (it) {{ it.click(); return 'picked'; }}
        return 'miss';
    }})()''')
    time.sleep(1.2)
    exec_js('document.body.click()')
    return "picked" in picked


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

def poll_render(initial_posters: set, timeout: float = 240.0) -> str:
    start = time.time()
    last_pct = ""

    while time.time() - start < timeout:
        js = '''(function(){
            const body = document.body.innerText || "";
            const pcts = (body.match(/\\b([1-9]?\\d)%/g) || []).filter(p => p !== "100%");
            const hasError = /Sorry, this video failed to generate|We noticed some unusual activity/i.test(body);
            return JSON.stringify({
                pct: pcts.length ? pcts[0] : null,
                hasError: hasError
            });
        })()'''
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

def run_pipeline(project: str = "javni-ki-dhun"):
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
        print(f"  existing posters before submit: {len(initial_posters)}")

        anchor_p = job["first_png"] if "first_png" in job.keys() else None
        if not anchor_p and idx > 0:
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
        new_poster = poll_render(initial_posters, timeout=180.0)
        
        st.set_status(job["id"], "downloading", site="flow", account="a1")
        download_poster(new_poster, dest)
        
        st.set_status(job["id"], "done", video_path=dest)
        print(f"Clip {idx} successfully generated and recorded!")
        time.sleep(2)
        
    st.close()
    print("\nAll clips for project finished! Now triggering assembly & craft QC...")
    from runner import stitch_done_projects
    st2 = State()
    stitch_done_projects(st2)
    st2.close()

if __name__ == "__main__":
    proj = sys.argv[1] if len(sys.argv) > 1 else "dadaji-ki-yadein"
    run_pipeline(proj)
