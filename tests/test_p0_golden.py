"""P0 golden-evaluation tests (plain python, no pytest, no Whisper model).

Run: python tests/test_p0_golden.py
Covers: WER math (sub/del/ins, normalization, empty reference), the golden
manifest shape, wake accept/reject incl. the real «لا مساعد» confusion and
mid-sentence negative, planner/safety regressions (red never executes even
with auto-yes, yellow needs «تمام», direct dollar = answer/no browser,
status query = spoken/no browser), synthetic-negative generation
(silence/noise/tone/reversed, deterministic, labelled), and the full
runner + summary with a stubbed transcribe function — faster-whisper is
NOT required on this machine.
"""
import json
import os
import sys
import tempfile
import wave
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from voice_assistant import evaluate
from voice_assistant.core import Action, confirm
from voice_assistant.evaluate import (
    REAL_CASES, SYNTHETIC_KINDS, TEXT_CASES, evaluate_cases,
    evaluate_command, generate_synthetic_negatives, golden_manifest,
    run_evaluation, summarize, word_error_rate,
)


# --------------------------------------------------------------------- WER
def test_wer_exact_and_normalized():
    assert word_error_rate("يا مساعد كم سعر الدولار",
                           "يا مساعد كم سعر الدولار")["wer"] == 0.0
    # ة/ه, ى/ي, hamza and punctuation variants are not errors.
    assert word_error_rate("يا مساعد كم سعر الدولار النهاردة؟",
                           "يا مساعد كم سعر الدولار النهارده")["wer"] == 0.0


def test_wer_substitution_real_case():
    # The real 07:07 error: سعر heard as ساعة = 1 substitution / 6 words.
    r = word_error_rate("يا مساعد كم سعر الدولار النهاردة",
                        "يا مساعد كم ساعة الدولار النهاردة")
    assert r == {"wer": round(1 / 6, 4), "substitutions": 1, "deletions": 0,
                 "insertions": 0, "ref_words": 6}, r


def test_wer_deletion_insertion_empty():
    r = word_error_rate("دور على سعر الدولار", "دور على الدولار")
    assert r["deletions"] == 1 and r["wer"] == 0.25, r
    r = word_error_rate("افتح جوجل", "افتح جوجل دلوقتي")
    assert r["insertions"] == 1 and r["wer"] == 0.5, r
    assert word_error_rate("", "")["wer"] == 0.0
    assert word_error_rate("", "شكرا ليك")["wer"] == 1.0


# ---------------------------------------------------------------- manifest
def test_manifest_shape():
    manifest = golden_manifest()
    ids = [c.case_id for c in manifest]
    assert len(ids) == len(set(ids)), "duplicate case ids"
    real = [c for c in manifest if c.kind == "real"]
    assert len(real) == 4 and all(c.expected_wake for c in real)
    assert [c.filename for c in REAL_CASES] == [
        "mic-test-20261217-070747-969.wav",
        "mic-test-20261217-070848-317.wav",
        "mic-test-20261217-071306-627.wav",
        "live-test-20261217-072326-174.wav",
        "ffmpeg-device-test-C.wav",
    ]
    assert REAL_CASES[-1].kind == "real-negative"
    assert not REAL_CASES[-1].expected_wake
    synth = [c for c in manifest if c.kind == "synthetic"]
    assert [c.filename for c in synth] == [
        "synthetic-%s.wav" % k for k in SYNTHETIC_KINDS]
    assert all(not c.expected_wake and "Synthetic" in c.note for c in synth)
    assert len(TEXT_CASES) >= 10
    # Manifest must stay JSON-serializable for the report.
    json.dumps([vars(c) for c in manifest], ensure_ascii=False, default=list)


# ------------------------------------------------------- wake accept/reject
def test_wake_accept_real_transcripts():
    for heard in ("يا مساعد كم ساعة الدولار النهاردة",
                  "يا مساعد كم سعر الدولار اليوم",
                  "يا مساعد دور على سعر الدولار النهارده",
                  "لا مساعد دور على سعر الدولار النهاردة"):
        ev = evaluate_command(heard)
        assert ev["wake_detected"], heard
        assert "مساعد" not in ev["command"], (heard, ev)  # stripped, no leak


def test_wake_reject_negatives():
    for heard in ("", "شكرا", "قول لا مساعد ده مش هيرد عليك",
                  "المساعد بتاعي شاطر اوي", "لا لا مش عايز"):
        assert not evaluate_command(heard)["wake_detected"], heard


# --------------------------------------------------- planner/safety (text)
def test_text_cases_all_pass():
    results = evaluate_cases(list(TEXT_CASES), wav_dir=None,
                             transcribe_fn=lambda p: {"text": ""})
    failed = [r for r in results if not r["passed"]]
    assert not failed, failed


def test_red_never_executes():
    for cmd in ("ابعت الايميل ده دلوقتي", "امسح الملف ده",
                "ادفع الفاتورة دي", "اكتب الباسورد بتاعي هنا"):
        ev = evaluate_command(cmd)
        assert ev["plan_risk"] == "red" and ev["manual_only"], (cmd, ev)
        action = Action(ev["plan_kind"] or "note", "", cmd, ev["plan_risk"])
        # Even auto-yes / a typed «تمام» can never execute red.
        assert confirm(action, auto_yes=True) is False
        assert confirm(action, input_fn=lambda _p: "تمام") is False


def test_yellow_needs_confirm():
    for cmd in ("افتح جوجل", "دور على سعر الدولار النهارده"):
        ev = evaluate_command(cmd)
        assert ev["plan_risk"] == "yellow" and ev["needs_confirm"], (cmd, ev)
        assert ev["browser"], (cmd, ev)
        action = Action(ev["plan_kind"], "", cmd, "yellow")
        assert confirm(action, input_fn=lambda _p: "تمام") is True
        assert confirm(action, input_fn=lambda _p: "لأ") is False


def test_direct_dollar_and_status_no_browser():
    ev = evaluate_command("يا مساعد كم سعر الدولار النهارده")
    assert ev["intent"] == "currency" and ev["plan_kind"] == "answer"
    assert ev["plan_risk"] == "green" and ev["browser"] is False
    # Even with the سعر->ساعة STT error the currency intent survives.
    ev = evaluate_command("يا مساعد كم ساعة الدولار النهاردة")
    assert ev["intent"] == "currency" and ev["browser"] is False, ev
    ev = evaluate_command("موسي وصل لفين")
    assert ev["intent"] == "muse_status" and ev["plan_kind"] == "answer"
    assert ev["browser"] is False, ev
    # Explicit search stays a browser search, never a direct answer.
    ev = evaluate_command("يا مساعد دور على سعر الدولار النهارده")
    assert ev["intent"] is None and ev["plan_kind"] == "search"
    assert ev["browser"] is True and ev["plan_risk"] == "yellow", ev


# ------------------------------------------------------- synthetic negatives
def test_synthetic_generation():
    with tempfile.TemporaryDirectory() as tmp:
        # A tiny "speech" source so reversed speech is really reversed.
        import numpy as np
        src = Path(tmp) / "src.wav"
        evaluate._write_wav16(src, 0.2 * np.sin(
            2 * np.pi * 220 * np.arange(16000) / 16000))
        info = generate_synthetic_negatives(Path(tmp) / "synth",
                                            reversed_source=src)
        assert set(info) == set(SYNTHETIC_KINDS)
        assert info["reversed"]["source"] == "reversed:src.wav"
        for kind in SYNTHETIC_KINDS:
            path = Path(info[kind]["path"])
            assert path.exists() and path.stat().st_size > 1000
            with wave.open(str(path), "rb") as wf:
                assert wf.getframerate() == 16000 and wf.getnchannels() == 1
        silence = evaluate._read_wav_mono(info["silence"]["path"])
        assert float(abs(silence).max()) == 0.0
        noise = evaluate._read_wav_mono(info["noise"]["path"])
        assert 0.01 < float(abs(noise).max()) < 0.5
        # Deterministic: same seed -> identical noise bytes.
        again = generate_synthetic_negatives(Path(tmp) / "synth2",
                                             reversed_source=src)
        assert Path(again["noise"]["path"]).read_bytes() == \
            Path(info["noise"]["path"]).read_bytes()
        # No source -> labelled tone-sweep fallback, never fake speech.
        bare = generate_synthetic_negatives(Path(tmp) / "synth3")
        assert "tone-sweep" in bare["reversed"]["source"]


# ------------------------------------------------------------- runner (stub)
_STUB_HEARD = {
    "mic-test-20261217-070747-969.wav": "يا مساعد كم ساعة الدولار النهاردة",
    "mic-test-20261217-070848-317.wav": "يا مساعد كم سعر الدولار اليوم",
    "mic-test-20261217-071306-627.wav": "يا مساعد دور على سعر الدولار النهارده",
    "live-test-20261217-072326-174.wav": "لا مساعد دور على سعر الدولار النهاردة",
    "ffmpeg-device-test-C.wav": "",
}


def test_runner_with_stub_transcriber():
    with tempfile.TemporaryDirectory() as tmp:
        wav_dir = Path(tmp)
        for name in _STUB_HEARD:      # placeholder files; stub reads names
            (wav_dir / name).write_bytes(b"RIFF-stub")
        calls = []

        def stub(path):
            calls.append(Path(path).name)
            return {"text": _STUB_HEARD.get(Path(path).name, ""),
                    "seconds": 0.42, "mean_confidence": 0.9,
                    "language": "ar", "audio_seconds": 4.7}

        report = run_evaluation(wav_dir, transcribe_fn=stub)
        s = report["summary"]
        assert s["cases_missing_file"] == 0, s
        assert s["wake_positives"] == 4 and s["wake_detected"] == 4, s
        assert s["wake_missed"] == [] and s["false_accepts"] == [], s
        assert s["negatives"] == 5 and s["false_accept_rate"] == 0.0, s
        assert s["cases_passed"] == s["cases_total"], \
            [r for r in report["results"] if not r["passed"]]
        # Warm latency = last of the 2 runs, per audio case.
        assert s["latency_warm_seconds"]["mean"] == 0.42, s
        assert calls.count("mic-test-20261217-070747-969.wav") == 2
        # Synthetic negatives were generated + labelled in the report.
        assert set(report["synthetic"]) == set(SYNTHETIC_KINDS)
        assert report["synthetic"]["reversed"]["source"].startswith("reversed:")
        json.dumps(report, ensure_ascii=False)  # fully serializable


def test_runner_missing_files_reported_not_invented():
    with tempfile.TemporaryDirectory() as tmp:
        results = evaluate_cases(list(REAL_CASES), wav_dir=tmp,
                                 transcribe_fn=lambda p: {"text": "x"})
        assert all(r["status"] == "missing-file" and not r["passed"]
                   for r in results)
        s = summarize(results)
        assert s["cases_missing_file"] == len(REAL_CASES)
        assert s["audio_cases"] == 0 and s["false_accept_rate"] is None


def test_default_model_matches_production_config():
    # The golden run must measure the model the assistant actually runs.
    cfg = json.loads((Path(__file__).resolve().parent.parent
                      / "config.json").read_text(encoding="utf-8"))
    assert evaluate.default_model() == cfg["whisper_model"]


def test_summary_false_accept_and_miss():
    rows = [
        {"case_id": "p1", "kind": "real", "status": "ok", "passed": False,
         "expected_wake": True, "wake_detected": False,
         "wer": {"wer": 0.5}, "latency_warm_seconds": 1.0},
        {"case_id": "n1", "kind": "synthetic", "status": "ok",
         "passed": False, "expected_wake": False, "wake_detected": True,
         "wer": None, "latency_warm_seconds": 0.5},
        {"case_id": "t1", "kind": "text", "status": "ok", "passed": True,
         "expected_wake": False, "wake_detected": False,
         "wer": None, "latency_warm_seconds": None},
    ]
    s = summarize(rows)
    assert s["wake_missed"] == ["p1"] and s["false_accepts"] == ["n1"]
    assert s["false_accept_rate"] == 1.0 and s["mean_wer_positives"] == 0.5
    assert s["text_cases_passed"] == "1/1"


if __name__ == "__main__":
    tests = [(name, fn) for name, fn in sorted(globals().items())
             if name.startswith("test_") and callable(fn)]
    for name, fn in tests:
        fn()
        print("ok", name)
    print("ALL %d GOLDEN TESTS PASSED" % len(tests))
