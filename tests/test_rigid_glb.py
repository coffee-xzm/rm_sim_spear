"""Tests for the rigid-link glTF export.

Guards the two facts a runtime consumer depends on: the file is self-contained
(no external buffer or texture URI) and every node's local transform is the URDF
joint origin in UE axes, so a link's world pose is all a loader has to write.
"""

from __future__ import annotations

import json
import struct
import tempfile
import unittest
from pathlib import Path

import numpy as np

from pipeline.rigid_glb import build_rigid_gltf
from pipeline.urdf_visual_meshes import write_binary_stl

_JSON_CHUNK = 0x4E4F534A
_BIN_CHUNK = 0x004E4942


def _box_triangles() -> np.ndarray:
    """Return the 12 triangles of a unit cube, one triangle per face."""
    vertices = np.array(
        [
            [0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1.0, 1.0, 0.0], [0.0, 1.0, 0.0],
            [0.0, 0.0, 1.0], [1.0, 0.0, 1.0], [1.0, 1.0, 1.0], [0.0, 1.0, 1.0],
        ],
        dtype=np.float64,
    )
    faces = [
        (0, 1, 2), (0, 2, 3), (4, 6, 5), (4, 7, 6),
        (0, 4, 5), (0, 5, 1), (1, 5, 6), (1, 6, 2),
        (2, 6, 7), (2, 7, 3), (3, 7, 4), (3, 4, 0),
    ]
    return vertices[np.asarray(faces)]


def _read_glb(path: Path) -> tuple[dict, bytes]:
    raw = path.read_bytes()
    magic, version, length = struct.unpack_from("<III", raw, 0)
    if magic != 0x46546C67 or version != 2 or length != len(raw):
        raise AssertionError("not a GLB 2.0 container")
    offset = 12
    document = None
    binary = None
    while offset < length:
        chunk_length, chunk_type = struct.unpack_from("<II", raw, offset)
        offset += 8
        payload = raw[offset:offset + chunk_length]
        offset += chunk_length
        if chunk_type == _JSON_CHUNK:
            document = json.loads(payload)
        elif chunk_type == _BIN_CHUNK:
            binary = payload
    if document is None or binary is None:
        raise AssertionError("GLB is missing its JSON or BIN chunk")
    return document, binary


class RigidGlbTest(unittest.TestCase):
    def test_hierarchy_is_self_contained_and_uses_joint_origins(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stl = root / "box.stl"
            write_binary_stl(stl, _box_triangles())
            manifest = {
                "robot": "fixture",
                "root_link": "base_link",
                "links": [
                    {
                        "name": "base_link",
                        "visuals": [
                            {
                                "name": "body",
                                "origin": {"xyz": [0.0, 0.0, 0.0], "rpy": [0.0, 0.0, 0.0]},
                                "geometry": {"type": "mesh", "filename": str(stl)},
                                "material": {"name": "grey", "rgba": [0.7, 0.7, 0.7, 1.0]},
                                "mesh_path": str(stl),
                                "mesh_exists": True,
                            }
                        ],
                    },
                    {
                        "name": "child_link",
                        "visuals": [
                            {
                                "name": "child",
                                "origin": {"xyz": [0.0, 0.0, 0.0], "rpy": [0.0, 0.0, 0.0]},
                                "geometry": {"type": "mesh", "filename": str(stl)},
                                "material": {"name": "grey", "rgba": [0.7, 0.7, 0.7, 1.0]},
                                "mesh_path": str(stl),
                                "mesh_exists": True,
                            }
                        ],
                    },
                ],
                "joints": [
                    {
                        "name": "joint",
                        "type": "fixed",
                        "parent": "base_link",
                        "child": "child_link",
                        "origin": {"xyz": [0.0, 0.0, 0.5], "rpy": [0.0, 0.0, 0.0]},
                        "axis": [1.0, 0.0, 0.0],
                    }
                ],
            }

            output = root / "fixture.glb"
            report = build_rigid_gltf(manifest, output)
            document, binary = _read_glb(output)

            self.assertGreater(report["size_bytes"], 0)
            self.assertEqual(report["triangles"], 24)
            self.assertEqual(document["asset"]["extras"]["rig"], "rigid_link_hierarchy")
            self.assertEqual(len(document["nodes"]), 2)
            self.assertEqual(len(document["meshes"]), 2)
            self.assertNotIn("uri", document["buffers"][0])
            self.assertEqual(document["buffers"][0]["byteLength"], len(binary))
            self.assertEqual(document["scenes"][0]["nodes"], [0])
            self.assertEqual(document["nodes"][0]["children"], [1])
            self.assertEqual(document["nodes"][1]["translation"], [0.0, 0.0, 0.5])
            self.assertEqual(document["nodes"][1]["extras"]["rmsim_link"], "child_link")
            self.assertAlmostEqual(
                document["meshes"][0]["extras"]["triangles"], 12
            )
            bbox = report["bbox_m"]
            self.assertTrue(np.isfinite(bbox["min"]).all())
            self.assertTrue(np.isfinite(bbox["max"]).all())


if __name__ == "__main__":
    unittest.main()
