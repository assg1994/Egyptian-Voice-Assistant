"""Voice replies (TTS) — local/free/licensed first, online only if enabled.

الرد بالصوت: محلي ومجاني الأول. مفيش صوت عربي في ويندوز SAPI على جهاز
أحمد (Hazel/Zira بس)، فالاختيار العملي Piper بصوت عربي محلي، وEdge TTS
أونلاين مقفول افتراضياً عشان الخصوصية.

Backends (pluggable, probe with tts_status()):
  PiperBackend   local, free. Needs piper binary + Arabic .onnx voice
                 (env PIPER_BIN / PIPER_MODEL, or config piper_bin /
                 piper_model). Arabic voices (rhasspy/piper-voices,
                 verified 2026-12-17, both 63,221,984 bytes):
                 ar_JO-clartts-medium — CC BY 4.0 dataset, CC0 base,
                 licence-clean, but classical-audiobook reading style;
                 ar_JO-kareem-medium — dataset licence NOT stated
                 (arabicttstrain), personal use, commercial unclear.
                 Engine: piper-tts on PyPI (GPL-3.0 piper1-gpl line).
                 Ahmed's ear picks the voice; clartts is the safe one
                 if this ever ships commercially.
  SapiBackend    Windows System.Speech — only available if an Arabic
                 voice is actually installed (it is not, on the LOQ).
  NamaaBackend   hook for Ahmed's approved NAMAA v2c (licensed backup,
                 heavy): a command template, disabled by default.
  EdgeTtsBackend ONLINE (Microsoft cloud), online=True, default OFF;
                 only used when config edge_tts_enabled is explicitly true.
  NullBackend    text only: writes a silent wav, records the text.
                 For tests and for machines with no voice yet — honest
                 fallback, never pretends audio was spoken.

Public API (wake_service already calls tts.speak(text)):
    speak(text, backend=None, block=False, config=None) -> bool
    stop()                       # «قف» — cut the current reply
    is_speaking() -> bool
    speaking_until() -> float    # epoch; feed the echo guard
    last_spoken_text() -> str
    should_ignore_transcript(text, spoken_text, speaking_until) -> bool
    synthesize_to_wav(text, path, backend=None, config=None) -> path | None
    tts_status(config=None) -> dict   # honest availability report

Spoken replies should stay short (< ~25 words): truncate_for_speech().
"""
import difflib
import os
import re
import shutil
import subprocess

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
import sys
import tempfile
import threading
import time
import wave


def truncate_for_speech(text, max_words=25):
    """Keep a spoken reply short: cut at a sentence end near max_words."""
    text = " ".join(str(text or "").split())
    words = text.split()
    if len(words) <= max_words:
        return text
    cut = " ".join(words[:max_words])
    for sep in ("،", ".", "؟", "؛"):
        idx = cut.rfind(sep)
        if idx > len(cut) // 2:
            return cut[:idx].strip()
    return cut.strip()


# ---------------------------------------------------------------------------
# Backends
# ---------------------------------------------------------------------------
class Backend:
    name = "base"
    online = False

    def __init__(self, config=None):
        self.config = dict(config or {})

    def available(self):
        return False

    def reason(self):
        return "not implemented"

    def synthesize(self, text, wav_path):
        """Write speech for text to wav_path; return path or None."""
        return None


class NullBackend(Backend):
    """Silent wav + recorded text. Tests / no-voice-yet fallback."""
    name = "null"

    def __init__(self, config=None):
        super().__init__(config)
        self.last_text = ""
        self.spoken = []

    def available(self):
        return True

    def reason(self):
        return "always available (silent, text only)"

    def synthesize(self, text, wav_path):
        self.last_text = text
        self.spoken.append(text)
        seconds = max(0.4, min(10.0, 0.35 * len(str(text).split())))
        rate = 22050
        with wave.open(str(wav_path), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(rate)
            wav.writeframes(b"\x00\x00" * int(rate * seconds))
        return str(wav_path)


class PiperBackend(Backend):
    """Local Piper TTS: piper binary + Arabic ONNX voice model."""
    name = "piper"

    def _bin(self):
        return (self.config.get("piper_bin") or os.environ.get("PIPER_BIN")
                or shutil.which("piper"))

    def _model(self):
        return (self.config.get("piper_model")
                or os.environ.get("PIPER_MODEL"))

    def available(self):
        binary, model = self._bin(), self._model()
        return bool(binary and model and os.path.isfile(model)
                    and (os.path.isfile(binary) or shutil.which(binary)))

    def reason(self):
        if not self._bin():
            return "piper binary not found (set PIPER_BIN / piper_bin)"
        if not self._model():
            return "no voice model set (set PIPER_MODEL / piper_model)"
        if not os.path.isfile(self._model()):
            return "voice model file missing: %s" % self._model()
        return "ready: %s + %s" % (self._bin(), os.path.basename(self._model()))

    def synthesize(self, text, wav_path):
        if not self.available():
            return None
        # piper-tts CLI: piper -m model.onnx -f out.wav  (text on stdin)
        proc = subprocess.run(
            [self._bin(), "-m", self._model(), "-f", str(wav_path)],
            input=str(text).encode("utf-8"),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120,
            creationflags=NO_WINDOW)
        if proc.returncode != 0 or not os.path.isfile(wav_path) \
                or os.path.getsize(wav_path) < 100:
            return None
        return str(wav_path)


class SapiBackend(Backend):
    """Windows System.Speech — only if an Arabic voice is installed."""
    name = "sapi"
    _probe_cache = None

    def _arabic_voice(self):
        if sys.platform != "win32":
            return None
        if SapiBackend._probe_cache is not None:
            return SapiBackend._probe_cache
        voice = None
        try:
            ps = ("Add-Type -AssemblyName System.Speech; "
                  "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                  "$s.GetInstalledVoices() | ForEach-Object { "
                  "$_.VoiceInfo.Name + '|' + $_.VoiceInfo.Culture.Name }")
            out = subprocess.run(
                ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                capture_output=True, text=True, timeout=30, creationflags=NO_WINDOW).stdout
            for line in out.splitlines():
                if "|" in line and line.rsplit("|", 1)[1].strip().lower(
                        ).startswith("ar"):
                    voice = line.split("|")[0].strip()
                    break
        except Exception:
            voice = None
        SapiBackend._probe_cache = voice
        return voice

    def available(self):
        return self._arabic_voice() is not None

    def reason(self):
        if sys.platform != "win32":
            return "Windows only"
        voice = self._arabic_voice()
        return ("ready: " + voice) if voice else \
            "no Arabic SAPI voice installed (LOQ has Hazel/Zira only)"

    def synthesize(self, text, wav_path):
        voice = self._arabic_voice()
        if not voice:
            return None
        # Text via a temp file so Arabic never goes through argv encoding.
        with tempfile.NamedTemporaryFile(
                "w", suffix=".txt", delete=False, encoding="utf-8") as fh:
            fh.write(str(text))
            text_path = fh.name
        try:
            ps = ("Add-Type -AssemblyName System.Speech; "
                  "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                  "$s.SelectVoice('%s'); "
                  "$s.SetOutputToWaveFile('%s'); "
                  "$s.Speak([IO.File]::ReadAllText('%s', "
                  "[Text.Encoding]::UTF8)); $s.Dispose()"
                  % (voice.replace("'", "''"),
                     str(wav_path).replace("'", "''"),
                     text_path.replace("'", "''")))
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                capture_output=True, timeout=120, creationflags=NO_WINDOW)
            if proc.returncode != 0 or not os.path.isfile(wav_path):
                return None
            return str(wav_path)
        finally:
            try:
                os.unlink(text_path)
            except OSError:
                pass


class NamaaBackend(Backend):
    """Hook for NAMAA v2c (Ahmed-approved licensed backup; heavy).

    Disabled by default. Enable with config namaa_enabled=true and
    namaa_command = template with {text} and {out} placeholders, e.g.
    "python namaa_tts.py --text {text} --out {out}".
    """
    name = "namaa"

    def available(self):
        return bool(self.config.get("namaa_enabled")
                    and self.config.get("namaa_command"))

    def reason(self):
        if not self.config.get("namaa_enabled"):
            return "disabled by default (heavy; enable namaa_enabled)"
        if not self.config.get("namaa_command"):
            return "no namaa_command template configured"
        return "ready (command template)"

    def synthesize(self, text, wav_path):
        if not self.available():
            return None
        import shlex
        cmd = self.config["namaa_command"].replace(
            "{out}", str(wav_path))
        # {text} goes through stdin when the template has no placeholder,
        # so Arabic text is never mangled by shell quoting.
        if "{text}" in cmd:
            argv = [a.replace("{text}", str(text))
                    for a in shlex.split(cmd)]
            proc = subprocess.run(argv, capture_output=True, timeout=300, creationflags=NO_WINDOW)
        else:
            proc = subprocess.run(shlex.split(cmd),
                                  input=str(text).encode("utf-8"),
                                  capture_output=True, timeout=300, creationflags=NO_WINDOW)
        if proc.returncode != 0 or not os.path.isfile(wav_path):
            return None
        return str(wav_path)


class EdgeTtsBackend(Backend):
    """Microsoft Edge TTS — ONLINE. Default OFF for privacy.

    Only available when config edge_tts_enabled is explicitly true and
    the edge-tts CLI is installed. Produces mp3; converted to wav only
    if ffmpeg is present, otherwise synthesize() returns None honestly.
    """
    name = "edge"
    online = True

    def available(self):
        return bool(self.config.get("edge_tts_enabled")
                    and shutil.which("edge-tts"))

    def reason(self):
        if not self.config.get("edge_tts_enabled"):
            return "online backend, OFF by default (set edge_tts_enabled)"
        if not shutil.which("edge-tts"):
            return "edge-tts CLI not installed"
        return "ready (ONLINE — text leaves the machine)"

    def synthesize(self, text, wav_path):
        if not self.available():
            return None
        voice = self.config.get("edge_tts_voice", "ar-EG-SalmaNeural")
        mp3_path = str(wav_path) + ".mp3"
        proc = subprocess.run(
            ["edge-tts", "--voice", voice, "--text", str(text),
             "--write-media", mp3_path],
            capture_output=True, timeout=60, creationflags=NO_WINDOW)
        if proc.returncode != 0 or not os.path.isfile(mp3_path):
            return None
        if shutil.which("ffmpeg"):
            conv = subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-i", mp3_path,
                 str(wav_path)], capture_output=True, timeout=60, creationflags=NO_WINDOW)
            if conv.returncode == 0 and os.path.isfile(wav_path):
                return str(wav_path)
        return None     # mp3 only; do not pretend it is a wav


_BACKEND_CLASSES = [PiperBackend, SapiBackend, NamaaBackend,
                    EdgeTtsBackend, NullBackend]


def choose_backend(config=None):
    """First available backend, local/free/licensed first; Null last."""
    for cls in _BACKEND_CLASSES:
        backend = cls(config)
        if backend.available():
            return backend
    return NullBackend(config)


def tts_status(config=None):
    """Honest report: every backend, available or why not, online flagged."""
    backends = []
    chosen = None
    for cls in _BACKEND_CLASSES:
        backend = cls(config)
        ok = backend.available()
        if ok and chosen is None:
            chosen = backend.name
        backends.append({"name": backend.name, "available": ok,
                         "online": backend.online,
                         "reason": backend.reason()})
    return {"chosen": chosen, "backends": backends}


# ---------------------------------------------------------------------------
# Speaker: synthesize + play, stoppable («قف»), echo-guard state
# ---------------------------------------------------------------------------
def _wav_seconds(path):
    try:
        with wave.open(str(path), "rb") as wav:
            return wav.getnframes() / float(wav.getframerate() or 22050)
    except Exception:
        return 0.0


class Speaker:
    """One voice at a time. speak() is non-blocking by default; stop()
    cuts playback immediately. is_speaking / speaking_until feed the
    echo guard so the mic does not hear the assistant itself."""

    def __init__(self, backend=None, config=None):
        self.config = config
        self.backend = backend or choose_backend(config)
        self._lock = threading.Lock()
        self._proc = None
        self._thread = None
        self._speaking_until = 0.0
        self._stopped = False
        self.last_text = ""

    @property
    def is_speaking(self):
        return time.time() < self._speaking_until and not self._stopped

    @property
    def speaking_until(self):
        return self._speaking_until

    def speak(self, text, block=False, on_start=None):
        text = truncate_for_speech(text)
        if not text:
            return False
        self.stop()
        with self._lock:
            self._stopped = False
            self.last_text = text
        if block:
            return self._speak_now(text, on_start)
        self._thread = threading.Thread(
            target=self._speak_now, args=(text, on_start), daemon=True)
        self._thread.start()
        return True

    def _speak_now(self, text, on_start=None):
        fd, wav_path = tempfile.mkstemp(suffix=".wav", prefix="va-tts-")
        os.close(fd)
        try:
            if not self.backend.synthesize(text, wav_path):
                return False
            seconds = _wav_seconds(wav_path) or max(
                1.0, 0.35 * len(text.split()))
            with self._lock:
                if self._stopped:
                    return False
                self._speaking_until = time.time() + seconds
            if on_start is not None:
                # Playback is starting now with a known duration: the
                # pill typewriter syncs word reveal to this exactly.
                try:
                    on_start(seconds)
                except Exception:
                    pass
            self._play(wav_path, seconds)
            return True
        finally:
            with self._lock:
                if not self._stopped:
                    self._speaking_until = min(
                        self._speaking_until, time.time())
            try:
                os.unlink(wav_path)
            except OSError:
                pass

    def _play(self, wav_path, seconds):
        if sys.platform == "win32":
            try:
                import winsound
                winsound.PlaySound(wav_path,
                                   winsound.SND_FILENAME
                                   | winsound.SND_ASYNC)
                deadline = time.time() + seconds
                while time.time() < deadline and not self._stopped:
                    time.sleep(0.05)
                return
            except Exception:
                pass
        player = None
        for cand in (["aplay", "-q"], ["paplay"], ["ffplay", "-nodisp",
                                                    "-autoexit",
                                                    "-loglevel", "error"]):
            if shutil.which(cand[0]):
                player = cand
                break
        if player is None:
            # No player (headless/VM): audio was synthesized, not heard.
            # Hold the speaking window so echo-guard logic stays truthful.
            deadline = time.time() + seconds
            while time.time() < deadline and not self._stopped:
                time.sleep(0.05)
            return
        with self._lock:
            self._proc = subprocess.Popen(
                player + [wav_path],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=NO_WINDOW)
        try:
            self._proc.wait(timeout=seconds + 5)
        except subprocess.TimeoutExpired:
            self.stop()

    def stop(self):
        """«قف» — cut the current reply now."""
        with self._lock:
            self._stopped = True
            self._speaking_until = 0.0
            proc, self._proc = self._proc, None
        if sys.platform == "win32":
            try:
                import winsound
                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:
                pass
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass


# Module-level default speaker: wake_service calls tts.speak(text).
_default_speaker = None


def _speaker(backend=None, config=None):
    global _default_speaker
    if backend is not None or config is not None:
        return Speaker(backend=backend, config=config)
    if _default_speaker is None:
        _default_speaker = Speaker()
    return _default_speaker


def speak(text, backend=None, block=False, config=None, on_start=None):
    """Speak text (non-blocking unless block=True). Returns True if queued.

    Backend is chosen local-first (Piper > SAPI-Arabic > NAMAA > Edge-if-
    enabled > Null). With only Null available the text is recorded, not
    heard — check tts_status() for the honest picture.
    """
    return _speaker(backend, config).speak(text, block=block,
                                           on_start=on_start)


def stop():
    if _default_speaker is not None:
        _default_speaker.stop()


def is_speaking():
    return bool(_default_speaker and _default_speaker.is_speaking)


def speaking_until():
    return _default_speaker.speaking_until if _default_speaker else 0.0


def last_spoken_text():
    return _default_speaker.last_text if _default_speaker else ""


def synthesize_to_wav(text, path, backend=None, config=None):
    """Synthesize to a wav file for verification; path or None."""
    backend = backend or choose_backend(config)
    return backend.synthesize(truncate_for_speech(text), str(path))


# ---------------------------------------------------------------------------
# Echo guard: do not hear ourselves
# ---------------------------------------------------------------------------
_STOP_WORDS = ("قف", "اسكت", "وقف", "stop", "بس كده", "خلاص اسكت")


def _fold(text):
    t = str(text or "")
    t = (t.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
          .replace("ة", "ه").replace("ى", "ي"))
    return " ".join(re.sub(r"[؟?،,.!؛;:«»\"'()\[\]]", " ", t).lower().split())


def should_ignore_transcript(text, spoken_text, speaking_until_ts,
                             now=None, grace_seconds=1.5):
    """True if this transcript is probably our own voice coming back.

    While speaking (plus a short grace window), a transcript that closely
    matches what we just said is ignored. A stop word («قف») is NEVER
    ignored — the user must always be able to cut the reply.
    """
    heard = _fold(text)
    if not heard:
        return True
    if any(w in heard.split() or heard == w for w in _STOP_WORDS):
        return False
    now = time.time() if now is None else now
    if now > (speaking_until_ts or 0) + grace_seconds:
        return False
    spoken = _fold(spoken_text)
    if not spoken:
        return False
    if heard in spoken or spoken in heard:
        return True
    ratio = difflib.SequenceMatcher(None, heard, spoken).ratio()
    if ratio >= 0.6:
        return True
    heard_words, spoken_words = set(heard.split()), set(spoken.split())
    if heard_words and len(heard_words & spoken_words) / len(heard_words) >= 0.7:
        return True
    return False
