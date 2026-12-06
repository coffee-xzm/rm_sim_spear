"""Where a :class:`ControlOutput` becomes motion.

Two backends are planned, and only the first one exists:

``IdealJointBackend``
    The chassis is simulated by MuJoCo and the gimbal is driven as three real
    joint angles (primary pitch, yaw, launcher pitch), written directly each
    tick.  No motor, gearbox or firmware is in the way.  This is the
    "理想的直接控制" tier; it is also the joint-space shape a Renode backend will
    eventually produce.

``RenodeBackend``
    Same intents, but they become CAN frames for the firmware under Renode
    (``sil/``) and the firmware's motor commands come back into the plant.  The
    operator interface does not change; this class is the seam.

The protocol is deliberately tiny so a third backend (real CAN, ROS2) is a
translation layer rather than a refactor.
"""

from __future__ import annotations

import math
from typing import Protocol

from .gimbal import GimbalRig
from .intent import ControlOutput, GimbalCommand, RobotIntent, RobotState
from .profile import RobotProfile


class ControlBackend(Protocol):
    """Apply control outputs to one plant."""

    def initial_state(self) -> RobotState:
        """The state before the first control tick."""

    def read_state(self, output: ControlOutput | None = None) -> RobotState:
        """Observe the robot after the last step."""

    def apply(self, output: ControlOutput) -> None:
        """Write one output into the plant."""

    def close(self) -> None: ...


def _quat_heading(quat_wxyz) -> float:
    """Heading of a quaternion in the control convention (0 = world ``+Y``).

    MuJoCo's quaternion rotation angle is measured about +Z from +X (standard);
    the control layer measures a *heading* from +Y toward +X, so the two differ
    by a sign.  Getting this wrong turns ``W`` into ``S`` on a rotated chassis.
    """
    w, x, y, z = (float(v) for v in quat_wxyz)
    standard_yaw = math.atan2(2.0 * (w * z + x * y), 1.0 - 2.0 * (y * y + z * z))
    return -standard_yaw


class IdealJointBackend:
    """MuJoCo chassis + three ideal gimbal joint servos.

    The model must be built with
    ``PhysicsOptions(driven_joints=wheel_joints, gimbal=GimbalMechanism(...))``
    and a free base.  The wheel actuators and the gimbal joint addresses are
    read back from the compiled model, so this class has no hand-written joint
    order.

    The gimbal is written as joint positions with zero joint velocity each tick
    (an ideal position servo).  The joints keep their inertia and the physics is
    still MuJoCo's; contacts cannot push the turret because the gimbal has no
    colliders under ``simple_collision``.
    """

    def __init__(self, driver, profile: RobotProfile, rig: GimbalRig,
                 *, plant: str = "physics"):
        import mujoco  # noqa: PLC0415 - the backend is the only mujoco-aware piece

        if plant not in ("physics", "ideal"):
            raise ValueError(f"plant must be 'physics' or 'ideal', got {plant!r}")
        self._mujoco = mujoco
        self.driver = driver
        self.profile = profile
        self.rig = rig
        self.plant = plant
        model = driver.model
        self.actuator_indices = {}
        for act_id in range(model.nu):
            name = model.actuator(act_id).name
            joint = name[len("drive_"):] if name.startswith("drive_") else name
            self.actuator_indices[joint] = act_id
        missing = [joint for joint in profile.chassis.wheel_joints
                   if joint not in self.actuator_indices]
        if missing:
            raise ValueError(
                f"wheel joints without a velocity actuator: {missing}; build the model "
                f"with PhysicsOptions(driven_joints={profile.chassis.wheel_joints!r})")

        joint_names = (rig.stow_joint, rig.yaw_joint, rig.pitch_joint)
        self.gimbal_qpos = {}
        self.gimbal_dof = {}
        for name in joint_names:
            joint_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_JOINT, name)
            if joint_id < 0:
                raise ValueError(
                    f"model has no gimbal joint {name!r}; build it with "
                    "PhysicsOptions(gimbal=GimbalMechanism(...))")
            self.gimbal_qpos[name] = int(model.jnt_qposadr[joint_id])
            self.gimbal_dof[name] = int(model.jnt_dofadr[joint_id])

        self.base_body_id = model.body(profile.gimbal.base_link).id
        self.yaw_body_id = model.body(profile.gimbal.yaw_body).id
        self.camera_body_id = model.body(profile.gimbal.camera_link).id
        self.muzzle_body_id = model.body(profile.weapon.muzzle_link).id
        self.optical_axis_local = tuple(float(v) for v in profile.gimbal.optical_axis)
        # Dof index of the free joint, for the ideal chassis plant.
        self.free_dof = None
        for joint_id in range(model.njnt):
            if model.jnt_type[joint_id] == mujoco.mjtJoint.mjJNT_FREE:
                self.free_dof = int(model.jnt_dofadr[joint_id])
                break
        self.last_output: ControlOutput | None = None

    # -- state ------------------------------------------------------------ #

    def initial_state(self) -> RobotState:
        """Reset the plant and put the gimbal in its commanded pose."""
        self.driver.reset()
        neutral = ControlOutput(
            intent=RobotIntent(),
            gimbal=GimbalCommand(stow_rad=self.profile.gimbal.stow_upright_rad),
        )
        self.apply(neutral)
        self._mujoco.mj_forward(self.driver.model, self.driver.data)
        return self.read_state(neutral)

    def read_state(self, output: ControlOutput | None = None) -> RobotState:
        data = self.driver.data
        base_quat = data.xquat[self.base_body_id]
        chassis_yaw = _quat_heading(base_quat)
        gimbal_point = tuple(float(v) for v in data.xpos[self.yaw_body_id])
        muzzle = tuple(float(v) for v in data.xpos[self.muzzle_body_id])
        camera_rotation = data.xmat[self.camera_body_id].reshape(3, 3)
        camera_axis = camera_rotation @ self.optical_axis_local
        return RobotState(
            chassis_yaw_rad=chassis_yaw,
            gimbal_yaw_rad=float(output.gimbal.yaw) if output else 0.0,
            gimbal_pitch_rad=float(output.gimbal.pitch) if output else 0.0,
            gimbal_point_m=gimbal_point,
            muzzle_position_m=muzzle,
            camera_axis=tuple(float(v) for v in camera_axis),
            time_s=float(data.time),
        )

    # -- actuation -------------------------------------------------------- #

    def apply(self, output: ControlOutput) -> None:
        data = self.driver.data
        if self.plant == "ideal":
            self._plant_ideal_velocity(output)
        for joint, speed in output.wheel_speeds.items():
            index = self.actuator_indices.get(joint)
            if index is None:
                raise ValueError(f"no actuator for joint {joint!r}")
            data.ctrl[index] = float(speed)

        heading = _quat_heading(data.xquat[self.base_body_id])
        for joint, angle in self.rig.joint_targets(output.gimbal, heading).items():
            data.qpos[self.gimbal_qpos[joint]] = angle
            data.qvel[self.gimbal_dof[joint]] = 0.0
        self.last_output = output

    def _plant_ideal_velocity(self, output: ControlOutput) -> None:
        """Impose the commanded chassis velocity instead of letting the wheels do it.

        This is the "ideal direct control" tier for the *chassis*: infinite
        traction, no roller slip, exact yaw rate.  Only the horizontal velocity
        and the yaw rate are imposed -- vertical motion and roll/pitch stay with
        the physics, so the robot still falls onto the floor and can be pushed by
        contacts.  The wheels are still driven (visually and for the future
        joint-space backend), they just do not get to decide the chassis motion.

        The gimbal has no colliders, so its ideal joint servos never fight the
        contact solver.
        """
        if self.free_dof is None:
            raise RuntimeError("ideal plant needs a free base joint")
        data = self.driver.data
        heading = _quat_heading(data.xquat[self.base_body_id])
        c, s = math.cos(-heading), math.sin(-heading)
        vx_world = c * output.intent.chassis_vx - s * output.intent.chassis_vy
        vy_world = s * output.intent.chassis_vx + c * output.intent.chassis_vy
        data.qvel[self.free_dof + 0] = vx_world
        data.qvel[self.free_dof + 1] = vy_world
        data.qvel[self.free_dof + 5] = float(output.intent.chassis_wz)

    def close(self) -> None:
        self.driver.close_viewer()


class RenodeBackend:
    """Planned: same intents, firmware in the loop.

    The mapping is already decided by ``sil/``:

    =======================  ==================================================
    wheel speeds             ``0x200`` current commands to four C620 ESCs
    gimbal yaw/pitch/stow    three gimbal motors' CAN ids (firmware decides the
                             joint loop from the aim command)
    chassis spin / fire      firmware decides; the host only sends switches
    =======================  ==================================================

    Nothing is implemented yet on purpose: the plant under Renode is a single
    M3508 model today (``sil/plant``), not a four-wheel chassis plus three
    gimbal motors, and pretending otherwise would hide the gap.  The gimbal is
    now real joints, so this backend only has to send three setpoints instead of
    placing a rigid assembly.  See ``docs/teleop.md`` for the staged plan.
    """

    def __init__(self, *_, **__):
        raise NotImplementedError(
            "the Renode backend needs the four-motor chassis + three gimbal motors "
            "from sil/ (currently one M3508); see docs/teleop.md, stage R")
