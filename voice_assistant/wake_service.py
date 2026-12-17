"""Always-listening wake service: say «يا مساعد», no terminal, no click.

How it works (all local, free, no account):
  microphone -> energy VAD (numpy, near-zero idle CPU) -> only real speech
  segments are transcribed by a warm faster-whisper large-v3-turbo on the
  GPU (CPU fallback) -> wake-phrase match («يا مساعد» + STT-confusion
  aliases) -> ambient cloud glow + command capture -> plan -> Arabic
  confirmation dialog and/or voice «تمام» -> execute.  Red actions never
  execute.  «قف» cancels.  A tray icon shows listening/paused and offers
  Pause/Resume/Quit; Ctrl+Alt+Q also quits.

Privacy: audio lives in a rolling in-memory buffer only.  Nothing is saved
or sent anywhere; the log records event kinds, not transcripts.

Run hidden on Windows:
    pythonw -m voice_assistant.wake_service
Simulate with WAV files (dry-run, nothing executes):
    python -m voice_assistant.wake_service --simulate a.wav b.wav
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .core import KILL, ROOT, Plan, log as action_log, make_plan
from .wake import WakeWordDetector, detect_wake_word, normalize_text

SAMPLE_RATE = 16000
FRAME_MS = 30
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000
DEFAULT_MIC = "Microphone Array (Realtek(R) Audio)"
WAKE_PROMPT = ("كلام بالعامية المصرية: يا مساعد، افتح جوجل، دور على سعر "
               "الدولار النهارده، تمام، ايوه، لأ، قف، شكراً يا ريس.")
# Ahmed's confirm semantics (2026-12-17): ALLOW = تمام، موافق، يلا بينا،
# يلا، اوك، اوكي، معاك + equivalents.  STOP/DENY = لا، وقف، متعملش كدا +
# equivalents.  Negation always wins («لا يلا» = stop); ambiguous = None
# (re-ask once, then cancel — never execute on ambiguity).
CONFIRM_YES = {"تمام", "موافق", "يلا", "يالا", "اوك", "أوك", "اوكي", "أوكي",
               "معاك", "ايوه", "ايوة", "أيوه", "اه", "ماشي", "اعملها",
               "نفذ", "دوس", "كمل", "صح", "حاضر", "اتفضل", "go", "okay",
               "ok", "yes", "tamam", "بينا"}
CONFIRM_NO = {"لا", "لأ", "وقف", "متعملش", "ماتعملش", "متعمل", "استنى",
              "استني", "الغي", "إلغاء", "الغاء", "بلاش", "سيبك", "رجع",
              "قف", "stop", "cancel", "no", "مش"}
CONFIRM_NO_PHRASES = ("متعملش كدا", "ماتعملش كدا", "متعملش كده",
                      "مش دلوقتي", "لا يلا", "لأ يلا", "سيبك منه",
                      "بلاش دلوقتي", "وقف كدا")
STOP_WORDS = {"قف", "وقف", "stop", "الغي", "إلغاء", "استنى", "استني"}


def _load_cfg() -> dict:
    try:
        return json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


# ---------------------------------------------------------------- VAD ----
@dataclass
class Segment:
    audio: object                 # np.float32 mono 16 kHz
    started_at: float             # stream clock seconds
    ended_at: float
    peak_dbfs: float = -99.0


class EnergyVAD:
    """Adaptive energy voice-activity detector over 30 ms frames.

    Idle cost is a few numpy ops per frame.  A segment is emitted after
    `silence_ms` of quiet following speech, with pre-roll so the first
    syllable of «يا مساعد» is never clipped.
    """

    def __init__(self, silence_ms: int = 700, min_speech_ms: int = 350,
                 max_segment_s: float = 12.0, pre_roll_ms: int = 300,
                 abs_threshold_dbfs: float = -48.0, margin_db: float = 11.0):
        self.silence_frames = max(1, silence_ms // FRAME_MS)
        self.min_speech_frames = max(1, min_speech_ms // FRAME_MS)
        self.max_frames = int(max_segment_s * 1000 // FRAME_MS)
        self.pre_roll_frames = max(0, pre_roll_ms // FRAME_MS)
        self.abs_threshold = abs_threshold_dbfs
        self.margin = margin_db
        self.noise_floor_db = -70.0
        self._pre: list = []
        self._buf: list = []
        self._speech_frames = 0
        self._silence_run = 0
        self._in_speech = False
        self._clock = 0.0
        self._seg_start = 0.0

    @staticmethod
    def _dbfs(frame) -> float:
        import numpy as np
        rms = float(np.sqrt(np.mean(np.square(frame, dtype=np.float64))))
        return -99.0 if rms <= 1e-9 else 20.0 * float(np.log10(rms))

    def feed(self, frame) -> Segment | None:
        """Feed one 30 ms float32 frame; return a finished segment or None."""
        import numpy as np
        frame = np.asarray(frame, dtype=np.float32).reshape(-1)
        self._clock += FRAME_MS / 1000.0
        level = self._dbfs(frame)
        threshold = max(self.abs_threshold, self.noise_floor_db + self.margin)
        is_speech = level > threshold
        if not is_speech and not self._in_speech:
            # Track the room noise floor slowly, only while quiet.
            self.noise_floor_db = 0.97 * self.noise_floor_db + 0.03 * level
            self._pre.append(frame)
            del self._pre[: max(0, len(self._pre) - self.pre_roll_frames)]
            return None
        if not self._in_speech:
            self._in_speech = True
            self._seg_start = self._clock - len(self._pre) * FRAME_MS / 1000.0
            self._buf = list(self._pre)
            self._pre = []
            self._speech_frames = 0
            self._silence_run = 0
        self._buf.append(frame)
        if is_speech:
            self._speech_frames += 1
            self._silence_run = 0
        else:
            self._silence_run += 1
        done = (self._silence_run >= self.silence_frames
                or len(self._buf) >= self.max_frames)
        if not done:
            return None
        return self._finish()

    def flush(self) -> Segment | None:
        return self._finish() if self._in_speech else None

    def _finish(self) -> Segment | None:
        import numpy as np
        buf, speech = self._buf, self._speech_frames
        self._buf, self._pre = [], []
        self._in_speech = False
        self._speech_frames = self._silence_run = 0
        if speech < self.min_speech_frames or not buf:
            return None
        audio = np.concatenate(buf).astype(np.float32)
        peak = float(np.max(np.abs(audio))) if audio.size else 0.0
        return Segment(audio=audio, started_at=self._seg_start,
                       ended_at=self._clock,
                       peak_dbfs=-99.0 if peak <= 0 else 20 * float(np.log10(peak)))


# ------------------------------------------------------------- STT warm ----
class WarmTranscriber:
    """faster-whisper kept loaded so wake latency is transcribe-only."""

    def __init__(self, model_name: str):
        # Model is cached locally; never phone home at service start.
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        from faster_whisper import WhisperModel
        self.model_name = model_name
        self.device = "cpu/int8"
        try:
            import ctranslate2
            if ctranslate2.get_cuda_device_count() > 0:
                self.model = WhisperModel(model_name, device="cuda",
                                          compute_type="float16")
                self.device = "cuda/float16"
                self._warm_up()
                return
        except Exception:
            pass
        self.model = WhisperModel(model_name, device="cpu", compute_type="int8")
        self._warm_up()

    def _warm_up(self) -> None:
        """First CUDA transcribe costs ~3 s; pay it at startup, not on wake."""
        try:
            import numpy as np
            t = np.arange(16000) / 16000
            tone = (0.05 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
            list(self.model.transcribe(tone, language="ar", beam_size=1)[0])
        except Exception:
            pass

    def transcribe(self, audio) -> str:
        segments, _info = self.model.transcribe(
            audio, language="ar", initial_prompt=WAKE_PROMPT,
            vad_filter=True, beam_size=1)
        return " ".join(s.text.strip() for s in segments).strip()


# ---------------------------------------------------------------- glow ----
class GlowController:
    """Owns one overlay subprocess; state via file; never leaves it stuck."""

    def __init__(self, enabled: bool = True):
        self.enabled = enabled and sys.platform == "win32"
        self.proc: subprocess.Popen | None = None
        self.state_file = ROOT / "logs" / "wake-overlay-state.txt"

    def _write(self, state: str) -> None:
        try:
            self.state_file.parent.mkdir(exist_ok=True)
            self.state_file.write_text(state, encoding="utf-8")
        except Exception:
            pass

    def show(self, state: str = "listening") -> None:
        if not self.enabled:
            return
        self._write(state)
        if self.proc is not None and self.proc.poll() is None:
            return
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        exe = str(pythonw) if pythonw.exists() else sys.executable
        try:
            self.proc = subprocess.Popen(
                [exe, "-m", "voice_assistant.overlay", "--state", state,
                 "--state-file", str(self.state_file), "--seconds", "60",
                 "--parent-pid", str(os.getpid()), "--thickness", "110"],
                cwd=str(ROOT), stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:
            self.proc = None

    def set_state(self, state: str) -> None:
        if self.enabled:
            self._write(state)

    def hide(self) -> None:
        if not self.enabled:
            return
        self._write("done")
        proc, self.proc = self.proc, None
        if proc is None:
            return

        def _reap():
            try:
                proc.wait(timeout=2.5)
            except Exception:
                try:
                    self._write("off")
                    proc.wait(timeout=1.5)
                except Exception:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
        threading.Thread(target=_reap, daemon=True).start()


# -------------------------------------------------------- confirm dialog ----
class ConfirmDialog:
    """Arabic RTL WinForms dialog (تمام / إلغاء), no terminal involved."""

    def __init__(self):
        self.proc: subprocess.Popen | None = None

    def open(self, title: str, text: str, timeout_s: int = 15) -> None:
        script = ROOT / "scripts" / "confirm-dialog.ps1"
        env = dict(os.environ, VA_CONFIRM_TITLE=title, VA_CONFIRM_TEXT=text,
                   VA_CONFIRM_TIMEOUT=str(timeout_s))
        self.proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass",
             "-WindowStyle", "Hidden", "-File", str(script)],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def poll(self) -> bool | None:
        """True = تمام clicked, False = إلغاء/timeout, None = still open."""
        if self.proc is None:
            return False
        code = self.proc.poll()
        if code is None:
            return None
        return code == 0

    def close(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.terminate()
            except Exception:
                pass
        self.proc = None


def describe_plan_ar(plan: Plan) -> str:
    parts = []
    for a in plan.actions:
        if a.kind == "search":
            parts.append(f"هبحث في جوجل عن: {a.value}")
        elif a.kind == "open_url":
            parts.append(f"هفتح: {a.target}")
        elif a.kind == "screenshot":
            parts.append("هاخد صورة للشاشة")
        elif a.kind == "answer":
            parts.append(a.value or a.target)
        elif a.kind == "note":
            parts.append(f"سمعتك بتقول: {a.value}")
        elif a.kind == "open_app":
            parts.append(f"هفتح {a.value}")
        elif a.kind == "close_app":
            parts.append(f"هقفل {a.value}، ولو فيه شغل مش محفوظ هيطلب حفظ")
        elif a.kind in ("choose_app", "choose_close"):
            names = [e.get("name", "") for e in json.loads(a.value or "[]")]
            verb = "أقفل" if a.kind == "choose_close" else "أفتح"
            parts.append(f"تقصد {verb} " + " ولا ".join(names) + "؟")
        elif a.kind == "device":
            try:
                from .device_control import describe_ar
                parts.append(describe_ar(json.loads(a.value or "{}")))
            except Exception:
                parts.append(a.target)
        elif a.kind == "screen":
            try:
                from .screen_control import describe_ar
                parts.append(describe_ar(json.loads(a.value or "{}")))
            except Exception:
                parts.append(a.target)
        else:
            parts.append(f"{a.kind}: {a.target or a.value}")
    return "\n".join(parts) or "مفيش إجراء واضح."


def parse_confirm(text: str) -> bool | None:
    """Semantic confirm classifier with negation priority.

    Any stop/negation wins over allow words («لا يلا» = stop,
    «تمام بس متعملش كدا» = stop).  «مش» alone negates («مش موافق»).
    Ambiguous/uncertain (no clear allow or deny) returns None so the
    caller re-asks once and then cancels — never executes.
    """
    normalized = normalize_text(text)
    if not normalized:
        return None
    for phrase in CONFIRM_NO_PHRASES:
        if normalize_text(phrase) in normalized:
            return False
    words = set(normalized.split())
    if words & {normalize_text(w) for w in CONFIRM_NO}:
        return False
    if words & {normalize_text(w) for w in CONFIRM_YES}:
        return True
    return None


# -------------------------------------------------------------- service ----
@dataclass
class WakeService:
    cfg: dict = field(default_factory=_load_cfg)
    transcriber: object = None          # WarmTranscriber or fake in tests
    glow: GlowController = field(default_factory=GlowController)
    dialog_factory: object = ConfirmDialog
    executor_factory: object = None     # callable -> executor with run/close
    speaker: object = None              # callable(text)->bool, tests inject
    pill_show: object = None            # callable(state,sub,seconds), tests inject
    dry_run: bool = False
    auto_confirm: bool | None = None    # simulation only
    command_timeout_s: float = 8.0
    confirm_timeout_s: float = 15.0
    events: list = field(default_factory=list)
    paused: bool = False
    _awaiting_command_until: float = 0.0
    _last_activation: float = 0.0
    _last_dictation: dict = field(default_factory=dict)

    def __post_init__(self):
        self.detector = WakeWordDetector.from_config(self.cfg)

    # -- helpers ------------------------------------------------------
    def _event(self, kind: str, **kw) -> dict:
        ev = {"ts": round(time.time(), 3), "event": kind, **kw}
        self.events.append(ev)
        try:
            action_log({"wake_service": ev})
        except Exception:
            pass
        return ev

    def _executor(self):
        if self.executor_factory is not None:
            return self.executor_factory()
        if self.dry_run:
            from .executor import DesktopExecutor
            return DesktopExecutor(dry_run=True)
        # Real default Chrome profile via OS shell: ephemeral Playwright
        # profile triggered Google /sorry and auto-closed (Ahmed live
        # defect 2026-12-17).  Shell-opened window stays open.
        from .executor import ShellBrowserExecutor
        return ShellBrowserExecutor()

    def _pill(self, state: str, sub: str = "", seconds: float = 4.0,
              typewriter_seconds: float = 0.0) -> None:
        """B-glass panel: expands upward, auto-grows with text, and with
        typewriter_seconds reveals words in sync with the spoken reply."""
        if not self.cfg.get("pill_enabled", True):
            return
        try:
            if self.pill_show is not None:
                self.pill_show(state, sub, seconds)
            elif not self.dry_run:
                from .pill import show_pill
                show_pill(state, sub=sub, seconds=seconds,
                          typewriter_seconds=typewriter_seconds)
        except Exception:
            pass

    # -- main segment handling ---------------------------------------
    def handle_segment(self, segment: Segment,
                       next_segment=None) -> list:
        """Process one speech segment.

        `next_segment(timeout_s)` optionally supplies the following spoken
        segment (command after a bare wake phrase, or a voice تمام/لأ).
        Returns the events produced.
        """
        start = len(self.events)
        if self.paused or KILL.exists():
            return []
        t0 = time.time()
        awaiting = time.time() < self._awaiting_command_until
        # Wake phrase lives at the start: for long room/TV speech, check
        # only the first 5 s and transcribe the full segment solely when
        # it actually woke us (or we are already awaiting a command).
        head = segment.audio
        long_segment = len(segment.audio) > int(5.5 * SAMPLE_RATE)
        if long_segment and not awaiting:
            head = segment.audio[: int(5 * SAMPLE_RATE)]
        text = self.transcriber.transcribe(head)
        stt_s = round(time.time() - t0, 3)
        if not text:
            return []
        words = set(normalize_text(text).split())
        if words & {normalize_text(w) for w in STOP_WORDS} and \
                len(words) <= 3:
            self.glow.hide()
            self._awaiting_command_until = 0.0
            self._event("stop_word", stt_s=stt_s)
            return self.events[start:]

        wake = detect_wake_word(text, self.detector.phrase,
                                self.detector.aliases)
        if wake.detected and long_segment and not awaiting:
            text = self.transcriber.transcribe(segment.audio)
            wake = detect_wake_word(text, self.detector.phrase,
                                    self.detector.aliases)
        if not wake.detected and not awaiting:
            self._event("speech_no_wake", stt_s=stt_s)
            return self.events[start:]

        command = wake.command if wake.detected else normalize_text(text)
        self._event("wake", stt_s=stt_s, alias=wake.matched_alias,
                    bare=not bool(command))
        self.glow.show("listening")
        self._pill("listening", seconds=6)
        if not command:
            # Bare «يا مساعد»: glow is on, listen for the command itself.
            self._awaiting_command_until = time.time() + self.command_timeout_s
            if next_segment is None:
                return self.events[start:]
            seg = next_segment(self.command_timeout_s)
            self._awaiting_command_until = 0.0
            if seg is None:
                self.glow.hide()
                self._event("command_timeout")
                return self.events[start:]
            text2 = self.transcriber.transcribe(seg.audio)
            wake2 = detect_wake_word(text2, self.detector.phrase,
                                     self.detector.aliases)
            command = wake2.command if wake2.detected else normalize_text(text2)
            if not command or parse_confirm(command) is False:
                self.glow.hide()
                self._event("command_cancelled")
                return self.events[start:]
        self._run_command(command, next_segment)
        return self.events[start:]

    def _run_command(self, command: str, next_segment) -> None:
        self.glow.set_state("thinking")
        self._pill("thinking", seconds=6)
        plan = make_plan(command, self.cfg)
        kinds = [f"{a.kind}/{a.risk}" for a in plan.actions]
        self._event("plan", actions=kinds)
        try:
            for action in plan.actions:
                if KILL.exists():
                    self._event("kill_switch")
                    break
                if action.risk == "red":
                    self._event("red_blocked", action_kind=action.kind)
                    self._pill("error", "ده لازم يتعمل يدوي", 5)
                    self._notify("ده لازم يتعمل يدوي",
                                 "الإجراء ده (إرسال/حذف/دفع/كلمة سر) "
                                 "مش بيتنفذ تلقائي أبداً.")
                    continue
                if action.kind == "answer":
                    # Simple Q&A (dollar price, time, math...): answer
                    # directly by voice, never open a browser.  The
                    # planner/TTS owner produces kind="answer" with the
                    # spoken text in value; here we just speak/show it.
                    self._event("answer")
                    answer = action.value or action.target
                    if self._speak(answer, pill_state="answering",
                                   pill_sub=answer):
                        self._pill("done", answer, 4)
                    else:
                        self._pill("done", answer, 6)
                    continue
                if action.kind == "note":
                    self._event("note")
                    self._notify("سمعتك", describe_plan_ar(plan))
                    continue
                if action.kind in ("choose_app", "choose_close"):
                    self._choose_app(action, next_segment)
                    continue
                if action.kind == "screen":
                    self._run_screen(action, plan, next_segment)
                    continue
                if action.risk == "yellow":
                    if not self._confirm(plan, next_segment):
                        self._event("cancelled", action_kind=action.kind)
                        continue
                    # Restart/shutdown/update-install: confirm TWICE,
                    # never silent (Ahmed's safety rule).
                    try:
                        spec = json.loads(action.value or "{}") \
                            if action.kind == "device" else {}
                    except Exception:
                        spec = {}
                    if spec.get("confirm_twice"):
                        from .core import Action as _A, Plan as _P
                        again = _P(command, [_A(
                            "note", "",
                            "متأكد؟ ده إجراء كبير ومش هيتلغي بعد ما يبدأ",
                            "yellow")], "confirm-twice")
                        if not self._confirm(again, next_segment):
                            self._event("cancelled_second_confirm")
                            continue
                if action.kind in ("device", "open_app", "close_app"):
                    self._run_device_or_app(action, next_segment)
                    continue
                self.glow.set_state("executing")
                # Real phase per action kind, shown while it runs.
                phase = {"search": "searching",
                         "open_url": "opening"}.get(action.kind, "executing")
                self._pill(phase, describe_plan_ar(plan), 8)
                executor = self._executor()
                try:
                    result = executor.run(action)
                finally:
                    if hasattr(executor, "close"):
                        executor.close()
                self._event("executed", action_kind=action.kind,
                            ok=bool(result.get("ok")))
                self._pill("done" if result.get("ok") else "error",
                           "" if result.get("ok") else "التنفيذ مكملش", 4)
                if result.get("blocked") and action.kind == "search":
                    # Honest block report + fallback offer, never bypass.
                    self._event("search_blocked")
                    blocked_msg = ("جوجل وقف البحث ده دلوقتي. "
                                   "أجرب أبحث في بينج؟")
                    if not self._speak(blocked_msg, pill_state="error",
                                       pill_sub=blocked_msg):
                        self._pill("error", blocked_msg, 6)
                    from .core import Action as _Action, Plan as _Plan
                    from urllib.parse import quote_plus as _qp
                    fallback = _Plan(command, [_Action(
                        "search",
                        "https://www.bing.com/search?q=" + _qp(action.value),
                        action.value, "yellow")], "fallback")
                    if self._confirm(fallback, next_segment):
                        self._pill("browsing", "بيبحث في بينج عن: "
                                   + action.value, 8)
                        fb_executor = self._executor()
                        fb_result = fb_executor.run(fallback.actions[0])
                        self._event("fallback_executed",
                                    ok=bool(fb_result.get("ok")),
                                    blocked=bool(fb_result.get("blocked")))
        finally:
            self.glow.hide()

    # -- apps + device settings --------------------------------------
    def _speak_result(self, text: str, ok: bool = True) -> None:
        if not self._speak(text, pill_state="answering", pill_sub=text):
            self._pill("done" if ok else "error", text, 6)

    def _run_device_or_app(self, action, next_segment) -> None:
        from .apps import AppEntry, is_protected, launch_app
        self.glow.set_state("executing")
        self._pill("executing", describe_plan_ar(
            Plan("", [action])), 8)
        if action.kind == "device":
            from .device_control import execute_device
            spec = json.loads(action.value or "{}")
            result = execute_device(spec) if not self.dry_run else {
                "ok": True, "spoken_ar": "دي تجربة، منفذتش حاجة"}
            self._event("device", op=spec.get("op"),
                        ok=bool(result.get("ok")))
            self._speak_result(result.get("spoken_ar", ""),
                               bool(result.get("ok")))
            return
        entry = AppEntry(name=action.value, launch=action.target)
        if action.kind == "open_app":
            result = launch_app(entry) if not self.dry_run else {
                "ok": True, "detail": "dry-run"}
            self._event("open_app", ok=bool(result.get("ok")))
            self._speak_result(
                f"فتحت {entry.name}" if result.get("ok")
                else f"معرفتش أفتح {entry.name}", bool(result.get("ok")))
            return
        # close_app: graceful first; force only on explicit confirm.
        if is_protected(entry):
            self._speak_result(
                f"{entry.name} ده جزء من النظام أو المساعد نفسه، "
                "مش هقفله من هنا", False)
            return
        self._close_with_force_option(entry, next_segment)

    def _run_screen(self, action, plan, next_segment) -> None:
        """Screen-aware control: describe / dictate / send / click.

        Dictation preview is spoken + shown in the bubble and confirmed
        before typing.  Bare «ابعت/ارسل» then sends directly (Ahmed
        override) ONLY with a recent dictation; without one it asks.
        """
        from .screen_control import execute_screen, send_allowed
        try:
            spec = json.loads(action.value or "{}")
        except Exception:
            spec = {}
        op = spec.get("op", "")
        if op == "send" and not send_allowed(
                self._last_dictation.get("ts")):
            from .core import Action as _A, Plan as _P
            ask = _P("", [_A(
                "note", "",
                "مفيش رسالة كتبتها من شوية، أبعت اللي موجود في الخانة؟",
                "yellow")], "send-ask")
            if not self._confirm(ask, next_segment):
                self._event("send_cancelled_no_dictation")
                return
        elif action.risk == "yellow" and op != "send":
            # Preview in bubble + voice confirm before typing/clicking.
            if not self._confirm(plan, next_segment):
                self._event("cancelled", action_kind=action.kind)
                return
        if op == "send" and self._last_dictation:
            # Verify against the exact dictated text so Ahmed's own
            # unsent draft is never sent under a false claim.
            spec = {**spec,
                    "window": self._last_dictation.get("window", ""),
                    "text": self._last_dictation.get("text", "")}
        self.glow.set_state("executing")
        phase = {"describe": "thinking", "dictate": "executing",
                 "send": "executing", "click": "executing"}.get(
                     op, "executing")
        self._pill(phase, describe_plan_ar(plan), 8)
        if self.dry_run:
            result = {"ok": True, "spoken_ar": "دي تجربة، منفذتش حاجة"}
        else:
            result = execute_screen(spec)
        self._event("screen", op=op, ok=bool(result.get("ok")),
                    detail=str(result.get("detail", ""))[:120])
        if op == "dictate" and result.get("ok"):
            self._last_dictation = {
                "ts": time.time(), "text": spec.get("text", ""),
                "window": spec.get("window", "")}
        if op in ("send", "dictate_send") and result.get("ok"):
            self._last_dictation = {}
        self._speak_result(result.get("spoken_ar", ""),
                           bool(result.get("ok")))

    def _close_with_force_option(self, entry, next_segment) -> None:
        from .apps import close_app_force, close_app_graceful
        if self.dry_run:
            self._speak_result("دي تجربة، مقفلتش حاجة")
            return
        result = close_app_graceful(entry)
        self._event("close_app", ok=bool(result.get("ok")),
                    running=bool(result.get("running")))
        if result.get("ok"):
            self._speak_result(f"قفلت {entry.name}")
            return
        if not result.get("running"):
            self._speak_result(f"{entry.name} مش شغال أصلًا", False)
            return
        # Still running (unsaved work?): force needs its own explicit yes.
        from .core import Action as _A, Plan as _P
        force_plan = _P("", [_A(
            "note", "",
            f"{entry.name} لسه شغال، يمكن فيه شغل مش محفوظ. "
            "أقفله بالقوة؟", "yellow")], "force-close")
        if not self._confirm(force_plan, next_segment):
            self._speak_result(f"سيبت {entry.name} شغال زي ما هو")
            return
        forced = close_app_force(entry)
        self._event("close_app_force", ok=bool(forced.get("ok")))
        self._speak_result(
            f"قفلت {entry.name} بالقوة" if forced.get("ok")
            else f"معرفتش أقفل {entry.name}", bool(forced.get("ok")))

    def _choose_app(self, action, next_segment) -> None:
        """«تقصد كذا ولا كذا؟» — listen for a number or a name."""
        from .apps import AppEntry, is_protected, launch_app
        candidates = [AppEntry(**e) for e in json.loads(action.value or "[]")]
        if not candidates:
            return
        numbers = ["واحد", "اتنين", "تلاتة", "أربعة"]
        listing = "، ".join(f"{numbers[i]} {e.name}"
                            for i, e in enumerate(candidates))
        verb = "أقفل" if action.kind == "choose_close" else "أفتح"
        prompt = f"تقصد {verb} ايه؟ {listing}. قول الرقم أو الاسم."
        self.glow.set_state("confirming")
        if not self._speak(prompt, pill_state="confirming",
                           pill_sub=prompt):
            self._pill("confirming", prompt, 15)
        self.glow.set_state("listening")
        chosen = None
        if self.auto_confirm is not None:
            chosen = candidates[0] if self.auto_confirm else None
        else:
            deadline = time.time() + self.confirm_timeout_s
            while time.time() < deadline and next_segment is not None:
                seg = next_segment(min(0.5, max(0.05,
                                                deadline - time.time())))
                if seg is None:
                    continue
                heard = normalize_text(self.transcriber.transcribe(seg.audio))
                if parse_confirm(heard) is False:
                    break
                for i, word in enumerate(numbers[:len(candidates)]):
                    if word in heard or str(i + 1) in heard.split():
                        chosen = candidates[i]
                        break
                if chosen is None:
                    for entry in candidates:
                        if normalize_text(entry.name) in heard or \
                                heard in normalize_text(entry.name):
                            chosen = entry
                            break
                if chosen is not None:
                    break
        self._event("app_choice", chosen=bool(chosen))
        if chosen is None:
            self._speak_result("خلاص، لغيت عشان مخترتش")
            return
        # The explicit choice is the confirmation.
        if action.kind == "choose_close":
            if is_protected(chosen):
                self._speak_result(
                    f"{chosen.name} ده جزء من النظام، مش هقفله", False)
                return
            self._close_with_force_option(chosen, next_segment)
        else:
            result = launch_app(chosen) if not self.dry_run else {
                "ok": True}
            self._speak_result(
                f"فتحت {chosen.name}" if result.get("ok")
                else f"معرفتش أفتح {chosen.name}", bool(result.get("ok")))

    def _tts_available(self) -> bool:
        if self.speaker is not None:
            return True
        try:
            from . import tts
            chosen = tts.tts_status(self.cfg).get("chosen")
            return bool(chosen and chosen != "null")
        except Exception:
            return False

    def _speak(self, text: str, pill_state: str = "",
               pill_sub: str = "") -> bool:
        """Speak in Egyptian Arabic; True only if real TTS spoke.

        Ahmed: «الشاشه اللي بتطلع خليه يرد بالعربي بدالها» — spoken
        reply is the default, dialog is fallback only.
        """
        if not text:
            return False

        def _on_start(seconds: float) -> None:
            # Fired at playback start with the exact wav duration: the
            # panel expands upward and writes words as they are spoken,
            # then holds the full text briefly before fading.
            if pill_state:
                self._pill(pill_state, pill_sub or text,
                           seconds=seconds + 3.0,
                           typewriter_seconds=seconds)

        if self.speaker is not None:
            try:
                _on_start(max(1.0, 0.4 * len(text.split())))
                return bool(self.speaker(text))
            except Exception:
                return False
        try:
            from . import tts
            chosen = tts.tts_status(self.cfg).get("chosen")
            if chosen and chosen != "null":
                # Block so our own voice is not re-heard as a command;
                # queued segments are dropped after each activation.
                return bool(tts.speak(text, block=True, config=self.cfg,
                                      on_start=_on_start))
        except Exception:
            pass
        return False

    def _notify(self, title: str, text: str) -> None:
        """Spoken by default; dialog only when TTS unavailable/accessibility."""
        if self._speak(text):
            return
        if self.dry_run or sys.platform != "win32":
            return
        if not self.cfg.get("confirm_dialog_fallback", True):
            return
        dialog = self.dialog_factory()
        try:
            dialog.open(title, text, timeout_s=8)
            deadline = time.time() + 8
            while dialog.poll() is None and time.time() < deadline:
                time.sleep(0.1)
        finally:
            dialog.close()

    def _confirm_dialog(self, plan: Plan, next_segment) -> bool:
        """Fallback dialog (TTS unavailable / accessibility / voice failed)."""
        if self.dry_run or sys.platform != "win32":
            return False
        dialog = self.dialog_factory()
        dialog.open("تمام أنفذ؟", describe_plan_ar(plan),
                    timeout_s=int(self.confirm_timeout_s))
        deadline = time.time() + self.confirm_timeout_s
        try:
            while time.time() < deadline:
                answer = dialog.poll()
                if answer is not None:
                    return answer
                if next_segment is not None:
                    seg = next_segment(0.4)
                    if seg is not None:
                        heard = self.transcriber.transcribe(seg.audio)
                        parsed = parse_confirm(heard)
                        if parsed is not None:
                            self._event("voice_confirm", yes=parsed)
                            return parsed
                else:
                    time.sleep(0.1)
            return False
        finally:
            dialog.close()

    def _confirm(self, plan: Plan, next_segment) -> bool:
        """Voice-first confirmation, no popup by default.

        Speaks the plan + «تمام؟», glow=confirming then listening,
        accepts تمام/أيوه vs لأ/إلغي/قف with echo-guard; timeout=cancel.
        Dialog only if TTS unavailable, cfg confirm_dialog_default, or
        voice confirmation fails twice.
        """
        if self.auto_confirm is not None:
            return self.auto_confirm
        if self.cfg.get("confirm_dialog_default", False) or \
                not self._tts_available():
            return self._confirm_dialog(plan, next_segment)
        prompt = describe_plan_ar(plan).replace("\n", "، ") + " تمام؟"
        self.glow.set_state("confirming")
        self._event("voice_confirm_prompt")
        if not self._speak(prompt, pill_state="confirming",
                           pill_sub=describe_plan_ar(plan)):
            return self._confirm_dialog(plan, next_segment)
        self.glow.set_state("listening")
        self._pill("confirming", describe_plan_ar(plan), 15)
        deadline = time.time() + self.confirm_timeout_s
        unclear = 0
        while time.time() < deadline:
            if next_segment is None:
                break
            seg = next_segment(min(0.5, max(0.05, deadline - time.time())))
            if seg is None:
                continue
            heard = self.transcriber.transcribe(seg.audio)
            # Echo guard: never confirm ourselves.
            try:
                from . import tts as _tts
                if _tts.should_ignore_transcript(
                        heard, _tts.last_spoken_text(),
                        _tts.speaking_until()):
                    self._event("echo_ignored")
                    continue
            except Exception:
                pass
            parsed = parse_confirm(heard)
            if parsed is not None:
                self._event("voice_confirm", yes=parsed)
                if not parsed:
                    self._speak("خلاص، لغيت.")
                return parsed
            unclear += 1
            self._event("voice_confirm_unclear", count=unclear)
            if unclear >= 2:
                break
            self._speak("مش فاهم، قول تمام أو لأ.")
            self.glow.set_state("listening")
        # Timeout / repeated failure: dialog fallback once, else cancel.
        if self.cfg.get("confirm_dialog_fallback", True) and \
                not self.dry_run and sys.platform == "win32":
            self._event("voice_confirm_dialog_fallback")
            return self._confirm_dialog(plan, next_segment)
        self._event("voice_confirm_timeout")
        self._speak("خلاص، لغيت عشان مسمعتش تأكيد.")
        return False


# ------------------------------------------------------------ mic input ----
class MicSource:
    """ffmpeg DirectShow pipe: proven device, no extra Python deps."""

    def __init__(self, device: str = DEFAULT_MIC):
        self.device = device
        self.proc: subprocess.Popen | None = None

    def start(self) -> None:
        ffmpeg = "ffmpeg"
        known = Path(os.environ.get("USERPROFILE", "")) / \
            "AppData/Local/Microsoft/WinGet/Links/ffmpeg.exe"
        if known.exists():
            ffmpeg = str(known)
        self.proc = subprocess.Popen(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
             "-fflags", "nobuffer", "-f", "dshow",
             "-i", f"audio={self.device}", "-vn", "-ac", "1",
             "-ar", str(SAMPLE_RATE), "-f", "s16le", "-"],
            stdout=subprocess.PIPE, stderr=self._stderr(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    @staticmethod
    def _stderr():
        try:
            path = ROOT / "logs" / "ffmpeg-mic.log"
            path.parent.mkdir(exist_ok=True)
            return open(path, "ab")
        except Exception:
            return subprocess.DEVNULL

    def frames(self):
        import numpy as np
        need = FRAME_SAMPLES * 2
        while self.proc is not None and self.proc.poll() is None:
            raw = self.proc.stdout.read(need)
            if not raw or len(raw) < need:
                break
            yield np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0

    def stop(self) -> None:
        if self.proc is not None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=3)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
            self.proc = None


def decode_wav_frames(path: str):
    """Decode any audio file to 16 kHz mono float32 frames via ffmpeg."""
    import numpy as np
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", path, "-f", "f32le", "-ac", "1",
         "-ar", str(SAMPLE_RATE), "-"], capture_output=True, check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    audio = np.frombuffer(raw, dtype=np.float32)
    for i in range(0, len(audio) - FRAME_SAMPLES + 1, FRAME_SAMPLES):
        yield audio[i:i + FRAME_SAMPLES]


def simulate(paths: list, service: WakeService) -> list:
    """Stream WAV files through VAD -> wake -> plan (dry-run in tests)."""
    import numpy as np
    vad = EnergyVAD()
    segments: queue.Queue = queue.Queue()

    def collect(frame):
        seg = vad.feed(frame)
        if seg is not None:
            segments.put(seg)

    silence = np.zeros(FRAME_SAMPLES, dtype=np.float32)
    for path in paths:
        for frame in decode_wav_frames(path):
            collect(frame)
        for _ in range(40):            # 1.2 s gap between files
            collect(silence)
    tail = vad.flush()
    if tail is not None:
        segments.put(tail)

    def next_segment(timeout_s: float):
        try:
            return segments.get(timeout=max(0.0, timeout_s))
        except queue.Empty:
            return None

    while not segments.empty():
        service.handle_segment(segments.get(), next_segment=next_segment)
    return service.events


# ----------------------------------------------------------------- tray ----
def run_service(service: WakeService, mic_device: str) -> int:
    """Real always-listening loop with tray icon (Windows)."""
    segments: queue.Queue = queue.Queue(maxsize=8)
    mic = MicSource(mic_device)
    stop_flag = threading.Event()

    def reader():
        vad = EnergyVAD()
        while not stop_flag.is_set():
            if service.paused:
                time.sleep(0.2)
                continue
            try:
                mic.start()
                for frame in mic.frames():
                    if stop_flag.is_set() or service.paused:
                        break
                    seg = vad.feed(frame)
                    if seg is not None:
                        try:
                            segments.put_nowait(seg)
                        except queue.Full:
                            pass
            except Exception as exc:
                service._event("mic_error", error=str(exc)[:200])
                time.sleep(2.0)        # mic busy/unplugged: retry quietly
            finally:
                mic.stop()
            if not stop_flag.is_set() and not service.paused:
                service._event("mic_stream_ended")
                time.sleep(1.0)

    def next_segment(timeout_s: float):
        try:
            return segments.get(timeout=max(0.0, timeout_s))
        except queue.Empty:
            return None

    tray = TrayIcon(service, stop_flag) if sys.platform == "win32" else None
    if tray is not None:
        tray.start()
    threading.Thread(target=reader, daemon=True).start()
    service._event("service_started", device=mic_device)
    try:
        while not stop_flag.is_set():
            if KILL.exists():
                service._event("kill_switch_stop")
                break
            seg = next_segment(0.5)
            if seg is None:
                continue
            service.handle_segment(seg, next_segment=next_segment)
            # Drop anything queued while we were busy (TV, echoes).
            while not segments.empty():
                try:
                    segments.get_nowait()
                except queue.Empty:
                    break
    finally:
        stop_flag.set()
        mic.stop()
        service.glow.hide()
        if tray is not None:
            tray.stop()
        service._event("service_stopped")
    return 0


class TrayIcon:
    """Minimal ctypes tray icon: Pause/Resume/Quit, no pystray needed."""

    WM_TRAY = 0x0400 + 1
    WM_COMMAND = 0x0111
    WM_HOTKEY = 0x0312
    ID_PAUSE, ID_QUIT = 1001, 1002

    def __init__(self, service: WakeService, stop_flag: threading.Event):
        self.service = service
        self.stop_flag = stop_flag
        self.hwnd = None
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        if self.hwnd:
            import ctypes
            ctypes.windll.user32.PostMessageW(self.hwnd, 0x0012, 0, 0)  # WM_QUIT

    def _tooltip(self) -> str:
        return ("Voice Assistant - paused"
                if self.service.paused else
                "Voice Assistant - listening: say the wake phrase")

    def _loop(self) -> None:
        import ctypes
        from ctypes import wintypes
        user32, shell32, kernel32 = (ctypes.windll.user32,
                                     ctypes.windll.shell32,
                                     ctypes.windll.kernel32)
        # Explicit 64-bit prototypes: without them ctypes truncates
        # WPARAM/LPARAM and the callback overflows (seen on the LOQ).
        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT,
                                          wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = ctypes.c_ssize_t
        user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR,
                                           wintypes.LPCWSTR, wintypes.DWORD,
                                           ctypes.c_int, ctypes.c_int,
                                           ctypes.c_int, ctypes.c_int,
                                           wintypes.HWND, wintypes.HMENU,
                                           wintypes.HINSTANCE, wintypes.LPVOID]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG),
                                       wintypes.HWND, wintypes.UINT,
                                       wintypes.UINT]
        user32.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT,
                                          ctypes.c_int, ctypes.c_int,
                                          ctypes.c_int, wintypes.HWND,
                                          wintypes.LPVOID]

        class NOTIFYICONDATA(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND),
                        ("uID", wintypes.UINT), ("uFlags", wintypes.UINT),
                        ("uCallbackMessage", wintypes.UINT),
                        ("hIcon", wintypes.HICON),
                        ("szTip", wintypes.WCHAR * 128),
                        ("dwState", wintypes.DWORD),
                        ("dwStateMask", wintypes.DWORD),
                        ("szInfo", wintypes.WCHAR * 256),
                        ("uTimeout", wintypes.UINT),
                        ("szInfoTitle", wintypes.WCHAR * 64),
                        ("dwInfoFlags", wintypes.DWORD)]

        WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND,
                                     wintypes.UINT, wintypes.WPARAM,
                                     wintypes.LPARAM)

        class WNDCLASS(ctypes.Structure):
            _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
                        ("cbClsExtra", ctypes.c_int),
                        ("cbWndExtra", ctypes.c_int),
                        ("hInstance", wintypes.HINSTANCE),
                        ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE),
                        ("hbrBackground", wintypes.HANDLE),
                        ("lpszMenuName", wintypes.LPCWSTR),
                        ("lpszClassName", wintypes.LPCWSTR)]

        def set_icon(tooltip: str) -> None:
            nid.szTip = tooltip[:127]
            shell32.Shell_NotifyIconW(1, ctypes.byref(nid))  # NIM_MODIFY

        def wnd_proc(hwnd, msg, wparam, lparam):
            if msg == self.WM_TRAY and lparam in (0x0205, 0x0202):  # R/L up
                menu = user32.CreatePopupMenu()
                label = ("Resume listening" if self.service.paused
                         else "Pause listening")
                user32.AppendMenuW(menu, 0, self.ID_PAUSE, label)
                user32.AppendMenuW(menu, 0x0800, 0, None)  # separator
                user32.AppendMenuW(menu, 0, self.ID_QUIT, "Quit")
                pt = wintypes.POINT()
                user32.GetCursorPos(ctypes.byref(pt))
                user32.SetForegroundWindow(hwnd)
                user32.TrackPopupMenu(menu, 0x0002, pt.x, pt.y, 0, hwnd, None)
                user32.DestroyMenu(menu)
                return 0
            if msg == self.WM_COMMAND:
                if wparam == self.ID_PAUSE:
                    self.service.paused = not self.service.paused
                    self.service._pill(
                        "paused" if self.service.paused else "listening",
                        seconds=4)
                    self.service._event("paused" if self.service.paused
                                        else "resumed")
                    set_icon(self._tooltip())
                elif wparam == self.ID_QUIT:
                    self.stop_flag.set()
                    user32.PostQuitMessage(0)
                return 0
            if msg == self.WM_HOTKEY:
                self.stop_flag.set()
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._proc_ref = WNDPROC(wnd_proc)   # keep alive
        hinstance = kernel32.GetModuleHandleW(None)
        wc = WNDCLASS(0, self._proc_ref, 0, 0, hinstance, None, None, None,
                      None, "EgyptianVoiceAssistantTray")
        user32.RegisterClassW(ctypes.byref(wc))
        self.hwnd = user32.CreateWindowExW(
            0, "EgyptianVoiceAssistantTray", "Voice Assistant", 0,
            0, 0, 0, 0, None, None, hinstance, None)
        # Beta3 el AI robot icon (assets/bta3-el-ai-icon.ico), default fallback.
        icon = None
        ico_path = ROOT / "assets" / "bta3-el-ai-icon.ico"
        if ico_path.exists():
            # LoadImageW: IMAGE_ICON=1, LR_LOADFROMFILE=0x10, 32px tray size.
            icon = user32.LoadImageW(None, str(ico_path), 1, 32, 32, 0x10)
        if not icon:
            icon = user32.LoadIconW(None, ctypes.cast(32512, wintypes.LPCWSTR))
        nid = NOTIFYICONDATA()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATA)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = 0x0001 | 0x0002 | 0x0004  # message | icon | tip
        nid.uCallbackMessage = self.WM_TRAY
        nid.hIcon = icon
        nid.szTip = self._tooltip()
        shell32.Shell_NotifyIconW(0, ctypes.byref(nid))  # NIM_ADD
        # Ctrl+Alt+Q = quit (kill switch).
        user32.RegisterHotKey(self.hwnd, 1, 0x0002 | 0x0001, 0x51)
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        shell32.Shell_NotifyIconW(2, ctypes.byref(nid))  # NIM_DELETE


_mutex_handle = None


def _single_instance() -> bool:
    """One wake service per Windows session (named mutex, kept alive
    in a module global for the process lifetime). Two instances both
    hear «يا مساعد» and both speak — overlapping echo."""
    global _mutex_handle
    if sys.platform != "win32":
        return True
    import ctypes
    _mutex_handle = ctypes.windll.kernel32.CreateMutexW(
        None, False, "EgyptianVoiceAssistantWakeService")
    return ctypes.windll.kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS


def main(argv=None) -> int:
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    parser = argparse.ArgumentParser(description="Always-listening wake service")
    parser.add_argument("--mic", default=None,
                        help="microphone device (default: config mic_device)")
    parser.add_argument("--simulate", nargs="+", metavar="WAV",
                        help="stream WAV files through the pipeline (dry-run)")
    parser.add_argument("--auto-confirm", choices=["yes", "no"],
                        help="simulation only: answer to yellow confirm")
    args = parser.parse_args(argv)
    cfg = _load_cfg()
    model = cfg.get("whisper_model",
                    "mobiuslabsgmbh/faster-whisper-large-v3-turbo")
    t0 = time.time()
    transcriber = WarmTranscriber(model)
    load_s = round(time.time() - t0, 2)
    if args.simulate:
        service = WakeService(
            cfg=cfg, transcriber=transcriber, dry_run=True,
            glow=GlowController(enabled=False),
            auto_confirm=(args.auto_confirm == "yes")
            if args.auto_confirm else None)
        events = simulate(args.simulate, service)
        print(json.dumps({"model": model, "device": transcriber.device,
                          "load_s": load_s, "events": events},
                         ensure_ascii=True, indent=2))
        return 0
    if not _single_instance():
        return 0                      # already running: stay silent
    service = WakeService(cfg=cfg, transcriber=transcriber)
    service._event("model_loaded", device=transcriber.device, load_s=load_s)
    # VoxCPM G-voice worker warms up in the background (compile can
    # take minutes); Piper speaks until it is ready.  Spawned only
    # here, after the single-instance check, so a duplicate service
    # start never spawns a second GPU worker.
    try:
        from . import tts as _tts
        if _tts.start_voxcpm_warmup(cfg):
            service._event("voxcpm_warmup_started")
    except Exception:
        pass
    return run_service(service, args.mic or cfg.get("mic_device")
                       or DEFAULT_MIC)


if __name__ == "__main__":
    raise SystemExit(main())
