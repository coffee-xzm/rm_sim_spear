"""Model-backed tests for the ideal joint-space gimbal backend.

These need MuJoCo and the generated model, so they skip on the system Python.
They are the regression that pins the *mechanism* interpretation: the recovered
yaw joint on ``link_6``, the upright stow angle, and the fact that the two pitch
joints cancel (the barrel keeps its assembled direction while the turret rises).
"""

from __future__ import annotations

import math
import unittest
from pathlib import Path

import numpy as np

try:  # pragma: no cover - import guard
    import mujoco
except Exception:  # noqa: BLE001 - any import failure means "skip"
    mujoco = None

from rm_sim_spear.control.backend import IdealJointBackend
from rm_sim_spear.control.gimbal import GimbalRig
from rm_sim_spear.control.intent import ControlOutput, GimbalCommand, RobotIntent
from rm_sim_spear.control.profile import RobotProfile

_MODEL = (Path(__file__).resolve().parents[1]
          / "generated/urdf/总装/mujoco.urdf")
_WHEELS = ("link_1_joint", "link_2_joint", "link_3_joint", "link_4_joint")


@unittest.skipUnless(mujoco is not None, "mujoco is not installed")
@unittest.skipUnless(_MODEL.is_file(), f"generated model missing: {_MODEL}")
class IdealJointBackendTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from rm_sim_spear.mujoco_driver import GimbalMechanism, MujocoDriver, PhysicsOptions

        cls.options = PhysicsOptions(
            free_base=True,
            driven_joints=_WHEELS,
            floor=True,
            joint_damping=2.0,
            joint_armature=0.05,
            timestep=0.001,
            gimbal=GimbalMechanism(),
        )
        cls.profile = RobotProfile()
        cls.model = cls.options.build_spec(_MODEL).compile()
        cls.rig = GimbalRig.from_model(cls.model, cls.profile.gimbal)
        cls.driver = MujocoDriver(cls.model, 1)
        cls.backend = IdealJointBackend(cls.driver, cls.profile, cls.rig)

    def setUp(self) -> None:
        self.driver.reset()
        self.backend.last_output = None
        self.backend.initial_state()
        self._free_qpos = int(self.model.jnt_qposadr[
            self.model.joint("free_base").id])

    # -- helpers ---------------------------------------------------------- #

    def _apply(self, *, yaw=0.0, pitch=0.0, stow=None, heading_deg=0.0):
        if stow is None:
            stow = self.profile.gimbal.stow_upright_rad
        if heading_deg:
            standard = math.radians(heading_deg)
            half = standard / 2.0
            self.driver.data.qpos[self._free_qpos + 3:self._free_qpos + 7] = [
                math.cos(half), 0.0, 0.0, math.sin(half)]
            mujoco.mj_forward(self.model, self.driver.data)
        output = ControlOutput(
            intent=RobotIntent(),
            gimbal=GimbalCommand(yaw=yaw, pitch=pitch, stow_rad=stow),
        )
        self.backend.apply(output)
        mujoco.mj_forward(self.model, self.driver.data)
        return output

    def _camera_axis(self) -> np.ndarray:
        rotation = np.asarray(
            self.driver.data.xmat[self.model.body("cam_link_8").id]).reshape(3, 3)
        return rotation @ np.array([0.0, 0.0, 1.0])

    def _joint_angle(self, name: str) -> float:
        return float(self.driver.data.qpos[
            int(self.model.jnt_qposadr[self.model.joint(name).id])])

    # -- tests ------------------------------------------------------------ #

    def test_the_recovered_model_has_the_yaw_joint_and_no_mocap(self) -> None:
        self.assertEqual(self.model.nmocap, 0)
        self.assertGreaterEqual(
            mujoco.mj_name2id(self.model, mujoco.mjtObj.mjOBJ_JOINT,
                              "gimbal_yaw_joint"), 0)

    def test_initial_state_puts_the_turret_upright(self) -> None:
        self.assertAlmostEqual(
            self._joint_angle("link_5_joint"),
            self.profile.gimbal.stow_upright_rad, places=9)
        self.assertAlmostEqual(
            self._joint_angle("link_7_joint"),
            -self.profile.gimbal.stow_upright_rad, places=9)
        axis = np.asarray(
            self.driver.data.xmat[self.model.body("link_6").id]).reshape(3, 3)[:, 2]
        self.assertAlmostEqual(float(axis[2]), 1.0, places=3)

    def test_upright_pose_raises_the_turret_above_the_chassis(self) -> None:
        camera_z = float(self.driver.data.xpos[self.model.body("cam_link_8").id][2])
        armor_z = float(self.driver.data.xpos[self.model.body("armor_link_1").id][2])
        self.assertGreater(camera_z, armor_z)
        self.assertGreater(camera_z, 0.15)

    def test_flat_and_upright_keep_the_same_assembled_aim(self) -> None:
        upright = self._apply(stow=self.profile.gimbal.stow_upright_rad)
        upright_axis = self._camera_axis()
        flat = self._apply(stow=0.0)
        flat_axis = self._camera_axis()
        np.testing.assert_allclose(upright_axis, flat_axis, atol=2e-3)
        np.testing.assert_allclose(
            upright_axis, np.asarray(self.rig.aim_direction(upright.gimbal.yaw, 0.0)),
            atol=2e-3)
        self.assertEqual(flat.gimbal.stow_rad, 0.0)

    def test_yaw_turns_the_camera_and_matches_the_physics(self) -> None:
        for yaw_deg in (0.0, 45.0, 90.0, -60.0):
            self._apply(yaw=math.radians(yaw_deg))
            expected = np.asarray(
                self.rig.aim_direction(math.radians(yaw_deg), 0.0))
            np.testing.assert_allclose(self._camera_axis(), expected, atol=3e-3)

    def test_positive_pitch_raises_the_camera(self) -> None:
        self._apply()
        low = self._camera_axis()
        self._apply(pitch=math.radians(20.0))
        high = self._camera_axis()
        self.assertGreater(float(high[2]), float(low[2]) + 0.3)
        expected = np.asarray(self.rig.aim_direction(0.0, math.radians(20.0)))
        np.testing.assert_allclose(high, expected, atol=3e-3)

    def test_chassis_heading_is_subtracted_from_the_yaw_joint(self) -> None:
        # A standard +45 deg chassis rotation is a heading of -45 deg, so a
        # world-zero aim needs the yaw joint at -45 deg.
        self._apply(heading_deg=45.0)
        self.assertAlmostEqual(math.degrees(self._joint_angle("gimbal_yaw_joint")),
                               -45.0, places=6)
        self.assertAlmostEqual(
            math.degrees(self.backend.read_state().chassis_yaw_rad), -45.0, places=6)
        expected = np.asarray(self.rig.aim_direction(0.0, 0.0))
        np.testing.assert_allclose(self._camera_axis(), expected, atol=3e-3)

    def test_stow_transition_keeps_the_barrel_aim_fixed(self) -> None:
        reference = None
        for stow in np.linspace(0.0, self.profile.gimbal.stow_upright_rad, 6):
            self._apply(stow=float(stow))
            axis = self._camera_axis()
            if reference is None:
                reference = axis
            else:
                np.testing.assert_allclose(axis, reference, atol=3e-3)

    def test_yaw_joint_range_is_wide_enough_for_a_full_turn(self) -> None:
        joint = self.model.joint("gimbal_yaw_joint")
        self.assertTrue(bool(joint.limited[0]))
        self.assertLessEqual(float(joint.range[0]), -math.pi + 1e-6)
        self.assertGreaterEqual(float(joint.range[1]), math.pi - 1e-6)


if __name__ == "__main__":
    unittest.main()
