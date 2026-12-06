"""Name-to-action mapping and the key/mouse -> :class:`RawInput` reduction.

The operator layout is data (:class:`~.profile.KeyBindings`), and this module is
the only place that turns device names into :class:`~.intent.RawInput` fields.
Keeping it free of ``glfw`` is deliberate: the GLFW station and the offline tests
run the *same* mapper, so "W+W cancels S" and "Q toggles only on the press
sample" are tested without ever opening a window.

Device names are GLFW-style tokens rather than key codes: keyboard tokens are
the ``GLFW_KEY_*`` suffix (``"W"``, ``"ESCAPE"``, ``"SPACE"``) and mouse tokens
are ``"MOUSE_*"`` (``"MOUSE_LEFT"``, ``"MOUSE_RIGHT"``).  Any binding token that
starts with ``MOUSE_`` is treated as a button; everything else is a key.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from types import MappingProxyType

from .intent import RawInput
from .profile import KeyBindings

__all__ = ["Bindings"]

#: Actions the mapper knows about.  Toggles are edges, movement and triggers are
#: levels (see :class:`~.intent.RawInput` for why).
_KEYMAP_FIELDS = (
    "forward",
    "backward",
    "left",
    "right",
    "toggle_spin",
    "toggle_mode",
    "fire",
    "auto_aim",
    "quit",
)


def _canonical(token: str) -> str:
    """Normalise a device token so ``"w"`` and ``" W "`` both match ``"W"``."""
    return str(token).strip().upper()


class Bindings:
    """Resolve held keys, held buttons and edge events into :class:`RawInput`.

    ``resolve`` is a pure function of the arguments: the caller decides what is
    held and what went down since the previous poll.  That split is what makes
    the GLFW station testable -- its callbacks only maintain the sets, and the
    reduction is checked offline.
    """

    def __init__(self, keymap: KeyBindings | None = None) -> None:
        self._keymap = keymap if keymap is not None else KeyBindings()
        key_actions: dict[str, str] = {}
        button_actions: dict[str, str] = {}
        for action in _KEYMAP_FIELDS:
            token = _canonical(getattr(self._keymap, action))
            if not token:
                raise ValueError(f"KeyBindings.{action} must not be empty")
            target = button_actions if token.startswith("MOUSE_") else key_actions
            target[token] = action
        self._key_actions = MappingProxyType(key_actions)
        self._button_actions = MappingProxyType(button_actions)

    @property
    def keymap(self) -> KeyBindings:
        """The :class:`KeyBindings` this mapper was built from."""
        return self._keymap

    @property
    def key_actions(self) -> Mapping[str, str]:
        """Read-only ``{key name: action}`` map (canonical names)."""
        return self._key_actions

    @property
    def button_actions(self) -> Mapping[str, str]:
        """Read-only ``{mouse button name: action}`` map (canonical names)."""
        return self._button_actions

    def action_for_key(self, name: str) -> str | None:
        """Return the action bound to a keyboard token, or ``None``."""
        return self._key_actions.get(_canonical(name))

    def action_for_button(self, name: str) -> str | None:
        """Return the action bound to a mouse-button token, or ``None``."""
        return self._button_actions.get(_canonical(name))

    def resolve(
        self,
        dt_s: float = 0.0,
        *,
        held_keys: Iterable[str] = (),
        held_buttons: Iterable[str] = (),
        pressed_keys: Iterable[str] = (),
        mouse_dx_px: float = 0.0,
        mouse_dy_px: float = 0.0,
    ) -> RawInput:
        """Reduce one poll's worth of device state into a :class:`RawInput`.

        ``held_keys``/``held_buttons`` are levels, ``pressed_keys`` are keys that
        transitioned to down since the previous poll (edges), and the mouse
        deltas are already accumulated over that interval by the source.  The
        deltas stay in pixels; sensitivity belongs to the profile/session.

        ``W``/``S`` cancel, and diagonal movement is scaled to unit length so
        that holding two keys cannot move the chassis ``sqrt(2)`` faster than
        holding one.
        """
        held = {self._key_actions.get(_canonical(name)) for name in held_keys}
        held.update(self._button_actions.get(_canonical(name)) for name in held_buttons)
        held.discard(None)

        forward = (1.0 if "forward" in held else 0.0) - (
            1.0 if "backward" in held else 0.0)
        right = (1.0 if "right" in held else 0.0) - (
            1.0 if "left" in held else 0.0)
        length = math.hypot(forward, right)
        if length > 1.0:
            forward /= length
            right /= length

        edges = {self._key_actions.get(_canonical(name)) for name in pressed_keys}
        edges.discard(None)

        return RawInput(
            dt_s=max(float(dt_s), 0.0),
            forward=forward,
            right=right,
            mouse_dx_px=float(mouse_dx_px),
            mouse_dy_px=float(mouse_dy_px),
            fire="fire" in held,
            auto_aim="auto_aim" in held,
            toggle_spin="toggle_spin" in edges,
            toggle_mode="toggle_mode" in edges,
        )
