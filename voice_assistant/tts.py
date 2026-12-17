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

Hybrid G voice (2026-12-17): Ahmed approved candidate G (VoxCPM2,
generic designed voice, Apache-2.0).  Fixed phrases are pre-generated
offline (scripts/pregen_voice_cache.py) into config voice_cache_dir
(default: <repo>/voice_cache); speak() checks the cache by
normalized-text hash FIRST and plays the cached wav instantly.
Dynamic replies go to a persistent VoxCPM2 worker
(scripts/voxcpm_worker.py, compile route: KV 8192->1024 before
optimize(), warm RTF 0.56 on the LOQ) when it is ready; while it
warms up (compile can take minutes) or if it fails, Piper speaks
instead -- speech never blocks on warmup.  Order:
cache > voxcpm (if ready) > piper.  Piper output is never cached.
"""
import difflib
import hashlib
import json
import os
import queue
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


def _utf8_env():
    """Env for TTS subprocesses: force UTF-8.

    Root cause of silent replies (2026-12-17): Piper's espeak phonemizer
    returns surrogate-escaped bytes under the Windows cp1252 locale and
    crashes with UnicodeEncodeError on any text containing «ف» (e.g.
    «تنفيذ», «في»), so synthesize() returned None and the pill showed
    text with no voice. PYTHONUTF8=1 fixes it (verified on the LOQ).
    """
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def chunk_text(text, max_words=40):
    """Split spoken text into sentence chunks for synthesis.

    Measured on the LOQ (2026-12-17): Piper pads every call with
    ~0.17s leading + ~0.07s trailing silence and resets prosody, so
    12-word chunks concatenated into a 16.9s reply with a ~0.24s hole
    every 12 words — Ahmed's «تقطيع فالصوت». The whole utterance now
    goes in ONE call (replies are truncated to 25 words anyway); only
    genuinely long text splits, and only at sentence ends. The bisect
    fallback in _synth_chunk still saves a reply with a bad word.
    """
    text = " ".join(str(text or "").split())
    if not text:
        return []
    parts = re.split(r"(?<=[.؟!؛])\s+", text)
    chunks = []
    for part in parts:
        words = part.split()
        for i in range(0, len(words), max_words):
            chunk = " ".join(words[i:i + max_words]).strip()
            if chunk:
                chunks.append(chunk)
    return chunks


# ---------------------------------------------------------------------------
# Backends
# ---------------------------------------------------------------------------
class Backend:
    name = "base"
    online = False

    def __init__(self, config=None):
        self.config = dict(config or {})
        self.last_error = ""        # error TYPE only, never the text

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
            env=_utf8_env(), creationflags=NO_WINDOW)
        if proc.returncode != 0 or not os.path.isfile(wav_path) \
                or os.path.getsize(wav_path) < 100:
            err = proc.stderr.decode("utf-8", "replace")
            match = re.search(r"(\w+(?:Error|Exception))", err)
            self.last_error = match.group(1) if match else \
                "piper_exit_%d" % proc.returncode
            return None
        self.last_error = ""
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
                capture_output=True, text=True, timeout=30, env=_utf8_env(), creationflags=NO_WINDOW).stdout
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
                capture_output=True, timeout=120, env=_utf8_env(), creationflags=NO_WINDOW)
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
            proc = subprocess.run(argv, capture_output=True, timeout=300, env=_utf8_env(), creationflags=NO_WINDOW)
        else:
            proc = subprocess.run(shlex.split(cmd),
                                  input=str(text).encode("utf-8"),
                                  capture_output=True, timeout=300, env=_utf8_env(), creationflags=NO_WINDOW)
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
            capture_output=True, timeout=60, env=_utf8_env(), creationflags=NO_WINDOW)
        if proc.returncode != 0 or not os.path.isfile(mp3_path):
            return None
        if shutil.which("ffmpeg"):
            conv = subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-i", mp3_path,
                 str(wav_path)], capture_output=True, timeout=60, env=_utf8_env(), creationflags=NO_WINDOW)
            if conv.returncode == 0 and os.path.isfile(wav_path):
                return str(wav_path)
        return None     # mp3 only; do not pretend it is a wav


# ---------------------------------------------------------------------------
# VoxCPM2 G voice, live: persistent worker subprocess (JSON-lines)
# ---------------------------------------------------------------------------
# Egyptian respelling for generation text, distilled from the hand-tuned
# pairs in scripts/pregen_voice_cache.py PHRASES (shadda/harakat where
# plain spelling misleads, «ما» split off negated verbs, hamza on إيه/إنت).
# Word-level only: unknown words (names, numbers) pass through untouched.
_RESPELL_WORDS = {
    "ريس": "ريّس", "تمام": "تمّام", "نص": "نُص",
    "ايه": "إيه", "انت": "إنت", "انتي": "إنتي",
    "ماسمعتش": "ما سمعتش", "مسمعتش": "ما سمعتش",
    "مخترتش": "ما اخترتش", "مينفعش": "ما ينفعش",
    "معرفتش": "ما عرفتش", "معنديش": "ما عنديش",
    "مفيش": "مفيش", "مش": "مش",
    "هبحث": "هبحّث", "ابحث": "أبحّث", "أبحث": "أبحّث",
    "اقولك": "أقولّك", "أقولك": "أقولّك", "هقولك": "هقولّك",
    "هقولهولك": "هقولّهولك", "اقولهولك": "أقولّهولك",
    "شغلت": "شغّلت", "بدلت": "بدّلت", "بعتها": "بعتّها",
    "بنفذ": "بنفّذ", "بيتنفذ": "بيتنفّذ", "جرب": "جرّب",
    "وقف": "وقّف", "متصل": "متّصل", "شغال": "شغّال",
    "شغالة": "شغّالة", "محدث": "محدّث", "ممنوعة": "ممنوعه",
}


def respell_egyptian(text):
    """Generation-text respelling; punctuation and spacing preserved."""
    def _sub(match):
        word = match.group(0)
        return _RESPELL_WORDS.get(word, word)
    return re.sub(r"[؀-ۿ]+", _sub, str(text or ""))


def _repo_root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _resolve_repo_path(raw, default_rel):
    raw = str(raw or default_rel)
    raw = os.path.expandvars(os.path.expanduser(raw))
    return raw if os.path.isabs(raw) else os.path.join(_repo_root(), raw)


class _VoxCpmWorker:
    """Owns one worker process: spawn in background, never block speech.

    State machine: dead -> warming (spawned, no ready line yet) ->
    ready.  A crash/failure restarts the worker ONCE automatically;
    a second consecutive failure parks it for a cooldown (Piper covers)
    instead of respawning a multi-GB compile loop on every reply.
    """

    def __init__(self, config):
        cfg = dict(config or {})
        self.python = _resolve_repo_path(cfg.get("voxcpm_python"), "")
        self.worker = _resolve_repo_path(
            cfg.get("voxcpm_worker"), os.path.join("scripts",
                                                   "voxcpm_worker.py"))
        self.ref = _resolve_repo_path(cfg.get("voxcpm_ref"), "")
        self.model = str(cfg.get("voxcpm_model") or "openbmb/VoxCPM2")
        self.timeout_s = float(cfg.get("voxcpm_timeout_s") or 30)
        self.cooldown_s = float(cfg.get("voxcpm_restart_cooldown_s") or 300)
        self._lock = threading.Lock()
        self._req_lock = threading.Lock()
        self._proc = None
        self._responses = None
        self._ready = False
        self._restart_budget = 1
        self._parked_until = 0.0
        self.started_at = 0.0
        self.ready_at = 0.0
        self.warmup_s = None
        self.last_gen_s = None
        self.last_error = ""

    # -- state ---------------------------------------------------------
    def paths_ok(self):
        return bool(self.python and os.path.isfile(self.python)
                    and os.path.isfile(self.worker)
                    and self.ref and os.path.isfile(self.ref))

    def ready(self):
        with self._lock:
            return bool(self._ready and self._proc is not None
                        and self._proc.poll() is None)

    def status(self):
        with self._lock:
            proc = self._proc
            return {
                "ready": bool(self._ready and proc is not None
                              and proc.poll() is None),
                "warming": bool(proc is not None and proc.poll() is None
                                and not self._ready),
                "pid": proc.pid if proc is not None else None,
                "warmup_s": self.warmup_s,
                "last_gen_s": self.last_gen_s,
                "last_error": self.last_error,
                "parked": time.time() < self._parked_until,
            }

    # -- lifecycle -----------------------------------------------------
    def ensure_async(self):
        """Spawn if needed (non-blocking); True if alive or ready."""
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return True
            if time.time() < self._parked_until:
                return False
            if not self.paths_ok():
                self.last_error = "paths_missing"
                return False
            return self._spawn_locked()

    def _spawn_locked(self):
        env = _utf8_env()
        env.setdefault("PYTORCH_CUDA_ALLOC_CONF",
                       "expandable_segments:True")
        env.setdefault("HF_HUB_OFFLINE", "1")
        stderr = subprocess.DEVNULL
        try:
            log_dir = os.path.join(_repo_root(), "logs")
            os.makedirs(log_dir, exist_ok=True)
            stderr = open(os.path.join(log_dir, "voxcpm-worker.log"),
                          "ab")
        except Exception:
            pass
        try:
            proc = subprocess.Popen(
                [self.python, self.worker, "--model", self.model,
                 "--ref", self.ref, "--parent-pid", str(os.getpid())],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=stderr, env=env, cwd=_repo_root(),
                text=True, encoding="utf-8", errors="replace",
                bufsize=1, creationflags=NO_WINDOW)
        except Exception as exc:
            self.last_error = "spawn_" + type(exc).__name__
            self._park_locked()
            return False
        self._proc = proc
        self._ready = False
        self.started_at = time.time()
        responses = queue.Queue()
        self._responses = responses
        threading.Thread(target=self._reader, args=(proc, responses),
                         daemon=True).start()
        return True

    def _park_locked(self):
        self._parked_until = time.time() + self.cooldown_s
        self._restart_budget = 1     # fresh budget after the cooldown

    def _reader(self, proc, responses):
        try:
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except Exception:
                    continue        # stray library print; not protocol
                if "ready" in msg:
                    with self._lock:
                        if self._proc is proc and msg.get("ready"):
                            self._ready = True
                            self.ready_at = time.time()
                            self.warmup_s = msg.get("total_s")
                            self._restart_budget = 1
                            self.last_error = ""
                            self._write_status_file(msg)
                        elif self._proc is proc:
                            self.last_error = str(
                                msg.get("error") or "load_failed")
                    continue
                responses.put(msg)
        except Exception:
            pass
        self._handle_death(proc)

    def _write_status_file(self, ready_msg):
        """logs/voxcpm-status.json: external proof the worker is warm
        (the service process itself has no other status surface)."""
        try:
            log_dir = os.path.join(_repo_root(), "logs")
            os.makedirs(log_dir, exist_ok=True)
            with open(os.path.join(log_dir, "voxcpm-status.json"),
                      "w", encoding="utf-8") as fh:
                json.dump({"ready": True, "pid": self._proc.pid,
                           "warmup_total_s": ready_msg.get("total_s"),
                           "load_s": ready_msg.get("load_s"),
                           "warmup_gen_s": ready_msg.get("warmup_s"),
                           "gpu_used_mib": ready_msg.get("gpu_used_mib"),
                           "ts": time.time()}, fh)
        except Exception:
            pass

    def _handle_death(self, proc):
        """Worker exited: restart once, then park (Piper meanwhile)."""
        with self._lock:
            if self._proc is not proc:
                return              # already replaced/killed on purpose
            was_ready = self._ready
            self._proc = None
            self._ready = False
            if not self.last_error:
                self.last_error = "worker_exited_%s" % proc.poll()
            if self._restart_budget > 0 and self.paths_ok():
                self._restart_budget -= 1
                self._spawn_locked()
            else:
                self._park_locked()
            return was_ready

    def shutdown(self):
        with self._lock:
            proc, self._proc = self._proc, None
            self._ready = False
            self._parked_until = time.time() + self.cooldown_s
        if proc is not None and proc.poll() is None:
            try:
                proc.stdin.write('{"cmd": "shutdown"}\n')
                proc.stdin.flush()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    # -- synthesis -----------------------------------------------------
    def synthesize(self, text, wav_path):
        """Wav path on success, None if warming/failed (caller: Piper)."""
        if not self.ready():
            self.ensure_async()     # background warmup; never block
            return None
        with self._req_lock:
            with self._lock:
                proc, responses = self._proc, self._responses
            if proc is None or proc.poll() is not None:
                return None
            try:
                proc.stdin.write(json.dumps(
                    {"text": str(text), "out": str(wav_path)},
                    ensure_ascii=False) + "\n")
                proc.stdin.flush()
            except Exception as exc:
                self.last_error = "write_" + type(exc).__name__
                self._kill(proc)
                return None
            try:
                msg = responses.get(timeout=self.timeout_s)
            except queue.Empty:
                # A late reply would desync the protocol: kill and let
                # the death handler restart it once.  Piper this time.
                self.last_error = "timeout"
                self._kill(proc)
                return None
            if not msg.get("ok"):
                self.last_error = str(msg.get("error") or "synth_failed")
                return None
            if not (os.path.isfile(wav_path)
                    and os.path.getsize(wav_path) > 1000
                    and _wav_seconds(wav_path) > 0.1):
                self.last_error = "bad_wav"
                return None
            self.last_gen_s = msg.get("gen_s")
            self.last_error = ""
            return str(wav_path)

    def _kill(self, proc):
        try:
            proc.kill()
        except Exception:
            pass
        # Reader thread sees EOF and runs _handle_death (restart once).


_voxcpm_workers = {}
_voxcpm_workers_lock = threading.Lock()


def _voxcpm_worker(config):
    cfg = dict(config or {})
    key = (str(cfg.get("voxcpm_python") or ""),
           str(cfg.get("voxcpm_worker") or ""),
           str(cfg.get("voxcpm_ref") or ""),
           str(cfg.get("voxcpm_model") or ""))
    with _voxcpm_workers_lock:
        worker = _voxcpm_workers.get(key)
        if worker is None:
            worker = _VoxCpmWorker(cfg)
            _voxcpm_workers[key] = worker
        else:
            worker.timeout_s = float(cfg.get("voxcpm_timeout_s") or 30)
            worker.cooldown_s = float(
                cfg.get("voxcpm_restart_cooldown_s") or 300)
        return worker


def start_voxcpm_warmup(config=None):
    """Kick the worker spawn now (service startup); never blocks."""
    cfg = dict(config or {})
    if not cfg.get("voxcpm_enabled"):
        return False
    return _voxcpm_worker(cfg).ensure_async()


def voxcpm_status(config=None):
    cfg = dict(config or {})
    if not cfg.get("voxcpm_enabled"):
        return {"enabled": False, "ready": False, "warming": False}
    status = _voxcpm_worker(cfg).status()
    status["enabled"] = True
    return status


def shutdown_voxcpm_workers():
    """Tests / clean exit: stop every spawned worker."""
    with _voxcpm_workers_lock:
        workers = list(_voxcpm_workers.values())
        _voxcpm_workers.clear()
    for worker in workers:
        worker.shutdown()


class VoxCpmBackend(Backend):
    """Live G voice via the persistent worker.  available() means
    READY to synthesize now; enabled-but-warming reports honestly in
    reason() and speak() falls through to Piper meanwhile."""
    name = "voxcpm"

    def enabled(self):
        return bool(self.config.get("voxcpm_enabled"))

    def _worker(self):
        return _voxcpm_worker(self.config)

    def available(self):
        return self.enabled() and self._worker().ready()

    def reason(self):
        if not self.enabled():
            return "disabled (set voxcpm_enabled)"
        worker = self._worker()
        if not worker.paths_ok():
            return ("paths missing: python=%s worker=%s ref=%s"
                    % (worker.python, worker.worker, worker.ref))
        status = worker.status()
        if status["ready"]:
            return "ready: worker pid %s, warmup %ss" % (
                status["pid"], status["warmup_s"])
        if status["warming"]:
            return "warming up in background (Piper meanwhile)"
        if status["parked"]:
            return "parked after failures: %s (Piper meanwhile)" % (
                status["last_error"] or "?")
        return "not started yet (spawns on service start / first reply)"

    def synthesize(self, text, wav_path):
        if not self.enabled():
            return None
        result = self._worker().synthesize(text, wav_path)
        self.last_error = self._worker().last_error
        return result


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
    """Honest report: every backend, available or why not, online flagged.
    Order cache > voxcpm (if ready) > piper: chosen is voxcpm only
    when the worker is actually ready, never while it warms up."""
    backends = []
    chosen = None
    voxcpm = VoxCpmBackend(config)
    if voxcpm.available():
        chosen = "voxcpm"
    backends.append({"name": "voxcpm", "available": voxcpm.available(),
                     "online": False, "reason": voxcpm.reason()})
    for cls in _BACKEND_CLASSES:
        backend = cls(config)
        ok = backend.available()
        if ok and chosen is None:
            chosen = backend.name
        backends.append({"name": backend.name, "available": ok,
                         "online": backend.online,
                         "reason": backend.reason()})
    return {"chosen": chosen, "backends": backends,
            "voxcpm": voxcpm_status(config),
            "voice_cache": voice_cache_status(config)}


# ---------------------------------------------------------------------------
# G-voice phrase cache: pre-generated VoxCPM2 wavs, hash-addressed
# ---------------------------------------------------------------------------
_HARAKAT = "ًٌٍَُِّْٰـ"


def normalize_cache_text(text):
    """Fold a phrase for cache lookup: harakat/hamza/ة/ى/punctuation
    differences must not miss («خلاص، لغيت.» == «خلاص لغيت»)."""
    t = str(text or "")
    for ch in _HARAKAT:
        t = t.replace(ch, "")
    t = (t.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
          .replace("ة", "ه").replace("ى", "ي").replace("ؤ", "و")
          .replace("ئ", "ي"))
    t = re.sub(r"[؟?،,.!؛;:«»\"'()\[\]…\-]", " ", t)
    return " ".join(t.lower().split())


def cache_filename(text):
    digest = hashlib.sha256(
        normalize_cache_text(text).encode("utf-8")).hexdigest()[:24]
    return "g-%s.wav" % digest


def voice_cache_dir(config=None):
    """Config voice_cache_dir (or env VOICE_CACHE_DIR); a relative
    value resolves against the repo root, default <repo>/voice_cache."""
    cfg = config or {}
    raw = cfg.get("voice_cache_dir") or os.environ.get("VOICE_CACHE_DIR")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if not raw:
        return os.path.join(root, "voice_cache")
    raw = os.path.expandvars(os.path.expanduser(str(raw)))
    return raw if os.path.isabs(raw) else os.path.join(root, raw)


def cached_wav_path(text, config=None):
    """Path of the pre-generated G wav for text, or None on a miss.
    A corrupt/truncated cache file is a miss, never a silent reply."""
    path = os.path.join(voice_cache_dir(config), cache_filename(text))
    try:
        if os.path.isfile(path) and os.path.getsize(path) > 1000 \
                and _wav_seconds(path) > 0.1:
            return path
    except Exception:
        pass
    return None


def voice_cache_status(config=None):
    directory = voice_cache_dir(config)
    try:
        entries = len([f for f in os.listdir(directory)
                       if f.startswith("g-") and f.endswith(".wav")])
    except Exception:
        entries = 0
    return {"dir": directory, "entries": entries}


# ---------------------------------------------------------------------------
# Speaker: synthesize + play, stoppable («قف»), echo-guard state
# ---------------------------------------------------------------------------
def _wav_seconds(path):
    try:
        with wave.open(str(path), "rb") as wav:
            return wav.getnframes() / float(wav.getframerate() or 22050)
    except Exception:
        return 0.0


def _trim_silence(data, sampwidth, channels, rate,
                  threshold=328, keep_ms=30):
    """Trim leading/trailing near-silence from 16-bit PCM frames.

    Piper pads each synthesis with ~0.17s lead + ~0.07s trail; left in,
    concatenated chunks get an audible hole at every seam. Keep a small
    pad so word onsets are never clipped.
    """
    if sampwidth != 2 or not data:
        return data
    import struct
    frame = sampwidth * max(1, channels)
    samples = struct.unpack("<%dh" % (len(data) // 2), data)
    first = last = None
    for i, s in enumerate(samples):
        if abs(s) >= threshold:
            if first is None:
                first = i
            last = i
    if first is None:
        return data
    keep = int(rate * keep_ms / 1000) * max(1, channels)
    start = max(0, first - keep)
    end = min(len(samples), last + 1 + keep)
    # Align to whole frames.
    start -= start % max(1, channels)
    return data[start * 2:end * 2] if frame else data


def _concat_wavs(pieces, out_path, pause_ms=120):
    """Concatenate same-format wavs into ONE utterance wav.

    Each piece is silence-trimmed; between pieces a single controlled
    pause (sentence breath) replaces Piper's padding holes. A single
    piece is trimmed too, so playback starts promptly.
    """
    frames = []
    params = None
    for piece in pieces:
        try:
            with wave.open(str(piece), "rb") as wav:
                if params is None:
                    params = wav.getparams()
                data = wav.readframes(wav.getnframes())
                frames.append(_trim_silence(
                    data, wav.getsampwidth(), wav.getnchannels(),
                    wav.getframerate()))
        except Exception:
            continue
    if not frames or params is None:
        return False
    pause = b""
    if len(frames) > 1 and params.sampwidth == 2:
        pause = b"\x00\x00" * int(
            params.framerate * pause_ms / 1000) * params.nchannels
    with wave.open(str(out_path), "wb") as wav:
        wav.setparams(params)
        for i, data in enumerate(frames):
            if i and pause:
                wav.writeframes(pause)
            wav.writeframes(data)
    return os.path.isfile(out_path) and os.path.getsize(out_path) > 100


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
        self.last_source = ""       # "cache" (G) or backend name (Piper…)
        self.last_error = ""        # error TYPE only, never the text
        self.skipped_words = 0
        self._play_lock = threading.Lock()   # one playback path, ever
        self._last_utterance = ("", 0.0, 0.0)  # text, start, seconds
        # Kick VoxCPM warmup in the background right away (spawn is
        # non-blocking; Piper speaks until the worker reports ready).
        try:
            start_voxcpm_warmup(config)
        except Exception:
            pass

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
        # Utterance dedupe: the identical reply re-issued while it is
        # still playing (or just finished) is the echo bug Ahmed heard
        # («بيردد مرتين زي الصدا») — play it once only.
        last_text, last_start, last_seconds = self._last_utterance
        if text == last_text and \
                time.time() - last_start < last_seconds + 1.5:
            return True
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

    def _log_error(self, backend_name, error_type):
        """Log error type only (no spoken text) for diagnosis."""
        self.last_error = "%s:%s" % (backend_name, error_type)
        try:
            log_dir = os.path.join(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__))), "logs")
            os.makedirs(log_dir, exist_ok=True)
            with open(os.path.join(log_dir, "tts-errors.jsonl"),
                      "a", encoding="utf-8") as fh:
                fh.write('{"ts": %.0f, "backend": "%s", "error": "%s"}\n'
                         % (time.time(), backend_name, error_type))
        except Exception:
            pass

    def _synth_chunk(self, backend, chunk, wav_path):
        """Synthesize one chunk; on failure bisect down to words and
        skip only the word that breaks the backend, never the reply."""
        if backend.synthesize(chunk, wav_path):
            return True
        words = chunk.split()
        if len(words) <= 1:
            self.skipped_words += 1
            self._log_error(backend.name,
                            backend.last_error or "synthesize_failed")
            return False
        mid = len(words) // 2
        ok = False
        pieces = []
        for part in (" ".join(words[:mid]), " ".join(words[mid:])):
            fd, piece = tempfile.mkstemp(suffix=".wav", prefix="va-tts-")
            os.close(fd)
            if self._synth_chunk(backend, part, piece):
                pieces.append(piece)
                ok = True
            else:
                try:
                    os.unlink(piece)
                except OSError:
                    pass
        if ok:
            _concat_wavs(pieces, wav_path)
        for piece in pieces:
            try:
                os.unlink(piece)
            except OSError:
                pass
        return ok

    def _synthesize(self, text, wav_path):
        """Synthesize a cache-miss reply; return the source name or None.

        Order: voxcpm (only if the worker is ready -- warming/failure
        falls through instantly) > chosen backend > other real
        backends.  Null (silent) never counts as success unless
        explicitly chosen: a silent pill must be reported as failure,
        not pretended spoken.
        """
        voxcpm = VoxCpmBackend(self.config)
        if voxcpm.enabled():
            if voxcpm.synthesize(text, wav_path):
                return "voxcpm"
            if voxcpm.last_error and voxcpm.last_error != "paths_missing":
                self._log_error("voxcpm", voxcpm.last_error)
        candidates = [self.backend]
        for cls in _BACKEND_CLASSES:
            if cls.name in (self.backend.name, "null"):
                continue
            alt = cls(self.config)
            if alt.available():
                candidates.append(alt)
        for backend in candidates:
            pieces = []
            ok = True
            for chunk in chunk_text(text):
                fd, piece = tempfile.mkstemp(suffix=".wav",
                                             prefix="va-tts-")
                os.close(fd)
                if self._synth_chunk(backend, chunk, piece):
                    pieces.append(piece)
                else:
                    ok = False
                    try:
                        os.unlink(piece)
                    except OSError:
                        pass
            if pieces and _concat_wavs(pieces, wav_path):
                for piece in pieces:
                    try:
                        os.unlink(piece)
                    except OSError:
                        pass
                if backend is not self.backend:
                    self._log_error(self.backend.name,
                                    "fell_back_to_" + backend.name)
                return backend.name
            for piece in pieces:
                try:
                    os.unlink(piece)
                except OSError:
                    pass
            self._log_error(backend.name,
                            backend.last_error or "synthesize_failed")
        return None

    def _speak_now(self, text, on_start=None):
        # Serialize: two threads can never play over each other.
        with self._play_lock:
            return self._speak_locked(text, on_start)

    def _speak_locked(self, text, on_start=None):
        # G-cache first: a pre-generated fixed phrase plays instantly,
        # no synthesis at all.  Miss -> Piper path below, unchanged.
        cached = cached_wav_path(text, self.config)
        if cached is not None:
            seconds = _wav_seconds(cached)
            with self._lock:
                if self._stopped:
                    return False
                self.last_source = "cache"
                self._speaking_until = time.time() + seconds
                self._last_utterance = (text, time.time(), seconds)
            if on_start is not None:
                try:
                    on_start(seconds)
                except Exception:
                    pass
            try:
                return bool(self._play(cached, seconds))
            finally:
                with self._lock:
                    if not self._stopped:
                        self._speaking_until = min(
                            self._speaking_until, time.time())
        fd, wav_path = tempfile.mkstemp(suffix=".wav", prefix="va-tts-")
        os.close(fd)
        try:
            source = self._synthesize(text, wav_path)
            if not source:
                return False
            self.last_source = source
            seconds = _wav_seconds(wav_path) or max(
                1.0, 0.35 * len(text.split()))
            with self._lock:
                if self._stopped:
                    return False
                self._speaking_until = time.time() + seconds
                self._last_utterance = (text, time.time(), seconds)
            if on_start is not None:
                # Playback is starting now with a known duration: the
                # pill typewriter syncs word reveal to this exactly.
                try:
                    on_start(seconds)
                except Exception:
                    pass
            return bool(self._play(wav_path, seconds))
        finally:
            with self._lock:
                if not self._stopped:
                    self._speaking_until = min(
                        self._speaking_until, time.time())
            try:
                os.unlink(wav_path)
            except OSError:
                pass

    def _log_play(self, player, seconds):
        """One line per utterance actually played (hash, never text)."""
        try:
            import hashlib
            log_dir = os.path.join(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__))), "logs")
            os.makedirs(log_dir, exist_ok=True)
            digest = hashlib.sha1(
                self.last_text.encode("utf-8")).hexdigest()[:10]
            with open(os.path.join(log_dir, "tts-play.jsonl"),
                      "a", encoding="utf-8") as fh:
                fh.write('{"ts": %.0f, "pid": %d, "player": "%s", '
                         '"source": "%s", "seconds": %.2f, '
                         '"utterance": "%s"}\n'
                         % (time.time(), os.getpid(), player,
                            self.last_source or "?", seconds, digest))
        except Exception:
            pass

    def _play(self, wav_path, seconds):
        if sys.platform == "win32":
            try:
                import winsound
                # winsound.PlaySound returns None on success (it raises
                # RuntimeError on failure). Treating None as failure
                # fell through to ffplay below, so BOTH played the same
                # wav overlapping — Ahmed's echo («بيردد مرتين زي
                # الصدا», tts-errors.jsonl: PlaySound_returned_false).
                winsound.PlaySound(
                    wav_path,
                    winsound.SND_FILENAME | winsound.SND_ASYNC)
                self._log_play("winsound", seconds)
                deadline = time.time() + seconds
                while time.time() < deadline and not self._stopped:
                    time.sleep(0.05)
                return True
            except Exception as exc:
                self._log_error("winsound", type(exc).__name__)
                return False   # never a second player on Windows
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
            return False
        with self._lock:
            self._proc = subprocess.Popen(
                player + [wav_path],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=NO_WINDOW)
        self._log_play(player[0], seconds)
        try:
            return self._proc.wait(timeout=seconds + 5) == 0
        except subprocess.TimeoutExpired:
            self.stop()
            return False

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


_speaker_lock = threading.Lock()


def _speaker(backend=None, config=None):
    """ONE Speaker per process, always.

    wake_service passes config=self.cfg on every speak(); creating a
    fresh Speaker per call meant stop()/is_speaking()/echo-guard (which
    read the default speaker) never saw the voice actually playing.
    """
    global _default_speaker
    with _speaker_lock:
        if _default_speaker is None:
            _default_speaker = Speaker(backend=backend, config=config)
        else:
            if config is not None:
                _default_speaker.config = config
            if backend is not None:
                _default_speaker.backend = backend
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


def last_error():
    """Last TTS error as backend:type (never the spoken text)."""
    return _default_speaker.last_error if _default_speaker else ""


def synthesize_to_wav(text, path, backend=None, config=None):
    """Synthesize to a wav file for verification; path or None."""
    speaker = Speaker(backend=backend, config=config)
    if speaker._synthesize(truncate_for_speech(text), str(path)):
        return str(path)
    return None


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
