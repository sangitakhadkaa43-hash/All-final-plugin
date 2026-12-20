#!/usr/bin/env python3
"""jarvis_exhibition_plugin.py - Prashant 56 (upgraded single file)
Feed recognized speech text to Jarvis.handle(text). handle() never raises.
Run Jarvis in its own thread if your speech loop is async.
"""
from __future__ import annotations
import asyncio, base64, ctypes, difflib, json, mimetypes, os, platform, re, subprocess, sys, time
import concurrent.futures as cf
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
import psutil
from playwright.sync_api import sync_playwright, Error as PWError

HOME = Path.home()
DOWNLOADS = HOME / "Downloads"
PROFILE_ROOT = HOME / ".jarvis" / "profiles"
ALLOWED_DIRS = [DOWNLOADS, HOME / "Documents", HOME / "Desktop"]
ALLOWED_EXT = {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".txt", ".md",
               ".mp3", ".mp4", ".docx", ".pptx", ".xlsx"}
RAM_WARN, RAM_CRIT = 80.0, 90.0
IDLE_WARN_S, IDLE_CRIT_S = 600, 120

BROWSERS = {
    "brave": {"channel": None, "exe": [
        r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe",
        "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        "/usr/bin/brave-browser", "/usr/bin/brave"]},
    "edge": {"channel": "msedge", "exe": []},
    "chrome": {"channel": "chrome", "exe": []},
}
ALIASES = {"microsoft edge": "edge", "google chrome": "chrome", "brave browser": "brave"}

ORDINALS = {
    "first": 0, "1st": 0, "one": 0,
    "second": 1, "2nd": 1, "two": 1,
    "third": 2, "3rd": 2, "three": 2,
    "fourth": 3, "4th": 3, "four": 3,
    "fifth": 4, "5th": 4, "five": 4,
}

YT_KEYS = {"play": "k", "pause": "k", "mute": "m", "unmute": "m", "fullscreen": "f",
           "next": "Shift+N", "previous": "Shift+P", "louder": "ArrowUp", "quieter": "ArrowDown",
           "forward": "l", "rewind": "j", "captions": "c"}
SETTINGS = {"wifi": "ms-settings:network-wifi", "bluetooth": "ms-settings:bluetooth",
            "display": "ms-settings:display", "sound": "ms-settings:sound",
            "notifications": "ms-settings:notifications", "battery": "ms-settings:batterysaver",
            "privacy": "ms-settings:privacy", "update": "ms-settings:windowsupdate"}

SCROLL_JS = """([dir]) => {
  const vis = e => { const r = e.getBoundingClientRect(); return r.width > 100 && r.height > 100; };
  let best = null, area = 0;
  for (const e of document.querySelectorAll('*')) {
    const oy = getComputedStyle(e).overflowY;
    if ((oy === 'auto' || oy === 'scroll') && e.scrollHeight > e.clientHeight + 50 && vis(e)) {
      const a = e.clientWidth * e.clientHeight; if (a > area) { area = a; best = e; }
    }
  }
  const el = best || document.scrollingElement || document.documentElement;
  const step = Math.round(el.clientHeight * 0.8);
  if (dir === 'top') el.scrollTo({top: 0, behavior: 'smooth'});
  else if (dir === 'bottom') el.scrollTo({top: el.scrollHeight, behavior: 'smooth'});
  else el.scrollBy({top: dir === 'down' ? step : -step, behavior: 'smooth'});
  return best ? 'inner container' : 'page';
}"""

COLLECT_TARGETS_JS = """() => {
  const isVis = el => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 4 && r.height > 4 && s.visibility !== 'hidden' && s.display !== 'none' && parseFloat(s.opacity || '1') > 0;
  };
  const clean = t => (t || '').replace(/\\s+/g, ' ').trim();
  const sel = [
    'li.b_algo h2 a', '#search a:has(h3)', "[data-testid='result-title-a']",
    'a[href]', 'button', '[role="button"]', '[role="link"]', '[role="tab"]', '[role="menuitem"]',
    'input[type="submit"]', 'summary'
  ].join(',');
  const out = [];
  const seen = new Set();
  let idx = 0;
  for (const el of document.querySelectorAll(sel)) {
    if (!isVis(el)) continue;
    const text = clean(el.innerText || el.getAttribute('aria-label') || el.getAttribute('title') || el.getAttribute('alt') || '');
    const href = el.tagName === 'A' ? (el.href || '') : '';
    const isResult = el.matches('li.b_algo h2 a, #search a:has(h3), [data-testid="result-title-a"]');
    if (!text && !href) continue;
    const key = `${text}|${href}|${el.tagName}`;
    if (seen.has(key)) continue;
    seen.add(key);
    el.setAttribute('data-jarvis-idx', String(idx));
    out.push({
      idx: idx++,
      tag: el.tagName.toLowerCase(),
      role: el.getAttribute('role') || '',
      text: text.slice(0, 140),
      href: href.slice(0, 220),
      isResult
    });
  }
  return out.slice(0, 250);
}"""

RESULT_SELECTORS = ["li.b_algo h2 a", "#search a:has(h3)", "[data-testid='result-title-a']",
                    "main a[href^='http']:visible", "a[href^='http']:visible"]


def ask_yes_no(prompt: str) -> bool:
    try:
        return input(f"{prompt} [y/N] ").strip().lower() in ("y", "yes")
    except (EOFError, KeyboardInterrupt):
        return False


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _score_target(query: str, item: dict) -> float:
    q = _norm(query)
    if not q:
        return 0.0
    text = _norm(item.get("text", ""))
    href = _norm(item.get("href", ""))
    hay = f"{text} {href}".strip()
    if not hay:
        return 0.0
    score = 0.0
    if text == q:
        score += 1.0
    elif q in text:
        score += 0.78
    elif q in hay:
        score += 0.55
    q_words = set(q.split())
    t_words = set(text.split())
    if q_words:
        score += 0.45 * (len(q_words & t_words) / len(q_words))
    score += 0.35 * difflib.SequenceMatcher(None, q, text or href).ratio()
    if item.get("tag") in ("a", "button") or item.get("role") in ("link", "button", "tab", "menuitem"):
        score += 0.08
    return score


# ======================= BROWSER HUB =======================
class BrowserHub:
    def __init__(self):
        self.pw = sync_playwright().start()
        self.ctxs: dict = {}
        self.current: str | None = None
        self.active = None
        self.last_used: dict = {}
        self.last_channel: str = "whatsapp"
        self.last_contact: str | None = None

    def _exe(self, name):
        return next((p for p in BROWSERS[name]["exe"] if Path(p).exists()), None)

    def open_browser(self, name: str):
        name = ALIASES.get(name.lower().strip(), name.lower().strip())
        if name not in BROWSERS:
            raise ValueError(f"Unsupported browser: {name}")
        ctx = self.ctxs.get(name)
        if ctx is None:
            prof = PROFILE_ROOT / name
            prof.mkdir(parents=True, exist_ok=True)
            kw = dict(user_data_dir=str(prof), headless=False, no_viewport=True,
                      accept_downloads=True, args=["--start-maximized"])
            exe = self._exe(name)
            if exe:
                kw["executable_path"] = exe
            elif BROWSERS[name]["channel"]:
                kw["channel"] = BROWSERS[name]["channel"]
            else:
                raise FileNotFoundError(f"{name} is not installed in a known location")
            ctx = self.pw.chromium.launch_persistent_context(**kw)
            ctx.on("close", lambda *_: self.ctxs.pop(name, None))
            self.ctxs[name] = ctx
        self.current = name
        return ctx

    def _ctx(self):
        return self.ctxs.get(self.current) or self.open_browser(self.current or "chrome")

    def page(self):
        ctx = self._ctx()
        pages = [p for p in ctx.pages if not p.is_closed()]
        pg = self.active if self.active in pages else (pages[-1] if pages else ctx.new_page())
        self.active = pg
        pg.bring_to_front()
        self.last_used[pg] = time.time()
        return pg

    def new_tab(self, url: str = ""):
        pg = self._ctx().new_page()
        self.active = pg
        self.last_used[pg] = time.time()
        if url:
            pg.goto(url, wait_until="domcontentloaded", timeout=25000)
        return pg

    def goto(self, url: str):
        if not re.match(r"^[a-z][a-z0-9+.-]*://", url, re.I):
            url = "https://" + url
        if urllib.parse.urlparse(url).scheme not in ("http", "https"):
            raise ValueError("Only http/https URLs are allowed")
        pg = self.page()
        pg.goto(url, wait_until="domcontentloaded", timeout=25000)
        return pg

    def search(self, query: str):
        self.goto("https://www.bing.com/search?q=" + urllib.parse.quote_plus(query))
        return f"Searched for {query}."

    def scroll(self, direction: str):
        where = self.page().evaluate(SCROLL_JS, [direction])
        return f"Scrolled {direction} ({where})."

    def _click_element_by_idx(self, pg, idx: int, label: str) -> str:
        loc = pg.locator(f"[data-jarvis-idx='{idx}']").first
        loc.scroll_into_view_if_needed(timeout=4000)
        with pg.context.expect_page(timeout=2000) as popup_info:
            try:
                loc.click(timeout=5000)
                target_pg = pg
                try:
                    popup = popup_info.value
                    popup.wait_for_load_state("domcontentloaded", timeout=15000)
                    self.active = popup
                    popup.bring_to_front()
                    target_pg = popup
                except Exception:
                    target_pg.wait_for_load_state("domcontentloaded", timeout=10000)
                return f"Opened/clicked '{label[:60]}' -> {target_pg.title()[:60]}."
            except PWError:
                raise

    def click_ordinal_result(self, ordinal_word: str) -> str:
        idx_wanted = ORDINALS.get(ordinal_word.lower())
        if idx_wanted is None:
            return f"Unknown ordinal '{ordinal_word}'."
        pg = self.page()
        items = pg.evaluate(COLLECT_TARGETS_JS)
        results = [it for it in items if it.get("isResult")]
        pool = results if results else [it for it in items if it.get("href", "").startswith("http")]
        if not pool:
            return self.click_first_result() if idx_wanted == 0 else "No clickable webpages found on this page."
        if idx_wanted >= len(pool):
            return f"Only {len(pool)} result(s) found; couldn't open #{idx_wanted + 1}."
        chosen = pool[idx_wanted]
        return self._click_element_by_idx(pg, chosen["idx"], chosen.get("text") or chosen.get("href") or f"result {idx_wanted + 1}")

    def click_inside_or_by_name(self, target: str) -> str:
        target = target.strip()
        ord_match = re.match(r"^(?:the\s+)?(first|1st|second|2nd|third|3rd|fourth|4th|fifth|5th)(?:\s+(?:result|link|webpage|website|page))?$", target, re.I)
        if ord_match:
            return self.click_ordinal_result(ord_match.group(1))

        pg = self.page()
        # 1. Try exact/accessible Playwright roles first for inside-page controls
        for role in ("button", "link", "tab", "menuitem"):
            loc = pg.get_by_role(role, name=re.compile(re.escape(target), re.I)).first
            try:
                if loc.count() and loc.is_visible():
                    loc.scroll_into_view_if_needed(timeout=2000)
                    loc.click(timeout=3500)
                    return f"Clicked {role} '{target}'."
            except PWError:
                pass

        # 2. Score all visible links/buttons/results on the page
        items = pg.evaluate(COLLECT_TARGETS_JS)
        if not items:
            return f"Couldn't find '{target}' on this page."
        ranked = sorted((( _score_target(target, it), it) for it in items), key=lambda x: x[0], reverse=True)
        best_score, best = ranked[0]
        if best_score < 0.35:
            suggestions = [it["text"] for _, it in ranked[:3] if it.get("text")]
            hint = f" Closest matches: {', '.join(suggestions)}." if suggestions else ""
            return f"Not confident enough to click '{target}'.{hint}"
        return self._click_element_by_idx(pg, best["idx"], best.get("text") or best.get("href") or target)

    def click_first_result(self):
        pg = self.page()
        for sel in RESULT_SELECTORS:
            loc = pg.locator(sel).first
            try:
                loc.wait_for(state="visible", timeout=2500)
                loc.click(timeout=4000)
                pg.wait_for_load_state("domcontentloaded", timeout=15000)
                return f"Opened first result: {pg.title()[:60]}"
            except PWError:
                continue
        return "I couldn't find a result to click on this page."

    def messenger(self, contact: str, text: str):
        pg = self.new_tab("https://www.messenger.com/")
        pg.wait_for_timeout(2500)
        if pg.locator("input[name='email'], input#email").count():
            return "Messenger isn't logged in. Log in once in this window; the session is saved."
        box = pg.get_by_placeholder(re.compile("Search Messenger", re.I)).first
        box.click(timeout=10000)
        box.fill(contact)
        pg.wait_for_timeout(1500)
        pg.locator("a[href*='/t/'], [role='option']").first.click(timeout=8000)
        msg = pg.get_by_role("textbox", name=re.compile("message", re.I)).last
        msg.click(timeout=10000)
        pg.keyboard.type(text, delay=20)
        pg.keyboard.press("Enter")
        self.last_channel, self.last_contact = "messenger", contact
        return f"Message sent to {contact}."

    def download_first_image(self, query: str):
        pg = self.new_tab("https://www.bing.com/images/search?q=" + urllib.parse.quote_plus(query))
        first = pg.locator("a.iusc").first
        first.wait_for(state="attached", timeout=10000)
        cands = []
        try:
            cands.append(json.loads(first.get_attribute("m") or "{}").get("murl"))
        except ValueError:
            pass
        cands.append(pg.locator("img.mimg").first.get_attribute("src"))
        DOWNLOADS.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"\W+", "_", query).strip("_")[:40] or "image"
        for u in filter(None, cands):
            try:
                if u.startswith("data:image/"):
                    head, b64 = u.split(",", 1)
                    data, ctype = base64.b64decode(b64), head[5:].split(";")[0]
                else:
                    r = pg.context.request.get(u, headers={"Referer": "https://www.bing.com/"}, timeout=20000)
                    ctype = r.headers.get("content-type", "").split(";")[0]
                    if not r.ok or not ctype.startswith("image/"):
                        continue
                    data = r.body()
                ext = mimetypes.guess_extension(ctype) or ".jpg"
                if ext == ".jpe":
                    ext = ".jpg"
                out = DOWNLOADS / f"{slug}_{int(time.time())}{ext}"
                out.write_bytes(data)
                return f"Saved image to {out}"
            except Exception:
                continue
        return "I found the image but couldn't download it."

    def close_idle(self, idle_s: int) -> int:
        now, closed = time.time(), 0
        for ctx in list(self.ctxs.values()):
            pages = [p for p in ctx.pages if not p.is_closed()]
            for p in pages:
                seen = self.last_used.setdefault(p, now)
                if p is not self.active and len(pages) - closed > 1 and now - seen > idle_s:
                    try:
                        p.close()
                        closed += 1
                    except PWError:
                        pass
        return closed

    def memory_guard(self) -> str | None:
        pct = psutil.virtual_memory().percent
        if pct >= RAM_CRIT:
            return f"RAM critical ({pct:.0f}%). Closed {self.close_idle(IDLE_CRIT_S)} idle tab(s)."
        if pct >= RAM_WARN:
            return f"RAM high ({pct:.0f}%). Closed {self.close_idle(IDLE_WARN_S)} idle tab(s)."
        return None

    def shutdown(self):
        for c in list(self.ctxs.values()):
            try:
                c.close()
            except Exception:
                pass
        try:
            self.pw.stop()
        except Exception:
            pass


# ======================= SAFE FILE OPEN =======================
def safe_open_file(raw: str, confirm=ask_yes_no) -> str:
    p = Path(raw.strip().strip('"')).expanduser()
    if not p.is_absolute():
        p = next((d / p for d in ALLOWED_DIRS if (d / p).exists()), p)
    try:
        p = p.resolve(strict=True)
    except OSError:
        return "That file doesn't exist."
    if not p.is_file():
        return "That's not a file."
    if p.suffix.lower() not in ALLOWED_EXT:
        return f"Blocked: {p.suffix or 'this'} files aren't on the allowlist."
    if not any(p.is_relative_to(d.resolve()) for d in ALLOWED_DIRS if d.exists()):
        return "Blocked: that file is outside Downloads, Documents and Desktop."
    if not confirm(f"Open {p.name}?"):
        return "Cancelled. Nothing was opened."
    if platform.system() == "Windows":
        os.startfile(str(p))  # noqa
    else:
        subprocess.Popen(["open" if platform.system() == "Darwin" else "xdg-open", str(p)])
    return f"Opened {p.name}."


# ======================= AUTO-REPLY RULES & EXTRAS =======================
@dataclass
class AutoReplyRule:
    sender: str
    reply_text: str
    channel: str = "any"
    cooldown_s: int = 300
    last_replied_at: float = 0.0
    last_seen_sig: str = ""


class Extras:
    def __init__(self, hub: BrowserHub, confirm, auto_send_replies: bool = False):
        self.hub, self.confirm = hub, confirm
        self.auto_send_replies = auto_send_replies
        self.rules: dict[str, AutoReplyRule] = {}

    # ---- WhatsApp Web
    def _wa_open_chat(self, contact):
        pg = self.hub.new_tab("https://web.whatsapp.com/")
        search = pg.locator("div[contenteditable='true'][data-tab='3'], [aria-label='Search input textbox']").first
        try:
            search.wait_for(state="visible", timeout=60000)
        except PWError:
            return None, "WhatsApp isn't logged in. Scan the QR code in the window once; it's saved after that."
        search.click()
        search.fill(contact)
        pg.wait_for_timeout(1500)
        pg.keyboard.press("Enter")
        pg.wait_for_timeout(1000)
        header = pg.locator("#main header").first
        header.wait_for(state="visible", timeout=8000)
        who = header.inner_text().split("\n")[0]
        self.hub.last_channel, self.hub.last_contact = "whatsapp", who
        return (pg, who), None

    def whatsapp_open(self, contact):
        res, err = self._wa_open_chat(contact)
        return err or f"Opened WhatsApp chat with {res[1]}."

    def whatsapp_send(self, contact, text, skip_confirm: bool = False):
        res, err = self._wa_open_chat(contact)
        if err:
            return err
        pg, who = res
        if not skip_confirm and not self.confirm(f"Send to '{who}' on WhatsApp: \"{text}\"?"):
            return "Cancelled. Nothing was sent."
        box = pg.locator("#main footer div[contenteditable='true']").first
        box.click()
        pg.keyboard.type(text, delay=15)
        pg.keyboard.press("Enter")
        return f"WhatsApp message sent to {who}."

    def reply_message(self, contact: str | None, text: str) -> str:
        target = (contact or self.hub.last_contact or "").strip()
        if not target:
            return "No recent conversation to reply to. Specify who to reply to."
        if self.hub.last_channel == "messenger":
            return self.hub.messenger(target, text)
        return self.whatsapp_send(target, text)

    def call_person(self, target: str) -> str:
        cleaned = target.strip()
        phone_match = re.fullmatch(r"[\+\d\s\-()]{6,}", cleaned)
        if phone_match:
            digits = re.sub(r"[^\d+]", "", cleaned)
            if not self.confirm(f"Place a phone call to {digits} using your system dialer?"):
                return "Cancelled."
            uri = f"tel:{digits}"
            if platform.system() == "Windows":
                os.startfile(uri)  # noqa
            elif platform.system() == "Darwin":
                subprocess.Popen(["open", uri])
            else:
                subprocess.Popen(["xdg-open", uri])
            return f"Opened dialer for {digits} (answer/talk on your device)."

        # Web chat call UI cannot reliably stream audio through Playwright
        pg = self.hub.new_tab("https://web.whatsapp.com/")
        res, err = self._wa_open_chat(cleaned)
        if err:
            return f"{err} Note: browser automation cannot stream voice audio for calls."
        _, who = res
        return f"Opened chat with {who}. Click the call button manually (Playwright cannot stream voice audio)."

    # ---- Auto-reply rules
    def add_auto_reply(self, sender: str, reply_text: str) -> str:
        key = _norm(sender)
        self.rules[key] = AutoReplyRule(sender=sender.strip(), reply_text=reply_text.strip())
        return f"Auto-reply set: if {sender.strip()} messages me, reply \"{reply_text.strip()}\"."

    def remove_auto_reply(self, sender: str | None = None) -> str:
        if not sender:
            self.rules.clear()
            return "Cleared all auto-reply rules."
        key = _norm(sender)
        if self.rules.pop(key, None):
            return f"Removed auto-reply rule for {sender}."
        return f"No auto-reply rule found for {sender}."

    def list_auto_replies(self) -> str:
        if not self.rules:
            return "No active auto-reply rules."
        return "; ".join(f"{r.sender} -> \"{r.reply_text}\"" for r in self.rules.values())

    def check_and_apply_auto_replies(self) -> str:
        if not self.rules:
            return "No auto-reply rules configured."
        ctx = self.hub.ctxs.get(self.hub.current)
        if not ctx:
            return "No browser session open to check WhatsApp Web messages."
        wa_pg = next((p for p in ctx.pages if not p.is_closed() and "web.whatsapp.com" in p.url), None)
        if not wa_pg:
            return "Open WhatsApp Web first to scan incoming messages."

        wa_pg.bring_to_front()
        chats = wa_pg.evaluate("""() => {
          const rows = [...document.querySelectorAll('#pane-side [role="listitem"]')];
          return rows.slice(0, 20).map(r => {
            const txt = (r.innerText || '').split('\\n').map(s => s.trim()).filter(Boolean);
            const hasUnread = !!r.querySelector('[aria-label*="unread"], span[data-testid="icon-unread-count"]');
            return {title: txt[0] || '', preview: txt.slice(1).join(' | '), hasUnread};
          });
        }""")
        now = time.time()
        actions = []
        for ch in chats:
            title = ch.get("title", "")
            preview = ch.get("preview", "")
            if not ch.get("hasUnread"):
                continue
            for key, rule in self.rules.items():
                if key and (key in _norm(title) or _norm(title) in key):
                    sig = f"{title}:{preview}"
                    if sig == rule.last_seen_sig and (now - rule.last_replied_at) < rule.cooldown_s:
                        continue
                    rule.last_seen_sig = sig
                    if not self.auto_send_replies and not self.confirm(f"Auto-reply to '{title}' with \"{rule.reply_text}\"?"):
                        actions.append(f"Skipped auto-reply to {title}.")
                        continue
                    res = self.whatsapp_send(title, rule.reply_text, skip_confirm=True)
                    rule.last_replied_at = time.time()
                    actions.append(res)
        return " ".join(actions) or "No matching unread messages needed an auto-reply."

    # ---- X / Twitter
    @staticmethod
    def _handle(s):
        return re.sub(r"[^\w]", "", s.replace(" ", ""))

    def x_open(self, who):
        self.hub.new_tab(f"https://x.com/{self._handle(who)}")
        return f"Opened x.com/{self._handle(who)}."

    def x_dm(self, who, text):
        pg = self.hub.new_tab("https://x.com/messages/compose")
        s = pg.locator("[data-testid='searchPeople']").first
        try:
            s.wait_for(state="visible", timeout=20000)
        except PWError:
            return "X isn't logged in. Log in once in this window; it's saved after that."
        s.fill(who)
        user = pg.locator("[data-testid='TypeaheadUser']").first
        user.wait_for(state="visible", timeout=8000)
        name = user.inner_text().split("\n")[0]
        if not self.confirm(f"Send X DM to '{name}': \"{text}\"?"):
            return "Cancelled. Nothing was sent."
        user.click()
        pg.locator("[data-testid='nextButton']").click()
        pg.locator("[data-testid='dmComposerTextInput']").click()
        pg.keyboard.type(text, delay=15)
        pg.locator("[data-testid='dmComposerSendButton']").click()
        self.hub.last_channel, self.hub.last_contact = "x", name
        return f"DM sent to {name}."

    # ---- YouTube
    def _yt_page(self):
        ctx = self.hub.ctxs.get(self.hub.current)
        for p in (ctx.pages if ctx else []):
            if not p.is_closed() and "youtube.com" in p.url:
                self.hub.active = p
                p.bring_to_front()
                return p
        return None

    def yt_play(self, query):
        pg = self.hub.new_tab("https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(query))
        v = pg.locator("ytd-video-renderer a#video-title").first
        v.wait_for(state="visible", timeout=15000)
        title = (v.get_attribute("title") or "video")[:70]
        v.click()
        return f"Playing: {title}"

    def yt_control(self, action):
        if action not in YT_KEYS:
            return f"I can't do '{action}' on YouTube."
        pg = self._yt_page()
        if not pg:
            return "No YouTube tab is open."
        pg.evaluate("document.querySelector('#movie_player')?.focus()")
        pg.keyboard.press(YT_KEYS[action])
        return f"YouTube: {action}."

    # ---- system (allowlisted only)
    def open_settings(self, name):
        uri = SETTINGS.get(name)
        if not uri or platform.system() != "Windows":
            return f"I can open these settings: {', '.join(SETTINGS)} (Windows only)."
        os.startfile(uri)  # noqa
        return f"Opened {name} settings."

    def volume(self, what):
        import pyautogui
        key = {"up": "volumeup", "down": "volumedown", "mute": "volumemute"}[what]
        pyautogui.press(key, presses=1 if what == "mute" else 3)
        return f"Volume {what}."

    def lock(self):
        if platform.system() == "Windows":
            ctypes.windll.user32.LockWorkStation()
            return "Locked."
        return "Lock is only wired for Windows."

    # ---- notifications
    def read_notifications(self):
        try:
            with cf.ThreadPoolExecutor(1) as ex:
                return ex.submit(lambda: asyncio.run(self._toast_read())).result(timeout=10)
        except Exception:
            pass
        out = []
        for ctx in self.hub.ctxs.values():
            for p in ctx.pages:
                if not p.is_closed():
                    m = re.match(r"\((\d+)\)\s*(.+)", p.title() or "")
                    if m:
                        out.append(f"{m[1]} unread in {m[2][:30]}")
        return "; ".join(out) or "No notifications I can read right now."

    @staticmethod
    async def _toast_read():
        from winsdk.windows.ui.notifications.management import (
            UserNotificationListener as L, UserNotificationListenerAccessStatus as S)
        from winsdk.windows.ui.notifications import NotificationKinds
        lst = L.current
        if await lst.request_access_async() != S.ALLOWED:
            raise PermissionError
        items = []
        for n in list(await lst.get_notifications_async(NotificationKinds.TOAST))[-5:]:
            app = n.app_info.display_info.display_name
            texts = [t.text for t in n.notification.visual.get_binding("ToastGeneric").get_text_elements()]
            items.append(f"{app}: {' - '.join(texts)}")
            if any(w in " ".join(texts).lower() for w in ("incoming call", "calling")):
                items[-1] += "  [CALL: answer it on your phone]"
        return "; ".join(items) or "No new notifications."


def extra_routes(x: Extras):
    yt = "|".join(YT_KEYS)
    return [
        (r"^(?:if|when) (.+?) messages? me[,]?\s*(?:then\s+)?reply\s+(.+)$",
         lambda m: x.add_auto_reply(m[1], m[2]), False, "if john messages me reply i am not ready"),
        (r"^auto reply to (.+?) (?:with|saying|:) (.+)$",
         lambda m: x.add_auto_reply(m[1], m[2]), False, "auto reply to john with busy"),
        (r"^(?:list|show) auto replies$", lambda m: x.list_auto_replies(), False, "list auto replies"),
        (r"^(?:stop|clear) auto replying(?: to (.+))?$",
         lambda m: x.remove_auto_reply(m[1] if m.lastindex else None), False, "stop auto replying"),
        (r"^(?:check messages|run auto replies)$",
         lambda m: x.check_and_apply_auto_replies(), False, "check messages"),
        (r"^reply(?: to (.+?))? (?:saying|that|:) (.+)$",
         lambda m: x.reply_message(m[1], m[2]), True, "reply saying i am not ready"),
        (r"^call (.+)$", lambda m: x.call_person(m[1]), True, "call john"),
        (r"^(?:whatsapp|message on whatsapp) (.+?) (?:saying|that|:) (.+)$",
         lambda m: x.whatsapp_send(m[1], m[2]), False, "whatsapp john saying hello"),
        (r"^open (.+?)(?:'s)? whatsapp(?: chat)?$", lambda m: x.whatsapp_open(m[1]), False, "open john whatsapp chat"),
        (r"^(?:dm|twitter message|x message) (.+?) (?:saying|that|:) (.+)$",
         lambda m: x.x_dm(m[1], m[2]), False, "dm john saying hello"),
        (r"^(?:open|show) (.+?) on (?:twitter|x)$", lambda m: x.x_open(m[1]), False, "open john on twitter"),
        (r"^(?:play|search youtube for) (.+?)(?: on youtube)?$", lambda m: x.yt_play(m[1]), False, "play lofi on youtube"),
        (rf"^youtube ({yt})$", lambda m: x.yt_control(m[1]), False, "youtube pause"),
        (r"^open (\w+) settings$", lambda m: x.open_settings(m[1]), False, "open wifi settings"),
        (r"^volume (up|down|mute)$", lambda m: x.volume(m[1]), False, "volume up"),
        (r"^read (?:my )?notifications$", lambda m: x.read_notifications(), False, "read my notifications"),
        (r"^lock (?:the )?(?:computer|pc)$", lambda m: x.lock(), True, "lock the computer"),
    ]


# ======================= JARVIS ROUTER =======================
class Jarvis:
    def __init__(self, confirm=ask_yes_no, speak=print, auto_send_replies: bool = False):
        self.hub = BrowserHub()
        self.confirm, self.say = confirm, speak
        B = r"(brave|edge|microsoft edge|chrome|google chrome)"
        self.routes = [
            (rf"^(?:open|launch|start) {B}$", lambda m: self._open(m[1]), False, "open chrome"),
            (r"^(?:go to|navigate to|open) (\S+\.\S+)$", lambda m: self._go(m[1]), False, "go to example.com"),
            (r"^search (?:for )?(.+)$", lambda m: self.hub.search(m[1]), False, "search for flowers"),
            (r"^scroll (up|down|to top|to bottom|top|bottom)$",
             lambda m: self.hub.scroll(m[1].replace("to ", "")), False, "scroll down"),
            (r"^click (?:on )?(?:the )?(first|1st|second|2nd|third|3rd|fourth|4th|fifth|5th)(?:\s+(?:result|link|webpage|website|page))?$",
             lambda m: self.hub.click_ordinal_result(m[1]), False, "click second webpage"),
            (r"^click (?:on )?(.+)$",
             lambda m: self.hub.click_inside_or_by_name(m[1]), False, "click sign in"),
            (r"^(?:message|text) (.+?) (?:saying|that|:) (.+)$",
             lambda m: self.hub.messenger(m[1], m[2]), True, "message john saying hello"),
            (r"^download (?:the )?first image (?:of |for |from search |from )?(.+)$",
             lambda m: self.hub.download_first_image(m[1]), False, "download first image of flower"),
            (r"^open file (.+)$", lambda m: safe_open_file(m[1], self.confirm), False, "open file report.pdf"),
            (r"^(?:ram|memory) status$", lambda m: f"RAM at {psutil.virtual_memory().percent:.0f}%.", False, "memory status"),
            (r"^close idle tabs$", lambda m: f"Closed {self.hub.close_idle(60)} idle tab(s).", False, "close idle tabs"),
        ]
        self.extras = Extras(self.hub, self.confirm, auto_send_replies=auto_send_replies)
        self.routes[:0] = extra_routes(self.extras)

    def _open(self, name):
        self.hub.open_browser(name)
        self.hub.page()
        return f"{name.title()} is open."

    def _go(self, url):
        self.hub.goto(url)
        return f"Went to {url}."

    def handle(self, text: str) -> str:
        try:
            reply = self._route(re.sub(r"\s+", " ", text.lower()).strip(" .!?"))
        except Exception as e:
            reply = f"That didn't work ({type(e).__name__}). Nothing else was changed."
        self.say(reply)
        return reply

    def _route(self, t: str) -> str:
        if not t:
            return "I didn't catch that."
        note = self.hub.memory_guard()
        for rx, fn, needs_ok, _ in self.routes:
            m = re.match(rx, t)
            if m:
                if needs_ok and not self.confirm(f"Confirm: {t}?"):
                    return "Cancelled."
                out = fn(m)
                return f"{note} {out}" if note else out
        examples = [ex for _, _, _, ex in self.routes]
        close = difflib.get_close_matches(t, examples, n=1, cutoff=0.6)
        if close:
            return (f"Dry run: I'm not sure about '{t}'. Closest command is '{close[0]}'. "
                    "Say it in that form and I'll run it.")
        if self.confirm(f"Dry run: unknown command '{t}'. No action taken. Search the web for it instead?"):
            return self.hub.search(t)
        return "Okay, I did nothing."


if __name__ == "__main__":
    j = Jarvis()
    try:
        while True:
            line = input("you> ")
            if line.strip().lower() in ("quit", "exit", "shutdown"):
                break
            j.handle(line)
    finally:
        j.hub.shutdown()
