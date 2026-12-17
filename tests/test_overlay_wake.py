import sys

sys.path.insert(0, ".")

from voice_assistant.overlay import (
    WS_EX_NOACTIVATE,
    WS_EX_TRANSPARENT,
    band_color,
    click_through_style,
    edge_rects,
    normalize_state,
    pulse_alpha,
    self_test,
)
from voice_assistant.wake import WakeWordDetector, detect_wake_word, normalize_text


def test_wake_phrase_default_and_command_stripping():
    result = detect_wake_word("يا مساعد، دور على سعر الدولار النهارده")
    assert result.detected
    assert result.phrase == "يا مساعد"
    assert result.command == "دور علي سعر الدولار النهارده"


def test_wake_aliases_and_no_false_positive():
    assert detect_wake_word("يامساعد افتح جوجل").detected
    assert detect_wake_word("يا المساعد افتح جوجل").detected
    assert not detect_wake_word("المساعد ده كويس").detected
    assert normalize_text("يَا مُسَاعِد!") == "يا مساعد"


def test_wake_detector_callback_cooldown():
    calls = []
    now = [100.0]
    detector = WakeWordDetector(
        on_wake=calls.append,
        cooldown_seconds=2.0,
        clock=lambda: now[0],
    )
    assert detector.process_transcript("يا مساعد افتح جوجل").detected
    assert detector.process_transcript("يا مساعد افتح يوتيوب").detected
    assert len(calls) == 1
    now[0] += 2.1
    assert detector.process_transcript("يا مساعد افتح يوتيوب").detected
    assert len(calls) == 2


def test_overlay_geometry_and_click_through_style():
    rects = edge_rects(10, 20, 1920, 1080, 22)
    assert rects["top"] == (10, 20, 1920, 22)
    assert rects["bottom"] == (10, 1078, 1920, 22)
    assert rects["left"] == (10, 42, 22, 1036)
    assert rects["right"] == (1908, 42, 22, 1036)
    style = click_through_style(0x1234)
    assert style & WS_EX_TRANSPARENT
    assert style & WS_EX_NOACTIVATE
    assert normalize_state("thinking") == "thinking"
    assert normalize_state("unknown") == "listening"
    assert 0.0 < pulse_alpha("listening", 0.5) < 1.0
    assert band_color("thinking", 0, 10).startswith("#")
    assert self_test()["rects"]["top"] == (0, 0, 1920, 22)


if __name__ == "__main__":
    test_wake_phrase_default_and_command_stripping()
    test_wake_aliases_and_no_false_positive()
    test_wake_detector_callback_cooldown()
    test_overlay_geometry_and_click_through_style()
    print("overlay/wake tests PASS")
