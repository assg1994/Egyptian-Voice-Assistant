import subprocess
import sys

sys.path.insert(0, ".")

from voice_assistant.core import plan_rules
from voice_assistant.wake import detect_wake_word


def _only(command):
    plan = plan_rules(command)
    assert len(plan.actions) == 1, (command, plan.actions)
    return plan.actions[0]


def test_explicit_search_verbs():
    a = _only("دور على سعر الدولار النهارده")
    assert a.kind == "search" and a.risk == "yellow"
    assert a.value == "سعر الدولار النهارده", a
    assert a.target.startswith("https://www.google.com/search?q=")
    assert _only("دور عن سعر الدولار").kind == "search"
    assert _only("ابحث عن اخبار الطقس").kind == "search"
    assert _only("شوفلي سعر الدهب النهارده").kind == "search"
    assert _only("هاتلي اخبار مصر").kind == "search"


def test_question_and_price_intents_without_search_verb():
    # The real mic-test transcripts: wake heard, then a price question with
    # no دور/ابحث verb. These must plan a search, never an empty note.
    for command in (
        "كم سعر الدولار النهارده؟",
        "كم سعر الدولار اليوم؟",
        "كام سعر الدولار النهارده",
        "سعر الدولار النهارده",
        "بكام الدولار النهارده",
        "ايه اخبار الطقس النهارده",
        "امتى ماتش الاهلي الجاي؟",
    ):
        a = _only(command)
        assert a.kind == "search", (command, a)
        assert a.risk == "yellow", (command, a)
        assert a.value, (command, a)
        assert "google.com/search" in a.target, (command, a)


def test_wake_plus_question_plans_search():
    wake = detect_wake_word("يا مساعد، كم سعر الدولار النهارده؟")
    assert wake.detected
    a = _only(wake.command)
    assert a.kind == "search" and "الدولار" in a.value, a


def test_non_search_intents_unchanged():
    assert _only("افتح جوجل").kind == "open_url"
    assert _only("افتح يوتيوب").target == "https://www.youtube.com"
    assert _only("خد سكرين شوت").kind == "screenshot"
    red = _only("ابعت الإيميل")
    assert red.kind == "note" and red.risk == "red", red


def test_cli_ascii_summary():
    out = subprocess.run(
        [sys.executable, "-m", "voice_assistant.cli", "--text",
         "يا مساعد، كم سعر الدولار النهارده؟"],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert out.returncode == 0, out.stderr
    assert "WAKE: yes" in out.stdout, out.stdout
    assert "PLAN: search/yellow via rules" in out.stdout, out.stdout
    assert "TARGET: https://www.google.com/search?q=" in out.stdout, out.stdout
    assert "MODE: dry-run (nothing executed)" in out.stdout, out.stdout


if __name__ == "__main__":
    test_explicit_search_verbs()
    test_question_and_price_intents_without_search_verb()
    test_wake_plus_question_plans_search()
    test_non_search_intents_unchanged()
    test_cli_ascii_summary()
    print("planner search tests PASS")
