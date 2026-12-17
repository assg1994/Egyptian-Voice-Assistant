"""Small voice-first status pill launcher (direction B-glass visuals: beta3 el AI identity, frosted glass).

The pill is a visual companion to the spoken reply, never a blocker:
confirmation is by voice («تمام/لأ»); the dialog stays fallback only.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Live phase labels (Ahmed: every phase written, from real events).
STATE_LABELS_AR = {
    "listening": "بيسمعك",
    "thinking": "بيفكر",
    "answering": "بيجاوب",
    "searching": "بيدور",
    "browsing": "بيتصفح",
    "opening": "بيفتح",
    "confirming": "مستني تمام أو لأ",
    "executing": "بينفذ",
    "done": "خلص",
    "error": "حصلت مشكلة",
    "paused": "واقف",
}


def pill_env(state: str, label: str | None = None, sub: str = "",
             seconds: float = 4.0, typewriter_seconds: float = 0.0) -> dict:
    return {
        "VA_PILL_STATE": state,
        "VA_PILL_LABEL": label or STATE_LABELS_AR.get(state, state),
        # Panel auto-grows upward with the text; cap only for env sanity.
        "VA_PILL_SUB": (sub or "")[:600],
        "VA_PILL_SECONDS": str(seconds),
        # >0: reveal sub word-by-word over this many seconds (TTS sync).
        "VA_PILL_TYPEWRITER_SECONDS": str(typewriter_seconds),
    }


_current: subprocess.Popen | None = None


def _kill_current() -> None:
    """Single-instance: a new state replaces the old pill, never stacks."""
    global _current
    proc, _current = _current, None
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=1.5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def _state_file() -> Path:
    return Path(tempfile.gettempdir()) / "va-pill-state.json"


def _write_state(state: str, label: str | None, sub: str, seconds: float,
                 typewriter_seconds: float) -> None:
    """Atomic update for the persistent pill process (anti-flicker:
    windows are never recreated per word/state, only repainted)."""
    data = {
        "state": state,
        "label": label or STATE_LABELS_AR.get(state, state),
        "sub": (sub or "")[:600],
        "seconds": seconds,
        "typewriter_seconds": typewriter_seconds,
        "seq": time.time_ns(),
    }
    path = _state_file()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def show_pill(state: str, label: str | None = None, sub: str = "",
              seconds: float = 4.0,
              typewriter_seconds: float = 0.0) -> subprocess.Popen | None:
    """Show the pill without stealing focus; None off Windows / on error.

    Persistent: the first call launches the pill process; later calls
    only write the state file and the running windows update in place.
    """
    if sys.platform != "win32":
        return None
    global _current
    try:
        _write_state(state, label, sub, seconds, typewriter_seconds)
    except Exception:
        pass
    if _current is not None and _current.poll() is None:
        return _current
    script = ROOT / "scripts" / "status-pill.ps1"
    env = dict(os.environ, **pill_env(state, label, sub, seconds,
                                          typewriter_seconds))
    env["VA_PILL_STATE_FILE"] = str(_state_file())
    try:
        _current = subprocess.Popen(
            ["powershell", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass",
             "-WindowStyle", "Hidden", "-File", str(script)],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return _current
    except Exception:
        return None
