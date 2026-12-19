import json
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "packages"))


def _write_synthetic_octahedron_glb(path: Path, *, drop_last_face: bool = False) -> Path:
    verts = [
        (0.0, 1.0, 0.0),
        (0.5, 0.5, 0.0),
        (0.0, 0.5, 0.5),
        (-0.5, 0.5, 0.0),
        (0.0, 0.5, -0.5),
        (0.0, 0.0, 0.0),
    ]
    uvs = [(0.5, 1.0), (1.0, 0.5), (0.5, 0.5), (0.0, 0.5), (0.5, 0.25), (0.5, 0.0)]
    faces = [
        (0, 2, 1),
        (0, 3, 2),
        (0, 4, 3),
        (0, 1, 4),
        (5, 1, 2),
        (5, 2, 3),
        (5, 3, 4),
        (5, 4, 1),
    ]
    if drop_last_face:
        faces = faces[:-1]

    pos_bin = b"".join(struct.pack("<3f", *v) for v in verts)
    uv_bin = b"".join(struct.pack("<2f", *uv) for uv in uvs)
    idx_bin = b"".join(struct.pack("<3H", *f) for f in faces)
    bin_buf = bytearray(pos_bin + uv_bin + idx_bin)
    while len(bin_buf) % 4 != 0:
        bin_buf.append(0)

    gltf = {
        "asset": {"version": "2.0", "generator": "SyntheticFixture"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"name": "SynthOcta", "mesh": 0}],
        "meshes": [{"name": "SynthOctaMesh", "primitives": [{"attributes": {"POSITION": 0, "TEXCOORD_0": 1}, "indices": 2}]}],
        "buffers": [{"byteLength": len(bin_buf)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(pos_bin), "target": 34962},
            {"buffer": 0, "byteOffset": len(pos_bin), "byteLength": len(uv_bin), "target": 34962},
            {"buffer": 0, "byteOffset": len(pos_bin) + len(uv_bin), "byteLength": len(idx_bin), "target": 34963},
        ],
        "accessors": [
            {
                "bufferView": 0,
                "componentType": 5126,
                "count": len(verts),
                "type": "VEC3",
                "min": [-0.5, 0.0, -0.5],
                "max": [0.5, 1.0, 0.5],
            },
            {"bufferView": 1, "componentType": 5126, "count": len(uvs), "type": "VEC2"},
            {"bufferView": 2, "componentType": 5123, "count": len(faces) * 3, "type": "SCALAR"},
        ],
    }
    jb = bytearray(json.dumps(gltf, separators=(",", ":")).encode("utf-8"))
    while len(jb) % 4 != 0:
        jb.append(0x20)
    total = 12 + 8 + len(jb) + 8 + len(bin_buf)
    glb = (
        struct.pack("<3I", 0x46546C67, 2, total)
        + struct.pack("<2I", len(jb), 0x4E4F534A)
        + bytes(jb)
        + struct.pack("<2I", len(bin_buf), 0x004E4942)
        + bytes(bin_buf)
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(glb)
    return path


class OasisEngineAndBuilderCapabilitiesTests(unittest.TestCase):
    def test_synthetic_plugin_validates_and_compiles_via_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plug = root / "synth.oesm"
            (plug / "records" / "cells").mkdir(parents=True)
            (plug / "plugin.yaml").write_text(
                "schema_version: 1\nid: synth\nkind: master\nversion: 0.1.0\nauthor: Test\ndescription: Synthetic\n",
                encoding="utf-8",
            )
            (plug / "elements.yaml").write_text(
                "schema_version: 1\nelements:\n  - symbol: Si\n    name: Silicon\n    index: 0\n    category: metalloid\n    density_kg_m3: 2330.0\n    thermal_conductivity: 149.0\n    base_albedo_rgb: [0.5, 0.5, 0.5]\n    metallic: 0.0\n    roughness: 0.5\n    subsurface: 0.0\n    luminescence: 0.0\n    thin_film_iridescence: 0.0\n    oxidizes: false\n    pyrolyzes_to: null\n",
                encoding="utf-8",
            )
            (plug / "records" / "cells" / "synth_cell_room.yaml").write_text(
                "record_type: Cell\nlocal_id: 256\neditor_id: synth:cell_room\ndata:\n  display_name: Room\n  interior: true\n  ambient_temp_k: 293.15\n  bounds_m: [8.0, 4.0, 8.0]\n  placed_refs: []\n",
                encoding="utf-8",
            )
            lo = root / "loadorder.yaml"
            lo.write_text(
                "schema_version: 1\nactive_plugin: synth.oesm\nplugins:\n  - path: synth.oesm\n    enabled: true\n",
                encoding="utf-8",
            )
            opak = root / "world.opak"
            forge_pack = REPO_ROOT / "packages/oasis/engine/target/release/forge-pack"
            res = subprocess.run([str(forge_pack), "build", str(lo), "--out", str(opak)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr or res.stdout)
            self.assertTrue(opak.is_file())

    def test_synthetic_glb_multiview_wireframe_inspection_and_bmesh_audit(self):
        from oasis.inspection import audit_glb_geometry, render_glb_inspection
        from shell.paths import SCRATCH_DIR

        work_dir = SCRATCH_DIR / f"test_glb_inspect_{uuid.uuid4().hex[:8]}"
        try:
            closed_glb = _write_synthetic_octahedron_glb(work_dir / "watertight.glb")
            out_dir = work_dir / "renders"
            res = render_glb_inspection(closed_glb, out_dir=out_dir, resolution=256)
            self.assertTrue(res["ok"])
            for view_name in ("three_quarter", "closeup", "wireframe"):
                png_path = out_dir / f"{view_name}.png"
                self.assertTrue(png_path.is_file(), f"Missing {view_name}.png")
                raw = png_path.read_bytes()
                self.assertGreater(len(raw), 512)
                self.assertEqual(raw[:8], b"\x89PNG\r\n\x1a\n")
                w, h = struct.unpack(">2I", raw[16:24])
                self.assertEqual((w, h), (256, 256))

            self.assertTrue((out_dir / "audit.json").is_file())
            audit = res["audit"]
            self.assertEqual(audit["open_boundary_edges"], 0)
            self.assertEqual(audit["non_manifold_edges"], 0)
            self.assertEqual(audit["disconnected_islands"], 1)
            self.assertEqual(audit["degenerate_faces"], 0)
            self.assertEqual(audit["triangle_count"], 8)
            self.assertTrue(audit["has_uvs"])

            open_glb = _write_synthetic_octahedron_glb(work_dir / "open_hole.glb", drop_last_face=True)
            open_audit = audit_glb_geometry(open_glb)
            self.assertEqual(open_audit["open_boundary_edges"], 3)
            self.assertGreaterEqual(open_audit["non_manifold_edges"], 3)
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
