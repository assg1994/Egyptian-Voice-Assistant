"""P0 Phase 2 tests: warm STT engine, confidence/re-ask, Egyptian number
normalization, hotword consent, level/gain, retention/redaction.

Plain-python style like the other test files. faster-whisper and
ctranslate2 are stubbed via sys.modules BEFORE any engine runs, so no
model is downloaded and no GPU is touched: engine behaviour (caching,
partials, confidence maths, gain) is measured against the stub, while
normalize/retention/level maths run for real.
"""
import os
import sys
import tempfile
import time
import types
from datetime import date
from pathlib import Path

sys.path.insert(0, ".")

import numpy as np

# --------------------------------------------------------------------------
# Stub faster_whisper + ctranslate2 (must precede engine use).
# --------------------------------------------------------------------------
class FakeSegment:
    def __init__(self, start, end, text, avg_logprob=-0.1, no_speech_prob=0.01):
        self.start, self.end, self.text = start, end, text
        self.avg_logprob, self.no_speech_prob = avg_logprob, no_speech_prob


class FakeInfo:
    def __init__(self, language="ar", language_probability=0.98):
        self.language = language
        self.language_probability = language_probability


class FakeWhisperModel:
    constructions = []      # (model_size, device, compute_type)
    transcribe_calls = []   # dicts: audio_len, peak, initial_prompt, language
    fail_devices = set()
    segments_spec = []      # list[FakeSegment] or callable(audio_len)->list
    info = FakeInfo()

    def __init__(self, model_size, device=None, compute_type=None):
        type(self).constructions.append((model_size, device, compute_type))
        if device in type(self).fail_devices:
            raise RuntimeError("stub: %s unavailable" % device)
        self.device = device

    def transcribe(self, audio, language=None, initial_prompt=None,
                   vad_filter=None, **kwargs):
        arr = np.asarray(audio, dtype=np.float32)
        type(self).transcribe_calls.append({
            "audio_len": int(arr.size),
            "peak": float(np.max(np.abs(arr))) if arr.size else 0.0,
            "initial_prompt": initial_prompt,
            "language": language,
            "vad_filter": vad_filter,
        })
        spec = type(self).segments_spec
        segments = spec(int(arr.size)) if callable(spec) else list(spec)
        return (s for s in segments), type(self).info


_fake_fw = types.ModuleType("faster_whisper")
_fake_fw.WhisperModel = FakeWhisperModel
sys.modules["faster_whisper"] = _fake_fw

_cuda = {"count": 1}
_fake_ct2 = types.ModuleType("ctranslate2")
_fake_ct2.get_cuda_device_count = lambda: _cuda["count"]
sys.modules["ctranslate2"] = _fake_ct2

from voice_assistant import stt
from voice_assistant.normalize import (HotwordStore, normalize_for_planner,
                                       normalize_numbers)
from voice_assistant.retention import RetentionPolicy, redact

LOUD = (0.5 * np.sin(np.linspace(0, 50, 16000))).astype(np.float32)


def reset_stub(segments=None, info=None, cuda=1, fail_devices=()):
    FakeWhisperModel.constructions = []
    FakeWhisperModel.transcribe_calls = []
    FakeWhisperModel.fail_devices = set(fail_devices)
    FakeWhisperModel.segments_spec = segments if segments is not None else [
        FakeSegment(0.0, 1.0, "افتح جوجل")]
    FakeWhisperModel.info = info or FakeInfo()
    _cuda["count"] = cuda
    stt.clear_engine_cache()


# --------------------------------------------------------------------------
def test_engine_warm_cache_and_gpu_first():
    reset_stub(cuda=1)
    engine = stt.get_engine("small")
    assert stt.get_engine("small") is engine          # cached, same object
    r1 = engine.transcribe(LOUD)
    r2 = engine.transcribe(LOUD)
    assert len(FakeWhisperModel.constructions) == 1, FakeWhisperModel.constructions
    assert FakeWhisperModel.constructions[0] == ("small", "cuda", "float16")
    assert r1["device"] == "cuda" and r1["text"] == "افتح جوجل"
    assert r2["text"] == "افتح جوجل"
    # module-level transcribe() reuses the same warm engine
    r3 = stt.transcribe(LOUD, "small")
    assert len(FakeWhisperModel.constructions) == 1
    assert r3["language"] == "ar" and r3["language_probability"] == 0.98
    # warmup loads once, silent transcribe runs, second warmup is free
    reset_stub(cuda=0)
    engine = stt.WhisperEngine("tiny")
    report = engine.warmup()
    assert report["device"] == "cpu" and report["silent_ok"] is True
    engine.warmup()
    assert len(FakeWhisperModel.constructions) == 1
    assert FakeWhisperModel.constructions[0] == ("tiny", "cpu", "int8")
    print("engine warm-cache + GPU-first/CPU-fallback OK")


def test_gpu_failure_falls_back_to_cpu():
    reset_stub(cuda=1, fail_devices={"cuda"})
    engine = stt.WhisperEngine("small")
    result = engine.transcribe(LOUD)
    assert result["device"] == "cpu"
    assert [c[1] for c in FakeWhisperModel.constructions] == ["cuda", "cpu"]
    print("gpu-failure cpu fallback OK")


def test_partial_callback_and_hotword_prompt():
    reset_stub(segments=[FakeSegment(0.0, 1.0, "افتح جوجل"),
                         FakeSegment(1.0, 2.5, "ودور عن سعر الدولار")])
    partials = []
    engine = stt.WhisperEngine("small", hotwords=["يا مساعد", "سعر الدولار"])
    result = engine.transcribe(LOUD, partial_callback=partials.append)
    assert partials == ["افتح جوجل", "افتح جوجل ودور عن سعر الدولار"], partials
    assert result["text"] == "افتح جوجل ودور عن سعر الدولار"
    prompt = FakeWhisperModel.transcribe_calls[-1]["initial_prompt"]
    assert "يا مساعد" in prompt and "سعر الدولار" in prompt, prompt
    assert len(result["segments"]) == 2
    seg = result["segments"][0]
    assert seg["start"] == 0.0 and seg["end"] == 1.0 and seg["confidence"] > 0.8
    print("partial callback + hotword prompt OK")


def test_confidence_and_reask():
    # high confidence: exp(-0.1) * (1-0.01) ~= 0.896
    assert abs(stt.segment_confidence(-0.1, 0.01) - 0.896) < 0.01
    assert stt.segment_confidence(None, None) == 0.0
    reset_stub(segments=[FakeSegment(0, 1, "افتح جوجل", -0.1, 0.01)])
    result = stt.WhisperEngine("small").transcribe(LOUD)
    assert result["mean_confidence"] > 0.55 and result["low_confidence"] is False
    assert stt.needs_reask(result) is False
    assert result["needs_reask"] is False

    # low segment confidence -> re-ask with the Egyptian prompt
    reset_stub(segments=[FakeSegment(0, 1, "افتح قوقل", -1.2, 0.4)])
    result = stt.WhisperEngine("small").transcribe(LOUD)
    assert result["low_confidence"] is True and stt.needs_reask(result) is True
    assert stt.reask_prompt_ar(result) == "سمعتك بتقول: «افتح قوقل» صح؟"

    # confident segments but unsure language -> still low
    reset_stub(segments=[FakeSegment(0, 1, "افتح جوجل", -0.05, 0.0)],
               info=FakeInfo("ar", 0.5))
    result = stt.WhisperEngine("small").transcribe(LOUD)
    assert result["low_confidence"] is True and stt.needs_reask(result) is True
    # tunable thresholds: relax them and the same result passes
    assert stt.needs_reask(result, threshold=0.4, language_threshold=0.4) is False

    # nothing heard -> re-ask / quiet prompt
    reset_stub(segments=[])
    result = stt.WhisperEngine("small").transcribe(LOUD)
    assert result["text"] == "" and result["mean_confidence"] == 0.0
    assert stt.needs_reask(result) is True
    assert "مش سامعك كويس" in stt.reask_prompt_ar(result)
    print("confidence + re-ask OK")


def test_streaming_partials():
    def spec(audio_len):
        if audio_len <= 8000:
            return [FakeSegment(0, 0.5, "افتح")]
        return [FakeSegment(0, 1.0, "افتح جوجل")]
    reset_stub(segments=spec)
    engine = stt.WhisperEngine("small")
    chunks = [LOUD[:8000], LOUD[:8000], np.zeros(0, dtype=np.float32)]
    partials = list(engine.transcribe_streaming(chunks))
    assert partials == ["افتح", "افتح جوجل"], partials
    # honest re-transcribe: buffer grew 8000 -> 16000
    lens = [c["audio_len"] for c in FakeWhisperModel.transcribe_calls]
    assert lens == [8000, 16000], lens
    print("streaming partials (buffer re-transcribe) OK")


def test_level_and_gain():
    level = stt.analyze_level(LOUD)
    assert abs(level["peak_dbfs"] - (-6.02)) < 0.1, level
    assert level["too_quiet"] is False and level["clipping"] is False
    assert level["duration_seconds"] == 1.0

    quiet = (0.001 * np.ones(16000)).astype(np.float32)   # peak -60 dBFS
    level = stt.analyze_level(quiet)
    assert level["too_quiet"] is True and level["peak_dbfs"] < -35
    assert "مش سامعك كويس" in stt.quiet_prompt_ar()

    clipped = np.ones(16000, dtype=np.float32)
    assert stt.analyze_level(clipped)["clipping"] is True
    assert stt.analyze_level(np.zeros(0, dtype=np.float32))["too_quiet"] is True

    # gain: 0.1 peak (-20 dBFS) -> +17 dB lands on -3 dBFS target
    arr = (0.1 * np.ones(1600)).astype(np.float32)
    gained, applied = stt.auto_gain(arr)
    assert abs(applied - 17.0) < 0.1, applied
    assert abs(stt.analyze_level(gained)["peak_dbfs"] - (-3.0)) < 0.1
    assert float(np.max(np.abs(arr))) == np.float32(0.1)  # input untouched
    # capped: near-silence gets max_gain_db, not infinite boost
    _g, applied = stt.auto_gain(quiet)
    assert applied == 18.0
    # boost-only: audio already above target unchanged (never attenuated)
    loud = (0.9 * np.ones(1600)).astype(np.float32)       # peak ~-0.9 dBFS
    _g, applied = stt.auto_gain(loud)
    assert applied == 0.0
    # ...while -6 dBFS peaks are boosted the remaining ~3 dB to target
    _g, applied = stt.auto_gain(LOUD)
    assert abs(applied - 3.02) < 0.1, applied

    # engine auto-gains quiet input and reports original level + gain
    reset_stub()
    result = stt.WhisperEngine("small").transcribe(
        (0.01 * np.ones(16000)).astype(np.float32))       # peak -40 dBFS
    assert result["level"]["too_quiet"] is True
    assert result["gain_db"] == 18.0
    assert FakeWhisperModel.transcribe_calls[-1]["peak"] > 0.05
    print("level/gain OK")


def test_normalize_numbers():
    cases = {
        "واحد": "1", "اتنين": "2", "عشرة": "10", "حداشر": "11",
        "تسعتاشر": "19", "عشرين": "20", "تسعين": "90",
        "خمسه وعشرين": "25", "خمسة وعشرين": "25", "عشرين وخمسه": "25",
        "ميه": "100", "ميتين وخمسين": "250", "ربعميه": "400",
        "خمسميت": "500", "خمسميه": "500", "ستميه": "600",
        "سبعميه": "700", "تمنميه": "800", "تسعميه": "900",
        "الف": "1000", "ألفين": "2000", "تلات آلاف": "3000",
        "عشرين ألف": "20000", "ألف وخمسميه": "1500", "مليون": "1000000",
        "ميه وخمسه وعشرين": "125", "واحد وعشرين": "21",
        "٥٠٠ جنيه": "500 جنيه", "٢٥": "25",
        "خمسين في المية": "50%", "خمسة ونص": "5.5", "ألف ونص": "1500",
        "خمسة ستة": "5 6",                      # a list, not a compound
        "كل واحد": "كل واحد",                    # pronoun, kept
        "واحد من صحابي": "واحد من صحابي",        # pronoun, kept
        "عايز خمسميت جنيه": "عايز 500 جنيه",
    }
    for src, expected in cases.items():
        got = normalize_numbers(src)
        assert got == expected, (src, got, expected)
    print("normalize_numbers OK (%d cases)" % len(cases))


def test_normalize_for_planner():
    today = date(2026, 12, 17)
    cases = {
        "خمسميت جنيه": "500 EGP",
        "خمسميت جنيها": "500 EGP",
        "500 دولار": "500 USD",
        "$500": "500 USD",
        "ميتين يورو": "200 EUR",
        "النهارده": "النهارده (2026-12-17)",
        "بكره": "بكره (2026-12-18)",
        "امبارح": "امبارح (2026-12-16)",
        "بعد بكره": "بعد بكره (2026-12-19)",
        "الساعة سبعة": "الساعة 7:00",
        "الساعة سبعة ونص": "الساعة 7:30",
        "الساعة سبعة وربع": "الساعة 7:15",
        "الساعة سبعة إلا ربع": "الساعة 6:45",
        "الساعة سبعة بالليل": "الساعة 19:00",
        "الساعة ٧": "الساعة 7:00",
        "الساعة سبعة ونص هات خمسميت جنيه بكره":
            "الساعة 7:30 هات 500 EGP بكره (2026-12-18)",
        # definite currency nouns are NOT units: never الUSD / الEGP
        "دور عن سعر الدولار النهارده":
            "دور عن سعر الدولار النهارده (2026-12-17)",
        "سعر الجنيه": "سعر الجنيه",
    }
    for src, expected in cases.items():
        got = normalize_for_planner(src, today=today)
        assert got == expected, (src, got, expected)
    print("normalize_for_planner OK (%d cases)" % len(cases))


def test_hotword_store_consent():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "hotwords.json"
        store = HotwordStore(path)
        assert store.consent is False
        for seed in ("يا مساعد", "سعر الدولار", "يوتيوب", "جوجل",
                     "لينكدإن", "جيتهاب"):
            assert seed in store.terms, seed
        assert "يا مساعد" in store.prompt_terms()
        # learning without consent is a no-op
        assert store.learn("قوقل", "جوجل") is False
        assert store.apply_corrections("افتح قوقل") == "افتح قوقل"
        # with consent it learns, applies, and persists
        store.set_consent(True)
        assert store.learn("قوقل", "جوجل") is True
        assert store.apply_corrections("افتح قوقل") == "افتح جوجل"
        assert store.add_term("واتساب") is True
        assert store.add_term("واتساب") is False
        reloaded = HotwordStore(path)
        assert reloaded.consent is True
        assert reloaded.corrections == {"قوقل": "جوجل"}
        assert "واتساب" in reloaded.terms
        assert reloaded.remove_term("واتساب") is True
        # atomic save leaves no temp files behind
        assert [p.name for p in Path(tmp).iterdir()] == ["hotwords.json"]
        # engine uses the store: prompt terms + corrections on output
        reset_stub(segments=[FakeSegment(0, 1, "افتح قوقل")])
        result = stt.WhisperEngine("small", hotwords=reloaded).transcribe(LOUD)
        assert result["text"] == "افتح جوجل" and result["raw_text"] == "افتح قوقل"
        assert "جوجل" in FakeWhisperModel.transcribe_calls[-1]["initial_prompt"]
    print("hotword store consent OK")


def _write(path, size=100, age_days=0):
    path.write_bytes(b"x" * size)
    if age_days:
        old = time.time() - age_days * 86400
        os.utime(path, (old, old))
    return path


def test_retention_inventory_and_cleanup():
    with tempfile.TemporaryDirectory() as tmp:
        rec, logs = Path(tmp) / "rec", Path(tmp) / "logs"
        rec.mkdir(); logs.mkdir()
        _write(rec / "mic-test-old.wav", 100, age_days=10)
        _write(rec / "live-test-new.wav", 100)
        _write(rec / "tmp123.wav", 100, age_days=9)
        _write(rec / "precious.wav", 100, age_days=365)   # not generated
        _write(rec / "notes.txt", 50, age_days=365)
        _write(logs / "actions.jsonl", 200)
        policy = RetentionPolicy(rec, logs, max_age_days=7, max_total_mb=200)

        inv = policy.inventory()
        assert inv["recordings"]["count"] == 5
        assert inv["recordings"]["generated_count"] == 3
        assert inv["recordings"]["oldest_age_days"] > 300
        assert inv["logs"]["count"] == 1
        assert len(list(rec.iterdir())) == 5              # nothing deleted

        dry = policy.cleanup()                            # dry-run default
        assert dry["dry_run"] is True and dry["deleted"] == []
        assert sorted(dry["would_delete"]) == ["mic-test-old.wav", "tmp123.wav"]
        assert (rec / "mic-test-old.wav").exists()

        real = policy.cleanup(dry_run=False)
        assert sorted(real["deleted"]) == ["mic-test-old.wav", "tmp123.wav"]
        assert real["bytes_freed"] == 200
        assert (rec / "precious.wav").exists()            # never touched
        assert (rec / "notes.txt").exists()
        assert (rec / "live-test-new.wav").exists()
    print("retention inventory/cleanup OK")


def test_retention_size_cap_oldest_first():
    with tempfile.TemporaryDirectory() as tmp:
        rec, logs = Path(tmp) / "rec", Path(tmp) / "logs"
        rec.mkdir(); logs.mkdir()
        for name, age in (("mic-test-a.wav", 3), ("mic-test-b.wav", 2),
                          ("mic-test-c.wav", 1)):
            _write(rec / name, 100_000, age_days=age)
        _write(rec / "precious.wav", 500_000, age_days=3)
        policy = RetentionPolicy(rec, logs, max_age_days=365,
                                 max_total_mb=0.15)       # ~157KB cap
        report = policy.cleanup(dry_run=False)
        assert report["deleted"] == ["mic-test-a.wav", "mic-test-b.wav"], report
        assert (rec / "mic-test-c.wav").exists()
        assert (rec / "precious.wav").exists()            # cap ignores it
    print("retention size-cap oldest-first OK")


def test_retention_wipe_and_rotation():
    with tempfile.TemporaryDirectory() as tmp:
        rec, logs = Path(tmp) / "rec", Path(tmp) / "logs"
        rec.mkdir(); logs.mkdir()
        _write(rec / "mic-test-1.wav", 100)
        _write(rec / "precious.wav", 100)
        _write(logs / "app.log", 100)
        _write(logs / "actions.jsonl", 100)
        _write(logs / "keep.txt", 100)
        policy = RetentionPolicy(rec, logs, log_max_mb=0.0001, log_keep=2)

        refused = policy.wipe_all()                       # no confirm
        assert refused["wiped"] is False
        assert (rec / "mic-test-1.wav").exists()
        wiped = policy.wipe_all(confirm=True)
        assert wiped["deleted_recordings"] == ["mic-test-1.wav"]
        assert sorted(wiped["deleted_logs"]) == ["actions.jsonl", "app.log"]
        assert (rec / "precious.wav").exists()
        assert (logs / "keep.txt").exists()

        # rotation: cap ~104 bytes, keep 2 backups
        log = logs / "app.log"
        for marker in ("first", "second", "third"):
            log.write_bytes((marker * 100).encode())      # > cap
            report = policy.rotate_log(log)
            assert report["rotated"] is True, report
            assert log.read_bytes() == b""                 # fresh log
        assert b"third" in (logs / "app.log.1").read_bytes()
        assert b"second" in (logs / "app.log.2").read_bytes()
        assert not (logs / "app.log.3").exists()          # oldest dropped
        log.write_bytes(b"small")
        assert policy.rotate_log(log)["rotated"] is False
        try:
            policy.rotate_log(Path(tmp) / "outside.log")
            raise AssertionError("outside path must be refused")
        except ValueError:
            pass
    print("retention wipe/rotation OK")


def test_redact():
    assert redact("ابعت ل ahmed@example.com بسرعة") == "ابعت ل [email] بسرعة"
    assert redact("كلمني على 01001234567") == "كلمني على [phone]"
    assert redact("رقمي +20 100 123 4567") == "رقمي [phone]"
    out = redact("الباسورد بتاعي hunter2secret")
    assert "hunter2secret" not in out and "[redacted]" in out, out
    assert "hunter2" not in redact("password: hunter2")
    assert "sk-" not in redact("api_key=sk-abcdefgh12345678")
    assert "abc.def" not in redact("Bearer abc.def.ghi")
    assert redact("كارت 1234 5678 9012 3456") == "كارت [number]"
    assert redact("حساب 123456789012") == "حساب [number]"
    # ordinary numbers and dates survive
    safe = "500 جنيه سنة 2026 يوم 2026-12-17 الساعة 7:30"
    assert redact(safe) == safe
    print("redact OK")


def test_normalize_retention_numpy_free():
    root = Path(__file__).resolve().parent.parent / "voice_assistant"
    for name in ("normalize.py", "retention.py"):
        src = (root / name).read_text(encoding="utf-8")
        assert "import numpy" not in src and "from numpy" not in src, name
    print("normalize/retention numpy-free OK")


if __name__ == "__main__":
    test_engine_warm_cache_and_gpu_first()
    test_gpu_failure_falls_back_to_cpu()
    test_partial_callback_and_hotword_prompt()
    test_confidence_and_reask()
    test_streaming_partials()
    test_level_and_gain()
    test_normalize_numbers()
    test_normalize_for_planner()
    test_hotword_store_consent()
    test_retention_inventory_and_cleanup()
    test_retention_size_cap_oldest_first()
    test_retention_wipe_and_rotation()
    test_redact()
    test_normalize_retention_numpy_free()
    print("ALL P0 STT TESTS PASS")
