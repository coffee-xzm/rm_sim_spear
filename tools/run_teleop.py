#!/usr/bin/env python3
"""Drive the robot with WASD + mouse, MuJoCo only (no Unreal, no firmware).

The control path is ``rm_sim_spear/control``:

    input  ->  TeleopSession  ->  IdealJointBackend  ->  MuJoCo
    (WASD/mouse)   (intents/limits)   (wheels + 3 joints)   (chassis physics)

The chassis is simulated.  The gimbal is three real joints: ``link_5_joint``
(primary pitch / stow), the yaw joint on ``link_6`` that the SolidWorks export
lost, and ``link_7_joint`` (launcher pitch).  This is the "ideal direct control"
tier -- joint positions are written directly; the Renode backend will consume the
same ``ControlOutput`` objects later.

Operator layout: ``WASD`` move (in the camera heading frame), ``C`` toggle chassis
spin, mouse aim, ``Q`` toggle gimbal upright/flat, ``LMB`` fire, ``RMB`` auto-aim,
``ESC`` quit.

Examples::

    # interactive: MuJoCo viewer + a small pointer-locked input window
    PYTHONPATH=. python tools/run_teleop.py --viewer

    # deterministic, no window, no GPU: replay a scripted input file
    PYTHONPATH=. python tools/run_teleop.py --headless \
        --script tests/data/teleop_demo.json --save-dir /tmp/teleop_demo
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from rm_sim_spear.control.autoaim import static_target  # noqa: E402
from rm_sim_spear.control.backend import IdealJointBackend  # noqa: E402
from rm_sim_spear.control.chassis import MecanumChassis  # noqa: E402
from rm_sim_spear.control.gimbal import GimbalRig  # noqa: E402
from rm_sim_spear.control.bindings import Bindings  # noqa: E402
from rm_sim_spear.control.inputs import GlfwInput, NullInput, ScriptedInput  # noqa: E402
from rm_sim_spear.control.profile import RobotProfile  # noqa: E402
from rm_sim_spear.control.session import TeleopSession  # noqa: E402
from rm_sim_spear.mujoco_driver import (  # noqa: E402
    GimbalMechanism,
    MujocoDriver,
    PhysicsOptions,
    free_base_qpos_adr,
)

DEFAULT_MODEL = REPO_ROOT / "generated/urdf/总装/mujoco.urdf"


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", type=Path, default=DEFAULT_MODEL)
    parser.add_argument("--profile", type=Path, default=None,
                        help="JSON overrides for the robot profile "
                             "(rm_sim_spear/control/profile.py)")
    parser.add_argument("--steps-per-tick", type=int, default=5,
                        help="physics steps per control tick (default 5 = 200 Hz "
                             "control on a 1 ms step)")
    parser.add_argument("--seconds", type=float, default=0.0,
                        help="stop after this much simulation time (0 = run until quit)")
    parser.add_argument("--frames", type=int, default=0,
                        help="stop after this many control ticks (0 = unlimited)")
    parser.add_argument("--plant", choices=("ideal", "physics"), default="ideal",
                        help="ideal: impose the commanded chassis velocity (exact, "
                             "infinite traction); physics: let the four wheel servos "
                             "drive the chassis (mecanum modelled as plain cylinders, "
                             "measured ~0.3 m/s at 20 rad/s because the rollers cannot "
                             "slide)")
    parser.add_argument("--settle-seconds", type=float, default=1.0,
                        help="drop the robot and hold still this long before control")
    parser.add_argument("--drop-cm", type=float, default=25.0,
                        help="release the robot this far above the ground")
    parser.add_argument("--input", choices=("glfw", "script", "none"), default=None,
                        help="default: script if --script is given, else glfw")
    parser.add_argument("--headless", action="store_true",
                        help="no window, no viewer: for scripted CI runs")
    parser.add_argument("--script", type=Path, default=None,
                        help="JSON list of RawInput samples for deterministic runs")
    parser.add_argument("--viewer", action=argparse.BooleanOptionalAction, default=None,
                        help="open the MuJoCo passive viewer (default: on for glfw "
                             "input, off for scripted/headless)")
    parser.add_argument("--realtime", action=argparse.BooleanOptionalAction, default=True,
                        help="pace the loop to wall clock (default on)")
    parser.add_argument("--target", type=float, nargs=3, default=None,
                        metavar=("X", "Y", "Z"),
                        help="world point for right-button auto-aim; a marker is "
                             "drawn there (default: no auto-aim target)")
    parser.add_argument("--target-moving", type=float, nargs=3, default=None,
                        metavar=("VX", "VY", "VZ"),
                        help="constant target velocity, so lead compensation is visible")
    parser.add_argument("--save-dir", type=Path, default=None,
                        help="write teleop_trace.csv (and preview frames) here")
    parser.add_argument("--save-every", type=int, default=40,
                        help="save a preview frame every N ticks (0 = none)")
    parser.add_argument("--width", type=int, default=960)
    parser.add_argument("--height", type=int, default=720)
    parser.add_argument("--print-every", type=int, default=40,
                        help="print one state line every N ticks (0 = silent)")
    return parser.parse_args(argv)


def build_scene(model_path: Path, args, profile: RobotProfile):
    """Compile the model: physics options, the recovered gimbal joints, marker."""
    options = PhysicsOptions(
        free_base=True,
        driven_joints=profile.chassis.wheel_joints,
        floor=True,
        joint_damping=2.0,
        drive_gain=5.0,
        joint_armature=0.05,
        simple_collision=True,
        timestep=0.001,
        gimbal=GimbalMechanism(),
    )
    spec = options.build_spec(model_path)
    if args.target is not None:
        import mujoco  # noqa: PLC0415 - only the scene-building path needs it

        marker = spec.worldbody.add_geom()
        marker.name = "autoaim_target"
        marker.type = mujoco.mjtGeom.mjGEOM_SPHERE
        marker.size = [0.06, 0.0, 0.0]
        marker.pos = [float(v) for v in args.target]
        marker.contype = 0
        marker.conaffinity = 0
        marker.rgba = [0.9, 0.2, 0.1, 1.0]
    return spec.compile()


def main(argv=None) -> int:
    args = parse_args(argv)
    profile = RobotProfile.from_json(args.profile) if args.profile else RobotProfile()
    input_mode = args.input
    if input_mode is None:
        input_mode = "script" if args.script is not None else "glfw"
    if args.viewer is None:
        args.viewer = input_mode == "glfw" and not args.headless
    if input_mode == "script" and args.script is None:
        raise SystemExit("--input script needs --script FILE")
    if args.headless and input_mode == "glfw":
        raise SystemExit(
            "--headless cannot use the GLFW input window; pass --script FILE or "
            "--input none")
    if input_mode == "none" and not args.frames and not args.seconds:
        raise SystemExit(
            "--input none needs --frames N or --seconds S, otherwise the loop never "
            "ends")
    if args.save_dir is not None:
        args.save_dir.mkdir(parents=True, exist_ok=True)

    model = build_scene(args.model, args, profile)
    driver = MujocoDriver(model, args.steps_per_tick)
    rig = GimbalRig.from_model(model, profile.gimbal)
    chassis = MecanumChassis.from_model(
        model,
        profile.chassis.wheel_joints,
        max_speed_mps=profile.chassis.max_speed_mps,
        response_seconds=profile.chassis.response_seconds,
        max_wheel_speed_rad_s=20.0,
        wheel_radius_m=profile.chassis.wheel_radius_m,
    )
    target_provider = None
    if args.target is not None:
        velocity = tuple(args.target_moving) if args.target_moving else (0.0, 0.0, 0.0)
        target_provider = static_target(tuple(args.target), velocity)
    session = TeleopSession(profile, rig, chassis,
                            target_provider=target_provider)
    backend = IdealJointBackend(driver, profile, rig, plant=args.plant)

    if input_mode == "script":
        source = ScriptedInput.from_json(args.script)
    elif input_mode == "none":
        source = NullInput()
    else:
        source = GlfwInput(Bindings(profile.bindings))

    state = backend.initial_state()
    # The free joint's qpos address is not 0 (adding the gimbal joints re-orders
    # the bodies), so always look it up (docs/teleop.md).
    free_qpos = free_base_qpos_adr(model)
    # Drop and settle with the wheels held still: contacts from the very first
    # frame with a drive command spikes QACC and diverges.
    settle_ticks = int(round(args.settle_seconds / (args.steps_per_tick * 0.001)))
    driver.data.qpos[free_qpos + 2] += args.drop_cm / 100.0
    driver.forward()
    for _ in range(max(0, settle_ticks)):
        output = session.update(_neutral_raw(), state)
        # During settle the gimbal is still driven to its pose (the ideal joint
        # servos hold it), only the wheels are held at zero.
        output = _with_zero_wheels(output)
        backend.apply(output)
        driver.step(None)
        state = backend.read_state(output)

    print(json.dumps({
        "event": "teleop_ready",
        "model": str(args.model),
        "nq": model.nq,
        "nu": model.nu,
        "gimbal_joints": [rig.stow_joint, rig.yaw_joint, rig.pitch_joint],
        "stow_upright_deg": round(math.degrees(profile.gimbal.stow_upright_rad), 3),
        "input": input_mode,
        "viewer": bool(args.viewer),
        "target_m": args.target,
        "gimbal_aim_neutral": [round(v, 5) for v in rig.aim_axis_neutral],
        "plant": args.plant,
        "wheels": [{"joint": w.joint_name, "radius_m": round(w.radius_m, 5)}
                   for w in getattr(chassis, "wheels", ())],
    }, ensure_ascii=False), flush=True)

    if args.viewer:
        driver.open_viewer()

    renderer = None
    if args.save_dir is not None and args.save_every > 0:
        renderer = _make_renderer(model, args.width, args.height)

    rows: list[dict] = []
    shots = []
    dt = args.steps_per_tick * 0.001
    tick = 0
    last_output = None
    started = time.perf_counter()
    try:
        while True:
            if args.frames and tick >= args.frames:
                break
            if args.seconds and state.time_s >= args.seconds:
                break
            if getattr(source, "quit_requested", False):
                break
            if getattr(source, "exhausted", False):
                break
            if args.viewer and not driver.viewer_running():
                break
            tick_start = time.perf_counter()
            raw = source.poll(dt)
            output = session.update(raw, state)
            backend.apply(output)
            driver.step(None)
            state = backend.read_state(output)
            last_output = output
            tick += 1
            if output.shots:
                shots.extend(output.shots)
                for shot in output.shots:
                    print(json.dumps({
                        "event": "shot",
                        "shot_id": shot.shot_id,
                        "t_s": round(shot.time_s, 4),
                        "muzzle_m": [round(v, 3) for v in shot.muzzle_position_m],
                        "direction": [round(v, 3) for v in shot.direction],
                    }, ensure_ascii=False), flush=True)
            row = {
                "tick": tick,
                "t_s": round(float(state.time_s), 4),
                "x_m": round(float(driver.data.qpos[free_qpos + 0]), 4),
                "y_m": round(float(driver.data.qpos[free_qpos + 1]), 4),
                "z_m": round(float(driver.data.qpos[free_qpos + 2]), 4),
                "chassis_yaw_deg": round(math.degrees(state.chassis_yaw_rad), 2),
                "gimbal_yaw_deg": round(math.degrees(output.gimbal.yaw), 2),
                "gimbal_pitch_deg": round(math.degrees(output.gimbal.pitch), 2),
                "mode": output.gimbal.mode.value,
                "spin": output.intent.spin,
                "auto_aim": output.intent.auto_aim,
                "vx_mps": round(output.intent.chassis_vx, 3),
                "vy_mps": round(output.intent.chassis_vy, 3),
                "wz_rps": round(output.intent.chassis_wz, 3),
                "wheel_rad_s": [round(v, 2) for v in output.wheel_speeds.values()],
                "shots": len(shots),
            }
            rows.append(row)
            if args.print_every and tick % args.print_every == 0:
                print(json.dumps({"event": "tick", **row}, ensure_ascii=False), flush=True)
            if renderer is not None and tick % args.save_every == 0:
                _save_frames(renderer, driver, state, args, tick)
            if args.viewer:
                driver.sync_viewer()
            if args.realtime:
                slack = dt - (time.perf_counter() - tick_start)
                if slack > 0:
                    time.sleep(slack)
    finally:
        source.close()
        driver.close_viewer()
        if renderer is not None:
            renderer.close()

    elapsed = time.perf_counter() - started
    summary = {
        "event": "teleop_summary",
        "ticks": tick,
        "sim_s": round(float(driver.data.time), 3),
        "wall_s": round(elapsed, 3),
        "shots": len(shots),
        "final_position_m": [round(float(v), 3)
                             for v in driver.data.qpos[free_qpos:free_qpos + 3]],
        "final_mode": last_output.gimbal.mode.value if last_output else "upright",
        "trace": None if args.save_dir is None else str(args.save_dir / "teleop_trace.csv"),
    }
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    if args.save_dir is not None:
        _write_trace(args.save_dir / "teleop_trace.csv", rows)
        (args.save_dir / "shots.json").write_text(
            json.dumps([{
                "shot_id": s.shot_id,
                "t_s": s.time_s,
                "muzzle_m": s.muzzle_position_m,
                "direction": s.direction,
            } for s in shots], ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


def _neutral_raw():
    from rm_sim_spear.control.intent import RawInput  # noqa: PLC0415

    return RawInput(dt_s=0.0)


def _with_zero_wheels(output):
    from dataclasses import replace  # noqa: PLC0415

    return replace(output, wheel_speeds={joint: 0.0 for joint in output.wheel_speeds})


def _make_renderer(model, width: int, height: int):
    import mujoco  # noqa: PLC0415

    # The default MuJoCo headlight leaves the black CAD almost featureless at
    # this size; a brighter ambient/diffuse makes the gimbal pose readable.
    model.vis.headlight.ambient[:] = [0.35, 0.35, 0.35]
    model.vis.headlight.diffuse[:] = [0.55, 0.55, 0.55]
    model.vis.global_.offwidth = max(int(model.vis.global_.offwidth), width)
    model.vis.global_.offheight = max(int(model.vis.global_.offheight), height)
    return mujoco.Renderer(model, height=height, width=width)


def _save_frames(renderer, driver, state, args, tick: int) -> None:
    """Two views per sample: a close chase camera and a top-down view.

    The robot camera is deliberately not used for evidence: a free camera at the
    gimbal shows the inside of the robot (the camera link sits inside the
    launcher), which proves nothing about where the gimbal points.  A chase view
    that shows the launcher plus a top view that shows the chassis/gimbal angle
    are what the operator can actually check (``docs/agents.md`` section 1).
    """
    import cv2  # noqa: PLC0415

    model, data = driver.model, driver.data
    frame = _render_from(renderer, model, data, _chase_camera(model, data))
    cv2.imwrite(str(args.save_dir / f"chase_{tick:04d}.png"),
                cv2.cvtColor(frame, cv2.COLOR_RGB2BGR))
    frame = _render_from(renderer, model, data, _top_camera(model, data))
    cv2.imwrite(str(args.save_dir / f"top_{tick:04d}.png"),
                cv2.cvtColor(frame, cv2.COLOR_RGB2BGR))


def _render_from(renderer, model, data, camera):
    renderer.update_scene(data, camera)
    return renderer.render()


def _chase_camera(model, data):
    import mujoco  # noqa: PLC0415

    base = model.body("base_link").id
    position = np.asarray(data.xpos[base], dtype=float)
    camera = mujoco.MjvCamera()
    camera.lookat[:] = position + np.array([0.0, 0.0, 0.14])
    camera.distance = 1.15
    camera.azimuth = 38.0
    camera.elevation = -26.0
    return camera


def _top_camera(model, data):
    """Top-down view: chassis yaw and the gimbal's heading are both readable."""
    import mujoco  # noqa: PLC0415

    base = model.body("base_link").id
    position = np.asarray(data.xpos[base], dtype=float)
    camera = mujoco.MjvCamera()
    camera.lookat[:] = position + np.array([0.0, 0.0, 0.0])
    camera.distance = 2.2
    camera.azimuth = 0.0
    camera.elevation = -89.0
    return camera


def _write_trace(path: Path, rows: list[dict]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fieldnames = list(rows[0])
    import csv  # noqa: PLC0415

    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


if __name__ == "__main__":
    raise SystemExit(main())
