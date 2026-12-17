"""Live VoxCPM worker wiring, with a fake worker script (no GPU):
cache > voxcpm (if ready) > piper; warming/crash/timeout never block
or silence a reply -- Piper covers; crash restarts once, then parks."""
import json
import os
import sys
import tempfile
import time
import wave

sys.path.insert(0, ".")
from voice_assistant import tts

FAKE_WORKER = r'''
import json, os, sys, time, wave
mode = os.environ.get("FAKE_VOXCPM_MODE", "ok")
count_file = os.environ.get("FAKE_VOXCPM_COUNT", "")
if count_file:
    with open(count_file, "a", encoding="utf-8") as fh:
        fh.write("spawn\n")
if mode == "crash":
    sys.exit(2)
if mode == "slow_ready":
    time.sleep(30)
print(json.dumps({"ready": True, "total_s": 0.1, "sr": 22050}), flush=True)
for line in sys.stdin:
    req = json.loads(line)
    if req.get("cmd") == "shutdown":
        print(json.dumps({"ok": True}), flush=True)
        break
    if mode == "hang":
        time.sleep(30)
    if mode == "die_on_request":
        sys.exit(3)
    out = req["out"]
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(22050)
        wav.writeframes(b"\x10\x10" * 11025)
    print(json.dumps({"ok": True, "seconds": 0.5, "gen_s": 0.01}),
          flush=True)
'''


class CountingPiper(tts.NullBackend):
    name = "piper"

    def __init__(self, config=None):
        super().__init__(config)
        self.calls = 0

    def synthesize(self, text, wav_path):
        self.calls += 1
        return super().synthesize(text, wav_path)


def _config(tmp, mode="ok", timeout=5, cooldown=60):
    worker = os.path.join(tmp, "fake_worker.py")
    with open(worker, "w", encoding="utf-8") as fh:
        fh.write(FAKE_WORKER)
    ref = os.path.join(tmp, "ref.wav")
    with wave.open(ref, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(22050)
        wav.writeframes(b"\x10\x10" * 22050)
    count = os.path.join(tmp, "spawns.txt")
    os.environ["FAKE_VOXCPM_MODE"] = mode
    os.environ["FAKE_VOXCPM_COUNT"] = count
    return {"voice_cache_dir": os.path.join(tmp, "cache"),
            "voxcpm_enabled": True,
            "voxcpm_python": sys.executable,
            "voxcpm_worker": worker,
            "voxcpm_ref": ref,
            "voxcpm_timeout_s": timeout,
            "voxcpm_restart_cooldown_s": cooldown}, count


def _speaker(cfg, backend):
    sp = tts.Speaker(backend=backend, config=cfg)
    played = []
    sp._play = lambda path, seconds: played.append((path, seconds)) or True
    return sp, played


def _wait_ready(cfg, seconds=10):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if tts.voxcpm_status(cfg)["ready"]:
            return True
        time.sleep(0.05)
    return False


def _spawns(count):
    try:
        with open(count, encoding="utf-8") as fh:
            return len(fh.read().splitlines())
    except OSError:
        return 0


def test_ready_worker_synthesizes_dynamic_phrase():
    with tempfile.TemporaryDirectory() as tmp:
        cfg, _count = _config(tmp)
        try:
            assert tts.start_voxcpm_warmup(cfg)
            assert _wait_ready(cfg)
            backend = CountingPiper()
            sp, played = _speaker(cfg, backend)
            assert sp.speak("هفتح كروم دلوقتي يا ريس", block=True)
            assert sp.last_source == "voxcpm"
            assert backend.calls == 0
            assert played
            assert tts.tts_status(cfg)["chosen"] == "voxcpm"
        finally:
            tts.shutdown_voxcpm_workers()


def test_cache_still_beats_ready_worker():
    with tempfile.TemporaryDirectory() as tmp:
        cfg, _count = _config(tmp)
        try:
            os.makedirs(cfg["voice_cache_dir"])
            cached = os.path.join(cfg["voice_cache_dir"],
                                  tts.cache_filename("خلاص، لغيت."))
            with wave.open(cached, "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(22050)
                wav.writeframes(b"\x10\x10" * 11025)
            assert tts.start_voxcpm_warmup(cfg)
            assert _wait_ready(cfg)
            sp, played = _speaker(cfg, CountingPiper())
            assert sp.speak("خلاص، لغيت.", block=True)
            assert sp.last_source == "cache"
            assert played[0][0] == cached
        finally:
            tts.shutdown_voxcpm_workers()


def test_warming_worker_never_blocks_piper():
    with tempfile.TemporaryDirectory() as tmp:
        cfg, _count = _config(tmp, mode="slow_ready")
        try:
            backend = CountingPiper()
            sp, _played = _speaker(cfg, backend)   # spawns warming worker
            t0 = time.time()
            assert sp.speak("هفتح كروم دلوقتي يا ريس", block=True)
            assert time.time() - t0 < 5            # did not wait 30 s
            assert sp.last_source == "piper"
            assert backend.calls == 1
            status = tts.voxcpm_status(cfg)
            assert status["warming"] and not status["ready"]
            assert tts.tts_status(cfg)["chosen"] != "voxcpm"
        finally:
            tts.shutdown_voxcpm_workers()


def test_crashing_worker_restarts_once_then_parks():
    with tempfile.TemporaryDirectory() as tmp:
        cfg, count = _config(tmp, mode="crash", cooldown=60)
        try:
            backend = CountingPiper()
            sp, _played = _speaker(cfg, backend)
            assert sp.speak("هفتح كروم دلوقتي يا ريس", block=True)
            assert sp.last_source == "piper"
            deadline = time.time() + 10
            while time.time() < deadline and _spawns(count) < 2:
                time.sleep(0.05)
            time.sleep(0.5)      # a third spawn would be a restart loop
            assert _spawns(count) == 2     # initial + exactly one restart
            assert tts.voxcpm_status(cfg)["parked"]
            assert sp.speak("تمام يا ريس هفتح كروم", block=True)
            assert sp.last_source == "piper"
            assert _spawns(count) == 2     # parked: no respawn per reply
        finally:
            tts.shutdown_voxcpm_workers()


def test_hanging_worker_times_out_to_piper():
    with tempfile.TemporaryDirectory() as tmp:
        cfg, _count = _config(tmp, mode="hang", timeout=1)
        try:
            assert tts.start_voxcpm_warmup(cfg)
            assert _wait_ready(cfg)
            backend = CountingPiper()
            sp, _played = _speaker(cfg, backend)
            t0 = time.time()
            assert sp.speak("هفتح كروم دلوقتي يا ريس", block=True)
            assert 1 <= time.time() - t0 < 8
            assert sp.last_source == "piper"
            assert backend.calls == 1
        finally:
            tts.shutdown_voxcpm_workers()


def test_disabled_and_missing_paths_are_honest():
    cfg = {"voxcpm_enabled": False}
    assert tts.voxcpm_status(cfg)["enabled"] is False
    assert tts.VoxCpmBackend(cfg).available() is False
    cfg = {"voxcpm_enabled": True, "voxcpm_python": "/nope/python",
           "voxcpm_worker": "/nope/worker.py", "voxcpm_ref": "/nope.wav"}
    backend = tts.VoxCpmBackend(cfg)
    assert backend.available() is False
    assert "paths missing" in backend.reason()
    assert backend.synthesize("تمام", "/tmp/x.wav") is None


def test_respell_egyptian():
    assert tts.respell_egyptian("تمام يا ريس") == "تمّام يا ريّس"
    assert tts.respell_egyptian("مسمعتش التأكيد") == "ما سمعتش التأكيد"
    assert tts.respell_egyptian("شغلت الواي فاي") == "شغّلت الواي فاي"
    # Unknown words / names / numbers untouched.
    assert tts.respell_egyptian("فتحت كروم 48") == "فتحت كروم 48"


if __name__ == "__main__":
    test_ready_worker_synthesizes_dynamic_phrase()
    test_cache_still_beats_ready_worker()
    test_warming_worker_never_blocks_piper()
    test_crashing_worker_restarts_once_then_parks()
    test_hanging_worker_times_out_to_piper()
    test_disabled_and_missing_paths_are_honest()
    test_respell_egyptian()
    print("tts voxcpm-worker tests PASS")
