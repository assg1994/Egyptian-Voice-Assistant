"""Speech-to-text: faster-whisper, Egyptian Arabic prompt. تحويل الصوت لنص.

P0 Phase 2: the model is loaded ONCE and kept warm (WhisperEngine), with
per-segment confidence, streaming partials, hotword biasing, quiet/clipping
detection with auto-gain, and an Egyptian re-ask prompt for low confidence.
The old module-level transcribe(wav_path, model_size, language) still works
and now reuses a cached engine instead of reloading the model every call.
"""
import math
import subprocess
import threading
import time
from pathlib import Path

import numpy as np

try:  # package import (normal) / direct module import (scripts, tests)
    from .normalize import HotwordStore
except ImportError:  # pragma: no cover
    from normalize import HotwordStore

EGYPTIAN_PROMPT = "كلام بالعامية المصرية: افتح جوجل، دور عن، تمام، لأ، شكراً يا ريس."

# Tunable confidence gates (constructor params override per engine).
DEFAULT_CONFIDENCE_THRESHOLD = 0.55
DEFAULT_LANGUAGE_THRESHOLD = 0.6
QUIET_PEAK_DBFS = -35.0     # peak below this = "مش سامعك كويس"
CLIPPING_PEAK_DBFS = -0.1   # peak at/above this = clipping
_DB_FLOOR = -120.0          # JSON-friendly stand-in for -inf (silence)


def _load_wav16k(path):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "f32le",
                          "-ac", "1", "-ar", "16000", "-"],
                         capture_output=True, check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    return np.frombuffer(raw, dtype=np.float32).copy()


def _device_candidates():
    """GPU first when CUDA is really present, CPU as the safe fallback.

    On the LOQ (RTX 4060) forcing CPU made a 12s sample take 29.5s; on a
    machine without CUDA this still lands on CPU int8 exactly as before.
    """
    try:
        import ctranslate2
        if ctranslate2.get_cuda_device_count() > 0:
            return [("cuda", "float16"), ("cpu", "int8")]
    except Exception:
        pass
    return [("cpu", "int8")]


# --------------------------------------------------------------------------
# Level / noise handling. مستوى الصوت والضوضاء
# --------------------------------------------------------------------------
def _as_float32(audio):
    arr = np.asarray(audio, dtype=np.float32).reshape(-1)
    return arr


def _dbfs(value):
    if value <= 0:
        return _DB_FLOOR
    return max(_DB_FLOOR, 20.0 * math.log10(float(value)))


def analyze_level(audio):
    """Level report for a float32 mono array (samples in [-1, 1]).

    Returns {rms_dbfs, peak_dbfs, too_quiet, clipping, snr_hint,
    duration_seconds}. snr_hint is a rough estimate only: 90th-percentile
    frame RMS minus 10th-percentile frame RMS (20ms frames at 16kHz) —
    speech pauses approximate the noise floor. It is a hint for UI/logging,
    not a measurement-grade SNR.
    """
    arr = _as_float32(audio)
    if arr.size == 0:
        return {"rms_dbfs": _DB_FLOOR, "peak_dbfs": _DB_FLOOR,
                "too_quiet": True, "clipping": False, "snr_hint": 0.0,
                "duration_seconds": 0.0}
    peak = float(np.max(np.abs(arr)))
    rms = float(np.sqrt(np.mean(np.square(arr, dtype=np.float64))))
    peak_db, rms_db = _dbfs(peak), _dbfs(rms)
    frame = 320  # 20ms @ 16kHz
    if arr.size >= frame * 5:
        frames = arr[: arr.size // frame * frame].reshape(-1, frame)
        frame_rms = np.sqrt(np.mean(np.square(frames, dtype=np.float64), axis=1))
        frame_db = np.array([_dbfs(v) for v in frame_rms])
        snr = float(np.percentile(frame_db, 90) - np.percentile(frame_db, 10))
    else:
        snr = max(0.0, peak_db - rms_db)
    return {
        "rms_dbfs": round(rms_db, 2),
        "peak_dbfs": round(peak_db, 2),
        "too_quiet": peak_db < QUIET_PEAK_DBFS,
        "clipping": peak_db >= CLIPPING_PEAK_DBFS,
        "snr_hint": round(max(0.0, snr), 2),
        "duration_seconds": round(arr.size / 16000.0, 3),
    }


def auto_gain(audio, target_peak_dbfs=-3.0, max_gain_db=18.0):
    """Boost a quiet array toward target peak. Returns (gained_copy, db).

    Boost-only: audio already at/above the target is returned unchanged
    (applied 0.0) — this never attenuates and cannot un-clip. Gain is
    capped at max_gain_db so near-silence is not amplified into pure noise.
    The input array is never modified.
    """
    arr = _as_float32(audio).copy()
    if arr.size == 0:
        return arr, 0.0
    peak_db = _dbfs(float(np.max(np.abs(arr))))
    if peak_db <= _DB_FLOOR or peak_db >= target_peak_dbfs:
        return arr, 0.0
    applied = min(target_peak_dbfs - peak_db, float(max_gain_db))
    if applied <= 0:
        return arr, 0.0
    arr *= np.float32(10.0 ** (applied / 20.0))
    np.clip(arr, -1.0, 1.0, out=arr)
    return arr, round(applied, 2)


def quiet_prompt_ar():
    """What to say/show when the mic level is too low. مش سامعك كويس"""
    return "مش سامعك كويس، قرّب من المايك وقولها تاني؟"


# --------------------------------------------------------------------------
# Confidence + re-ask. الثقة وإعادة السؤال
# --------------------------------------------------------------------------
def segment_confidence(avg_logprob, no_speech_prob):
    """0..1 confidence from faster-whisper segment stats.

    exp(avg_logprob) is the geometric-mean token probability; scaling by
    (1 - no_speech_prob) discounts segments the model thinks are silence.
    """
    try:
        conf = math.exp(float(avg_logprob)) if avg_logprob is not None else 0.0
    except (TypeError, ValueError, OverflowError):
        conf = 0.0
    try:
        nsp = float(no_speech_prob) if no_speech_prob is not None else 0.0
    except (TypeError, ValueError):
        nsp = 0.0
    return max(0.0, min(1.0, conf * (1.0 - max(0.0, min(1.0, nsp)))))


def needs_reask(result, threshold=None, language_threshold=None):
    """True when we should confirm instead of acting on the transcript.

    Thresholds default to 0.55 / 0.6. With defaults, an engine-computed
    low_confidence flag (possibly from stricter engine thresholds) is
    trusted; pass explicit thresholds to recompute from the raw numbers.
    """
    if not result or not str(result.get("text", "")).strip():
        return True
    explicit = threshold is not None or language_threshold is not None
    if threshold is None:
        threshold = DEFAULT_CONFIDENCE_THRESHOLD
    if language_threshold is None:
        language_threshold = DEFAULT_LANGUAGE_THRESHOLD
    if result.get("low_confidence") and not explicit:
        return True
    if float(result.get("mean_confidence", 0.0)) < threshold:
        return True
    lang_prob = result.get("language_probability")
    if lang_prob is not None and float(lang_prob) < language_threshold:
        return True
    return False


def reask_prompt_ar(result):
    """Egyptian confirmation prompt: «سمعتك بتقول: ... صح؟»"""
    text = str((result or {}).get("text", "")).strip()
    if not text:
        return quiet_prompt_ar()
    return "سمعتك بتقول: «%s» صح؟" % text


# --------------------------------------------------------------------------
# Warm engine. المحرك الدافي — الموديل يتحمّل مرة واحدة
# --------------------------------------------------------------------------
class WhisperEngine:
    """faster-whisper kept loaded; transcribe() is then inference-only.

    hotwords: list of terms, a comma-joined string, or a HotwordStore.
    Terms are appended to the Egyptian initial_prompt on every call (so a
    store updated between calls takes effect immediately), and a store's
    learned corrections are applied to the returned text (raw_text kept).
    Thread-safe: model load and inference are serialized with one lock, so
    concurrent transcribe() calls queue instead of racing the model.
    """

    def __init__(self, model_size="small", language="ar", hotwords=None,
                 auto_gain_quiet=True,
                 confidence_threshold=DEFAULT_CONFIDENCE_THRESHOLD,
                 language_threshold=DEFAULT_LANGUAGE_THRESHOLD,
                 vad_filter=True, beam_size=None):
        self.model_size = model_size
        self.language = language
        self.hotwords = hotwords
        self.auto_gain_quiet = auto_gain_quiet
        self.confidence_threshold = confidence_threshold
        self.language_threshold = language_threshold
        self.vad_filter = vad_filter
        self.beam_size = beam_size
        self._model = None
        self.device = None
        self.compute_type = None
        self._lock = threading.RLock()

    # -- model lifecycle ---------------------------------------------------
    def _ensure_model(self):
        if self._model is not None:
            return self._model
        from faster_whisper import WhisperModel
        last_error = None
        for device, compute_type in _device_candidates():
            try:
                self._model = WhisperModel(self.model_size, device=device,
                                           compute_type=compute_type)
                self.device, self.compute_type = device, compute_type
                return self._model
            except Exception as e:  # e.g. CUDA present but cuDNN missing
                last_error = e
        raise last_error

    @property
    def loaded(self):
        return self._model is not None

    def warmup(self, silent_transcribe=True):
        """Load the model now (pay the cost up front, not on first command).

        Optionally runs one tiny silent transcribe so CUDA kernels/caches
        are hot too; a failure there is reported, not raised — the model
        itself loaded fine. Returns {device, compute_type, seconds,
        silent_ok}.
        """
        started = time.perf_counter()
        silent_ok = None
        with self._lock:
            self._ensure_model()
            if silent_transcribe:
                try:
                    segments, _info = self._model.transcribe(
                        np.zeros(8000, dtype=np.float32),
                        language=self.language, vad_filter=self.vad_filter)
                    for _ in segments:  # exhaust the lazy generator
                        pass
                    silent_ok = True
                except Exception:
                    silent_ok = False
        return {"device": self.device, "compute_type": self.compute_type,
                "seconds": round(time.perf_counter() - started, 3),
                "silent_ok": silent_ok}

    # -- prompt ------------------------------------------------------------
    def _initial_prompt(self):
        terms = ""
        if isinstance(self.hotwords, HotwordStore):
            terms = self.hotwords.prompt_terms()
        elif isinstance(self.hotwords, (list, tuple)):
            terms = "، ".join(str(t) for t in self.hotwords if str(t).strip())
        elif self.hotwords:
            terms = str(self.hotwords)
        if terms:
            return "%s كلمات مهمة: %s." % (EGYPTIAN_PROMPT, terms)
        return EGYPTIAN_PROMPT

    # -- transcription -----------------------------------------------------
    def transcribe(self, source, partial_callback=None):
        """Transcribe a wav path or a float32 mono 16kHz array.

        Returns {text, raw_text, language, language_probability, segments,
        mean_confidence, low_confidence, needs_reask, seconds,
        audio_seconds, device, level, gain_db}. Each segment is
        {start, end, text, avg_logprob, no_speech_prob, confidence}.
        partial_callback(text_so_far) fires per segment as faster-whisper
        yields them (lazy generator); callback errors are swallowed so a
        broken UI hook cannot kill transcription.
        Quiet audio (peak < -35 dBFS) is auto-gained first when
        auto_gain_quiet is on; the level report describes the ORIGINAL.
        """
        if isinstance(source, (str, Path)):
            audio = _load_wav16k(source)
        else:
            audio = _as_float32(source)
        level = analyze_level(audio)
        gain_db = 0.0
        if self.auto_gain_quiet and level["too_quiet"] and audio.size:
            audio, gain_db = auto_gain(audio)

        started = time.perf_counter()
        segments_out, parts = [], []
        with self._lock:
            model = self._ensure_model()
            kwargs = {"language": self.language,
                      "initial_prompt": self._initial_prompt(),
                      "vad_filter": self.vad_filter}
            if self.beam_size:
                kwargs["beam_size"] = self.beam_size
            segments, info = model.transcribe(audio, **kwargs)
            for seg in segments:  # lazy: partials arrive segment by segment
                text = str(getattr(seg, "text", "")).strip()
                avg_logprob = getattr(seg, "avg_logprob", None)
                no_speech = getattr(seg, "no_speech_prob", None)
                segments_out.append({
                    "start": round(float(getattr(seg, "start", 0.0)), 3),
                    "end": round(float(getattr(seg, "end", 0.0)), 3),
                    "text": text,
                    "avg_logprob": (round(float(avg_logprob), 4)
                                    if avg_logprob is not None else None),
                    "no_speech_prob": (round(float(no_speech), 4)
                                       if no_speech is not None else None),
                    "confidence": round(
                        segment_confidence(avg_logprob, no_speech), 4),
                })
                if text:
                    parts.append(text)
                if partial_callback is not None:
                    try:
                        partial_callback(" ".join(parts))
                    except Exception:
                        pass
        raw_text = " ".join(parts).strip()
        text = raw_text
        if isinstance(self.hotwords, HotwordStore):
            text = self.hotwords.apply_corrections(raw_text)

        if segments_out:
            weights = [max(0.01, s["end"] - s["start"]) for s in segments_out]
            mean_conf = sum(s["confidence"] * w
                            for s, w in zip(segments_out, weights)) / sum(weights)
        else:
            mean_conf = 0.0
        language = getattr(info, "language", self.language)
        lang_prob = getattr(info, "language_probability", None)
        lang_prob = round(float(lang_prob), 3) if lang_prob is not None else None
        low = (mean_conf < self.confidence_threshold
               or (lang_prob is not None and lang_prob < self.language_threshold)
               or not text)
        result = {
            "text": text,
            "raw_text": raw_text,
            "language": language,
            "language_probability": lang_prob,
            "segments": segments_out,
            "mean_confidence": round(mean_conf, 4),
            "low_confidence": bool(low),
            "seconds": round(time.perf_counter() - started, 3),
            "audio_seconds": level["duration_seconds"],
            "device": self.device,
            "level": level,
            "gain_db": gain_db,
        }
        result["needs_reask"] = needs_reask(
            result, self.confidence_threshold, self.language_threshold)
        return result

    def transcribe_streaming(self, chunks, partial_callback=None):
        """Yield partial texts as audio chunks arrive.

        HONEST LIMITATION: faster-whisper has no incremental decoder API,
        so this re-transcribes the growing buffer after every chunk
        (O(n^2) total work). It gives live partials for short commands;
        the caller controls cost via chunk size (e.g. 0.5-1s chunks).
        The last yielded text is the full transcript. Empty/unchanged
        partials are not re-yielded.
        """
        buffer = []
        last = None
        for chunk in chunks:
            arr = _as_float32(chunk)
            if arr.size == 0:
                continue
            buffer.append(arr)
            result = self.transcribe(np.concatenate(buffer))
            text = result["text"]
            if partial_callback is not None:
                try:
                    partial_callback(text)
                except Exception:
                    pass
            if text and text != last:
                last = text
                yield text


# --------------------------------------------------------------------------
# Backward-compatible module API with a warm engine cache.
# --------------------------------------------------------------------------
_ENGINES = {}
_ENGINES_LOCK = threading.Lock()


def get_engine(model_size="small", language="ar", hotwords=None, **kwargs):
    """Cached WhisperEngine per (model_size, language); loads lazily."""
    key = (model_size, language)
    with _ENGINES_LOCK:
        engine = _ENGINES.get(key)
        if engine is None:
            engine = WhisperEngine(model_size, language=language,
                                   hotwords=hotwords, **kwargs)
            _ENGINES[key] = engine
        elif hotwords is not None:
            engine.hotwords = hotwords
        return engine


def clear_engine_cache():
    """Drop cached engines (tests / model switch). Models GC with them."""
    with _ENGINES_LOCK:
        _ENGINES.clear()


def transcribe(wav_path, model_size="small", language="ar", hotwords=None,
               partial_callback=None):
    """Backward compatible: same first three args, same core return keys
    (text/language/language_probability), now warm-cached and with the
    full Phase-2 result (segments/confidence/level/device) attached."""
    engine = get_engine(model_size, language=language, hotwords=hotwords)
    return engine.transcribe(wav_path, partial_callback=partial_callback)
