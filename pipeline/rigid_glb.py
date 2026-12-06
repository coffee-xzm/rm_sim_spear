"""Build a rigid (non-skinned) glTF from a manifest.

Why this exists
---------------
:mod:`pipeline.gltf_skinned` produces one skinned primitive, which is the
fastest way to draw and pose the robot in UE, but a ``USkeletalMesh`` cannot be
built at runtime in a packaged build.  This module keeps the other half of the
pair: one node per URDF link, each carrying its own merged mesh, so a runtime
consumer can build one ``UStaticMesh`` per link and set the link's world
transform from MuJoCo.  That path needs no editor import, no ``.uasset`` and no
cook.

Conventions are inherited from :mod:`pipeline.gltf_skinned`: UE axes, metres,
Y mirrored (``p_ue = D @ p_urdf``), and a node's local TRS is the URDF joint
origin.  Vertices are link-local (visual origins are baked in, the joint chain
is not), so writing a link's *world* pose is enough to place its mesh correctly.

The file is deliberately self-contained: one GLB with an embedded buffer, no
external ``uri``, no textures.  That is what makes "copy the file and load it"
possible without packaging.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from pipeline.gltf_skinned import (
    _BufferBuilder,
    _write_glb,
    link_hierarchy,
    link_transforms,
    quaternion_from_matrix,
    weld_triangles,
)
from pipeline.urdf_visual_meshes import _merge_visuals

__all__ = ["build_rigid_gltf"]


def _link_rgba(link: dict[str, Any]) -> tuple[float, float, float, float]:
    """Return the first visual colour of ``link`` as a glTF baseColorFactor.

    URDF materials carry a flat colour and this project's CAD exports use one
    default grey, so a per-link colour is enough; splitting a link into one
    primitive per colour would buy nothing today and would make the runtime
    consumer's mesh-per-link contract more complicated.
    """
    for visual in link.get("visuals") or []:
        rgba = (visual.get("material") or {}).get("rgba")
        if rgba and len(rgba) == 4:
            return (
                float(rgba[0]),
                float(rgba[1]),
                float(rgba[2]),
                float(rgba[3]),
            )
    return (0.7, 0.7, 0.7, 1.0)


def _material_index(
    materials: list[dict[str, Any]],
    by_rgba: dict[tuple[float, float, float, float], int],
    rgba: tuple[float, float, float, float],
) -> int:
    if rgba in by_rgba:
        return by_rgba[rgba]
    index = len(materials)
    materials.append(
        {
            "name": f"link_material_{index:03d}",
            "doubleSided": False,
            "pbrMetallicRoughness": {
                "baseColorFactor": list(rgba),
                "metallicFactor": 0.0,
                "roughnessFactor": 0.6,
            },
        }
    )
    by_rgba[rgba] = index
    return index


def build_rigid_gltf(
    manifest: dict[str, Any],
    output_path: str | Path,
    *,
    base_dir: Path | None = None,
    robot_name: str | None = None,
) -> dict[str, Any]:
    """Write ``output_path`` as a GLB with one mesh per URDF link.

    ``base_dir`` resolves relative ``mesh_path`` entries; manifests produced by
    :func:`pipeline.urdf_manifest.parse_urdf` normally carry absolute paths, so
    it is only needed for hand-written fixtures.
    """
    output = Path(output_path)
    ordered, joint_index = link_hierarchy(manifest)
    globals_, locals_ = link_transforms(manifest)
    name = robot_name or manifest.get("robot") or "robot"
    joints = {joint.get("child"): joint for joint in manifest.get("joints") or []}

    builder = _BufferBuilder()
    meshes: list[dict[str, Any]] = []
    materials: list[dict[str, Any]] = []
    material_by_rgba: dict[tuple[float, float, float, float], int] = {}
    nodes: list[dict[str, Any]] = []
    cache: dict[str, np.ndarray] = {}
    link_report: list[dict[str, Any]] = []
    total_triangles = 0
    total_vertices = 0
    world_min = np.full(3, np.inf, dtype=np.float64)
    world_max = np.full(3, -np.inf, dtype=np.float64)
    root = manifest.get("root_link")

    for index, link in enumerate(ordered):
        rotation, translation = locals_[index]
        node: dict[str, Any] = {
            "name": link["name"],
            "translation": [float(value) for value in translation],
            "rotation": quaternion_from_matrix(rotation),
            "extras": {
                "rmsim_link": link["name"],
                "bind_global_ue_m": [float(value) for value in globals_[index].T.reshape(16)],
            },
        }

        triangles, used = _merge_visuals(
            link, scale=1.0, ue_axes=True, base_dir=base_dir, cache=cache
        )
        if triangles.shape[0] == 0:
            link_report.append(
                {"name": link["name"], "triangles": 0, "vertices": 0, "visuals": 0,
                 "mesh": None, "skipped": True}
            )
        else:
            # `_merge_visuals(ue_axes=True)` mirrors Y, which reverses the
            # handedness of every triangle; swap two corners so the generated
            # normals still point out of the surface. Without this UE lights
            # the robot from the inside and it renders black.
            triangles = triangles[:, [0, 2, 1]]
            positions, indices, normals = weld_triangles(triangles)
            position_accessor = builder.add(
                positions, component_type=5126, type_name="VEC3", minmax=True
            )
            normal_accessor = builder.add(
                normals, component_type=5126, type_name="VEC3"
            )
            index_accessor = builder.add(
                indices.astype(np.uint32), component_type=5125, type_name="SCALAR"
            )
            material = _material_index(materials, material_by_rgba, _link_rgba(link))
            mesh_index = len(meshes)
            meshes.append(
                {
                    "name": link["name"],
                    "primitives": [
                        {
                            "attributes": {
                                "POSITION": position_accessor,
                                "NORMAL": normal_accessor,
                            },
                            "indices": index_accessor,
                            "material": material,
                            "mode": 4,
                        }
                    ],
                    "extras": {
                        "rmsim_link": link["name"],
                        "triangles": int(indices.shape[0] // 3),
                    },
                }
            )
            node["mesh"] = mesh_index
            node["extras"]["triangles"] = int(indices.shape[0] // 3)
            node["extras"]["vertices"] = int(positions.shape[0])

            matrix = globals_[index]
            world = positions.astype(np.float64) @ matrix[:3, :3].T + matrix[:3, 3]
            world_min = np.minimum(world_min, world.min(axis=0))
            world_max = np.maximum(world_max, world.max(axis=0))
            total_triangles += int(indices.shape[0] // 3)
            total_vertices += int(positions.shape[0])
            link_report.append(
                {
                    "name": link["name"],
                    "triangles": int(indices.shape[0] // 3),
                    "vertices": int(positions.shape[0]),
                    "visuals": len(used),
                    "mesh": mesh_index,
                    "skipped": False,
                }
            )

        nodes.append(node)

    if not meshes:
        raise ValueError("no link produced geometry; refusing to write an empty glTF")

    children_of: dict[int, list[int]] = {index: [] for index in range(len(ordered))}
    for index, link in enumerate(ordered):
        joint = joints.get(link["name"])
        parent = joint.get("parent") if joint is not None else None
        if parent in joint_index and joint_index[parent] < index:
            children_of[joint_index[parent]].append(index)
    for index, children in children_of.items():
        if children:
            nodes[index]["children"] = children

    roots = [index for index in range(len(ordered)) if not any(
        index in children for children in children_of.values()
    )]
    root_index = joint_index.get(root)
    if root_index is not None and root_index in roots:
        roots.remove(root_index)
        roots.insert(0, root_index)

    document: dict[str, Any] = {
        "asset": {
            "version": "2.0",
            "generator": "rm_sim_spear pipeline.rigid_glb",
            "extras": {
                "rmsim_robot": name,
                "rig": "rigid_link_hierarchy",
                "units": "m",
                "axes": "UE",
            },
        },
        "scene": 0,
        "scenes": [{"nodes": roots}],
        "nodes": nodes,
        "meshes": meshes,
        "materials": materials,
        "bufferViews": builder.views,
        "accessors": builder.accessors,
        "buffers": [{"byteLength": len(builder.blob)}],
    }

    output.parent.mkdir(parents=True, exist_ok=True)
    _write_glb(output, document, builder.blob)

    return {
        "glb": str(output),
        "size_bytes": output.stat().st_size,
        "robot": name,
        "rig": "rigid_link_hierarchy",
        "units": "m",
        "axes": "UE",
        "link_count": len(ordered),
        "links_with_mesh": len(meshes),
        "triangles": total_triangles,
        "vertices": total_vertices,
        "bbox_m": {
            "min": [float(value) for value in world_min],
            "max": [float(value) for value in world_max],
        },
        "links": link_report,
    }
