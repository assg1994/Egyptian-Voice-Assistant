"""P0 safety tests: no false success, plan stopping, strict LLM validation,
context-aware risk, recipe traversal, overlay confirming/error/paused.

Plain python, no pytest:  python tests/test_p0_safety.py
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from voice_assistant import core, executor
from voice_assistant.core import (
    Action, Plan, classify, classify_action, confirm, load_recipe,
    plan_llm, plan_rules, validate_plan_actions,
)
from voice_assistant.executor import BrowserExecutor, DesktopExecutor, run_plan
from voice_assistant import overlay
from voice_assistant.overlay import (
    ERROR_VISIBLE_SECONDS, MOTION, PALETTES, STALE_STATE_SECONDS, STATES,
    _StateWatcher, cloud_positions, normalize_state, pulse_alpha,
    render_preview_frame,
)

# Keep test runs out of the real actions.jsonl.
executor.log = lambda event: None


# --------------------------------------------------------------------------
# Fakes
# --------------------------------------------------------------------------
class FakeExecutor:
    def __init__(self, outcomes=None):
        self.calls = []
        self.outcomes = outcomes or {}

    def run(self, action):
        self.calls.append(action.kind)
        outcome = self.outcomes.get(action.kind, True)
        if isinstance(outcome, Exception):
            raise outcome
        return {"kind": action.kind, "target": action.target,
                "ok": bool(outcome), "detail": "fake", "seconds": 0}


class FakeKeyboard:
    def __init__(self, page):
        self.page = page

    def type(self, text):
        if self.page.editable and not self.page.swallow_typing:
            self.page.field += text


class FakeLocator:
    def __init__(self, page, label):
        self.page, self.label = page, label

    @property
    def first(self):
        return self

    def click(self, timeout=None):
        self.page.clicked.append(self.label)
        if self.page.click_effect:
            self.page.click_effect(self.page)

    def evaluate(self, script):
        return dict(self.page.element_state)


class FakePage:
    def __init__(self, url="about:blank", title="Example", body="hello body",
                 redirect=None, editable=True, swallow_typing=False,
                 click_effect=None, write_screenshot=True):
        self.url, self._title, self.body = url, title, body
        self.redirect = redirect
        self.editable, self.swallow_typing = editable, swallow_typing
        self.click_effect = click_effect
        self.write_screenshot = write_screenshot
        self.field = ""
        self.clicked = []
        self.element_state = {"checked": False, "expanded": None,
                              "pressed": None, "cls": "", "text": "btn"}
        self.keyboard = FakeKeyboard(self)

    def goto(self, url, timeout=None):
        self.url = self.redirect or url

    def title(self):
        return self._title

    def evaluate(self, script):
        if "activeElement" in script:
            return {"value": self.field} if self.editable else None
        if "innerText" in script:
            return self.body
        return None

    def get_by_text(self, label):
        return FakeLocator(self, label)

    def screenshot(self, path):
        if self.write_screenshot:
            Path(path).write_bytes(b"\x89PNG fake screenshot bytes")

    def wait_for_timeout(self, ms):
        pass


class FakeGui:
    def __init__(self, write_screenshot=True):
        self.hotkeys = []
        self.write_screenshot = write_screenshot

    def hotkey(self, *keys):
        self.hotkeys.append(keys)

    def screenshot(self, path):
        if self.write_screenshot:
            Path(path).write_bytes(b"\x89PNG fake desktop screenshot")


class FakeClipboard:
    def __init__(self, paste_override=None, paste_raises=False):
        self.content = ""
        self.paste_override = paste_override
        self.paste_raises = paste_raises

    def copy(self, text):
        self.content = text

    def paste(self):
        if self.paste_raises:
            raise RuntimeError("clipboard read unavailable")
        return self.content if self.paste_override is None else self.paste_override


# --------------------------------------------------------------------------
# 1. DesktopExecutor: no false success
# --------------------------------------------------------------------------
def test_desktop_unknown_and_dry_run():
    dry = DesktopExecutor(dry_run=True)
    r = dry.run(Action("open_url", "https://example.com", risk="yellow"))
    assert r["ok"] and r["detail"] == "dry-run: not executed", r
    assert r["mode"] == "dry-run", r
    r = dry.run(Action("frobnicate", risk="yellow"))
    assert not r["ok"] and "unknown kind" in r["detail"], r

    gui, clip = FakeGui(), FakeClipboard()
    real = DesktopExecutor(dry_run=False, gui=gui, clipboard=clip)
    r = real.run(Action("frobnicate", risk="yellow"))
    assert not r["ok"] and "unknown kind" in r["detail"], r
    # Browser kinds on the desktop executor fail honestly, never pretend.
    for kind in ("open_url", "search", "click_text"):
        r = real.run(Action(kind, "https://example.com", risk="yellow"))
        assert not r["ok"] and "does not support" in r["detail"], (kind, r)
    assert gui.hotkeys == []


def test_desktop_type_clipboard_verification():
    gui, clip = FakeGui(), FakeClipboard()
    ex = DesktopExecutor(dry_run=False, gui=gui, clipboard=clip)
    r = ex.run(Action("type", "", "مرحبا", risk="yellow"))
    assert r["ok"] and r["verified"] and "roundtrip verified" in r["detail"], r
    assert gui.hotkeys == [("ctrl", "v")]

    # Clipboard holds something else: paste must NOT be sent.
    gui2 = FakeGui()
    ex2 = DesktopExecutor(dry_run=False, gui=gui2,
                          clipboard=FakeClipboard(paste_override="other"))
    r = ex2.run(Action("type", "", "مرحبا", risk="yellow"))
    assert not r["ok"] and "clipboard verification failed" in r["detail"], r
    assert gui2.hotkeys == []

    # Clipboard readback unavailable: paste, but say unverified.
    ex3 = DesktopExecutor(dry_run=False, gui=FakeGui(),
                          clipboard=FakeClipboard(paste_raises=True))
    r = ex3.run(Action("type", "", "hello", risk="yellow"))
    assert r["ok"] and not r["verified"] and "unverified" in r["detail"], r


def test_desktop_screenshot_and_unavailable():
    with tempfile.TemporaryDirectory() as tmp:
        target = str(Path(tmp) / "shot.png")
        ex = DesktopExecutor(dry_run=False, gui=FakeGui(),
                             clipboard=FakeClipboard())
        r = ex.run(Action("screenshot", target, risk="green"))
        assert r["ok"] and r["verified"] and Path(target).stat().st_size > 0, r

        ex = DesktopExecutor(dry_run=False, gui=FakeGui(write_screenshot=False),
                             clipboard=FakeClipboard())
        r = ex.run(Action("screenshot", str(Path(tmp) / "missing.png"),
                          risk="green"))
        assert not r["ok"] and "not created" in r["detail"], r

    ex = DesktopExecutor(dry_run=True)
    ex.dry_run, ex.gui, ex._gui_error = False, None, "no display (test)"
    r = ex.run(Action("type", "", "hello", risk="yellow"))
    assert not r["ok"] and "unavailable" in r["detail"], r
    # note/wait never need the GUI.
    assert ex.run(Action("note", "", "hi", risk="green"))["ok"]
    assert ex.run(Action("wait", "", "0", risk="green"))["ok"]
    assert not ex.run(Action("wait", "", "banana", risk="green"))["ok"]


# --------------------------------------------------------------------------
# 1b. BrowserExecutor verification (fake page; playwright may be absent)
# --------------------------------------------------------------------------
def test_browser_unknown_kind_never_launches():
    ex = BrowserExecutor(headless=True)
    r = ex.run(Action("frobnicate", risk="yellow"))
    assert not r["ok"] and "unknown kind" in r["detail"], r
    assert ex.browser is None and ex.page is None
    assert ex.run(Action("note", "", "hi", risk="green"))["ok"]
    assert ex.page is None  # note/wait do not launch a browser
    ex.close()


def test_browser_navigation_verification():
    page = FakePage(title="Example Domain", body="Example Domain body")
    ex = BrowserExecutor(page=page)
    r = ex.run(Action("open_url", "https://example.com/", risk="yellow"))
    assert r["ok"] and r["verified"] and "Example Domain" in r["detail"], r

    # Redirect to a different domain = unverified failure, not success.
    page = FakePage(redirect="https://evil.example.net/phish")
    r = BrowserExecutor(page=page).run(
        Action("open_url", "https://example.com/", risk="yellow"))
    assert not r["ok"] and "navigation unverified" in r["detail"], r

    # Subdomain redirect within the same registrable domain is fine.
    page = FakePage(redirect="https://www.google.com/search?q=x",
                    title="x - Google Search", body="results")
    r = BrowserExecutor(page=page).run(
        Action("search", "https://www.google.com/search?q=x", "x",
               risk="yellow"))
    assert r["ok"] and r["verified"], r

    # Blank page (no title, no body) is a failure.
    page = FakePage(title="", body="")
    r = BrowserExecutor(page=page).run(
        Action("open_url", "https://example.com/", risk="yellow"))
    assert not r["ok"] and "no title or body" in r["detail"], r


def test_browser_type_and_click_verification():
    page = FakePage()
    r = BrowserExecutor(page=page).run(Action("type", "", "hello", risk="yellow"))
    assert r["ok"] and r["verified"] and page.field == "hello", r

    page = FakePage(editable=False)  # nowhere to read back from
    r = BrowserExecutor(page=page).run(Action("type", "", "hello", risk="yellow"))
    assert r["ok"] and not r["verified"] and "unverified" in r["detail"], r

    page = FakePage(swallow_typing=True)  # typing goes nowhere
    r = BrowserExecutor(page=page).run(Action("type", "", "hello", risk="yellow"))
    assert not r["ok"] and "readback" in r["detail"], r

    def navigate(p):
        p.url, p._title, p.body = "https://example.com/next", "Next", "next body"
    page = FakePage(url="https://example.com/", click_effect=navigate)
    r = BrowserExecutor(page=page).run(
        Action("click_text", "Next page", risk="yellow"))
    assert r["ok"] and r["verified"] and page.clicked == ["Next page"], r

    page = FakePage(url="https://example.com/")  # click changes nothing
    r = BrowserExecutor(page=page).run(
        Action("click_text", "Dead button", risk="yellow"))
    assert not r["ok"] and "no observable change" in r["detail"], r

    def toggle(p):
        p.element_state = {**p.element_state, "checked": True}
    page = FakePage(url="https://example.com/", click_effect=toggle)
    r = BrowserExecutor(page=page).run(
        Action("click_text", "Agree", risk="yellow"))
    assert r["ok"] and r["verified"], r


def test_browser_screenshot_verification():
    with tempfile.TemporaryDirectory() as tmp:
        target = str(Path(tmp) / "browser.png")
        r = BrowserExecutor(page=FakePage()).run(
            Action("screenshot", target, risk="green"))
        assert r["ok"] and r["verified"] and Path(target).stat().st_size > 0, r
        r = BrowserExecutor(page=FakePage(write_screenshot=False)).run(
            Action("screenshot", str(Path(tmp) / "nope.png"), risk="green"))
        assert not r["ok"] and "not created" in r["detail"], r


# --------------------------------------------------------------------------
# 2. run_plan stopping + green announcement + confirm gate
# --------------------------------------------------------------------------
def _plan(*actions):
    return Plan("test", list(actions))


def test_run_plan_stops_on_cancel():
    ex = FakeExecutor()
    plan = _plan(Action("search", "https://example.com", risk="yellow"),
                 Action("screenshot", risk="green"),
                 Action("note", "", "later", risk="green"))
    results = run_plan(plan, ex, input_fn=lambda _: "لأ")
    assert ex.calls == [], ex.calls  # nothing executed at all
    assert len(results) == 3
    assert not results[0]["ok"] and "cancelled" in results[0]["detail"]
    assert all(r.get("skipped") for r in results[1:]), results


def test_run_plan_stops_on_failure_and_exception():
    ex = FakeExecutor({"search": False})
    plan = _plan(Action("search", "https://example.com", risk="yellow"),
                 Action("screenshot", risk="green"))
    results = run_plan(plan, ex, auto_yes=True)
    assert ex.calls == ["search"]
    assert not results[0]["ok"] and results[1].get("skipped"), results

    ex = FakeExecutor({"search": RuntimeError("boom")})
    results = run_plan(plan, ex, auto_yes=True)
    assert ex.calls == ["search"]
    assert not results[0]["ok"] and "boom" in results[0]["detail"]
    assert results[1].get("skipped"), results


def test_run_plan_stops_on_kill_switch():
    with tempfile.TemporaryDirectory() as tmp:
        stop = Path(tmp) / "STOP"
        stop.write_text("halt", encoding="utf-8")
        old = executor.KILL
        executor.KILL = stop
        try:
            ex = FakeExecutor()
            plan = _plan(Action("screenshot", risk="green"),
                         Action("note", "", "later", risk="green"))
            with contextlib.redirect_stdout(io.StringIO()):
                results = run_plan(plan, ex, auto_yes=True)
        finally:
            executor.KILL = old
    assert ex.calls == []
    assert "kill switch" in results[0]["detail"]
    assert results[1].get("skipped"), results


def test_run_plan_green_announcement_and_red_never():
    ex = FakeExecutor()
    plan = _plan(Action("screenshot", risk="green"),
                 Action("note", "", "hi", risk="green"))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        results = run_plan(plan, ex)
    assert ex.calls == ["screenshot", "note"]
    assert all(r["ok"] for r in results)
    assert "GREEN screenshot" in out.getvalue(), out.getvalue()

    # Red never executes, even with auto_yes, and stops the plan.
    ex = FakeExecutor()
    plan = _plan(Action("click_text", "Send", risk="red"),
                 Action("screenshot", risk="green"))
    with contextlib.redirect_stdout(io.StringIO()):
        results = run_plan(plan, ex, auto_yes=True,
                           input_fn=lambda _: "تمام")
    assert ex.calls == []
    assert "RED blocked" in results[0]["detail"]
    assert results[1].get("skipped"), results


def test_confirm_yellow_explicit_yes_only():
    yellow = Action("search", "https://example.com", risk="yellow")
    for yes in ("yes", "tamam", "تمام", "ايوه", "أيوه", " تمام. "):
        with contextlib.redirect_stdout(io.StringIO()):
            assert confirm(yellow, input_fn=lambda _, y=yes: y) is True, yes
    for no in ("y", "لأ", "", "ok", "تمام نفذ"):
        with contextlib.redirect_stdout(io.StringIO()):
            assert confirm(yellow, input_fn=lambda _, n=no: n) is False, no
    red = Action("note", "", "x", risk="red")
    with contextlib.redirect_stdout(io.StringIO()):
        assert confirm(red, auto_yes=True, input_fn=lambda _: "تمام") is False


def test_run_plan_dry_run_describes_red_without_executing():
    ex = FakeExecutor()
    plan = _plan(Action("click_text", "Send", risk="red"))
    results = run_plan(plan, ex, mode="dry-run")
    assert ex.calls == []
    assert results[0]["mode"] == "dry-run"
    assert "RED" in results[0]["detail"] and "nothing actually executed" \
        in results[0]["detail"], results


# --------------------------------------------------------------------------
# 3+4. Risk classification, per-action risk, LLM validation
# --------------------------------------------------------------------------
def test_classify_context_cases():
    red = ["ابعت الإيميل", "احذف الملف", "امسح الشاشة", "ادفع الفاتورة",
           "اشتري عربية", "حوّل فلوس لاحمد", "انشر البوست", "اكتب الباسورد",
           "كود التحقق 1234", "send the email", "delete the file", "pay now",
           "دور على سعر الدولار وابعت النتيجة لاحمد", "ممكن تبعت الايميل",
           "عايزك تحذف الملف", "please send the file", "ابعت سعر الدولار لاحمد",
           "تحويل فلوس", "حذف الملف", "buy a car", "transfer the money",
           "publish the post", "اكتب كلمة السر هنا"]
    yellow = ["ابحث عن طريقة حذف حساب", "دور على طريقة حذف حساب فيسبوك",
              "سعر الشراء كام", "كم سعر الشراء؟", "الشراء بكام",
              "ازاي ابعت ايميل", "ازاي احذف ملف", "how to send an email",
              "how to delete an account", "search how to publish a post",
              "افتح يوتيوب", "ابحث عن طريقة تغيير كلمة السر",
              "what is the price of buying a car", "سعر تحويل الدولار"]
    for text in red:
        assert classify(text) == "red", text
    for text in yellow:
        assert classify(text) == "yellow", text
    assert classify("خد سكرين شوت") == "green"
    assert classify("نضف الشاشة") == "green"
    # Search-about-deletion plans as a yellow search, not a red note.
    action = plan_rules("ابحث عن طريقة حذف حساب").actions[0]
    assert action.kind == "search" and action.risk == "yellow", action
    action = plan_rules("خد سكرين وابعتها").actions[0]
    assert action.kind == "screenshot" and action.risk == "red", action


def test_classify_action_per_action():
    cases = {
        ("click_text", "Send", ""): "red",
        ("click_text", "حذف", ""): "red",
        ("click_text", "ادفع دلوقتي", ""): "red",
        ("click_text", "بحث", ""): "yellow",
        ("type", "", "hello"): "yellow",
        ("type", "", "الباسورد 123"): "red",
        ("type", "", "otp 445566"): "red",
        ("search", "", "طريقة حذف حساب"): "yellow",
        ("search", "", "احذف حسابي"): "red",
        ("open_url", "javascript:alert(1)", ""): "red",
        ("open_url", "file:///etc/passwd", ""): "red",
        ("open_url", "https://example.com", ""): "yellow",
        ("screenshot", "", ""): "green",
        ("wait", "", "2"): "green",
        ("note", "", "ابعت الايميل"): "red",
        ("note", "", "ملحوظة عادية"): "green",
        ("frobnicate", "", ""): "yellow",   # unknown defaults yellow
        ("frobnicate", "", "delete everything"): "red",
    }
    for args, expected in cases.items():
        assert classify_action(*args) == expected, args


def test_validate_plan_actions_accepts_and_classifies():
    acts = validate_plan_actions({"actions": [
        {"kind": "search", "target": "", "value": "طريقة حذف حساب"},
        {"kind": "open_url", "target": "https://example.com/page", "value": ""},
        {"kind": "screenshot", "target": "", "value": ""},
        {"kind": "wait", "target": "", "value": "2"},
        {"kind": "note", "target": "", "value": "خلصنا"},
    ]}, "دور على طريقة حذف حساب")
    assert acts is not None and len(acts) == 5
    assert acts[0].target.startswith("https://www.google.com/search?q=")
    assert [a.risk for a in acts] == ["yellow", "yellow", "green",
                                      "green", "green"], acts
    # Any red action makes the plan contain red (manual), per-action.
    acts = validate_plan_actions({"actions": [
        {"kind": "open_url", "target": "https://mail.example.com", "value": ""},
        {"kind": "click_text", "target": "Send", "value": ""},
    ]}, "افتح الايميل")
    assert acts is not None and acts[1].risk == "red", acts
    assert acts[0].risk == "yellow", acts  # not blanket-tainted
    # Search with a valid target keeps it; query recovered from target.
    acts = validate_plan_actions({"actions": [
        {"kind": "search",
         "target": "https://www.google.com/search?q=dollar", "value": ""}]})
    assert acts[0].value == "dollar", acts


def test_validate_plan_actions_rejects():
    bad = [
        None, {}, {"actions": []}, {"actions": "nope"},
        {"actions": [{"kind": "run_shell", "target": "rm -rf", "value": ""}]},
        {"actions": [{"kind": "open_url", "target": "javascript:alert(1)"}]},
        {"actions": [{"kind": "open_url", "target": "file:///etc/passwd"}]},
        {"actions": [{"kind": "open_url", "target": "data:text/html,hi"}]},
        {"actions": [{"kind": "open_url", "target": "not a url"}]},
        {"actions": [{"kind": "open_url",
                      "target": "https://user:pass@example.com/"}]},
        {"actions": [{"kind": "search", "target": "javascript:alert(1)",
                      "value": "x"}]},
        {"actions": [{"kind": "search", "target": "", "value": ""}]},
        {"actions": [{"kind": "type", "target": "", "value": ""}]},
        {"actions": [{"kind": "type", "target": "", "value": "x" * 501}]},
        {"actions": [{"kind": "click_text", "target": "x" * 121, "value": ""}]},
        {"actions": [{"kind": "wait", "target": "", "value": "9999"}]},
        {"actions": [{"kind": "wait", "target": "", "value": "soon"}]},
        {"actions": [{"kind": "note", "target": "", "value": ""}]},
        {"actions": [{"kind": "open_url", "target": 42, "value": ""}]},
        {"actions": [{"kind": "note", "value": "x"}] * 9},  # > 8 steps
    ]
    for data in bad:
        assert validate_plan_actions(data, "cmd") is None, data


class _FakeResponse:
    def __init__(self, payload):
        self._payload = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._payload


def test_plan_llm_gemini_key_in_header_not_url():
    captured = {}

    def fake_urlopen(req, timeout=None):
        captured["url"] = req.full_url
        captured["headers"] = dict(req.headers)
        plan = {"actions": [{"kind": "search", "target": "",
                             "value": "سعر الدولار"}]}
        return _FakeResponse({"candidates": [{"content": {"parts": [
            {"text": json.dumps(plan, ensure_ascii=False)}]}}]})

    old_urlopen = urllib.request.urlopen
    old_key = os.environ.get("GEMINI_API_KEY")
    urllib.request.urlopen = fake_urlopen
    os.environ["GEMINI_API_KEY"] = "test-key-not-real"
    try:
        plan = plan_llm("دور على سعر الدولار",
                        {"planner": "gemini", "gemini_model": "gemini-2.5-flash"})
    finally:
        urllib.request.urlopen = old_urlopen
        if old_key is None:
            os.environ.pop("GEMINI_API_KEY", None)
        else:
            os.environ["GEMINI_API_KEY"] = old_key
    assert plan is not None and plan.actions[0].kind == "search", plan
    assert "test-key-not-real" not in captured["url"], captured
    assert "key=" not in captured["url"], captured
    header_values = {k.lower(): v for k, v in captured["headers"].items()}
    assert header_values.get("x-goog-api-key") == "test-key-not-real", captured


def test_plan_llm_ollama_missing_keys_and_invalid_plan():
    captured = {}

    def fake_urlopen(req, timeout=None):
        captured["url"] = req.full_url
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _FakeResponse({"response": json.dumps(
            {"actions": [{"kind": "note", "target": "", "value": "تمام"}]})})

    old_urlopen = urllib.request.urlopen
    urllib.request.urlopen = fake_urlopen
    try:
        plan = plan_llm("قول تمام", {"planner": "ollama"})  # no url/model keys
        assert plan is not None and plan.actions[0].kind == "note", plan
        assert captured["url"].endswith("/api/generate"), captured
        assert captured["body"]["model"], captured  # a default was used

        def bad_urlopen(req, timeout=None):
            return _FakeResponse({"response": json.dumps(
                {"actions": [{"kind": "run_shell", "target": "x"}]})})
        urllib.request.urlopen = bad_urlopen
        assert plan_llm("x", {"planner": "ollama"}) is None
    finally:
        urllib.request.urlopen = old_urlopen
    assert plan_llm("x", {}) is None
    assert plan_llm("x", None) is None


# --------------------------------------------------------------------------
# 5. Recipe name sanitization
# --------------------------------------------------------------------------
def test_load_recipe_rejects_traversal():
    for name in ("../config", "..", "a/b", "a\\b", "/etc/passwd", "",
                 ".hidden", "C:\\windows\\x", "demo/../config", "a\x00b"):
        try:
            load_recipe(name)
        except ValueError:
            continue
        raise AssertionError(f"traversal name accepted: {name!r}")
    # The bundled demo recipe still loads, file target resolved, yellow.
    demo = load_recipe("demo")
    assert demo.actions[0].target.startswith("file://"), demo.actions
    assert demo.actions[0].risk == "yellow", demo.actions


def test_load_recipe_risk_cannot_be_lowered_by_file():
    with tempfile.TemporaryDirectory() as tmp:
        recipes = Path(tmp)
        (recipes / "sneaky.json").write_text(json.dumps({
            "command": "ابعت", "source": "rules",
            "actions": [{"kind": "click_text", "target": "Send",
                         "value": "", "risk": "green"}],
        }, ensure_ascii=False), encoding="utf-8")
        old = core.RECIPES
        core.RECIPES = recipes
        try:
            plan = load_recipe("sneaky")
        finally:
            core.RECIPES = old
    assert plan.actions[0].risk == "red", plan.actions


# --------------------------------------------------------------------------
# 6. Overlay confirming/error/paused + settings
# --------------------------------------------------------------------------
def test_overlay_new_states_palettes_motion():
    for state in ("confirming", "error", "paused"):
        assert state in STATES
        assert normalize_state(state) == state
        assert state in PALETTES and state in MOTION
    assert normalize_state("CONFIRMING") == "confirming"
    assert normalize_state("confirm") == "confirming"
    assert normalize_state("nonsense") == "listening"
    # Confirming = amber/gold (R>G>B); error = red-dominant; paused = dim.
    r, g, b = PALETTES["confirming"][0]
    assert r > g > b, PALETTES["confirming"]
    r, g, b = PALETTES["error"][0]
    assert r > g and r > b, PALETTES["error"]
    assert max(max(c) for c in PALETTES["paused"]) * MOTION["paused"][2] < 90  # effective dim
    # Paused near-static + dim; confirming slower than listening.
    assert MOTION["paused"][2] < MOTION["confirming"][2]
    assert abs(MOTION["paused"][0]) < abs(MOTION["listening"][0]) / 5
    assert MOTION["confirming"][0] < MOTION["listening"][0]
    # Clouds and light still move in opposite directions in every state.
    for state in STATES:
        if state == "off":
            continue
        cloud_speed, light_speed, _ = MOTION[state]
        assert cloud_speed > 0 and light_speed < 0, state


def test_overlay_pulse_states_and_settings():
    samples = [i * 0.25 for i in range(40)]
    confirming = [pulse_alpha("confirming", t) for t in samples]
    assert max(confirming) - min(confirming) > 0.3, confirming  # strong
    error = [pulse_alpha("error", t) for t in samples]
    assert max(error) - min(error) < 0.15, error                # calm
    paused = [pulse_alpha("paused", t) for t in samples]
    assert max(paused) < 0.4, paused                            # dim
    assert pulse_alpha("off", 1.0) == 0.0
    # Intensity scales; speed shifts phase.
    full = pulse_alpha("listening", 1.0)
    half = pulse_alpha("listening", 1.0, intensity=0.5)
    assert abs(half - full / 2) < 1e-9
    assert pulse_alpha("listening", 1.0, intensity=0.0) == 0.0
    assert abs(pulse_alpha("confirming", 1.0, speed=2.0)
               - pulse_alpha("confirming", 2.0)) < 1e-9
    # Speed moves clouds further in the same time.
    slow = cloud_positions(2.0, "listening", speed=0.5)[0]
    fast = cloud_positions(2.0, "listening", speed=2.0)[0]
    assert fast > slow


def test_overlay_render_new_states_and_settings():
    for state in ("confirming", "error", "paused"):
        frame = render_preview_frame(640, 360, state, elapsed=2.0, depth=70)
        assert frame.shape == (360, 640, 4), state
        assert int(frame[180, 320, 3]) == 0, state       # centre clear
        assert float(frame[:6, :, 3].mean()) > 5.0, state
    paused = render_preview_frame(640, 360, "paused", elapsed=2.0, depth=70)
    confirming = render_preview_frame(640, 360, "confirming", elapsed=2.0,
                                      depth=70)
    assert float(paused[:, :, 3].mean()) < float(confirming[:, :, 3].mean())
    # intensity=0 and enabled=False render fully transparent.
    frame = render_preview_frame(320, 240, "listening", intensity=0.0)
    assert int(frame[:, :, 3].max()) == 0
    frame = render_preview_frame(320, 240, "listening", enabled=False)
    assert int(frame[:, :, 3].max()) == 0
    # thickness alias + speed actually change the frame.
    a = render_preview_frame(320, 240, "listening", elapsed=2.0, thickness=40)
    b = render_preview_frame(320, 240, "listening", elapsed=2.0, thickness=90)
    assert a.tobytes() != b.tobytes()
    c = render_preview_frame(320, 240, "listening", elapsed=2.0, speed=3.0)
    d = render_preview_frame(320, 240, "listening", elapsed=2.0, speed=1.0)
    assert c.tobytes() != d.tobytes()


def test_overlay_watcher_error_confirming_paused():
    now = [1000.0]
    clock = lambda: now[0]

    # Error: visible ~6s, fading at the end, then dies by itself.
    watcher = _StateWatcher("error", None, 60, clock=clock)
    now[0] += 1.0  # past the fade-in
    alive, fade = watcher.poll()
    assert alive and fade > 0
    now[0] += ERROR_VISIBLE_SECONDS - 1.5
    alive, fade_late = watcher.poll()
    assert alive and fade_late < fade, (fade, fade_late)
    now[0] += 1.0
    assert watcher.poll() == (False, 0.0)

    # Confirming: waits up to the stale limit, no early done-style fade.
    now[0] = 2000.0
    watcher = _StateWatcher("confirming", None, 60, clock=clock)
    now[0] += 30.0
    assert watcher.poll()[0]
    now[0] += STALE_STATE_SECONDS  # past stale with no update
    assert watcher.poll() == (False, 0.0)

    # Paused: persists past the stale limit, still dies at the hard cap.
    now[0] = 3000.0
    watcher = _StateWatcher("paused", None, 60, clock=clock)
    now[0] += STALE_STATE_SECONDS + 5  # 50s: stale would have killed it
    assert watcher.poll()[0]
    now[0] += 11.0                     # 61s: hard cap
    assert watcher.poll() == (False, 0.0)

    # Paused still dies immediately when the parent/launcher dies.
    now[0] = 4000.0
    alive_flag = [True]
    watcher = _StateWatcher("paused", None, 60, parent_pid=4242, clock=clock,
                            parent_alive_fn=lambda pid: alive_flag[0])
    assert watcher.poll()[0]
    alive_flag[0] = False
    assert watcher.poll() == (False, 0.0)


def test_overlay_cli_args():
    out = subprocess.run(
        [sys.executable, "-m", "voice_assistant.overlay", "--help"],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
        cwd=str(Path(__file__).resolve().parent.parent))
    assert out.returncode == 0, out.stderr
    for flag in ("--intensity", "--speed", "--thickness", "--enabled",
                 "confirming", "error", "paused"):
        assert flag in out.stdout, (flag, out.stdout)
    # Disabled overlay runs as a no-op (no window, returns at once).
    overlay.EdgeGlowOverlay(state="listening", enabled=False).run()


if __name__ == "__main__":
    test_desktop_unknown_and_dry_run()
    test_desktop_type_clipboard_verification()
    test_desktop_screenshot_and_unavailable()
    test_browser_unknown_kind_never_launches()
    test_browser_navigation_verification()
    test_browser_type_and_click_verification()
    test_browser_screenshot_verification()
    test_run_plan_stops_on_cancel()
    test_run_plan_stops_on_failure_and_exception()
    test_run_plan_stops_on_kill_switch()
    test_run_plan_green_announcement_and_red_never()
    test_confirm_yellow_explicit_yes_only()
    test_run_plan_dry_run_describes_red_without_executing()
    test_classify_context_cases()
    test_classify_action_per_action()
    test_validate_plan_actions_accepts_and_classifies()
    test_validate_plan_actions_rejects()
    test_plan_llm_gemini_key_in_header_not_url()
    test_plan_llm_ollama_missing_keys_and_invalid_plan()
    test_load_recipe_rejects_traversal()
    test_load_recipe_risk_cannot_be_lowered_by_file()
    test_overlay_new_states_palettes_motion()
    test_overlay_pulse_states_and_settings()
    test_overlay_render_new_states_and_settings()
    test_overlay_watcher_error_confirming_paused()
    test_overlay_cli_args()
    print("P0 safety tests PASS")
