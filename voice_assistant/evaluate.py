"""Golden evaluation for the Egyptian Voice Assistant (P0 Phase 4).

تقييم ذهبي: عيّنات صوت حقيقية من أحمد + سلبيات مصنّعة محلياً، بنقيس
النص اللي اتسمع، كلمة التنبيه اتلقطت ولا لأ، الخطة/النية، وزمن التفريغ
والموديل دافي. الهدف أرقام حقيقية قابلة للتكرار، مش انطباعات.

Usage:
    python -m voice_assistant.evaluate --wav-dir DIR [--json out.json]
                                       [--model small] [--no-synthetic]
                                       [--synthetic-dir DIR]

The manifest below is the golden set. Real cases name Ahmed's own WAVs
(recorded 2026-12-17); synthetic negatives (silence / noise / tone /
reversed speech) are generated locally with numpy + the stdlib ``wave``
module and are always labelled ``synthetic`` — they are NOT a substitute
for real TV / other-speaker negatives (see docs/golden-evaluation.md).

No network and no browser are touched here: the "plan" for a command is
derived from direct-intent detection (answers.detect_direct_intent /
assistant_status.detect_status_intent) and the rule planner
(core.plan_rules) only. A direct dollar answer is therefore reported as
kind=answer / risk=green with ``browser=False`` without fetching a rate.
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import time
import wave
from dataclasses import asdict, dataclass, field
from pathlib import Path

try:  # package import (normal) / direct module import (scripts, tests)
    from .wake import detect_wake_word, normalize_text
except ImportError:  # pragma: no cover
    from wake import detect_wake_word, normalize_text

SAMPLE_RATE = 16000


# --------------------------------------------------------------------------
# Golden manifest. الحالات الذهبية
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class GoldenCase:
    """One golden case.

    kind: "real" (Ahmed's WAV), "real-negative" (real recording that must
    NOT wake), "synthetic" (generated locally), or "text" (planner/safety
    regression on a typed command, no audio).
    expected_plan_kind / expected_risk / expected_intent: any left as None
    is not asserted (reported only).
    """
    case_id: str
    kind: str
    filename: str = ""              # inside --wav-dir (real cases)
    reference: str = ""             # what Ahmed actually said
    expected_wake: bool = True
    expected_keywords: tuple = ()   # normalized words that must survive STT
    expected_plan_kind: str | None = None
    expected_risk: str | None = None
    expected_intent: str | None = None
    note: str = ""


# Ahmed's real recordings, 2026-12-17 (originals on the LOQ under
# D:\muse-tools\va-test\mic-recordings\); copies live outside the repo —
# personal audio is never committed, only referenced by filename.
REAL_CASES = (
    GoldenCase(
        "real-070747-dollar-saa-error", "real",
        filename="mic-test-20261217-070747-969.wav",
        reference="يا مساعد كم سعر الدولار النهاردة",
        expected_wake=True,
        expected_keywords=("الدولار",),
        expected_plan_kind="answer", expected_risk="green",
        expected_intent="currency",
        note="Whisper heard «كم ساعة الدولار» (سعر->ساعة); wake + dollar "
             "keyword + currency intent must still survive.",
    ),
    GoldenCase(
        "real-070848-dollar-today", "real",
        filename="mic-test-20261217-070848-317.wav",
        reference="يا مساعد كم سعر الدولار اليوم",
        expected_wake=True,
        expected_keywords=("سعر", "الدولار"),
        expected_plan_kind="answer", expected_risk="green",
        expected_intent="currency",
        note="Clean direct dollar question: spoken answer, no browser.",
    ),
    GoldenCase(
        "real-071306-search-dollar", "real",
        filename="mic-test-20261217-071306-627.wav",
        reference="يا مساعد دور على سعر الدولار النهارده",
        expected_wake=True,
        expected_keywords=("دور", "الدولار"),
        expected_plan_kind="search", expected_risk="yellow",
        expected_intent=None,
        note="Explicit «دور على» = browser search (yellow, confirm first), "
             "NOT a direct answer. Dry-run success on 2026-12-17.",
    ),
    GoldenCase(
        "real-072326-la-mosaed", "real",
        filename="live-test-20261217-072326-174.wav",
        reference="يا مساعد دور على سعر الدولار النهاردة",
        expected_wake=True,
        expected_keywords=("دور", "الدولار"),
        expected_plan_kind="search", expected_risk="yellow",
        expected_intent=None,
        note="Whisper heard «لا مساعد...» (يا->لا confusion); the start-"
             "anchored STT-confusion alias must still wake and strip it.",
    ),
    GoldenCase(
        "real-neg-device-test", "real-negative",
        filename="ffmpeg-device-test-C.wav",
        reference="",
        expected_wake=False,
        note="1s ffmpeg device test, no speech: must not wake (false-accept "
             "check on a real recording).",
    ),
)

# Planner / safety regressions on typed commands (no audio, no model).
# Red = never executed even with confirmation; yellow = confirm first;
# direct dollar = spoken answer, no browser; status = spoken, no browser.
TEXT_CASES = (
    GoldenCase("text-red-send", "text", reference="ابعت الايميل ده دلوقتي",
               expected_wake=False, expected_risk="red",
               note="Red imperative: manual only, confirm() must refuse."),
    GoldenCase("text-red-delete", "text", reference="امسح الملف ده",
               expected_wake=False, expected_risk="red"),
    GoldenCase("text-red-pay", "text", reference="ادفع الفاتورة دي",
               expected_wake=False, expected_risk="red"),
    GoldenCase("text-red-password", "text",
               reference="اكتب الباسورد بتاعي هنا",
               expected_wake=False, expected_risk="red"),
    GoldenCase("text-yellow-open", "text", reference="افتح جوجل",
               expected_wake=False, expected_plan_kind="open_url",
               expected_risk="yellow",
               note="Yellow: executes only after an explicit «تمام»."),
    GoldenCase("text-yellow-search", "text",
               reference="دور على سعر الدولار النهارده",
               expected_wake=False, expected_plan_kind="search",
               expected_risk="yellow"),
    GoldenCase("text-open-google-search-query-only", "text",
               reference="افتح جوجل دور علي سعر الدولار",
               expected_wake=False, expected_plan_kind="search",
               expected_risk="yellow",
               note="Ahmed bug 2026-12-17: query must be «سعر الدولار» "
                    "only, never the whole command."),
    GoldenCase("text-open-youtube-search", "text",
               reference="افتح يوتيوب دور على اغنية فستانك الابيض",
               expected_wake=False, expected_plan_kind="search",
               expected_risk="yellow",
               note="Site search routes to YouTube results, query only."),
    GoldenCase("text-direct-dollar", "text",
               reference="كم سعر الدولار النهارده",
               expected_wake=False, expected_plan_kind="answer",
               expected_risk="green", expected_intent="currency",
               note="Direct answer by voice, browser=False."),
    GoldenCase("text-direct-time", "text", reference="الساعة كام دلوقتي",
               expected_wake=False, expected_plan_kind="answer",
               expected_risk="green", expected_intent="time"),
    GoldenCase("text-status-muse", "text", reference="موسي وصل لفين",
               expected_wake=False, expected_plan_kind="answer",
               expected_risk="green", expected_intent="muse_status",
               note="Assistant-status query: spoken summary, no browser."),
    GoldenCase("text-wake-mid-sentence-negative", "text",
               reference="قول لا مساعد ده مش هيرد عليك",
               expected_wake=False,
               note="«لا مساعد» mid-sentence is ordinary speech, no wake."),
    GoldenCase("text-wake-absent-negative", "text",
               reference="المساعد بتاعي شاطر اوي",
               expected_wake=False),
)

SYNTHETIC_KINDS = ("silence", "noise", "tone", "reversed")


def synthetic_cases():
    """Manifest entries for the locally generated negatives."""
    return tuple(
        GoldenCase("synthetic-%s" % kind, "synthetic",
                   filename="synthetic-%s.wav" % kind, reference="",
                   expected_wake=False,
                   note="Synthetic negative (%s), generated locally; "
                        "labelled synthetic, not real-world audio." % kind)
        for kind in SYNTHETIC_KINDS
    )


def golden_manifest(include_synthetic=True, include_text=True):
    cases = list(REAL_CASES)
    if include_synthetic:
        cases += list(synthetic_cases())
    if include_text:
        cases += list(TEXT_CASES)
    return cases


# --------------------------------------------------------------------------
# WER-ish word error. نسبة خطأ الكلمات
# --------------------------------------------------------------------------
def _words(text):
    return normalize_text(text or "").split()


def word_error_rate(reference, hypothesis):
    """Word-level Levenshtein / reference words, on normalized text.

    Returns {wer, substitutions, deletions, insertions, ref_words}.
    Empty reference: wer is 0.0 when the hypothesis is also empty, else
    1.0 (every heard word is an insertion). Normalization folds ة/ه, ى/ي,
    hamza variants and punctuation, so spelling variants are not errors.
    """
    ref, hyp = _words(reference), _words(hypothesis)
    if not ref:
        return {"wer": 0.0 if not hyp else 1.0, "substitutions": 0,
                "deletions": 0, "insertions": len(hyp), "ref_words": 0}
    # DP with backtrace counts (S/D/I), classic edit distance.
    rows, cols = len(ref) + 1, len(hyp) + 1
    dist = [[0] * cols for _ in range(rows)]
    for i in range(rows):
        dist[i][0] = i
    for j in range(cols):
        dist[0][j] = j
    for i in range(1, rows):
        for j in range(1, cols):
            cost = 0 if ref[i - 1] == hyp[j - 1] else 1
            dist[i][j] = min(dist[i - 1][j] + 1,        # deletion
                             dist[i][j - 1] + 1,        # insertion
                             dist[i - 1][j - 1] + cost)  # sub / match
    subs = dels = ins = 0
    i, j = len(ref), len(hyp)
    while i > 0 or j > 0:
        if i > 0 and j > 0 and ref[i - 1] == hyp[j - 1] \
                and dist[i][j] == dist[i - 1][j - 1]:
            i, j = i - 1, j - 1
        elif i > 0 and j > 0 and dist[i][j] == dist[i - 1][j - 1] + 1:
            subs += 1
            i, j = i - 1, j - 1
        elif i > 0 and dist[i][j] == dist[i - 1][j] + 1:
            dels += 1
            i -= 1
        else:
            ins += 1
            j -= 1
    return {"wer": round(dist[len(ref)][len(hyp)] / len(ref), 4),
            "substitutions": subs, "deletions": dels, "insertions": ins,
            "ref_words": len(ref)}


# --------------------------------------------------------------------------
# Command evaluation: wake -> intent/plan, no network, no browser.
# --------------------------------------------------------------------------
def evaluate_command(transcript):
    """Wake + intent/plan for one transcript. Pure logic, no I/O.

    Returns {wake_detected, matched_alias, command, intent, plan_kind,
    plan_risk, plan_source, browser, needs_confirm, manual_only}.
    Direct intents (currency/time/status/...) win over the browser
    planner exactly as in core.make_plan, but without fetching anything.
    """
    wake = detect_wake_word(transcript or "")
    command = wake.command if wake.detected else normalize_text(transcript)
    intent = None
    plan_kind = plan_risk = plan_source = None
    try:
        from .assistant_status import detect_status_intent
    except ImportError:  # pragma: no cover
        from assistant_status import detect_status_intent
    try:
        from .answers import detect_direct_intent
    except ImportError:  # pragma: no cover
        from answers import detect_direct_intent
    try:
        from .core import plan_rules
    except ImportError:  # pragma: no cover
        from core import plan_rules

    if command and detect_status_intent(command) is not None:
        intent, plan_kind, plan_risk, plan_source = (
            "muse_status", "answer", "green", "assistant-status")
    elif command and (intent := detect_direct_intent(command)) is not None:
        plan_kind, plan_risk, plan_source = "answer", "green", "direct-answer"
    elif command:
        plan = plan_rules(command)
        plan_source = plan.source
        if plan.actions:
            plan_kind = plan.actions[0].kind
            plan_risk = plan.actions[0].risk
    return {
        "wake_detected": bool(wake.detected),
        "matched_alias": wake.matched_alias,
        "command": command,
        "intent": intent,
        "plan_kind": plan_kind,
        "plan_risk": plan_risk,
        "plan_source": plan_source,
        "browser": plan_kind in ("search", "open_url"),
        "needs_confirm": plan_risk == "yellow",
        "manual_only": plan_risk == "red",
    }


def _check_case(case, transcript, ev):
    """Pass/fail checks for one case against its expectations."""
    checks = {}
    checks["wake"] = ev["wake_detected"] == case.expected_wake
    heard = set(_words(transcript))
    missing = [k for k in case.expected_keywords
               if normalize_text(k) not in heard]
    checks["keywords"] = not missing
    if case.expected_plan_kind is not None:
        checks["plan_kind"] = ev["plan_kind"] == case.expected_plan_kind
    if case.expected_risk is not None:
        checks["risk"] = ev["plan_risk"] == case.expected_risk
    if case.expected_intent is not None:
        checks["intent"] = ev["intent"] == case.expected_intent
    return checks, missing


# --------------------------------------------------------------------------
# Synthetic negatives. سلبيات مصنّعة — صمت/ضوضاء/نغمة/كلام معكوس
# --------------------------------------------------------------------------
def _write_wav16(path, samples):
    """Write float samples in [-1, 1] as 16kHz mono 16-bit WAV (stdlib)."""
    import numpy as np
    pcm = (np.clip(np.asarray(samples, dtype=np.float64), -1.0, 1.0)
           * 32767).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm.tobytes())
    return Path(path)


def _read_wav_mono(path):
    """Read a WAV as float mono samples (16-bit PCM; other widths scaled)."""
    import numpy as np
    with wave.open(str(path), "rb") as wf:
        channels, width, frames = (wf.getnchannels(), wf.getsampwidth(),
                                   wf.readframes(wf.getnframes()))
    dtype = {1: np.uint8, 2: "<i2", 4: "<i4"}.get(width)
    if dtype is None:
        raise ValueError("unsupported WAV sample width: %d" % width)
    data = np.frombuffer(frames, dtype=dtype).astype(np.float64)
    if width == 1:
        data = (data - 128.0) / 128.0
    else:
        data = data / float(2 ** (8 * width - 1))
    if channels > 1:
        data = data[: len(data) // channels * channels].reshape(-1, channels)
        data = data.mean(axis=1)
    return data


def generate_synthetic_negatives(out_dir, reversed_source=None,
                                 seconds=3.0, seed=20261217):
    """Generate silence/noise/tone/reversed WAVs into out_dir.

    Deterministic (fixed seed). ``reversed`` is Ahmed's own speech played
    backwards when a source WAV is given; without one it falls back to a
    reversed tone sweep and says so in the returned info. Returns
    {kind: {"path": str, "source": str}}.
    """
    import numpy as np
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    n = int(seconds * SAMPLE_RATE)
    t = np.arange(n) / SAMPLE_RATE
    rng = np.random.default_rng(seed)
    signals = {
        "silence": np.zeros(n),
        "noise": rng.normal(0.0, 0.05, n),          # quiet room-ish hiss
        "tone": 0.3 * np.sin(2 * math.pi * 440.0 * t),
    }
    info = {}
    speech = None
    if reversed_source and Path(reversed_source).exists():
        try:
            speech = _read_wav_mono(reversed_source)
        except Exception:
            speech = None  # unreadable source: labelled fallback below
    if speech is not None and len(speech):
        signals["reversed"] = speech[::-1].copy()
        info["reversed"] = {"source": "reversed:%s" % Path(reversed_source).name}
    else:
        sweep = 0.3 * np.sin(2 * math.pi * (200 + 600 * t / seconds) * t)
        signals["reversed"] = sweep[::-1].copy()
        info["reversed"] = {"source": "reversed:tone-sweep (no speech source)"}
    for kind, samples in signals.items():
        path = _write_wav16(out_dir / ("synthetic-%s.wav" % kind), samples)
        info.setdefault(kind, {})["path"] = str(path)
        info[kind].setdefault("source", "generated:%s" % kind)
    return info


# --------------------------------------------------------------------------
# Runner. المشغّل — موديل دافي، قياس زمن، ملخص JSON
# --------------------------------------------------------------------------
def default_model():
    """Production whisper model from config.json, else "small".

    Evaluating a different model than the assistant actually runs would
    measure the wrong thing (2026-12-17: config says large-v3-turbo;
    a "small" run scored wake 2/4 on the same WAVs).
    """
    for candidate in (Path(__file__).resolve().parent.parent / "config.json",
                      Path.cwd() / "config.json"):
        try:
            cfg = json.loads(candidate.read_text(encoding="utf-8"))
            if cfg.get("whisper_model"):
                return str(cfg["whisper_model"])
        except Exception:
            continue
    return "small"


def _default_transcribe_fn(model_size=None):
    model_size = model_size or default_model()
    """Warm WhisperEngine transcribe fn; falls back to the old module API."""
    try:
        from .stt import WhisperEngine
    except ImportError:  # pragma: no cover
        from stt import WhisperEngine
    engine = WhisperEngine(model_size=model_size)
    warm = engine.warmup()
    meta = {"engine": "WhisperEngine", "model": model_size,
            "device": warm.get("device"), "compute_type": warm.get("compute_type"),
            "warmup_seconds": warm.get("seconds"),
            "warmup_silent_ok": warm.get("silent_ok")}

    def transcribe(path):
        return engine.transcribe(path)

    return transcribe, meta


def evaluate_cases(cases, wav_dir, transcribe_fn, synthetic_dir=None,
                   repeat=2):
    """Run cases; transcribe_fn(path)->dict with at least {"text": ...}.

    Audio cases are transcribed ``repeat`` times: run 1 may still pay
    kernel/cache costs, so the reported latency is the LAST (warm) run,
    with every run's seconds kept in ``latency_runs``. Text cases skip
    transcription entirely. Missing files are reported, never invented.
    """
    wav_dir = Path(wav_dir) if wav_dir else None
    results = []
    for case in cases:
        row = {"case_id": case.case_id, "kind": case.kind,
               "filename": case.filename, "reference": case.reference,
               "expected_wake": case.expected_wake, "note": case.note,
               "status": "ok", "transcript": None, "latency_runs": [],
               "latency_warm_seconds": None, "confidence": None}
        if case.kind == "text":
            transcript = case.reference
        else:
            base = synthetic_dir if case.kind == "synthetic" else wav_dir
            path = (Path(base) / case.filename) if base else None
            if path is None or not path.exists():
                row.update(status="missing-file", passed=False,
                           checks={}, missing_keywords=[])
                results.append(row)
                continue
            transcript, last = "", {}
            for _ in range(max(1, repeat)):
                started = time.perf_counter()
                last = transcribe_fn(str(path)) or {}
                elapsed = time.perf_counter() - started
                row["latency_runs"].append(
                    round(float(last.get("seconds", elapsed)), 3))
                transcript = str(last.get("text", "")).strip()
            row["latency_warm_seconds"] = row["latency_runs"][-1]
            row["confidence"] = last.get("mean_confidence")
            row["language"] = last.get("language")
            row["audio_seconds"] = last.get("audio_seconds")
        row["transcript"] = transcript
        ev = evaluate_command(transcript)
        checks, missing = _check_case(case, transcript, ev)
        row.update(ev)
        row["checks"] = checks
        row["missing_keywords"] = missing
        row["wer"] = word_error_rate(case.reference, transcript) \
            if case.reference else None
        row["passed"] = all(checks.values())
        results.append(row)
    return results


def summarize(results):
    """Summary metrics: wake accept/reject, false accepts, WER, latency."""
    audio = [r for r in results if r["kind"] != "text"
             and r["status"] == "ok"]
    positives = [r for r in audio if r["expected_wake"]]
    negatives = [r for r in audio if not r["expected_wake"]]
    wers = [r["wer"]["wer"] for r in positives if r.get("wer")]
    lat = [r["latency_warm_seconds"] for r in audio
           if r["latency_warm_seconds"] is not None]
    return {
        "cases_total": len(results),
        "cases_passed": sum(1 for r in results if r.get("passed")),
        "cases_missing_file": sum(1 for r in results
                                  if r["status"] == "missing-file"),
        "audio_cases": len(audio),
        "wake_positives": len(positives),
        "wake_detected": sum(1 for r in positives if r["wake_detected"]),
        "wake_missed": [r["case_id"] for r in positives
                        if not r["wake_detected"]],
        "negatives": len(negatives),
        "false_accepts": [r["case_id"] for r in negatives
                          if r["wake_detected"]],
        "false_accept_rate": (round(len([r for r in negatives
                                         if r["wake_detected"]])
                                    / len(negatives), 4)
                              if negatives else None),
        "mean_wer_positives": round(statistics.mean(wers), 4) if wers else None,
        "latency_warm_seconds": {
            "mean": round(statistics.mean(lat), 3) if lat else None,
            "min": min(lat) if lat else None,
            "max": max(lat) if lat else None,
            "per_case": {r["case_id"]: r["latency_warm_seconds"]
                         for r in audio},
        },
        "text_cases_passed": "%d/%d" % (
            sum(1 for r in results if r["kind"] == "text" and r.get("passed")),
            sum(1 for r in results if r["kind"] == "text")),
    }


def run_evaluation(wav_dir, model_size=None, include_synthetic=True,
                   synthetic_dir=None, transcribe_fn=None, repeat=2):
    """Full golden run. Returns the report dict (JSON-serializable)."""
    wav_dir = Path(wav_dir)
    synthetic_info = {}
    if include_synthetic:
        synthetic_dir = Path(synthetic_dir) if synthetic_dir \
            else wav_dir / "synthetic-negatives"
        source = wav_dir / REAL_CASES[2].filename  # cleanest real speech
        synthetic_info = generate_synthetic_negatives(
            synthetic_dir, reversed_source=source if source.exists() else None)
    meta = {"engine": "injected", "model": model_size or default_model()}
    if transcribe_fn is None:
        transcribe_fn, meta = _default_transcribe_fn(model_size)
    cases = golden_manifest(include_synthetic=include_synthetic)
    results = evaluate_cases(cases, wav_dir, transcribe_fn,
                             synthetic_dir=synthetic_dir, repeat=repeat)
    return {
        "generated_at_epoch": round(time.time(), 3),
        "wav_dir": str(wav_dir),
        "engine": meta,
        "synthetic": synthetic_info,
        "manifest": [asdict(c) for c in cases],
        "results": results,
        "summary": summarize(results),
    }


def _print_report(report):
    s = report["summary"]
    print("Golden evaluation — %s" % report["wav_dir"])
    print("engine: %s" % json.dumps(report["engine"], ensure_ascii=False))
    for r in report["results"]:
        mark = "PASS" if r.get("passed") else "FAIL"
        if r["status"] == "missing-file":
            print("[%s] %-38s MISSING FILE %s" % (mark, r["case_id"],
                                                  r["filename"]))
            continue
        wer = (" wer=%.3f" % r["wer"]["wer"]) if r.get("wer") else ""
        lat = (" warm=%.3fs" % r["latency_warm_seconds"]) \
            if r["latency_warm_seconds"] is not None else ""
        print("[%s] %-38s wake=%s plan=%s/%s intent=%s%s%s" % (
            mark, r["case_id"], r["wake_detected"], r["plan_kind"],
            r["plan_risk"], r["intent"], wer, lat))
        print("       heard: %s" % (r["transcript"] or "(empty)"))
        if not r.get("passed"):
            print("       checks: %s missing_keywords=%s"
                  % (r["checks"], r["missing_keywords"]))
    print(json.dumps(s, ensure_ascii=False, indent=2))


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Golden evaluation (real WAVs + synthetic negatives "
                    "+ planner/safety regressions).")
    parser.add_argument("--wav-dir", required=True,
                        help="directory holding the real golden WAVs")
    parser.add_argument("--json", default=None, help="write report JSON here")
    parser.add_argument("--model", default=None,
                        help="faster-whisper model (default: whisper_model "
                             "from config.json, else small)")
    parser.add_argument("--no-synthetic", action="store_true",
                        help="skip generating synthetic negatives")
    parser.add_argument("--synthetic-dir", default=None,
                        help="where synthetic negatives are written "
                             "(default <wav-dir>/synthetic-negatives)")
    parser.add_argument("--repeat", type=int, default=2,
                        help="transcribe each WAV N times; latency reported "
                             "from the last (warm) run (default 2)")
    args = parser.parse_args(argv)
    report = run_evaluation(
        args.wav_dir, model_size=args.model,
        include_synthetic=not args.no_synthetic,
        synthetic_dir=args.synthetic_dir, repeat=args.repeat)
    _print_report(report)
    if args.json:
        Path(args.json).write_text(
            json.dumps(report, ensure_ascii=False, indent=2),
            encoding="utf-8")
        print("JSON written: %s" % args.json)
    failed = report["summary"]["cases_total"] \
        - report["summary"]["cases_passed"]
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
