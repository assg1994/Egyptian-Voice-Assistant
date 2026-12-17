import sys

sys.path.insert(0, ".")

from voice_assistant.overlay import (
    MOTION,
    WS_EX_NOACTIVATE,
    WS_EX_TRANSPARENT,
    band_color,
    circular_distance,
    click_through_style,
    cloud_positions,
    edge_rects,
    light_positions,
    normalize_state,
    pulse_alpha,
    render_preview_frame,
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


def test_clouds_and_illumination_move_in_opposite_directions():
    for state in ("listening", "thinking", "done"):
        cloud_speed, light_speed, _ = MOTION[state]
        assert cloud_speed > 0, state
        assert light_speed < 0, state
    clouds = cloud_positions(2.0, "listening")
    clouds_later = cloud_positions(4.0, "listening")
    assert clouds_later[0] > clouds[0]  # clockwise drift
    lights = light_positions(2.0, "listening")
    lights_later = light_positions(4.0, "listening")
    # Counter-clockwise: the wrapped delta is negative.
    assert (lights_later[0] - lights[0]) % 1.0 > 0.5
    assert circular_distance(lights_later[0], lights[0]) > 0.01


def test_rendered_frame_centre_transparent_edges_glowing():
    frame = render_preview_frame(640, 360, "listening", elapsed=2.0, depth=70)
    assert frame.shape == (360, 640, 4)
    assert int(frame[180, 320, 3]) == 0
    edge = frame[:6, :, 3]
    assert float(edge.mean()) > 40.0
    assert int(frame[:, :, 3].max()) > 120


if __name__ == "__main__":
    test_wake_phrase_default_and_command_stripping()
    test_wake_aliases_and_no_false_positive()
    test_wake_detector_callback_cooldown()
    test_overlay_geometry_and_click_through_style()
    test_clouds_and_illumination_move_in_opposite_directions()
    test_rendered_frame_centre_transparent_edges_glowing()
    print("overlay/wake tests PASS")
