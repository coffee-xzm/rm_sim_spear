"""Ideal auto-aim: point the gimbal at a world point, with optional lead.

This is the seam a real vision pipeline plugs into.  The right mouse button does
not talk to a detector here; it asks the session for the current target, and the
session gets that target from whatever ``TargetProvider`` the runner installed.
A static point, a moving marker and (later) an armor detector are the same
interface.

The solver works in the world frame because that is the frame the target lives
in.  Its assumptions are stated rather than hidden: the robot is upright, the
gimbal's neutral aim is the camera's optical axis in the chassis frame (the
export mounts it ``(0.04, 1.00, -0.04)``, not exactly ``+Y``), and a projectile
flies in a straight line at ``projectile_speed_mps`` (no gravity, no drag).
Those match the ideal backend; a ballistic/vision upgrade changes this file, not
the operator interface.
"""

from __future__ import annotations

import math
from typing import Protocol

import numpy as np

from .gimbal import rotation_about, rotation_x, rotation_z
from .profile import AutoAimProfile


class TargetProvider(Protocol):
    """Anything that can hand over a world-space target.

    ``None`` means "no target visible"; holding the right button then leaves the
    aim where it is.
    """

    def __call__(self) -> tuple[tuple[float, float, float],
                                tuple[float, float, float]] | None:
        """Return ``(position_m, velocity_mps)`` in the world frame."""


def static_target(
    position_m: tuple[float, float, float],
    velocity_mps: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> TargetProvider:
    """A target that never moves; the default for scripted runs."""
    def provider() -> tuple[tuple[float, float, float], tuple[float, float, float]]:
        return position_m, velocity_mps
    return provider


def aim_vector(
    yaw_world: float,
    pitch_world: float,
    neutral_axis=(0.0, 1.0, 0.0),
) -> tuple[float, float, float]:
    """World direction for a world heading, through the camera's neutral axis."""
    axis = rotation_z(-yaw_world) @ rotation_x(pitch_world) @ np.asarray(
        neutral_axis, dtype=float)
    return tuple(float(v) for v in axis)


class AutoAim:
    """Solve a world heading from a gimbal pivot to a target."""

    def __init__(self, profile: AutoAimProfile):
        self.profile = profile

    def solve(
        self,
        *,
        pivot_world_m: tuple[float, float, float],
        target: tuple[tuple[float, float, float], tuple[float, float, float]] | None,
        chassis_yaw_rad: float = 0.0,
        aim_axis_neutral: tuple[float, float, float] = (0.0, 1.0, 0.0),
    ) -> tuple[float, float] | None:
        if target is None:
            return None
        position = target[0]
        velocity = target[1] if self.profile.use_lead else (0.0, 0.0, 0.0)
        aim_point = position
        # One lead iteration is enough at these ranges and speeds, but iterate a
        # couple of times so the result is stable when the target is fast.
        for _ in range(3):
            travel = math.dist(pivot_world_m, aim_point)
            if travel > self.profile.max_range_m:
                return None
            time_of_flight = travel / self.profile.projectile_speed_mps
            aim_point = tuple(
                position[i] + velocity[i] * time_of_flight for i in range(3))
        offset = np.array(
            [aim_point[i] - pivot_world_m[i] for i in range(3)], dtype=float)
        if float(np.linalg.norm(offset)) < 1e-6:
            return None
        # A world heading is achieved by a chassis-local yaw/pitch, because the
        # gimbal is mounted on the (rotating) chassis.  ``chassis_yaw_rad`` is a
        # heading (0 = +Y), so a world vector becomes chassis-local by rotating
        # it by +chassis_yaw.
        local = rotation_z(float(chassis_yaw_rad)) @ offset
        local /= np.linalg.norm(local)
        axis = np.asarray(aim_axis_neutral, dtype=float)
        yaw = math.atan2(local[0], local[1]) - math.atan2(axis[0], axis[1])
        pitch = math.asin(max(-1.0, min(1.0, local[2]))) - math.asin(
            max(-1.0, min(1.0, axis[2])))
        # Two Newton steps remove the small-angle approximation above; without
        # them the aim is off by the camera's mounting tilt.
        for _ in range(2):
            predicted = rotation_about((0.0, 0.0, 1.0), -yaw) @ rotation_about(
                (1.0, 0.0, 0.0), pitch) @ axis
            residual = local - predicted / np.linalg.norm(predicted)
            if float(np.linalg.norm(residual)) < 1e-6:
                break
            epsilon = 1e-5
            dy = (rotation_about((0.0, 0.0, 1.0), -(yaw + epsilon))
                  @ rotation_about((1.0, 0.0, 0.0), pitch) @ axis)
            dp = (rotation_about((0.0, 0.0, 1.0), -yaw)
                  @ rotation_about((1.0, 0.0, 0.0), pitch + epsilon) @ axis)
            jacobian = np.stack([(dy - predicted) / epsilon,
                                 (dp - predicted) / epsilon], axis=1)
            step, *_ = np.linalg.lstsq(jacobian, residual, rcond=None)
            yaw += float(step[0])
            pitch += float(step[1])
        # The gimbal controller works in world headings; convert back.
        yaw_world = yaw + float(chassis_yaw_rad)
        return yaw_world, max(-math.pi / 2 + 1e-3,
                              min(math.pi / 2 - 1e-3, pitch))


__all__ = ["AutoAim", "TargetProvider", "aim_vector", "static_target"]
