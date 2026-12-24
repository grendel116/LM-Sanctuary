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

    def test_prepare_oasis_glb_preserves_multi_primitive_morphs_skins_and_skips_grounding(self):
        from oasis import forge3d

        def _build_multi_prim_glb(*, skinned: bool) -> bytes:
            # Two primitives floating at Y = 1.40..1.60 with morph targets ('slim', 'muscular' w/ NORMAL)
            pos0 = [(0.0, 1.40, 0.0), (0.2, 1.40, 0.0), (0.0, 1.60, 0.0)]
            pos1 = [(0.0, 1.45, 0.1), (0.2, 1.45, 0.1), (0.0, 1.55, 0.1)]
            norm = [(0.0, 0.0, 1.0)] * 3
            idx = [(0,), (1,), (2,)]
            slim_dp0 = [(-0.02, 0.0, 0.0)] * 3
            musc_dp0 = [(0.04, 0.0, 0.0)] * 3
            musc_dn0 = [(0.0, 0.1, 0.0)] * 3
            musc_dp1 = [(0.02, 0.0, 0.0)] * 3
            musc_dn1 = [(0.0, 0.05, 0.0)] * 3
            joints = [(1, 0, 0, 0)] * 3
            weights = [(1.0, 0.0, 0.0, 0.0)] * 3
            ibm = [
                (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0),
                (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, -1.4, 0.0, 1.0),
            ]

            bin_buf = bytearray()
            bvs = []
            accs = []

            def push(rows, fmt, ctype, atype, target=None):
                while len(bin_buf) % 4 != 0:
                    bin_buf.append(0)
                off = len(bin_buf)
                for r in rows:
                    bin_buf.extend(struct.pack(fmt, *r))
                bv_i = len(bvs)
                bv = {"buffer": 0, "byteOffset": off, "byteLength": len(bin_buf) - off}
                if target is not None:
                    bv["target"] = target
                bvs.append(bv)
                acc_i = len(accs)
                accs.append({"bufferView": bv_i, "byteOffset": 0, "componentType": ctype, "count": len(rows), "type": atype})
                return acc_i

            p0_a = push(pos0, "<3f", 5126, "VEC3", 34962)
            n0_a = push(norm, "<3f", 5126, "VEC3", 34962)
            i0_a = push(idx, "<H", 5123, "SCALAR", 34963)
            s_dp0_a = push(slim_dp0, "<3f", 5126, "VEC3", 34962)
            m_dp0_a = push(musc_dp0, "<3f", 5126, "VEC3", 34962)
            m_dn0_a = push(musc_dn0, "<3f", 5126, "VEC3", 34962)

            p1_a = push(pos1, "<3f", 5126, "VEC3", 34962)
            n1_a = push(norm, "<3f", 5126, "VEC3", 34962)
            i1_a = push(idx, "<H", 5123, "SCALAR", 34963)
            m_dp1_a = push(musc_dp1, "<3f", 5126, "VEC3", 34962)
            m_dn1_a = push(musc_dn1, "<3f", 5126, "VEC3", 34962)

            attr0 = {"POSITION": p0_a, "NORMAL": n0_a}
            attr1 = {"POSITION": p1_a, "NORMAL": n1_a}
            if skinned:
                j0_a = push(joints, "<4H", 5123, "VEC4", 34962)
                w0_a = push(weights, "<4f", 5126, "VEC4", 34962)
                j1_a = push(joints, "<4H", 5123, "VEC4", 34962)
                w1_a = push(weights, "<4f", 5126, "VEC4", 34962)
                ibm_a = push(ibm, "<16f", 5126, "MAT4", None)
                attr0.update({"JOINTS_0": j0_a, "WEIGHTS_0": w0_a})
                attr1.update({"JOINTS_0": j1_a, "WEIGHTS_0": w1_a})

            nodes = [{"name": "Garment", "mesh": 0}]
            scene_nodes = [0]
            skins = []
            if skinned:
                nodes[0]["skin"] = 0
                nodes.extend([
                    {"name": "Root", "children": [2], "translation": [0.0, 0.0, 0.0]},
                    {"name": "Head", "translation": [0.0, 1.4, 0.0]},
                ])
                scene_nodes.append(1)
                skins.append({"name": "OasisHumanoid", "joints": [1, 2], "inverseBindMatrices": ibm_a})

            gltf = {
                "asset": {"version": "2.0"},
                "scene": 0,
                "scenes": [{"nodes": scene_nodes}],
                "nodes": nodes,
                "meshes": [{
                    "name": "GarmentMesh",
                    "extras": {"targetNames": ["slim", "muscular"]},
                    "primitives": [
                        {
                            "attributes": attr0,
                            "indices": i0_a,
                            "material": 0,
                            "targets": [{"POSITION": s_dp0_a}, {"POSITION": m_dp0_a, "NORMAL": m_dn0_a}],
                        },
                        {
                            "attributes": attr1,
                            "indices": i1_a,
                            "material": 1,
                            "targets": [{"POSITION": m_dp1_a, "NORMAL": m_dn1_a}],
                        },
                    ],
                }],
                "materials": [{"name": "ClothA"}, {"name": "ClothB"}],
                "buffers": [{"byteLength": len(bin_buf)}],
                "bufferViews": bvs,
                "accessors": accs,
            }
            if skins:
                gltf["skins"] = skins
            return forge3d._pack_glb(gltf, bytes(bin_buf))

        skinned_out, nv, _, _ = forge3d.prepare_oasis_glb_bytes(_build_multi_prim_glb(skinned=True), ground_y=True)
        self.assertEqual(nv, 6)
        info = forge3d.inspect_glb_bytes(skinned_out)
        self.assertEqual(info["missing_byte_offset_views"], 0)
        self.assertEqual(info["morph_targets"], ["slim", "muscular"])
        self.assertAlmostEqual(info["bounds_min"][1], 1.40, places=3)

        g_doc, _ = forge3d._parse_glb_chunks(skinned_out)
        self.assertEqual(len(g_doc.get("skins") or []), 1)
        self.assertIn("inverseBindMatrices", g_doc["skins"][0])
        self.assertEqual(len(g_doc["skins"][0]["joints"]), 2)
        joint_names = [g_doc["nodes"][j]["name"] for j in g_doc["skins"][0]["joints"]]
        self.assertEqual(joint_names, ["Root", "Head"])
        prim_targets = g_doc["meshes"][0]["primitives"][0]["targets"]
        self.assertIn("NORMAL", prim_targets[1])

        unskinned_out, _, _, _ = forge3d.prepare_oasis_glb_bytes(_build_multi_prim_glb(skinned=False), ground_y=True)
        u_info = forge3d.inspect_glb_bytes(unskinned_out)
        self.assertAlmostEqual(u_info["bounds_min"][1], 0.0, places=3)
        self.assertEqual(u_info["morph_targets"], ["slim", "muscular"])

    def test_retarget_ual_strict_tpose_glb_and_twist_cleanup(self) -> None:
        """Verify synthetic Strict T-pose retargeting, wrist/knee twist transfer, FK grounding & GLB round-trip."""
        import struct
        import tempfile
        from oasis import anim_io, retarget_ual

        # Build a synthetic Strict T-pose Oasis skeleton GLB and matching synthetic UAL GLB in a temp dir
        bone_rest = {
            "Root": (None, [0.0, 0.0, 0.0]),
            "Pelvis": ("Root", [0.0, 0.92, 0.0]),
            "Spine0": ("Pelvis", [0.0, 0.13, 0.0]),
            "Spine1": ("Spine0", [0.0, 0.12, 0.0]),
            "Chest": ("Spine1", [0.0, 0.14, 0.0]),
            "Neck": ("Chest", [0.0, 0.17, 0.0]),
            "Head": ("Neck", [0.0, 0.08, 0.0]),
            "Clavicle.L": ("Chest", [0.04, 0.14, 0.0]),
            "UpperArm.L": ("Clavicle.L", [0.13, -0.02, 0.0]),
            "Forearm.L": ("UpperArm.L", [0.25, 0.0, 0.0]),
            "Hand.L": ("Forearm.L", [0.27, 0.0, 0.0]),
            "Clavicle.R": ("Chest", [-0.04, 0.14, 0.0]),
            "UpperArm.R": ("Clavicle.R", [-0.13, -0.02, 0.0]),
            "Forearm.R": ("UpperArm.R", [-0.25, 0.0, 0.0]),
            "Hand.R": ("Forearm.R", [-0.27, 0.0, 0.0]),
            "Thigh.L": ("Pelvis", [0.09, 0.01, 0.0]),
            "Calf.L": ("Thigh.L", [0.0, -0.40, 0.0]),
            "Foot.L": ("Calf.L", [0.0, -0.43, -0.03]),
            "Toe.L": ("Foot.L", [0.0, -0.085, 0.14]),
            "Thigh.R": ("Pelvis", [-0.09, 0.01, 0.0]),
            "Calf.R": ("Thigh.R", [0.0, -0.40, 0.0]),
            "Foot.R": ("Calf.R", [0.0, -0.43, -0.03]),
            "Toe.R": ("Foot.R", [0.0, -0.085, 0.14]),
        }
        ordered = ["Root"] + [dst for dst, _, _ in retarget_ual.UAL_TO_OASIS_BONES if dst in bone_rest]
        oasis_to_ual = {"Root": "root", **{dst: src for dst, _, src in retarget_ual.UAL_TO_OASIS_BONES}}

        def _make_nodes(use_ual_names: bool) -> list[dict]:
            idx = {n: i for i, n in enumerate(ordered)}
            children: dict[int, list[int]] = {i: [] for i in range(len(ordered))}
            nodes = []
            for i, name in enumerate(ordered):
                parent, tr = bone_rest[name]
                if parent is not None:
                    children[idx[parent]].append(i)
                nodes.append({
                    "name": oasis_to_ual[name] if use_ual_names else name,
                    "translation": list(tr),
                    "rotation": [0.0, 0.0, 0.0, 1.0],
                })
            for i, chs in children.items():
                if chs:
                    nodes[i]["children"] = chs
            return nodes

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            skel_path = td_p / "synth_skeleton.glb"
            skel_bytes = retarget_ual._pack_glb(
                {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}], "nodes": _make_nodes(False)},
                bytearray(),
            )
            skel_path.write_bytes(skel_bytes)

            # Synthetic UAL clip with severe wrist counter-twist (-65/+60 deg X) & knee Y-twist (-40 deg) + -5cm pelvis sink
            ual_nodes = _make_nodes(True)
            ual_idx = {n["name"]: i for i, n in enumerate(ual_nodes)}
            bin_buf = bytearray()
            bvs: list[dict] = []
            accs: list[dict] = []

            def _add_acc(payload: bytes, count: int, typ: str, mn=None, mx=None) -> int:
                off = len(bin_buf)
                bin_buf.extend(payload)
                bvs.append({"buffer": 0, "byteOffset": off, "byteLength": len(payload)})
                a = {"bufferView": len(bvs) - 1, "byteOffset": 0, "componentType": 5126, "count": count, "type": typ}
                if mn is not None:
                    a["min"] = mn
                    a["max"] = mx
                accs.append(a)
                return len(accs) - 1

            times = [0.0, 0.5, 1.0]
            t_acc = _add_acc(struct.pack("<3f", *times), 3, "SCALAR", [0.0], [1.0])
            samplers, channels = [], []

            def _add_rot(uname: str, qs: list[tuple[float, float, float, float]]):
                flat = [c for q in qs for c in q]
                o_acc = _add_acc(struct.pack(f"<{len(flat)}f", *flat), len(qs), "VEC4")
                samplers.append({"input": t_acc, "output": o_acc, "interpolation": "LINEAR"})
                channels.append({"sampler": len(samplers) - 1, "target": {"node": ual_idx[uname], "path": "rotation"}})

            q_id = (0.0, 0.0, 0.0, 1.0)
            q_farm = retarget_ual._qaxis_angle((1.0, 0.0, 0.0), -65.0)
            q_hand = retarget_ual._qaxis_angle((1.0, 0.0, 0.0), 60.0)
            q_calf = retarget_ual._qmul(
                retarget_ual._qaxis_angle((0.0, 1.0, 0.0), -40.0),
                retarget_ual._qaxis_angle((1.0, 0.0, 0.0), 80.0),
            )
            _add_rot("lowerarm_l", [q_farm, q_farm, q_farm])
            _add_rot("hand_l", [q_hand, q_hand, q_hand])
            _add_rot("calf_r", [q_calf, q_calf, q_calf])

            # Pelvis dropped 5cm underground to test FK auto-grounding
            p_vals = [0.0, 0.87, 0.0, 0.0, 0.87, 0.0, 0.0, 0.87, 0.0]
            p_acc = _add_acc(struct.pack("<9f", *p_vals), 3, "VEC3")
            samplers.append({"input": t_acc, "output": p_acc, "interpolation": "LINEAR"})
            channels.append({"sampler": len(samplers) - 1, "target": {"node": ual_idx["pelvis"], "path": "translation"}})

            ual_path = td_p / "synth_ual.glb"
            ual_bytes = retarget_ual._pack_glb(
                {
                    "asset": {"version": "2.0"},
                    "scene": 0,
                    "scenes": [{"nodes": [0]}],
                    "nodes": ual_nodes,
                    "bufferViews": bvs,
                    "accessors": accs,
                    "animations": [{"name": "Synth_Walk", "samplers": samplers, "channels": channels}],
                },
                bin_buf,
            )
            ual_path.write_bytes(ual_bytes)

            ret = retarget_ual.retarget_ual_clip(
                ual_path, "Synth_Walk", clip_name="synth_walk", looping=True, smooth_passes=0, skeleton_glb=skel_path
            )
            # 1. FK auto-grounding should lift sunk pelvis cleanly back to min_sole_y == 0.0
            self.assertAlmostEqual(ret["min_sole_y"], 0.0, places=3)
            self.assertGreater(ret["ground_shift_y"], 0.03)
            # 2. Wrist-to-forearm twist transfer should collapse Hand.L residual X-twist to <= 10 deg
            _, _, h_tw = retarget_ual._q_swing_twist(tuple(ret["tracks"]["Hand.L"][1]["rot_quat"]), (1.0, 0.0, 0.0))
            self.assertLessEqual(abs(h_tw), 10.5)
            # 3. Knee Y-twist transfer should reduce Calf.R axial Y-twist from -40 deg to <= 6 deg
            _, _, c_tw = retarget_ual._q_swing_twist(tuple(ret["tracks"]["Calf.R"][1]["rot_quat"]), (0.0, 1.0, 0.0))
            self.assertLessEqual(abs(c_tw), 6.0)
            # 4. Animation-only GLB round-trips cleanly with explicit byteOffset on all bufferViews
            anim_glb = retarget_ual.build_animation_glb_bytes(ret, skeleton_glb=skel_path)
            g_out, _ = anim_io._unpack_glb_chunks(anim_glb)
            self.assertTrue(all("byteOffset" in bv for bv in g_out["bufferViews"]))
            skel_def = anim_io.load_skeleton_def(lambda _vp: skel_path)
            dur, loop, parsed_tracks = anim_io.parse_animation_glb_bytes(anim_glb, skel_def)
            self.assertAlmostEqual(dur, 1.0, places=3)
            self.assertTrue(loop)
            self.assertIn("Toe.L", parsed_tracks)
            self.assertIn("Pelvis", parsed_tracks)

    def test_retarget_ual_orthonormal_basis_aligns_mismatched_rest_poses(self) -> None:
        """Verify <0.5 deg aim error when retargeting T-pose source onto a mismatched A-pose/tilted target rig."""
        import math
        import struct
        import tempfile
        from oasis import retarget_ual

        def _make_nodes(names_map: dict[str, str], tilts: dict[str, tuple[float, float, float, float]], pelvis_tr: list[float]) -> list[dict]:
            layout = [
                ("Root", None, [0.0, 0.0, 0.0]),
                ("Pelvis", "Root", pelvis_tr),
                ("Spine0", "Pelvis", [0.0, 0.13, 0.0]),
                ("Spine1", "Spine0", [0.0, 0.12, 0.0]),
                ("Chest", "Spine1", [0.0, 0.14, 0.0]),
                ("Neck", "Chest", [0.0, 0.17, 0.0]),
                ("Head", "Neck", [0.0, 0.08, 0.0]),
                ("Clavicle.L", "Chest", [0.04, 0.14, 0.0]),
                ("UpperArm.L", "Clavicle.L", [0.13, 0.0, 0.0]),
                ("Forearm.L", "UpperArm.L", [0.25, 0.0, 0.0]),
                ("Hand.L", "Forearm.L", [0.25, 0.0, 0.0]),
                ("Middle1.L", "Hand.L", [0.09, 0.0, 0.0]),
                ("Clavicle.R", "Chest", [-0.04, 0.14, 0.0]),
                ("UpperArm.R", "Clavicle.R", [-0.13, 0.0, 0.0]),
                ("Forearm.R", "UpperArm.R", [-0.25, 0.0, 0.0]),
                ("Hand.R", "Forearm.R", [-0.25, 0.0, 0.0]),
                ("Middle1.R", "Hand.R", [-0.09, 0.0, 0.0]),
                ("Thigh.L", "Pelvis", [0.09, 0.0, 0.0]),
                ("Calf.L", "Thigh.L", [0.0, -0.40, 0.0]),
                ("Foot.L", "Calf.L", [0.0, -0.42, 0.0]),
                ("Toe.L", "Foot.L", [0.0, -0.08, 0.12]),
                ("Thigh.R", "Pelvis", [-0.09, 0.0, 0.0]),
                ("Calf.R", "Thigh.R", [0.0, -0.40, 0.0]),
                ("Foot.R", "Calf.R", [0.0, -0.42, 0.0]),
                ("Toe.R", "Foot.R", [0.0, -0.08, 0.12]),
            ]
            idx = {n: i for i, (n, _, _) in enumerate(layout)}
            ch: dict[int, list[int]] = {i: [] for i in range(len(layout))}
            out = []
            for i, (nm, par, tr) in enumerate(layout):
                if par is not None:
                    ch[idx[par]].append(i)
                rq = tilts.get(nm, (0.0, 0.0, 0.0, 1.0))
                out.append({
                    "name": names_map[nm],
                    "translation": list(tr),
                    "rotation": [round(float(v), 6) for v in rq],
                })
            for i, cs in ch.items():
                if cs:
                    out[i]["children"] = cs
            return out

        id_names = {n: n for n in ("Root","Pelvis","Spine0","Spine1","Chest","Neck","Head","Clavicle.L","UpperArm.L","Forearm.L","Hand.L","Middle1.L","Clavicle.R","UpperArm.R","Forearm.R","Hand.R","Middle1.R","Thigh.L","Calf.L","Foot.L","Toe.L","Thigh.R","Calf.R","Foot.R","Toe.R")}
        ual_names = {"Root": "root", **{d: u for d, _, u in retarget_ual.UAL_TO_OASIS_BONES}, "Middle1.L": "middle_01_l", "Middle1.R": "middle_01_r"}

        # Mismatched target skeleton: Pelvis tilted +14 deg X, Neck tilted +12 deg X, Clavicle.L angled -25 deg Y, UpperArm.L dropped -20 deg Z
        mismatched_tilts = {
            "Pelvis": retarget_ual._qaxis_angle((1.0, 0.0, 0.0), 14.0),
            "Neck": retarget_ual._qaxis_angle((1.0, 0.0, 0.0), 12.0),
            "Clavicle.L": retarget_ual._qaxis_angle((0.0, 1.0, 0.0), -25.0),
            "UpperArm.L": retarget_ual._qaxis_angle((0.0, 0.0, 1.0), -20.0),
            "Clavicle.R": retarget_ual._qaxis_angle((0.0, 1.0, 0.0), 25.0),
            "UpperArm.R": retarget_ual._qaxis_angle((0.0, 0.0, 1.0), 20.0),
        }

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            skel_path = td_p / "mismatched_target.glb"
            t_nodes = _make_nodes(id_names, mismatched_tilts, [0.0, 0.90, 0.0])
            skel_path.write_bytes(retarget_ual._pack_glb({"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}], "nodes": t_nodes}, bytearray()))

            # Source T-pose UAL clip: pitched crouch/run-like pose on Spine, Neck, UpperArm.L, Forearm.L
            u_nodes = _make_nodes(ual_names, {}, [0.0, 0.90, 0.0])
            u_idx = {n["name"]: i for i, n in enumerate(u_nodes)}
            bin_buf = bytearray()
            bvs, accs, samplers, channels = [], [], [], []

            def _add(payload: bytes, count: int, typ: str, mn=None, mx=None) -> int:
                off = len(bin_buf)
                bin_buf.extend(payload)
                bvs.append({"buffer": 0, "byteOffset": off, "byteLength": len(payload)})
                a = {"bufferView": len(bvs) - 1, "byteOffset": 0, "componentType": 5126, "count": count, "type": typ}
                if mn is not None:
                    a["min"], a["max"] = mn, mx
                accs.append(a)
                return len(accs) - 1

            t_acc = _add(struct.pack("<2f", 0.0, 0.5), 2, "SCALAR", [0.0], [0.5])
            src_rots = {
                "pelvis": retarget_ual._qaxis_angle((1.0, 0.0, 0.0), 22.0),
                "spine_03": retarget_ual._qaxis_angle((1.0, 0.0, 0.0), 18.0),
                "neck_01": retarget_ual._qaxis_angle((1.0, 0.0, 0.0), -15.0),
                "clavicle_l": retarget_ual._qaxis_angle((0.0, 1.0, 0.0), 12.0),
                "upperarm_l": retarget_ual._qmul(retarget_ual._qaxis_angle((0.0, 0.0, 1.0), -65.0), retarget_ual._qaxis_angle((0.0, 1.0, 0.0), 25.0)),
                "lowerarm_l": retarget_ual._qaxis_angle((0.0, 1.0, 0.0), 70.0),
            }
            for unm, qv in src_rots.items():
                oa = _add(struct.pack("<8f", *(qv + qv)), 2, "VEC4")
                samplers.append({"input": t_acc, "output": oa, "interpolation": "LINEAR"})
                channels.append({"sampler": len(samplers) - 1, "target": {"node": u_idx[unm], "path": "rotation"}})

            ual_path = td_p / "src_ual.glb"
            ual_path.write_bytes(retarget_ual._pack_glb({
                "asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}],
                "nodes": u_nodes, "bufferViews": bvs, "accessors": accs,
                "animations": [{"name": "Test_Pose", "samplers": samplers, "channels": channels}],
            }, bin_buf))

            ret = retarget_ual.retarget_ual_clip(ual_path, "Test_Pose", clip_name="test_pose", smooth_passes=0, skeleton_glb=skel_path)

            # Evaluate world positions & rotations for both UAL source and retargeted target at frame 0
            def _eval_world(nodes_list: list[dict], local_rots: dict[str, tuple[float, float, float, float]]):
                par = {ci: pi for pi, n in enumerate(nodes_list) for ci in n.get("children", [])}
                cache = {}
                def _w(i):
                    if i in cache:
                        return cache[i]
                    nm = nodes_list[i]["name"]
                    t = tuple(nodes_list[i]["translation"])
                    r = local_rots.get(nm, tuple(nodes_list[i]["rotation"]))
                    if i in par:
                        pt, pr = _w(par[i])
                        rt = retarget_ual._qrot(pr, t)
                        cache[i] = ((pt[0] + rt[0], pt[1] + rt[1], pt[2] + rt[2]), retarget_ual._qnorm(retarget_ual._qmul(pr, r)))
                    else:
                        cache[i] = (t, r)
                    return cache[i]
                return (
                    {n["name"]: _w(i)[0] for i, n in enumerate(nodes_list)},
                    {n["name"]: _w(i)[1] for i, n in enumerate(nodes_list)},
                )

            _, u_wr_rest = _eval_world(u_nodes, {})
            u_wp, u_wr_anim = _eval_world(u_nodes, src_rots)
            _, o_wr_rest = _eval_world(t_nodes, {})
            o_rots = {b: tuple(kfs[0]["rot_quat"]) for b, kfs in ret["tracks"].items()}
            o_wp, o_wr_anim = _eval_world(t_nodes, o_rots)

            # Spine bones transfer pure world rotation delta from rest (< 0.5 deg) so mismatched
            # internal Pelvis->Spine0 rest chords never induce forward lean.
            for ob, ub in [("Pelvis", "pelvis"), ("Chest", "spine_03"), ("Neck", "neck_01")]:
                dq_u = retarget_ual._qmul(u_wr_anim[ub], retarget_ual._qconj(u_wr_rest[ub]))
                dq_o = retarget_ual._qmul(o_wr_anim[ob], retarget_ual._qconj(o_wr_rest[ob]))
                dot_q = abs(sum(a * b for a, b in zip(dq_u, dq_o)))
                err_deg = math.degrees(2.0 * math.acos(min(1.0, dot_q)))
                self.assertLess(err_deg, 0.5, f"{ob} world-delta mismatch: {err_deg:.3f} deg")

            # Limb bones preserve exact world aim direction (< 0.5 deg) across mismatched rest poses.
            for ob, oc, ub, uc in [
                ("Clavicle.L", "UpperArm.L", "clavicle_l", "upperarm_l"),
                ("UpperArm.L", "Forearm.L", "upperarm_l", "lowerarm_l"),
                ("Forearm.L", "Hand.L", "lowerarm_l", "hand_l"),
            ]:
                va = (u_wp[uc][0] - u_wp[ub][0], u_wp[uc][1] - u_wp[ub][1], u_wp[uc][2] - u_wp[ub][2])
                vb = (o_wp[oc][0] - o_wp[ob][0], o_wp[oc][1] - o_wp[ob][1], o_wp[oc][2] - o_wp[ob][2])
                na = math.sqrt(sum(c * c for c in va))
                nb = math.sqrt(sum(c * c for c in vb))
                dot = max(-1.0, min(1.0, sum((a / na) * (b / nb) for a, b in zip(va, vb))))
                err_deg = math.degrees(math.acos(dot))
                self.assertLess(err_deg, 0.5, f"{ob} aim mismatch on mismatched rest pose: {err_deg:.3f} deg")

            # Verify mirror_lr, bone_mask, and time_slice behavior cleanly
            ret_mirrored = retarget_ual.retarget_ual_clip(
                ual_path,
                "Test_Pose",
                clip_name="test_pose_mirrored",
                smooth_passes=0,
                mirror_lr=True,
                time_slice=(0.0, 1.0),
                skeleton_glb=skel_path,
            )
            o_wp_mir, _ = _eval_world(t_nodes, {b: tuple(kfs[0]["rot_quat"]) for b, kfs in ret_mirrored["tracks"].items()})
            # Left arm world aim reflected across X=0 must match UpperArm.R mirrored aim
            v_l = (o_wp["Forearm.L"][0] - o_wp["UpperArm.L"][0], o_wp["Forearm.L"][1] - o_wp["UpperArm.L"][1], o_wp["Forearm.L"][2] - o_wp["UpperArm.L"][2])
            v_r = (o_wp_mir["Forearm.R"][0] - o_wp_mir["UpperArm.R"][0], o_wp_mir["Forearm.R"][1] - o_wp_mir["UpperArm.R"][1], o_wp_mir["Forearm.R"][2] - o_wp_mir["UpperArm.R"][2])
            v_l_reflected = (-v_l[0], v_l[1], v_l[2])
            nl = math.sqrt(sum(c * c for c in v_l_reflected))
            nr = math.sqrt(sum(c * c for c in v_r))
            mir_err = math.degrees(math.acos(max(-1.0, min(1.0, sum((a / nl) * (b / nr) for a, b in zip(v_l_reflected, v_r))))))
            self.assertLess(mir_err, 0.5, f"mirror_lr aim mismatch: {mir_err:.3f} deg")

            ret_masked = retarget_ual.retarget_ual_clip(
                ual_path,
                "Test_Pose",
                clip_name="test_pose_masked_r",
                smooth_passes=0,
                mirror_lr=True,
                bone_mask="right_arm",
                skeleton_glb=skel_path,
            )
            self.assertNotIn("Pelvis", ret_masked["tracks"])
            self.assertNotIn("UpperArm.L", ret_masked["tracks"])
            self.assertIn("UpperArm.R", ret_masked["tracks"])
            self.assertEqual(ret_masked["tracks"]["UpperArm.R"], ret_mirrored["tracks"]["UpperArm.R"])

    def test_clothing_morph_world_transforms_region_partitioning_and_xpbd_preservation(self) -> None:
        """Verify glTF node transforms, torso/thigh isolation, XPBD physics preservation, and 5 adult canonical morphs."""
        import numpy as np
        from oasis import clothing_morph, forge3d

        canon_morphs = ["female", "slim", "muscular", "large", "proportions"]
        joint_names = ["Chest", "UpperArm.L", "Thigh.L", "Thigh.R", "Anatomy.1", "HairBack.1", "WingMid.L", "WeaponHand.L"]

        # Synthetic body in mesh-local space offset by node translation [0, -1.0, 0] (world space puts Chest at y=1.30, Thighs at y=0.70)
        b_pos_w = np.array([
            [0.10, 1.30, 0.08],   # 0: right-torso/chest near armpit
            [0.125, 1.32, 0.00],  # 1: armpit edge (Chest, distance 0.018 from 0.140)
            [0.150, 1.31, 0.00],  # 2: UpperArm.L closer to 0.140 (distance 0.010) -> must be excluded by partition!
            [0.03, 0.72, 0.04],   # 3: Thigh.L inner
            [-0.015, 0.72, 0.04], # 4: Thigh.R inner (closer to +0.008 query at x=+0.008 -> tests L/R isolation!)
        ], dtype=np.float32)
        b_norm_w = np.array([
            [0.0, 0.0, 1.0],
            [1.0, 0.0, 0.0],
            [1.0, 0.0, 0.0],
            [0.0, 0.0, 1.0],
            [0.0, 0.0, 1.0],
        ], dtype=np.float32)
        # Joint rows: v0=Chest, v1=Chest, v2=UpperArm.L, v3=Thigh.L, v4=Thigh.R
        b_joints = np.array([
            [0, 0, 0, 0],
            [0, 0, 0, 0],
            [1, 0, 0, 0],
            [2, 0, 0, 0],
            [3, 0, 0, 0],
        ], dtype=np.uint16)
        b_weights = np.tile(np.array([[1.0, 0.0, 0.0, 0.0]], dtype=np.float32), (5, 1))

        # Body GLB sits at node translation [0, -1.0, 0] -> mesh-local Y is world_Y + 1.0
        b_pos_local = b_pos_w - np.array([0.0, -1.0, 0.0], dtype=np.float32)
        b_bin = bytearray()
        b_bvs: list[dict] = []
        b_accs: list[dict] = []

        def _add(buf, bvs, accs, arr: np.ndarray, comp: int, typ: str, target: int | None = 34962) -> int:
            raw = arr.tobytes()
            off = len(buf)
            buf.extend(raw)
            bv = {"buffer": 0, "byteOffset": off, "byteLength": len(raw)}
            if target is not None:
                bv["target"] = target
            bvs.append(bv)
            accs.append({"bufferView": len(bvs) - 1, "byteOffset": 0, "componentType": comp, "count": int(arr.shape[0]), "type": typ})
            return len(accs) - 1

        bp_acc = _add(b_bin, b_bvs, b_accs, b_pos_local, 5126, "VEC3")
        bn_acc = _add(b_bin, b_bvs, b_accs, b_norm_w, 5126, "VEC3")
        bj_acc = _add(b_bin, b_bvs, b_accs, b_joints, 5123, "VEC4")
        bw_acc = _add(b_bin, b_bvs, b_accs, b_weights, 5126, "VEC4")
        b_targets = []
        for idx, _mname in enumerate(canon_morphs):
            delta = b_norm_w * (0.015 + 0.002 * idx)
            b_targets.append({"POSITION": _add(b_bin, b_bvs, b_accs, delta.astype(np.float32), 5126, "VEC3")})

        # 8 joint nodes + 1 mesh node at translation [0, -1, 0] + IBM identity
        ibm = np.tile(np.eye(4, dtype=np.float32), (len(joint_names), 1, 1)).reshape(-1, 16)
        ibm_acc = _add(b_bin, b_bvs, b_accs, ibm, 5126, "MAT4", target=None)
        nodes = [{"name": jn} for jn in joint_names]
        nodes.append({"name": "BodyMesh", "mesh": 0, "skin": 0, "translation": [0.0, -1.0, 0.0]})
        body_glb = forge3d._pack_glb({
            "asset": {"version": "2.0"},
            "scene": 0,
            "scenes": [{"nodes": list(range(len(nodes)))}],
            "nodes": nodes,
            "skins": [{"joints": list(range(len(joint_names))), "inverseBindMatrices": ibm_acc}],
            "meshes": [{
                "name": "BodyMesh",
                "primitives": [{"attributes": {"POSITION": bp_acc, "NORMAL": bn_acc, "JOINTS_0": bj_acc, "WEIGHTS_0": bw_acc}, "targets": b_targets}],
                "extras": {"targetNames": canon_morphs},
            }],
            "buffers": [{"byteLength": len(b_bin)}],
            "bufferViews": b_bvs,
            "accessors": b_accs,
        }, bytes(b_bin))

        # Synthetic cloth/attachment GLB translated in node transform to +1.0 Y (local Y is world_Y - 1.0)
        # Verts:
        # 0: torso armpit test [0.140, 1.31, 0.0] -> closer to v2(UpperArm.L at 0.16) than v1(Chest at 0.13), MUST bind Chest!
        # 1: left thigh test [0.008, 0.72, 0.04] -> closer to v4(Thigh.R at -0.015) than v3(Thigh.L at 0.03), MUST bind Thigh.L!
        # 2: ClothFront.L.1 XPBD physics vert -> must preserve ClothFront.L.1 weight
        # 3: HairBack.1 XPBD physics vert -> must preserve HairBack.1 weight
        # 4: WingMid.L XPBD physics vert -> must preserve WingMid.L weight
        c_pos_w = np.array([
            [0.140, 1.31, 0.00],
            [0.008, 0.72, 0.043],
            [0.09, 0.70, 0.10],
            [0.00, 1.45, -0.10],
            [-0.44, 1.48, -0.22],
        ], dtype=np.float32)
        c_pos_local = c_pos_w - np.array([0.0, 1.0, 0.0], dtype=np.float32)
        c_joints = np.array([
            [0, 0, 0, 0],
            [0, 0, 0, 0],
            [4, 0, 0, 0],  # ClothFront.L.1
            [5, 0, 0, 0],  # HairBack.1
            [6, 0, 0, 0],  # WingMid.L
        ], dtype=np.uint16)
        c_weights = np.tile(np.array([[1.0, 0.0, 0.0, 0.0]], dtype=np.float32), (5, 1))
        c_bin = bytearray()
        c_bvs: list[dict] = []
        c_accs: list[dict] = []
        cp_acc = _add(c_bin, c_bvs, c_accs, c_pos_local, 5126, "VEC3")
        cj_acc = _add(c_bin, c_bvs, c_accs, c_joints, 5123, "VEC4")
        cw_acc = _add(c_bin, c_bvs, c_accs, c_weights, 5126, "VEC4")
        c_ibm_acc = _add(c_bin, c_bvs, c_accs, ibm, 5126, "MAT4", target=None)
        c_nodes = [{"name": jn} for jn in joint_names]
        c_nodes.append({"name": "ClothMesh", "mesh": 0, "skin": 0, "translation": [0.0, 1.0, 0.0]})
        cloth_glb = forge3d._pack_glb({
            "asset": {"version": "2.0"},
            "scene": 0,
            "scenes": [{"nodes": list(range(len(c_nodes)))}],
            "nodes": c_nodes,
            "skins": [{"joints": list(range(len(joint_names))), "inverseBindMatrices": c_ibm_acc}],
            "meshes": [{"name": "ClothMesh", "primitives": [{"attributes": {"POSITION": cp_acc, "JOINTS_0": cj_acc, "WEIGHTS_0": cw_acc}}]}],
            "buffers": [{"byteLength": len(c_bin)}],
            "bufferViews": c_bvs,
            "accessors": c_accs,
        }, bytes(c_bin))

        out_bytes, rep = clothing_morph.conform_clothing_glb_to_body_glb(
            cloth_glb,
            body_glb,
            region="auto",
            transfer_weights=True,
            preserve_cloth_weights=True,
        )
        self.assertEqual(rep["morph_targets"], canon_morphs)
        og, ob = forge3d._parse_glb_chunks(out_bytes)
        prim_out = og["meshes"][0]["primitives"][0]
        # Base cloth position was NEVER ground_y shifted
        pos_out = clothing_morph._read_accessor_array(og, ob, prim_out["attributes"]["POSITION"])
        self.assertTrue(np.allclose(pos_out, c_pos_local, atol=1e-5))
        # All 7 morph targets present and push v1 outward along +Z (>= +0.014m)
        self.assertEqual(len(prim_out["targets"]), len(canon_morphs))
        for ti in range(len(canon_morphs)):
            d_arr = clothing_morph._read_accessor_array(og, ob, prim_out["targets"][ti]["POSITION"])
            self.assertGreater(float(d_arr[1, 2]), 0.014)

        j_out = clothing_morph._read_accessor_array(og, ob, prim_out["attributes"]["JOINTS_0"])
        w_out = clothing_morph._read_accessor_array(og, ob, prim_out["attributes"]["WEIGHTS_0"])
        # Normalized weights sum == 1.0 across all rows
        self.assertTrue(np.allclose(np.sum(w_out, axis=1), 1.0, atol=1e-5))
        # Armpit isolation: v0 (x=0.148 < 0.22 in upper_body auto-detect) must bind Chest (0), NOT UpperArm.L (1)
        self.assertEqual(int(j_out[0, 0]), 0)
        # Inner-thigh isolation: v1 (x=+0.008) must bind Thigh.L (2), NOT Thigh.R (3)
        self.assertEqual(int(j_out[1, 0]), 2)
        # XPBD physics bones preserved
        self.assertEqual(int(j_out[2, 0]), 4)  # Anatomy.1
        self.assertEqual(int(j_out[3, 0]), 5)  # HairBack.1
        self.assertEqual(int(j_out[4, 0]), 6)  # WingMid.L

    def test_forge_pack_modular_slots_and_hide_slots_validation(self) -> None:
        """Verify forge-pack validates eyebrows/pelvis_attachment and Item.hide_slots on a synthetic plugin."""
        import json
        import subprocess
        import tempfile
        from oasis.routes import oasis as oasis_routes

        forge_pack = oasis_routes.resolve_engine_binary("forge-pack")
        if forge_pack is None:
            self.skipTest("forge-pack binary not built")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            plug = root / "synth_mask.oesp"
            lo = root / "loadorder.yaml"
            (plug / "meshes" / "props").mkdir(parents=True, exist_ok=True)
            (plug / "records" / "elements").mkdir(parents=True, exist_ok=True)
            (plug / "records" / "items").mkdir(parents=True, exist_ok=True)
            (plug / "records" / "actors").mkdir(parents=True, exist_ok=True)
            (plug / "plugin.yaml").write_text(
                "schema_version: 1\nid: synth_mask\nkind: master\nversion: 0.1.0\nauthor: test\nmasters: []\ndescription: synthetic\n",
                encoding="utf-8",
            )
            lo.write_text(
                "schema_version: 1\nactive_plugin: synth_mask.oesp\nplugins:\n- path: synth_mask.oesp\n  enabled: true\n",
                encoding="utf-8",
            )
            (plug / "elements.yaml").write_text(
                "schema_version: 1\nelements:\n  - { index: 0, symbol: Si, name: Silicon, category: metalloid, density_kg_m3: 2330.0, melt_c: 1414.0, boil_or_ignite_c: 3265.0, thermal_conductivity: 149.0, base_albedo_rgb: [0.5, 0.5, 0.5], metallic: 0.2, roughness: 0.5, subsurface: 0.0, luminescence: 0.0, thin_film_iridescence: 0.0, oxidizes: false, pyrolyzes_to: null }\n",
                encoding="utf-8",
            )
            (plug / "meshes" / "props" / "dummy.glb").write_bytes(
                # Minimal valid GLB vertex buffer via forge3d
                __import__("oasis.forge3d", fromlist=["_pack_glb"])._pack_glb(
                    {"asset": {"version": "2.0"}, "buffers": [{"byteLength": 4}], "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": 4}]},
                    b"\x00\x00\x00\x00",
                )
            )
            (plug / "records" / "actors" / "hero.yaml").write_text(
                "record_type: Actor\nlocal_id: 10\neditor_id: synth_mask:hero\ndata:\n  archetype: humanoid\n  height_m: 1.7\n  mind: { controller: reflex, default_posture: standing, packages: [] }\n  body_parts: { body: { material_mg: { Si: 10000 } } }\n  body_meshes:\n    eyebrows: meshes/props/dummy.glb\n    head_mount: meshes/props/dummy.glb\n    back: meshes/props/dummy.glb\n    tail: meshes/props/dummy.glb\n    pelvis: meshes/props/dummy.glb\n",
                encoding="utf-8",
            )
            (plug / "records" / "items" / "wrap.yaml").write_text(
                "record_type: Item\nlocal_id: 20\neditor_id: synth_mask:wrap\ndata:\n  item_class: Armor\n  mesh_archetype: armor\n  dimensions_m: [0.4, 0.4, 0.2]\n  apparel_slot: lower_body\n  worn_mesh_path: meshes/props/dummy.glb\n  hide_slots: [pelvis, pelvis_attachment, footwear]\n  parts: { cloth: { material_mg: { Si: 5000 } } }\n",
                encoding="utf-8",
            )
            (plug / "records" / "actors" / "legacy_hero.yaml").write_text(
                "record_type: Actor\nlocal_id: 11\neditor_id: synth_mask:legacy_hero\ndata:\n  archetype: humanoid\n  height_m: 1.7\n  mind: { controller: reflex, default_posture: standing, packages: [] }\n  body_parts: { body: { material_mg: { Si: 10000 } } }\n  body_meshes:\n    wings: meshes/props/dummy.glb\n    pelvis_attachment: meshes/props/dummy.glb\n",
                encoding="utf-8",
            )
            res = subprocess.run([str(forge_pack), "validate", str(lo), "--json"], capture_output=True, text=True)
            rep = json.loads(res.stdout)
            self.assertTrue(rep["ok"], rep)

            # Reject unknown hide_slots entry
            (plug / "records" / "items" / "bad_wrap.yaml").write_text(
                "record_type: Item\nlocal_id: 21\neditor_id: synth_mask:bad_wrap\ndata:\n  item_class: Armor\n  mesh_archetype: armor\n  dimensions_m: [0.4, 0.4, 0.2]\n  apparel_slot: lower_body\n  worn_mesh_path: meshes/props/dummy.glb\n  hide_slots: [invalid_slot_name]\n  parts: { cloth: { material_mg: { Si: 5000 } } }\n",
                encoding="utf-8",
            )
            res_bad = subprocess.run([str(forge_pack), "validate", str(lo), "--json"], capture_output=True, text=True)
            rep_bad = json.loads(res_bad.stdout)
            self.assertFalse(rep_bad["ok"])
            self.assertTrue(any(e["code"] == "E_SCHEMA_INVALID" for e in rep_bad["errors"]), rep_bad["errors"])

    def test_forge_pack_cloth_sim_validation(self) -> None:
        """Verify forge-pack validates Item.cloth_sim pin_mode and collider_groups on a synthetic plugin."""
        import json
        import subprocess
        import tempfile
        from oasis.routes import oasis as oasis_routes

        forge_pack = oasis_routes.resolve_engine_binary("forge-pack")
        if forge_pack is None:
            self.skipTest("forge-pack binary not built")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            plug = root / "synth_cloth.oesp"
            lo = root / "loadorder.yaml"
            (plug / "meshes" / "props").mkdir(parents=True, exist_ok=True)
            (plug / "records" / "items").mkdir(parents=True, exist_ok=True)
            (plug / "plugin.yaml").write_text(
                "schema_version: 1\nid: synth_cloth\nkind: master\nversion: 0.1.0\nauthor: test\nmasters: []\ndescription: synthetic\n",
                encoding="utf-8",
            )
            lo.write_text(
                "schema_version: 1\nactive_plugin: synth_cloth.oesp\nplugins:\n- path: synth_cloth.oesp\n  enabled: true\n",
                encoding="utf-8",
            )
            (plug / "elements.yaml").write_text(
                "schema_version: 1\nelements:\n  - { index: 0, symbol: Si, name: Silicon, category: metalloid, density_kg_m3: 2330.0, melt_c: 1414.0, boil_or_ignite_c: 3265.0, thermal_conductivity: 149.0, base_albedo_rgb: [0.5, 0.5, 0.5], metallic: 0.2, roughness: 0.5, subsurface: 0.0, luminescence: 0.0, thin_film_iridescence: 0.0, oxidizes: false, pyrolyzes_to: null }\n",
                encoding="utf-8",
            )
            (plug / "meshes" / "props" / "dummy.glb").write_bytes(
                __import__("oasis.forge3d", fromlist=["_pack_glb"])._pack_glb(
                    {"asset": {"version": "2.0"}, "buffers": [{"byteLength": 4}], "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": 4}]},
                    b"\x00\x00\x00\x00",
                )
            )
            item_path = plug / "records" / "items" / "skirt.yaml"
            item_path.write_text(
                "record_type: Item\nlocal_id: 30\neditor_id: synth_cloth:skirt\ndata:\n  item_class: Armor\n  mesh_archetype: armor\n  dimensions_m: [0.4, 0.5, 0.3]\n  apparel_slot: waist_wrap\n  worn_mesh_path: meshes/props/dummy.glb\n  cloth_sim:\n    enabled: true\n    pin_mode: waistband_y\n    pin_threshold: 0.955\n    structural_compliance: 0.00001\n    shear_compliance: 0.0002\n    bend_compliance: 0.004\n    damping: 0.92\n    thickness_m: 0.0022\n    collider_groups: [pelvis, thighs, calves]\n  parts: { silk: { material_mg: { Si: 5000 } } }\n",
                encoding="utf-8",
            )
            rep_ok = json.loads(subprocess.run([str(forge_pack), "validate", str(lo), "--json"], capture_output=True, text=True).stdout)
            self.assertTrue(rep_ok["ok"], rep_ok)

            # Reject invalid pin_mode
            item_path.write_text(
                "record_type: Item\nlocal_id: 30\neditor_id: synth_cloth:skirt\ndata:\n  item_class: Armor\n  mesh_archetype: armor\n  dimensions_m: [0.4, 0.5, 0.3]\n  apparel_slot: waist_wrap\n  worn_mesh_path: meshes/props/dummy.glb\n  cloth_sim:\n    enabled: true\n    pin_mode: invalid_mode\n    collider_groups: [pelvis]\n  parts: { silk: { material_mg: { Si: 5000 } } }\n",
                encoding="utf-8",
            )
            rep_bad_pin = json.loads(subprocess.run([str(forge_pack), "validate", str(lo), "--json"], capture_output=True, text=True).stdout)
            self.assertFalse(rep_bad_pin["ok"])
            self.assertTrue(any(e["code"] == "E_SCHEMA_INVALID" for e in rep_bad_pin["errors"]), rep_bad_pin["errors"])

            # Reject invalid collider_groups entry
            item_path.write_text(
                "record_type: Item\nlocal_id: 30\neditor_id: synth_cloth:skirt\ndata:\n  item_class: Armor\n  mesh_archetype: armor\n  dimensions_m: [0.4, 0.5, 0.3]\n  apparel_slot: waist_wrap\n  worn_mesh_path: meshes/props/dummy.glb\n  cloth_sim:\n    enabled: true\n    pin_mode: waistband_y\n    collider_groups: [pelvis, wings_bad]\n  parts: { silk: { material_mg: { Si: 5000 } } }\n",
                encoding="utf-8",
            )
            rep_bad_col = json.loads(subprocess.run([str(forge_pack), "validate", str(lo), "--json"], capture_output=True, text=True).stdout)
            self.assertFalse(rep_bad_col["ok"])
            self.assertTrue(any(e["code"] == "E_SCHEMA_INVALID" for e in rep_bad_col["errors"]), rep_bad_col["errors"])

    def test_phase1_morphs_vfs_override_and_worn_mesh_path_tracking(self) -> None:
        """Verify forge-pack VFS discovers morphs/ across .oesm + .oesp overrides and tracks worn_mesh_path without bogus auto-records."""
        forge_pack = REPO_ROOT / "packages/oasis/engine/target/release/forge-pack"
        if not forge_pack.is_file():
            self.skipTest("forge-pack binary not built")

        with tempfile.TemporaryDirectory(prefix="oasis_morph_vfs_") as td:
            root = Path(td)
            m_dir = root / "synth_base.oesm"
            p_dir = root / "synth_ext.oesp"
            for d, pid, pkind, masters_line in (
                (m_dir, "synth_base", "master", "masters: []"),
                (p_dir, "synth_ext", "plugin", "masters:\n  - synth_base"),
            ):
                (d / "morphs" / "actors" / "humanoid").mkdir(parents=True, exist_ok=True)
                (d / "plugin.yaml").write_text(
                    f"schema_version: 1\nid: {pid}\nkind: {pkind}\nversion: 0.1.0\nauthor: Test\n{masters_line}\ndescription: Synthetic\n",
                    encoding="utf-8",
                )
            (m_dir / "elements.yaml").write_text(
                "schema_version: 1\nelements:\n  - symbol: Si\n    name: Silicon\n    index: 0\n    category: metalloid\n    density_kg_m3: 2330.0\n    thermal_conductivity: 149.0\n    base_albedo_rgb: [0.5, 0.5, 0.5]\n    metallic: 0.0\n    roughness: 0.5\n    subsurface: 0.0\n    luminescence: 0.0\n    thin_film_iridescence: 0.0\n    oxidizes: false\n    pyrolyzes_to: null\n",
                encoding="utf-8",
            )
            (m_dir / "records" / "cells").mkdir(parents=True, exist_ok=True)
            (m_dir / "records" / "cells" / "room.yaml").write_text(
                "record_type: Cell\nlocal_id: 256\neditor_id: synth_base:cell_room\ndata:\n  display_name: Room\n  interior: true\n  ambient_temp_k: 293.15\n  bounds_m: [8.0, 4.0, 8.0]\n  placed_refs: []\n",
                encoding="utf-8",
            )
            (m_dir / "morphs" / "actors" / "humanoid" / "synth_bank.yaml").write_text(
                "schema_version: 1\nsource: base\n", encoding="utf-8"
            )
            (p_dir / "morphs" / "actors" / "humanoid" / "synth_bank.yaml").write_text(
                "schema_version: 1\nsource: ext_override\n", encoding="utf-8"
            )
            (p_dir / "morphs" / "actors" / "humanoid" / "synth_extra.yaml").write_text(
                "schema_version: 1\nsource: ext_addition\n", encoding="utf-8"
            )

            # Put a valid minimal GLB at meshes/armor/synth_worn.glb referenced ONLY via worn_mesh_path
            _write_synthetic_octahedron_glb(m_dir / "meshes" / "armor" / "synth_worn.glb")
            (m_dir / "records" / "items").mkdir(parents=True, exist_ok=True)
            (m_dir / "records" / "items" / "tunic.yaml").write_text(
                "record_type: Item\nlocal_id: 10\neditor_id: synth_base:item_tunic\ndata:\n  item_class: Armor\n  mesh_archetype: armor\n  dimensions_m: [0.4, 0.6, 0.25]\n  apparel_slot: outfit\n  worn_mesh_path: meshes/armor/synth_worn.glb\n  parts:\n    cloth:\n      material_mg: { Si: 1000 }\n",
                encoding="utf-8",
            )

            lo = root / "loadorder.yaml"
            lo.write_text(
                "schema_version: 1\nactive_plugin: synth_ext.oesp\nplugins:\n  - path: synth_base.oesm\n    enabled: true\n  - path: synth_ext.oesp\n    enabled: true\n",
                encoding="utf-8",
            )
            opak = root / "synth.opak"
            cp = subprocess.run([str(forge_pack), "build", str(lo), "--out", str(opak)], capture_output=True, text=True)
            self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)

            from oasis.routes.oasis import _ASSET_ROOTS
            self.assertIn("morphs", _ASSET_ROOTS)

            raw = opak.read_bytes()
            self.assertEqual(raw[:4], b"OPAK")
            body_len = struct.unpack_from("<I", raw, 40)[0]
            payload = json.loads(raw[44 : 44 + body_len].decode("utf-8"))
            vfs_map = {a["virtual_path"]: a for a in payload.get("vfs_assets", [])}
            self.assertIn("morphs/actors/humanoid/synth_bank.yaml", vfs_map)
            self.assertEqual(vfs_map["morphs/actors/humanoid/synth_bank.yaml"]["winning_plugin"], "synth_ext")
            self.assertIn("morphs/actors/humanoid/synth_extra.yaml", vfs_map)
            auto_dups = [r for r in payload.get("records", []) if r.get("data", {}).get("auto_discovered")]
            self.assertEqual(auto_dups, [], f"Unexpected auto-discovered records: {auto_dups}")

    def test_zero_mixar_references_in_oasis_package(self) -> None:
        """Ensure all legacy Mixar strings have been removed from packages/oasis/."""
        oasis_root = Path(__file__).resolve().parents[2] / "packages" / "oasis"
        hits: list[str] = []
        for p in oasis_root.rglob("*"):
            if not p.is_file():
                continue
            if any(part in ("target", "__pycache__", ".git") for part in p.parts):
                continue
            if p.suffix.lower() not in (".py", ".js", ".ts", ".rs", ".wgsl", ".yaml", ".yml", ".json", ".md", ".html", ".css"):
                continue
            txt = p.read_text(encoding="utf-8", errors="ignore")
            if "mixar" in txt.lower():
                hits.append(str(p.relative_to(oasis_root)))
        self.assertEqual(hits, [], f"Residual Mixar references found: {hits}")

    def test_build_ck_catalog_does_not_inline_glb_animation_tracks(self) -> None:
        """Verify build_ck_catalog keeps Animation records lightweight instead of embedding full GLB keyframe tracks."""
        import inspect
        from oasis.routes import oasis as oasis_routes

        src = inspect.getsource(oasis_routes.build_ck_catalog)
        self.assertNotIn("read_animation_form_tracks", src)

    def test_vfs_last_wins_animation_override_and_no_store_headers(self) -> None:
        """Verify .oesp animation GLB overrides win over .oesm in forge-pack + Flask /vfs + /ck/animation/tracks with no-store."""
        import hashlib
        import json
        import struct
        import subprocess
        import tempfile
        from flask import Flask
        from oasis.routes import oasis as oasis_routes

        forge_pack = REPO_ROOT / "packages/oasis/engine/target/release/forge-pack"
        if not forge_pack.is_file():
            self.skipTest("forge-pack binary not built")

        # 1. Synthetic last-wins override check in forge-pack
        with tempfile.TemporaryDirectory(prefix="oasis_vfs_anim_override_") as td:
            root = Path(td)
            base = root / "synth_base.oesm"
            mod = root / "synth_mod.oesp"
            (base / "animations").mkdir(parents=True)
            (base / "records/animations").mkdir(parents=True)
            (mod / "animations").mkdir(parents=True)
            (mod / "records/animations").mkdir(parents=True)
            (base / "plugin.yaml").write_text(
                "schema_version: 1\nid: synth_base\nkind: master\nversion: 0.1.0\nauthor: Test\nmasters: []\ndescription: b\n",
                encoding="utf-8",
            )
            (base / "elements.yaml").write_text(
                "schema_version: 1\nelements:\n  - { index: 0, symbol: Si, name: Silicon, category: metalloid, density_kg_m3: 2330.0, thermal_conductivity: 149.0, base_albedo_rgb: [0.5, 0.5, 0.5], metallic: 0.0, roughness: 0.5, subsurface: 0.0, luminescence: 0.0, thin_film_iridescence: 0.0, oxidizes: false, pyrolyzes_to: null }\n",
                encoding="utf-8",
            )
            (mod / "plugin.yaml").write_text(
                "schema_version: 1\nid: synth_mod\nkind: plugin\nversion: 0.1.0\nauthor: Test\nmasters: [synth_base]\ndescription: m\n",
                encoding="utf-8",
            )
            base_bytes = b"glTF_BASE_IDLE_PLACEHOLDER_BYTES"
            mod_bytes = b"glTF_MOD_OVERRIDE_IDLE_BYTES_123456"
            (base / "animations/idle_breathe.glb").write_bytes(base_bytes)
            (mod / "animations/idle_breathe.glb").write_bytes(mod_bytes)
            (base / "records/animations/synth_idle.yaml").write_text(
                "record_type: Animation\nlocal_id: 1\neditor_id: synth_base:anim_idle_breathe\ndata:\n  clip_name: idle_breathe\n  category: Idle\n  duration_s: 1.0\n  looping: true\n  full_body: true\n  clip_path: animations/idle_breathe.glb\n",
                encoding="utf-8",
            )
            (mod / "records/animations/synth_idle_ov.yaml").write_text(
                "record_type: Animation\noverride: synth_base:anim_idle_breathe\ndata:\n  clip_name: idle_breathe\n  clip_path: animations/idle_breathe.glb\n",
                encoding="utf-8",
            )
            lo = root / "loadorder.yaml"
            lo.write_text(
                "schema_version: 1\nactive_plugin: synth_mod.oesp\nplugins:\n  - path: synth_base.oesm\n    enabled: true\n  - path: synth_mod.oesp\n    enabled: true\n",
                encoding="utf-8",
            )
            opak = root / "synth.opak"
            cp = subprocess.run([str(forge_pack), "build", str(lo), "--out", str(opak)], capture_output=True, text=True)
            self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
            raw = opak.read_bytes()
            body_len = struct.unpack_from("<I", raw, 40)[0]
            payload = json.loads(raw[44 : 44 + body_len].decode("utf-8"))
            vmap = {a["virtual_path"]: a for a in payload.get("vfs_assets", [])}
            self.assertEqual(vmap["animations/idle_breathe.glb"]["winning_plugin"], "synth_mod")
            self.assertEqual(vmap["animations/idle_breathe.glb"]["byte_len"], len(mod_bytes))

        # 2. Live server & world.opak verification when sanctuary.oesp overrides core:anim_idle_breathe
        sanc_anim = REPO_ROOT / "data/oasis/plugins/sanctuary.oesp/animations/idle_breathe.glb"
        world_opak = REPO_ROOT / "data/oasis/world.opak"
        if sanc_anim.is_file() and world_opak.is_file():
            app = Flask(__name__)
            app.register_blueprint(oasis_routes.oasis_bp, url_prefix="/api/oasis")
            client = app.test_client()

            resp = client.get("/api/oasis/vfs/animations/idle_breathe.glb")
            self.assertEqual(resp.status_code, 200)
            self.assertIn("no-store", resp.headers.get("Cache-Control", ""))
            expected_bytes = sanc_anim.read_bytes()
            self.assertEqual(len(resp.data), len(expected_bytes))
            self.assertEqual(hashlib.sha256(resp.data).hexdigest(), hashlib.sha256(expected_bytes).hexdigest())

            tr_resp = client.get("/api/oasis/ck/animation/tracks?editor_id=core:anim_idle_breathe&rev=1")
            self.assertEqual(tr_resp.status_code, 200)
            self.assertIn("no-store", tr_resp.headers.get("Cache-Control", ""))

            w_raw = world_opak.read_bytes()
            w_len = struct.unpack_from("<I", w_raw, 40)[0]
            w_payload = json.loads(w_raw[44 : 44 + w_len].decode("utf-8"))
            w_vmap = {a["virtual_path"]: a for a in w_payload.get("vfs_assets", [])}
            self.assertEqual(w_vmap["animations/idle_breathe.glb"]["winning_plugin"], "sanctuary")
            self.assertEqual(w_vmap["animations/idle_breathe.glb"]["byte_len"], len(expected_bytes))


if __name__ == "__main__":
    unittest.main()
