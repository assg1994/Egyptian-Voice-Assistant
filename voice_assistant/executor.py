"""Executors: Playwright (browser) and desktop (Windows pyautogui/UIA).
التنفيذ: متصفح حقيقي، وسطح مكتب للاب.

No false success: an unknown/unsupported kind is ok=False, a dry-run says
so explicitly, and every real action is verified afterwards where the
platform allows it (page URL/title/body, typed-value readback, click
effect, screenshot file on disk, clipboard roundtrip)."""
import time
from pathlib import Path
from urllib.parse import urlparse

from .core import Action, ROOT, confirm, log, KILL

KNOWN_KINDS = ("open_url", "search", "type", "click_text", "screenshot",
               "wait", "note", "answer", "device", "open_app",
               "close_app", "choose_app", "choose_close", "screen")
MAX_WAIT_SECONDS = 30.0


def _result(action, ok, detail, t0, mode="live", verified=False, **extra):
    r = {"kind": action.kind, "target": action.target, "ok": bool(ok),
         "detail": detail, "mode": mode, "verified": bool(verified),
         "seconds": round(time.time() - t0, 2)}
    r.update(extra)
    log(r)
    return r


def _screenshot_path(action) -> Path:
    if action.target and action.target.lower().endswith(".png"):
        return Path(action.target)
    return ROOT / "logs" / "screenshot.png"


def _verify_screenshot_file(path: Path):
    """(ok, detail): the file must exist and be non-empty."""
    try:
        size = path.stat().st_size
    except OSError:
        return False, f"screenshot failed: {path} was not created"
    if size <= 0:
        return False, f"screenshot failed: {path} is empty (0 bytes)"
    return True, f"screenshot saved: {path} ({size} bytes)"


def _wait_seconds(action):
    try:
        return max(0.0, min(float(action.value or action.target or 1),
                            MAX_WAIT_SECONDS))
    except (TypeError, ValueError):
        return None


def _registrable(host: str) -> str:
    """Last two DNS labels: www.google.com -> google.com (redirect-tolerant
    domain expectation; evilgoogle.com does not match google.com)."""
    labels = (host or "").lower().rstrip(".").split(".")
    return ".".join(labels[-2:]) if len(labels) >= 2 else (host or "").lower()


class BrowserExecutor:
    def __init__(self, headless: bool = True, page=None):
        # Lazy launch: Chrome must not open before the user confirms a
        # yellow action in live mode. The browser starts on first run()
        # that actually needs a page.  ``page`` is injectable for tests.
        self.headless = headless
        self._pw = None
        self.browser = None
        self.page = page
    def _ensure_browser(self):
        if self.page is not None:
            return
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        try:
            # Prefer the system Chrome: no bundled-Chromium download needed
            # (on the LOQ Playwright was installed but its Chromium was not).
            self.browser = self._pw.chromium.launch(headless=self.headless, channel="chrome")
        except Exception:
            self.browser = self._pw.chromium.launch(headless=self.headless)
        self.page = self.browser.new_page()

    # -- verification helpers (best-effort, never raise) --------------------
    def _page_title(self) -> str:
        try:
            return (self.page.title() or "").strip()
        except Exception:
            return ""
    def _page_body_text(self) -> str:
        try:
            text = self.page.evaluate(
                "() => document.body ? document.body.innerText.slice(0, 2000) : ''")
            return (text or "").strip()
        except Exception:
            return ""
    def _focused_value(self):
        """Value of the focused editable element, or None if not readable."""
        try:
            info = self.page.evaluate(
                "() => { const el = document.activeElement;"
                " if (!el) return null;"
                " const editable = el.isContentEditable ||"
                "   ['INPUT','TEXTAREA'].includes(el.tagName);"
                " if (!editable) return null;"
                " return {value: ('value' in el ? el.value : el.innerText) || ''}; }")
        except Exception:
            return None
        if isinstance(info, dict) and isinstance(info.get("value"), str):
            return info["value"]
        return None
    def _snapshot(self) -> dict:
        return {"url": getattr(self.page, "url", "") or "",
                "title": self._page_title(),
                "body": self._page_body_text()[:500]}

    def _verify_navigation(self, action):
        """After goto: final URL must match the expected domain/file and the
        page must show a title or body text (not a blank/error shell)."""
        final_url = getattr(self.page, "url", "") or ""
        title = self._page_title()
        expected = urlparse(action.target)
        final = urlparse(final_url)
        if expected.scheme == "file":
            name = Path(expected.path).name
            if final.scheme != "file" or Path(final.path).name != name:
                return False, (f"navigation unverified: expected local file "
                               f"{name}, landed on {final_url or '(no url)'}")
        elif expected.scheme in ("http", "https"):
            if final.scheme not in ("http", "https") or \
                    _registrable(final.hostname or "") != \
                    _registrable(expected.hostname or ""):
                return False, (f"navigation unverified: expected "
                               f"{expected.hostname}, landed on "
                               f"{final_url or '(no url)'}")
        else:
            return False, f"unsupported URL scheme: {expected.scheme or '(none)'}"
        if not title and not self._page_body_text():
            return False, (f"page loaded at {final_url} but has no title or "
                           f"body text (blank?)")
        return True, f"{title or '(no title)'} | {final_url}"

    def run(self, action: Action) -> dict:
        t0 = time.time()
        if action.kind not in KNOWN_KINDS:
            return _result(action, False,
                           f"unknown kind {action.kind!r}: not executed", t0)
        if action.kind == "note":
            return _result(action, True, "note only, nothing executed", t0,
                           verified=True)
        if action.kind == "wait":
            seconds = _wait_seconds(action)
            if seconds is None:
                return _result(action, False,
                               f"invalid wait value {action.value!r}", t0)
            time.sleep(seconds)
            return _result(action, True, f"waited {seconds:g}s", t0,
                           verified=True)
        try:
            self._ensure_browser()
            if action.kind in ("open_url", "search"):
                self.page.goto(action.target, timeout=30000)
                ok, detail = self._verify_navigation(action)
                return _result(action, ok, detail, t0, verified=ok)
            if action.kind == "type":
                before = self._focused_value()
                self.page.keyboard.type(action.value)
                after = self._focused_value()
                if after is not None:
                    if action.value and action.value in after and \
                            (before is None or len(after) > len(before)
                             or action.value not in before):
                        return _result(
                            action, True,
                            "typed and verified by focused-field readback",
                            t0, verified=True)
                    return _result(
                        action, False,
                        "typed but focused-field readback does not contain "
                        "the text (typing may have gone nowhere)", t0)
                return _result(
                    action, True,
                    "typed (unverified: no focused editable element to "
                    "read back)", t0)
            if action.kind == "click_text":
                label = action.target or action.value
                before = self._snapshot()
                locator = self.page.get_by_text(label).first
                state_before = self._element_state(locator)
                locator.click(timeout=5000)
                try:
                    self.page.wait_for_timeout(300)
                except Exception:
                    pass
                after = self._snapshot()
                state_after = self._element_state(locator)
                if after != before or (state_after is not None
                                        and state_after != state_before):
                    return _result(
                        action, True,
                        f"clicked {label!r}; page changed "
                        f"(url/title/text/element state)", t0, verified=True)
                return _result(
                    action, False,
                    f"clicked {label!r} but no observable change in "
                    f"url/title/text/element state (unverified)", t0)
            if action.kind == "screenshot":
                path = _screenshot_path(action)
                path.parent.mkdir(parents=True, exist_ok=True)
                self.page.screenshot(path=str(path))
                ok, detail = _verify_screenshot_file(path)
                return _result(action, ok, detail, t0, verified=ok)
        except Exception as e:
            return _result(action, False, str(e)[:200], t0)
        return _result(action, False, f"unhandled kind {action.kind!r}", t0)

    @staticmethod
    def _element_state(locator):
        try:
            return locator.evaluate(
                "el => ({checked: !!el.checked,"
                " expanded: el.getAttribute('aria-expanded'),"
                " pressed: el.getAttribute('aria-pressed'),"
                " cls: el.className || '', text: (el.innerText || '').slice(0, 200)})")
        except Exception:
            return None

    def close(self):
        try:
            if self.browser is not None:
                self.browser.close()
        except Exception:
            pass
        try:
            if self._pw is not None:
                self._pw.stop()
        except Exception:
            pass
        self.browser = None
        self._pw = None


class DesktopExecutor:
    """Windows desktop: pyautogui + clipboard paste for Arabic text.
    Import-guarded; dry-run elsewhere.  ``gui``/``clipboard`` injectable
    for tests.  Desktop supports type/screenshot/wait/note only — browser
    kinds (open_url/search/click_text) fail honestly instead of pretending."""
    _SUPPORTED = ("type", "screenshot", "wait", "note")

    def __init__(self, dry_run: bool = True, gui=None, clipboard=None):
        self.dry_run = dry_run
        self.gui = gui
        self.clipboard = clipboard
        self._gui_error = ""
        if not dry_run and self.gui is None:
            try:
                import pyautogui
                self.gui = pyautogui
                self.gui.FAILSAFE = True   # mouse to corner = kill
            except Exception as e:  # no display / not Windows / not installed
                self._gui_error = str(e)[:200]

    def _clipboard_module(self):
        if self.clipboard is not None:
            return self.clipboard
        import pyperclip
        return pyperclip

    def run(self, action: Action) -> dict:
        t0 = time.time()
        if action.kind not in KNOWN_KINDS:
            return _result(action, False,
                           f"unknown kind {action.kind!r}: not executed", t0,
                           mode="dry-run" if self.dry_run else "live")
        if self.dry_run:
            return _result(action, True, "dry-run: not executed", t0,
                           mode="dry-run")
        if action.kind == "note":
            return _result(action, True, "note only, nothing executed", t0,
                           verified=True)
        if action.kind == "wait":
            seconds = _wait_seconds(action)
            if seconds is None:
                return _result(action, False,
                               f"invalid wait value {action.value!r}", t0)
            time.sleep(seconds)
            return _result(action, True, f"waited {seconds:g}s", t0,
                           verified=True)
        if action.kind not in self._SUPPORTED:
            return _result(
                action, False,
                f"desktop executor does not support kind {action.kind!r} "
                f"(use the browser executor): not executed", t0)
        if self.gui is None:
            return _result(
                action, False,
                "desktop control unavailable"
                + (f": {self._gui_error}" if self._gui_error else "")
                + ": not executed", t0)
        try:
            if action.kind == "type":
                clipboard = self._clipboard_module()
                clipboard.copy(action.value)
                verified = False
                try:
                    roundtrip = clipboard.paste()
                except Exception:
                    roundtrip = None  # clipboard read not feasible here
                if roundtrip is not None and roundtrip != action.value:
                    return _result(
                        action, False,
                        "clipboard verification failed: clipboard content "
                        "does not match the text to type; paste not sent",
                        t0)
                verified = roundtrip == action.value
                self.gui.hotkey("ctrl", "v")
                detail = ("typed via clipboard paste (clipboard roundtrip "
                          "verified; target field unverified)" if verified
                          else "typed via clipboard paste (unverified: "
                               "clipboard readback unavailable)")
                return _result(action, True, detail, t0, verified=verified)
            if action.kind == "screenshot":
                path = _screenshot_path(action)
                path.parent.mkdir(parents=True, exist_ok=True)
                self.gui.screenshot(str(path))
                ok, detail = _verify_screenshot_file(path)
                return _result(action, ok, detail, t0, verified=ok)
        except Exception as e:
            return _result(action, False, str(e)[:200], t0)
        return _result(action, False, f"unhandled kind {action.kind!r}", t0)


def _skipped(action, reason: str) -> dict:
    r = {"kind": action.kind, "target": action.target, "ok": False,
         "skipped": True, "detail": f"skipped: {reason}",
         "mode": "live", "verified": False, "seconds": 0}
    log(r)
    return r


def run_plan(plan, executor, auto_yes: bool = False, input_fn=input, mode: str = "live") -> list:
    """mode: guide=describe only, dry-run=plan only (default in CLI),
    live=confirm+execute.

    Live mode stops the WHOLE plan on cancel, failure, red block, or the
    kill switch: remaining actions are marked skipped, never executed
    after a stop.  Green actions execute without confirmation but are
    announced (GREEN ...) in the console and the log."""
    results = []
    actions = list(plan.actions)
    for index, a in enumerate(actions):
        if mode in ("guide", "dry-run"):
            detail = ("guide only, nothing executed" if mode == "guide"
                      else "dry-run: this is what would run, nothing actually executed")
            if a.risk == "red":
                detail += " (RED: manual only, would be blocked live)"
            r = {"kind": a.kind, "target": a.target, "ok": True, "mode": mode,
                 "detail": detail, "verified": False, "seconds": 0}
            log(r); results.append(r); continue

        def stop(reason: str, first: dict):
            results.append(first)
            for rest in actions[index + 1:]:
                results.append(_skipped(rest, reason))
            return results

        if KILL.exists():
            print("STOP: kill switch (STOP file) - plan halted.")
            return stop("plan stopped: kill switch",
                        {"kind": a.kind, "target": a.target, "ok": False,
                         "detail": "kill switch: plan halted, not executed",
                         "mode": "live", "verified": False, "seconds": 0})
        if a.risk == "green":
            print(f"GREEN {a.kind} -> {a.target} (executing, no confirmation needed)")
            log({"event": "green_execute", "kind": a.kind, "target": a.target})
        if not confirm(a, auto_yes=auto_yes, input_fn=input_fn):
            if a.risk == "red":
                detail = "RED blocked (manual only, never executed)"
                reason = "plan stopped: red action blocked (manual only)"
            elif KILL.exists():
                detail = "kill switch: plan halted, not executed"
                reason = "plan stopped: kill switch"
            else:
                detail = "cancelled: no explicit yes/tamam confirmation"
                reason = "plan stopped: cancelled by user"
            r = {"kind": a.kind, "target": a.target, "ok": False,
                 "detail": detail, "mode": "live", "verified": False,
                 "seconds": 0}
            log(r)
            return stop(reason, r)
        if a.kind == "answer":
            # Direct spoken answer: no browser, no executor.  The wake
            # service speaks it; in CLI live mode we speak if TTS is
            # available and always record the answer text in the result.
            spoken = False
            try:
                from . import tts
                spoken = bool(tts.speak(a.value))
            except Exception:
                spoken = False
            r = {"kind": a.kind, "target": a.target, "ok": True,
                 "detail": a.value, "mode": "live", "verified": True,
                 "spoken": spoken, "seconds": 0}
            log({"kind": a.kind, "target": a.target, "ok": True,
                 "spoken": spoken})
            results.append(r)
            continue
        if a.kind in ("device", "open_app", "close_app",
                      "choose_app", "choose_close", "screen"):
            # Device/app actions run through their own modules (the wake
            # service adds spoken choices/force-confirm on top).
            import json as _json
            if a.kind == "device":
                from .device_control import execute_device
                res = execute_device(_json.loads(a.value or "{}"))
                r = {"kind": a.kind, "target": a.target,
                     "ok": bool(res.get("ok")),
                     "detail": res.get("spoken_ar", ""), "mode": "live",
                     "verified": bool(res.get("ok")), "seconds": 0}
            elif a.kind == "screen":
                from .screen_control import execute_screen
                res = execute_screen(_json.loads(a.value or "{}"))
                r = {"kind": a.kind, "target": a.target,
                     "ok": bool(res.get("ok")),
                     "detail": res.get("spoken_ar", ""), "mode": "live",
                     "verified": bool(res.get("verified", res.get("ok"))),
                     "seconds": 0}
            elif a.kind in ("choose_app", "choose_close"):
                names = [e.get("name", "")
                         for e in _json.loads(a.value or "[]")]
                r = {"kind": a.kind, "target": a.target, "ok": False,
                     "detail": "ambiguous, choices: " + " | ".join(names),
                     "mode": "live", "verified": False, "seconds": 0}
            else:
                from .apps import (AppEntry, close_app_graceful,
                                   launch_app)
                entry = AppEntry(name=a.value, launch=a.target)
                res = (launch_app(entry) if a.kind == "open_app"
                       else close_app_graceful(entry))
                r = {"kind": a.kind, "target": a.target,
                     "ok": bool(res.get("ok")),
                     "detail": res.get("detail", ""), "mode": "live",
                     "verified": bool(res.get("ok")), "seconds": 0}
            log(r); results.append(r); continue
        try:
            r = executor.run(a)
        except Exception as e:
            r = {"kind": a.kind, "target": a.target, "ok": False,
                 "detail": f"executor error: {str(e)[:200]}",
                 "mode": "live", "verified": False, "seconds": 0}
            log(r)
        results.append(r)
        if not r.get("ok"):
            for rest in actions[index + 1:]:
                results.append(_skipped(
                    rest, f"plan stopped after failed {a.kind}"))
            break
    return results

# --- Shell browser: Ahmed's real default Chrome profile -------------------
# Live defect 2026-12-17: ephemeral Playwright profile triggered Google
# /sorry unusual-traffic, then the window auto-closed and the search never
# completed.  Real searches now open via the OS shell in the default
# browser/profile and STAY OPEN.  We never bypass a captcha/block page:
# if a block is detected we report it honestly and the caller offers a
# fallback search engine.
BLOCK_MARKERS = ("sorry", "unusual traffic", "captcha", "are you a robot",
                 "verify you are human", "نشاط غير معتاد")

def _window_titles():
    """Visible top-level window titles on Windows (best-effort)."""
    import sys
    if sys.platform != "win32":
        return []
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        titles = []
        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _cb(hwnd, _lp):
            if user32.IsWindowVisible(hwnd):
                n = user32.GetWindowTextLengthW(hwnd)
                if n:
                    buf = ctypes.create_unicode_buffer(n + 1)
                    user32.GetWindowTextW(hwnd, buf, n + 1)
                    if buf.value:
                        titles.append(buf.value)
            return True
        user32.EnumWindows(_cb, 0)
        return titles
    except Exception:
        return []

class ShellBrowserExecutor:
    """Open URL/search in the user's real default browser; window stays.

    Verification is honest but limited: after opening we look at window
    titles.  A block page (/sorry, captcha, unusual traffic) => ok=False,
    blocked=True.  A title containing the search query => verified.
    Otherwise ok=True, verified=False (opened, could not confirm content).
    close() is a no-op: the user's browser is never auto-closed.
    """
    def __init__(self, opener=None, titles_fn=None, wait_seconds=3.5,
                 sleep_fn=time.sleep):
        self._opener = opener
        self._titles_fn = titles_fn or _window_titles
        self.wait_seconds = wait_seconds
        self._sleep = sleep_fn
        self.browser = None
        self.page = None
    def _open(self, url):
        if self._opener is not None:
            return self._opener(url)
        import os, sys, webbrowser
        if sys.platform == "win32" and hasattr(os, "startfile"):
            os.startfile(url)  # default browser, real profile
            return True
        return webbrowser.open(url)
    def run(self, action):
        t0 = time.time()
        if action.kind not in ("open_url", "search"):
            return _result(action, False,
                           f"shell browser cannot do kind {action.kind}", t0)
        url = action.target or ""
        if not url.lower().startswith(("http://", "https://")):
            return _result(action, False, f"refusing non-http URL: {url}", t0)
        try:
            opened = self._open(url)
        except Exception as e:
            return _result(action, False, f"could not open browser: {e}", t0)
        if opened is False:
            return _result(action, False, "browser open returned False", t0)
        if self.wait_seconds:
            self._sleep(self.wait_seconds)
        titles = []
        try:
            titles = self._titles_fn() or []
        except Exception:
            titles = []
        joined = " | ".join(titles).lower()
        if any(m in joined for m in BLOCK_MARKERS):
            return _result(
                action, False,
                "search engine blocked the request (block/captcha page); "
                "window left open, no bypass attempted", t0,
                blocked=True, window_titles=titles[:10])
        query = (action.value or "").strip().lower()
        verified = bool(query and query in joined)
        return _result(
            action, True,
            "opened in default browser (real profile), window stays open"
            + ("; results title verified" if verified
               else "; content not verifiable from window titles"),
            t0, verified=verified, window_titles=titles[:10])
    def close(self):
        pass  # never auto-close the user's browser
