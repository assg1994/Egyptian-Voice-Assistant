"""Hybrid G-cache: cached fixed phrase plays instantly with NO
synthesis; a miss falls through to the backend (Piper) unchanged;
Piper output is never written into the cache."""
import os
import sys
import tempfile
import wave

sys.path.insert(0, ".")
from voice_assistant import tts


def _write_wav(path, seconds=0.5, rate=22050):
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"\x10\x10" * int(rate * seconds))


class CountingBackend(tts.NullBackend):
    name = "piper"          # stand-in: records synth calls

    def __init__(self, config=None):
        super().__init__(config)
        self.calls = 0

    def synthesize(self, text, wav_path):
        self.calls += 1
        return super().synthesize(text, wav_path)


def _speaker(cache_dir, backend):
    sp = tts.Speaker(backend=backend,
                     config={"voice_cache_dir": cache_dir})
    played = []
    sp._play = lambda path, seconds: played.append((path, seconds)) or True
    return sp, played


def test_cache_hit_skips_synthesis():
    with tempfile.TemporaryDirectory() as cache:
        cached = os.path.join(cache, tts.cache_filename("خلاص، لغيت."))
        _write_wav(cached)
        backend = CountingBackend()
        sp, played = _speaker(cache, backend)
        assert sp.speak("خلاص، لغيت.", block=True)
        assert backend.calls == 0            # instant: no Piper synth
        assert played and played[0][0] == cached
        assert sp.last_source == "cache"


def test_normalization_variants_hit_same_file():
    assert tts.cache_filename("خلاص، لغيت.") == \
        tts.cache_filename("خلاص لغيت")
    assert tts.cache_filename("مش فاهم، قول تمام أو لأ.") == \
        tts.cache_filename("مش فاهم قول تمام او لا")
    assert tts.cache_filename("تمام؟") != tts.cache_filename("خلص")


def test_miss_falls_back_to_backend_and_never_caches_it():
    with tempfile.TemporaryDirectory() as cache:
        backend = CountingBackend()
        sp, played = _speaker(cache, backend)
        assert sp.speak("هفتح كروم، تمام؟", block=True)   # dynamic
        assert backend.calls == 1
        assert played and played[0][0] != os.path.join(
            cache, tts.cache_filename("هفتح كروم، تمام؟"))
        assert sp.last_source == "piper"
        assert os.listdir(cache) == []       # Piper never cached


def test_corrupt_cache_file_is_a_miss():
    with tempfile.TemporaryDirectory() as cache:
        path = os.path.join(cache, tts.cache_filename("خلص"))
        with open(path, "wb") as fh:
            fh.write(b"not a wav" * 300)
        assert tts.cached_wav_path("خلص", {"voice_cache_dir": cache}) \
            is None
        backend = CountingBackend()
        sp, _played = _speaker(cache, backend)
        assert sp.speak("خلص", block=True)
        assert backend.calls == 1            # fell back, not silent


def test_cache_dir_config_relative_and_status():
    root = os.path.dirname(os.path.dirname(
        os.path.abspath(tts.__file__)))
    assert tts.voice_cache_dir({"voice_cache_dir": "voice_cache"}) == \
        os.path.join(root, "voice_cache")
    assert tts.voice_cache_dir({}) == os.path.join(root, "voice_cache")
    with tempfile.TemporaryDirectory() as cache:
        _write_wav(os.path.join(cache, tts.cache_filename("تمام؟")))
        status = tts.voice_cache_status({"voice_cache_dir": cache})
        assert status == {"dir": cache, "entries": 1}
        assert tts.tts_status({"voice_cache_dir": cache})[
            "voice_cache"]["entries"] == 1


def test_on_start_fires_for_cached_phrase():
    with tempfile.TemporaryDirectory() as cache:
        _write_wav(os.path.join(cache, tts.cache_filename("تمام؟")),
                   seconds=0.8)
        sp, _played = _speaker(cache, CountingBackend())
        seen = []
        assert sp.speak("تمام؟", block=True, on_start=seen.append)
        assert seen and 0.7 < seen[0] < 0.9   # pill typewriter sync


if __name__ == "__main__":
    test_cache_hit_skips_synthesis()
    test_normalization_variants_hit_same_file()
    test_miss_falls_back_to_backend_and_never_caches_it()
    test_corrupt_cache_file_is_a_miss()
    test_cache_dir_config_relative_and_status()
    test_on_start_fires_for_cached_phrase()
    print("tts voice-cache tests PASS")
