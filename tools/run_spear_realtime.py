"""Run the same MuJoCo + UE/SPEAR setup as ``run_spear_sim.py`` in real time.

Same command line, same Unreal bootstrap, same SPEAR transaction -- the **only**
difference is the loop:

* **Physics is paced to the wall clock, 1:1.**  One real second of wall time buys
  one second of simulated time, and the deadline is absolute, so the simulation
  neither drifts below real time nor runs ahead of it.  This is *not* "use the
  system clock as simulation time": the wall clock only ever decides *how many*
  ``mj_step`` calls are due.  ``mj_data.time`` is still the clock, and every
  commit's ``sim_time_ns`` still comes from MuJoCo ([D2](../docs/decisions.md)).
* **Rendering is best effort and always takes the newest state.**  The loop
  catches the physics up to *now*, freezes that state into one commit
  (``Coordinator.publish``) and pushes it through the transaction
  (``Coordinator.render``).  The engine frame rate therefore changes nothing
  about the physics: a 70 ms transaction costs 70 ms of simulated time, which the
  next iteration pays in MuJoCo steps, not in lost fidelity -- the batch is the
  same ``mj_step`` sequence either way.
* **The timestamp on a frame is the physics timestamp.**  Each readback line
  carries the ``sim_time`` of the commit it belongs to, never the wall-clock
  instant at which the write happened.

What this loop is *not*: a free-running physics thread.  Physics does not advance
*during* the UE transaction.  It does not need to -- the state sampled at the top
of the next iteration is the state at wall-clock *now* either way, because the
catch-up is unbounded and the render is the only consumer.  A thread would add a
shared-``mj_data`` race with the MuJoCo viewer's drag support for no observable
difference in the rendered stream.

Use ``--forever`` for what this mode is for: a real-time run that stops when you
close the viewer window (or with Ctrl-C).
"""

from __future__ import annotations

import csv
from itertools import count
import importlib.util
import json
from pathlib import Path
import statistics
import sys
import time

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from rm_sim_spear.image_writer import AsyncImageWriter  # noqa: E402
from rm_sim_spear.realtime import RealtimePacer, advance_to_wall_clock  # noqa: E402


def load_lockstep_tool():
    """Import ``tools/run_spear_sim.py`` for its parser and its Unreal bootstrap.

    Loaded by path, the same way ``tests/test_run_spear_sim_cli.py`` loads it,
    because ``tools/`` is a directory of scripts and not a package.  The point is
    to share :func:`prepare` rather than copy it: it is ~250 lines of Unreal
    sequencing (PIE startup, component initialization, metadata SpFuncs, the
    priming reset) that only works in one order.

    The module has to be registered in ``sys.modules`` *before* it executes:
    ``run_spear_sim.SimRun`` is a dataclass, and ``dataclasses`` resolves
    ``cls.__module__`` through ``sys.modules`` -- without the registration the
    exec raises ``AttributeError: 'NoneType' object has no attribute '__dict__'``
    from inside ``dataclasses.py``, which says nothing about the real cause.
    """
    path = Path(__file__).resolve().with_name("run_spear_sim.py")
    spec = importlib.util.spec_from_file_location("rm_sim_spear_lockstep_tool", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load the lockstep tool at {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def build_parser():
    """The lockstep tool's parser, unchanged.

    Real-time mode differs in the *loop* and in nothing else, so it deliberately
    adds no flag of its own -- and a test asserts the two command lines are
    identical, which is the only thing stopping this entry point from slowly
    growing a dialect of its own.
    """
    return load_lockstep_tool().build_parser()


def main() -> None:
    base = load_lockstep_tool()
    parser = build_parser()
    args = parser.parse_args()
    run = base.prepare(args, parser)
    args = run.args
    game = run.game
    physics = run.physics
    renderer = run.renderer
    coordinator = run.coordinator
    control = run.control

    # One physics.step() is steps_per_frame MuJoCo substeps, and that product --
    # not the model timestep alone -- is this loop's step quantum.
    period_s = physics.steps_per_frame * float(physics.model.opt.timestep)
    pacer = RealtimePacer(period_s)
    if args.save_images is None:
        args.save_images = "sync" if args.save_dir is not None else "none"
    image_writer = (AsyncImageWriter()
                    if args.save_images == "async" and args.save_dir is not None
                    else None)
    frames = count(1) if args.frames is None else range(1, args.frames + 1)
    print(json.dumps({
        "event": "realtime_pacing",
        "step_period_ms": round(1000.0 * period_s, 6),
        "steps_per_frame": physics.steps_per_frame,
        "timestep_s": float(physics.model.opt.timestep),
        "note": "physics is stepped to the wall clock's deadline (1 real second = "
                "1 simulated second); the renderer runs at whatever rate it can, "
                "and every frame carries the sim_time of the physics commit it "
                "sampled",
    }, ensure_ascii=False), flush=True)

    trace_rows: list[dict[str, object]] = []
    frame_times: list[float] = []
    behind_samples: list[float] = []
    # Pacing evidence is taken *after* the catch-up and before the render: the
    # final render's own duration is not pacing error, and including it would
    # make the ratio look like 0.98 on a run that is in fact exact.
    caught_up_wall_s = 0.0
    catches_up = True
    step_total = 0
    completed = 0
    pacer.restart()
    try:
        for frame_index in frames:
            if args.mujoco_viewer and not physics.viewer_running():
                print(json.dumps({"event": "mujoco_viewer", "opened": False,
                                  "stopped_at": frame_index - 1},
                                 ensure_ascii=False), flush=True)
                break
            if args.console_commands and frame_index == args.console_command_at:
                for command in args.console_commands:
                    game.unreal_service.execute_console_command(command=command)
            frame_start = time.perf_counter()
            # Behind the deadline *before* catching up: the previous frame's
            # render time.  That is the structural latency of "render the newest
            # physics", not a failure -- the sim cannot be newer than the moment
            # it is sampled.
            behind_ms = 1000.0 * pacer.behind_s(physics.data.time)
            steps_start = time.perf_counter()
            steps = advance_to_wall_clock(physics, pacer, control)
            steps_ms = 1000.0 * (time.perf_counter() - steps_start)
            # The residual after catching up is the real pacing error: it must
            # stay under one step period, whatever the frame rate does.
            residual_ms = 1000.0 * pacer.behind_s(physics.data.time)
            caught_up_wall_s = pacer.elapsed_s()
            snapshot = coordinator.publish()
            viewer_ms = 0.0
            if args.mujoco_viewer:
                # One sync() per iteration, exactly like the lockstep tool and
                # SPEAR's own mujoco_interop example.  A body dragged in the
                # window writes into mj_data, so the *next* commit carries it.
                viewer_start = time.perf_counter()
                physics.sync_viewer()
                viewer_ms = 1000.0 * (time.perf_counter() - viewer_start)
            render_start = time.perf_counter()
            observations = coordinator.render(snapshot)
            render_ms = 1000.0 * (time.perf_counter() - render_start)
            frame_ms = 1000.0 * (time.perf_counter() - frame_start)
            frame_times.append(frame_ms)
            behind_samples.append(behind_ms)
            step_total += steps
            timing = renderer.last_timing
            row = {
                "frame": frame_index,
                # The physics timestamp is the only timestamp in this row.
                "sim_time_s": round(snapshot.commit.sim_time_ns / 1_000_000_000, 6),
                "sim_step": snapshot.commit.physics_step,
                "steps": steps,
                "wall_s": round(caught_up_wall_s, 6),
                "behind_ms": round(behind_ms, 3),
                "residual_ms": round(residual_ms, 3),
                "frame_ms": round(frame_ms, 3),
                "steps_ms": round(steps_ms, 3),
                "render_ms": round(render_ms, 3),
                "viewer_ms": round(viewer_ms, 3),
                "begin_ms": round(timing.get("begin_ms", 0.0), 3),
                "end_ms": round(timing.get("end_ms", 0.0), 3),
                "apply_ms": round(timing.get("apply_ms", 0.0), 3),
                "read_ms": round(timing.get("read_ms", 0.0), 3),
                "enqueue_ms": round(timing.get("enqueue_ms", 0.0), 3),
                **base.pose_columns(physics),
            }
            if args.trace is not None:
                trace_rows.append(row)
            base.log_captures(
                observations,
                save_dir=args.save_dir if args.save_images != "none" else None,
                width=args.width,
                height=args.height,
                writer=image_writer,
                extra={
                    "sim_time_ns": snapshot.commit.sim_time_ns,
                    "sim_tick": snapshot.commit.sim_tick,
                    "wall_s": round(caught_up_wall_s, 6),
                },
            )
            completed = frame_index
    except KeyboardInterrupt:
        pass
    finally:
        physics.close_viewer()
        if image_writer is not None:
            image_writer.close()
            print(json.dumps({"event": "image_writer", **image_writer.summary()},
                             ensure_ascii=False), flush=True)
    if frame_times:
        med = statistics.median(frame_times)
        sim_s = float(physics.data.time)
        ratio = sim_s / caught_up_wall_s if caught_up_wall_s > 0.0 else None
        catches_up = ratio is not None and ratio > 0.99
        print(json.dumps({
            "event": "realtime_pacing_summary",
            "frames": len(frame_times),
            "sim_s": round(sim_s, 6),
            "wall_s": round(caught_up_wall_s, 6),
            "sim_per_wall": round(ratio, 6) if ratio is not None else None,
            "keeps_up": catches_up,
            "steps": step_total,
            "step_period_ms": round(1000.0 * period_s, 6),
            "frame_ms_median": round(med, 3),
            "frame_ms_max": round(max(frame_times), 3),
            "fps_median": round(1000.0 / med, 2) if med > 0 else None,
            "render_behind_ms_median": round(statistics.median(behind_samples), 3),
            "render_behind_ms_max": round(max(behind_samples), 3),
            "note": "sim_per_wall is taken after the last catch-up and before the "
                    "last render, so it measures pacing and not the final frame's "
                    "own duration; render_behind_ms is how old the newest state "
                    "was when the frame started, i.e. the previous frame's render "
                    "time, and is expected to be about frame_ms",
        }, ensure_ascii=False), flush=True)
        if not catches_up:
            print(json.dumps({
                "event": "realtime_behind",
                "sim_per_wall": round(ratio, 6) if ratio is not None else None,
                "note": "the simulation is falling behind the wall clock: the "
                        "physics alone (mj_step) is not keeping up with real "
                        "time, which no render setting can fix -- lower "
                        "--physics-timestep costs or simplify the collision model",
            }, ensure_ascii=False), flush=True)
    print(json.dumps({
        "event": "loop_done",
        "frames": completed,
        "paused_at_exit": True,
        "note": "the UE game world is left paused at the last commit, so the "
                "simulation picture freezes while the editor stays interactive",
    }, ensure_ascii=False), flush=True)
    if args.trace is not None and trace_rows:
        args.trace.parent.mkdir(parents=True, exist_ok=True)
        with args.trace.open("w", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(trace_rows[0]))
            writer.writeheader()
            writer.writerows(trace_rows)
        print(json.dumps({"trace": str(args.trace), "rows": len(trace_rows)},
                         ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
