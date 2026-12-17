"""Executors: Playwright (browser) and desktop stub (Windows pyautogui/UIA).
التنفيذ: متصفح حقيقي، وسطح مكتب للاب."""
import time
from .core import Action, confirm, log, KILL

class BrowserExecutor:
    def __init__(self, headless: bool = True):
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        try:
            # Prefer the system Chrome: no bundled-Chromium download needed
            # (on the LOQ Playwright was installed but its Chromium was not).
            self.browser = self._pw.chromium.launch(headless=headless, channel="chrome")
        except Exception:
            self.browser = self._pw.chromium.launch(headless=headless)
        self.page = self.browser.new_page()
    def run(self, action: Action) -> dict:
        t0 = time.time(); ok, detail = True, ""
        try:
            if action.kind in ("open_url", "search"):
                self.page.goto(action.target, timeout=30000)
                detail = self.page.title()
            elif action.kind == "type":
                self.page.keyboard.type(action.value)
            elif action.kind == "click_text":
                self.page.get_by_text(action.target).first.click(timeout=5000)
            elif action.kind == "screenshot":
                self.page.screenshot(path="logs/screenshot.png"); detail = "logs/screenshot.png"
            elif action.kind == "note":
                detail = "note only, nothing executed"
            else:
                ok, detail = False, f"unknown kind {action.kind}"
        except Exception as e:
            ok, detail = False, str(e)[:200]
        r = {"kind": action.kind, "target": action.target, "ok": ok,
             "detail": detail, "seconds": round(time.time() - t0, 2)}
        log(r); return r
    def close(self):
        self.browser.close(); self._pw.stop()

class DesktopExecutor:
    """Windows desktop: pyautogui + pywinauto UIA. Import-guarded; dry-run elsewhere."""
    def __init__(self, dry_run: bool = True):
        self.dry_run = dry_run
        self.gui = None
        if not dry_run:
            import pyautogui; self.gui = pyautogui
            self.gui.FAILSAFE = True   # mouse to corner = kill
    def run(self, action: Action) -> dict:
        if self.dry_run or self.gui is None:
            r = {"kind": action.kind, "target": action.target, "ok": True,
                 "detail": "dry-run (desktop control not enabled)", "seconds": 0}
            log(r); return r
        # Real desktop actions for Windows; Arabic via clipboard paste.
        import pyperclip
        if action.kind == "type":
            pyperclip.copy(action.value); self.gui.hotkey("ctrl", "v")
        elif action.kind == "screenshot":
            self.gui.screenshot("logs/screenshot.png")
        r = {"kind": action.kind, "ok": True, "detail": "desktop", "seconds": 0}
        log(r); return r

def run_plan(plan, executor, auto_yes: bool = False, input_fn=input, mode: str = "live") -> list:
    """mode: guide=describe only, dry-run=plan only (default in CLI), live=confirm+execute."""
    results = []
    for a in plan.actions:
        if mode in ("guide", "dry-run"):
            r = {"kind": a.kind, "target": a.target, "ok": True, "mode": mode,
                 "detail": ("guide only, nothing executed" if mode == "guide"
                            else "dry-run: this is what would run, nothing actually executed"),
                 "seconds": 0}
            log(r); results.append(r); continue
        if KILL.exists():
            results.append({"kind": a.kind, "ok": False, "detail": "kill switch"}); break
        if not confirm(a, auto_yes=auto_yes, input_fn=input_fn):
            results.append({"kind": a.kind, "ok": False, "detail": "رفض المستخدم"}); continue
        results.append(executor.run(a))
    return results
