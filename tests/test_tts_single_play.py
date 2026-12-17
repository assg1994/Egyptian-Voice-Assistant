"""Echo regression: one utterance = one playback, ever.

Root cause (2026-12-17, Ahmed «بيردد مرتين زي الصدا»):
winsound.PlaySound returns None on success; _play treated that as
failure and fell through to ffplay, so both played overlapping.
"""
import sys
import types

sys.path.insert(0, ".")
from voice_assistant import tts


def test_winsound_none_is_success_no_second_player():
    calls = []
    fake = types.SimpleNamespace(
        SND_FILENAME=0x20000, SND_ASYNC=0x1, SND_PURGE=0x40,
        PlaySound=lambda path, flags: calls.append(path) or None)
    sys.modules["winsound"] = fake
    real_platform = tts.sys.platform
    tts.sys.platform = "win32"
    try:
        sp = tts.Speaker(backend=tts.NullBackend())
        assert sp._play("x.wav", 0.05) is True
        assert len(calls) == 1          # winsound only, no ffplay fallthrough
        assert "PlaySound_returned_false" not in sp.last_error
    finally:
        tts.sys.platform = real_platform
        del sys.modules["winsound"]


def test_same_utterance_deduped_while_playing():
    sp = tts.Speaker(backend=tts.NullBackend())
    plays = []
    sp._play = lambda path, seconds: plays.append(path) or True
    assert sp.speak("سمعتك بتقول افتح استريم تيوب", block=True)
    assert sp.speak("سمعتك بتقول افتح استريم تيوب", block=True)
    assert len(plays) == 1              # identical repeat: deduped
    assert sp.speak("تمام يا ريس", block=True)
    assert len(plays) == 2              # different text: plays


def test_one_speaker_singleton_with_config():
    tts._default_speaker = None
    a = tts._speaker(config={"x": 1})
    b = tts._speaker(config={"x": 2})
    assert a is b                       # config must not spawn a new voice
    assert tts._speaker() is a
    tts._default_speaker = None


if __name__ == "__main__":
    test_winsound_none_is_success_no_second_player()
    test_same_utterance_deduped_while_playing()
    test_one_speaker_singleton_with_config()
    print("tts single-play tests PASS")
