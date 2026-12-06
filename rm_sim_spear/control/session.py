"""One control tick: operator sample + robot state -> backend-neutral output.

This is the class that is worth testing without a simulator.  Everything it
needs is a velocity in, a body twist out and an aim, so the offline suite can
play a recorded input sequence and assert what the robot was asked to do:

    session = TeleopSession(profile, rig, chassis)
    output = session.update(raw_input, robot_state)
    output.wheel_speeds        # {joint: rad/s}
    output.gimbal.yaw          # world heading
    output.shots               # fired this tick
"""

from __future__ import annotations

import math

from .autoaim import AutoAim, TargetProvider, aim_vector
from .gimbal import GimbalController, GimbalRig
from .intent import ControlOutput, RawInput, RobotIntent, RobotState
from .profile import RobotProfile
from .weapon import WeaponController


def rotate_z(vector: tuple[float, float], angle_rad: float) -> tuple[float, float]:
    c, s = math.cos(angle_rad), math.sin(angle_rad)
    x, y = vector
    return (x * c - y * s, x * s + y * c)


class TeleopSession:
    """Maps one operator sample to one control output.

    ``chassis`` is duck-typed on purpose: anything with
    ``wheel_speeds(vx, vy, wz) -> dict[str, float]`` works, which keeps the
    session testable with a fake and keeps the mecanum derivation in one place.
    ``rig`` supplies the neutral aim axis (the camera is not mounted exactly
    along ``+Y``) and is the same object the backend uses for the joint mapping.
    """

    def __init__(
        self,
        profile: RobotProfile,
        rig: GimbalRig,
        chassis,
        *,
        target_provider: TargetProvider | None = None,
    ):
        self.profile = profile
        self.rig = rig
        self.chassis = chassis
        self.gimbal = GimbalController(profile.gimbal)
        self.weapon = WeaponController(profile.weapon)
        self.auto_aim = AutoAim(profile.auto_aim)
        self.target_provider = target_provider

        self.spin = False
        self._smooth_vx = 0.0
        self._smooth_vy = 0.0
        self._smooth_wz = 0.0

    # -- state ------------------------------------------------------------ #

    def reset(self) -> None:
        self.spin = False
        self._smooth_vx = self._smooth_vy = self._smooth_wz = 0.0
        self.gimbal = GimbalController(self.profile.gimbal)

    # -- tick ------------------------------------------------------------- #

    def update(self, raw: RawInput, state: RobotState) -> ControlOutput:
        dt = max(0.0, float(raw.dt_s))
        if raw.toggle_spin:
            self.spin = not self.spin

        # Auto-aim replaces the mouse only while the button is held and a target
        # exists; releasing it keeps the last aim where the operator left it.
        aim_target = None
        if raw.auto_aim and self.target_provider is not None:
            target = self.target_provider()
            if target is not None:
                aim_target = self.auto_aim.solve(
                    pivot_world_m=state.gimbal_point_m,
                    target=target,
                    chassis_yaw_rad=float(state.chassis_yaw_rad),
                    aim_axis_neutral=self.rig.aim_axis_neutral,
                )
        gimbal_command = self.gimbal.update(raw, aim_target=aim_target)
        yaw_world = gimbal_command.yaw
        pitch_world = gimbal_command.pitch

        # Operator velocity lives in the camera heading frame; the chassis
        # controller wants it in the chassis frame, which is one yaw rotation
        # away.  Keeping the aim in the world frame is what makes the camera
        # stay put while the chassis spins underneath it.
        max_speed = self.profile.chassis.max_speed_mps
        # Heading convention: yaw = 0 is +Y, yaw = +90 deg is +X, so the world
        # velocity is the operator vector rotated by -yaw; the chassis frame is
        # that rotated by +chassis heading.
        world_vx, world_vy = rotate_z(
            (raw.right * max_speed, raw.forward * max_speed), -yaw_world)
        chassis_vx, chassis_vy = rotate_z(
            (world_vx, world_vy), float(state.chassis_yaw_rad))
        target_wz = self.profile.chassis.spin_rate_rps if self.spin else 0.0

        self._smooth_vx, self._smooth_vy, self._smooth_wz = _smooth_twist(
            (chassis_vx, chassis_vy, target_wz),
            (self._smooth_vx, self._smooth_vy, self._smooth_wz),
            dt,
            self.profile.chassis.response_seconds,
        )

        wheel_speeds = dict(self.chassis.wheel_speeds(
            self._smooth_vx, self._smooth_vy, self._smooth_wz))

        direction = aim_vector(
            yaw_world, pitch_world, self.rig.aim_axis_neutral)
        shots = self.weapon.update(
            now_s=float(state.time_s),
            trigger=bool(raw.fire),
            muzzle_position_m=state.muzzle_position_m,
            direction=direction,
        )

        intent = RobotIntent(
            chassis_vx=self._smooth_vx,
            chassis_vy=self._smooth_vy,
            chassis_wz=self._smooth_wz,
            gimbal_yaw=yaw_world,
            gimbal_pitch=pitch_world,
            mode=gimbal_command.mode,
            fire=bool(raw.fire),
            auto_aim=bool(raw.auto_aim and aim_target is not None),
            spin=self.spin,
        )
        return ControlOutput(
            intent=intent,
            gimbal=gimbal_command,
            wheel_speeds=wheel_speeds,
            shots=shots,
        )


def _smooth_twist(
    target: tuple[float, float, float],
    current: tuple[float, float, float],
    dt_s: float,
    response_seconds: float,
) -> tuple[float, float, float]:
    """First-order response, so a key press does not step the wheel speed."""
    if response_seconds <= 0.0 or dt_s <= 0.0:
        return tuple(float(v) for v in target)
    alpha = 1.0 - math.exp(-dt_s / response_seconds)
    return tuple(current[i] + (target[i] - current[i]) * alpha for i in range(3))


__all__ = ["TeleopSession", "rotate_z"]
