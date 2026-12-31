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

def _chrome_pids() -> list:
    res = subprocess.run(["pgrep", "-x", "Google Chrome"], capture_output=True, text=True)
    return [int(p) for p in res.stdout.split() if p.strip().isdigit()]


def exec_js(js_code: str, match_url: str = None) -> str:
    pids = _chrome_pids()
    if not pids:
        return ""
    pin = match_url or os.environ.get("FLOW_PROJECT_URL", "project/")
    jxa = f'''
    const pids = {json.dumps(pids)};
    const pin = {json.dumps(pin)};
    const code = {json.dumps(js_code)};
    let out = "";
    for (const pid of pids) {{
        try {{
            const app = Application(pid);
            for (const w of app.windows()) {{
                for (const t of w.tabs()) {{
                    if ((t.url() || "").includes(pin)) {{
                        const r = t.execute({{javascript: code}});
                        out = (r === undefined || r === null) ? "" : String(r);
                        break;
                    }}
                }}
                if (out) break;
            }}
            if (out) break;
        }} catch (e) {{}}
    }}
    out;
    '''
    res = subprocess.run(['osascript', '-l', 'JavaScript', '-'], input=jxa, capture_output=True, text=True)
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
    """Close open CDK overlay dialogs without touching Clear-prompt or attached Ingredient chips."""
    js = '''(function(){
        let closed = 0;
        const ov = document.querySelector(".cdk-overlay-container");
        if (ov) {
            const closeBtns = Array.from(ov.querySelectorAll("button")).filter(b =>
                (b.innerText||"").trim().toLowerCase() === "close" ||
                (b.getAttribute("aria-label")||"").toLowerCase().includes("close")
            );
            closeBtns.forEach(b => { b.click(); closed++; });
            const bd = ov.querySelector(".cdk-overlay-backdrop");
            if (bd) { bd.click(); closed++; }
        }
        return closed;
    })()'''
    return exec_js(js)

def _trusted_submit(match_url: str = None) -> bool:
    """Bring the Flow Chrome window forward and press Return via System Events so Angular treats submit as trusted."""
    pids = _chrome_pids()
    if not pids:
        return False
    pin = match_url or os.environ.get("FLOW_PROJECT_URL", "project/")
    focus_jxa = f'''
    const pids = {json.dumps(pids)};
    const pin = {json.dumps(pin)};
    let focused = "";
    for (const pid of pids) {{
        try {{
            const app = Application(pid);
            for (const w of app.windows()) {{
                const tabs = w.tabs();
                for (let i = 0; i < tabs.length; i++) {{
                    if ((tabs[i].url() || "").includes(pin)) {{
                        w.activeTabIndex = i + 1;
                        w.index = 1;
                        app.activate();
                        delay(0.3);
                        focused = "focused";
                        break;
                    }}
                }}
                if (focused) break;
            }}
            if (focused) break;
        }} catch (e) {{}}
    }}
    focused;
    '''
    res = subprocess.run(["osascript", "-l", "JavaScript", "-"], input=focus_jxa, capture_output=True, text=True)
    if "focused" not in (res.stdout or ""):
        return False
    exec_js('''(function(){
        const pm = document.querySelector("div.ProseMirror");
        if (!pm) return;
        pm.focus();
        const s = window.getSelection();
        if (s) { s.selectAllChildren(pm); s.collapseToEnd(); }
    })()''', match_url=match_url)
    time.sleep(0.25)
    key_res = subprocess.run(
        ["osascript", "-e", 'tell application "System Events" to key code 36'],
        capture_output=True, text=True,
    )
    return key_res.returncode == 0


def get_posters() -> list:
    """Return video thumbnail URLs in feed order (top newest card first), excluding Image/Character tiles."""
    js = '''(function(){
        const vthumbs = Array.from(document.querySelectorAll('img[alt="Generated video thumbnail"]'))
            .filter(im => im.src && im.naturalWidth > 80);
        const posters = vthumbs.length ? vthumbs : Array.from(document.querySelectorAll("img")).filter(im =>
            (im.src && im.src.includes("flow-content.google")) ||
            (im.alt !== "Tile displaying a user's image" && im.alt !== "Character thumbnail" && im.height > 150 && im.height > im.width)
        );
        return JSON.stringify(posters.map(p => p.src));
    })()'''
    raw = exec_js(js)
    try:
        return json.loads(raw)
    except Exception:
        return []


def get_image_tiles() -> list:
    """Return URLs of Nano Banana generated image tiles currently rendered in Flow."""
    js = '''(function(){
        const imgs = Array.from(document.querySelectorAll("img")).filter(im =>
            im.alt === "Tile displaying a user's image" && im.naturalWidth > 80 && im.src
        );
        return JSON.stringify(imgs.map(i => i.src));
    })()'''
    raw = exec_js(js)
    try:
        return json.loads(raw)
    except Exception:
        return []


def _ui_labels() -> list:
    """Extract readable settings labels from the Settings trigger / overlay."""
    raw = exec_js('''(function(){
        const pill = document.querySelector('button[aria-label="Settings trigger"]');
        const ov = document.querySelector('.cdk-overlay-container');
        return JSON.stringify({
            pill: (pill?.innerText || "").replace(/\\s+/g, " ").trim(),
            ov: (ov?.innerText || "").replace(/\\s+/g, " ").trim()
        });
    })()''')
    try:
        return json.loads(raw)
    except Exception:
        return {}


def ensure_settings(outputs: str = "x1", model: str = "Veo 3.1 - Lite",
                    media: str = "Video", mode: str = None, aspect: str = None):
    """Enforce Flow generation controls (Image/Video, Frames/Ingredients, aspect, model, x1-x4)."""
    dismiss_modals()
    exec_js('document.querySelector(".cdk-overlay-backdrop")?.click()')
    time.sleep(0.2)
    cur = _ui_labels().get("pill", "")
    need_aspect = aspect == "9:16" and "crop_9_16" not in cur
    need_media = (media == "Image" and "Nano" not in cur) or (media == "Video" and "Video" not in cur)
    if cur and outputs in cur and model in cur and not need_aspect and not need_media and mode is None:
        return
    opened = exec_js('''(function(){
        const pill = document.querySelector('button[aria-label="Settings trigger"]') ||
            Array.from(document.querySelectorAll("button, [role='button']")).find(el =>
                /Veo\\s*3\\.1|Nano\\s*Banana|\\bx[1-4]\\b/.test(el.innerText || ""));
        if (pill) { pill.click(); return "opened"; }
        return "no_pill";
    })()''')
    if "opened" not in opened:
        return
    time.sleep(0.5)
    for target in [x for x in (media, mode, aspect, outputs) if x]:
        exec_js(f'''(function(){{
            const ov = document.querySelector(".cdk-overlay-container") || document.body;
            const els = Array.from(ov.querySelectorAll("button, [role='radio'], [role='option'], [role='menuitem'], div, span"));
            const hit = els.find(el => (el.innerText || "").trim().endsWith({json.dumps(target)}) ||
                                       (el.innerText || "").trim() === {json.dumps(target)});
            if (hit) hit.click();
        }})()''')
        time.sleep(0.3)
    # Pick model via dropdown trigger when not already selected
    exec_js(f'''(function(){{
        const ov = document.querySelector(".cdk-overlay-container") || document.body;
        if ((ov.innerText || "").includes({json.dumps(model)})) {{
            const opt = Array.from(ov.querySelectorAll("button, [role='option'], [role='menuitem']"))
                .find(el => (el.innerText || "").includes({json.dumps(model)}));
            if (opt && opt.getAttribute("aria-label") !== "Select model family") return;
        }}
        const dd = ov.querySelector('button[aria-label="Select model family"]') ||
            Array.from(ov.querySelectorAll("button")).find(b => /Nano|Veo/.test(b.innerText || ""));
        if (dd) dd.click();
    }})()''')
    time.sleep(0.35)
    exec_js(f'''(function(){{
        const ov = document.querySelector(".cdk-overlay-container") || document.body;
        const hit = Array.from(ov.querySelectorAll("button, [role='option'], [role='menuitem'], div, span"))
            .find(el => (el.innerText || "").includes({json.dumps(model)}) && el.getAttribute("aria-label") !== "Select model family");
        if (hit) hit.click();
    }})()''')
    time.sleep(0.3)
    exec_js('document.querySelector(".cdk-overlay-backdrop")?.click() || document.body.click()')


def clear_ingredients():
    """Remove prompt text and any attached Ingredient or Start/End Frame chips."""
    exec_js('''(function(){
        const btn = document.querySelector('button[aria-label="Clear prompt"]');
        if (btn) btn.click();
        document.querySelectorAll('button[aria-label="Ingredient"], button[aria-label="Image ingredient"]').forEach(b => b.click());
    })()''')


def _pick_modal_asset(tab_label: str = None, asset_src: str = None, label: str = None,
                      confirm_text: str = "Add to prompt") -> bool:
    """Select an asset by exact URL token or label inside an open Flow Select-media / Ingredients overlay."""
    if tab_label:
        exec_js(f'''(function(){{
            const ov = document.querySelector(".cdk-overlay-container");
            const tab = Array.from(ov?.querySelectorAll("button") || [])
                .find(b => (b.innerText || "").includes({json.dumps(tab_label)}));
            if (tab) tab.click();
        }})()''')
        time.sleep(0.5)
    want_key = (asset_src or "").split("=", 1)[0]
    picked = "miss:0"
    for _ in range(8):
        picked = exec_js(f'''(function(){{
            const ov = document.querySelector(".cdk-overlay-container");
            if (!ov) return "no_ov";
            const items = Array.from(ov.querySelectorAll("button.asset-item"));
            if (!items.length) return "loading";
            const wantKey = {json.dumps(want_key)};
            const wantLbl = {json.dumps(label or "")}.toLowerCase();
            let hit = null;
            if (wantKey) {{
                hit = items.find(b => Array.from(b.querySelectorAll("img")).some(i => i.src && i.src.includes(wantKey.slice(0, 48))));
            }}
            if (!hit && wantLbl) {{
                hit = items.find(b => (b.innerText || "").toLowerCase().includes(wantLbl));
            }}
            if (!hit && !wantKey && !wantLbl) hit = items[0];
            if (!hit) return "miss:" + items.length;
            hit.click();
            return "selected";
        }})()''')
        if "selected" in picked:
            break
        if "no_ov" in picked:
            break
        time.sleep(0.45)
    if "selected" not in picked:
        exec_js('document.querySelector(".cdk-overlay-backdrop")?.click()')
        return False
    time.sleep(0.35)
    added = exec_js(f'''(function(){{
        const ov = document.querySelector(".cdk-overlay-container");
        if (!ov || !(ov.innerText || "").trim()) return "closed_after_select";
        const btn = Array.from(ov.querySelectorAll("button") || [])
            .find(b => (b.innerText || "").includes({json.dumps(confirm_text)}) || (b.innerText || "").includes("Add to prompt"));
        if (btn && !btn.disabled) {{ btn.click(); return "added"; }}
        return "no_confirm";
    }})()''')
    time.sleep(0.6)
    exec_js('document.querySelector(".cdk-overlay-backdrop")?.click()')
    return ("added" in added) or ("closed_after_select" in added)


def attach_start_frame(asset_src: str = None, label: str = None) -> bool:
    """Attach a verified Nano Banana start-frame asset into Video Frames -> Start slot."""
    exec_js('document.querySelectorAll(\'button[aria-label="Image ingredient"]\').forEach(b => b.click())')
    time.sleep(0.3)
    opened = exec_js('''(function(){
        const chip = Array.from(document.querySelectorAll("button.empty-chip"))
            .find(b => (b.innerText || "").trim() === "Start");
        if (chip) { chip.click(); return "opened"; }
        return "no_start_slot";
    })()''')
    if "opened" not in opened:
        return False
    time.sleep(0.6)
    ok = _pick_modal_asset(tab_label="Images", asset_src=asset_src, label=label, confirm_text="Add to prompt")
    if not ok:
        return False
    has = exec_js('document.querySelector(\'button[aria-label="Image ingredient"]\') ? "yes" : "no"')
    return "yes" in has


def attach_character_ingredients(refs: list) -> int:
    """Attach Flow-native Character assets into the active prompt box (Image or Video Ingredients mode)."""
    attached = 0
    for ref in (refs or []):
        char_src = ref.get("char_src") if isinstance(ref, dict) else None
        src = ref.get("src") if isinstance(ref, dict) else None
        lbl = ref.get("title") or ref.get("name") if isinstance(ref, dict) else str(ref)
        exec_js('document.querySelector(\'button[aria-label="Add ingredients to the prompt box"]\')?.click()')
        time.sleep(0.6)
        ok = _pick_modal_asset(tab_label="Characters", asset_src=char_src or src, label=lbl, confirm_text="Add to prompt")
        if not ok and char_src and src and char_src != src:
            exec_js('document.querySelector(\'button[aria-label="Add ingredients to the prompt box"]\')?.click()')
            time.sleep(0.6)
            ok = _pick_modal_asset(tab_label="Characters", asset_src=src, label=lbl, confirm_text="Add to prompt")
        if ok:
            attached += 1
        time.sleep(0.35)
    return attached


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


def submit_prompt(prompt: str, anchor_path: str = None, keep_ingredients: bool = False) -> bool:
    dismiss_modals()
    if not keep_ingredients:
        clear_ingredients()
        time.sleep(0.4)
    if anchor_path:
        if attach_anchor(anchor_path):
            print(f"    attached visual reference ingredient: {os.path.basename(anchor_path)}")
        else:
            print(f"    warning: visual reference upload failed for {os.path.basename(anchor_path)}, submitting text-only")
    if keep_ingredients:
        has_chip = exec_js('''(function(){
            return document.querySelectorAll('button[aria-label="Image ingredient"] img, button[aria-label="Ingredient"] img').length;
        })()''')
        if str(has_chip).strip() in ("", "0", "null", "None"):
            raise RuntimeError("Aborting submit before credit spend: attached Start Frame / Ingredient disappeared before prompt typing")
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
    
    time.sleep(0.9)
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
    for _ in range(2):
        time.sleep(1.1)
        still = exec_js('''(function(){
            const pm = document.querySelector("div.ProseMirror");
            const txt = document.body.innerText || "";
            return ((pm?.innerText || "").trim().length > 5 && !/Generating|\\b\\d+%/.test(txt)) ? "unsubmitted" : "ok";
        })()''')
        if "unsubmitted" not in still:
            break
        _trusted_submit()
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
    known_posters = set(initial_posters)
    saw_active = False

    while time.time() - start < timeout:
        js = f'''(function(){{
            const body = document.body.innerText || "";
            const topBody = body.slice(0, 900);
            const pcts = (topBody.match(/\\b([1-9]?\\d)%/g) || []).filter(p => p !== "100%");
            const errMatches = body.match(/Sorry, this video failed to generate|We noticed some unusual activity/gi);
            const hasNewError = (errMatches ? errMatches.length : 0) > {initial_errors};
            return JSON.stringify({{
                pct: pcts.length ? pcts[0] : null,
                generating: /Generating/i.test(topBody),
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
        if pct or info.get("generating"):
            saw_active = True
            if pct and pct != last_pct:
                print(f"    progress: {pct}")
                last_pct = pct
            known_posters.update(get_posters())
        else:
            cur_list = get_posters()
            diff = [p for p in cur_list if p not in known_posters]
            if diff and (saw_active or (time.time() - start) >= 5.0):
                time.sleep(1.5)
                # Re-read top card after thumbnail finishes painting so newest card [0] is never missed
                cur2 = get_posters()
                diff2 = [p for p in cur2 if p not in known_posters]
                new_poster_src = (diff2 or diff)[0]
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

def poll_image(initial_tiles: set, initial_errors: int = 0, timeout: float = 90.0) -> str:
    """Wait for a new 0-credit Nano Banana image tile to appear cleanly in Flow."""
    start = time.time()
    while time.time() - start < timeout:
        if error_count() > initial_errors:
            raise RuntimeError("Flow image generation reported an error.")
        diff = set(get_image_tiles()) - initial_tiles
        busy = "busy" in exec_js('/Generating|\\b\\d+%/i.test(document.body.innerText||"") ? "busy" : "idle"')
        if diff and not busy:
            return sorted(diff)[0]
        time.sleep(2.0)
    diff = set(get_image_tiles()) - initial_tiles
    if diff:
        return sorted(diff)[0]
    raise TimeoutError(f"Flow image render timed out after {timeout}s")


def download_image_tile(tile_src: str, dest: str) -> str:
    """Download a Flow-generated Nano Banana image tile at high resolution (=s1280) via browser session."""
    import base64
    hi_src = tile_src.split("=", 1)[0] + "=s1280" if "flow.google.com/asb/" in tile_src else tile_src
    exec_js(f'''(async function(){{
        window.__dl_img = "";
        let resp = await fetch({json.dumps(hi_src)});
        if (!resp.ok) resp = await fetch({json.dumps(tile_src)});
        const blob = await resp.blob();
        const b64 = await new Promise(r => {{
            const fr = new FileReader();
            fr.onload = () => r(String(fr.result).split(",")[1] || "");
            fr.readAsDataURL(blob);
        }});
        window.__dl_img = b64;
    }})()''')
    b64 = ""
    for _ in range(15):
        time.sleep(0.3)
        b64 = exec_js('window.__dl_img || ""')
        if b64:
            break
    if not b64:
        raise RuntimeError(f"Failed to download image tile: {tile_src[:60]}")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with open(dest, "wb") as f:
        f.write(base64.b64decode(b64))
    return dest


def register_flow_character(name: str, image_src: str) -> str:
    """Promote a project image into a reusable Flow Characters asset and return its Character title."""
    exec_js('document.querySelector(".cdk-overlay-backdrop")?.click()')
    if "/character" not in exec_js("location.href"):
        exec_js('document.querySelector(\'button[aria-label="Characters"]\')?.click()')
        time.sleep(0.8)
        exec_js('Array.from(document.querySelectorAll("button")).find(b => (b.innerText||"").includes("New character"))?.click()')
        for _ in range(10):
            if "/character" in exec_js("location.href"):
                break
            time.sleep(0.3)
    exec_js('Array.from(document.querySelectorAll("button")).find(b => (b.innerText||"").includes("Add from project"))?.click()')
    time.sleep(1.0)
    ok = _pick_modal_asset(tab_label=None, asset_src=image_src, label=None, confirm_text="Add media")
    if not ok:
        exec_js('document.querySelector(\'button[aria-label="Go back"]\')?.click()')
        raise RuntimeError(f"Failed to attach project image to New character for {name}")
    time.sleep(1.0)
    exec_js(f'''(function(){{
        document.querySelector('button[aria-label="Edit name"]')?.click();
        const inp = document.querySelector('input[aria-label="Character name"]');
        if (inp) {{
            inp.focus();
            inp.value = {json.dumps(name)};
            inp.dispatchEvent(new Event("input", {{bubbles: true}}));
            inp.dispatchEvent(new Event("change", {{bubbles: true}}));
            inp.dispatchEvent(new KeyboardEvent("keydown", {{key: "Enter", keyCode: 13, bubbles: true}}));
            inp.blur();
        }}
    }})()''')
    time.sleep(0.4)
    char_src = ""
    for _ in range(8):
        char_src = exec_js("document.querySelector('img[alt=\"Generated character image\"]')?.src || ''")
        if char_src:
            break
        time.sleep(0.4)
    exec_js('Array.from(document.querySelectorAll("button")).find(b => (b.innerText||"").trim() === "Done")?.click()')
    time.sleep(1.2)
    exec_js('document.querySelector(\'button[aria-label="All media"]\')?.click()')
    time.sleep(0.5)
    return {"title": name, "char_src": char_src or image_src}


def _cast_specs(shot: dict) -> dict:
    """Build character portrait specs from shotlist.json `characters` or `world` text."""
    import re
    if isinstance(shot.get("characters"), dict) and shot["characters"]:
        return {str(k): str(v) for k, v in shot["characters"].items()}
    world = shot.get("world") or ""
    specs = {}
    for m in re.finditer(r'\b([A-Z][A-Z0-9_]{1,18})\s*\(([^()]{15,360})\)', world):
        name = m.group(1).title()
        desc = m.group(2).strip()
        specs[name] = (
            f"Pixar-style stylized 3-D CGI animated character turnaround reference sheet of {name} ({desc}), "
            "smooth stylized sculpted 3-D animated skin with zero real skin pores and zero photographic texture, "
            "multiple views full head and upper-body on plain soft neutral light grey studio background, even lighting, no text"
        )
    return specs


def _load_manifest(kf_dir: str) -> dict:
    p = os.path.join(kf_dir, "manifest.json")
    if os.path.exists(p):
        try:
            return json.load(open(p, encoding="utf-8"))
        except Exception:
            pass
    return {"characters": {}, "frames": {}}


def _save_manifest(kf_dir: str, man: dict):
    os.makedirs(kf_dir, exist_ok=True)
    with open(os.path.join(kf_dir, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(man, f, indent=2, ensure_ascii=False)


def _keyframe_prompt(shot: dict, clip: dict) -> str:
    """Distill a 0-credit Nano Banana 3 scene start-keyframe prompt without spoken dialogue text."""
    import re
    world = shot.get("world") or ""
    style = shot.get("style") or "3-D animation"
    raw = clip.get("prompt") or ""
    # Strip direct speech phrases so image model draws posed characters cleanly without text bubbles
    cleaned = re.sub(r'\b(?:speaks?|says?|replies?|asks?|answers?)\b[^.;]*', '', raw, flags=re.I)
    return (
        f"{style}. {world}. Opening frame of this exact shot: {cleaned.strip()}. "
        "Keep exact cast faces, hair, facial hair, and wardrobe consistent. "
        "Vertical 9:16 composition, zero text, zero speech bubbles, zero watermarks."
    )


def ensure_keyframes(project: str, shot: dict, max_rerolls: int = 2) -> dict:
    """Steps 1 & 2 (0 credits): Generate & verify Flow Characters + aligned start keyframes before Veo renders."""
    import qc
    kf_dir = os.path.join(ROOT, "projects", project, "keyframes")
    os.makedirs(kf_dir, exist_ok=True)
    man = _load_manifest(kf_dir)
    specs = _cast_specs(shot)

    # Step 1: 0-credit Nano Banana 3 character sheets -> Flow Characters
    for name, cprompt in specs.items():
        cur = man["characters"].get(name) or {}
        if cur.get("src") and cur.get("path") and os.path.exists(cur["path"]):
            continue
        print(f"  [Flow Worker] Step 1 (0 credits): generating Character sheet for {name}...")
        ensure_settings(outputs="x1", model="Nano Banana 3", media="Image", aspect="9:16")
        before = set(get_image_tiles())
        errs = error_count()
        submit_prompt(cprompt)
        src = poll_image(before, initial_errors=errs)
        cpath = os.path.join(kf_dir, f"char_{name.lower().replace(' ', '_')}.png")
        download_image_tile(src, cpath)
        reg = register_flow_character(name, src)
        title = reg.get("title") if isinstance(reg, dict) else str(reg)
        char_src = reg.get("char_src") if isinstance(reg, dict) else src
        man["characters"][name] = {"src": src, "char_src": char_src, "title": title, "path": cpath}
        _save_manifest(kf_dir, man)

    char_refs = [{"title": v.get("title") or k, "char_src": v.get("char_src") or v.get("src"), "src": v.get("src")}
                 for k, v in man["characters"].items()]

    # Step 2: 0-credit Nano Banana 3 scene start keyframes with Characters attached
    clips = shot.get("clips") or []
    def _gen_kf(clip):
        idx = int(clip["idx"])
        fpath = os.path.join(kf_dir, f"frame_{idx:03d}.png")
        ensure_settings(outputs="x1", model="Nano Banana 3", media="Image", aspect="9:16")
        clear_ingredients()
        if char_refs:
            attach_character_ingredients(char_refs)
        before = set(get_image_tiles())
        errs = error_count()
        submit_prompt(_keyframe_prompt(shot, clip), keep_ingredients=bool(char_refs))
        src = poll_image(before, initial_errors=errs)
        download_image_tile(src, fpath)
        man["frames"][str(idx)] = {"src": src, "path": fpath}
        _save_manifest(kf_dir, man)

    for c in clips:
        idx = str(c["idx"])
        cur = man["frames"].get(idx) or {}
        if cur.get("src") and cur.get("path") and os.path.exists(cur["path"]):
            continue
        print(f"  [Flow Worker] Step 2 (0 credits): generating keyframe {idx}...")
        _gen_kf(c)

    # Zero-credit consistency gate across all generated keyframes
    paths = [man["frames"][str(c["idx"])]["path"] for c in clips if str(c["idx"]) in man["frames"]]
    for attempt in range(max_rerolls + 1):
        drifts = qc.check_frames_consistency(paths)
        if not drifts:
            break
        if attempt == max_rerolls:
            detail = "; ".join(f"frame {pos}: {why}" for pos, why in drifts)
            raise RuntimeError(f"0-credit keyframes failed consistency gate before video render: {detail}")
        print(f"  [Flow Worker] Step 2 drift caught at 0 credits -> rerolling {[clips[p]['idx'] for p, _ in drifts]}")
        for pos, _ in drifts:
            _gen_kf(clips[pos])
    return man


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
    st = State()
    shot_p = os.path.join(ROOT, "projects", project, "shotlist.json")
    shot = {}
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

    manifest = {"characters": {}, "frames": {}}
    use_keyframes = os.environ.get("AIVGL_FLOW_KEYFRAMES", "1") == "1"
    if use_keyframes and shot.get("clips"):
        manifest = ensure_keyframes(project, shot)

    ensure_settings("x1", "Veo 3.1 - Lite", media="Video",
                    mode=("Frames" if manifest.get("frames") else None),
                    aspect=("9:16" if (shot.get("aspect") or "9:16") == "9:16" else None))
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

        kf_entry = (manifest.get("frames") or {}).get(str(idx)) or {}
        kf_src = kf_entry.get("src")
        keep_ing = False
        anchor_p = None
        if kf_src:
            ensure_settings("x1", "Veo 3.1 - Lite", media="Video", mode="Frames")
            clear_ingredients()
            if attach_start_frame(asset_src=kf_src):
                keep_ing = True
                print(f"    attached Step 3 Start Frame for Clip {idx}")
            else:
                raise RuntimeError(f"Could not attach Start Frame for Clip {idx} ({kf_src[:48]})")
        else:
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
        submit_prompt(job["prompt"], anchor_path=anchor_p, keep_ingredients=keep_ing)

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
        elif use_keyframes and shot.get("clips"):
            c0 = os.path.join(ROOT, "projects", project, "clips", "clip_000.mp4")
            if os.path.exists(c0):
                import qc
                f0_p = os.path.join(ROOT, "projects", project, "keyframes", "_chk_0.png")
                fN_p = os.path.join(ROOT, "projects", project, "keyframes", f"_chk_{idx}.png")
                subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", "1.5", "-i", c0, "-frames:v", "1", f0_p], check=False)
                subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", "2.0", "-i", dest, "-frames:v", "1", fN_p], check=False)
                if os.path.exists(f0_p) and os.path.exists(fN_p):
                    clip_drift = qc.check_frames_consistency([f0_p, fN_p])
                    if clip_drift:
                        msg = f"Clip {idx} drifted from Clip 0 immediately after render: " + "; ".join(w for _, w in clip_drift)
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

        # Edge case 3: poll_render ignores stale initial errors, ignores lazy tiles while % active,
        # fails on new errors, and captures newest top poster diff[0]
        poll_tick = [0]
        def _fake_poll(js, match_url=None):
            if "errMatches" in js:
                poll_tick[0] += 1
                has_new = "> 1" not in js  # simulate 1 stale error already on page when initial_errors=1
                pct = "25%" if ("> 1" in js and poll_tick[0] == 1) else None
                return json.dumps({"pct": pct, "generating": False, "hasError": has_new})
            return ""
        globals()["exec_js"] = _fake_poll
        orig_posters = globals()["get_posters"]
        globals()["get_posters"] = lambda: (
            ["https://flow.google.com/asb/lazy_old"] if poll_tick[0] <= 1
            else ["https://flow.google.com/asb/top_new", "https://flow.google.com/asb/lazy_old"]
        )
        try:
            got = poll_render(set(), initial_errors=1, timeout=5.0)
            assert got == "https://flow.google.com/asb/top_new", got
            assert poll_tick[0] >= 2, "poll_render must wait while pct is active"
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
            globals()["submit_prompt"] = lambda p, anchor_path=None, **kw: submitted.append((p, anchor_path))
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

        # Edge case 6: dismiss_modals ONLY closes .cdk-overlay-container modals, never Clear prompt
        # & submit_prompt(..., keep_ingredients=True) aborts at 0 credits if Start chip vanished
        calls.clear()
        def _fake_dismiss(js, match_url=None):
            calls.append(js)
            return "0"
        globals()["exec_js"] = _fake_dismiss
        dismiss_modals()
        assert ".cdk-overlay-container" in calls[-1] and "Clear prompt" not in calls[-1]
        globals()["exec_js"] = lambda js, match_url=None: "0" if "Image ingredient" in js else "ok"
        try:
            submit_prompt("hello", keep_ingredients=True)
            raise AssertionError("submit_prompt must abort when keep_ingredients=True but chip is missing")
        except RuntimeError as e:
            assert "disappeared before prompt" in str(e), e

        # Edge case 7: attach_start_frame fails cleanly when picker overlay missing or asset absent
        globals()["exec_js"] = lambda js, match_url=None: "no_start_slot"
        assert attach_start_frame(asset_src="https://flow.google.com/asb/missing") is False
        globals()["exec_js"] = lambda js, match_url=None: "opened" if "empty-chip" in js else ("miss:0" if "asset-item" in js else "")
        assert attach_start_frame(asset_src="https://flow.google.com/asb/missing") is False

        # Edge case 7: _cast_specs extracts cast sheets & ensure_keyframes re-rolls ONLY drifted frame (0 credits)
        sample_shot = {
            "world": "Warm hallway. ROHAN (26yo son in maroon sweater) on left; PAPA (62yo dad in olive shirt) on right.",
            "style": "3-D animation",
            "clips": [{"idx": 0, "prompt": "Papa looks calm and speaks aloud."}, {"idx": 1, "prompt": "Papa waves gently."}],
        }
        cs = _cast_specs(sample_shot)
        assert set(cs) == {"Rohan", "Papa"}, cs
        with tempfile.TemporaryDirectory() as td2:
            kf_proj = "kf_test_proj"
            kf_root = os.path.join(td2, "projects", kf_proj)
            os.makedirs(os.path.join(kf_root, "keyframes"), exist_ok=True)
            orig_root = globals()["ROOT"]
            globals()["ROOT"] = td2
            gen_calls = []
            reroll_qc_calls = [0]
            orig_kfs = {k: globals()[k] for k in ("ensure_settings", "clear_ingredients", "attach_character_ingredients", "get_image_tiles", "error_count", "submit_prompt", "poll_image", "download_image_tile", "register_flow_character")}
            globals()["ensure_settings"] = lambda *a, **kw: None
            globals()["clear_ingredients"] = lambda: None
            globals()["attach_character_ingredients"] = lambda refs: len(refs)
            globals()["get_image_tiles"] = lambda: []
            globals()["error_count"] = lambda: 0
            globals()["submit_prompt"] = lambda p, **kw: gen_calls.append(p)
            globals()["poll_image"] = lambda b, **kw: f"https://flow.google.com/asb/tile_{len(gen_calls)}"
            def _fake_dl(src, dest):
                open(dest, "wb").write(b"png")
                return dest
            globals()["download_image_tile"] = _fake_dl
            globals()["register_flow_character"] = lambda n, s: n
            import qc as _qc
            _orig_cfc = _qc.check_frames_consistency
            def _fake_cfc(paths):
                reroll_qc_calls[0] += 1
                return [(1, "wardrobe drift")] if reroll_qc_calls[0] == 1 else []
            _qc.check_frames_consistency = _fake_cfc
            try:
                man = ensure_keyframes(kf_proj, sample_shot, max_rerolls=2)
                assert set(man["characters"]) == {"Rohan", "Papa"}
                assert set(man["frames"]) == {"0", "1"}
                # 2 chars + 2 frames + 1 single reroll of frame 1 = 5 calls (NOT re-rolling frame 0 or chars)
                assert len(gen_calls) == 5, f"expected 5 gen calls, got {len(gen_calls)}"
            finally:
                globals().update(orig_kfs)
                globals()["ROOT"] = orig_root
                _qc.check_frames_consistency = _orig_cfc
        print("OK: flow_worker selfcheck & edge cases passed (home nav, missing tab, stale error delta, clip0, Frames, & keyframe gates)")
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
