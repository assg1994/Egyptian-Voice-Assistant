"""Visual direction B: glow states, pill labels, fallback dialog."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voice_assistant import overlay, pill

ROOT = Path(__file__).resolve().parent.parent


def test_all_glow_states_exist():
    for state in ("listening", "thinking", "confirming", "executing",
                  "done", "error", "paused"):
        assert state in overlay.STATES
        assert state in overlay.PALETTES and state in overlay.MOTION
        cloud, light, _ = overlay.MOTION[state]
        assert cloud > 0 and light < 0  # counter-motion always
    assert overlay.normalize_state("running") == "executing"


def test_glow_less_frame_like_and_centre_clear():
    assert overlay.DEFAULT_DEPTH <= 110
    frame = overlay.render_preview_frame(960, 540, "listening", elapsed=2.0)
    assert int(frame[270, 480, 3]) == 0
    assert int(frame[2, 480, 3]) > 30


def test_pill_labels_arabic():
    env = pill.pill_env("confirming", sub="هيبحث في جوجل")
    assert env["VA_PILL_LABEL"] == "مستني تمام أو لأ"
    assert env["VA_PILL_STATE"] == "confirming"


def test_scripts_ascii_and_borderless():
    for name in ("confirm-dialog.ps1", "status-pill.ps1"):
        data = (ROOT / "scripts" / name).read_bytes()
        assert all(b < 128 for b in data), name
    dialog = (ROOT / "scripts" / "confirm-dialog.ps1").read_text(encoding="utf-8")
    assert "FormBorderStyle = 'None'" in dialog  # no white title bar
    assert "FALLBACK" in dialog




def test_b_glass_direction():
    import json
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    assert cfg["visual_direction"] == "B-glass"
    assert cfg["pill_enabled"] is True
    assert cfg["overlay_thickness"] == 110
    for name in ("confirm-dialog.ps1", "status-pill.ps1"):
        script = (ROOT / "scripts" / name).read_text(encoding="utf-8")
        assert "VaGlass" in script and "EnableAcrylic" in script
        assert "Enable-Glass" in script
    # Glass clouds: capped alpha, never opaque paint.
    frame = overlay.render_preview_frame(960, 540, "listening", elapsed=2.0)
    assert int(frame[:, :, 3].max()) <= 175
    wake = (ROOT / "voice_assistant" / "wake_service.py").read_text(encoding="utf-8")
    for state in ("listening", "thinking", "confirming", "executing",
                  "done", "error", "paused"):
        assert (f'_pill("{state}"' in wake or f'"{state}" if' in wake
                or f'"{state}"' in wake)

if __name__ == "__main__":
    test_all_glow_states_exist()
    test_glow_less_frame_like_and_centre_clear()
    test_pill_labels_arabic()
    test_scripts_ascii_and_borderless()
    test_b_glass_direction()
    print("visuals ok")


def test_panel_expands_upward_typewriter():
    env = pill.pill_env("done", sub="x" * 700, typewriter_seconds=3.5)
    assert env["VA_PILL_TYPEWRITER_SECONDS"] == "3.5"
    assert len(env["VA_PILL_SUB"]) == 600  # panel auto-grows, no 90 cap
    script = (ROOT / "scripts" / "status-pill.ps1").read_text(encoding="utf-8")
    for marker in ("bubbleBottomY", "cardH", "maxLines", "typeSeconds",
                   "revealed", "DrawImage"):
        assert marker in script, marker
    # v5: separate glass message bubble ABOVE the fixed base pill.
    for marker in ("bubble", "tailCx", "gapY", "pillTopY",
                   "Get-RevealedLines", "Set-BubbleGeometry"):
        assert marker in script, marker
    # v6 anti-flicker: persistent process, fixed bubble form, partial
    # invalidation, double buffering.
    for marker in ("VA_PILL_STATE_FILE", "Apply-StateUpdate",
                   "bubbleFormH", "waveRect", "cardRect",
                   "OptimizedDoubleBuffer"):
        assert marker in script, marker
    pill_src = (ROOT / "voice_assistant" / "pill.py").read_text(encoding="utf-8")
    assert "_write_state" in pill_src and "va-pill-state.json" in pill_src
    # No fake-transparent child controls (boxed robot defect).
    assert "PictureBox" not in script and "Windows.Forms.Label" not in script
    wake = (ROOT / "voice_assistant" / "wake_service.py").read_text(encoding="utf-8")
    assert "on_start=_on_start" in wake and "typewriter_seconds=seconds" in wake
    tts_src = (ROOT / "voice_assistant" / "tts.py").read_text(encoding="utf-8")
    assert "on_start(seconds)" in tts_src


def test_live_phase_labels():
    expected = {"listening": "بيسمعك", "thinking": "بيفكر",
                "answering": "بيجاوب", "searching": "بيدور",
                "browsing": "بيتصفح", "opening": "بيفتح",
                "executing": "بينفذ", "confirming": "مستني تمام أو لأ",
                "done": "خلص", "error": "حصلت مشكلة", "paused": "واقف"}
    for state, label in expected.items():
        assert pill.STATE_LABELS_AR[state] == label, state
    wake = (ROOT / "voice_assistant" / "wake_service.py").read_text(encoding="utf-8")
    for marker in ('"answering"', '"searching"', '"browsing"',
                   '"opening"', '_pill("listening"', '_pill("thinking"',
                   '_pill("confirming"', '"paused"'):
        assert marker in wake, marker
