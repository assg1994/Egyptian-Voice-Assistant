"""Screen-aware control (Ahmed 2026-12-17): describe screen, dictate
into Muse/app, bare «ابعت/ارسل» sends only after dictation preview,
other red stays manual."""
import json
import sys
import time

sys.path.insert(0, ".")

from voice_assistant.core import plan_rules, classify
from voice_assistant.screen_control import (
    describe_ar, execute_screen, parse_screen_command, risk_of,
    send_allowed, summarize_describe)


def _only(command):
    plan = plan_rules(command)
    assert len(plan.actions) == 1, (command, plan.actions)
    return plan.actions[0]


def _spec(command):
    a = _only(command)
    assert a.kind == "screen", (command, a)
    return a, json.loads(a.value)


def test_describe_variants():
    for cmd in ("شوف انا شايف ايه", "ايه اللي قدامي", "وصف الشاشة",
                "شايف ايه", "ايه المفتوح قدامي",
                # Live bug 2026-12-17: trailing now-filler + wake in the
                # same utterance fell through to a note that only repeated
                # «سمعتك بتقول...» and did nothing.
                "شوف انا شايف ايه دلوقت", "شوف انا شايف ايه دلوقتي",
                "شوف انا شايف ايه دلوقا", "يا مساعد شوف انا شايف ايه دلوقت",
                "ايه اللي قدامي دلوقتي", "الشاشة فيها ايه حالا"):
        a, spec = _spec(cmd)
        assert spec["op"] == "describe", cmd
        assert a.risk == "green", cmd


def test_dictate_variants():
    a, spec = _spec("اكتب لميوز انا جاي في الطريق")
    assert spec == {"op": "dictate", "text": "انا جاي في الطريق",
                    "target_word": "ميوز", "window": "Muse"}, spec
    assert a.risk == "yellow"
    a, spec = _spec("اكتب لموسي خلصت الشغل")
    assert spec["window"] == "Muse" and spec["text"] == "خلصت الشغل"
    a, spec = _spec("اكتب في واتساب صباح الخير")
    assert spec["window"] == "WhatsApp"
    a, spec = _spec("اكتب اجتماع بكرة الساعة تسعة")
    assert spec["op"] == "dictate" and "window" not in spec
    # Dictated text containing ابعت is text, not a send instruction.
    a, spec = _spec("اكتب لميوز ابعت التقرير بكرة")
    assert spec["op"] == "dictate" and a.risk == "yellow"
    # Password dictation stays red/manual.
    a, spec = _spec("اكتب الباسورد بتاعي")
    assert a.risk == "red"


def test_send_override_only_bare():
    for cmd in ("ابعت", "ارسل", "ابعت الرسالة", "ارسل دلوقتي"):
        a, spec = _spec(cmd)
        assert spec["op"] == "send", cmd
        assert a.risk == "yellow", cmd  # Ahmed override, gated by preview
    # Not bare: directed send stays red/manual, never a screen send.
    a = _only("ابعت ايميل لاحمد")
    assert a.kind != "screen" and a.risk == "red", a
    assert classify("ادفع الفاتورة") == "red"
    assert classify("احذف الملف") == "red"


def test_click_scroll_edit():
    a, spec = _spec("دوس على زر حفظ")
    assert spec == {"op": "click", "label": "حفظ"} and a.risk == "yellow"
    a, spec = _spec("دوس على إرسال")
    assert spec["op"] == "send"  # explicit send button = ابعت gate
    a, spec = _spec("دوس على حذف")
    assert a.risk == "red"  # delete click stays manual
    a, spec = _spec("نزل لتحت")
    assert spec == {"op": "scroll", "direction": "down"}
    a, spec = _spec("اطلع لفوق")
    assert spec["direction"] == "up"
    a, spec = _spec("حدد الكل")
    assert spec["keys"] == "^a" and a.risk == "green"
    a, spec = _spec("تراجع")
    assert spec["keys"] == "^z" and a.risk == "yellow"


def test_dictate_send_one_command():
    # Live bug 2026-12-17: «ابعث لميوز صباح الخير يا ميوز» only repeated
    # truncated «سمعتك بتقول ابعث الميوز» and sent nothing.
    for cmd, text in (
            ("ابعث لميوز صباح الخير يا ميوز", "صباح الخير يا ميوز"),
            ("يا مساعد ابعث لميوز صباح الخير يا ميوز", "صباح الخير يا ميوز"),
            ("ابعت الميوز صباح الخير", "صباح الخير"),
            ("ارسل لموسي انا جاي في الطريق", "انا جاي في الطريق")):
        a, spec = _spec(cmd)
        assert spec["op"] == "dictate_send", cmd
        assert spec["text"] == text, (cmd, spec)  # never truncated
        assert spec["window"] == "Muse", cmd
        assert a.risk == "yellow", cmd
    assert "وأبعت" in describe_ar(
        {"op": "dictate_send", "text": "سلام", "target_word": "ميوز"})
    calls = []
    def fake(action, spec):
        calls.append(action)
        return {"ok": True, "verified": True, "verified_cleared": True}
    r = execute_screen({"op": "dictate_send", "text": "صباح الخير",
                        "target_word": "ميوز", "window": "Muse"},
                       runner=fake)
    assert r["ok"] and calls == ["type", "send"], (r, calls)
    # Type failure must not send.
    calls.clear()
    r = execute_screen({"op": "dictate_send", "text": "سلام",
                        "target_word": "ميوز", "window": "Muse"},
                       runner=lambda a, s: {"ok": False,
                                            "detail": "window not found: Muse"})
    assert not r["ok"]


def test_send_gate():
    now = time.time()
    assert send_allowed(now - 30, now)
    assert not send_allowed(now - 3600, now)
    assert not send_allowed(None, now)
    assert not send_allowed(0, now)


def test_describe_summary_and_preview():
    summary = summarize_describe({
        "foreground": {"title": "Muse", "process": "chrome"},
        "focused": {"name": "Message", "type": "Edit"},
        "texts": ["Main chat", "اكتب رسالة"],
        "buttons": ["Send", "Invite"],
        "ocr_lines": ["Main chat", "صباح الخير"],
    })
    assert "Muse" in summary and "Send" in summary
    assert summary.count("Main chat") == 1  # deduped
    assert "هكتب في ميوز" in describe_ar(
        {"op": "dictate", "text": "سلام", "target_word": "ميوز"})


def test_execute_with_fake_runner():
    calls = []

    def fake(action, spec):
        calls.append((action, spec))
        if action == "type":
            return {"ok": True, "verified": True, "detail": "pasted"}
        if action == "send":
            return {"ok": True, "verified_cleared": True,
                    "detail": "sent via invoke-send, composer cleared"}
        return {"ok": True}

    r = execute_screen({"op": "dictate", "text": "سلام",
                        "target_word": "ميوز", "window": "Muse"},
                       runner=fake)
    assert r["ok"] and "ابعت" in r["spoken_ar"]
    r = execute_screen({"op": "send", "window": "Muse"}, runner=fake)
    assert r["ok"] and r["spoken_ar"] == "بعتها"
    assert calls[1][1]["send_labels"]  # UIA send labels passed
    # Window-not-found is honest, never types elsewhere.
    r = execute_screen({"op": "dictate", "text": "سلام",
                        "target_word": "ميوز", "window": "Muse"},
                       runner=lambda a, s: {
                           "ok": False, "detail": "window not found: Muse"})
    assert not r["ok"] and "مش لاقي" in r["spoken_ar"]


def test_not_screen_commands():
    assert parse_screen_command("كم سعر الدولار") is None
    assert parse_screen_command("افتح كروم") is None
    assert parse_screen_command("علي الصوت للنص") is None
    assert risk_of({"op": "unknown"}) == "yellow"


if __name__ == "__main__":
    for name, fn in sorted(dict(globals()).items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
    print("ALL SCREEN CONTROL TESTS PASSED")


def test_no_false_success():
    # Live bug 2026-12-17: claimed «بعتها لميوز», nothing typed/sent.
    # Unverified type is failure and must not proceed to send.
    r = execute_screen({"op": "dictate", "text": "سلام",
                        "target_word": "ميوز", "window": "Muse"},
                       runner=lambda a, s: {"ok": True, "verified": False,
                                            "detail": "type not verified"})
    assert not r["ok"]
    # Send that did not clear the composer is failure, text left.
    r = execute_screen({"op": "send", "text": "سلام", "window": "Muse"},
                       runner=lambda a, s: {
                           "ok": False, "verified_cleared": False,
                           "detail": "send not verified"})
    assert not r["ok"] and "لسه في الخانة" in r["spoken_ar"]
    # Helper claiming ok without verification is still failure.
    r = execute_screen({"op": "send", "text": "سلام", "window": "Muse"},
                       runner=lambda a, s: {"ok": True,
                                            "detail": "pressed Enter"})
    assert not r["ok"]
    # Ahmed's own draft in composer: honest, never overwritten/sent.
    r = execute_screen({"op": "dictate", "text": "سلام",
                        "target_word": "ميوز", "window": "Muse"},
                       runner=lambda a, s: {"ok": False,
                                            "detail": "composer not empty"})
    assert not r["ok"] and "مكتوب أصلًا" in r["spoken_ar"]
    r = execute_screen({"op": "send", "text": "سلام", "window": "Muse"},
                       runner=lambda a, s: {"ok": False,
                                            "detail": "composer mismatch"})
    assert not r["ok"] and "مبعتش" in r["spoken_ar"]


if __name__ == "__main__":
    for name, fn in sorted(dict(globals()).items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
    print("ALL SCREEN CONTROL TESTS PASSED")


def test_no_false_success():
    # Live bug 2026-12-17: claimed «بعتها لميوز», nothing typed/sent.
    # Unverified type is failure and must not proceed to send.
    r = execute_screen({"op": "dictate", "text": "سلام",
                        "target_word": "ميوز", "window": "Muse"},
                       runner=lambda a, s: {"ok": True, "verified": False,
                                            "detail": "type not verified"})
    assert not r["ok"]
    # Send that did not clear the composer is failure, text left.
    r = execute_screen({"op": "send", "text": "سلام", "window": "Muse"},
                       runner=lambda a, s: {
                           "ok": False, "verified_cleared": False,
                           "detail": "send not verified"})
    assert not r["ok"] and "لسه في الخانة" in r["spoken_ar"]
    # Helper claiming ok without verification is still failure.
    r = execute_screen({"op": "send", "text": "سلام", "window": "Muse"},
                       runner=lambda a, s: {"ok": True,
                                            "detail": "pressed Enter"})
    assert not r["ok"]
    # Ahmed's own draft in composer: honest, never overwritten/sent.
    r = execute_screen({"op": "dictate", "text": "سلام",
                        "target_word": "ميوز", "window": "Muse"},
                       runner=lambda a, s: {"ok": False,
                                            "detail": "composer not empty"})
    assert not r["ok"] and "مكتوب أصلًا" in r["spoken_ar"]
    r = execute_screen({"op": "send", "text": "سلام", "window": "Muse"},
                       runner=lambda a, s: {"ok": False,
                                            "detail": "composer mismatch"})
    assert not r["ok"] and "مبعتش" in r["spoken_ar"]
