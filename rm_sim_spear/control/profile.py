"""Robot-specific numbers that the generic control layer must not hard-code.

A profile says *which* joints are wheels, *which* link is the muzzle, how fast the
operator's mouse should rotate the gimbal, and what the two mechanical gimbal
modes look like.  The control code only reads these fields; swapping to the
``新烧饼底盘`` robot is a different profile, not a different session class.

Defaults describe ``总装`` (``assets/26步4/总装.urdf`` / ``generated/urdf/总装``).
The joint names come from the SolidWorks export and are stable; the geometry
(wheel positions, radii, gimbal pivots) is *derived from the compiled MuJoCo
model* rather than repeated here, because the export is the single source of
truth for it.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ChassisProfile:
    """Four-wheel mecanum chassis.

    The rolling direction of every wheel is derived from its joint axis in the
    model, so the ±45° export layout is handled without a hand-written sign
    table.  ``max_speed_mps`` / ``spin_rate_rps`` are operator-facing limits; the
    wheel speeds that come out are additionally clamped to the joint velocity
    limit the model reports.
    """

    wheel_joints: tuple[str, ...] = (
        "link_1_joint",
        "link_2_joint",
        "link_3_joint",
        "link_4_joint",
    )
    max_speed_mps: float = 3.0
    spin_rate_rps: float = 3.5
    response_seconds: float = 0.08
    wheel_radius_m: float | None = None


@dataclass(frozen=True)
class GimbalProfile:
    """The three joints of the gimbal, and the two mechanical poses.

    The chain is ``link_5_joint`` (primary pitch, folds the turret between flat
    and upright) -> the recovered yaw joint on ``link_6`` -> ``link_7_joint``
    (launcher pitch).  The two pitches are parallel by design: upright is
    ``q5 = +94.04 deg`` with ``q7 = -q5``, which keeps the barrel's assembled
    direction while making the yaw axis exactly vertical (``docs/teleop.md``
    section 5).

    ``pitch_*_rad`` is the operator's elevation offset from the assembled aim,
    positive up; the backend turns it into ``q7 = -q5 - pitch``.  ``Q`` only
    animates ``stow_rad`` between the two stow angles.
    """

    base_link: str = "base_link"
    stow_joint: str = "link_5_joint"
    yaw_body: str = "link_6"
    yaw_joint: str = "gimbal_yaw_joint"
    pitch_joint: str = "link_7_joint"
    camera_link: str = "cam_link_8"

    mouse_yaw_deg_per_px: float = 0.18
    mouse_pitch_deg_per_px: float = 0.18
    yaw_min_rad: float = -math.pi
    yaw_max_rad: float = math.pi
    pitch_min_rad: float = -0.35
    pitch_max_rad: float = 0.60
    max_slew_rate_rps: float = 8.0

    stow_flat_rad: float = 0.0
    #: Measured on the exported model: rotating the primary pitch by this angle
    #: turns ``link_6``'s yaw axis from ``(0, 0.9975, -0.0705)`` to exactly
    #: ``+Z``.  Not a hand-tuned number -- ``GimbalRig.from_model`` re-measures
    #: it and refuses to run if this value no longer does that.
    stow_upright_rad: float = 1.6413504014665723
    mode_switch_seconds: float = 0.45

    #: Optical axis of the camera *in the camera link frame*.  The lens of
    #: ``相机组_8mm_f2_4_镜头`` is a cylinder along the link's +Z, which is also
    #: the URDF optical-frame convention.
    optical_axis: tuple[float, float, float] = (0.0, 0.0, 1.0)


@dataclass(frozen=True)
class WeaponProfile:
    """Trigger behaviour.  No projectile physics lives here."""

    muzzle_link: str = "link_7"
    muzzle_offset_m: tuple[float, float, float] = (0.0, 0.0, 0.0)
    fire_rate_hz: float = 10.0
    initial_speed_mps: float = 25.0


@dataclass(frozen=True)
class AutoAimProfile:
    """Ideal auto-aim: slew the gimbal onto a world point, with simple lead.

    This is deliberately not a vision pipeline.  It is the *interface* a vision
    pipeline will plug into: something hands the session a world-space target
    (and optionally its velocity) and the gimbal is responsible for pointing at
    it.  ``None`` for the target means "no target, ignore the right button".
    """

    target_position_m: tuple[float, float, float] | None = None
    target_velocity_mps: tuple[float, float, float] = (0.0, 0.0, 0.0)
    projectile_speed_mps: float = 25.0
    use_lead: bool = True
    max_range_m: float = 12.0


@dataclass(frozen=True)
class KeyBindings:
    """Default operator layout.  ``Q`` toggles the gimbal mode, ``C`` the spin."""

    forward: str = "W"
    backward: str = "S"
    left: str = "A"
    right: str = "D"
    toggle_spin: str = "C"
    toggle_mode: str = "Q"
    fire: str = "MOUSE_LEFT"
    auto_aim: str = "MOUSE_RIGHT"
    quit: str = "ESCAPE"


@dataclass(frozen=True)
class RobotProfile:
    name: str = "总装"
    chassis: ChassisProfile = field(default_factory=ChassisProfile)
    gimbal: GimbalProfile = field(default_factory=GimbalProfile)
    weapon: WeaponProfile = field(default_factory=WeaponProfile)
    auto_aim: AutoAimProfile = field(default_factory=AutoAimProfile)
    bindings: KeyBindings = field(default_factory=KeyBindings)

    @classmethod
    def from_json(cls, path: str | Path) -> "RobotProfile":
        """Load a profile from JSON; missing sections keep their defaults."""
        payload: dict[str, Any] = json.loads(Path(path).read_text(encoding="utf-8"))
        base = cls()
        section_types = {
            "chassis": ChassisProfile,
            "gimbal": GimbalProfile,
            "weapon": WeaponProfile,
            "auto_aim": AutoAimProfile,
            "bindings": KeyBindings,
        }
        changes: dict[str, Any] = {}
        for key, value in payload.items():
            if key == "name":
                changes["name"] = str(value)
            elif key in section_types and isinstance(value, dict):
                changes[key] = _merge_section(section_types[key], value)
            else:
                raise ValueError(f"unknown profile section: {key!r}")
        return replace(base, **changes)


def _merge_section(section_type: type, values: dict[str, Any]) -> Any:
    """Build a frozen section from JSON, rejecting unknown field names."""
    default = section_type()
    unknown = set(values) - set(default.__dataclass_fields__)
    if unknown:
        raise ValueError(
            f"{section_type.__name__}: unknown field(s) {sorted(unknown)}")
    changes: dict[str, Any] = {}
    for key, value in values.items():
        current = getattr(default, key)
        if isinstance(current, tuple) and isinstance(value, list):
            value = tuple(value)
        changes[key] = value
    return replace(default, **changes)
