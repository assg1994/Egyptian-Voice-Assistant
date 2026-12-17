"""Gemini-like ambient edge glow for Windows.

The overlay is four thin, topmost, click-through strips around the virtual
desktop.  The centre is never covered.  A tiny state file lets the launcher
move it through listening -> thinking -> done without coupling the GUI to
speech recognition or command execution.
"""
from __future__ import annotations

import argparse
import math
import sys
import time
from pathlib import Path

STATES = ("listening", "thinking", "done", "off")

# Two colours per state; bands interpolate between them while the pulse
# changes opacity.  Listening is cyan/violet, thinking violet/pink, and done
# green/gold.
PALETTES = {
    "listening": ((0, 229, 255), (124, 77, 255)),
    "thinking": ((124, 77, 255), (255, 64, 180)),
    "done": ((0, 230, 160), (255, 213, 79)),
    "off": ((0, 0, 0), (0, 0, 0)),
}

# Win32 extended-window styles used for a non-activating click-through layer.
GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
CLICK_THROUGH_MASK = (
    WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_LAYERED | WS_EX_NOACTIVATE
)


def normalize_state(state: str | None) -> str:
    value = (state or "listening").strip().lower()
    return value if value in STATES else "listening"


def click_through_style(old_style: int) -> int:
    """Return the Win32 style with click-through/no-activate bits added."""
    return int(old_style) | CLICK_THROUGH_MASK


def interpolate_color(start, end, fraction: float) -> tuple[int, int, int]:
    fraction = max(0.0, min(1.0, float(fraction)))
    return tuple(
        round(start[i] + (end[i] - start[i]) * fraction) for i in range(3)
    )


def color_hex(rgb) -> str:
    return "#{:02x}{:02x}{:02x}".format(*rgb)


def band_color(state: str, band: int, bands: int, phase: float = 0.0) -> str:
    """Colour for one glow band, outer (0) to inner (bands-1)."""
    state = normalize_state(state)
    start, end = PALETTES[state]
    position = 0.0 if bands <= 1 else band / (bands - 1)
    # A travelling shimmer: the hue balance moves gently along the edge.
    shimmer = 0.12 * math.sin(phase + position * math.pi)
    rgb = interpolate_color(start, end, position + shimmer)
    # Fade toward black at the inner edge so the strip melts into the screen.
    fade = 1.0 - (0.82 * position)
    return color_hex(tuple(round(channel * fade) for channel in rgb))


def pulse_alpha(state: str, elapsed: float) -> float:
    state = normalize_state(state)
    if state == "thinking":
        return 0.62 + 0.24 * (0.5 + 0.5 * math.sin(elapsed * 7.0))
    if state == "done":
        return 0.82
    if state == "off":
        return 0.0
    return 0.50 + 0.26 * (0.5 + 0.5 * math.sin(elapsed * 3.4))


def edge_rects(x: int, y: int, width: int, height: int, thickness: int = 22):
    """Rectangles for top/bottom/left/right strips; centre stays uncovered."""
    thickness = max(4, min(int(thickness), width // 2, height // 2))
    return {
        "top": (x, y, width, thickness),
        "bottom": (x, y + height - thickness, width, thickness),
        "left": (x, y + thickness, thickness, max(0, height - 2 * thickness)),
        "right": (
            x + width - thickness,
            y + thickness,
            thickness,
            max(0, height - 2 * thickness),
        ),
    }


def virtual_screen_geometry(root) -> tuple[int, int, int, int]:
    """Virtual-desktop bounds on Windows, primary screen elsewhere."""
    if sys.platform == "win32":
        try:
            import ctypes

            user32 = ctypes.windll.user32
            # SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN,
            # SM_CYVIRTUALSCREEN.
            values = tuple(user32.GetSystemMetrics(i) for i in (76, 77, 78, 79))
            if values[2] > 0 and values[3] > 0:
                return values
        except Exception:
            pass
    return (0, 0, root.winfo_screenwidth(), root.winfo_screenheight())


class EdgeGlowOverlay:
    def __init__(
        self,
        state: str = "listening",
        state_file: str | Path | None = None,
        timeout: float = 120.0,
        thickness: int = 22,
        bands: int = 10,
    ):
        import tkinter as tk

        self.tk = tk
        self.state = normalize_state(state)
        self.state_file = Path(state_file) if state_file else None
        self.timeout = max(1.0, float(timeout))
        self.thickness = int(thickness)
        self.bands = max(3, int(bands))
        self.started = time.monotonic()
        self.done_since = self.started if self.state == "done" else None
        self._state_mtime = None
        self._closed = False

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title("Voice Assistant Edge Glow")

        x, y, width, height = virtual_screen_geometry(self.root)
        self.rects = edge_rects(x, y, width, height, self.thickness)
        self.windows = {}
        self.canvases = {}
        for edge, (rx, ry, rw, rh) in self.rects.items():
            if rw <= 0 or rh <= 0:
                continue
            window = tk.Toplevel(self.root)
            window.overrideredirect(True)
            window.attributes("-topmost", True)
            try:
                window.attributes("-alpha", pulse_alpha(self.state, 0.0))
            except Exception:
                pass
            window.configure(bg="black")
            window.geometry(f"{rw}x{rh}+{rx}+{ry}")
            canvas = tk.Canvas(
                window, width=rw, height=rh, bg="black", highlightthickness=0, bd=0
            )
            canvas.pack(fill="both", expand=True)
            self.windows[edge] = window
            self.canvases[edge] = canvas

        self.root.update_idletasks()
        for window in self.windows.values():
            self._make_click_through(window)
            window.lift()
        self._read_state_file(force=True)

    def _make_click_through(self, window) -> None:
        if sys.platform != "win32":
            return
        try:
            import ctypes

            user32 = ctypes.windll.user32
            hwnd = user32.GetParent(window.winfo_id()) or window.winfo_id()
            get_style = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
            set_style = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
            old_style = get_style(hwnd, GWL_EXSTYLE)
            set_style(hwnd, GWL_EXSTYLE, click_through_style(old_style))
        except Exception:
            # The glow is feedback only; never let styling break the assistant.
            pass

    def _read_state_file(self, force: bool = False) -> None:
        if not self.state_file:
            return
        try:
            mtime = self.state_file.stat().st_mtime_ns
            if not force and mtime == self._state_mtime:
                return
            self._state_mtime = mtime
            new_state = normalize_state(
                self.state_file.read_text(encoding="utf-8", errors="ignore")
            )
        except Exception:
            return
        if new_state != self.state:
            self.state = new_state
            self.done_since = time.monotonic() if new_state == "done" else None

    def _draw_edge(self, edge: str, phase: float) -> None:
        canvas = self.canvases[edge]
        width = canvas.winfo_width()
        height = canvas.winfo_height()
        canvas.delete("all")
        for band in range(self.bands):
            colour = band_color(self.state, band, self.bands, phase)
            if edge == "top":
                y0 = round(height * band / self.bands)
                y1 = round(height * (band + 1) / self.bands)
                canvas.create_rectangle(0, y0, width, y1, fill=colour, outline="")
            elif edge == "bottom":
                y1 = height - round(height * band / self.bands)
                y0 = height - round(height * (band + 1) / self.bands)
                canvas.create_rectangle(0, y0, width, y1, fill=colour, outline="")
            elif edge == "left":
                x0 = round(width * band / self.bands)
                x1 = round(width * (band + 1) / self.bands)
                canvas.create_rectangle(x0, 0, x1, height, fill=colour, outline="")
            else:  # right
                x1 = width - round(width * band / self.bands)
                x0 = width - round(width * (band + 1) / self.bands)
                canvas.create_rectangle(x0, 0, x1, height, fill=colour, outline="")

    def _tick(self) -> None:
        if self._closed:
            return
        now = time.monotonic()
        elapsed = now - self.started
        self._read_state_file()

        if self.state == "off" or elapsed >= self.timeout:
            self.close()
            return
        if self.state == "done":
            if self.done_since is None:
                self.done_since = now
            elif now - self.done_since >= 1.4:
                self.close()
                return

        alpha = pulse_alpha(self.state, elapsed)
        if self.state == "done" and self.done_since is not None:
            alpha *= max(0.0, 1.0 - ((now - self.done_since) / 1.4))
        phase = elapsed * (2.6 if self.state == "thinking" else 1.5)
        for edge, window in self.windows.items():
            try:
                window.attributes("-alpha", max(0.0, min(1.0, alpha)))
                window.attributes("-topmost", True)
            except Exception:
                pass
            self._draw_edge(edge, phase)
        self.root.after(33, self._tick)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.root.destroy()
        except Exception:
            pass

    def run(self) -> None:
        if self.state == "off":
            self.close()
            return
        self.root.after(0, self._tick)
        self.root.mainloop()


def self_test() -> dict:
    rects = edge_rects(0, 0, 1920, 1080, 22)
    assert rects["top"] == (0, 0, 1920, 22)
    assert rects["bottom"] == (0, 1058, 1920, 22)
    assert rects["left"] == (0, 22, 22, 1036)
    assert rects["right"] == (1898, 22, 22, 1036)
    assert click_through_style(0) & WS_EX_TRANSPARENT
    assert normalize_state("THINKING") == "thinking"
    assert band_color("listening", 0, 10).startswith("#")
    return {
        "states": STATES,
        "rects": rects,
        "click_through_mask": hex(CLICK_THROUGH_MASK),
        "listening_alpha": round(pulse_alpha("listening", 0.5), 3),
        "thinking_alpha": round(pulse_alpha("thinking", 0.5), 3),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Ambient edge-glow overlay")
    parser.add_argument("--state", choices=STATES, default="listening")
    parser.add_argument("--state-file")
    parser.add_argument("--seconds", type=float, default=120.0,
                        help="maximum lifetime before auto-hide")
    parser.add_argument("--thickness", type=int, default=22)
    parser.add_argument("--self-test", action="store_true",
                        help="verify geometry/styles without showing a window")
    args = parser.parse_args(argv)
    if args.self_test:
        print(self_test())
        return 0
    EdgeGlowOverlay(
        state=args.state,
        state_file=args.state_file,
        timeout=args.seconds,
        thickness=args.thickness,
    ).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
