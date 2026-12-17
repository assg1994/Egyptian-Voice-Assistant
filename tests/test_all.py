import sys; sys.path.insert(0, ".")
from voice_assistant.core import plan_rules, classify, confirm, Action, save_recipe, load_recipe
from voice_assistant.executor import BrowserExecutor, run_plan

def test_planner():
    assert plan_rules("افتح جوجل").actions[0].target == "https://www.google.com"
    p = plan_rules("دور عن سعر الدولار")
    assert p.actions[0].kind == "search" and "سعر" in p.actions[0].value
    assert plan_rules("خد سكرين شوت").actions[0].risk == "green"
    print("planner OK")

def test_safety():
    assert classify("ابعت الإيميل") == "red"
    assert classify("احذف الملف") == "red"
    assert classify("افتح يوتيوب") == "yellow"
    # red never executes, even with explicit confirmation or auto_yes
    assert confirm(Action("note", risk="red"), auto_yes=True, input_fn=lambda _: "تمام") is False
    assert confirm(Action("note", risk="red"), input_fn=lambda _: "yes") is False
    # yellow needs explicit yes/tamam; a bare y or anything else cancels
    assert confirm(Action("search", risk="yellow"), input_fn=lambda _: "yes") is True
    assert confirm(Action("search", risk="yellow"), input_fn=lambda _: "tamam") is True
    assert confirm(Action("search", risk="yellow"), input_fn=lambda _: "تمام") is True
    assert confirm(Action("search", risk="yellow"), input_fn=lambda _: "y") is False
    assert confirm(Action("open_url", risk="yellow"), input_fn=lambda _: "لأ") is False
    # browser must not launch before confirmation (lazy executor)
    ex = BrowserExecutor(headless=False)
    assert ex.browser is None and ex.page is None
    ex.close()
    print("safety OK")

def test_recipe():
    save_recipe("test-open-google", plan_rules("افتح جوجل"))
    assert load_recipe("test-open-google").actions[0].kind == "open_url"
    # Bundled demo recipe stores a portable relative path, resolved at runtime
    import json, pathlib
    stored = json.loads(pathlib.Path("recipes/demo.json").read_text(encoding="utf-8"))
    assert stored["actions"][0]["target"] == "examples/demo.html", stored
    demo = load_recipe("demo")
    assert demo.actions[0].target.startswith("file://"), demo.actions[0].target
    assert demo.actions[0].target.endswith("/examples/demo.html"), demo.actions[0].target
    from urllib.request import url2pathname
    from urllib.parse import urlparse
    assert pathlib.Path(url2pathname(urlparse(demo.actions[0].target).path)).exists()
    print("recipe OK")

def test_browser_real():
    ex = BrowserExecutor(headless=True)
    try:
        from voice_assistant.core import Plan
        import pathlib
        url = pathlib.Path("examples/demo.html").resolve().as_uri()
        r = run_plan(Plan("demo",[Action("open_url",url,"demo","yellow")]), ex, auto_yes=True)
        assert r[0]["ok"], r
        print("browser OK:", r[0]["detail"], r[0]["seconds"], "s")
    finally:
        ex.close()


def test_freefall_ideas():
    from voice_assistant.core import decide_fast, frame_changed, parse_model_string, Plan
    from voice_assistant.executor import run_plan
    assert decide_fast(Action("note", risk="red"))["manual_only"] is True
    assert decide_fast(Action("screenshot", risk="green"))["needs_confirm"] is False
    ch, h = frame_changed("", b"screen1"); assert ch
    ch2, _ = frame_changed(h, b"screen1"); assert not ch2
    assert parse_model_string("ollama:qwen2.5:7b") == ("ollama", "qwen2.5:7b")
    # dry-run/guide never touch executor
    class Boom:
        def run(self, a): raise AssertionError("executed in dry-run!")
    for mode in ("dry-run", "guide"):
        r = run_plan(Plan("افتح جوجل", [Action("open_url", "https://www.google.com", risk="yellow")]), Boom(), mode=mode)
        assert r[0]["ok"] and r[0]["mode"] == mode
    print("freefall-ideas OK")

if __name__ == "__main__":
    test_planner(); test_safety(); test_recipe(); test_freefall_ideas(); test_browser_real()
    print("ALL TESTS PASS")
