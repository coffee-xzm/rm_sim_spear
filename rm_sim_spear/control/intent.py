"""The data that crosses the three boundaries of the control path.

    InputSource --RawInput--> TeleopSession --ControlOutput--> ControlBackend

Everything here is a frozen dataclass of floats, so a recorded run can be
replayed exactly and compared field by field in the offline tests.  Units are SI
and angles are radians; the UE/centimetre layer is *below* this package.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class GimbalMode(str, Enum):
    """Mechanical state of the gimbal mount, toggled by ``Q``.

    ``UPRIGHT`` is the fighting pose: the yaw axis is vertical, the launcher is
    clear of the chassis, and the mouse drives yaw/pitch.  ``FLAT`` is the
    stowed pose the URDF was exported in: the assembly sits low, the mouse does
    not aim it.  The transform between the two belongs to the robot profile
    (``deploy_rpy_rad`` / ``deploy_offset_m``), not to this enum.
    """

    UPRIGHT = "upright"
    FLAT = "flat"


@dataclass(frozen=True)
class RawInput:
    """One operator sample: keys and mouse deltas since the previous sample.

    ``dt_s`` is the wall-clock time the sample covers.  ``toggle_*`` are *edges*
    (True only on the sample where the key went down); ``fire``/``auto_aim`` are
    levels (the button is held), because the trigger has a fire rate and the
    auto-aim is a mode you hold.
    """

    dt_s: float = 0.0
    forward: float = 0.0
    right: float = 0.0
    mouse_dx_px: float = 0.0
    mouse_dy_px: float = 0.0
    fire: bool = False
    auto_aim: bool = False
    toggle_spin: bool = False
    toggle_mode: bool = False

    @property
    def moving(self) -> bool:
        return self.forward != 0.0 or self.right != 0.0


@dataclass(frozen=True)
class RobotState:
    """What the controller needs to know about the robot to make a decision.

    ``chassis_yaw_rad`` is the chassis heading in the world; the operator's aim
    is a *world* heading, so with ``C`` (spin) engaged the gimbal has to
    counter-rotate under the spinning chassis while the camera stays where the
    operator pointed it -- that subtraction is the whole reason this state
    exists.  ``muzzle_position_m`` is where the last placement put the barrel
    tip; it lags one tick, which is fine for a shot bookkeeping event.
    """

    chassis_yaw_rad: float = 0.0
    gimbal_yaw_rad: float = 0.0
    gimbal_pitch_rad: float = 0.0
    gimbal_point_m: tuple[float, float, float] = (0.0, 0.0, 0.0)
    muzzle_position_m: tuple[float, float, float] = (0.0, 0.0, 0.0)
    camera_axis: tuple[float, float, float] = (0.0, 1.0, 0.0)
    time_s: float = 0.0


@dataclass(frozen=True)
class RobotIntent:
    """What the operator is asking for, after input mapping but before physics.

    ``chassis_vx``/``chassis_vy`` are m/s in the *world* frame (they are built
    from the operator's gimbal heading, so ``W`` always moves where the camera
    looks); the chassis abstraction rotates them into the chassis frame with the
    current chassis yaw.  ``chassis_wz`` is the commanded body yaw rate: the
    ``C`` spin, or 0.  ``gimbal_yaw``/``gimbal_pitch`` are absolute *world*
    headings, so the aim does not move when the chassis spins underneath it; a
    backend converts them to chassis-local joint angles.
    """

    chassis_vx: float = 0.0
    chassis_vy: float = 0.0
    chassis_wz: float = 0.0
    gimbal_yaw: float = 0.0
    gimbal_pitch: float = 0.0
    mode: GimbalMode = GimbalMode.UPRIGHT
    fire: bool = False
    auto_aim: bool = False
    spin: bool = False


@dataclass(frozen=True)
class GimbalCommand:
    """The gimbal target after limits, mode handling and auto-aim.

    ``yaw`` is a world heading (0 = world ``+Y``, the robot's neutral aim
    direction).  ``pitch`` is the elevation *offset* from the assembled aim,
    positive up: the two pitch joints cancel, so the barrel's assembled
    direction is the zero and the operator adds to it.  ``stow_rad`` is the
    primary pitch (0 = flat, ``stow_upright_rad`` = upright); a backend turns
    the three numbers into the three joint angles.
    """

    yaw: float = 0.0
    pitch: float = 0.0
    mode: GimbalMode = GimbalMode.UPRIGHT
    stow_rad: float = 0.0


@dataclass(frozen=True)
class ShotEvent:
    """A projectile left the barrel at ``time_s`` (simulation time)."""

    shot_id: int
    time_s: float
    muzzle_position_m: tuple[float, float, float]
    direction: tuple[float, float, float]


@dataclass(frozen=True)
class ControlOutput:
    """One control sample, ready for any backend.

    ``wheel_speeds`` is ``{joint_name: rad/s}``.  ``shots`` only contains newly
    fired projectiles (the fire rate is enforced here, not in the backend).
    """

    intent: RobotIntent
    gimbal: GimbalCommand
    wheel_speeds: dict[str, float] = field(default_factory=dict)
    shots: tuple[ShotEvent, ...] = ()
