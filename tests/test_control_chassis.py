"""Contract of the mecanum chassis, from pure kinematics to the simulated robot.

The first test class is pure numpy: it pins the 3-DOF inverse kinematics, the
round trip through the least-squares inverse, and the proportional clamp.  The
second one derives the wheel layout from the compiled ``总装`` model and then
drives that model, because the model is the ground truth for the sign convention
(``d = axle x +Z``): a flipped sign still produces plausible-looking wheel speeds,
and only the base's actual motion tells the two apart.

``mujoco`` is imported lazily so the offline suite still passes where the package
is absent; the model tests skip instead of erroring there.
"""

from __future__ import annotations

import functools
import math
from pathlib import Path
import unittest

import numpy as np

from rm_sim_spear.control.chassis import MecanumChassis, WheelSpec


def _import_mujoco():
    """Return the ``mujoco`` module, or ``None`` when this environment lacks it."""
    try:
        import mujoco
    except ImportError:
        return None
    return mujoco


mujoco = _import_mujoco()

MODEL = Path(__file__).resolve().parents[1] / "generated" / "urdf" / "总装" / "mujoco.urdf"
WHEELS = ("link_1_joint", "link_2_joint", "link_3_joint", "link_4_joint")

#: The CAD rim measured 60.1 mm; the cylinder is sized from the same vertices, so
#: the derived radius must land in this band rather than on a hand-copied number.
WHEEL_RADIUS_BAND_M = (0.059, 0.061)

#: Wheel body origins in the ``base_link`` frame, from the URDF joint origins.
EXPECTED_WHEEL_POSITIONS = {
    "link_1_joint": (-0.029, -0.098),
    "link_2_joint": (-0.029, -0.469),
    "link_3_joint": (0.335, -0.469),
    "link_4_joint": (0.335, -0.098),
}

_DRIVE_SECONDS = 0.4
_PHYSICS_TIMESTEP_S = 0.001
_FORWARD_SPEED_MPS = 0.5
#: Loosest useful band for "it moved the way the wheels were told to move": the
#: export's rear axles are ~44 degrees, so a little lateral drift is physical.
_FORWARD_DISPLACEMENT_MIN_M = 0.005
_FORWARD_SLIP_BUDGET = 0.5


def _symmetric_chassis(**kwargs) -> MecanumChassis:
    """Origin-centred textbook layout, matching the export's pinwheel pattern.

    The rolling directions are ``(+1, +1)/sqrt(2)`` front-left,
    ``(+1, -1)/sqrt(2)`` front-right, and the same pattern mirrored behind, which
    is what the export's joint axes produce.  Origin-centred positions make the
    overdetermined four-wheel least-squares exact, so the round-trip tests can
    assert equality rather than a tolerance.
    """
    diagonal = 1.0/math.sqrt(2.0)
    corners = (
        (0.3, 0.2, diagonal, diagonal),
        (0.3, -0.2, diagonal, -diagonal),
        (-0.3, 0.2, -diagonal, diagonal),
        (-0.3, -0.2, -diagonal, -diagonal),
    )
    wheels = tuple(
        WheelSpec(
            joint_name=f"wheel_{index}",
            position_xy_m=(x, y),
            # a x +Z = (a_y, -a_x, 0), so axle = (-d_y, d_x, 0).
            axle_axis_xyz=(-rolling_y, rolling_x, 0.0),
            rolling_direction_xy=(rolling_x, rolling_y),
            radius_m=0.06,
        )
        for index, (x, y, rolling_x, rolling_y) in enumerate(corners)
    )
    return MecanumChassis(wheels, **kwargs)


class MecanumKinematicsTest(unittest.TestCase):
    """The map between a body twist and four wheel joint speeds."""

    def test_zero_command_produces_zero_wheel_speeds(self):
        chassis = _symmetric_chassis()
        speeds = chassis.wheel_speeds(0.0, 0.0, 0.0)
        self.assertEqual(set(speeds), {wheel.joint_name for wheel in chassis.wheels})
        for joint_name, rate in speeds.items():
            with self.subTest(joint=joint_name):
                self.assertEqual(rate, 0.0)
        for recovered in chassis.body_twist(speeds):
            self.assertAlmostEqual(recovered, 0.0, places=12)

    def test_translation_and_rotation_round_trip_through_body_twist(self):
        chassis = _symmetric_chassis()
        twists = (
            (1.0, 0.0, 0.0),
            (0.0, 1.0, 0.0),
            (0.0, 0.0, 1.0),
            (0.4, -0.7, 0.0),
            (0.3, -1.2, 0.9),
            (-2.5, 0.3, -3.0),
        )
        for twist in twists:
            with self.subTest(twist=twist):
                recovered = chassis.body_twist(chassis.wheel_speeds(*twist))
                for got, want in zip(recovered, twist):
                    self.assertAlmostEqual(got, want, places=9)

    def test_wheel_speed_is_contact_velocity_projected_on_the_rolling_direction(self):
        # One wheel at (0.1, -0.2) rolling along +X: only the contact-point
        # velocity along +X spins it, and the radius divides it.
        wheel = WheelSpec("only", (0.1, -0.2), (0.0, 1.0, 0.0), (1.0, 0.0), 0.05)
        chassis = MecanumChassis([wheel])
        self.assertAlmostEqual(chassis.wheel_speeds(1.0, 0.0, 0.0)["only"], 1.0/0.05)
        # Yaw enters through v_c = (vx - wz*r_y, vy + wz*r_x); here that is
        # (0.2, 0.1), whose x component is 0.2 -> omega = 0.2/0.05.
        self.assertAlmostEqual(chassis.wheel_speeds(0.0, 0.0, 1.0)["only"], 0.2/0.05)

    def test_proportional_clamp_preserves_the_twist_direction(self):
        twist = (3.0, 1.5, 1.0)
        unclamped = _symmetric_chassis().wheel_speeds(*twist)
        clamped = _symmetric_chassis(max_wheel_speed_rad_s=2.0)
        limited = clamped.wheel_speeds(*twist)
        raw_peak = max(abs(rate) for rate in unclamped.values())
        self.assertGreater(raw_peak, 2.0)
        factor = 2.0/raw_peak
        self.assertAlmostEqual(max(abs(rate) for rate in limited.values()), 2.0, places=9)
        for joint_name, rate in limited.items():
            with self.subTest(joint=joint_name):
                self.assertAlmostEqual(rate, unclamped[joint_name]*factor, places=9)
        # Clamping the whole twist leaves the direction alone; clamping wheels
        # independently would bend it.
        for got, want in zip(clamped.body_twist(limited), twist):
            self.assertAlmostEqual(got, want*factor, places=9)

    def test_clamp_is_a_no_op_below_the_limit(self):
        twist = (0.2, -0.1, 0.3)
        self.assertEqual(
            _symmetric_chassis(max_wheel_speed_rad_s=1000.0).wheel_speeds(*twist),
            _symmetric_chassis().wheel_speeds(*twist))

    def test_body_twist_rejects_a_missing_wheel(self):
        chassis = _symmetric_chassis()
        speeds = chassis.wheel_speeds(0.5, 0.0, 0.0)
        del speeds["wheel_2"]
        with self.assertRaises(ValueError):
            chassis.body_twist(speeds)

    def test_uniform_radius_override_scales_the_wheel_speeds(self):
        twist = (0.5, -0.2, 0.4)
        nominal = _symmetric_chassis().wheel_speeds(*twist)
        halved_radius = _symmetric_chassis(wheel_radius_m=0.03).wheel_speeds(*twist)
        for joint_name, rate in nominal.items():
            with self.subTest(joint=joint_name):
                self.assertAlmostEqual(halved_radius[joint_name], 2.0*rate, places=9)

    def test_empty_or_negative_geometry_is_rejected(self):
        with self.assertRaises(ValueError):
            MecanumChassis([])
        with self.assertRaises(ValueError):
            _symmetric_chassis(wheel_radius_m=-0.01)


@functools.lru_cache(maxsize=1)
def _collision_model():
    """``总装`` with the world the URDF cannot express and generated wheel cylinders."""
    from rm_sim_spear.mujoco_driver import PhysicsOptions
    options = PhysicsOptions(
        free_base=True,
        driven_joints=WHEELS,
        floor=True,
        simple_collision=True,
        joint_damping=2.0,
        joint_armature=0.05,
        timestep=_PHYSICS_TIMESTEP_S,
    )
    return options.build_spec(MODEL).compile()


@functools.lru_cache(maxsize=1)
def _model_without_wheel_cylinders():
    """The same robot without ``simple_collision``, so it has no radius to read."""
    from rm_sim_spear.mujoco_driver import PhysicsOptions
    options = PhysicsOptions(
        free_base=True,
        driven_joints=WHEELS,
        floor=True,
        simple_collision=False,
        joint_damping=2.0,
        joint_armature=0.05,
        timestep=_PHYSICS_TIMESTEP_S,
    )
    return options.build_spec(MODEL).compile()


@unittest.skipUnless(mujoco is not None, "mujoco is not installed")
@unittest.skipUnless(MODEL.is_file(), f"generated model missing: {MODEL}")
class MecanumChassisModelTest(unittest.TestCase):
    """The compiled model is the ground truth for the derived wheel layout."""

    @classmethod
    def setUpClass(cls):
        cls.model = _collision_model()
        cls.chassis = MecanumChassis.from_model(cls.model, WHEELS)

    def test_from_model_derives_the_four_exported_wheels(self):
        self.assertEqual([wheel.joint_name for wheel in self.chassis.wheels], list(WHEELS))

    def test_wheel_centres_are_relative_to_the_root_body(self):
        for wheel in self.chassis.wheels:
            expected = EXPECTED_WHEEL_POSITIONS[wheel.joint_name]
            with self.subTest(joint=wheel.joint_name):
                self.assertAlmostEqual(wheel.position_xy_m[0], expected[0], delta=2e-3)
                self.assertAlmostEqual(wheel.position_xy_m[1], expected[1], delta=2e-3)

    def test_wheel_radius_is_the_rolling_surface(self):
        for wheel in self.chassis.wheels:
            with self.subTest(joint=wheel.joint_name):
                self.assertGreaterEqual(wheel.radius_m, WHEEL_RADIUS_BAND_M[0])
                self.assertLessEqual(wheel.radius_m, WHEEL_RADIUS_BAND_M[1])

    def test_axles_are_horizontal_and_rolling_follows_the_right_hand_rule(self):
        for wheel in self.chassis.wheels:
            axle = np.array(wheel.axle_axis_xyz, dtype=float)
            rolling = np.array(wheel.rolling_direction_xy, dtype=float)
            with self.subTest(joint=wheel.joint_name):
                self.assertAlmostEqual(float(np.linalg.norm(axle)), 1.0, places=6)
                self.assertAlmostEqual(float(axle[2]), 0.0, delta=1e-6)
                self.assertAlmostEqual(float(np.linalg.norm(rolling)), 1.0, places=9)
                # d = a x +Z for a horizontal axle, i.e. d = (a_y, -a_x).
                self.assertAlmostEqual(float(rolling[0]), float(axle[1]), places=6)
                self.assertAlmostEqual(float(rolling[1]), -float(axle[0]), places=6)

    def test_derived_layout_round_trips_real_twists(self):
        twists = (
            (0.8, 0.0, 0.0),
            (0.0, 0.8, 0.0),
            (0.0, 0.0, 1.0),
            (0.3, -0.5, 1.2),
        )
        for twist in twists:
            with self.subTest(twist=twist):
                recovered = self.chassis.body_twist(self.chassis.wheel_speeds(*twist))
                for got, want in zip(recovered, twist):
                    self.assertAlmostEqual(got, want, places=6)

    def test_radius_falls_back_to_the_parameter_and_is_required_otherwise(self):
        model = _model_without_wheel_cylinders()
        with self.assertRaises(ValueError):
            MecanumChassis.from_model(model, WHEELS)
        chassis = MecanumChassis.from_model(model, WHEELS, wheel_radius_m=0.0601)
        for wheel in chassis.wheels:
            with self.subTest(joint=wheel.joint_name):
                self.assertAlmostEqual(wheel.radius_m, 0.0601, places=12)

    def test_unknown_wheel_joint_is_rejected(self):
        with self.assertRaises(ValueError):
            MecanumChassis.from_model(self.model, ("not_a_joint",))

    def test_forward_command_moves_the_simulated_base_forward(self):
        """Ground truth for ``d = axle x +Z``: command +X and watch the base move.

        A sign flip in ``rolling_direction_xy`` (``+Z x axle`` instead of
        ``axle x +Z``) produces perfectly plausible wheel speeds, but the base
        then slides backwards, which is exactly what this test catches.  The
        tolerance is deliberately loose: this is a direction check on a contact
        simulation, not a velocity calibration.
        """
        data = mujoco.MjData(self.model)
        mujoco.mj_forward(self.model, data)
        for joint_name, rate in self.chassis.wheel_speeds(_FORWARD_SPEED_MPS, 0.0, 0.0).items():
            data.ctrl[self.model.actuator(f"drive_{joint_name}").id] = rate
        base_id = int(self.model.body("base_link").id)
        start = np.array(data.xpos[base_id], dtype=float)
        for _ in range(int(round(_DRIVE_SECONDS/_PHYSICS_TIMESTEP_S))):
            mujoco.mj_step(self.model, data)
        moved = np.array(data.xpos[base_id], dtype=float) - start
        self.assertTrue(np.all(np.isfinite(data.qpos)))
        self.assertGreater(moved[0], _FORWARD_DISPLACEMENT_MIN_M)
        self.assertLess(abs(moved[1]), _FORWARD_SLIP_BUDGET*abs(moved[0]))


if __name__ == "__main__":
    unittest.main()
