"""Run the MuJoCo + UE/SPEAR loop for one generated binding plan.

This is the runtime entry point.  It intentionally keeps scene creation in
the first SPEAR transaction and leaves per-frame work to Coordinator.
"""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from itertools import count
import json
import os
from pathlib import Path
import statistics
import sys
import time

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

ENGINE_IDLE_TIMEOUT_SECONDS = 180.0

import spear

from rm_sim_spear.arena import (
    resolve_arena_scene,
    resolve_world_offset_cm,
)
from rm_sim_spear.coordinator import Coordinator
from rm_sim_spear.mujoco_driver import (  # noqa: E402
    DEFAULT_SHELL_BODIES,
    MujocoDriver,
    PhysicsOptions,
)
from rm_sim_spear.render import SpearRenderPort
from rm_sim_spear.spear_metadata import SpearMetadataCallbacks
from rm_sim_spear.vram import low_vram_ini_args
from rm_sim_spear.image_writer import AsyncImageWriter
from rm_sim_spear.pose_sync import pose_due
from rm_sim_spear.spear_scene_binding import (
    apply_scene_binding_plan,
    load_plan,
    make_scene_pose_synchronizer,
)


def _object_name(obj) -> str | None:
    """Read a SPEAR object's name whether it is exposed as a property or a method."""
    name = getattr(obj, "get_name", None)
    if name is None:
        return None
    if callable(name):
        name = name()
    return str(name)


def _class_name(obj) -> str | None:
    """Read a SPEAR object's UE class name."""
    name = getattr(obj, "_class_name", None)
    return None if name is None else str(name)


def _find_metadata_component(game, camera, component_name: str):
    """Return the camera's readback metadata component, creating it if absent.

    Only the plural ``get_components_by_*`` entry points may be used here.  The
    singular ``get_component_by_class``/``get_component_by_name`` funnel through
    ``UnrealUtils::toItem``, which asserts when the result set is empty and
    leaves the whole engine in its error state, so the create fallback below
    could never run (observed as "Input vector is empty" in
    ``UnrealUtils.h:1415`` followed by a cascade of "In an error state" lines).
    The plural variants return a possibly-empty vector, which is the only safe
    way to ask "does this component already exist".
    """
    uclass = "URmSimSpearReadbackMetadataComponent"
    sp_func_uclass = "USpFuncComponent"

    def sp_func_count() -> int:
        return len(game.unreal_service.get_components_by_class(
            actor=camera, uclass=sp_func_uclass))

    sp_func_before = sp_func_count()
    source = "created"
    existing = game.unreal_service.get_components_by_class(actor=camera, uclass=uclass)
    if len(existing) > 0:
        component = existing[0]
        source = "actor_by_class"
    else:
        existing = game.unreal_service.get_components_by_name(
            actor=camera,
            component_name=component_name,
            uclass=uclass,
        )
        if len(existing) > 0:
            component = existing[0]
            source = "actor_by_name"
        else:
            component = game.unreal_service.create_scene_component_for_actor(
                uclass=uclass,
                owner=camera,
                scene_component_name=component_name,
            )
    captures = game.unreal_service.get_components_by_class(
        actor=camera, uclass="USpSceneCaptureComponent2D")
    print(json.dumps({
        "event": "metadata_component",
        "source": source,
        "name": _object_name(component),
        "sp_func_components_before": sp_func_before,
        "sp_func_components_after": sp_func_count(),
        # SPEAR's getSpFuncComponent() resolves an SpFuncComponent as a DIRECT
        # attach child of the owning component, so this list is what decides
        # whether initialize_sp_funcs() can see anything.  A component created
        # by create_scene_component_for_actor() reports [] here even though its
        # sp_func_component shows up in the actor's component list: SPEAR builds
        # it with CreateDefaultSubobject + SetupAttachment inside the
        # constructor, which only wires the attachment when the owner is
        # constructed as a class default object (i.e. from a Blueprint), not
        # when it is NewObject'd at runtime.  See docs/urdf_workflow.md.
        "metadata_children": [
            _class_name(item)
            for item in game.unreal_service.get_children_components_for_scene_component(
                parent=component, include_all_descendants=True)
        ],
        # A/B control: a Blueprint-created component does get its
        # sp_func_component as a direct attach child.
        "bp_capture_children": [
            _class_name(item)
            for item in game.unreal_service.get_children_components_for_scene_component(
                parent=captures[0], include_all_descendants=False)
        ] if captures else [],
    }, ensure_ascii=False, default=str), flush=True)
    return component


def _camera_actor(game, entry):
    identifier = entry.get("actor_path") or entry.get("actor_name")
    return game.unreal_service.find_actor_by_name(
        actor_name=identifier,
        uclass="AActor",
    )


def _get_game_world(instance, config):
    """Start PIE for an editor launch, then return the live game world.

    A standalone launch (``EDITOR_LAUNCH_MODE: game``) has no editor world at
    all: asking for it asserts inside SPEAR, so the game world is fetched
    directly, exactly like ``tools/test_urdf_views.py`` does for ``--standalone``.
    """
    standalone = (
        str(getattr(config.SPEAR.INSTANCE, "EDITOR_LAUNCH_MODE", "editor")) == "game"
    )
    if str(config.SPEAR.LAUNCH_MODE) == "editor" and not standalone:
        editor = instance.get_editor(
            warm_up=False,
            wait_for_engine_idle=True,
            wait_for_engine_idle_max_time_seconds=ENGINE_IDLE_TIMEOUT_SECONDS,
            wait_for_engine_idle_log_interval_seconds=1.0,
        )
        with instance.begin_frame():
            level_editor_subsystem = editor.unreal_service.get_editor_subsystem(
                uclass="ULevelEditorSubsystem",
            )
            level_editor_subsystem.EditorRequestBeginPlay()
        # get_game() performs worker-thread world queries immediately after
        # this transaction, so leave the engine in the normal idle state.
        # ``single_step=True`` would set the frame state to
        # "request_begin_next_frame", which those queries reject with
        # "Unexpected frame state" (see docs/architecture.md section 4.1).
        with instance.end_frame():
            pass
    return instance.get_game(
        warm_up=False,
        wait_for_world_initialized=True,
        wait_for_world_initialized_max_time_seconds=30.0,
        wait_for_world_initialized_sleep_time_seconds=1.0,
        wait_for_engine_idle=True,
        wait_for_engine_idle_max_time_seconds=ENGINE_IDLE_TIMEOUT_SECONDS,
        wait_for_engine_idle_log_interval_seconds=1.0,
    )


#: SPEAR's own names for the three readback pipelines.  ``run_physics_sim.py``
#: carries the same table; it is duplicated rather than imported because the
#: tools are separate entry points and neither imports the other.
_BUFFERING_MODE_NAMES = {
    "single": "SingleBuffered",
    # SPEAR allocates the scene view extension that drives user scene textures
    # and the buffered staging copies for DoubleBuffered and TripleBuffered only.
    "double": "DoubleBuffered",
    "triple": "TripleBuffered",
}


def _write_capture(
    directory: Path | None,
    capture,
    width: int,
    height: int,
    writer: AsyncImageWriter | None = None,
) -> dict[str, object]:
    """Persist the raw readback and a previewable PNG when its shape is known.

    ``writer`` hands the PNG encode to a background thread.  The encode is
    ~22-39 ms of libpng deflate (``docs/render_budget.md`` 13.2), which is longer
    than a whole frame at this resolution, so on an ``--save-images async`` run
    the loop must not do it.  The ``.bin`` still goes out inline: it is a plain
    write of bytes we already own, and queuing it would only reorder two things
    that belong together.
    """
    if directory is None:
        return {"saved": False}
    directory.mkdir(parents=True, exist_ok=True)
    stem = directory / f"commit_{capture.commit_id:08d}"
    raw_path = stem.with_suffix(".bin")
    raw_path.write_bytes(capture.image)
    result: dict[str, object] = {
        "saved": True,
        "raw_path": str(raw_path),
    }
    expected_pixels = width * height
    if len(capture.image) not in {expected_pixels * 3, expected_pixels * 4}:
        result["png_error"] = (
            f"expected {expected_pixels * 3} or {expected_pixels * 4} bytes, "
            f"got {len(capture.image)}"
        )
        return result
    try:
        import cv2
        import numpy as np
    except ImportError as exc:
        result["png_error"] = f"OpenCV/numpy unavailable: {exc}"
        return result
    channels = len(capture.image) // expected_pixels
    image = np.frombuffer(capture.image, dtype=np.uint8).reshape(height, width, channels)
    png_path = stem.with_suffix(".png")
    if writer is not None:
        result["png_path"] = str(png_path)
        result["png_async"] = True
        result["writer_wait_ms"] = round(1000.0 * writer.submit(png_path, image), 3)
        return result
    if not cv2.imwrite(str(png_path), image):
        result["png_error"] = f"cv2.imwrite failed for {png_path}"
        return result
    result["png_path"] = str(png_path)
    return result


def pose_columns(physics: MujocoDriver) -> dict[str, object]:
    """The physical-evidence columns both frame loops put in a trace row.

    "The robot advances under physics" has to be checkable from numbers and not
    only from pixels, so every row carries the base pose, one wheel angle and the
    largest joint speed.  It is read straight out of ``mj_data``: both loops are
    single-threaded, and the value is taken *after* the last step of the frame, so
    it belongs to the commit the frame publishes.
    """
    base = physics.read_poses().get("base_link")
    wheel_joint = physics.model.joint("link_1_joint")
    return {
        "base_link_x": round(base.position_m[0], 6) if base else None,
        "base_link_y": round(base.position_m[1], 6) if base else None,
        "base_link_z": round(base.position_m[2], 6) if base else None,
        "base_link_qw": round(base.quaternion_wxyz[0], 6) if base else None,
        "base_link_qx": round(base.quaternion_wxyz[1], 6) if base else None,
        "base_link_qy": round(base.quaternion_wxyz[2], 6) if base else None,
        "base_link_qz": round(base.quaternion_wxyz[3], 6) if base else None,
        "wheel_1_angle": round(float(physics.data.qpos[physics.model.jnt_qposadr[
            wheel_joint.id]]), 6)
            if physics.model.njnt and wheel_joint is not None and wheel_joint.id >= 0 else None,
        "max_body_speed": round(float(max(abs(physics.data.qvel))), 6)
            if physics.data.qvel.size else 0.0,
    }


def log_captures(
    observations,
    *,
    save_dir: Path | None,
    width: int,
    height: int,
    writer: AsyncImageWriter | None = None,
    extra: dict[str, object] | None = None,
) -> None:
    """Save and announce every readback this frame produced.

    ``extra`` is merged into the JSON line, which is how the real-time loop
    attaches the *physics* timestamp of the commit the image belongs to instead
    of the wall clock at which it happened to be written.
    """
    for observation in observations:
        capture = observation.capture
        saved = _write_capture(save_dir, capture, width, height, writer=writer)
        print(json.dumps({
            "commit_id": capture.commit_id,
            "ue_frame_id": capture.ue_frame_id,
            "sensor_id": capture.sensor_id,
            "modality": capture.modality,
            "image_bytes": len(capture.image),
            "image_readback": True,
            **(extra or {}),
            **saved,
        }, ensure_ascii=False))


def require_drive_wheels_for_arena(arena_scene, drive_wheels) -> None:
    """Refuse ``--arena-scene`` without ``--drive-wheels``.

    ``PhysicsOptions`` -- and with it the arena, the drop list and the spawn --
    is only built under ``--drive-wheels``.  Without it the URDF stays welded to
    the world, so the arena would be discarded *after* being validated: the run
    looks correctly configured, starts, and shows a bare plane.  Measured on the
    interactive entry point; ``tools/run_physics_sim.py`` defaults the flag to
    6.0 and so cannot hit this.
    """
    if arena_scene is not None and drive_wheels is None:
        raise SystemExit(
            "--arena-scene needs --drive-wheels: the arena is only attached when "
            "MuJoCo drives the robot (free base + simplified collision).  Without "
            "it the URDF stays welded to the world and the arena is ignored.  "
            "Pass --drive-wheels 0 to stand still on the field")


def _viewer_display_reason() -> str | None:
    """Return why the MuJoCo viewer cannot come up here, or ``None`` if it can.

    ``mujoco.viewer.launch_passive`` does not fail politely.  With no display
    GLFW cannot initialise, MuJoCo's FatalError handler prints
    ``ERROR: could not initialize GLFW`` and exits(1) from C, so no
    ``try/except`` in this process ever sees an exception (measured
    2026-10-10).  The check therefore has to happen *before* the call, which is
    why this is a preflight rather than a ``try`` around ``open_viewer()``.

    A set ``DISPLAY`` is treated as usable on purpose: under ``xvfb-run`` the
    viewer really does open and ``sync()`` works, but the process can then hang
    at exit on ``X_GLXSwapBuffers``/``GLXBadDrawable``.  That case cannot be
    told apart cheaply here, so it is documented instead of guessed at
    (docs/urdf_workflow.md, "生成清单").
    """
    if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        return None
    return "neither DISPLAY nor WAYLAND_DISPLAY is set"


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser.

    Split out of ``main()`` so the offline suite can assert the defaults
    (notably ``--mujoco-viewer``, which is on) without launching Unreal.
    """
    # allow_abbrev is off so a flag that has been *removed* errors instead of
    # being silently swallowed as a prefix of a surviving one.  Measured: with
    # it on, `--no-arena` (deleted with pipeline/arena_scene.py) parses as
    # `--no-arena-scene-mirror-y` and quietly flips a mirror setting.
    parser = argparse.ArgumentParser(description="Run rm_sim_spear through SPEAR",
                                     allow_abbrev=False)
    parser.add_argument("--user-config", type=Path, required=True)
    parser.add_argument(
        "--plan",
        type=Path,
        default=Path("generated/urdf/总装/scene_binding_plan.json"),
    )
    parser.add_argument(
        "--model",
        type=Path,
        default=Path("generated/urdf/总装/mujoco.urdf"),
    )
    parser.add_argument("--frames", type=int, default=10)
    parser.add_argument("--steps-per-frame", type=int, default=1)
    parser.add_argument("--width", type=int, default=512)
    parser.add_argument("--height", type=int, default=512)
    parser.add_argument("--sensor-id", default="front_camera")
    parser.add_argument("--modality", default="rgb")
    parser.add_argument("--save-dir", type=Path)
    parser.add_argument(
        "--buffering", choices=("single", "double", "triple"), default="single",
        help="readback pipeline.  single flushes and waits inside end_frame every "
             "frame (SPEAR's default and this tool's historical behaviour); "
             "double enqueues then reads the same frame without a flush; triple "
             "is fully pipelined, so no iteration waits on the GPU.  Measured on "
             "the sibling tool: at 1440x1080 single 108.5 ms -> triple 51.2 ms; "
             "at 512x384 the engine frame period (~19 ms) dominates and the gap "
             "is smaller.  triple/double need the priming that "
             "Coordinator.reset() performs, which this tool now calls",
    )
    parser.add_argument(
        "--save-images", choices=("none", "sync", "async"), default=None,
        help="async encodes PNGs on a writer thread (the loop only pays the "
             "queue hand-off), sync writes them inline, none skips saving. "
             "Default: none without --save-dir, else sync (this tool's "
             "historical behaviour).  PNG encode is ~22-39 ms/frame, which is "
             "why async exists",
    )
    parser.add_argument(
        "--no-readback", action="store_true",
        help="measurement flag: keep the capture transaction but skip the "
             "GPU-to-CPU copy (SPEAR's bReadPixelData), so frame_ms is "
             "render-only.  Saved images become meaningless",
    )
    parser.add_argument(
        "--no-capture", action="store_true",
        help="measurement flag: run the pose and camera transactions with no "
             "capture request and no readback at all, so the engine's own "
             "per-frame cost is separable from the scene capture",
    )
    parser.add_argument(
        "--pose-every", type=int, default=1, metavar="N",
        help="apply the link poses on iterations 1, N+1, 2N+1, ... (default 1 = "
             "every frame).  Writing an actor transform per frame costs the "
             "engine frame ~+10.6 ms whatever the calling convention, so N=2 is "
             "the throughput lever when the camera is not what is being tested",
    )
    parser.add_argument(
        "--sync-pose", action="store_true",
        help="apply poses with direct (blocking) calls instead of send_async. "
             "Measured to be the same speed either way; it is a semantics "
             "switch, not a performance one",
    )
    parser.add_argument(
        "--print-engine-frame-time", action="store_true",
        help="ask the capture component to log its own average frame interval "
             "every 100 frames: the engine frame rate without the Python loop",
    )
    parser.add_argument(
        "--console-command", action="append", default=[], dest="console_commands",
        metavar="CMD",
        help="execute this UE console command on iteration --console-command-at "
             "(repeatable).  This is how the engine's own frame breakdown is "
             "pulled into the log, e.g. "
             "--console-command 'stat dumpframe -ms=0.2 -depth=8'",
    )
    parser.add_argument(
        "--console-command-at", type=int, default=3, metavar="N",
        help="iteration that runs --console-command (default 3, i.e. after the "
             "scene has settled)",
    )
    parser.add_argument(
        "--standalone", action="store_true",
        help="pass -game to UnrealEditor: no editor viewport and no PIE world",
    )
    parser.add_argument(
        "--low-vram", action="store_true",
        help="apply the -ini:Engine:[SystemSettings] preset while config loads",
    )
    parser.add_argument(
        "--trace", type=Path,
        help="write one CSV row per frame with the MuJoCo body poses that were pushed",
    )
    parser.add_argument(
        "--drive-wheels", type=float,
        help="wheel velocity command in rad/s; enables the free base, the ground "
             "plane and the simplified collision model (the URDF alone is welded to world)",
    )
    parser.add_argument(
        "--drive-joints",
        default="link_1_joint,link_2_joint,link_3_joint,link_4_joint",
        help="joints exposed as velocity actuators when --drive-wheels is used",
    )
    parser.add_argument("--joint-damping", type=float, default=2.0)
    parser.add_argument(
        "--shell-bodies", default=",".join(DEFAULT_SHELL_BODIES),
        help="bodies that additionally get one box collider (their mesh AABB) on "
             "top of the four wheel cylinders.  Keep it to bodies whose AABB stays "
             "above the wheels: including link_5/link_7 makes the robot rest on the "
             "gimbal.  Empty string keeps only the wheels",
    )
    parser.add_argument(
        "--arena-scene", type=Path, default=None,
        help="the MJCF world exported by the Blender blender_mujoco_terrain "
             "addon.  Opt-in by path; there is no default for somebody else's "
             "export.  See docs/rmuc26_asset_review.md for the two traps in "
             "that format",
    )
    parser.add_argument(
        "--arena-scene-mirror-y", action=argparse.BooleanOptionalAction,
        default=False,
        help="negate y while importing --arena-scene (default off).  The addon "
             "does export the level reflected in y relative to Unreal, but the "
             "pose bridge already applies that same reflection, so the file is "
             "already in the frame the bridge wants; mirroring it here negates y "
             "a second time.  Run tools/check_arena_scene.py on a new export "
             "instead of assuming -- it reports which setting that file needs",
    )
    parser.add_argument(
        "--arena-scene-drop", action="append", default=[], metavar="GEOM",
        help="delete this geom from --arena-scene; repeatable.  The addon "
             "approximates every plain 'extra collider' by a single convex hull, "
             "and one of those can cover the whole field",
    )
    parser.add_argument(
        "--arena-scene-spawn-m", type=float, nargs=3, default=None,
        metavar=("X", "Y", "Z"),
        help="where the robot starts, in the coordinates of --arena-scene.  The "
             "export has no spawn block, so this cannot be defaulted.  Required "
             "with --arena-scene",
    )
    parser.add_argument(
        "--world-offset-cm", type=float, nargs=3, default=None,
        metavar=("X", "Y", "Z"),
        help="place the MuJoCo origin inside the level.  Without --arena-scene "
             "the default is 0 0 -140, which is where the level's floor sits "
             "(measured, see docs/rendering.md section 10).  With --arena-scene "
             "it is required: the export carries its own origin, so no default "
             "is meaningful -- tools/check_arena_scene.py computes the real value",
    )
    parser.add_argument(
        "--forever", action="store_true",
        help="loop until interrupted instead of stopping after --frames; this is "
             "the interactive editor mode (the PIE world is left paused when the "
             "loop stops, so the picture freezes even though the editor stays live)",
    )
    parser.add_argument("--physics-timestep", type=float, default=0.001)
    parser.add_argument(
        "--metadata-component",
        default="rm_sim_spear_readback_metadata",
        help="camera component path/name when it is already in the Blueprint",
    )
    parser.add_argument(
        "--mujoco-viewer", action=argparse.BooleanOptionalAction, default=True,
        help="open mujoco.viewer.launch_passive next to the UE loop and sync it "
             "once per frame, so the physics can be watched -- and bodies "
             "dragged -- alongside the rendered image.  ON BY DEFAULT, because "
             "this is the interactive entry point and the viewer is where the "
             "collision model is visible.  Headless runs must pass "
             "--no-mujoco-viewer: with no DISPLAY the viewer exits the process "
             "from C (uncatchable), and under xvfb it opens but can hang at "
             "exit",
    )
    return parser


@dataclass
class SimRun:
    """Everything a frame loop needs, built before either loop starts.

    Splitting this out of ``main()`` is what lets ``tools/run_spear_realtime.py``
    run a *different* loop over the *same* Unreal bootstrap.  Copying the
    bootstrap instead would drift: it is ~250 lines of sequencing that only works
    in one order (see the comments in :func:`prepare`).
    """

    args: argparse.Namespace
    game: object
    physics: MujocoDriver
    renderer: SpearRenderPort
    coordinator: Coordinator
    control: tuple[float, ...]


def prepare(args: argparse.Namespace, parser: argparse.ArgumentParser) -> SimRun:
    """Validate the command line and bring up Unreal + MuJoCo + the render port.

    Returns with the SPEAR instance in its normal idle state, the game world
    paused, the capture pipeline initialized and primed, and the robot at its
    initial state.  Nothing here has run a simulation frame yet.
    """
    if args.frames < 1:
        parser.error("--frames must be positive (or use --forever)")
    if args.forever:
        # --frames is meaningless in this mode; keep the trace bounded instead.
        args.frames = None
    if args.width < 1 or args.height < 1:
        parser.error("--width and --height must be positive")

    if not args.plan.is_file():
        parser.error(f"binding plan does not exist: {args.plan}")
    if not args.model.is_file():
        parser.error(f"MuJoCo URDF does not exist: {args.model}")
    print(f"[prepare] binding plan: {args.plan}")
    print(f"[prepare] MuJoCo URDF: {args.model}")
    if args.save_dir is None:
        print("[capture] --save-dir 未指定，图像只回读到内存，不会保存文件")

    plan = load_plan(args.plan)
    config = spear.get_config(user_config_files=[str(args.user_config.resolve())])
    config.defrost()
    if args.standalone:
        config.SPEAR.INSTANCE.EDITOR_LAUNCH_MODE = "game"
    if args.low_vram:
        for key, value in low_vram_ini_args().items():
            config.SPEAR.INSTANCE.COMMAND_LINE_ARGS[key] = value
    config.freeze()
    spear.configure_system(config=config)
    instance = spear.Instance(config=config)
    game = _get_game_world(instance, config)

    capture_components = {}
    with instance.begin_frame():
        link_actors = apply_scene_binding_plan(
            game,
            plan,
            capture_components=capture_components,
        )
        camera_entry = plan.get("camera")
        if camera_entry is None:
            raise RuntimeError("binding plan has no camera")
        camera = _camera_actor(game, camera_entry)
        capture_component = capture_components["camera"]
        viewport_desc = game.viewport_service.get_current_viewport_desc()
        game.viewport_service.align_camera_with_viewport(
            camera_sensor=camera,
            camera_components=capture_component,
            viewport_desc=viewport_desc,
            widths=args.width,
            heights=args.height,
            post_processing_components=capture_component,
        )
        # apply_scene_binding_plan() deliberately hands back the capture
        # component uninitialized (it binds with initialize=False), and the
        # read_pixels/enqueue_copy SpFuncs are only registered by Initialize().
        # Order matters, exactly as upstream documents it: align the projection
        # first so the render target is created at the final resolution, then
        # Initialize(), then let SPEAR discover the functions.
        #
        # BufferingMode decides which RHI readbacks Initialize() allocates, so it
        # has to be set *before* this call and cannot be changed afterwards.  The
        # two measurement flags go here with it so every path gets one pipeline.
        capture_component.BufferingMode = _BUFFERING_MODE_NAMES[args.buffering]
        if args.print_engine_frame_time:
            capture_component.bPrintFrameTimeEveryFrame = True
        if args.no_readback:
            # Developer flag from SPEAR: keeps the returned bundle's shape but
            # skips the GPU-to-CPU copy, which is how the render cost is
            # measured alone.
            capture_component.bReadPixelData = False
        capture_component.Initialize()
        if not getattr(capture_component, "_initialized_sp_funcs", False):
            capture_component.initialize_sp_funcs()
        metadata_component = _find_metadata_component(
            game,
            camera,
            args.metadata_component,
        )
        # Drive the component's own lifecycle, exactly like
        # capture_component.Initialize() above: it attaches its inner
        # SpFuncComponent (SPEAR resolves SpFuncs by walking AttachChildren) and
        # registers the four metadata SpFuncs.  Doing it from Python instead of
        # relying on BeginPlay() is what makes a runtime-created component work.
        metadata_component.Initialize()
        # get_unreal_object() resolves the class default object through a
        # game-thread entry point, so the handle has to be built here rather
        # than after the transaction; SetGamePaused() itself is called from
        # inside SpearRenderPort's own transactions.
        gameplay_statics = game.get_unreal_object(uclass="UGameplayStatics")
    with instance.end_frame():
        pass
    # initialize_sp_funcs() is itself a game-thread entry point -- SPEAR only
    # accepts those in "with begin_frame()" or "with end_frame()" blocks, so it
    # needs a transaction (calling it bare leaves the frame state at "idle" and
    # asserts).
    with instance.begin_frame():
        metadata_component.initialize_sp_funcs()
    with instance.end_frame():
        pass
    required_metadata_funcs = {
        "bind_frame_metadata",
        "enqueue_copy_metadata",
        "readback_metadata",
        "reset_metadata",
    }
    available_metadata_funcs = set(getattr(metadata_component, "_sp_func_names", ()) or ())
    print(json.dumps({
        "event": "metadata_sp_funcs",
        "available": sorted(available_metadata_funcs),
    }, ensure_ascii=False), flush=True)
    if not required_metadata_funcs.issubset(available_metadata_funcs):
        missing = sorted(required_metadata_funcs - available_metadata_funcs)
        raise RuntimeError(
            "metadata component is not active; add "
            "RmSimSpearReadbackMetadataComponent to the camera Blueprint "
            f"(missing SpFuncs: {missing})"
        )
    print("[scene] armor/link/camera binding complete")
    print("[capture] USpSceneCaptureComponent2D metadata callbacks ready")

    metadata = SpearMetadataCallbacks(
        metadata_component,
        sensor_id=args.sensor_id,
        modality=args.modality,
    )
    def set_game_paused(paused: bool) -> None:
        gameplay_statics.SetGamePaused(bPaused=paused)

    wheel_joints = tuple(name for name in args.drive_joints.split(",") if name)
    shell_bodies = tuple(name for name in args.shell_bodies.split(",") if name)

    arena_scene = resolve_arena_scene(args.arena_scene)
    world_offset_cm = resolve_world_offset_cm(args.world_offset_cm, arena_scene)
    if arena_scene is not None:
        require_drive_wheels_for_arena(arena_scene, args.drive_wheels)
        if args.arena_scene_spawn_m is None:
            raise SystemExit(
                "--arena-scene is somebody else's export and carries no spawn "
                "block, so --arena-scene-spawn-m X Y Z is required (in the "
                "scene's own coordinates)")
        if args.world_offset_cm is None:
            raise SystemExit(
                "--arena-scene carries its own origin, so --world-offset-cm is "
                "required: without it the pose bridge puts the robot at the "
                "scene's origin, which is 16.5 m from where Unreal draws the "
                "level.  Run tools/check_arena_scene.py to get the value")
        root_pos_m = tuple(float(value) for value in args.arena_scene_spawn_m)
    else:
        root_pos_m = (0.0, 0.0, 0.0)
    pose_sync = make_scene_pose_synchronizer(
        link_actors, spear.math, plan=plan, world_offset_cm=world_offset_cm,
        use_send_async=not args.sync_pose,
    )
    # Every pose is applied as an absolute world location, and the imported
    # anchors are *attached* to their URDF parent, so a child posed before its
    # parent is dragged by the parent's same-frame move.  The error is one frame
    # of parent travel: sub-millimetre at the lockstep cadence and centimetres in
    # a real-time run, where it reads as the armor plates having come loose.  The
    # order therefore has to come from the plan (make_scene_pose_synchronizer
    # enforces that); this line is what makes it answerable from a run's own log.
    _pose_order = list(pose_sync.order or ())
    _parents = {
        str(entry.get("name")): entry.get("parent")
        for entry in plan.get("links", [])
        if isinstance(entry, dict) and entry.get("name")
    }
    _rank = {name: index for index, name in enumerate(_pose_order)}
    print(json.dumps({
        "event": "pose_order",
        "links": len(_pose_order),
        "order": _pose_order,
        "posed_after_own_parent": [
            name for name, parent in _parents.items()
            if parent in _rank and name in _rank and _rank[parent] > _rank[name]
        ],
        "note": "empty posed_after_own_parent means every child was posed after "
                "its parent, which is what keeps an attached armor plate rigid "
                "instead of one frame behind the chassis",
    }, ensure_ascii=False), flush=True)
    if args.pose_every < 1:
        raise SystemExit("--pose-every must be at least 1")

    # --pose-every is applied by wrapping the applier rather than by skipping
    # commits: the transaction still has to run every iteration (it is the frame
    # the capture belongs to), only the actor writes are skipped.  See
    # docs/render_budget.md -- writing the transforms is ~+10.6 ms of engine
    # frame on its own.
    _pose_frames = count(1)
    _pose_sync_apply = pose_sync.apply_snapshot

    def apply_snapshot(snapshot) -> None:
        frame = next(_pose_frames)
        if pose_due(frame, args.pose_every):
            _pose_sync_apply(snapshot)

    physics_options = None
    if args.drive_wheels is not None:
        physics_options = PhysicsOptions(
            free_base=True,
            driven_joints=wheel_joints,
            floor=arena_scene is None,
            joint_damping=args.joint_damping,
            simple_collision=True,
            shell_bodies=shell_bodies,
            timestep=args.physics_timestep,
            arena_scene=arena_scene,
            arena_scene_mirror_y=args.arena_scene_mirror_y,
            arena_scene_drop_geoms=tuple(args.arena_scene_drop),
            root_pos_m=root_pos_m,
        )
    physics = MujocoDriver.from_xml_path(
        args.model, args.steps_per_frame, physics=physics_options)
    if args.mujoco_viewer:
        reason = _viewer_display_reason()
        if reason is not None:
            # Deliberately fatal rather than "warn and continue": the whole
            # point of the default is that the window shows up, so a silent
            # downgrade would hide the very thing this flag exists for.
            raise SystemExit(
                f"--mujoco-viewer is on by default, but {reason}; "
                "headless runs must pass --no-mujoco-viewer"
            )
        physics.open_viewer()
        print(json.dumps({"event": "mujoco_viewer", "opened": True},
                         ensure_ascii=False), flush=True)
    renderer = SpearRenderPort(
        instance=instance,
        capture_component=capture_component,
        apply_snapshot=apply_snapshot,
        set_game_paused=set_game_paused,
        readback_metadata=metadata.readback_metadata,
        bind_frame_metadata=metadata.bind_frame_metadata,
        metadata_enqueue_copy=metadata.enqueue_copy_metadata,
        metadata_reset=metadata.reset,
        on_reset=pose_sync.reset,
        sensor_id=args.sensor_id,
        modality=args.modality,
        buffering_mode=_BUFFERING_MODE_NAMES[args.buffering],
        capture_enabled=not args.no_capture,
    )
    coordinator = Coordinator(
        physics,
        renderer,
        capture_streams=((args.sensor_id, args.modality),),
    )
    # No explicit coordinator.reset() here: Coordinator.__init__ already calls
    # it, and its reset() ends by priming a buffered renderer.  A second reset
    # after that raises -- the port refuses to re-reset a primed buffer without a
    # capture_reset hook, because it cannot flush SPEAR's GPU readback queue
    # itself.  Measured: the redundant call is what aborted a real run.

    control = (0.0,) * physics.model.nu
    if physics_options is not None and args.drive_wheels is not None:
        control = (float(args.drive_wheels),) * physics.model.nu
        print(json.dumps({
            "event": "physics",
            "free_base": True,
            # Not the constant it used to be: "floor" said True even with an
            # arena, which is exactly the case where there is no plane floor.
            # A log alone should answer "which world did this run stand on".
            "floor": arena_scene is None,
            "simple_collision": True,
            "shell_bodies": list(shell_bodies),
            "arena_scene": None if arena_scene is None else str(arena_scene),
            "arena_scene_mirror_y": bool(args.arena_scene_mirror_y),
            "arena_scene_drop_geoms": list(args.arena_scene_drop),
            "world_offset_cm": list(world_offset_cm),
            "driven_joints": list(wheel_joints),
            "wheel_speed_rad_s": args.drive_wheels,
            "nq": physics.model.nq,
            "nv": physics.model.nv,
            "nu": physics.model.nu,
        }, ensure_ascii=False), flush=True)
    return SimRun(
        args=args,
        game=game,
        physics=physics,
        renderer=renderer,
        coordinator=coordinator,
        control=control,
    )


def main() -> None:
    """The lockstep loop: one physics batch, one commit, one render per frame."""
    parser = build_parser()
    args = parser.parse_args()
    run = prepare(args, parser)
    # Local aliases: the loop below is the historical one and is deliberately
    # left word-for-word, so the two entry points can be diffed by eye.
    args = run.args
    game = run.game
    physics = run.physics
    renderer = run.renderer
    coordinator = run.coordinator
    control = run.control
    trace_rows = []
    frame_times: list[float] = []
    completed = 0
    if args.save_images is None:
        # Preserve the historical behaviour: saving happened only when a
        # directory was given, and it happened inline.
        args.save_images = "sync" if args.save_dir is not None else "none"
    image_writer = (AsyncImageWriter()
                    if args.save_images == "async" and args.save_dir is not None
                    else None)
    frames = count(1) if args.frames is None else range(1, args.frames + 1)
    try:
        for frame_index in frames:
            if args.mujoco_viewer and not physics.viewer_running():
                # Closing the viewer window is the operator saying stop -- the
                # same contract tools/run_physics_sim.py gives its --interactive
                # window, so there is no second thing to learn.
                print(json.dumps({"event": "mujoco_viewer", "opened": False,
                                  "stopped_at": frame_index - 1},
                                 ensure_ascii=False), flush=True)
                break
            if args.console_commands and frame_index == args.console_command_at:
                for command in args.console_commands:
                    game.unreal_service.execute_console_command(command=command)
            frame_start = time.perf_counter()
            physics_start = time.perf_counter()
            result = coordinator.step(control)
            physics_ms = 1000.0 * (time.perf_counter() - physics_start)
            viewer_ms = 0.0
            if args.mujoco_viewer:
                # Same pattern as SPEAR's examples/mujoco_interop and as
                # tools/run_physics_sim.py: one sync() per iteration, right
                # after the physics step.  A body dragged in the window writes
                # into mj_data, so the next frame's poses already carry it and
                # UE mirrors it with no extra plumbing.
                viewer_start = time.perf_counter()
                physics.sync_viewer()
                viewer_ms = 1000.0 * (time.perf_counter() - viewer_start)
            # Record what the simulation actually did, so "the robot advances
            # under physics" is checkable from numbers and not only from pixels.
            frame_ms = 1000.0 * (time.perf_counter() - frame_start)
            frame_times.append(frame_ms)
            timing = renderer.last_timing
            row = {
                "frame": frame_index + 1,
                "sim_time_s": round(physics.data.time, 6),
                # The breakdown that makes "is this the readback or the engine
                # frame?" answerable.  physics_ms here is the whole coordinator
                # step (step + snapshot + the UE transaction); the port's own
                # numbers split that transaction further.
                "frame_ms": round(frame_ms, 3),
                "physics_ms": round(physics_ms, 3),
                "viewer_ms": round(viewer_ms, 3),
                "begin_ms": round(timing.get("begin_ms", 0.0), 3),
                "end_ms": round(timing.get("end_ms", 0.0), 3),
                "apply_ms": round(timing.get("apply_ms", 0.0), 3),
                "read_ms": round(timing.get("read_ms", 0.0), 3),
                "enqueue_ms": round(timing.get("enqueue_ms", 0.0), 3),
                **pose_columns(physics),
            }
            if args.trace is not None:
                trace_rows.append(row)
            log_captures(
                result.observations,
                save_dir=args.save_dir if args.save_images != "none" else None,
                width=args.width,
                height=args.height,
                writer=image_writer,
            )
            completed = frame_index
    except KeyboardInterrupt:
        pass
    finally:
        # launch_passive() owns a daemon thread and a window; close it here so
        # a window cannot outlive the loop it was mirroring.  instance.close()
        # is deliberately still not called -- the editor is left standing.
        physics.close_viewer()
        if image_writer is not None:
            image_writer.close()
            print(json.dumps({"event": "image_writer", **image_writer.summary()},
                             ensure_ascii=False), flush=True)
    if frame_times:
        # Median, not mean: the first frames carry the shader/pipeline warm-up
        # and a mean would make every A/B depend on how long the run was.
        med = statistics.median(frame_times)
        print(json.dumps({
            "event": "frame_timing",
            "frames": len(frame_times),
            "buffering": args.buffering,
            "capture": not args.no_capture,
            "readback": not args.no_readback,
            "pose_every": args.pose_every,
            "frame_ms_median": round(med, 3),
            "frame_ms_max": round(max(frame_times), 3),
            "fps_median": round(1000.0 / med, 2) if med > 0 else None,
            "note": "median over all frames including warm-up; compare like with "
                    "like and use --frames 60 for anything you intend to quote",
        }, ensure_ascii=False), flush=True)
    print(json.dumps({
        "event": "loop_done",
        "frames": completed,
        "paused_at_exit": True,
        "note": "the UE game world is left paused at the last commit, so the "
                "simulation picture freezes while the editor stays interactive; "
                "use --forever to keep stepping until you interrupt",
    }, ensure_ascii=False), flush=True)
    if args.trace is not None and trace_rows:
        args.trace.parent.mkdir(parents=True, exist_ok=True)
        with args.trace.open("w", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(trace_rows[0]))
            writer.writeheader()
            writer.writerows(trace_rows)
        print(json.dumps({"trace": str(args.trace), "rows": len(trace_rows)}, ensure_ascii=False),
              flush=True)


if __name__ == "__main__":
    main()
