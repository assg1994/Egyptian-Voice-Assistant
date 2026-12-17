import sys

sys.path.insert(0, ".")

from voice_assistant.overlay import (
    MAX_LIFETIME_SECONDS,
    MOTION,
    STALE_STATE_SECONDS,
    _StateWatcher,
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


def test_wake_stt_confusion_ya_heard_as_la():
    # Real live-test failure 2026-12-17: Ahmed said «يا مساعد دور على سعر
    # الدولار النهارده», Whisper transcribed «لا مساعد دور على سعر الدولار
    # النهاردة» and WAKE was no, leaking the wake words into the query.
    result = detect_wake_word("لا مساعد دور على سعر الدولار النهاردة")
    assert result.detected, result
    assert result.command == "دور علي سعر الدولار النهارده", result
    # Same recording re-transcribed ended «للأرض» instead of «النهاردة».
    result = detect_wake_word("لا مساعد دور على سعر الدولار للأرض.")
    assert result.detected, result
    assert result.command == "دور علي سعر الدولار للارض", result
    # Other start-of-utterance confusions / variants.
    for text in (
        "لا المساعد افتح جوجل",
        "لامساعد افتح جوجل",
        "طيب لا مساعد افتح جوجل",
        "ي مساعد افتح جوجل",
        "ياه مساعد افتح جوجل",
        "ياا مساعد افتح جوجل",
        "يا مساعده افتح جوجل",
        "يَا مُسَاعِد، افتح جوجل",
        "يا مســاعد افتح جوجل",
    ):
        assert detect_wake_word(text).detected, text
    # «لا مساعد» mid-sentence is ordinary speech, never a wake phrase.
    assert not detect_wake_word("قول لا مساعد ده مش شغال").detected
    assert not detect_wake_word("انا لا مساعد ولا حاجه").detected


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


def test_overlay_cleanup_watchdogs():
    # Real case 2026-12-17: terminal closed before "done" was written and
    # the detached glow stayed on screen until its 180s timeout.
    now = [1000.0]
    clock = lambda: now[0]
    # Hard cap: asking for 180s still caps at the maximum lifetime.
    watcher = _StateWatcher("listening", None, 180, clock=clock)
    assert watcher.timeout == MAX_LIFETIME_SECONDS
    assert watcher.poll()[0]
    now[0] += STALE_STATE_SECONDS + 1  # stale state, no update ever came
    assert watcher.poll() == (False, 0.0)
    # Parent (launcher/terminal) death kills the glow immediately.
    now[0] = 2000.0
    alive = [True]
    watcher = _StateWatcher(
        "thinking", None, 60, parent_pid=4242, clock=clock,
        parent_alive_fn=lambda pid: alive[0],
    )
    assert watcher.poll()[0]
    alive[0] = False  # terminal closed / launcher exited
    assert watcher.poll() == (False, 0.0)
    # Done fades out and then dies; off dies at once.
    now[0] = 3000.0
    watcher = _StateWatcher("done", None, 60, clock=clock)
    assert watcher.poll()[0]
    now[0] += 2.0
    assert watcher.poll() == (False, 0.0)
    assert _StateWatcher("off", None, 60, clock=clock).poll() == (False, 0.0)


if __name__ == "__main__":
    test_wake_phrase_default_and_command_stripping()
    test_wake_aliases_and_no_false_positive()
    test_wake_stt_confusion_ya_heard_as_la()
    test_wake_detector_callback_cooldown()
    test_overlay_geometry_and_click_through_style()
    test_clouds_and_illumination_move_in_opposite_directions()
    test_rendered_frame_centre_transparent_edges_glowing()
    test_overlay_cleanup_watchdogs()
    print("overlay/wake tests PASS")
