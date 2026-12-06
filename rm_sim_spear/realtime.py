"""Wall-clock pacing for the fixed-step MuJoCo loop, at 1:1 real time.

[D2](../docs/decisions.md) makes MuJoCo's simulation time the only simulation
clock and forbids the system clock from *being* simulation time.  Nothing here
breaks that rule: wall time is read only to decide **how many** ``mj_step`` calls
the wall clock owes, and the commit's ``sim_time_ns`` still comes from
``mj_data.time``.  A real-time run therefore stays as replayable and as
order-independent as a lockstep one -- the wall clock chooses the *batch size*,
never the state.

The deadline is absolute, measured from :meth:`RealtimePacer.restart`.  That is
what makes the loop drift-free: a step's worth of time left over at the end of
one call is still owed on the next one, because the target keeps growing with the
wall clock.  Rounding to whole steps *per call* instead -- "70 ms elapsed, 1 ms
steps, take 70" -- is equivalent, but "11 ms elapsed, 5 ms steps, take 2" is not:
that runs the simulation at 0.91x until something re-anchors it.
"""

from collections.abc import Callable
import time
from typing import Protocol, Sequence


class Steppable(Protocol):
    """The slice of :class:`~rm_sim_spear.mujoco_driver.MujocoDriver` used here."""

    data: object

    def step(self, control: Sequence[float] = ()) -> None: ...


class RealtimePacer:
    """The sim time the wall clock owes now.

    ``target_sim_time_s()`` is a *deadline*, not a state: nothing writes it into
    the simulation.  The caller keeps taking steps until the next one would
    overshoot it.
    """

    def __init__(
        self,
        step_period_s: float,
        *,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        if not step_period_s > 0.0:
            raise ValueError("step_period_s must be positive")
        self.step_period_s = float(step_period_s)
        self._clock = clock
        self._origin = 0.0
        self.restart()

    def restart(self) -> None:
        """Anchor sim time 0 to this instant."""
        self._origin = self._clock()

    def elapsed_s(self) -> float:
        return self._clock() - self._origin

    def target_sim_time_s(self) -> float:
        return self.elapsed_s()

    def behind_s(self, sim_time_s: float) -> float:
        """How far the simulation is behind that deadline (negative = ahead)."""
        return self.target_sim_time_s() - sim_time_s


def advance_to_wall_clock(
    physics: Steppable,
    pacer: RealtimePacer,
    control: Sequence[float] = (),
) -> int:
    """Step ``physics`` until the next step would run ahead of the wall clock.

    Returns the number of :meth:`step` calls made.  Each call advances the
    simulation by ``steps_per_frame * timestep``; that product is the pacer's
    ``step_period_s``, so one call is never split.

    The guard is ``time + period <= target``, i.e. the state after the step is
    compared with the deadline rather than the state before it.  ``<`` would let
    the simulation lead the wall clock by up to one step, which is the one
    direction a real-time run must never go.
    """
    target_s = pacer.target_sim_time_s()
    period_s = pacer.step_period_s
    steps = 0
    while physics.data.time + period_s <= target_s:
        physics.step(control)
        steps += 1
    return steps
