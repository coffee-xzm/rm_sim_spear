#!/usr/bin/env python3
"""Prove a rigid GLB can become renderable geometry inside a running UE process.

This is the runtime half of ``tools/build_robot.py``: the build script writes
``*.rigid.glb`` without any ``.uasset`` and without a cook, and this probe
launches ``UnrealEditor -game``, calls ``URmSimRigidGlbLibrary.LoadRigidGlb``
for every link, spawns one ``AStaticMeshActor`` per link at the GLB's bind
transform, and saves one 512x512 frame.  Nothing is imported, saved or cooked.

The GLB is parsed here only to read each link's bind transform; that is data the
runtime loader will eventually return as well.  Keeping it in the probe avoids
growing the C++ surface before the asset format settles.

Usage:
    PYTHONPATH=. conda run -n spear-env python tools/probe_runtime_glb.py \
        --glb build/asset_test/总装/render/zongzhuang.rigid.glb \
        --output-dir /tmp/rm_runtime_glb
"""

from __future__ import annotations

import argparse
import json
import struct
import sys
import time
from pathlib import Path

import numpy as np
import spear

REPO_ROOT = Path(__file__).resolve().parent.parent
for path in (REPO_ROOT, REPO_ROOT/"tools"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import test_urdf_views as views  # noqa: E402
from rm_sim_spear.vram import low_vram_ini_args  # noqa: E402

__all__ = ["main"]

_JSON_CHUNK = 0x4E4F534A


def _read_glb_json(path: Path) -> dict:
    raw = path.read_bytes()
    length = struct.unpack_from("<III", raw, 0)[2]
    offset = 12
    while offset < length:
        chunk_length, chunk_type = struct.unpack_from("<II", raw, offset)
        offset += 8
        if chunk_type == _JSON_CHUNK:
            return json.loads(raw[offset:offset + chunk_length])
        offset += chunk_length
    raise ValueError(f"no JSON chunk in {path}")


def _local_matrix(node: dict) -> np.ndarray:
    if "matrix" in node:
        return np.asarray(node["matrix"], dtype=np.float64).reshape(4, 4).T
    x, y, z, w = node.get("rotation", [0.0, 0.0, 0.0, 1.0])
    rotation = np.array([
        [1.0 - 2.0*(y*y + z*z), 2.0*(x*y - z*w), 2.0*(x*z + y*w)],
        [2.0*(x*y + z*w), 1.0 - 2.0*(x*x + z*z), 2.0*(y*z - x*w)],
        [2.0*(x*z - y*w), 2.0*(y*z + x*w), 1.0 - 2.0*(x*x + y*y)],
    ])
    matrix = np.eye(4)
    matrix[:3, :3] = rotation
    matrix[:3, 3] = node.get("translation", [0.0, 0.0, 0.0])
    return matrix


def _glb_links(path: Path) -> list[dict]:
    """Return ``[{name, matrix}]`` for every node that carries a mesh."""
    document = _read_glb_json(path)
    nodes = document["nodes"]
    parent: dict[int, int] = {}
    for index, node in enumerate(nodes):
        for child in node.get("children", []):
            parent[child] = index

    def global_matrix(index: int) -> np.ndarray:
        matrix = _local_matrix(nodes[index])
        while index in parent:
            index = parent[index]
            matrix = _local_matrix(nodes[index]) @ matrix
        return matrix

    return [
        {"name": node["name"], "matrix": global_matrix(index)}
        for index, node in enumerate(nodes)
        if "mesh" in node
    ]


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--glb", type=Path, required=True, help="rigid-link GLB to load")
    parser.add_argument("--link", default="all",
                        help="link node to load, or 'all' (default) for the whole rig")
    parser.add_argument("--material", default="/Game/blender_for_ue5/Materials/metal.metal",
                        help="material asset path for the runtime meshes")
    parser.add_argument("--user-config", type=Path, default=REPO_ROOT/"tools/spear_user_config.yaml")
    parser.add_argument("--output-dir", type=Path, default=Path("/tmp/rm_runtime_glb"))
    parser.add_argument("--width", type=int, default=512)
    parser.add_argument("--height", type=int, default=512)
    parser.add_argument("--camera", type=float, nargs=3, default=(120.0, -120.0, 80.0),
                        metavar=("X", "Y", "Z"), help="camera position in UE cm")
    parser.add_argument("--target", type=float, nargs=3, default=(15.0, 25.0, 5.0),
                        metavar=("X", "Y", "Z"), help="look-at point in UE cm")
    parser.add_argument("--offset", type=float, nargs=3, default=(0.0, 0.0, 0.0),
                        metavar=("X", "Y", "Z"),
                        help="world offset in UE cm applied to every link (the run tools use "
                             "0 0 -140 to put the MuJoCo origin on the level floor)")
    parser.add_argument("--rpc-timeout-seconds", type=float, default=120.0,
                        help="SPEAR RPC timeout; building 13 meshes in one call exceeds the 2 s default")
    parser.add_argument("--low-vram", action="store_true",
                        help="apply the config-load-time Lumen/RT/VSM preset")
    parser.add_argument("--keep-open", action="store_true",
                        help="leave the UE process alive after the probe (default: close it)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    glb = args.glb.expanduser().resolve()
    if not glb.is_file():
        print(json.dumps({"event": "error", "error": f"missing GLB: {glb}"}, ensure_ascii=False),
              flush=True)
        return 2
    args.output_dir.mkdir(parents=True, exist_ok=True)
    links = _glb_links(glb)
    if args.link != "all":
        links = [link for link in links if link["name"] == args.link]
    if not links:
        print(json.dumps({"event": "error", "error": f"no such link: {args.link}"},
                         ensure_ascii=False), flush=True)
        return 2

    config = spear.get_config(user_config_files=[str(args.user_config.resolve())])
    config.defrost()
    # Standalone: no editor viewport and no PIE world. This is the "no cook"
    # shape; a packaged build uses the same C++ path.
    config.SPEAR.INSTANCE.EDITOR_LAUNCH_MODE = "game"
    config.SPEAR.INSTANCE.CLIENT_INTERNAL_TIMEOUT_SECONDS = float(args.rpc_timeout_seconds)
    if args.low_vram:
        for key, value in low_vram_ini_args().items():
            config.SPEAR.INSTANCE.COMMAND_LINE_ARGS[key] = value
    config.freeze()

    spear.configure_system(config=config)
    instance = spear.Instance(config=config)
    crashed = True
    try:
        game = views._get_game_world(instance, config)
        with instance.begin_frame():
            for pawn in game.unreal_service.find_actors_by_class(
                    uclass="ADefaultPawn", as_unreal_object=True):
                pawn.SetActorHiddenInGame(bNewHidden=True)

            library = game.get_unreal_object(uclass="URmSimRigidGlbLibrary")
            print(json.dumps({"event": "load_glb_call", "glb": str(glb),
                              "material": args.material}, ensure_ascii=False), flush=True)
            load_started = time.perf_counter()
            asset = library.LoadRigidGlb(GlbPath=str(glb), MaterialPath=args.material)
            load_s = time.perf_counter() - load_started
            print(json.dumps({"event": "load_glb_done", "asset": str(asset),
                              "load_s": round(load_s, 3)},
                             ensure_ascii=False), flush=True)
            if asset is None:
                print(json.dumps({"event": "error",
                                  "error": "LoadRigidGlb returned None (see UE log)"},
                                 ensure_ascii=False), flush=True)
                return 3
            names = asset.LinkNames.get()
            meshes = asset.Meshes.get()
            transforms = asset.BindTransforms.get()
            if len(names) != len(meshes) or len(names) != len(transforms):
                print(json.dumps({"event": "error", "error": "asset arrays disagree",
                                  "names": len(names), "meshes": len(meshes),
                                  "transforms": len(transforms)}, ensure_ascii=False), flush=True)
                return 3

            loaded = []
            total_triangles = 0
            total_vertices = 0
            for name, mesh, transform in zip(names, meshes, transforms):
                if args.link != "all" and name != args.link:
                    continue
                triangles = int(mesh.GetNumTriangles(LODIndex=0))
                vertices = int(mesh.GetNumVertices(LODIndex=0))
                total_triangles += triangles
                total_vertices += vertices
                actor = game.unreal_service.spawn_actor(
                    uclass="AStaticMeshActor",
                    spawn_parameters={"ObjectFlags": ["RF_Transient"]},
                )
                component = actor.StaticMeshComponent.get()
                component.SetMobility(NewMobility="Movable")
                component.SetStaticMesh(NewMesh=mesh)
                actor.K2_SetActorTransform(
                    NewTransform=transform,
                    bSweep=False,
                    bTeleport=True,
                )
                if any(args.offset):
                    location = views._actor_world_location(actor)
                    actor.K2_SetActorLocation(
                        NewLocation={"X": location[0] + args.offset[0],
                                     "Y": location[1] + args.offset[1],
                                     "Z": location[2] + args.offset[2]},
                        bSweep=False,
                        bTeleport=True,
                    )
                loaded.append({"name": name, "triangles": triangles})

            viewport_desc = game.viewport_service.get_current_viewport_desc()
            sensor, capture = views._spawn_main_view_sensor(
                game, viewport_desc, args.width, args.height
            )
            views._set_camera_look_at(sensor, position_cm=tuple(args.camera),
                                      target_cm=tuple(args.target))
        with instance.end_frame():
            pass

        views._warm_capture_history(instance, capture, 4)
        with instance.begin_frame():
            capture.bCaptureGpuNextRender = True
        with instance.end_frame(single_step=True):
            image = views._as_image(capture.read_pixels())

        view_name = f"runtime_{'all' if args.link == 'all' else args.link}"
        saved = views._save_single_frame(args.output_dir, 1, view_name, image)
        print(json.dumps({
            "event": "runtime_glb_loaded",
            "glb": str(glb),
            "links": loaded,
            "link_count": len(loaded),
            "triangles": total_triangles,
            "load_s": round(load_s, 3),
            "vertices": total_vertices,
            "image": saved.get(f"{view_name}_png"),
            "image_shape": list(image.shape),
            "packaged": False,
        }, ensure_ascii=False), flush=True)
        crashed = False
        return 0
    finally:
        if not args.keep_open:
            instance.close(force=crashed)


if __name__ == "__main__":
    raise SystemExit(main())
