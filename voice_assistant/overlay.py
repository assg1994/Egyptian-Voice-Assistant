"""Ambient cloud-light overlay (original implementation).

Soft, cloud-like lights hug the screen edges.  The clouds themselves drift
slowly clockwise around the perimeter while a brighter illumination sweep
travels counter-clockwise, opposite to the cloud motion, so the light feels
alive without covering the centre of the screen.

On Windows the overlay is a single layered, click-through, no-activate,
topmost window with per-pixel alpha (UpdateLayeredWindow).  Rendering is
done with numpy at half resolution and stretched by GDI; the centre of the
frame is fully transparent.  A tiny state file lets the launcher move it
through listening -> thinking -> done.
"""
from __future__ import annotations

import argparse
import math
import os
import sys
import time
from pathlib import Path

STATES = ("listening", "thinking", "confirming", "executing", "done",
          "error", "paused", "off")

# Friendly aliases a launcher might write into the state file.
STATE_ALIASES = {"confirm": "confirming", "confirmation": "confirming",
                 "pause": "paused", "failed": "error", "failure": "error",
                 "run": "executing", "running": "executing",
                 "working": "executing"}

# Four cloud colours per state (RGB).  Listening borrows the familiar
# blue/cyan/violet/pink ambient family; thinking warms up; done settles
# into green/gold.  All artwork is generated here, nothing is copied.
PALETTES = {
    # Direction B (beta3 el AI): Warm amber gold + Teal accent, DESIGN.md tokens.
    "listening": ((242, 181, 68), (76, 218, 219), (255, 183, 124), (0, 105, 109)),
    "thinking": ((255, 183, 124), (242, 181, 68), (76, 218, 219), (150, 73, 0)),
    # Confirming: amber/gold - "waiting for your spoken yes".
    "confirming": ((242, 181, 68), (253, 235, 200), (232, 113, 10), (255, 183, 124)),
    "executing": ((76, 218, 219), (242, 181, 68), (0, 105, 109), (255, 183, 124)),
    "done": ((109, 213, 140), (242, 181, 68), (126, 226, 160), (76, 218, 219)),
    # Error: calm, muted red - noticeable, never alarming/flashing.
    "error": ((242, 184, 181), (232, 113, 10), (255, 180, 171), (179, 38, 30)),
    # Paused: very dim grey-teal, barely there.
    "paused": ((154, 165, 165), (92, 102, 102), (190, 201, 200), (63, 73, 73)),
    "off": ((0, 0, 0),) * 4,
}

# Motion, in perimeter-fractions per second.  Clouds drift clockwise (+),
# the illumination sweep travels counter-clockwise (-): opposite directions
# are the whole point of the effect.
MOTION = {
    # state: (cloud_speed, light_speed, global_alpha)
    "listening": (0.006, -0.018, 0.70),
    "thinking": (0.009, -0.028, 0.76),
    # Confirming drifts slowly; its strong slow pulse does the talking.
    "confirming": (0.0035, -0.008, 0.80),
    "executing": (0.008, -0.024, 0.76),
    "done": (0.005, -0.016, 0.78),
    "error": (0.0025, -0.006, 0.68),
    # Paused is near-static and dim: present, but clearly asleep.
    "paused": (0.0006, -0.0015, 0.35),
    "off": (0.0, 0.0, 0.0),
}

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
CLICK_THROUGH_MASK = (
    WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_LAYERED | WS_EX_NOACTIVATE
)

DEFAULT_DEPTH = 110  # how far the clouds reach in from each edge (px, full res)

# Cleanup watchdogs: the glow must never stay stuck on screen.  Real case
# (Ahmed, 2026-12-17): closing the Live Test terminal before the launcher
# wrote "done" left the detached overlay glowing until its 180s timeout.
# Now the lifetime is hard-capped, a stale state fades out, and the overlay
# exits as soon as its parent (launcher) process dies.
MAX_LIFETIME_SECONDS = 60.0
STALE_STATE_SECONDS = 45.0
FADE_OUT_SECONDS = 1.6
# Error glow shows briefly, then fades itself out (like done, but ~6s).
ERROR_VISIBLE_SECONDS = 6.0


def _clamp_intensity(intensity: float) -> float:
    return max(0.0, min(1.0, float(intensity)))


def _clamp_speed(speed: float) -> float:
    return max(0.0, min(4.0, float(speed)))


def parent_alive(pid: int | None) -> bool:
    """True while process ``pid`` exists (no pid = no parent to watch)."""
    if not pid:
        return True
    pid = int(pid)
    if pid == os.getpid():
        return True
    if sys.platform == "win32":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                # Access denied means it exists; anything else = gone.
                return kernel32.GetLastError() == 5
            try:
                exit_code = ctypes.c_ulong(0)
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return exit_code.value == 259  # STILL_ACTIVE
                return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return True  # never kill the glow on a check error alone
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def normalize_state(state: str | None) -> str:
    value = (state or "listening").strip().lower()
    value = STATE_ALIASES.get(value, value)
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
    """Legacy helper kept for the Tk fallback strips."""
    state = normalize_state(state)
    palette = PALETTES[state]
    position = 0.0 if bands <= 1 else band / (bands - 1)
    shimmer = 0.12 * math.sin(phase + position * math.pi)
    rgb = interpolate_color(palette[0], palette[2], position + shimmer)
    fade = 1.0 - (0.82 * position)
    return color_hex(tuple(round(channel * fade) for channel in rgb))


def pulse_alpha(state: str, elapsed: float, intensity: float = 1.0,
                speed: float = 1.0) -> float:
    """Breathing alpha per state, scaled by user intensity (0-1) and with
    the pulse rate scaled by the speed multiplier.  Defaults preserve the
    original look exactly."""
    state = normalize_state(state)
    t = elapsed * _clamp_speed(speed)
    if state == "off":
        return 0.0
    if state == "thinking":
        base = 0.86 + 0.14 * (0.5 + 0.5 * math.sin(t * 5.0))
    elif state == "confirming":
        # Slow, strong pulse: clearly "waiting for your confirmation".
        base = 0.68 + 0.32 * (0.5 + 0.5 * math.sin(t * 1.4))
    elif state == "error":
        base = 0.78 + 0.10 * (0.5 + 0.5 * math.sin(t * 1.2))  # calm
    elif state == "paused":
        base = 0.32 + 0.03 * math.sin(t * 0.5)  # dim, near-static
    elif state == "done":
        base = 0.9
    else:  # listening
        base = 0.82 + 0.18 * (0.5 + 0.5 * math.sin(t * 2.6))
    return max(0.0, min(1.0, base * _clamp_intensity(intensity)))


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


def virtual_screen_geometry(root=None) -> tuple[int, int, int, int]:
    """Virtual-desktop bounds on Windows, primary screen elsewhere."""
    if sys.platform == "win32":
        try:
            import ctypes

            user32 = ctypes.windll.user32
            values = tuple(user32.GetSystemMetrics(i) for i in (76, 77, 78, 79))
            if values[2] > 0 and values[3] > 0:
                return values
        except Exception:
            pass
    if root is not None:
        return (0, 0, root.winfo_screenwidth(), root.winfo_screenheight())
    return (0, 0, 1920, 1080)


def perimeter_point(s: float, width: float, height: float, inset: float):
    """Point at perimeter fraction ``s`` (clockwise from top-left corner).

    Returns (x, y, edge) where edge is 0=top, 1=right, 2=bottom, 3=left.
    """
    s = s % 1.0
    w = max(1.0, width - 2 * inset)
    h = max(1.0, height - 2 * inset)
    perimeter = 2.0 * (w + h)
    d = s * perimeter
    if d < w:  # top, left -> right
        return inset + d, inset, 0
    d -= w
    if d < h:  # right, top -> bottom
        return inset + w, inset + d, 1
    d -= h
    if d < w:  # bottom, right -> left
        return inset + w - d, inset + h, 2
    d -= w  # left, bottom -> top
    return inset, inset + h - d, 3


def circular_distance(a: float, b: float) -> float:
    diff = abs((a - b) % 1.0)
    return min(diff, 1.0 - diff)


def cloud_positions(elapsed: float, state: str, count: int = 16,
                    speed: float = 1.0):
    """Perimeter fractions of the clouds at ``elapsed`` (drift clockwise)."""
    cloud_speed, _light_speed, _alpha = MOTION[normalize_state(state)]
    cloud_speed *= _clamp_speed(speed)
    return [((i / count) + elapsed * cloud_speed) % 1.0 for i in range(count)]


def light_positions(elapsed: float, state: str, speed: float = 1.0):
    """Perimeter fractions of the two illumination sweeps (counter-clockwise)."""
    _cloud_speed, light_speed, _alpha = MOTION[normalize_state(state)]
    base = (elapsed * light_speed * _clamp_speed(speed)) % 1.0
    return [base, (base + 0.5) % 1.0]


def _cloud_sprite(np, width: int, height: int, seed: int):
    """Irregular soft cloud alpha mask: a few overlapping gaussian lobes."""
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    cx, cy = width / 2.0, height / 2.0
    alpha = np.zeros((height, width), dtype=np.float32)
    lobes = 5
    for i in range(lobes):
        if i == 0:
            ox, oy, sx, sy, weight = 0.0, 0.0, width * 0.38, height * 0.42, 1.0
        else:
            ox = rng.uniform(-0.30, 0.30) * width
            oy = rng.uniform(-0.22, 0.22) * height
            sx = rng.uniform(0.16, 0.30) * width
            sy = rng.uniform(0.20, 0.38) * height
            weight = rng.uniform(0.45, 0.85)
        alpha += weight * np.exp(
            -(((xx - cx - ox) / sx) ** 2 + ((yy - cy - oy) / sy) ** 2)
        )
    alpha /= alpha.max()
    # Soften the silhouette and taper to exactly zero at the sprite border
    # so there is never a visible rectangular edge.
    alpha = np.clip(alpha, 0.0, 1.0) ** 0.9
    win_x = np.sin(np.pi * (np.arange(width) + 0.5) / width) ** 1.5
    win_y = np.sin(np.pi * (np.arange(height) + 0.5) / height) ** 1.5
    alpha *= win_y[:, None] * win_x[None, :]
    return alpha.astype(np.float32)


class CloudField:
    """Renders one RGBA frame of drifting edge clouds + counter sweep."""

    def __init__(self, width: int, height: int, depth: int = DEFAULT_DEPTH,
                 cloud_count: int = 18, intensity: float = 1.0,
                 speed: float = 1.0, enabled: bool = True):
        import numpy as np

        self.np = np
        self.width = max(64, int(width))
        self.height = max(64, int(height))
        # depth == thickness: how far the clouds reach in from each edge.
        self.depth = max(24, int(depth))
        self.cloud_count = cloud_count
        self.intensity = _clamp_intensity(intensity)
        self.speed = _clamp_speed(speed)
        self.enabled = bool(enabled)

        # Sprite size: long along the edge, shallow into the screen.
        self.sprite_w = max(80, int(self.depth * 4.2))
        self.sprite_h = max(48, int(self.depth * 1.9))
        self.sprites = [
            _cloud_sprite(np, self.sprite_w, self.sprite_h, seed=1000 + i * 37)
            for i in range(4)
        ]
        self.sprites_v = [np.ascontiguousarray(s.T) for s in self.sprites]

        # Per-cloud character: colour slot, size jitter, bob phase, strength.
        rng = np.random.default_rng(20261217)
        self.clouds = []
        for i in range(cloud_count):
            self.clouds.append({
                "offset": i / cloud_count + rng.uniform(-0.012, 0.012),
                "color": i % 4,
                "sprite": i % 4,
                "scale": rng.uniform(0.8, 1.3),
                "bob_phase": rng.uniform(0, math.tau),
                "bob_speed": rng.uniform(0.25, 0.5),
                "strength": rng.uniform(0.65, 0.95),
            })

        # Edge falloff mask: 1 at the border, 0 beyond depth*1.45 inward,
        # so the centre of the screen is always fully transparent.
        yy, xx = np.mgrid[0:self.height, 0:self.width].astype(np.float32)
        dist = np.minimum(
            np.minimum(xx, self.width - 1 - xx),
            np.minimum(yy, self.height - 1 - yy),
        )
        reach = self.depth * 1.45
        mask = np.clip(1.0 - dist / reach, 0.0, 1.0)
        self.edge_mask = (mask * mask * (3.0 - 2.0 * mask)).astype(np.float32)

        # Current palette (float RGB x4) eases toward the state palette.
        self.palette = np.array(PALETTES["listening"], dtype=np.float32)
        self._accum = np.zeros((self.height, self.width, 3), dtype=np.float32)
        self._alpha_accum = np.zeros((self.height, self.width), dtype=np.float32)
        self._last_state = "listening"

    def _ease_palette(self, state: str, dt: float):
        target = self.np.array(PALETTES[state], dtype=self.np.float32)
        k = 1.0 - math.exp(-max(0.0, dt) * 4.5)
        self.palette += (target - self.palette) * k

    def _stamp(self, accum, alpha_accum, sprite, cx, cy, color, strength):
        """Additively stamp one cloud sprite centred at (cx, cy)."""
        np = self.np
        sh, sw = sprite.shape
        x0, y0 = int(round(cx - sw / 2)), int(round(cy - sh / 2))
        x1, y1 = x0 + sw, y0 + sh
        fx0, fy0 = max(0, x0), max(0, y0)
        fx1, fy1 = min(self.width, x1), min(self.height, y1)
        if fx1 <= fx0 or fy1 <= fy0:
            return
        sub = sprite[fy0 - y0:fy1 - y0, fx0 - x0:fx1 - x0] * strength
        region = accum[fy0:fy1, fx0:fx1]
        inv = 1.0 / 255.0
        region[:, :, 0] += sub * (color[0] * inv)
        region[:, :, 1] += sub * (color[1] * inv)
        region[:, :, 2] += sub * (color[2] * inv)
        alpha_accum[fy0:fy1, fx0:fx1] += sub

    def render(self, state: str, elapsed: float, dt: float = 1 / 30,
               fade: float = 1.0, premultiplied: bool = False,
               intensity: float | None = None, speed: float | None = None,
               enabled: bool | None = None):
        """Return an (H, W, 4) uint8 straight-alpha RGBA frame.

        intensity (0-1), speed (multiplier) and enabled default to the
        field's settings; per-call values override them."""
        np = self.np
        state = normalize_state(state)
        if enabled is None:
            enabled = self.enabled
        if not enabled or state == "off":
            return np.zeros((self.height, self.width, 4), dtype=np.uint8)
        intensity = self.intensity if intensity is None else _clamp_intensity(intensity)
        speed = self.speed if speed is None else _clamp_speed(speed)
        # Motion/pulse run on speed-scaled time; palette easing stays real-time.
        t = elapsed * speed
        self._ease_palette(state, dt)
        cloud_speed, light_speed, global_alpha = MOTION[state]
        if state == "done":
            # Done historically ignores the pulse; intensity still applies.
            global_alpha *= max(0.0, min(1.0, fade)) * intensity
        else:
            global_alpha *= max(0.0, min(1.0, fade)) * pulse_alpha(
                state, elapsed, intensity=intensity, speed=speed)

        accum = self._accum
        alpha_accum = self._alpha_accum
        accum.fill(0.0)
        alpha_accum.fill(0.0)
        lights = light_positions(elapsed, state, speed=speed)

        for cloud in self.clouds:
            s = (cloud["offset"] + t * cloud_speed) % 1.0
            bob = math.sin(t * cloud["bob_speed"] * math.tau
                           + cloud["bob_phase"])
            inset = self.depth * (0.10 + 0.08 * bob)
            x, y, edge = perimeter_point(s, self.width, self.height, inset)
            # Illumination: brightest when a counter-moving sweep passes.
            glow = 0.0
            for light_s in lights:
                d = circular_distance(s, light_s)
                glow += math.exp(-(d / 0.085) ** 2)
            breathe = 0.85 + 0.15 * math.sin(
                t * 0.9 + cloud["bob_phase"] * 2.0)
            strength = cloud["strength"] * breathe * (0.85 + 0.95 * min(glow, 1.2))
            sprite = (self.sprites if edge in (0, 2) else self.sprites_v)[
                cloud["sprite"]]
            if cloud["scale"] != 1.0:
                step = max(1, int(round(1.0 / cloud["scale"]))) \
                    if cloud["scale"] < 1.0 else 1
                if step > 1:
                    sprite = sprite[::step, ::step]
            color = self.palette[cloud["color"]]
            # Brighten toward white where the sweep passes over the cloud.
            lift = min(glow, 1.0) * 0.42  # glass specular lift
            color = color + (255.0 - color) * lift
            self._stamp(accum, alpha_accum, sprite, x, y, color, strength)

        # The travelling illumination cores themselves: pale, soft, and
        # moving opposite to the clouds.
        for light_s in lights:
            x, y, edge = perimeter_point(
                light_s, self.width, self.height, self.depth * 0.10)
            sprite = (self.sprites if edge in (0, 2) else self.sprites_v)[1]
            self._stamp(accum, alpha_accum, sprite, x, y,
                        np.array([210.0, 225.0, 255.0], dtype=np.float32), 0.30)

        # B-glass: capped alpha so clouds read as frosted glass, not paint.
        alpha = np.clip(alpha_accum, 0.0, 0.62) * self.edge_mask * global_alpha
        frame = np.empty((self.height, self.width, 4), dtype=np.uint8)
        if premultiplied:
            # Windows path: accum is already colour*alpha; just apply the
            # edge mask / global fade and a gentle luminance lift.  This
            # skips the full-frame normalisation division.
            lift = (self.edge_mask * global_alpha * 1.12)[:, :, None]
            frame[:, :, :3] = (np.clip(accum * lift, 0.0, 1.0) * 255.0) \
                .astype(np.uint8)
        else:
            # Normalise colour by accumulated alpha so overlaps stay
            # luminous instead of blowing out to white everywhere.
            denom = np.maximum(alpha_accum, 1e-4)[:, :, None]
            rgb = np.clip(accum / denom, 0.0, 1.0)
            rgb = np.clip(
                rgb * (0.9 + 0.4 * np.clip(alpha_accum, 0, 1))[:, :, None],
                0.0, 1.0)
            frame[:, :, :3] = (rgb * 255.0).astype(np.uint8)
        frame[:, :, 3] = (alpha * 255.0).astype(np.uint8)
        return frame


def render_preview_frame(width=1280, height=720, state="listening",
                         elapsed=2.0, depth=110, thickness=None,
                         intensity=1.0, speed=1.0, enabled=True):
    """One RGBA frame for previews/tests (no window needed).

    ``thickness`` is an alias for ``depth`` (cloud reach in px)."""
    field = CloudField(width, height,
                       depth=depth if thickness is None else thickness,
                       intensity=intensity, speed=speed, enabled=enabled)
    # Settle the palette on the requested state before the still frame.
    field.palette = field.np.array(PALETTES[normalize_state(state)],
                                   dtype=field.np.float32)
    return field.render(state, elapsed, dt=1.0)


class _StateWatcher:
    """Shared state-file / lifetime logic for both overlay backends."""

    def __init__(self, state, state_file, timeout, parent_pid=None,
                 clock=time.monotonic, parent_alive_fn=None):
        self.state = normalize_state(state)
        self.state_file = Path(state_file) if state_file else None
        # Hard cap: no caller can keep the glow alive past the maximum.
        self.timeout = min(max(1.0, float(timeout)), MAX_LIFETIME_SECONDS)
        self.parent_pid = int(parent_pid) if parent_pid else None
        self._clock = clock
        self._parent_alive = parent_alive_fn or parent_alive
        self.started = self._clock()
        self.last_state_change = self.started
        self.done_since = self.started if self.state == "done" else None
        self.error_since = self.started if self.state == "error" else None
        self._state_mtime = None
        self._read_state_file(force=True)

    def _read_state_file(self, force: bool = False) -> None:
        if not self.state_file:
            return
        try:
            mtime = self.state_file.stat().st_mtime_ns
            if not force and mtime == self._state_mtime:
                return
            self._state_mtime = mtime
            new_state = normalize_state(
                self.state_file.read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            return
        if new_state != self.state:
            self.state = new_state
            self.last_state_change = self._clock()
            self.done_since = self.last_state_change if new_state == "done" else None
            self.error_since = self.last_state_change if new_state == "error" else None

    def poll(self):
        """Return (alive, fade).

        Dies (fade 0) on: state off, parent/launcher process exit (terminal
        closed), the hard lifetime cap, or a stale state with no update.
        Done and the watchdogs fade out smoothly over ~1.6 seconds.
        """
        now = self._clock()
        elapsed = now - self.started
        self._read_state_file()
        if self.state == "off":
            return False, 0.0
        if self.parent_pid and not self._parent_alive(self.parent_pid):
            return False, 0.0
        if self.state == "paused":
            # Paused glow persists while paused: the stale-state watchdog
            # does not apply.  The hard lifetime cap and parent-death
            # checks above still do, so it can never stick forever.
            deadline = self.started + self.timeout
        else:
            # Confirming waits here up to the stale limit (no early fade):
            # it is waiting for the user's yes, like listening/thinking.
            deadline = min(self.started + self.timeout,
                           self.last_state_change + STALE_STATE_SECONDS)
        if now >= deadline:
            return False, 0.0
        # Gentle fade-in so the clouds bloom instead of popping.
        fade = min(1.0, elapsed / 0.45)
        # Fade into the watchdog deadline instead of vanishing abruptly.
        remaining = deadline - now
        if remaining < FADE_OUT_SECONDS:
            fade *= max(0.0, remaining / FADE_OUT_SECONDS)
        if self.state == "done":
            if self.done_since is None:
                self.done_since = now
            done_for = now - self.done_since
            if done_for >= FADE_OUT_SECONDS:
                return False, 0.0
            fade *= max(0.0, 1.0 - done_for / FADE_OUT_SECONDS)
        if self.state == "error":
            # Error shows calmly for ~6s, fading over the last stretch,
            # then dies on its own (done-like, just longer).
            if self.error_since is None:
                self.error_since = now
            error_for = now - self.error_since
            if error_for >= ERROR_VISIBLE_SECONDS:
                return False, 0.0
            remaining_error = ERROR_VISIBLE_SECONDS - error_for
            if remaining_error < FADE_OUT_SECONDS:
                fade *= max(0.0, remaining_error / FADE_OUT_SECONDS)
        return True, fade

    @property
    def elapsed(self) -> float:
        return self._clock() - self.started


class _WindowsLayeredOverlay:
    """Full-screen per-pixel-alpha layered window (click-through)."""

    def __init__(self, watcher: _StateWatcher, depth: int,
                 intensity: float = 1.0, speed: float = 1.0):
        import ctypes
        from ctypes import wintypes

        self.ctypes = ctypes
        self.wintypes = wintypes
        self.watcher = watcher
        self.user32 = ctypes.windll.user32
        self.gdi32 = ctypes.windll.gdi32
        self.kernel32 = ctypes.windll.kernel32

        x, y, width, height = virtual_screen_geometry()
        self.x, self.y, self.width, self.height = x, y, width, height
        # Render at half resolution; GDI stretches the soft clouds up.
        self.render_w = max(320, int(width * 0.35))
        self.render_h = max(240, int(height * 0.35))
        scale = self.render_w / width
        self.field = CloudField(self.render_w, self.render_h,
                                depth=max(24, int(depth * scale)),
                                intensity=intensity, speed=speed)

        self._set_prototypes()
        self.hwnd = self._create_window()
        self.screen_dc = self.user32.GetDC(None)
        self.mem_dc = self.gdi32.CreateCompatibleDC(self.screen_dc)
        self.bitmap, self.bits = self._create_dib(width, height)
        self.gdi32.SelectObject(self.mem_dc, self.bitmap)
        self.src_dc = self.gdi32.CreateCompatibleDC(self.screen_dc)
        self.src_bitmap, self.src_bits = self._create_dib(
            self.render_w, self.render_h)
        self.gdi32.SelectObject(self.src_dc, self.src_bitmap)
        self.gdi32.SetStretchBltMode(self.mem_dc, 4)  # HALFTONE


    def _set_prototypes(self):
        """64-bit-safe ctypes signatures (handles must not truncate)."""
        ctypes, wintypes = self.ctypes, self.wintypes
        u, g = self.user32, self.gdi32
        u.CreateWindowExW.restype = wintypes.HWND
        u.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
        u.RegisterClassW.restype = wintypes.ATOM
        u.DefWindowProcW.restype = ctypes.c_ssize_t
        u.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT,
                                     wintypes.WPARAM, wintypes.LPARAM]
        u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND,
                                   ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, wintypes.UINT]
        u.GetDC.restype = wintypes.HDC
        u.UpdateLayeredWindow.argtypes = [
            wintypes.HWND, wintypes.HDC, ctypes.c_void_p, ctypes.c_void_p,
            wintypes.HDC, ctypes.c_void_p, wintypes.COLORREF,
            ctypes.c_void_p, wintypes.DWORD]
        g.CreateCompatibleDC.restype = wintypes.HDC
        g.CreateCompatibleDC.argtypes = [wintypes.HDC]
        g.CreateDIBSection.restype = wintypes.HBITMAP
        g.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.c_void_p,
                                       wintypes.UINT, ctypes.c_void_p,
                                       wintypes.HANDLE, wintypes.DWORD]
        g.SelectObject.restype = wintypes.HGDIOBJ
        g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        g.StretchBlt.argtypes = [wintypes.HDC] + [ctypes.c_int] * 4 + \
            [wintypes.HDC] + [ctypes.c_int] * 4 + [wintypes.DWORD]
        g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        g.SetStretchBltMode.argtypes = [wintypes.HDC, ctypes.c_int]
        g.DeleteDC.argtypes = [wintypes.HDC]
        u.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        u.DestroyWindow.argtypes = [wintypes.HWND]
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        self.kernel32.GetModuleHandleW.restype = wintypes.HMODULE

    def _create_window(self):
        ctypes, wintypes = self.ctypes, self.wintypes
        user32 = self.user32

        class WNDCLASS(ctypes.Structure):
            _fields_ = [
                ("style", wintypes.UINT),
                ("lpfnWndProc", ctypes.c_void_p),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
            ]

        def _proc(hwnd, msg, wp, lp):
            if msg in (0x0010, 0x0002):  # WM_CLOSE / WM_DESTROY
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wp, lp)

        self._wndproc = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
            wintypes.WPARAM, wintypes.LPARAM)(_proc)
        wc = WNDCLASS()
        wc.lpfnWndProc = ctypes.cast(self._wndproc, ctypes.c_void_p)
        wc.hInstance = self.kernel32.GetModuleHandleW(None)
        wc.lpszClassName = "VoiceAssistantAmbientClouds"
        user32.RegisterClassW(ctypes.byref(wc))

        WS_POPUP = 0x80000000
        hwnd = user32.CreateWindowExW(
            CLICK_THROUGH_MASK, wc.lpszClassName, "Voice Assistant Ambient",
            WS_POPUP, self.x, self.y, self.width, self.height,
            None, None, wc.hInstance, None)
        if not hwnd:
            raise OSError("CreateWindowExW failed")
        HWND_TOPMOST = -1
        SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x0010, 0x0040
        user32.SetWindowPos(hwnd, HWND_TOPMOST, self.x, self.y,
                            self.width, self.height,
                            SWP_NOACTIVATE | SWP_SHOWWINDOW)
        user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE: never steals focus
        return hwnd

    def _create_dib(self, width, height):
        ctypes = self.ctypes

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32),
                ("biHeight", ctypes.c_int32), ("biPlanes", ctypes.c_uint16),
                ("biBitCount", ctypes.c_uint16),
                ("biCompression", ctypes.c_uint32),
                ("biSizeImage", ctypes.c_uint32),
                ("biXPelsPerMeter", ctypes.c_int32),
                ("biYPelsPerMeter", ctypes.c_int32),
                ("biClrUsed", ctypes.c_uint32),
                ("biClrImportant", ctypes.c_uint32),
            ]

        header = BITMAPINFOHEADER()
        header.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        header.biWidth = width
        header.biHeight = -height  # top-down
        header.biPlanes = 1
        header.biBitCount = 32
        bits = ctypes.c_void_p()
        bitmap = self.gdi32.CreateDIBSection(
            self.screen_dc if hasattr(self, "screen_dc") else None,
            ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
        if not bitmap:
            raise OSError("CreateDIBSection failed")
        return bitmap, bits

    def _present(self, frame_rgba) -> None:
        ctypes, wintypes = self.ctypes, self.wintypes
        np = self.field.np
        # Frame arrives premultiplied RGBA; swizzle to BGRA in place order.
        bgra = np.empty_like(frame_rgba)
        bgra[:, :, 0] = frame_rgba[:, :, 2]
        bgra[:, :, 1] = frame_rgba[:, :, 1]
        bgra[:, :, 2] = frame_rgba[:, :, 0]
        bgra[:, :, 3] = frame_rgba[:, :, 3]
        data = np.ascontiguousarray(bgra).tobytes()
        ctypes.memmove(self.src_bits, data, len(data))
        SRCCOPY = 0x00CC0020
        self.gdi32.StretchBlt(
            self.mem_dc, 0, 0, self.width, self.height,
            self.src_dc, 0, 0, self.render_w, self.render_h, SRCCOPY)

        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        class SIZE(ctypes.Structure):
            _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]

        class BLENDFUNCTION(ctypes.Structure):
            _fields_ = [("BlendOp", ctypes.c_ubyte),
                        ("BlendFlags", ctypes.c_ubyte),
                        ("SourceConstantAlpha", ctypes.c_ubyte),
                        ("AlphaFormat", ctypes.c_ubyte)]

        dst = POINT(self.x, self.y)
        size = SIZE(self.width, self.height)
        src = POINT(0, 0)
        blend = BLENDFUNCTION(0, 0, 255, 1)  # AC_SRC_OVER, AC_SRC_ALPHA
        ULW_ALPHA = 0x00000002
        self.user32.UpdateLayeredWindow(
            self.hwnd, self.screen_dc, ctypes.byref(dst), ctypes.byref(size),
            self.mem_dc, ctypes.byref(src), 0, ctypes.byref(blend), ULW_ALPHA)

    def run(self) -> None:
        ctypes, wintypes = self.ctypes, self.wintypes
        msg = wintypes.MSG()
        last = time.monotonic()
        try:
            while True:
                while self.user32.PeekMessageW(
                        ctypes.byref(msg), None, 0, 0, 1):  # PM_REMOVE
                    if msg.message == 0x0012:  # WM_QUIT
                        return
                    self.user32.TranslateMessage(ctypes.byref(msg))
                    self.user32.DispatchMessageW(ctypes.byref(msg))
                alive, fade = self.watcher.poll()
                if not alive:
                    return
                now = time.monotonic()
                dt = min(0.1, now - last)
                last = now
                frame = self.field.render(
                    self.watcher.state, self.watcher.elapsed, dt=dt,
                    fade=fade, premultiplied=True)
                self._present(frame)
                # ~20 fps is plenty for drifting clouds; stay light on CPU.
                spent = time.monotonic() - now
                if spent < 1 / 20:
                    time.sleep(1 / 20 - spent)
        finally:
            self.close()

    def close(self) -> None:
        try:
            if getattr(self, "hwnd", None):
                self.user32.DestroyWindow(self.hwnd)
                self.hwnd = None
            for handle in ("bitmap", "src_bitmap"):
                if getattr(self, handle, None):
                    self.gdi32.DeleteObject(getattr(self, handle))
            for dc in ("mem_dc", "src_dc"):
                if getattr(self, dc, None):
                    self.gdi32.DeleteDC(getattr(self, dc))
            if getattr(self, "screen_dc", None):
                self.user32.ReleaseDC(None, self.screen_dc)
        except Exception:
            pass


class _TkStripOverlay:
    """Fallback for non-Windows / no-numpy: soft gradient edge strips."""

    def __init__(self, watcher: _StateWatcher, depth: int,
                 intensity: float = 1.0, speed: float = 1.0):
        import tkinter as tk

        self.tk = tk
        self.watcher = watcher
        self.intensity = _clamp_intensity(intensity)
        self.speed = _clamp_speed(speed)
        self.thickness = max(18, min(int(depth), 64))
        self.bands = 14
        self.root = tk.Tk()
        self.root.withdraw()
        x, y, width, height = virtual_screen_geometry(self.root)
        self.windows, self.canvases = {}, {}
        for edge, (rx, ry, rw, rh) in edge_rects(
                x, y, width, height, self.thickness).items():
            if rw <= 0 or rh <= 0:
                continue
            window = tk.Toplevel(self.root)
            window.overrideredirect(True)
            window.attributes("-topmost", True)
            window.configure(bg="black")
            window.geometry(f"{rw}x{rh}+{rx}+{ry}")
            canvas = tk.Canvas(window, width=rw, height=rh, bg="black",
                               highlightthickness=0, bd=0)
            canvas.pack(fill="both", expand=True)
            self.windows[edge], self.canvases[edge] = window, canvas
        self.root.update_idletasks()

    def _draw(self, edge, phase):
        canvas = self.canvases[edge]
        width, height = canvas.winfo_width(), canvas.winfo_height()
        canvas.delete("all")
        for band in range(self.bands):
            colour = band_color(self.watcher.state, band, self.bands, phase)
            t0, t1 = band / self.bands, (band + 1) / self.bands
            if edge == "top":
                canvas.create_rectangle(0, height * t0, width, height * t1,
                                        fill=colour, outline="")
            elif edge == "bottom":
                canvas.create_rectangle(0, height * (1 - t1), width,
                                        height * (1 - t0),
                                        fill=colour, outline="")
            elif edge == "left":
                canvas.create_rectangle(width * t0, 0, width * t1, height,
                                        fill=colour, outline="")
            else:
                canvas.create_rectangle(width * (1 - t1), 0, width * (1 - t0),
                                        height, fill=colour, outline="")

    def _tick(self):
        alive, fade = self.watcher.poll()
        if not alive:
            self.root.destroy()
            return
        elapsed = self.watcher.elapsed
        alpha = pulse_alpha(self.watcher.state, elapsed,
                            intensity=self.intensity, speed=self.speed) * fade
        # Clouds drift one way, shimmer phase runs the other.
        phase = -elapsed * self.speed * 2.2
        for edge, window in self.windows.items():
            try:
                window.attributes("-alpha", max(0.0, min(1.0, alpha)))
                window.attributes("-topmost", True)
            except Exception:
                pass
            self._draw(edge, phase)
        self.root.after(33, self._tick)

    def run(self):
        self.root.after(0, self._tick)
        self.root.mainloop()


class EdgeGlowOverlay:
    """Ambient cloud overlay; picks the layered backend when possible."""

    def __init__(self, state: str = "listening",
                 state_file: str | Path | None = None,
                 timeout: float = MAX_LIFETIME_SECONDS,
                 thickness: int = DEFAULT_DEPTH,
                 bands: int = 10, parent_pid: int | None = None,
                 intensity: float = 1.0, speed: float = 1.0,
                 enabled: bool = True):
        self.watcher = _StateWatcher(state, state_file, timeout,
                                     parent_pid=parent_pid)
        # Legacy launchers passed the old 22px strip thickness; the cloud
        # depth needs more room, so treat tiny values as "use default".
        self.depth = int(thickness) if int(thickness) >= 60 else DEFAULT_DEPTH
        self.intensity = _clamp_intensity(intensity)
        self.speed = _clamp_speed(speed)
        self.enabled = bool(enabled)
        self._backend = None

    @property
    def state(self) -> str:
        return self.watcher.state

    def run(self) -> None:
        if not self.enabled or self.watcher.state == "off":
            return
        if sys.platform == "win32":
            try:
                import numpy  # noqa: F401
                self._backend = _WindowsLayeredOverlay(
                    self.watcher, self.depth,
                    intensity=self.intensity, speed=self.speed)
                self._backend.run()
                return
            except Exception:
                self._backend = None  # fall through to Tk strips
        self._backend = _TkStripOverlay(
            self.watcher, self.depth,
            intensity=self.intensity, speed=self.speed)
        self._backend.run()

    def close(self) -> None:
        if self._backend is not None and hasattr(self._backend, "close"):
            self._backend.close()


def self_test() -> dict:
    rects = edge_rects(0, 0, 1920, 1080, 22)
    assert rects["top"] == (0, 0, 1920, 22)
    assert click_through_style(0) & WS_EX_TRANSPARENT
    assert normalize_state("THINKING") == "thinking"
    for new_state in ("confirming", "executing", "error", "paused"):
        assert normalize_state(new_state) == new_state
        assert new_state in PALETTES and new_state in MOTION
    assert normalize_state("confirm") == "confirming"
    assert pulse_alpha("paused", 1.0) < pulse_alpha("listening", 1.0)
    assert pulse_alpha("listening", 1.0, intensity=0.0) == 0.0
    assert pulse_alpha("off", 1.0) == 0.0
    # Clouds and illumination must move in opposite directions.
    cloud_speed, light_speed, _ = MOTION["listening"]
    assert cloud_speed > 0 and light_speed < 0
    clouds_a, clouds_b = cloud_positions(0.0, "listening"), \
        cloud_positions(2.0, "listening")
    lights_a, lights_b = light_positions(0.0, "listening"), \
        light_positions(2.0, "listening")
    assert clouds_b[0] > clouds_a[0]
    assert circular_distance(lights_b[0], lights_a[0]) > 0.01
    assert (lights_b[0] - lights_a[0]) % 1.0 > 0.5  # moved backwards
    result = {
        "states": STATES,
        "rects": rects,
        "click_through_mask": hex(CLICK_THROUGH_MASK),
        "cloud_speed": cloud_speed,
        "light_speed": light_speed,
        "listening_alpha": round(pulse_alpha("listening", 0.5), 3),
    }
    try:
        frame = render_preview_frame(640, 360, "listening", elapsed=2.0,
                                     depth=70)
        centre_alpha = int(frame[180, 320, 3])
        edge_alpha = int(frame[2, 320, 3])
        assert centre_alpha == 0, centre_alpha
        assert edge_alpha > 40, edge_alpha
        result["centre_alpha"] = centre_alpha
        result["edge_alpha"] = edge_alpha
    except ImportError:
        result["render"] = "numpy unavailable"
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Ambient cloud-light overlay")
    parser.add_argument("--state", choices=STATES, default="listening")
    parser.add_argument("--state-file")
    parser.add_argument("--seconds", type=float, default=MAX_LIFETIME_SECONDS,
                        help="maximum lifetime before auto-hide (hard-capped)")
    parser.add_argument("--parent-pid", type=int, default=None,
                        help="exit as soon as this launcher process dies")
    parser.add_argument("--thickness", type=int, default=DEFAULT_DEPTH,
                        help="cloud depth in px (legacy small values ignored)")
    parser.add_argument("--intensity", type=float, default=1.0,
                        help="glow intensity multiplier, 0-1")
    parser.add_argument("--speed", type=float, default=1.0,
                        help="motion/pulse speed multiplier")
    parser.add_argument("--enabled", action=argparse.BooleanOptionalAction,
                        default=True,
                        help="--no-enabled disables the glow entirely")
    parser.add_argument("--self-test", action="store_true",
                        help="verify geometry/motion/render without a window")
    args = parser.parse_args(argv)
    if args.self_test:
        print(self_test())
        return 0
    EdgeGlowOverlay(state=args.state, state_file=args.state_file,
                    timeout=args.seconds, thickness=args.thickness,
                    parent_pid=args.parent_pid, intensity=args.intensity,
                    speed=args.speed, enabled=args.enabled).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
