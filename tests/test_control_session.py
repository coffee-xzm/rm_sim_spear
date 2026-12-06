"""Offline tests for the control tick (session + weapon + auto-aim).

The chassis is a fake: these tests are about the operator semantics, not about
mecanum signs (which live in ``tests/test_control_chassis.py``).
"""

from __future__ import annotations

import math
import unittest

from rm_sim_spear.control.autoaim import AutoAim, static_target
from rm_sim_spear.control.gimbal import GimbalRig
from rm_sim_spear.control.intent import GimbalMode, RawInput, RobotState
from rm_sim_spear.control.profile import RobotProfile
from rm_sim_spear.control.session import TeleopSession
from rm_sim_spear.control.weapon import WeaponController


class FakeChassis:
    """Records the body twist and echoes it back as three wheel speeds."""

    def __init__(self) -> None:
        self.calls: list[tuple[float, float, float]] = []

    def wheel_speeds(self, vx: float, vy: float, wz: float) -> dict[str, float]:
        self.calls.append((vx, vy, wz))
        return {"left": vx, "right": vy, "spin": wz}


def make_session(**profile_changes) -> tuple[TeleopSession, FakeChassis]:
    profile = RobotProfile(**profile_changes)
    rig = GimbalRig(
        stow_joint="link_5_joint",
        yaw_joint="gimbal_yaw_joint",
        pitch_joint="link_7_joint",
        stow_flat_rad=0.0,
        stow_upright_rad=1.6413504014665723,
        aim_axis_neutral=(0.0, 1.0, 0.0),
    )
    chassis = FakeChassis()
    return TeleopSession(profile, rig, chassis), chassis


class ChassisIntentTest(unittest.TestCase):
    def test_w_moves_along_the_camera_heading(self) -> None:
        session, chassis = make_session()
        session.profile = RobotProfile(
            chassis=type(session.profile.chassis)(response_seconds=0.0))
        output = session.update(RawInput(dt_s=0.01, forward=1.0),
                                RobotState(chassis_yaw_rad=0.0))
        self.assertAlmostEqual(output.intent.chassis_vy, 3.0, places=6)
        self.assertAlmostEqual(output.intent.chassis_vx, 0.0, places=6)
        self.assertEqual(chassis.calls[-1][:2], (0.0, 3.0))

    def test_aiming_right_then_w_strafes_in_the_chassis_frame(self) -> None:
        session, _ = make_session()
        session.profile = RobotProfile(
            chassis=type(session.profile.chassis)(response_seconds=0.0))
        # 500 px at 0.18 deg/px = 90 degrees: the camera now looks at +X.
        session.update(RawInput(dt_s=0.01, mouse_dx_px=500.0),
                       RobotState(chassis_yaw_rad=0.0))
        output = session.update(RawInput(dt_s=0.01, forward=1.0),
                                RobotState(chassis_yaw_rad=0.0))
        self.assertAlmostEqual(output.intent.chassis_vx, 3.0, places=5)
        self.assertAlmostEqual(output.intent.chassis_vy, 0.0, places=5)

    def test_chassis_heading_unspins_the_operator_frame(self) -> None:
        """``W`` is world-forward even when the chassis is rotated under it."""
        session, _ = make_session()
        session.profile = RobotProfile(
            chassis=type(session.profile.chassis)(response_seconds=0.0))
        # Chassis heading +90: chassis +Y points at world +X, so world forward
        # (the camera at world yaw 0) is chassis -X.
        output = session.update(RawInput(dt_s=0.01, forward=1.0),
                                RobotState(chassis_yaw_rad=math.pi / 2))
        self.assertAlmostEqual(output.intent.chassis_vx, -3.0, places=5)
        self.assertAlmostEqual(output.intent.chassis_vy, 0.0, places=5)

    def test_c_toggles_a_body_spin(self) -> None:
        session, chassis = make_session()
        state = RobotState()
        output = session.update(RawInput(dt_s=0.01, toggle_spin=True), state)
        self.assertTrue(output.intent.spin)
        # Smoothing means the first sample ramps up; the target is the profile
        # spin rate and it is reached within the response window.
        for _ in range(200):
            output = session.update(RawInput(dt_s=0.01), state)
        self.assertAlmostEqual(output.intent.chassis_wz, 3.5, places=3)
        output = session.update(RawInput(dt_s=0.01, toggle_spin=True), state)
        self.assertFalse(output.intent.spin)
        for _ in range(200):
            output = session.update(RawInput(dt_s=0.01), state)
        self.assertAlmostEqual(output.intent.chassis_wz, 0.0, places=3)
        self.assertTrue(chassis.calls)


class GimbalIntentTest(unittest.TestCase):
    def test_mouse_aim_turns_the_world_heading(self) -> None:
        session, _ = make_session()
        output = session.update(RawInput(dt_s=0.01, mouse_dx_px=500.0),
                                RobotState())
        self.assertAlmostEqual(math.degrees(output.gimbal.yaw), 90.0, places=4)

    def test_q_switches_to_flat_and_back(self) -> None:
        session, _ = make_session()
        output = session.update(RawInput(dt_s=0.01, toggle_mode=True), RobotState())
        self.assertIs(output.gimbal.mode, GimbalMode.FLAT)
        for _ in range(100):
            output = session.update(RawInput(dt_s=0.01), RobotState())
        self.assertAlmostEqual(output.gimbal.stow_rad, 0.0, places=9)
        output = session.update(RawInput(dt_s=0.01, toggle_mode=True), RobotState())
        for _ in range(100):
            output = session.update(RawInput(dt_s=0.01), RobotState())
        self.assertIs(output.gimbal.mode, GimbalMode.UPRIGHT)
        self.assertAlmostEqual(output.gimbal.stow_rad, 1.6413504014665723,
                               places=9)

    def test_spin_does_not_move_the_world_aim(self) -> None:
        """The gimbal counter-rotates: the camera stays where the operator put it."""
        session, _ = make_session()
        session.update(RawInput(dt_s=0.01, mouse_dx_px=100.0), RobotState())
        aim = session.gimbal.yaw_rad
        for index in range(50):
            output = session.update(
                RawInput(dt_s=0.01),
                RobotState(chassis_yaw_rad=index * 0.05))
        self.assertAlmostEqual(output.gimbal.yaw, aim, places=9)


class AutoAimTest(unittest.TestCase):
    def test_right_button_slews_onto_a_static_target(self) -> None:
        session, _ = make_session()
        session.target_provider = static_target((5.0, 0.0, 0.12))
        state = RobotState(gimbal_point_m=(0.0, 0.0, 0.0))
        output = None
        for _ in range(100):
            output = session.update(RawInput(dt_s=0.01, auto_aim=True), state)
        self.assertTrue(output.intent.auto_aim)
        self.assertAlmostEqual(math.degrees(output.gimbal.yaw), 90.0, places=2)
        # atan2(0.12, 5) is 1.37 degrees; the camera's mounting tilt is small.
        self.assertLess(abs(math.degrees(output.gimbal.pitch) - 1.37), 1.0)

    def test_right_button_without_a_target_keeps_the_aim(self) -> None:
        session, _ = make_session()
        session.update(RawInput(dt_s=0.01, mouse_dx_px=100.0), RobotState())
        aim = session.gimbal.yaw_rad
        output = session.update(RawInput(dt_s=0.01, auto_aim=True), RobotState())
        self.assertFalse(output.intent.auto_aim)
        self.assertAlmostEqual(output.gimbal.yaw, aim, places=9)

    def test_auto_aim_returns_world_heading_on_a_rotated_chassis(self) -> None:
        solver = AutoAim(RobotProfile().auto_aim)
        target = static_target((0.0, 5.0, 0.0))()
        # Chassis heading +90 deg (its +Y points at world +X); a target at world
        # +Y is therefore behind the chassis, at local -90 deg -> world -90+90=0.
        solution = solver.solve(
            pivot_world_m=(0.0, 0.0, 0.0), target=target,
            chassis_yaw_rad=math.pi / 2,
            aim_axis_neutral=(0.0, 1.0, 0.0))
        self.assertIsNotNone(solution)
        self.assertAlmostEqual(math.degrees(solution[0]), 0.0, places=6)

    def test_target_beyond_range_is_ignored(self) -> None:
        solver = AutoAim(RobotProfile().auto_aim)
        solution = solver.solve(pivot_world_m=(0.0, 0.0, 0.0),
                                target=static_target((40.0, 0.0, 0.0))())
        self.assertIsNone(solution)


class WeaponTest(unittest.TestCase):
    def test_hold_fires_at_the_profile_rate(self) -> None:
        weapon = WeaponController(RobotProfile().weapon)
        shots = []
        for index in range(101):
            shots.extend(weapon.update(
                now_s=index * 0.01, trigger=True,
                muzzle_position_m=(0.0, 0.0, 0.0), direction=(0.0, 1.0, 0.0)))
        # t = 0.00 .. 1.00 inclusive at 10 Hz: eleven shots, the first immediate.
        self.assertEqual(len(shots), 11)
        self.assertEqual([shot.shot_id for shot in shots], list(range(1, 12)))
        self.assertAlmostEqual(shots[1].time_s - shots[0].time_s, 0.1, places=6)

    def test_release_stops_firing_and_press_refires(self) -> None:
        weapon = WeaponController(RobotProfile().weapon)
        self.assertEqual(len(weapon.update(
            now_s=0.0, trigger=True, muzzle_position_m=(0, 0, 0),
            direction=(0, 1, 0))), 1)
        self.assertEqual(weapon.update(
            now_s=0.5, trigger=False, muzzle_position_m=(0, 0, 0),
            direction=(0, 1, 0)), ())
        self.assertEqual(len(weapon.update(
            now_s=0.5, trigger=True, muzzle_position_m=(0, 0, 0),
            direction=(0, 1, 0))), 1)

    def test_shot_direction_comes_from_the_camera_axis(self) -> None:
        session, _ = make_session()
        session.update(RawInput(dt_s=0.01, mouse_dx_px=500.0), RobotState())
        output = session.update(RawInput(dt_s=0.01, fire=True), RobotState())
        self.assertEqual(len(output.shots), 1)
        direction = output.shots[0].direction
        self.assertAlmostEqual(direction[0], 1.0, places=6)
        self.assertAlmostEqual(direction[1], 0.0, places=6)


if __name__ == "__main__":
    unittest.main()
