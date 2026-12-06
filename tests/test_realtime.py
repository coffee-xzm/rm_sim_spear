"""Offline tests for the real-time pacing rule.

Nothing here touches Unreal or MuJoCo: the wall clock is injected and the
"physics" is a counter, so the rule "one real second buys one simulated second"
is checked as arithmetic rather than by watching a window.

The assertions are one-sided by design.  ``data.time`` accumulates the same
floating-point error MuJoCo's integrator does, so the last step of an interval
can land a quantum short of the deadline; a 1 ms deficit is repaid by the next
call, because the deadline is absolute.  What must never happen is the other
direction (the simulation leading the wall clock) or an *accumulating* deficit.
"""

import unittest

from rm_sim_spear.realtime import RealtimePacer, advance_to_wall_clock


class _Clock:
    """A clock the test moves by hand, in seconds."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _Data:
    def __init__(self) -> None:
        self.time = 0.0


class _Physics:
    """A fixed-step integrator: each ``step()`` call advances ``data.time``."""

    def __init__(self, step_period_s: float = 0.001) -> None:
        self.data = _Data()
        self.step_period_s = step_period_s
        self.calls = 0

    def step(self, control=()) -> None:
        self.calls += 1
        self.data.time += self.step_period_s


class AdvanceToWallClockTest(unittest.TestCase):
    def make(self, step_period_s: float = 0.001):
        clock = _Clock()
        physics = _Physics(step_period_s)
        pacer = RealtimePacer(step_period_s, clock=clock)
        return clock, physics, pacer

    def assertTracksWallClock(self, physics, pacer) -> None:
        """The contract: never ahead of the deadline, never a quantum behind it."""
        target = pacer.target_sim_time_s()
        self.assertLessEqual(physics.data.time, target + 1e-12)
        self.assertGreaterEqual(physics.data.time, target - physics.step_period_s - 1e-9)

    def test_nothing_is_due_at_the_instant_the_clock_starts(self) -> None:
        clock, physics, pacer = self.make()
        self.assertEqual(advance_to_wall_clock(physics, pacer), 0)
        self.assertEqual(physics.data.time, 0.0)

    def test_one_real_second_is_one_simulated_second(self) -> None:
        clock, physics, pacer = self.make()
        clock.advance(1.0)
        steps = advance_to_wall_clock(physics, pacer)
        self.assertEqual(steps, physics.calls)
        self.assertIn(steps, (999, 1000))
        self.assertAlmostEqual(physics.data.time, 1.0, delta=0.001)
        self.assertTracksWallClock(physics, pacer)

    def test_the_deadline_does_not_lose_a_partial_step_between_calls(self) -> None:
        # The failure this pins: with a 5 ms quantum and an 11 ms frame, taking
        # floor(11 / 5) = 2 steps *per call* runs the simulation at 10/11 =
        # 0.91x forever -- after 100 frames that is 1.0 s against a wall clock of
        # 1.1 s.  An absolute deadline keeps the residual, so the deficit stays
        # under one quantum however long the run is.
        clock, physics, pacer = self.make(0.005)
        for _ in range(100):
            clock.advance(0.011)
            advance_to_wall_clock(physics, pacer)
            self.assertTracksWallClock(physics, pacer)
        self.assertAlmostEqual(physics.data.time, 1.1, delta=0.005)
        self.assertGreater(physics.data.time, 1.09)

    def test_the_simulation_never_leads_the_wall_clock(self) -> None:
        clock, physics, pacer = self.make(0.002)
        for elapsed in (0.001, 0.0035, 0.02, 0.0205, 0.5, 0.5001):
            clock.advance(elapsed)
            advance_to_wall_clock(physics, pacer)
            self.assertTracksWallClock(physics, pacer)

    def test_a_burst_of_wall_clock_is_paid_in_one_call(self) -> None:
        # This is the real shape of the loop: a 70 ms UE transaction is 70
        # missed milliseconds, and they are owed as mj_step calls in a single
        # catch-up.  69 and not 70 is the floating-point boundary described in
        # the module docstring -- and it is not a loss, because the next
        # iteration's deadline is 70 ms further out and pays the millisecond
        # back.  What matters is the shape (one burst), not the last step.
        clock, physics, pacer = self.make()
        clock.advance(0.070)
        steps = advance_to_wall_clock(physics, pacer)
        self.assertIn(steps, (69, 70))
        self.assertAlmostEqual(physics.data.time, 0.070, delta=0.001)
        self.assertTracksWallClock(physics, pacer)
        # Two consecutive frames owe 140 ms in total, so the boundary step is
        # repaid rather than lost.
        clock.advance(0.070)
        advance_to_wall_clock(physics, pacer)
        self.assertAlmostEqual(physics.data.time, 0.140, delta=0.001)


class RealtimePacerTest(unittest.TestCase):
    def test_a_non_positive_step_period_is_refused(self) -> None:
        for period in (0.0, -0.001):
            with self.assertRaisesRegex(ValueError, "step_period_s"):
                RealtimePacer(period, clock=_Clock())

    def test_behind_s_is_positive_when_the_simulation_owes_time(self) -> None:
        clock = _Clock()
        pacer = RealtimePacer(0.001, clock=clock)
        clock.advance(0.25)
        self.assertAlmostEqual(pacer.behind_s(0.1), 0.15, places=9)

    def test_behind_s_is_negative_when_the_simulation_is_ahead(self) -> None:
        clock = _Clock()
        pacer = RealtimePacer(0.001, clock=clock)
        clock.advance(0.1)
        self.assertAlmostEqual(pacer.behind_s(0.25), -0.15, places=9)

    def test_restart_re_anchors_sim_time_zero_to_the_call(self) -> None:
        clock = _Clock()
        pacer = RealtimePacer(0.001, clock=clock)
        clock.advance(9.0)
        self.assertAlmostEqual(pacer.elapsed_s(), 9.0, places=9)
        pacer.restart()
        self.assertAlmostEqual(pacer.elapsed_s(), 0.0, places=9)


if __name__ == "__main__":
    unittest.main()
