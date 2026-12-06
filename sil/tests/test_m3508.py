from __future__ import annotations

import unittest

from plant.m3508 import M3508, M3508Params


class M3508ModelTest(unittest.TestCase):
    def _run(self, motor: M3508, command: int, steps: int, dt: float = 0.001) -> None:
        motor.set_command(command)
        for _ in range(steps):
            motor.step(dt)

    def test_positive_command_spins_positive(self) -> None:
        motor = M3508()
        self._run(motor, 8000, 500)
        self.assertGreater(motor.state.omega_rad_s, 0.0)
        self.assertGreater(motor.angle_counts, 0)

    def test_zero_command_stops_the_motor(self) -> None:
        motor = M3508(M3508Params(coulomb_nm=0.1))
        self._run(motor, 4000, 500)
        self.assertGreater(motor.state.omega_rad_s, 0.0)
        self._run(motor, 0, 2000)
        self.assertEqual(motor.state.omega_rad_s, 0.0)

    def test_speed_is_limited(self) -> None:
        params = M3508Params(max_speed_rad_s=10.0)
        motor = M3508(params)
        self._run(motor, 16383, 2000)
        self.assertLessEqual(motor.state.omega_rad_s, params.max_speed_rad_s)

    def test_same_command_and_dt_is_deterministic(self) -> None:
        first = M3508()
        second = M3508()
        self._run(first, 5000, 250)
        self._run(second, 5000, 250)
        self.assertEqual(first.state, second.state)

    def test_feedback_angle_stays_in_encoder_range(self) -> None:
        motor = M3508()
        self._run(motor, 16383, 3000)
        self.assertGreaterEqual(motor.angle_counts, 0)
        self.assertLess(motor.angle_counts, motor.params.counts_per_rev)


if __name__ == "__main__":
    unittest.main()
