"""Backend-neutral teleoperation: operator input -> robot intent -> control output.

The point of this package is that *how* the robot is driven is a property of the
backend, not of the operator interface:

``inputs``      keyboard/mouse/script -> :class:`~.intent.RawInput`
``session``     raw input + robot state -> :class:`~.intent.ControlOutput`
``chassis``     body-frame velocity -> wheel speeds (mecanum inverse kinematics)
``gimbal``      mouse -> world yaw + elevation offset + stow angle
``weapon``      trigger -> shot events at the fire rate
``autoaim``     target point -> yaw/pitch override (right mouse button)
``backend``     apply a :class:`ControlOutput` to a concrete plant

Two backends exist by design:

* :class:`~.backend.IdealJointBackend` -- the current one.  The chassis is
  integrated by MuJoCo and the gimbal is three real joint angles written
  directly, so "the robot does exactly what the operator asked".  This is what
  makes the interface testable without firmware, motors or Renode.
* :class:`~.backend.RenodeBackend` -- planned.  Same intents, but they become
  CAN frames for the firmware running under Renode (``sil/``) and the firmware's
  output becomes wheel/gimbal commands.  Nothing above the backend changes.

Nothing in this package imports ``mujoco`` or ``spear`` at module import time, so
the whole control path runs in the offline test suite.
"""

from .intent import (
    ControlOutput,
    GimbalCommand,
    GimbalMode,
    RawInput,
    RobotIntent,
    ShotEvent,
)
from .profile import ChassisProfile, GimbalProfile, RobotProfile, WeaponProfile

__all__ = [
    "ChassisProfile",
    "ControlOutput",
    "GimbalCommand",
    "GimbalMode",
    "GimbalProfile",
    "RawInput",
    "RobotIntent",
    "RobotProfile",
    "ShotEvent",
    "WeaponProfile",
]
