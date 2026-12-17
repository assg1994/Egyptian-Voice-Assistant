"""Small voice-first status pill launcher (direction B-glass visuals: beta3 el AI identity, frosted glass).

The pill is a visual companion to the spoken reply, never a blocker:
confirmation is by voice («تمام/لأ»); the dialog stays fallback only.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

STATE_LABELS_AR = {
    "listening": "بيسمعك",
    "thinking": "بيفكر",
    "confirming": "قول تمام أو لأ",
    "executing": "بينفذ",
    "done": "خلص",
    "error": "حصلت مشكلة",
    "paused": "واقف مؤقتًا",
}


def pill_env(state: str, label: str | None = None, sub: str = "",
             seconds: float = 4.0) -> dict:
    return {
        "VA_PILL_STATE": state,
        "VA_PILL_LABEL": label or STATE_LABELS_AR.get(state, state),
        "VA_PILL_SUB": sub,
        "VA_PILL_SECONDS": str(seconds),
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


def show_pill(state: str, label: str | None = None, sub: str = "",
              seconds: float = 4.0) -> subprocess.Popen | None:
    """Show the pill without stealing focus; None off Windows / on error."""
    if sys.platform != "win32":
        return None
    _kill_current()
    script = ROOT / "scripts" / "status-pill.ps1"
    env = dict(os.environ, **pill_env(state, label, sub, seconds))
    try:
        global _current
        _current = subprocess.Popen(
            ["powershell", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass",
             "-WindowStyle", "Hidden", "-File", str(script)],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return _current
    except Exception:
        return None
