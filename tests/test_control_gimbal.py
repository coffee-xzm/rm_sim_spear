"""Offline tests for the gimbal abstraction (no MuJoCo, no display)."""

from __future__ import annotations

import math
import unittest
from pathlib import Path

import numpy as np

from rm_sim_spear.control.gimbal import (
    GimbalController,
    GimbalRig,
    rotation_about,
    rotation_x,
    rotation_z,
    wrap_to_pi,
)
from rm_sim_spear.control.intent import GimbalCommand, GimbalMode, RawInput
from rm_sim_spear.control.profile import GimbalProfile

STOW_UP = 1.6413504014665723  # measured 94.042 deg; see profile.GimbalProfile


def _almost(test: unittest.TestCase, left, right, places: int = 6) -> None:
    for a, b in zip(left, right):
        test.assertAlmostEqual(float(a), float(b), places=places)


def _rig(**overrides) -> GimbalRig:
    values = dict(
        stow_joint="link_5_joint",
        yaw_joint="gimbal_yaw_joint",
        pitch_joint="link_7_joint",
        stow_flat_rad=0.0,
        stow_upright_rad=STOW_UP,
        aim_axis_neutral=(0.0, 1.0, 0.0),
    )
    values.update(overrides)
    return GimbalRig(**values)


class RotationHelperTest(unittest.TestCase):
    def test_rotation_about_axis_matches_axis_rotation(self) -> None:
        _almost(self, rotation_about((0.0, 0.0, 1.0), 0.5).reshape(9),
                rotation_z(0.5).reshape(9))
        _almost(self, rotation_about((1.0, 0.0, 0.0), 0.5).reshape(9),
                rotation_x(0.5).reshape(9))

    def test_wrap_to_pi(self) -> None:
        self.assertAlmostEqual(wrap_to_pi(0.5), 0.5)
        self.assertAlmostEqual(wrap_to_pi(3.0 * math.pi), math.pi)
        self.assertAlmostEqual(wrap_to_pi(-3.0 * math.pi), math.pi)
        self.assertAlmostEqual(wrap_to_pi(2.0 * math.pi + 0.25), 0.25)


class JointTargetTest(unittest.TestCase):
    def test_upright_zero_aim_maps_to_the_three_joint_angles(self) -> None:
        targets = _rig().joint_targets(
            GimbalCommand(yaw=0.0, pitch=0.0, stow_rad=STOW_UP), 0.0)
        self.assertAlmostEqual(targets["link_5_joint"], STOW_UP, places=9)
        self.assertAlmostEqual(targets["gimbal_yaw_joint"], 0.0, places=9)
        # The launcher pitch cancels the primary pitch, so the barrel keeps its
        # assembled direction.
        self.assertAlmostEqual(targets["link_7_joint"], -STOW_UP, places=9)

    def test_yaw_joint_is_chassis_heading_minus_world_heading(self) -> None:
        # The joint turns by a standard CCW angle; the operator heading is the
        # opposite sense, hence ``q6 = heading - yaw``.
        targets = _rig().joint_targets(
            GimbalCommand(yaw=math.radians(90.0), stow_rad=STOW_UP),
            math.radians(30.0))
        self.assertAlmostEqual(targets["gimbal_yaw_joint"],
                               math.radians(-60.0), places=9)

    def test_yaw_joint_wraps(self) -> None:
        targets = _rig().joint_targets(
            GimbalCommand(yaw=math.radians(170.0), stow_rad=STOW_UP),
            math.radians(-170.0))
        self.assertAlmostEqual(targets["gimbal_yaw_joint"],
                               math.radians(20.0), places=9)

    def test_elevation_offset_adds_to_the_launcher_pitch(self) -> None:
        targets = _rig().joint_targets(
            GimbalCommand(yaw=0.0, pitch=math.radians(20.0), stow_rad=STOW_UP),
            0.0)
        self.assertAlmostEqual(targets["link_7_joint"],
                               -STOW_UP + math.radians(20.0), places=9)

    def test_flat_mode_uses_the_zero_angles(self) -> None:
        targets = _rig().joint_targets(
            GimbalCommand(yaw=math.radians(90.0), pitch=math.radians(20.0),
                          stow_rad=0.0), 0.0)
        self.assertEqual(targets, {"link_5_joint": 0.0, "gimbal_yaw_joint": 0.0,
                                   "link_7_joint": 0.0})

    def test_aim_is_unwound_halfway_through_the_stow(self) -> None:
        targets = _rig().joint_targets(
            GimbalCommand(yaw=math.radians(90.0), pitch=math.radians(20.0),
                          stow_rad=0.5 * STOW_UP), 0.0)
        self.assertAlmostEqual(math.degrees(targets["gimbal_yaw_joint"]),
                               -45.0, places=6)
        self.assertAlmostEqual(targets["link_7_joint"],
                               -0.5 * STOW_UP + math.radians(10.0), places=9)


class AimDirectionTest(unittest.TestCase):
    def test_neutral_aim_is_plus_y(self) -> None:
        _almost(self, _rig().aim_direction(0.0, 0.0), (0.0, 1.0, 0.0))

    def test_heading_convention_plus_ninety_points_plus_x(self) -> None:
        _almost(self, _rig().aim_direction(math.pi / 2, 0.0), (1.0, 0.0, 0.0))
        _almost(self, _rig().aim_direction(-math.pi / 2, 0.0), (-1.0, 0.0, 0.0))

    def test_positive_elevation_raises_the_aim(self) -> None:
        _, _, z = _rig().aim_direction(0.0, math.radians(30.0))
        self.assertAlmostEqual(z, 0.5, places=9)

    def test_neutral_axis_keeps_the_mount_tilt(self) -> None:
        rig = _rig(aim_axis_neutral=(0.0, 0.9992, -0.0395))
        _, _, z = rig.aim_direction(0.0, 0.0)
        self.assertAlmostEqual(z, -0.0395, places=4)


class GimbalControllerTest(unittest.TestCase):
    def test_mouse_right_turns_right(self) -> None:
        controller = GimbalController(GimbalProfile(mouse_yaw_deg_per_px=1.0))
        command = controller.update(RawInput(dt_s=0.01, mouse_dx_px=10.0))
        self.assertAlmostEqual(math.degrees(command.yaw), 10.0, places=6)

    def test_mouse_up_elevates(self) -> None:
        controller = GimbalController(GimbalProfile(mouse_pitch_deg_per_px=1.0))
        command = controller.update(RawInput(dt_s=0.01, mouse_dy_px=-10.0))
        self.assertGreater(command.pitch, 0.0)

    def test_pitch_is_clamped(self) -> None:
        profile = GimbalProfile(mouse_pitch_deg_per_px=1.0,
                                pitch_min_rad=-0.1, pitch_max_rad=0.2)
        controller = GimbalController(profile)
        command = controller.update(RawInput(dt_s=0.01, mouse_dy_px=-100.0))
        self.assertAlmostEqual(command.pitch, 0.2, places=9)
        command = controller.update(RawInput(dt_s=0.01, mouse_dy_px=100.0))
        self.assertAlmostEqual(command.pitch, -0.1, places=9)

    def test_q_toggles_and_animates_the_stow_angle(self) -> None:
        profile = GimbalProfile(mode_switch_seconds=1.0,
                                stow_flat_rad=0.0, stow_upright_rad=STOW_UP)
        controller = GimbalController(profile)
        command = controller.update(RawInput(dt_s=0.01, toggle_mode=True))
        self.assertIs(command.mode, GimbalMode.FLAT)
        # The switch starts on the toggle sample; nothing is teleported.
        self.assertAlmostEqual(command.stow_rad, STOW_UP, places=9)
        command = controller.update(RawInput(dt_s=0.25))
        self.assertAlmostEqual(command.stow_rad, 0.75 * STOW_UP, places=9)
        command = controller.update(RawInput(dt_s=1.0))
        self.assertAlmostEqual(command.stow_rad, 0.0, places=9)
        controller.update(RawInput(dt_s=0.01, toggle_mode=True))
        command = controller.update(RawInput(dt_s=1.0))
        self.assertAlmostEqual(command.stow_rad, STOW_UP, places=9)

    def test_mouse_is_ignored_while_flat_but_aim_is_remembered(self) -> None:
        controller = GimbalController(GimbalProfile(mode_switch_seconds=0.0))
        controller.update(RawInput(dt_s=0.01, mouse_dx_px=20.0))
        remembered = controller.yaw_rad
        controller.update(RawInput(dt_s=0.01, toggle_mode=True))
        command = controller.update(RawInput(dt_s=0.01, mouse_dx_px=100.0))
        self.assertAlmostEqual(command.yaw, remembered, places=9)
        controller.update(RawInput(dt_s=0.01, toggle_mode=True))
        command = controller.update(RawInput(dt_s=0.01))
        self.assertAlmostEqual(command.yaw, remembered, places=9)

    def test_auto_aim_slew_is_rate_limited(self) -> None:
        controller = GimbalController(GimbalProfile(max_slew_rate_rps=1.0))
        controller.update(RawInput(dt_s=0.1), aim_target=(math.pi / 2, 0.0))
        self.assertAlmostEqual(controller.yaw_rad, 0.1, places=9)


try:  # pragma: no cover - import guard for the model-backed tests
    import mujoco as _mujoco
except Exception:  # noqa: BLE001 - any import failure means "skip"
    _mujoco = None

_MODEL = (Path(__file__).resolve().parents[1]
          / "generated/urdf/总装/mujoco.urdf")


@unittest.skipUnless(_mujoco is not None, "mujoco is not installed")
@unittest.skipUnless(_MODEL.is_file(), f"generated model missing: {_MODEL}")
class FromModelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from rm_sim_spear.mujoco_driver import GimbalMechanism, PhysicsOptions

        wheel_joints = ("link_1_joint", "link_2_joint",
                        "link_3_joint", "link_4_joint")
        cls.model = PhysicsOptions(
            free_base=True,
            driven_joints=wheel_joints,
            floor=True,
            simple_collision=True,
            joint_damping=2.0,
            joint_armature=0.05,
            timestep=0.001,
            gimbal=GimbalMechanism(),
        ).build_spec(_MODEL).compile()
        cls.profile = GimbalProfile()

    def test_reads_the_measured_neutral_aim(self) -> None:
        rig = GimbalRig.from_model(self.model, self.profile)
        self.assertAlmostEqual(rig.aim_axis_neutral[1], 0.9992, places=3)
        self.assertAlmostEqual(rig.aim_axis_neutral[2], -0.0395, places=3)

    def test_rejects_a_model_without_the_recovered_yaw_joint(self) -> None:
        from rm_sim_spear.mujoco_driver import PhysicsOptions

        plain = PhysicsOptions(free_base=True, floor=True).build_spec(_MODEL).compile()
        with self.assertRaises(ValueError):
            GimbalRig.from_model(plain, self.profile)

    def test_rejects_an_upright_angle_that_does_not_verticalise_the_yaw_axis(self) -> None:
        profile = GimbalProfile(stow_upright_rad=math.radians(60.0))
        with self.assertRaises(ValueError) as caught:
            GimbalRig.from_model(self.model, profile)
        self.assertIn("yaw axis", str(caught.exception))

    def test_upright_joint_targets_make_the_yaw_axis_vertical(self) -> None:
        rig = GimbalRig.from_model(self.model, self.profile)
        targets = rig.joint_targets(
            GimbalCommand(yaw=0.0, pitch=0.0, stow_rad=rig.stow_upright_rad), 0.0)
        data = _mujoco.MjData(self.model)
        for name, angle in targets.items():
            data.qpos[int(self.model.jnt_qposadr[self.model.joint(name).id])] = angle
        _mujoco.mj_forward(self.model, data)
        axis = np.asarray(data.xmat[self.model.body("link_6").id]).reshape(3, 3)[:, 2]
        self.assertAlmostEqual(float(axis[2]), 1.0, places=3)


if __name__ == "__main__":
    unittest.main()
