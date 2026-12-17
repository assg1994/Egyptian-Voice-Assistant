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
    assert env["VA_PILL_LABEL"] == "قول تمام أو لأ"
    assert env["VA_PILL_STATE"] == "confirming"


def test_scripts_ascii_and_borderless():
    for name in ("confirm-dialog.ps1", "status-pill.ps1"):
        data = (ROOT / "scripts" / name).read_bytes()
        assert all(b < 128 for b in data), name
    dialog = (ROOT / "scripts" / "confirm-dialog.ps1").read_text()
    assert "FormBorderStyle = 'None'" in dialog  # no white title bar
    assert "FALLBACK" in dialog


if __name__ == "__main__":
    test_all_glow_states_exist()
    test_glow_less_frame_like_and_centre_clear()
    test_pill_labels_arabic()
    test_scripts_ascii_and_borderless()
    print("visuals ok")
