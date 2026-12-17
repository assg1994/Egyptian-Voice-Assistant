"""Wake-service tests: VAD segmentation + state machine with fakes.

Run: python -m pytest tests/test_wake_service.py  (or plain python file)
No microphone, no model download, nothing executes for real.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import numpy as np

from voice_assistant.wake_service import (EnergyVAD, GlowController, Segment,
                                          WakeService, parse_confirm)

FRAME = 480  # 30 ms at 16 kHz


def tone(seconds, amp=0.2, freq=220):
    t = np.arange(int(seconds * 16000)) / 16000
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def silence(seconds):
    return np.zeros(int(seconds * 16000), dtype=np.float32)


def feed_all(vad, audio):
    out = []
    for i in range(0, len(audio) - FRAME + 1, FRAME):
        seg = vad.feed(audio[i:i + FRAME])
        if seg is not None:
            out.append(seg)
    tail = vad.flush()
    if tail is not None:
        out.append(tail)
    return out


class FakeTranscriber:
    def __init__(self, texts):
        self.texts = list(texts)

    def transcribe(self, audio):
        return self.texts.pop(0) if self.texts else ""


class FakeExecutor:
    def __init__(self):
        self.ran = []

    def run(self, action):
        self.ran.append(action.kind)
        return {"kind": action.kind, "ok": True}

    def close(self):
        pass


def make_service(texts, auto_confirm=True):
    executor = FakeExecutor()
    service = WakeService(cfg={}, transcriber=FakeTranscriber(texts),
                          glow=GlowController(enabled=False), dry_run=True,
                          auto_confirm=auto_confirm,
                          executor_factory=lambda: executor)
    return service, executor


def seg():
    return Segment(audio=tone(1.0), started_at=0.0, ended_at=1.0)


def test_vad_segments_speech_not_silence():
    vad = EnergyVAD()
    assert feed_all(vad, silence(2.0)) == []
    vad = EnergyVAD()
    segs = feed_all(vad, np.concatenate(
        [silence(0.5), tone(1.2), silence(1.5), tone(0.8), silence(1.5)]))
    assert len(segs) == 2, len(segs)
    assert segs[0].peak_dbfs > -30


def test_vad_ignores_short_blip():
    vad = EnergyVAD()
    segs = feed_all(vad, np.concatenate([silence(0.5), tone(0.1),
                                         silence(1.5)]))
    assert segs == []


def test_wake_with_command_executes_after_confirm():
    service, executor = make_service(
        ["يا مساعد دور على سعر الدولار النهارده"])
    events = service.handle_segment(seg())
    kinds = [e["event"] for e in events]
    assert "wake" in kinds and "executed" in kinds, kinds
    assert executor.ran == ["search"]


def test_stt_confusion_alias_still_wakes():
    # Real case: Whisper heard «لا مساعد» for «يا مساعد».
    service, executor = make_service(
        ["لا مساعد دور على سعر الدولار النهاردة"])
    events = service.handle_segment(seg())
    assert "wake" in [e["event"] for e in events]
    assert executor.ran == ["search"]


def test_no_wake_no_action():
    service, executor = make_service(["دور على سعر الدولار النهارده"])
    events = service.handle_segment(seg())
    assert [e["event"] for e in events] == ["speech_no_wake"]
    assert executor.ran == []


def test_bare_wake_then_command():
    service, executor = make_service(
        ["يا مساعد", "دور على سعر الدولار النهارده"])
    events = service.handle_segment(seg(), next_segment=lambda t: seg())
    kinds = [e["event"] for e in events]
    assert kinds[0] == "wake" and "executed" in kinds, kinds
    assert executor.ran == ["search"]


def test_bare_wake_timeout():
    service, executor = make_service(["يا مساعد"])
    events = service.handle_segment(seg(), next_segment=lambda t: None)
    assert "command_timeout" in [e["event"] for e in events]
    assert executor.ran == []


def test_yellow_cancelled_without_confirm():
    service, executor = make_service(
        ["يا مساعد دور على سعر الدولار"], auto_confirm=False)
    events = service.handle_segment(seg())
    assert "cancelled" in [e["event"] for e in events]
    assert executor.ran == []


def test_red_never_executes():
    service, executor = make_service(["يا مساعد احذف الملف ده"])
    events = service.handle_segment(seg())
    assert "red_blocked" in [e["event"] for e in events]
    assert executor.ran == []


def test_stop_word_cancels():
    service, executor = make_service(["قف"])
    events = service.handle_segment(seg())
    assert [e["event"] for e in events] == ["stop_word"]
    assert executor.ran == []


def test_parse_confirm():
    assert parse_confirm("تمام") is True
    assert parse_confirm("ايوه نفذ") is True
    assert parse_confirm("لا بلاش") is False
    assert parse_confirm("قف") is False
    assert parse_confirm("سعر الدولار") is None




def test_answer_action_no_browser_no_confirm():
    # Planner/TTS interface: kind="answer" is spoken/shown directly.
    from voice_assistant.core import Action, Plan
    import voice_assistant.wake_service as ws
    service, executor = make_service([], auto_confirm=False)
    spoken = []
    service._speak = spoken.append
    orig = ws.make_plan
    ws.make_plan = lambda cmd, cfg: Plan(cmd, [Action(
        "answer", "", "الدولار النهارده بخمسين جنيه", "green")])
    try:
        service._run_command("كم سعر الدولار", None)
    finally:
        ws.make_plan = orig
    assert spoken == ["الدولار النهارده بخمسين جنيه"]
    assert executor.ran == []


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print(f"FAIL {name}: {exc}")
    raise SystemExit(1 if failures else 0)