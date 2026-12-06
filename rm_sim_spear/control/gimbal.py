"""Gimbal abstraction: operator aim -> the three real gimbal joint angles.

The chain (measured on ``generated/urdf/总装``, see ``docs/teleop.md`` section 5)::

    base_link --[link_5_joint: primary pitch]--> link_5
              --[gimbal_yaw_joint: yaw]-------> link_6
              --[link_7_joint: launcher pitch]--> link_7 --> cam_link_8

The SolidWorks export wrote the yaw joint as ``fixed``, so the model it ships has
only two pitch hinges about the same lateral axis.  ``PhysicsOptions(gimbal=...)``
adds the yaw hinge back on ``link_6``; from then on the gimbal is ordinary
joint-space control, and a future firmware/Renode backend drives the same three
angles.

Two things make the numbers non-obvious:

* Upright is **not** ``q5 = 0``.  The exported zero pose is the stowed pose; the
  turret is raised by ``stow_upright_rad`` (~94.04 deg) of primary pitch.
* The launcher pitch runs **opposite** to the primary pitch.  ``q7 = -q5`` keeps
  the barrel's assembled direction while the turret rises, so "pitch offset 0"
  means "assembled aim", not "horizontal".

Both pitches are parallel, which is why the camera's chassis-frame direction is
independent of the stow angle: the aim math below only needs the operator's
elevation offset.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .intent import GimbalCommand, GimbalMode, RawInput
from .profile import GimbalProfile


# --------------------------------------------------------------------------- #
# Small rotation helpers.  Local so the module stays numpy-only; ``autoaim``
# imports the same functions so the two cannot disagree about a sign.
# --------------------------------------------------------------------------- #


def rotation_x(angle_rad: float) -> np.ndarray:
    c, s = math.cos(angle_rad), math.sin(angle_rad)
    return np.array([[1.0, 0.0, 0.0], [0.0, c, -s], [0.0, s, c]])


def rotation_z(angle_rad: float) -> np.ndarray:
    c, s = math.cos(angle_rad), math.sin(angle_rad)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])


def rotation_about(axis_xyz: tuple[float, float, float], angle_rad: float) -> np.ndarray:
    axis = np.asarray(axis_xyz, dtype=float)
    norm = float(np.linalg.norm(axis))
    if norm == 0.0:
        raise ValueError("rotation axis must not be zero")
    x, y, z = axis / norm
    c, s = math.cos(angle_rad), math.sin(angle_rad)
    one_c = 1.0 - c
    return np.array([
        [c + x * x * one_c, x * y * one_c - z * s, x * z * one_c + y * s],
        [y * x * one_c + z * s, c + y * y * one_c, y * z * one_c - x * s],
        [z * x * one_c - y * s, z * y * one_c + x * s, c + z * z * one_c],
    ])


def wrap_to_pi(angle_rad: float) -> float:
    """Wrap to ``(-pi, pi]``; used for the yaw joint angle."""
    wrapped = (float(angle_rad) + math.pi) % (2.0 * math.pi) - math.pi
    return math.pi if wrapped == -math.pi else wrapped


@dataclass(frozen=True)
class GimbalRig:
    """How the three joint angles are derived from a :class:`GimbalCommand`.

    ``aim_axis_neutral`` is the camera's optical axis in the chassis frame at
    the zero pose.  It is not exactly ``+Y`` (measured ``(0, 1.00, -0.04)``),
    and because the two pitches cancel it is still the same direction in the
    upright pose -- so the operator's elevation offset is a plain rotation of
    this vector about the lateral axis.
    """

    stow_joint: str
    yaw_joint: str
    pitch_joint: str
    stow_flat_rad: float
    stow_upright_rad: float
    aim_axis_neutral: tuple[float, float, float]

    @classmethod
    def from_model(cls, model, profile: GimbalProfile) -> "GimbalRig":
        """Read the neutral aim and verify the upright pose actually yaws.

        The upright stow angle is a measured quantity, so it is checked rather
        than trusted: at ``(stow=upright, yaw=0, pitch=-upright)`` the yaw axis
        must be vertical.  If a future asset export changes the mounting, this
        raises here instead of leaving an operator with a turret that crabs.
        """
        import mujoco  # noqa: PLC0415 - only the model-reading path needs it

        for name in (profile.stow_joint, profile.yaw_joint, profile.pitch_joint):
            if mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_JOINT, name) < 0:
                raise ValueError(
                    f"model has no gimbal joint {name!r}; build it with "
                    "PhysicsOptions(gimbal=GimbalMechanism(...))")
        base_id = model.body(profile.base_link).id
        camera_id = model.body(profile.camera_link).id
        yaw_body_id = model.body(profile.yaw_body).id
        data = mujoco.MjData(model)
        mujoco.mj_forward(model, data)
        base_rotation = np.asarray(data.xmat[base_id], dtype=float).reshape(3, 3)
        optical_local = np.asarray(profile.optical_axis, dtype=float)
        optical_world = np.asarray(
            data.xmat[camera_id], dtype=float).reshape(3, 3) @ optical_local
        neutral = base_rotation.T @ optical_world
        neutral /= np.linalg.norm(neutral)

        addresses = {
            name: int(model.jnt_qposadr[mujoco.mj_name2id(
                model, mujoco.mjtObj.mjOBJ_JOINT, name)])
            for name in (profile.stow_joint, profile.yaw_joint, profile.pitch_joint)
        }
        data.qpos[addresses[profile.stow_joint]] = profile.stow_upright_rad
        data.qpos[addresses[profile.yaw_joint]] = 0.0
        data.qpos[addresses[profile.pitch_joint]] = -profile.stow_upright_rad
        mujoco.mj_forward(model, data)
        yaw_axis_world = np.asarray(
            data.xmat[yaw_body_id], dtype=float).reshape(3, 3)[:, 2]
        if abs(float(yaw_axis_world[2]) - 1.0) > 2e-3:
            raise ValueError(
                "the upright stow angle does not make the yaw axis vertical: "
                f"axis={np.round(yaw_axis_world, 4)}; re-measure "
                "GimbalProfile.stow_upright_rad (docs/teleop.md section 5)")
        return cls(
            stow_joint=profile.stow_joint,
            yaw_joint=profile.yaw_joint,
            pitch_joint=profile.pitch_joint,
            stow_flat_rad=profile.stow_flat_rad,
            stow_upright_rad=profile.stow_upright_rad,
            aim_axis_neutral=tuple(float(v) for v in neutral),
        )

    def joint_targets(self, command: GimbalCommand,
                      chassis_heading_rad: float) -> dict[str, float]:
        """The three joint angles for one aim command.

        Signs: the yaw joint rotates the platform by a standard (CCW) angle
        about +Z, while the operator's heading is measured the other way, so
        ``q6 = heading - world_yaw``.  The launcher pitch is parallel and
        opposite to the primary pitch, so ``q7 = -q5 + pitch``: with
        ``pitch = 0`` the barrel keeps its assembled direction for any stow
        angle, which is what makes the Q transition look like a turret rising
        rather than a barrel sweeping the sky.

        The aim is *unwound* while the turret folds (``alpha`` = 0 flat, 1
        upright).  In the stowed pose the yaw axis is horizontal, so holding a
        yaw angle there would swing the launcher down through the floor; the
        controller keeps the operator's aim in its own state, and it comes back
        as the turret rises.
        """
        span = self.stow_upright_rad - self.stow_flat_rad
        alpha = 0.0 if span == 0.0 else (float(command.stow_rad)
                                         - self.stow_flat_rad) / span
        alpha = max(0.0, min(1.0, alpha))
        yaw_joint = wrap_to_pi(
            (float(chassis_heading_rad) - float(command.yaw)) * alpha)
        return {
            self.stow_joint: float(command.stow_rad),
            self.yaw_joint: yaw_joint,
            self.pitch_joint: -float(command.stow_rad) + float(command.pitch) * alpha,
        }

    def aim_direction(self, yaw_world: float,
                      pitch_offset: float) -> tuple[float, float, float]:
        """Unit world direction of the camera/barrel for one aim command."""
        axis = (rotation_z(-float(yaw_world))
                @ rotation_x(float(pitch_offset))
                @ np.asarray(self.aim_axis_neutral, dtype=float))
        return tuple(float(v) for v in axis / np.linalg.norm(axis))


class GimbalController:
    """Mouse/auto-aim -> absolute world yaw + elevation offset + stow angle.

    ``FLAT`` does not discard the aim: the mouse is ignored and the turret is
    lowered, so toggling back to ``UPRIGHT`` returns to the last aim instead of
    snapping to zero.
    """

    def __init__(self, profile: GimbalProfile):
        self.profile = profile
        self.mode = GimbalMode.UPRIGHT
        self.yaw_rad = 0.0
        self.pitch_rad = 0.0
        self._switch_alpha = 1.0

    # -- mode ------------------------------------------------------------- #

    def toggle_mode(self) -> GimbalMode:
        self.mode = (GimbalMode.FLAT if self.mode is GimbalMode.UPRIGHT
                     else GimbalMode.UPRIGHT)
        return self.mode

    @property
    def mode_switch_alpha(self) -> float:
        """0 = flat, 1 = upright; interpolated while the switch animates."""
        return self._switch_alpha

    def _advance_switch(self, dt_s: float) -> None:
        seconds = self.profile.mode_switch_seconds
        target = 1.0 if self.mode is GimbalMode.UPRIGHT else 0.0
        if seconds <= 0.0:
            self._switch_alpha = target
            return
        step = dt_s / seconds
        if self._switch_alpha < target:
            self._switch_alpha = min(target, self._switch_alpha + step)
        elif self._switch_alpha > target:
            self._switch_alpha = max(target, self._switch_alpha - step)

    @property
    def stow_rad(self) -> float:
        flat = self.profile.stow_flat_rad
        upright = self.profile.stow_upright_rad
        return flat + (upright - flat) * self._switch_alpha

    # -- aim -------------------------------------------------------------- #

    def _apply_limits(self, yaw_rad: float,
                      pitch_rad: float) -> tuple[float, float]:
        yaw = max(self.profile.yaw_min_rad, min(self.profile.yaw_max_rad,
                                                wrap_to_pi(yaw_rad)))
        pitch = max(self.profile.pitch_min_rad,
                    min(self.profile.pitch_max_rad, pitch_rad))
        return yaw, pitch

    def _slew_toward(self, target_yaw: float, target_pitch: float,
                     dt_s: float) -> None:
        limit = self.profile.max_slew_rate_rps * max(0.0, dt_s)
        d_yaw = wrap_to_pi(target_yaw - self.yaw_rad)
        d_pitch = target_pitch - self.pitch_rad
        magnitude = math.hypot(d_yaw, d_pitch)
        if magnitude > limit and magnitude > 0.0:
            scale = limit / magnitude
            d_yaw *= scale
            d_pitch *= scale
        self.yaw_rad, self.pitch_rad = self._apply_limits(
            self.yaw_rad + d_yaw, self.pitch_rad + d_pitch)

    def update(self, raw: RawInput,
               *, aim_target: tuple[float, float] | None = None) -> GimbalCommand:
        """Advance one control tick.

        ``aim_target`` is an absolute ``(world_yaw, elevation_offset)`` from
        auto-aim.  It goes through the same slew limiter as the mouse, so a
        target that jumps does not teleport the turret.
        """
        if raw.toggle_mode:
            # The switch starts *on* this sample: the turret is still at the
            # previous stow angle for this frame, and the sample must not also
            # move the aim (the operator pressed Q, not "look somewhere").
            self.toggle_mode()
        else:
            self._advance_switch(float(raw.dt_s))
        if self.mode is GimbalMode.UPRIGHT and aim_target is not None:
            self._slew_toward(aim_target[0], aim_target[1], float(raw.dt_s))
        elif self.mode is GimbalMode.UPRIGHT:
            self.yaw_rad, self.pitch_rad = self._apply_limits(
                self.yaw_rad + raw.mouse_dx_px
                * math.radians(self.profile.mouse_yaw_deg_per_px),
                self.pitch_rad - raw.mouse_dy_px
                * math.radians(self.profile.mouse_pitch_deg_per_px),
            )
        return GimbalCommand(
            yaw=self.yaw_rad,
            pitch=self.pitch_rad,
            mode=self.mode,
            stow_rad=self.stow_rad,
        )
