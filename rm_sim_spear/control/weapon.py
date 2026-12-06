"""Trigger bookkeeping: one button, a fire rate, at-most-once shot ids.

No projectile simulation here on purpose.  The ideal backend only needs to know
*when* a projectile left and *where it went*; whether the thing that consumes
that event is a MuJoCo body, a UE sweep, or a referee system is a backend
decision (``docs/projectile.md``).
"""

from __future__ import annotations

from .intent import ShotEvent
from .profile import WeaponProfile


class WeaponController:
    """Turns a held trigger into shots at ``fire_rate_hz``.

    The first sample that sees the trigger down fires immediately; continuing to
    hold does not depend on further edges.  ``now_s`` is simulation time, so a
    run that steps faster than real time does not change the cadence.
    """

    def __init__(self, profile: WeaponProfile):
        if profile.fire_rate_hz <= 0.0:
            raise ValueError("fire_rate_hz must be positive")
        self.profile = profile
        self._next_shot_s = 0.0
        self._shot_id = 0
        self._last_shot_s: float | None = None

    @property
    def shots_fired(self) -> int:
        return self._shot_id

    @property
    def interval_s(self) -> float:
        return 1.0 / self.profile.fire_rate_hz

    def update(
        self,
        *,
        now_s: float,
        trigger: bool,
        muzzle_position_m: tuple[float, float, float],
        direction: tuple[float, float, float],
    ) -> tuple[ShotEvent, ...]:
        if not trigger:
            # Releasing the trigger does not refill the magazine, but it does let
            # the next press fire as soon as the rate allows it.
            return ()
        if now_s + 1e-9 < self._next_shot_s:
            return ()
        self._shot_id += 1
        self._last_shot_s = now_s
        self._next_shot_s = max(self._next_shot_s, now_s) + self.interval_s
        return (ShotEvent(
            shot_id=self._shot_id,
            time_s=float(now_s),
            muzzle_position_m=tuple(float(v) for v in muzzle_position_m),
            direction=tuple(float(v) for v in direction),
        ),)
