#!/usr/bin/env python3
"""Build a runtime-loadable robot asset from a URDF in one command.

What it produces
----------------
``<out>/manifest.json``
    Engine-independent link/joint/mesh description.
``<out>/render/<robot>.rigid.glb``
    One node per link, one mesh per link, UE axes and metres.  A runtime
    consumer builds one static mesh per link; no editor import or cook.
``<out>/render/<robot>.skinned.glb``
    One skinned primitive plus a 13-bone rigid-weight skeleton.  This is the
    fast path for UE's skeletal renderer, but it needs an Interchange import
    (and therefore a cook), so it is optional.
``<out>/report.json``
    Sizes, triangle counts and the validation facts a caller needs.

Why one script
--------------
The existing pipeline exposed manifest generation, decimation and glTF export
as three commands, and the checked-in ``generated/urdf`` tree also carries
hand-edited overrides that a naive regeneration overwrites.  This tool writes
everything under ``--out`` and never touches ``generated/urdf`` or ``ue/Content``.

Packaging is explicitly *not* done here: the output is plain files on disk, so
the same directory works from an editor commandlet, from ``-game``, or from a
packaged executable that reads it at runtime.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pipeline.decimate_meshes import (
    DEFAULT_MAX_DEVIATION_PIXELS,
    DEFAULT_PIXEL_SIZE_M,
    DEFAULT_TRIS_PER_PIXEL,
    decimate_manifest,
)
from pipeline.gltf_skinned import build_skinned_gltf
from pipeline.rigid_glb import build_rigid_gltf
from pipeline.urdf_manifest import parse_urdf

__all__ = ["main"]


def _manifest_digest(manifest: dict[str, Any]) -> str:
    """Hash the structural facts, not the absolute paths.

    The digest is what ``rmsim run`` can compare against a cached build.  Paths
    are excluded because moving a robot directory must not invalidate its
    geometry; the mesh bytes are covered by their own size/mtime report today
    and will move into this digest when the cache lands.
    """
    structural = {
        "robot": manifest.get("robot"),
        "root_link": manifest.get("root_link"),
        "links": [
            {
                "name": link.get("name"),
                "visuals": [
                    {
                        "name": visual.get("name"),
                        "origin": visual.get("origin"),
                        "geometry": visual.get("geometry"),
                    }
                    for visual in link.get("visuals") or []
                ],
                "collisions": link.get("collisions"),
            }
            for link in manifest.get("links") or []
        ],
        "joints": manifest.get("joints"),
    }
    payload = json.dumps(structural, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("urdf", nargs="?", type=Path, help="source .urdf")
    parser.add_argument(
        "--from-manifest",
        type=Path,
        default=None,
        help="reuse an existing manifest instead of parsing the URDF",
    )
    parser.add_argument("--out", type=Path, required=True, help="output directory")
    parser.add_argument(
        "--robot-name", default=None, help="override the robot name used in file names"
    )
    parser.add_argument(
        "--decimate",
        action="store_true",
        help="decimate the source meshes before exporting (writes <out>/meshes)",
    )
    parser.add_argument(
        "--pixel-size-m", type=float, default=DEFAULT_PIXEL_SIZE_M,
        help="world size of one pixel at the reference render",
    )
    parser.add_argument(
        "--tris-per-pixel", type=float, default=DEFAULT_TRIS_PER_PIXEL,
        help="triangle budget per projected pixel",
    )
    parser.add_argument(
        "--max-deviation-pixels", type=float, default=DEFAULT_MAX_DEVIATION_PIXELS,
        help="deviation allowance in pixels",
    )
    parser.add_argument(
        "--rig",
        choices=("both", "rigid", "skinned"),
        default="both",
        help="which render artifact(s) to write; rigid is the no-cook path",
    )
    parser.add_argument(
        "--report", type=Path, default=None, help="report path (default <out>/report.json)"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if (args.urdf is None) == (args.from_manifest is None):
        parser.error("pass exactly one of URDF or --from-manifest")

    started = time.perf_counter()
    out = args.out
    out.mkdir(parents=True, exist_ok=True)

    if args.from_manifest is not None:
        manifest = json.loads(args.from_manifest.read_text(encoding="utf-8"))
        source = str(args.from_manifest)
        base_dir = args.from_manifest.parent
    else:
        manifest = parse_urdf(args.urdf)
        source = str(args.urdf)
        base_dir = args.urdf.parent

    robot = args.robot_name or manifest.get("robot") or "robot"
    print(json.dumps({
        "event": "manifest",
        "source": source,
        "robot": robot,
        "links": len(manifest.get("links") or []),
        "joints": len(manifest.get("joints") or []),
        "missing_meshes": len((manifest.get("validation") or {}).get("missing_meshes") or []),
    }, ensure_ascii=False), flush=True)

    decimation = None
    if args.decimate:
        print(json.dumps({"event": "decimate_start", "pixel_size_m": args.pixel_size_m,
                          "tris_per_pixel": args.tris_per_pixel,
                          "max_deviation_pixels": args.max_deviation_pixels},
                         ensure_ascii=False), flush=True)

        def progress(entry: dict[str, Any]) -> None:
            print(json.dumps({
                "event": "mesh",
                "mesh": entry["mesh"],
                "before": entry["triangles_before"],
                "after": entry["triangles_after"],
                "status": entry["status"],
                "budget": entry["budget"],
                "max_mm": entry.get("deviation", {}).get("max_mm"),
            }, ensure_ascii=False), flush=True)

        manifest, decimation = decimate_manifest(
            manifest,
            output_dir=out/"meshes",
            base_dir=base_dir,
            pixel_size_m=args.pixel_size_m,
            tris_per_pixel=args.tris_per_pixel,
            max_deviation_pixels=args.max_deviation_pixels,
            progress=progress,
        )
        base_dir = out/"meshes"
        print(json.dumps({
            "event": "decimate_done",
            "meshes": decimation["mesh_count"],
            "decimated": decimation["decimated_count"],
            "over_allowance": decimation["over_allowance"],
        }, ensure_ascii=False), flush=True)

    manifest_path = out/"manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"event": "manifest_written", "path": str(manifest_path)},
                     ensure_ascii=False), flush=True)

    render_dir = out/"render"
    rigid = None
    skinned = None
    if args.rig in ("both", "rigid"):
        rigid = build_rigid_gltf(
            manifest,
            render_dir/f"{robot}.rigid.glb",
            base_dir=base_dir,
            robot_name=robot,
        )
        print(json.dumps({"event": "rigid_glb", **rigid}, ensure_ascii=False), flush=True)
    if args.rig in ("both", "skinned"):
        skinned = build_skinned_gltf(
            manifest,
            render_dir/f"{robot}.skinned.glb",
            base_dir=base_dir,
            robot_name=robot,
        )
        print(json.dumps({
            "event": "skinned_glb",
            "glb": skinned["glb"],
            "size_bytes": skinned["size_bytes"],
            "joints": skinned["joint_count"],
            "triangles": skinned["triangles"],
            "vertices": skinned["vertices"],
        }, ensure_ascii=False), flush=True)

    report = {
        "schema_version": 1,
        "source": source,
        "robot": robot,
        "manifest": str(manifest_path),
        "manifest_digest": _manifest_digest(manifest),
        "packaged": False,
        "content_required": False,
        "decimation": None if decimation is None else {
            "pixel_size_m": decimation["pixel_size_m"],
            "tris_per_pixel": decimation["tris_per_pixel"],
            "allowance_mm": decimation["allowance_mm"],
            "meshes": decimation["mesh_count"],
            "decimated": decimation["decimated_count"],
            "over_allowance": decimation["over_allowance"],
        },
        "rigid": None if rigid is None else {
            "glb": rigid["glb"],
            "size_bytes": rigid["size_bytes"],
            "links_with_mesh": rigid["links_with_mesh"],
            "triangles": rigid["triangles"],
            "vertices": rigid["vertices"],
            "bbox_m": rigid["bbox_m"],
        },
        "skinned": None if skinned is None else {
            "glb": skinned["glb"],
            "size_bytes": skinned["size_bytes"],
            "joint_count": skinned["joint_count"],
            "triangles": skinned["triangles"],
            "vertices": skinned["vertices"],
        },
        "elapsed_s": round(time.perf_counter() - started, 3),
    }
    report_path = args.report or out/"report.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"event": "summary", "report": str(report_path),
                      "packaged": False, "elapsed_s": report["elapsed_s"]},
                     ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
