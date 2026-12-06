"""Mecanum chassis inverse kinematics, with the wheel layout derived from the model.

``intent.py`` says what the operator wants; this module turns the chassis part of
that wish (``vx``, ``vy``, ``wz`` in the chassis frame) into four wheel joint
speeds, and back.  The wheel layout -- where each wheel sits, which way its axle
points, how big it is -- is read out of the compiled MuJoCo model instead of
being written down here.  The SolidWorks export is the single source of truth for
that geometry, and its two rear joints come out at about 44 degrees rather than
the textbook 45, so a hand-written sign table would be subtly wrong.

Import cost matters: this module is part of the backend-neutral control package,
which the offline suite imports without MuJoCo.  Only
:meth:`MecanumChassis.from_model` needs ``mujoco``, and it imports it lazily.

The sign convention is the part that is easy to get backwards: a positive joint
velocity rotates the wheel about its axle ``a`` by the right-hand rule, so a
wheel rolling on the ground moves its centre along ``d = a x +Z``.  ``+Z x a``
would be the *opposite* direction and makes the simulated base slide away from
the commanded heading; the model test in ``tests/test_control_chassis.py`` drives
the compiled robot and is the ground truth for it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

import numpy as np

#: Root body of the exported assembly; wheel positions are expressed in its frame.
_ROOT_BODY_NAME = "base_link"

#: The name ``PhysicsOptions.simple_collision`` gives a wheel's stand-in cylinder.
_WHEEL_GEOM_PREFIX = "wheel_"

#: +Z of the chassis frame, used to turn an axle into a rolling direction.
_UP_AXIS = np.array([0.0, 0.0, 1.0])

__all__ = ["MecanumChassis", "WheelSpec"]


@dataclass(frozen=True)
class WheelSpec:
    """The geometry of one wheel, in the form the kinematics needs.

    ``axle_axis_xyz`` is the joint axis in the chassis frame (unit): positive
    joint velocity rotates the wheel about it by the right-hand rule, which moves
    the wheel centre along ``axle x +Z`` -- ``rolling_direction_xy``.  Keeping
    both vectors here (rather than only the rolling direction) lets the derived
    spec be checked against the model it came from.
    """

    joint_name: str
    position_xy_m: tuple[float, float]
    axle_axis_xyz: tuple[float, float, float]
    rolling_direction_xy: tuple[float, float]
    radius_m: float


class MecanumChassis:
    """Four-wheel mecanum chassis: body twist in, wheel joint speeds out.

    The inverse map is the ideal-pure-rolling contact constraint.  A wheel at
    ``r_i`` with rolling direction ``d_i`` sees, for a body twist
    ``(vx, vy, wz)``, a contact-point velocity ``v_c = (vx - wz*r_iy,
    vy + wz*r_ix)``; only its ``d_i`` component spins the wheel, so
    ``omega_i = (v_c . d_i)/radius_i``.  Four wheels over three degrees of
    freedom is redundant -- the layout is chosen so the least-squares inverse
    recovers the twist exactly for a symmetric chassis (see
    :meth:`body_twist`), which is what makes the round-trip tests meaningful.

    ``max_speed_mps`` and ``response_seconds`` are carried for the session layer,
    which scales operator input and smooths the twist before asking for wheel
    speeds; the kinematics itself has no notion of time.  The only limit applied
    here is the optional wheel-speed clamp, which scales the whole twist so a
    fast command is slowed down rather than distorted.
    """

    def __init__(
        self,
        wheels: Sequence[WheelSpec],
        *,
        max_speed_mps: float = 3.0,
        response_seconds: float = 0.08,
        max_wheel_speed_rad_s: float | None = None,
        wheel_radius_m: float | None = None,
    ):
        if not wheels:
            raise ValueError("MecanumChassis needs at least one wheel spec")
        self.wheels: tuple[WheelSpec, ...] = tuple(wheels)
        self.max_speed_mps = float(max_speed_mps)
        self.response_seconds = float(response_seconds)
        if max_wheel_speed_rad_s is not None and max_wheel_speed_rad_s <= 0.0:
            raise ValueError(
                f"max_wheel_speed_rad_s must be positive: {max_wheel_speed_rad_s!r}")
        self.max_wheel_speed_rad_s = (None if max_wheel_speed_rad_s is None
                                      else float(max_wheel_speed_rad_s))
        if wheel_radius_m is not None and wheel_radius_m <= 0.0:
            raise ValueError(f"wheel_radius_m must be positive: {wheel_radius_m!r}")
        #: Uniform override for hand-written specs; ``None`` uses each spec's radius.
        self.wheel_radius_m = None if wheel_radius_m is None else float(wheel_radius_m)

        self._radii = np.array([self._effective_radius(wheel) for wheel in self.wheels])
        # One row per wheel: the contact-point velocity along its rolling
        # direction for a body twist, i.e. ``d_i . (v + wz x r_i)``.  The third
        # entry is the z component of ``r_i x d_i``.
        self._contact_matrix = np.array([
            [
                wheel.rolling_direction_xy[0],
                wheel.rolling_direction_xy[1],
                wheel.position_xy_m[0]*wheel.rolling_direction_xy[1]
                - wheel.position_xy_m[1]*wheel.rolling_direction_xy[0],
            ]
            for wheel in self.wheels
        ], dtype=float)

    def _effective_radius(self, wheel: WheelSpec) -> float:
        radius = wheel.radius_m if self.wheel_radius_m is None else self.wheel_radius_m
        if radius <= 0.0:
            raise ValueError(
                f"wheel {wheel.joint_name!r} has a non-positive radius: {radius!r}")
        return float(radius)

    def wheel_speeds(self, vx_mps: float, vy_mps: float, wz_rps: float) -> dict[str, float]:
        """Joint speed of every wheel for a chassis-frame body twist.

        The result is ``{joint_name: rad/s}``, one entry per wheel, which is the
        form :class:`~.intent.ControlOutput` carries to a backend.  When
        ``max_wheel_speed_rad_s`` is set, a twist that would overspeed any wheel
        is scaled down as a whole; clamping wheels independently would change the
        direction the robot drives in.
        """
        rates = (self._contact_matrix @ np.array([vx_mps, vy_mps, wz_rps], dtype=float))
        rates = rates/self._radii
        if self.max_wheel_speed_rad_s is not None:
            peak = float(np.max(np.abs(rates)))
            if peak > self.max_wheel_speed_rad_s:
                rates = rates*(self.max_wheel_speed_rad_s/peak)
        return {wheel.joint_name: float(rate)
                for wheel, rate in zip(self.wheels, rates)}

    def body_twist(self, wheel_speeds: Mapping[str, float]) -> tuple[float, float, float]:
        """Least-squares inverse of :meth:`wheel_speeds`, for validation.

        Four wheels over three degrees of freedom means this is an overdetermined
        solve; for a symmetric layout it is exact, so a round trip
        ``body_twist(wheel_speeds(v))`` recovers ``v`` and a mismatch means the
        derived wheel geometry is inconsistent.  Extra keys are ignored, and a
        missing wheel is an error rather than a zero -- silently treating an
        uncommanded wheel as stopped would hide a wiring/order bug.
        """
        try:
            rates = np.array([wheel_speeds[wheel.joint_name]
                              for wheel in self.wheels], dtype=float)
        except KeyError as error:
            raise ValueError(
                f"missing wheel speed for joint {error.args[0]!r}") from None
        twist = np.linalg.lstsq(
            self._contact_matrix, rates*self._radii, rcond=None)[0]
        return (float(twist[0]), float(twist[1]), float(twist[2]))

    @classmethod
    def from_model(
        cls,
        model: Any,
        wheel_joints: Sequence[str],
        *,
        wheel_radius_m: float | None = None,
        **kwargs: Any,
    ) -> MecanumChassis:
        """Derive the wheel specs from a compiled ``mujoco.MjModel`` at ``qpos0``.

        ``position_xy_m`` is the wheel body origin relative to the root body,
        expressed in the root body's frame (the chassis frame), and the axle is
        the joint axis rotated into that same frame.  Doing this at ``qpos0`` is
        enough: rotating a wheel about its own axle leaves the axle direction and
        the body origin unchanged, and the base link is the frame everything else
        hangs off.

        The radius comes from the ``wheel_<joint>`` cylinder that
        ``PhysicsOptions.simple_collision`` adds -- it is sized from the CAD rim
        rather than from the bounding boxes, so it is the rolling surface.  A
        model built without that option has no such geom: then ``wheel_radius_m``
        is the fallback, and a model that offers neither radius is rejected with
        a message that says which lever to pull.
        """
        import mujoco

        try:
            root_id = int(model.body(_ROOT_BODY_NAME).id)
        except KeyError:
            raise ValueError(
                f"root body not found in model: {_ROOT_BODY_NAME!r}") from None

        data = mujoco.MjData(model)
        data.qpos[:] = model.qpos0
        mujoco.mj_forward(model, data)
        root_position = np.asarray(data.xpos[root_id], dtype=float)
        root_rotation = np.asarray(data.xmat[root_id], dtype=float).reshape(3, 3)

        wheels: list[WheelSpec] = []
        for joint_name in wheel_joints:
            try:
                joint = model.joint(joint_name)
            except KeyError:
                raise ValueError(
                    f"wheel joint not found in model: {joint_name!r}") from None
            body_id = int(joint.bodyid[0])
            body_rotation = np.asarray(data.xmat[body_id], dtype=float).reshape(3, 3)

            # Both static quantities live in the wheel body's frame; the root
            # frame is the chassis frame this class works in.
            axle = root_rotation.T @ (body_rotation @ np.asarray(joint.axis, dtype=float))
            axle_norm = float(np.linalg.norm(axle))
            if axle_norm < 1e-9:
                raise ValueError(f"wheel joint has a zero axis: {joint_name!r}")
            axle = axle/axle_norm
            rolling = np.cross(axle, _UP_AXIS)
            rolling_norm = float(np.linalg.norm(rolling))
            if rolling_norm < 1e-9:
                raise ValueError(
                    f"wheel joint axis is vertical and cannot roll: {joint_name!r}")
            position = root_rotation.T @ (
                np.asarray(data.xpos[body_id], dtype=float) - root_position)

            radius = cls._wheel_geom_radius(model, joint_name)
            if radius is None:
                if wheel_radius_m is None:
                    raise ValueError(
                        f"model has no {_WHEEL_GEOM_PREFIX}{joint_name!r} cylinder and no "
                        f"wheel_radius_m was given; build it with "
                        "PhysicsOptions(simple_collision=True) or pass wheel_radius_m")
                radius = float(wheel_radius_m)

            wheels.append(WheelSpec(
                joint_name=joint_name,
                position_xy_m=(float(position[0]), float(position[1])),
                axle_axis_xyz=(float(axle[0]), float(axle[1]), float(axle[2])),
                rolling_direction_xy=(float(rolling[0]/rolling_norm),
                                      float(rolling[1]/rolling_norm)),
                radius_m=float(radius),
            ))
        return cls(wheels, **kwargs)

    @staticmethod
    def _wheel_geom_radius(model: Any, joint_name: str) -> float | None:
        """``size[0]`` of the wheel cylinder, or ``None`` if the model has none.

        ``MjModel`` raises ``KeyError`` for an unknown name, so absence has to be
        caught; returning ``None`` keeps the fallback decision in one place.
        """
        try:
            geom = model.geom(f"{_WHEEL_GEOM_PREFIX}{joint_name}")
        except KeyError:
            return None
        return float(geom.size[0])
