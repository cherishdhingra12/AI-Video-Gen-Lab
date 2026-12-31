"""social_scheduler.py — Autonomous Social Scheduling Agent for Standard Sunrise Reels.

Turns finished, eye-signed export packs (`export/<slug>.mp4`, `cover.png`, `publishing.md`)
into scheduled uploads on **YouTube Shorts** and **Instagram + Facebook Reels** (via Meta
Business Suite), backed by durable schedule state in `state.db` (`social_schedules`).

Uses `automation/browser.py` (`Session` with persistent Chrome profiles `profiles/youtube__a1`
and `profiles/meta__a1`), so real `<input type="file">` uploads and cover images work directly
after a one-time login:

    python3 automation/social_scheduler.py login youtube|meta
    python3 automation/social_scheduler.py queue burnt-roti-sacrifice ghadiyon-ki-chuppi
    python3 automation/social_scheduler.py run
    python3 automation/social_scheduler.py status
    python3 automation/social_scheduler.py mark burnt-roti-sacrifice youtube --at "2026-12-28 20:00"
    python3 automation/social_scheduler.py --selfcheck
"""
import argparse
import datetime
import json
import os
import re
import sys
import time

_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_DIR)
if _DIR not in sys.path:
    sys.path.insert(0, _DIR)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from state import State  # noqa: E402
import publishing        # noqa: E402
import qc                # noqa: E402

PROJECTS_DIR = os.path.join(ROOT, "projects")
DEFAULT_POST_TIME = "20:00"  # 8:00 PM IST peak window for Indian family/emotional Reels
YOUTUBE_TAG_MAX_CHARS = 495

YOUTUBE_UPLOAD_DEFAULTS = {
    "audience": "not_for_kids",          # No, it's not made for kids
    "age_restriction": "not_18_plus",    # No, don't restrict my video to viewers over 18 only
    "paid_promotion": False,             # Unchecked: my video doesn't include paid promotion
    "altered_content": "no",             # Altered / AI content disclosure: No
}

YOUTUBE_EVERGREEN_TAGS = (
    "Standard Sunrise Foundation",
    "Sunrise Animations",
    "Hindi short film",
    "Hinglish short",
    "emotional short video",
    "3D animated short",
    "Indian family story",
    "senior care",
    "elders love",
    "heartwarming story",
    "moral story",
    "family values",
    "emotional shorts",
    "viral shorts",
    "relatable Indian short",
    "grandparents love",
    "short film India",
    "animated shorts",
    "desi emotional story",
    "must watch shorts",
)

# Exact DOM selectors verified against live YouTube Studio (2026-12-29) so automated Playwright
# uploads in Chrome attach cover.png and apply every compliance radio without webview prompts.
YOUTUBE_STUDIO_SELECTORS = {
    "thumbnail_input": "ytcp-thumbnail-editor input[type='file'], ytcp-thumbnail-uploader input[type='file'], input#file-loader",
    "thumbnail_button": "ytcp-thumbnail-editor button#select-button[aria-label='Upload file'], button[aria-label='Upload file']",
    "thumbnail_preview": "ytcp-thumbnail-editor button#preview-button[aria-label='Uploaded thumbnail'], button[aria-label='Uploaded thumbnail']",
    "not_for_kids": "tp-yt-paper-radio-button[name='VIDEO_MADE_FOR_KIDS_NOT_MFK'], #radioLabel:has-text('not made for kids')",
    "age_expand": "ytcp-video-metadata-editor-basics button.expand-button:has-text('Age restriction'), button:has-text('Age restriction')",
    "age_not_18": "tp-yt-paper-radio-button[name='VIDEO_AGE_RESTRICTION_NONE'], tp-yt-paper-radio-button:has-text(\"don't restrict my video to viewers over 18\")",
    "show_more": "ytcp-button#toggle-button[aria-label='Show advanced settings'], #toggle-button:has-text('Show more')",
    "paid_no": "tp-yt-paper-radio-button[name='VIDEO_PAID_PRODUCT_PLACEMENT_NO'], tp-yt-paper-radio-button:has-text(\"doesn't include paid promotion\")",
    "altered_no": "tp-yt-paper-radio-button[name='VIDEO_HAS_ALTERED_CONTENT_NO'], tp-yt-paper-radio-button[aria-label*='No, AI wasn']",
    "tags_input": "ytcp-chip-bar input#text-input[aria-label='Tags'], #tags-container input#text-input",
}


def _youtube_tag_cost(tag: str, first: bool) -> int:
    """YouTube counts enclosing quotes on multi-word tags (+2) plus comma delimiters."""
    return len(tag) + (2 if " " in tag else 0) + (0 if first else 1)


def maximize_youtube_tags(raw_tags: str, max_chars: int = YOUTUBE_TAG_MAX_CHARS) -> str:
    """Pack deduplicated reel-specific tags plus high-intent evergreen Shorts tags up to ~500 chars."""
    seen = set()
    chosen = []
    tlen = 0
    raw_items = [t.strip() for t in (raw_tags or "").split(",") if t.strip()]
    for tag in raw_items + list(YOUTUBE_EVERGREEN_TAGS):
        clean = re.sub(r"\s+", " ", tag).strip().strip(",")
        key = clean.lower()
        if not clean or key in seen:
            continue
        add_len = _youtube_tag_cost(clean, not chosen)
        if tlen + add_len > max_chars:
            continue
        seen.add(key)
        chosen.append(clean)
        tlen += add_len
    return ", ".join(chosen)


def _section(text: str, heading: str) -> str:
    m = re.search(rf"^##\s+{re.escape(heading)}\s*$", text, re.M)
    if not m:
        return ""
    rest = text[m.end():]
    nxt = re.search(r"^##\s+", rest, re.M)
    return (rest[:nxt.start()] if nxt else rest).strip()


def _code_block(block: str) -> str:
    m = re.search(r"```\s*\n(.*?)\n```", block, re.S)
    return m.group(1).strip() if m else ""


def _after_bold_label(text: str, label_pat: str) -> str:
    m = re.search(rf"\*\*{label_pat}[^*\n]*\*\*[^\n]*\n([^\n]+)", text, re.I)
    if not m:
        return ""
    val = m.group(1).strip()
    return val[1:].strip() if val.startswith(">") else val


def _parse_publishing(md_path: str) -> dict:
    """Extract clean platform fields from `publishing.md`."""
    if not os.path.exists(md_path):
        return {}
    raw = open(md_path, encoding="utf-8").read()
    titles = _section(raw, "Titles")
    kw_sec = _section(raw, "Keywords")
    hashtags_raw = _after_bold_label(kw_sec, "Hashtags")
    # Meta captions prefer space-separated hashtags without trailing commas.
    tags_clean = " ".join(
        t.rstrip(",") for t in hashtags_raw.split() if t.strip().startswith("#")
    )
    return {
        "youtube_title": _after_bold_label(titles, r"YouTube\s*\(searchable"),
        "youtube_title_alt": _after_bold_label(titles, r"YouTube\s*\(alt"),
        "caption": _code_block(_section(raw, "Caption (Instagram / Facebook)")),
        "youtube_description": _code_block(_section(raw, "YouTube description")),
        "tags": _after_bold_label(kw_sec, "YouTube tags"),
        "keywords": _after_bold_label(kw_sec, "Instagram / Facebook keywords"),
        "hashtags": tags_clean or hashtags_raw.replace(",", " ").strip(),
    }


def _expand_meta_caption(caption: str, hook_lines: list, hashtags: str) -> str:
    """Restore full multi-line hook sentence on line 1 when publishing.md only kept half a question."""
    lines = [ln.strip() for ln in (hook_lines or []) if str(ln).strip()]
    full_hook = " ".join(lines)
    cap = (caption or "").strip()
    if lines and full_hook and len(lines) >= 2:
        first = lines[0]
        parts = cap.splitlines()
        if parts and parts[0].strip() == first and not first.endswith(("?", "!", ".")):
            rest = parts[1:]
            # publishing.sheet often emits line 1 + blank line + line 2; avoid duplicating line 2.
            idx = 0
            while idx < len(rest) and not rest[idx].strip():
                idx += 1
            if idx < len(rest) and rest[idx].strip() == lines[1]:
                rest = rest[idx + 1:]
            cap = "\n".join([full_hook] + ([""] + rest if rest and rest[0].strip() else rest)).strip()
    if hashtags:
        existing = {w.rstrip(",").lower() for w in cap.split() if w.startswith("#")}
        add = [h.rstrip(",") for h in hashtags.split() if h.startswith("#") and h.rstrip(",").lower() not in existing]
        if add:
            cap = f"{cap}\n\n{' '.join(add)}".strip() if cap else " ".join(add)
    return cap


def prepare_package(project_or_dir: str, st: State = None, require_live: bool = True) -> dict:
    """Build and validate a platform-ready upload package; refuses unapproved/incomplete reels."""
    pdir = project_or_dir if os.path.isdir(project_or_dir) else os.path.join(PROJECTS_DIR, project_or_dir)
    pdir = os.path.abspath(pdir)
    slug = os.path.basename(pdir.rstrip("/"))
    if not os.path.isdir(pdir):
        raise FileNotFoundError(f"project directory not found: {pdir}")

    reel = qc.Reel(pdir)
    if require_live:
        own = st is None
        st_chk = st or State()
        try:
            verdicts = st_chk.qc_verdicts(slug)
            v = verdicts[0] if verdicts else None
            signed = st_chk.eye_review(slug)
            is_signed = bool(signed and reel.final and signed["fp"] == reel.fp)
            if not v or (not v["ok"] and not is_signed):
                raise RuntimeError(f"{slug}: reel is not cleared for publish — run qc.py --signed-by first")
            if not is_signed and v["gate_n"] > 0:
                raise RuntimeError(f"{slug}: gate items present without eye-review signature")
        finally:
            if own:
                st_chk.close()

    exp_dir = os.path.join(pdir, "export")
    video_candidates = [
        os.path.join(exp_dir, f"{slug}.mp4"),
        os.path.join(pdir, "final_hd.mp4"),
        os.path.join(pdir, "final_veo.mp4"),
    ]
    video_path = next((p for p in video_candidates if os.path.isfile(p) and os.path.getsize(p) > 10_000), None)
    if not video_path:
        raise FileNotFoundError(f"{slug}: no deliverable .mp4 found in export/ or project root")

    cover_candidates = [os.path.join(exp_dir, "cover.png"), os.path.join(pdir, "cover.png")]
    cover_path = next((p for p in cover_candidates if os.path.isfile(p) and os.path.getsize(p) > 1000), None)
    if not cover_path:
        raise FileNotFoundError(f"{slug}: missing cover.png — run publishing.cover")

    caps = {}
    cp = os.path.join(pdir, "captions.json")
    if os.path.exists(cp):
        try:
            caps = json.load(open(cp, encoding="utf-8"))
        except Exception:
            pass
    hook_lines = ((caps.get("hook") or {}).get("lines") or [])

    parsed = _parse_publishing(os.path.join(pdir, "publishing.md"))
    if not parsed.get("youtube_title") or not parsed.get("caption"):
        facts = publishing._facts(pdir) if hasattr(publishing, "_facts") else {"title": slug, "cards": caps}
        fb = publishing._fallback(facts)
        for k, val in fb.items():
            parsed.setdefault(k, val)
            if not parsed[k]:
                parsed[k] = val

    yt_title = (parsed.get("youtube_title") or slug).strip()[:100]
    yt_desc = (parsed.get("youtube_description") or parsed.get("caption") or "").strip()[:5000]
    # YouTube Studio tags box caps at 500 characters total; pack reel + evergreen tags cleanly.
    yt_tags = maximize_youtube_tags(parsed.get("tags") or "")
    meta_caption = _expand_meta_caption(parsed.get("caption") or "", hook_lines, parsed.get("hashtags") or "")

    return {
        "project": slug,
        "dir": pdir,
        "video_path": video_path,
        "cover_path": cover_path,
        "youtube": {
            "title": yt_title,
            "description": yt_desc,
            "tags": yt_tags,
            **YOUTUBE_UPLOAD_DEFAULTS,
        },
        "meta": {
            "caption": meta_caption,
        },
    }


def suggest_slots(projects: list, start_date: str = None, post_time: str = DEFAULT_POST_TIME,
                  booked: set = None, now: datetime.datetime = None) -> dict:
    """Assign 1 slot/day at peak evening `post_time`, avoiding already-booked timestamps."""
    now = now or datetime.datetime.now()
    hh, mm = (int(x) for x in post_time.split(":", 1))
    if start_date:
        day = datetime.date.fromisoformat(start_date)
    else:
        day = now.date()
        today_dt = datetime.datetime.combine(day, datetime.time(hh, mm))
        if now > today_dt - datetime.timedelta(minutes=30):
            day += datetime.timedelta(days=1)

    taken = set(booked or ())
    slots = {}
    for proj in projects:
        while True:
            cand = f"{day.isoformat()} {hh:02d}:{mm:02d}"
            day += datetime.timedelta(days=1)
            if cand not in taken:
                taken.add(cand)
                slots[proj] = cand
                break
    return slots


def _wait_for_login(page, auth_check, platform_name: str, timeout: float = 180.0):
    if not auth_check(page.url):
        return
    print(f"  [scheduler] {platform_name} requires login in the open browser window — sign in now (waiting up to {int(timeout)}s)...")
    end = time.time() + timeout
    while time.time() < end:
        time.sleep(2.5)
        if not auth_check(page.url):
            time.sleep(2.0)
            return
    raise RuntimeError(f"{platform_name}: login did not complete within {int(timeout)}s")


def _schedule_youtube(pkg: dict, publish_at: str, account: str = "a1", headless: bool = False) -> str:
    """Upload & schedule a YouTube Short in YouTube Studio via persistent Playwright Chrome."""
    from browser import Session
    dt = datetime.datetime.strptime(publish_at, "%Y-%m-%d %H:%M")
    date_label = dt.strftime("%b %-d, %Y") if sys.platform != "win32" else dt.strftime("%b %d, %Y")
    time_label = dt.strftime("%-I:%M %p") if sys.platform != "win32" else dt.strftime("%I:%M %p")
    yt = pkg["youtube"]

    with Session("youtube", account, headless=headless) as s:
        s.goto("https://studio.youtube.com")
        _wait_for_login(s.page, lambda u: "accounts.google.com" in u or "signin" in u.lower(), "YouTube Studio")
        try:
            s.page.wait_for_selector("#create-icon, button[aria-label='Create']", timeout=25000)
            s.page.click("#create-icon, button[aria-label='Create']")
            time.sleep(0.8)
            s.page.click("tp-yt-paper-item#text-item-0, [test-id='upload-beta'], :text('Upload videos')")
            time.sleep(1.0)
            s.page.set_input_files("input[type='file']", pkg["video_path"])
            s.page.wait_for_selector("#title-textarea #textbox, [aria-label*='title' i][contenteditable='true']", timeout=45000)
            time.sleep(1.2)

            title_box = s.page.locator("#title-textarea #textbox").first
            title_box.click()
            s.page.keyboard.press("Meta+A" if sys.platform == "darwin" else "Control+A")
            title_box.fill(yt["title"])

            desc_box = s.page.locator("#description-textarea #textbox").first
            desc_box.click()
            s.page.keyboard.press("Meta+A" if sys.platform == "darwin" else "Control+A")
            desc_box.fill(yt["description"])

            # Upload vertical 9:16 cover.png via YouTube Studio's hidden ytcp-thumbnail-editor input.
            if pkg.get("cover_path") and os.path.exists(pkg["cover_path"]):
                sel = YOUTUBE_STUDIO_SELECTORS
                thumb_in = s.page.locator(sel["thumbnail_input"]).first
                if thumb_in.count():
                    thumb_in.set_input_files(pkg["cover_path"])
                else:
                    up_btn = s.page.locator(sel["thumbnail_button"]).first
                    if up_btn.count() and up_btn.is_visible():
                        with s.page.expect_file_chooser(timeout=8000) as fc_info:
                            up_btn.click()
                        fc_info.value.set_files(pkg["cover_path"])
                try:
                    s.page.wait_for_selector(sel["thumbnail_preview"], timeout=10000)
                except Exception:
                    if s.page.locator(":text('Unlock more on YouTube')").count():
                        raise RuntimeError("YouTube thumbnail upload requires one-time phone verification on this channel")

            sel = YOUTUBE_STUDIO_SELECTORS
            s.page.locator(sel["not_for_kids"]).first.click()
            try:
                not_18 = s.page.locator(sel["age_not_18"]).first
                if not not_18.is_visible():
                    age_toggle = s.page.locator(sel["age_expand"]).first
                    if age_toggle.count() and age_toggle.is_visible():
                        age_toggle.click()
                        time.sleep(0.4)
                if not_18.count() and not_18.is_visible():
                    not_18.click()
            except Exception:
                pass
            try:
                sm = s.page.locator(sel["show_more"]).first
                if sm.count() and sm.is_visible():
                    sm.click()
                    time.sleep(0.6)
                paid_no = s.page.locator(sel["paid_no"]).first
                if paid_no.count() and paid_no.is_visible():
                    paid_no.click()
                altered_no = s.page.locator(sel["altered_no"]).first
                if altered_no.count() and altered_no.is_visible():
                    altered_no.click()
                if yt["tags"]:
                    tag_in = s.page.locator(sel["tags_input"]).first
                    tag_in.fill(yt["tags"])
                    tag_in.press("Enter")
            except Exception:
                pass

            for _ in range(3):
                nxt = s.page.locator("#next-button").first
                if nxt.is_visible():
                    nxt.click()
                    time.sleep(1.0)

            sched_radio = s.page.locator("tp-yt-paper-radio-button[name='SCHEDULE'], #schedule-radio-button").first
            if sched_radio.count() and sched_radio.is_visible():
                sched_radio.click()
            else:
                exp = s.page.locator("#second-container-expand-button").first
                if exp.count() and exp.is_visible():
                    exp.click()
            time.sleep(0.8)
            dp_trig = s.page.locator("#second-container ytcp-dropdown-trigger").first
            if dp_trig.count() and dp_trig.is_visible():
                dp_trig.click()
                time.sleep(0.8)
                dp = s.page.locator("ytcp-date-picker input, tp-yt-paper-dialog input").first
                dp.fill(date_label, force=True)
                dp.press("Enter")
            else:
                dp = s.page.locator("#datepicker-trigger input, input[aria-label*='Date' i]").first
                dp.click()
                s.page.keyboard.press("Meta+A" if sys.platform == "darwin" else "Control+A")
                dp.fill(date_label)
                dp.press("Enter")
            time.sleep(0.4)

            tp = s.page.locator("#second-container input, #time-of-day-trigger input, input[aria-label*='Time' i]").first
            tp.click()
            s.page.keyboard.press("Meta+A" if sys.platform == "darwin" else "Control+A")
            tp.fill(time_label)
            tp.press("Enter")
            time.sleep(0.8)

            # Capture Shorts URL if shown in the right-hand video card before clicking Schedule.
            post_url = ""
            try:
                lnk = s.page.locator("a[href*='youtu.be/'], a[href*='youtube.com/shorts/']").first.get_attribute("href")
                if lnk:
                    post_url = lnk
            except Exception:
                pass

            s.page.locator("#done-button:has-text('Schedule'), #done-button").first.click()
            time.sleep(3.0)
            return post_url
        except Exception:
            err_png = os.path.join(pkg["dir"], "social_youtube_error.png")
            try:
                s.page.screenshot(path=err_png)
            except Exception:
                pass
            raise


def _schedule_meta(pkg: dict, publish_at: str, account: str = "a1", headless: bool = False) -> str:
    """Upload & schedule a Reel across Instagram + Facebook in Meta Business Suite."""
    from browser import Session
    dt = datetime.datetime.strptime(publish_at, "%Y-%m-%d %H:%M")
    date_str = dt.strftime("%m/%d/%Y")
    hour_12 = dt.strftime("%I").lstrip("0") or "12"
    minute_s = dt.strftime("%M")
    ampm = dt.strftime("%p")

    with Session("meta", account, headless=headless) as s:
        s.goto("https://business.facebook.com/latest/home")
        _wait_for_login(s.page, lambda u: "login" in u.lower(), "Meta Business Suite")
        try:
            s.page.wait_for_selector("text=Create reel", timeout=25000)
            s.page.locator("button:has-text('Create reel'), [role='button']:has-text('Create reel')").first.click()
            time.sleep(2.0)

            vid_in = s.page.locator("input[type='file'][accept*='video'], input[type='file']").first
            if vid_in.count():
                vid_in.set_input_files(pkg["video_path"])
            else:
                with s.page.expect_file_chooser(timeout=10000) as fc_info:
                    s.page.locator("button:has-text('Add video'), [role='button']:has-text('Add video')").first.click()
                fc_info.value.set_files(pkg["video_path"])
            time.sleep(2.5)
            # Upload custom cover if thumbnail upload is present.
            try:
                img_in = s.page.locator("input[type='file'][accept*='image']").first
                if img_in.count():
                    img_in.set_input_files(pkg["cover_path"])
                else:
                    up_img = s.page.locator("button:has-text('Upload image'), [role='button']:has-text('Upload image')").first
                    if up_img.count() and up_img.is_visible():
                        with s.page.expect_file_chooser(timeout=8000) as fc_img:
                            up_img.click()
                        fc_img.value.set_files(pkg["cover_path"])
            except Exception:
                pass

            cap_box = s.page.locator("[role='textbox'][contenteditable='true'], textarea").first
            cap_box.click()
            cap_box.fill(pkg["meta"]["caption"])

            # Wait up to 90s for video upload/processing to finish before advancing (footer Next is .last).
            deadline = time.time() + 90
            while time.time() < deadline:
                txt = s.page.locator("body").inner_text()
                nxt_btn = s.page.locator("button:has-text('Next'), [role='button']:has-text('Next')").last
                if ("100%" in txt or "Ready" in txt) and nxt_btn.count() and not nxt_btn.is_disabled():
                    break
                time.sleep(2.0)

            try:
                title_in = s.page.locator("input[placeholder*='title' i]").first
                if title_in.count() and title_in.is_visible() and not title_in.is_disabled():
                    title_in.fill(pkg["youtube"]["title"].replace("#Shorts", "").strip()[:100])
            except Exception:
                pass

            for _ in range(2):
                nxt = s.page.locator("button:has-text('Next'), [role='button']:has-text('Next')").last
                if nxt.count() and nxt.is_visible() and not nxt.is_disabled():
                    nxt.click()
                    time.sleep(2.0)

            s.page.locator("button:has-text('Schedule'), [role='radio']:has-text('Schedule'), [role='button']:has-text('Schedule')").first.click()
            time.sleep(1.2)
            # Fill every visible date/time group (Meta renders one for Facebook and one for Instagram).
            try:
                sel_all = "Meta+A" if sys.platform == "darwin" else "Control+A"
                for d_in in s.page.locator("input[placeholder*='dd/mm' i], input[placeholder*='mm/dd' i], input[aria-label*='date' i]").all():
                    if d_in.is_visible():
                        d_in.scroll_into_view_if_needed()
                        d_in.click()
                        s.page.keyboard.press(sel_all)
                        d_in.fill(date_str)
                        d_in.press("Enter")
                        time.sleep(0.3)
                        s.page.keyboard.press("Escape")
                for hr_in in s.page.locator("input[aria-label*='hour' i]").all():
                    if hr_in.is_visible():
                        hr_in.scroll_into_view_if_needed()
                        hr_in.click()
                        s.page.keyboard.type(hour_12.zfill(2))
                        time.sleep(0.2)
                for mn_in in s.page.locator("input[aria-label*='minute' i]").all():
                    if mn_in.is_visible():
                        mn_in.click()
                        s.page.keyboard.type(minute_s.zfill(2))
                        time.sleep(0.2)
                for ap_in in s.page.locator("input[aria-label*='meridiem' i], input[aria-label*='AM' i]").all():
                    if ap_in.is_visible():
                        ap_in.click()
                        s.page.keyboard.type(ampm)
                        time.sleep(0.2)
            except Exception:
                pass

            s.page.locator("button:has-text('Schedule'), [role='button']:has-text('Schedule')").last.click()
            time.sleep(4.0)
            return "https://business.facebook.com/latest/content_calendar/"
        except Exception:
            err_png = os.path.join(pkg["dir"], "social_meta_error.png")
            try:
                s.page.screenshot(path=err_png)
            except Exception:
                pass
            raise


def queue_reels(projects: list, platforms=("youtube", "meta"), start_date: str = None,
                post_time: str = DEFAULT_POST_TIME, require_live: bool = True, st: State = None) -> list:
    own = st is None
    st = st or State()
    try:
        for p in projects:
            prepare_package(p, st=st, require_live=require_live)
        existing = st.social_schedules()
        out = []
        for plat in platforms:
            booked = {r["publish_at"] for r in existing if r["platform"] == plat and r["status"] == "scheduled"}
            slots = suggest_slots(projects, start_date=start_date, post_time=post_time, booked=booked)
            tgt = "youtube" if plat == "youtube" else "instagram,facebook"
            for proj, ts in slots.items():
                slug = os.path.basename(os.path.abspath(proj).rstrip("/"))
                sid = st.add_social_schedule(slug, plat, ts, targets=tgt)
                out.append({"id": sid, "project": slug, "platform": plat, "publish_at": ts, "targets": tgt})
        return out
    finally:
        if own:
            st.close()


def run_queue(platform: str = "all", project: str = None, account: str = "a1",
              headless: bool = False, require_live: bool = True, st: State = None) -> list:
    own = st is None
    st = st or State()
    results = []
    try:
        rows = [r for r in st.social_schedules(project=project) if r["status"] in ("queued", "failed")]
        if platform != "all":
            rows = [r for r in rows if r["platform"] == platform]
        for r in rows:
            pkg = prepare_package(r["project"], st=st, require_live=require_live)
            st.set_social_status(r["id"], "uploading")
            try:
                url = (_schedule_youtube(pkg, r["publish_at"], account=account, headless=headless)
                       if r["platform"] == "youtube"
                       else _schedule_meta(pkg, r["publish_at"], account=account, headless=headless))
                st.set_social_status(r["id"], "scheduled", post_url=url)
                st.log_event("social_schedule", f"{r['project']} scheduled on {r['platform']} @ {r['publish_at']}")
                results.append({"project": r["project"], "platform": r["platform"], "status": "scheduled", "url": url})
            except Exception as e:
                st.set_social_status(r["id"], "failed", error=str(e)[:400])
                results.append({"project": r["project"], "platform": r["platform"], "status": "failed", "error": str(e)[:160]})
        return results
    finally:
        if own:
            st.close()


def _selfcheck():
    import tempfile
    import shutil
    d = tempfile.mkdtemp()
    old_proj = globals()["PROJECTS_DIR"]
    try:
        st = State(os.path.join(d, "test.db"))
        globals()["PROJECTS_DIR"] = d
        pdir = os.path.join(d, "test-reel")
        os.makedirs(os.path.join(pdir, "export"), exist_ok=True)
        with open(os.path.join(pdir, "final_veo.mp4"), "wb") as f:
            f.write(b"0" * 12_000)
        with open(os.path.join(pdir, "export", "test-reel.mp4"), "wb") as f:
            f.write(b"0" * 12_000)
        with open(os.path.join(pdir, "export", "cover.png"), "wb") as f:
            f.write(b"PNG" * 500)
        json.dump({"hook": {"lines": ["Papa hamesha jali hui roti", "kyun khaate hain?"]}},
                  open(os.path.join(pdir, "captions.json"), "w"))
        with open(os.path.join(pdir, "publishing.md"), "w", encoding="utf-8") as f:
            f.write("""# Test — publishing sheet

## Titles

**YouTube (searchable Hinglish / English):**
> Papa hamesha jali hui roti kyun khaate hain? - Emotional 3D Short

**YouTube (alt, curiosity):**
> Why does Papa eat burnt roti?

## Caption (Instagram / Facebook)

```
Papa hamesha jali hui roti

Ek dad apni khushi bhool jaata hai.
standardsunrisefoundation.org
```

## YouTube description

```
Heartwarming 3-D short. standardsunrisefoundation.org
```

## Keywords

**YouTube tags (comma list):**
burnt roti, indian short, family love

**Instagram / Facebook keywords (comma list):**
burnt roti, family

**Hashtags (IG/FB, keep to 12–15):**
#BurntRoti, #ParentLove, #3DAnimation
""")

        # 1. Must refuse unapproved/un-signed reel when require_live=True
        try:
            prepare_package("test-reel", st=st, require_live=True)
            raise AssertionError("unapproved reel must be rejected before scheduling")
        except RuntimeError:
            pass

        # 2. Sign off & pass QC -> prepare_package succeeds and fixes truncated 2-line IG hook + commas
        reel = qc.Reel(pdir)
        st.record_qc("test-reel", {"ok": True, "block": [], "gate": [], "warn": [], "checklist": []})
        st.record_eye_review("test-reel", reel.fp, "cherish", "ok")
        pkg = prepare_package("test-reel", st=st, require_live=True)
        assert pkg["cover_path"].endswith("cover.png") and os.path.exists(pkg["cover_path"])
        # Edge case: verify live Studio selector keys stay intact and thumbnail selector accepts un-attr'd <input>
        for req_sel in ("thumbnail_input", "thumbnail_preview", "not_for_kids", "age_not_18", "paid_no", "altered_no", "tags_input"):
            assert req_sel in YOUTUBE_STUDIO_SELECTORS and YOUTUBE_STUDIO_SELECTORS[req_sel]
        assert "ytcp-thumbnail-editor input[type='file']" in YOUTUBE_STUDIO_SELECTORS["thumbnail_input"]
        assert pkg["meta"]["caption"].startswith("Papa hamesha jali hui roti kyun khaate hain?\n\n"), pkg["meta"]["caption"]
        assert "#BurntRoti #ParentLove #3DAnimation" in pkg["meta"]["caption"], pkg["meta"]["caption"]
        assert pkg["youtube"]["audience"] == "not_for_kids"
        assert pkg["youtube"]["age_restriction"] == "not_18_plus"
        assert pkg["youtube"]["paid_promotion"] is False
        assert pkg["youtube"]["altered_content"] == "no"
        assert pkg["youtube"]["tags"].startswith("burnt roti, indian short, family love")
        yt_budget = sum(_youtube_tag_cost(t, i == 0) for i, t in enumerate(pkg["youtube"]["tags"].split(", ")))
        assert 350 <= yt_budget <= YOUTUBE_TAG_MAX_CHARS, yt_budget
        # Edge case: even empty/huge raw tags stay cleanly deduplicated and <= YOUTUBE_TAG_MAX_CHARS
        empty_packed = maximize_youtube_tags("")
        assert 350 <= sum(_youtube_tag_cost(t, i == 0) for i, t in enumerate(empty_packed.split(", "))) <= YOUTUBE_TAG_MAX_CHARS
        huge_tags = ", ".join(f"custom tag number {i}" for i in range(60))
        huge_packed = maximize_youtube_tags(huge_tags)
        assert sum(_youtube_tag_cost(t, i == 0) for i, t in enumerate(huge_packed.split(", "))) <= YOUTUBE_TAG_MAX_CHARS

        # 3. Peak-slot planner skips past cutoff and already-booked slots
        s_today = suggest_slots(["r1", "r2"], now=datetime.datetime(2026, 12, 28, 15, 0))
        assert s_today == {"r1": "2026-12-28 20:00", "r2": "2026-12-29 20:00"}, s_today
        s_late = suggest_slots(["r1", "r2"], now=datetime.datetime(2026, 12, 28, 19, 45),
                               booked={"2026-12-29 20:00"})
        assert s_late == {"r1": "2026-12-30 20:00", "r2": "2026-12-31 20:00"}, s_late

        # 4. Queue idempotency + status ledger persistence
        queued = queue_reels(["test-reel"], start_date="2026-12-28", st=st)
        assert len(queued) == 2 and {q["platform"] for q in queued} == {"youtube", "meta"}, queued
        rows = st.social_schedules("test-reel")
        assert len(rows) == 2 and all(r["status"] == "queued" for r in rows)
        st.set_social_status(rows[0]["id"], "scheduled", post_url="https://youtube.com/shorts/abc")
        # Updating queue must NOT clobber already-scheduled row
        queue_reels(["test-reel"], start_date="2026-12-30", st=st)
        sched_row = [r for r in st.social_schedules("test-reel") if r["id"] == rows[0]["id"]][0]
        assert sched_row["status"] == "scheduled" and sched_row["publish_at"] == "2026-12-28 20:00"
        st.close()
        print("OK: social_scheduler safety gate, 2-line hook expansion, peak slot planner, and schedule ledger verified")
    finally:
        globals()["PROJECTS_DIR"] = old_proj
        shutil.rmtree(d, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description="Social scheduling agent for approved Reels/Shorts")
    sub = ap.add_subparsers(dest="cmd")

    q = sub.add_parser("queue", help="Plan and queue approved reels for YouTube & Meta")
    q.add_argument("projects", nargs="+")
    q.add_argument("--start", help="First post date YYYY-MM-DD (default: next peak 20:00 slot)")
    q.add_argument("--time", default=DEFAULT_POST_TIME, help="Local time HH:MM (default 20:00)")
    q.add_argument("--platforms", default="youtube,meta", help="Comma-separated: youtube,meta")
    q.add_argument("--force", action="store_true", help="Bypass eye-review live gate check")

    r = sub.add_parser("run", help="Execute queued schedules in persistent Chrome browser")
    r.add_argument("--platform", default="all", choices=["all", "youtube", "meta"])
    r.add_argument("--project", help="Run only one project slug")
    r.add_argument("--account", default="a1")
    r.add_argument("--headless", action="store_true")
    r.add_argument("--force", action="store_true")

    lg = sub.add_parser("login", help="Open persistent Chrome window to save YouTube or Meta login")
    lg.add_argument("platform", choices=["youtube", "meta"])
    lg.add_argument("--account", default="a1")

    mk = sub.add_parser("mark", help="Record an already-scheduled post into state.db")
    mk.add_argument("project")
    mk.add_argument("platform", choices=["youtube", "meta"])
    mk.add_argument("--at", required=True, help="Scheduled YYYY-MM-DD HH:MM")
    mk.add_argument("--url", default="")

    sub.add_parser("status", help="Show social schedule ledger")
    ap.add_argument("--selfcheck", action="store_true")

    args = ap.parse_args()
    if args.selfcheck:
        _selfcheck()
        return
    if args.cmd == "queue":
        plats = tuple(p.strip() for p in args.platforms.split(",") if p.strip())
        res = queue_reels(args.projects, platforms=plats, start_date=args.start,
                          post_time=args.time, require_live=not args.force)
        for item in res:
            print(f"  queued {item['project']} -> {item['platform']} ({item['targets']}) @ {item['publish_at']}")
    elif args.cmd == "run":
        res = run_queue(platform=args.platform, project=args.project, account=args.account,
                        headless=args.headless, require_live=not args.force)
        for item in res:
            print(f"  {item['project']} [{item['platform']}]: {item['status']} {item.get('url') or item.get('error') or ''}")
    elif args.cmd == "login":
        import select
        from browser import Session
        url = "https://studio.youtube.com" if args.platform == "youtube" else "https://business.facebook.com/latest/home"
        with Session(args.platform, args.account, headless=False) as s:
            s.goto(url)
            print(f"Sign in to {args.platform} in Chrome, then close the window (or press Enter) to save session...", flush=True)
            stdin_open = bool(sys.stdin and not sys.stdin.closed)
            while not s.closed():
                try:
                    if stdin_open:
                        r, _, _ = select.select([sys.stdin], [], [], 1.0)
                        if r:
                            line = sys.stdin.readline()
                            if line:
                                break
                            stdin_open = False  # pipe closed (/dev/null); wait for Chrome window close
                    else:
                        time.sleep(1.0)
                except Exception:
                    stdin_open = False
                    time.sleep(1.0)
        print(f"  saved {args.platform}/{args.account} profile to profiles/{args.platform}__{args.account}", flush=True)
    elif args.cmd == "mark":
        st = State()
        tgt = "youtube" if args.platform == "youtube" else "instagram,facebook"
        sid = st.add_social_schedule(args.project, args.platform, args.at, targets=tgt)
        st.set_social_status(sid, "scheduled", post_url=args.url or None)
        st.close()
        print(f"  recorded {args.project} [{args.platform}] scheduled @ {args.at}")
    else:
        st = State()
        rows = st.social_schedules()
        st.close()
        if not rows:
            print("No scheduled or queued social posts.")
            return
        for row in rows:
            print(f"  [{row['status']:9}] {row['publish_at']}  {row['project']:24}  {row['platform']:7} ({row['targets']})  {row['post_url'] or row['last_error'] or ''}")


if __name__ == "__main__":
    main()
