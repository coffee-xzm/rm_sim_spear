"""Interchangeable sources of :class:`~.intent.RawInput`.

A session only needs one method, ``poll(dt_s)``; where the sample comes from is a
runner decision:

``ScriptedInput``  replay of a recorded sample list -- deterministic, used by
                   headless tests/CI and by the packet-capture style repro runs.
``GlfwInput``      a small GLFW window that owns the keyboard and pointer (the
                   operator station); it draws nothing, because the picture is
                   the MuJoCo/UE window, and only consumes events.
``NullInput``      no operator at all, for ``--headless`` runs driven elsewhere.

``glfw`` is imported lazily inside :class:`GlfwInput`, so the offline suite (and
the system ``python3`` that may not have the package) can import this module
without touching X11.  Mouse motion stays in *pixels*: sensitivity is robot data
(``profile.GimbalProfile.mouse_yaw_deg_per_px``), not an input-layer concern.
"""

from __future__ import annotations

import json
import os
import warnings
from collections.abc import Sequence
from dataclasses import fields, replace
from pathlib import Path
from typing import Any, Protocol

from .bindings import Bindings
from .intent import RawInput

__all__ = ["GlfwInput", "InputSource", "NullInput", "ScriptedInput"]

_BUTTON_NAMES = {
    "MOUSE_BUTTON_LEFT": "MOUSE_LEFT",
    "MOUSE_BUTTON_RIGHT": "MOUSE_RIGHT",
    "MOUSE_BUTTON_MIDDLE": "MOUSE_MIDDLE",
    "MOUSE_BUTTON_4": "MOUSE_4",
    "MOUSE_BUTTON_5": "MOUSE_5",
    "MOUSE_BUTTON_6": "MOUSE_6",
    "MOUSE_BUTTON_7": "MOUSE_7",
    "MOUSE_BUTTON_8": "MOUSE_8",
}


class InputSource(Protocol):
    """One control tick's worth of operator input, however it is produced.

    ``quit_requested`` has a default so scripted/null sources need not implement
    it: only the interactive station can receive ESC or a window close.
    """

    @property
    def quit_requested(self) -> bool:
        """True once the operator asked to leave (ESC or window close)."""
        return False

    def poll(self, dt_s: float) -> RawInput:
        """Return the sample for the interval since the previous poll."""
        ...

    def close(self) -> None:
        """Release whatever the source owns; safe to call more than once."""
        ...


class ScriptedInput(InputSource):
    """Replay a fixed list of samples, one per :meth:`poll`.

    An exhausted source keeps returning an empty sample rather than raising, so
    a headless runner can stop on :attr:`exhausted` after a clean final tick
    instead of unwinding an exception from the control loop.  The caller's
    ``dt_s`` wins when it is positive (that is the tick the sample is actually
    being used for); a non-positive ``dt_s`` keeps the recorded timing.
    """

    def __init__(self, samples: Sequence[RawInput]) -> None:
        self._samples = list(samples)
        self._index = 0

    @classmethod
    def from_json(cls, path: str | Path) -> "ScriptedInput":
        """Load ``[{"dt_s": 0.01, "forward": 1.0, "fire": true}, ...]``.

        Missing fields fall back to :class:`RawInput` defaults, and unknown
        fields are rejected so a typo in a recorded script fails loudly instead
        of silently producing an all-zero sample.
        """
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(payload, list):
            raise ValueError(
                "scripted input JSON must be a list of samples, got "
                f"{type(payload).__name__}")
        known = {field.name for field in fields(RawInput)}
        samples: list[RawInput] = []
        for index, entry in enumerate(payload):
            if not isinstance(entry, dict):
                raise ValueError(
                    f"sample {index}: expected an object, got {type(entry).__name__}")
            unknown = set(entry) - known
            if unknown:
                raise ValueError(f"sample {index}: unknown field(s) {sorted(unknown)}")
            samples.append(RawInput(**entry))
        return cls(samples)

    @property
    def exhausted(self) -> bool:
        """True after the last sample has been returned."""
        return self._index >= len(self._samples)

    @property
    def remaining(self) -> int:
        """Number of samples not yet polled."""
        return len(self._samples) - self._index

    def poll(self, dt_s: float) -> RawInput:
        dt = max(float(dt_s), 0.0)
        if self.exhausted:
            return RawInput(dt_s=dt)
        sample = self._samples[self._index]
        self._index += 1
        if dt > 0.0:
            return replace(sample, dt_s=dt)
        return sample

    def close(self) -> None:
        """A list has nothing to release."""


class NullInput(InputSource):
    """An operator who never touches anything; for externally driven runs."""

    def poll(self, dt_s: float) -> RawInput:
        return RawInput(dt_s=max(float(dt_s), 0.0))

    def close(self) -> None:
        """Nothing to release."""


class GlfwInput(InputSource):
    """Pointer-locked GLFW window that turns device events into ``RawInput``.

    The window is the *event owner*, not the display: it is never painted and
    ``swap_buffers`` is never called (the MuJoCo/UE view provides the visual).
    Callbacks merely accumulate state; :meth:`poll` drains that state once per
    control tick, so mouse motion is the sum of the deltas since the previous
    poll rather than a value that depends on how often events were delivered.

    Raw mouse motion is used when the platform supports it; otherwise GLFW's
    virtual cursor deltas are used and a one-line warning is emitted.  The first
    cursor callback after acquiring focus only resets the reference point, which
    discards the large bogus delta that otherwise appears on pointer lock.

    ``glfw`` is imported in ``__init__`` so importing this module on a headless
    machine (or without the package) never touches the C library.
    """

    def __init__(
        self,
        bindings: Bindings,
        *,
        title: str = "RM Teleop",
        window_size: tuple[int, int] = (480, 320),
    ) -> None:
        self.bindings = bindings
        self.title = title
        self.window_size = window_size
        self._window: Any | None = None
        self._closed = False
        self._quit_requested = False
        self._held_keys: set[str] = set()
        self._pressed_keys: set[str] = set()
        self._held_buttons: set[str] = set()
        self._pending_dx_px = 0.0
        self._pending_dy_px = 0.0
        self._last_cursor: tuple[float, float] | None = None
        try:
            import glfw
        except ImportError as exc:
            raise RuntimeError(
                "GlfwInput needs the 'glfw' Python package and a display; "
                "use ScriptedInput or NullInput for headless runs") from exc
        self._glfw = glfw
        self._key_names = {
            value: name[len("KEY_"):]
            for name, value in vars(glfw).items()
            if name.startswith("KEY_") and not name.endswith("_LAST")
        }
        self._button_names = {
            vars(glfw)[name]: token
            for name, token in _BUTTON_NAMES.items()
            if name in vars(glfw)
        }
        self._open_window()

    @property
    def quit_requested(self) -> bool:
        return self._quit_requested

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def window(self) -> Any | None:
        """The underlying GLFW window, for diagnostics; ``None`` after close."""
        return self._window

    def poll(self, dt_s: float) -> RawInput:
        dt = max(float(dt_s), 0.0)
        if self._closed or self._window is None:
            return RawInput(dt_s=dt)
        glfw = self._glfw
        # Exactly one event pump per tick: the deltas below are the accumulated
        # motion of everything this pump delivered.
        glfw.poll_events()
        if glfw.window_should_close(self._window):
            self._quit_requested = True

        mouse_dx_px = self._pending_dx_px
        mouse_dy_px = self._pending_dy_px
        self._pending_dx_px = 0.0
        self._pending_dy_px = 0.0
        pressed_keys = self._pressed_keys
        self._pressed_keys = set()
        return self.bindings.resolve(
            dt,
            held_keys=self._held_keys,
            held_buttons=self._held_buttons,
            pressed_keys=pressed_keys,
            mouse_dx_px=mouse_dx_px,
            mouse_dy_px=mouse_dy_px,
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        window = self._window
        self._window = None
        try:
            if window is not None:
                self._glfw.destroy_window(window)
        finally:
            self._glfw.terminate()

    def _open_window(self) -> None:
        glfw = self._glfw
        try:
            initialized = glfw.init()
        except Exception as exc:
            raise RuntimeError(_display_error(exc)) from exc
        if not initialized:
            code, description = glfw.get_error()
            raise RuntimeError(_display_error(f"({code}) {description}"))
        try:
            glfw.default_window_hints()
            glfw.window_hint(glfw.VISIBLE, glfw.TRUE)
            window = glfw.create_window(
                int(self.window_size[0]), int(self.window_size[1]),
                self.title, None, None)
            if not window:
                code, description = glfw.get_error()
                raise RuntimeError(_display_error(f"({code}) {description}"))
            self._window = window
            glfw.make_context_current(window)
            glfw.set_input_mode(window, glfw.CURSOR, glfw.CURSOR_DISABLED)
            if glfw.raw_mouse_motion_supported():
                glfw.set_input_mode(window, glfw.RAW_MOUSE_MOTION, glfw.TRUE)
            else:
                warnings.warn(
                    "GLFW raw mouse motion is unsupported; using virtual cursor "
                    "deltas", RuntimeWarning, stacklevel=2)
            glfw.set_key_callback(window, self._on_key)
            glfw.set_mouse_button_callback(window, self._on_mouse_button)
            glfw.set_cursor_pos_callback(window, self._on_cursor_pos)
            glfw.set_window_close_callback(window, self._on_window_close)
            glfw.set_window_focus_callback(window, self._on_focus)
        except Exception as exc:
            if self._window is not None:
                glfw.destroy_window(self._window)
                self._window = None
            glfw.terminate()
            if isinstance(exc, RuntimeError):
                raise
            raise RuntimeError(_display_error(exc)) from exc

    def _on_key(self, window: Any, key: int, scancode: int, action: int, mods: int) -> None:
        name = self._key_names.get(key)
        if name is None:
            return
        if action == self._glfw.PRESS:
            self._held_keys.add(name)
            self._pressed_keys.add(name)
            if self.bindings.action_for_key(name) == "quit":
                self._quit_requested = True
        elif action == self._glfw.RELEASE:
            self._held_keys.discard(name)

    def _on_mouse_button(self, window: Any, button: int, action: int, mods: int) -> None:
        name = self._button_names.get(button)
        if name is None:
            return
        if action == self._glfw.PRESS:
            self._held_buttons.add(name)
        elif action == self._glfw.RELEASE:
            self._held_buttons.discard(name)

    def _on_cursor_pos(self, window: Any, xpos: float, ypos: float) -> None:
        if self._last_cursor is None:
            # Pointer lock starts at an arbitrary virtual position; the first
            # callback only anchors it so the spike is not reported as motion.
            self._last_cursor = (xpos, ypos)
            return
        self._pending_dx_px += xpos - self._last_cursor[0]
        self._pending_dy_px += ypos - self._last_cursor[1]
        self._last_cursor = (xpos, ypos)

    def _on_window_close(self, window: Any) -> None:
        self._quit_requested = True

    def _on_focus(self, window: Any, focused: bool) -> None:
        self._last_cursor = None
        self._pending_dx_px = 0.0
        self._pending_dy_px = 0.0
        if not focused:
            # A focus loss delivers no release events for keys still down; drop
            # them so the robot does not drive away while the operator is away.
            self._held_keys.clear()
            self._held_buttons.clear()


def _display_error(detail: object) -> str:
    display = os.environ.get("DISPLAY", "")
    return (
        "GLFW could not start the operator input window (is the 'glfw' package "
        f"installed and a display reachable? DISPLAY={display!r}): {detail}")
