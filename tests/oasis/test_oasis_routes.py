import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGES_DIR = REPO_ROOT / "packages"
if str(PACKAGES_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGES_DIR))

from shell.paths import ensure_packages_path

ensure_packages_path()

from flask import Flask
from oasis.routes.oasis import (
    LOADORDER_PATH,
    PLUGINS_DIR,
    POOLS_STATE_PATH,
    _body_morphs_for_records,
    _run_cli_json,
    oasis_bp,
    resolve_engine_binary,
    stop_game_process,
)
from sanctuary.core.openhands_harness import OasisEngineAction, _OasisEngineExecutor


class OasisBuilderRoutesTests(unittest.TestCase):
    def test_staged_animation_blend_compiles_with_opak_and_attaches_shield_prop(self):
        from oasis.forge3d import (
            build_animation_blend_file,
            detect_dcc_executable,
            staged_animation_blend_path,
        )
        from oasis.routes.oasis import _ensure_staging_plugin, compile_world, inspect_form

        dcc_exe = detect_dcc_executable()
        if not dcc_exe:
            self.skipTest("Blender/Mixar executable not installed")

        staging_dir = _ensure_staging_plugin()
        blend_path = staged_animation_blend_path("core:anim_shield_block", staging_dir)
        if blend_path.exists():
            blend_path.unlink()

        try:
            bp, created = build_animation_blend_file(
                "core:anim_shield_block",
                "shield_block",
                REPO_ROOT,
                blend_path,
            )
            self.assertTrue(created)
            self.assertTrue(bp.is_file())

            # Reopening preserves existing .blend
            bp2, created2 = build_animation_blend_file(
                "core:anim_shield_block",
                "shield_block",
                REPO_ROOT,
                blend_path,
            )
            self.assertFalse(created2)
            self.assertEqual(bp2, bp)

            # Verify shield prop attachment and modify Forearm.L keyframe in .blend
            verify_py = Path(tempfile.gettempdir()) / "oasis_verify_shield_prop.py"
            verify_py.write_text(
                "\n".join([
                    "import bpy",
                    "rig = bpy.data.objects['OasisHumanoid']",
                    "nodes = [o for o in bpy.data.objects if o.get('oasis_attach_node')]",
                    "props = [o for o in bpy.data.objects if o.get('oasis_preview_prop') and not o.get('oasis_attach_node')]",
                    "assert len(nodes) == 1 and len(props) == 1, (nodes, props)",
                    "n = nodes[0]",
                    "p = props[0]",
                    "assert n.parent == rig and n.parent_type == 'BONE' and n.parent_bone == 'Forearm.L' and not n.hide_select",
                    "assert p.parent == n and not p.hide_select",
                    "bpy.context.view_layer.objects.active = rig",
                    "bpy.ops.object.mode_set(mode='POSE')",
                    "bpy.context.scene.frame_set(1)",
                    "pb = rig.pose.bones['Forearm.L']",
                    "pb.rotation_quaternion = (0.7071068, -0.7071068, 0.0, 0.0)",
                    "pb.keyframe_insert(data_path='rotation_quaternion', frame=1)",
                    "bpy.ops.wm.save_as_mainfile(filepath=bpy.data.filepath)",
                ]) + "\n",
                encoding="utf-8",
            )
            try:
                proc = subprocess.run(
                    [str(dcc_exe), "--background", str(bp), "--python-exit-code", "1", "--python", str(verify_py)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
            finally:
                verify_py.unlink(missing_ok=True)
            self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)

            # compile_world() must compile the newer .blend into YAML + world.opak
            rep = compile_world()
            self.assertTrue(rep["ok"], msg=rep)
            insp = inspect_form("core:anim_shield_block")
            self.assertEqual(insp["winning_plugin"], "staging")
            self.assertEqual(insp["data"].get("preview_weapon"), "sanctuary:item_aegis_shield")
            self.assertAlmostEqual(insp["data"]["tracks"]["Forearm.L"][0]["rot_deg"][0], -90.0, delta=1.0)
        finally:
            rev = self.client.post("/api/oasis/ck/forge3d/revert", json={"editor_id": "core:anim_shield_block"})
            self.assertEqual(rev.status_code, 200, msg=rev.get_data(as_text=True))
            self.assertFalse(blend_path.exists())

    def test_body_morphs_read_shape_keys_from_actor_glb(self):
        morphs = _body_morphs_for_records(
            [{"record_type": "Actor", "data": {"body_meshes": {"body": "meshes/actors/humanoid/male_body.glb"}}}]
        )
        self.assertIn("Muscular", morphs["meshes/actors/humanoid/male_body.glb"])

    def test_scripts_endpoint_and_slm_short_action_matching(self):
        from packages.oasis.slm_sidecar import _parse_slm_json_response

        res = self.client.get("/api/oasis/scripts")
        self.assertEqual(res.status_code, 200, msg=res.get_data(as_text=True))
        data = res.get_json()
        self.assertTrue(data["ok"])
        ids = {s["header"]["id"] for s in data["scripts"]}
        self.assertIn("sanctuary:sebile_mind", ids)
        self.assertIn("core:light_candle", ids)
        self.assertIn("core:force_pulse", ids)

        act, spk = _parse_slm_json_response(
            '{"action": "dance", "speech": "Gladly! Let us dance by the water."}',
            ["core:act_stay", "core:act_dance", "sanctuary:act_pulse_wings"],
            True,
        )
        self.assertEqual(act, "core:act_dance")
        self.assertIn("dance", spk)

    def test_scripts_save_validates_and_rolls_back(self):
        from pathlib import Path
        res = self.client.get("/api/oasis/scripts")
        self.assertEqual(res.status_code, 200)
        scripts = res.get_json()["scripts"]
        target = next(s for s in scripts if s["header"]["id"] == "core:light_candle")
        orig_source = target["source"]
        disk_path = next(Path("packages/oasis/plugins").glob(f"{target['plugin_id']}.oes*/{target['rel_path']}"))

        bad = self.client.post(
            "/api/oasis/scripts/save",
            json={"script_id": "core:light_candle", "source": "bad {{{ syntax"},
        )
        self.assertEqual(bad.status_code, 400, msg=bad.get_data(as_text=True))
        self.assertEqual(
            disk_path.read_text(encoding="utf-8").replace("\r\n", "\n"),
            orig_source.replace("\r\n", "\n"),
        )

        try:
            good = self.client.post(
                "/api/oasis/scripts/save",
                json={"script_id": "core:light_candle", "source": f"{orig_source}\n// test_scripts_save\n"},
            )
            self.assertEqual(good.status_code, 200, msg=good.get_data(as_text=True))
            self.assertTrue(good.get_json()["ok"])
        finally:
            self.client.post(
                "/api/oasis/scripts/save",
                json={"script_id": "core:light_candle", "source": orig_source},
            )

        created = self.client.post(
            "/api/oasis/scripts/create",
            json={"name": "test_temp_script"},
        )
        self.assertEqual(created.status_code, 200, msg=created.get_data(as_text=True))
        self.assertEqual(created.get_json()["script_id"], "staging:test_temp_script")
        temp_file = Path("packages/oasis/plugins/staging.oesl/scripts/test_temp_script.rhai")
        try:
            self.assertTrue(temp_file.is_file())
        finally:
            if temp_file.is_file():
                temp_file.unlink()
            self.client.post("/api/oasis/compile")

    # Closed set of Editor IDs this suite creates; an interrupted prior run may
    # leave these in live staging.oesl, so setUpClass purges them before backup.
    _OWNED_EDITOR_IDS = frozenset({
        "staging:test_temp_script",
        "staging:item_test_urn",
        "staging:light_test_orb",
        "staging:object_test_urn",
        "staging:item_plush_cushion_copy",
        "staging:item_urn_renamed",
        "staging:activator_test_sit",
        "staging:item_broken",
    })

    @classmethod
    def _purge_interrupted_run_residue(cls) -> bool:
        """Delete leftover test-owned records from live staging.oesl.

        Matches yaml content (editor_id/override) rather than filename so
        rename variants and deleted-markers are caught; returns True if any
        file was removed (caller must force a world.opak recompile).
        """
        staging_dir = PLUGINS_DIR / "staging.oesl"
        if not staging_dir.is_dir():
            return False
        removed = False
        for subdir in ("records/objects", "records/deleted", "records/cells", "scripts"):
            for ypath in list((staging_dir / subdir).glob("*.yaml")) + list((staging_dir / subdir).glob("*.rhai")):
                try:
                    text = ypath.read_text(encoding="utf-8")
                except OSError:
                    continue
                doc = yaml.safe_load(text) if ypath.suffix in (".yaml", ".yml") else None
                owned = isinstance(doc, dict) and (
                    doc.get("editor_id") in cls._OWNED_EDITOR_IDS or doc.get("override") in cls._OWNED_EDITOR_IDS
                )
                # .rhai scripts created via /scripts/create carry the ID only in the filename
                if not owned and ypath.suffix == ".rhai" and ypath.stem in {
                    "test_temp_script", "item_test_urn", "item_urn_renamed"
                }:
                    owned = True
                if owned:
                    ypath.unlink()
                    removed = True
        return removed

    @classmethod
    def setUpClass(cls):
        cls.app = Flask(__name__)
        cls.app.register_blueprint(oasis_bp)
        cls.client = cls.app.test_client()
        cls.orig_loadorder = LOADORDER_PATH.read_text(encoding="utf-8")
        cls.purged_residue = cls._purge_interrupted_run_residue()
        staging_dir = PLUGINS_DIR / "staging.oesl"
        cls.had_staging = staging_dir.exists()
        cls.orig_staging_backup = Path(tempfile.mkdtemp(prefix="oasis_staging_bak_"))
        if cls.had_staging:
            shutil.copytree(staging_dir, cls.orig_staging_backup / "staging.oesl")

    @classmethod
    def tearDownClass(cls):
        stop_game_process()
        LOADORDER_PATH.write_text(cls.orig_loadorder, encoding="utf-8")
        staging_dir = PLUGINS_DIR / "staging.oesl"
        if staging_dir.exists():
            shutil.rmtree(staging_dir)
        if cls.had_staging and (cls.orig_staging_backup / "staging.oesl").exists():
            shutil.copytree(cls.orig_staging_backup / "staging.oesl", staging_dir)
        shutil.rmtree(cls.orig_staging_backup, ignore_errors=True)
        cls.client.post("/api/oasis/compile")

    def test_ck_catalog_vfs_staging_edit_and_resource_pools(self):
        val = self.client.post("/api/oasis/validate")
        self.assertEqual(val.status_code, 200)
        vdata = val.get_json()
        self.assertTrue(vdata["ok"], msg=f"Validation errors: {vdata.get('errors')}")

        cat = self.client.get("/api/oasis/ck/catalog")
        self.assertEqual(cat.status_code, 200)
        cdata = cat.get_json()
        self.assertTrue(cdata["ok"])
        self.assertTrue(cdata["pools"]["audit"]["all_conserved"])
        self.assertEqual(cdata["pools"]["audit"]["total_delta_mg"], 0)
        self.assertGreaterEqual(len(cdata["vfs_assets"]), 11)
        self.assertIn("light_placer_rules", cdata)
        brazier_obj = next(r for r in cdata["records"] if r["editor_id"] == "core:object_ember_brazier")
        self.assertEqual(brazier_obj["record_type"], "Object")
        self.assertTrue((brazier_obj.get("defining_file") or "").endswith(".yaml"))
        self.assertIn("staging.oesl/records/objects/", brazier_obj.get("staging_file") or "")
        # Brazier glow intentionally suppressed (night ambience): staging override nulls light.
        self.assertIsNone(brazier_obj["data"]["light"])
        self.assertIn("staging", brazier_obj["override_chain"])
        self.assertEqual(brazier_obj["data"]["mesh_path"], "meshes/furniture/ember_brazier.glb")

        brazier_light = next(r for r in cdata["records"] if r["editor_id"] == "core:light_ember_brazier")
        self.assertEqual(brazier_light["record_type"], "Light")
        self.assertEqual(brazier_light["data"]["emit_offset"], [0.0, 0.54, 0.0])
        self.assertEqual(brazier_light["data"]["heat_temp_k"], 950.0)
        self.assertNotIn("mesh_path", brazier_light["data"])

        sebile_rec = next(r for r in cdata["records"] if r["editor_id"] == "sanctuary:actor_sebile")
        self.assertEqual(sebile_rec["data"]["body_meshes"]["hair"], "meshes/actors/sebile/long_fae_hair.glb")
        self.assertEqual(sebile_rec["data"]["body_meshes"]["ears"], "meshes/actors/sebile/elven_ears.glb")
        self.assertEqual(sebile_rec["data"]["body_parts"]["eyes"]["diffuse_map"], "textures/actors/sebile/violet_eye_d.png")

        visitor_rec = next(r for r in cdata["records"] if r["editor_id"] == "sanctuary:actor_visitor")
        self.assertEqual(visitor_rec["data"]["body_meshes"]["hair"], "meshes/actors/visitor/asym_fringe_hair.glb")
        self.assertEqual(visitor_rec["data"]["body_meshes"]["facial_hair"], "meshes/actors/visitor/chevron_goatee.glb")
        self.assertEqual(visitor_rec["data"]["body_parts"]["eyes"]["diffuse_map"], "textures/actors/visitor/amber_eye_d.png")
        fem_morphs = cdata["body_morphs"]["meshes/actors/humanoid/female_body.glb"]
        for name in ("Petite", "Regular", "Athletic", "Chubby", "Lusty", "Luscious"):
            self.assertIn(name, fem_morphs)
        self.assertNotIn("Regular - Athletic_high", fem_morphs)

        # VFS serves binary .glb mesh and procedural .png skin map, and rejects traversal
        glb_res = self.client.get("/api/oasis/vfs/meshes/furniture/plush_cushion.glb")
        self.assertEqual(glb_res.status_code, 200)
        self.assertEqual(glb_res.mimetype, "model/gltf-binary")
        self.assertEqual(glb_res.get_data()[:4], b"glTF")

        png_res = self.client.get("/api/oasis/vfs/textures/actors/humanoid/female_skin_albedo.png")
        self.assertEqual(png_res.status_code, 200)
        self.assertEqual(png_res.mimetype, "image/png")
        self.assertEqual(png_res.get_data()[:8], b"\x89PNG\r\n\x1a\n")

        bad_vfs = self.client.get("/api/oasis/vfs/..%2Fsecret.txt")
        self.assertEqual(bad_vfs.status_code, 400)

        # Save cell ref edit to staging.oesl
        edit_res = self.client.post(
            "/api/oasis/ck/cell_ref",
            json={
                "cell_id": "sanctuary:cell_sanctuary_pool",
                "ref_id": "cushion_north",
                "position": [-1.5, 0.12, -3.55],
                "rotation_deg": [0.0, 24.0, 0.0],
                "scale": 1.1,
                "disabled": False,
            },
        )
        self.assertEqual(edit_res.status_code, 200)
        self.assertTrue((PLUGINS_DIR / "staging.oesl").is_dir())
        edited_data = edit_res.get_json()
        cell = next(r for r in edited_data["records"] if r["editor_id"] == "sanctuary:cell_sanctuary_pool")
        cushion = next(r for r in cell["data"]["placed_refs"] if r["ref_id"] == "cushion_north")
        self.assertAlmostEqual(cushion["position"][0], -1.5)
        self.assertAlmostEqual(cushion["scale"], 1.1)

        # Save actor body_morphs to staging.oesl
        actor_res = self.client.post(
            "/api/oasis/ck/cell_ref",
            json={
                "cell_id": "sanctuary:cell_sanctuary_pool",
                "ref_id": "sebile_01",
                "body_morphs": {"Luscious": 0.42, "Regular": 2.0},
            },
        )
        self.assertEqual(actor_res.status_code, 200)
        actor_data = actor_res.get_json()
        acell = next(r for r in actor_data["records"] if r["editor_id"] == "sanctuary:cell_sanctuary_pool")
        sebile = next(r for r in acell["data"]["placed_refs"] if r["ref_id"] == "sebile_01")
        self.assertAlmostEqual(sebile["body_morphs"]["Luscious"], 0.42)
        self.assertEqual(sebile["body_morphs"]["Regular"], 1.0)

        # Base Object CRUD in staging.oesl (create, copy, delete, fail-loud rollback)
        create_item = self.client.post(
            "/api/oasis/ck/object",
            json={
                "action": "create",
                "record_type": "Item",
                "editor_id": "staging:item_test_urn",
                "data": {
                    "item_class": "Furniture",
                    "mesh_archetype": "test_urn",
                    "mesh_path": "meshes/furniture/plush_cushion.glb",
                    "dimensions_m": [0.5, 0.7, 0.5],
                    "parts": {"primary": {"material_mg": {"AlSi": 2000000}}},
                },
            },
        )
        self.assertEqual(create_item.status_code, 200, msg=create_item.get_data(as_text=True))
        ci_data = create_item.get_json()
        self.assertTrue(ci_data["pools"]["audit"]["all_conserved"])
        self.assertTrue(any(r["editor_id"] == "staging:item_test_urn" for r in ci_data["records"]))

        create_light = self.client.post(
            "/api/oasis/ck/object",
            json={
                "action": "create",
                "record_type": "Light",
                "editor_id": "staging:light_test_orb",
                "data": {
                    "display_name": "Test Orb",
                    "light_kind": {"type": "omni"},
                    "color_rgb": [255, 200, 140],
                    "lumen_fade": 10.0,
                    "radius_m": 6.0,
                    "flags": ["inverse_square"],
                },
            },
        )
        self.assertEqual(create_light.status_code, 200, msg=create_light.get_data(as_text=True))
        self.assertTrue(any(r["editor_id"] == "staging:light_test_orb" for r in create_light.get_json()["records"]))

        bad_activator = self.client.post(
            "/api/oasis/ck/object",
            json={
                "action": "create",
                "record_type": "Activator",
                "editor_id": "staging:activator_test_sit",
                "data": {"activator_kind": "sit", "prompt": "Sit on Test Urn"},
            },
        )
        self.assertEqual(bad_activator.status_code, 400)
        create_object = self.client.post(
            "/api/oasis/ck/object",
            json={
                "action": "create",
                "record_type": "Object",
                "editor_id": "staging:object_test_urn",
                "data": {
                    "display_name": "Test Urn",
                    "mesh_archetype": "test_urn",
                    "mesh_path": "meshes/furniture/plush_cushion.glb",
                    "dimensions_m": [0.5, 0.7, 0.5],
                    "collision_flags": 3,
                    "scripts": [
                        {
                            "id": "core:sit",
                            "params": {
                                "id": "seat",
                                "prompt": "Sit on Test Urn",
                                "offset": [0.0, 0.2, 0.0],
                            },
                        }
                    ],
                    "parts": {"primary": {"material_mg": {"AlSi": 2000000}}},
                },
            },
        )
        self.assertEqual(create_object.status_code, 200, msg=create_object.get_data(as_text=True))
        object_rec = next(
            r for r in create_object.get_json()["records"] if r["editor_id"] == "staging:object_test_urn"
        )
        self.assertEqual(object_rec["record_type"], "Object")
        self.assertEqual(object_rec["data"]["scripts"][0]["id"], "core:sit")

        copy_res = self.client.post(
            "/api/oasis/ck/object",
            json={"action": "copy", "source_editor_id": "core:item_plush_cushion"},
        )
        self.assertEqual(copy_res.status_code, 200, msg=copy_res.get_data(as_text=True))
        copy_data = copy_res.get_json()
        copied_rec = next((r for r in copy_data["records"] if r["editor_id"] == "staging:item_plush_cushion_copy"), None)
        self.assertIsNotNone(copied_rec)
        self.assertEqual(copied_rec["form_id"] >> 24, 0xFE)

        # Fail-loud rollback on missing VFS mesh
        bad_create = self.client.post(
            "/api/oasis/ck/object",
            json={
                "action": "create",
                "record_type": "Item",
                "editor_id": "staging:item_broken",
                "data": {
                    "item_class": "Furniture",
                    "mesh_archetype": "broken",
                    "mesh_path": "meshes/missing.glb",
                    "dimensions_m": [1.0, 1.0, 1.0],
                    "parts": {"primary": {"material_mg": {"AlSi": 1000000}}},
                },
            },
        )
        self.assertEqual(bad_create.status_code, 400)

        # Manual Form update + rollback on invalid VFS ref + revert via /api/oasis/ck/object
        sword_rec = next(r for r in cdata["records"] if r["editor_id"] == "sanctuary:item_short_sword")
        patched_sword_data = dict(sword_rec["data"])
        patched_sword_data["dimensions_m"] = [0.16, 0.78, 0.05]
        bad_sword_data = dict(patched_sword_data)
        bad_sword_data["mesh_path"] = "meshes/missing/dangling.glb"

        bad_upd = self.client.post(
            "/api/oasis/ck/object",
            json={
                "action": "update",
                "editor_id": "sanctuary:item_short_sword",
                "data": bad_sword_data,
            },
        )
        self.assertEqual(bad_upd.status_code, 400)

        upd_form = self.client.post(
            "/api/oasis/ck/object",
            json={
                "action": "update",
                "editor_id": "sanctuary:item_short_sword",
                "data": patched_sword_data,
            },
        )
        self.assertEqual(upd_form.status_code, 200, msg=upd_form.get_data(as_text=True))
        upd_sword = next(r for r in upd_form.get_json()["records"] if r["editor_id"] == "sanctuary:item_short_sword")
        self.assertEqual(upd_sword["data"]["dimensions_m"], [0.16, 0.78, 0.05])
        self.assertEqual(upd_sword["winning_plugin"], "staging")

        rev_form = self.client.post(
            "/api/oasis/ck/object",
            json={"action": "revert", "editor_id": "sanctuary:item_short_sword"},
        )
        self.assertEqual(rev_form.status_code, 200, msg=rev_form.get_data(as_text=True))
        rev_sword = next(r for r in rev_form.get_json()["records"] if r["editor_id"] == "sanctuary:item_short_sword")
        self.assertEqual(rev_sword["winning_plugin"], "sanctuary")

        # Rename keeps FormID fixed and rewrites all references (staged record)
        rename_res = self.client.post(
            "/api/oasis/ck/object",
            json={"action": "rename", "editor_id": "staging:item_test_urn", "new_editor_id": "staging:item_urn_renamed"},
        )
        self.assertEqual(rename_res.status_code, 200, msg=rename_res.get_data(as_text=True))
        rename_data = rename_res.get_json()
        old_rec = next((r for r in rename_data["records"] if r["editor_id"] == "staging:item_test_urn"), None)
        self.assertIsNone(old_rec)
        new_rec = next(r for r in rename_data["records"] if r["editor_id"] == "staging:item_urn_renamed")
        self.assertEqual(new_rec["record_type"], "Item")

        # Fail-loud: rename to an existing EditorID
        bad_rename = self.client.post(
            "/api/oasis/ck/object",
            json={"action": "rename", "editor_id": "staging:item_urn_renamed", "new_editor_id": "core:item_plush_cushion"},
        )
        self.assertEqual(bad_rename.status_code, 400)

        # Refuse renaming Cell / ResourcePoolDef
        bad_cell_rename = self.client.post(
            "/api/oasis/ck/object",
            json={"action": "rename", "editor_id": "sanctuary:cell_sanctuary_pool", "new_editor_id": "staging:cell_new"},
        )
        self.assertEqual(bad_cell_rename.status_code, 400)

        # Delete staged object & delete master object (removing placed_refs cleanly)
        del_staged = self.client.post(
            "/api/oasis/ck/object",
            json={"action": "delete", "editor_id": "staging:light_test_orb"},
        )
        self.assertEqual(del_staged.status_code, 200, msg=del_staged.get_data(as_text=True))
        self.assertFalse(any(r["editor_id"] == "staging:light_test_orb" for r in del_staged.get_json()["records"]))

        # Blender/GLB import bridge: status, override core:item_runed_warhammer with compressed PNG + revert, update_light, fail-loud 409
        f3d_status = self.client.get("/api/oasis/ck/forge3d/status")
        self.assertEqual(f3d_status.status_code, 200)
        f3d_json = f3d_status.get_json()
        self.assertIn("dcc_ready", f3d_json)

        from unittest.mock import patch

        from oasis.forge3d import launch_dcc_for_actor_assembly

        with tempfile.TemporaryDirectory() as assembly_dir:
            blend_path = Path(assembly_dir) / "sebile_assembly.blend"
            blender_scripts = []

            def create_blend(args, **kwargs):
                blender_scripts.append(Path(args[-1]).read_text(encoding="utf-8"))
                blend_path.write_bytes(b"BLENDER")
                return subprocess.CompletedProcess(args, 0, stdout="Saved assembly", stderr="")

            with patch("oasis.forge3d.detect_dcc_executable", return_value=Path("blender.exe")):
                with patch("oasis.forge3d.subprocess.run", side_effect=create_blend) as build:
                    with patch("oasis.forge3d.subprocess.Popen") as popen:
                        popen.return_value.pid = 123
                        assembly = launch_dcc_for_actor_assembly(
                            {"body": Path("body.glb"), "head": Path("head.glb")},
                            blend_path,
                            [
                                {"name": "Root", "parent": None, "rest_pos": [0.0, 0.0, 0.0]},
                                {"name": "Head", "parent": "Root", "rest_pos": [0.0, 1.0, 0.0]},
                            ],
                        )
            self.assertIn("--background", build.call_args.args[0])
            self.assertEqual(popen.call_args.args[0], ["blender.exe", str(blend_path)])
            blender_script = blender_scripts[0]
            compile(blender_script, "<actor assembly>", "exec")
            self.assertEqual(assembly["mesh_parts"], ["body", "head"])
            self.assertEqual(assembly["shared_rig"], "OasisHumanoid")
            self.assertIn("bpy.ops.import_scene.gltf", blender_script)
            self.assertIn("obj.vertex_groups.new", blender_script)
            self.assertIn("Oasis Shared Rig", blender_script)
            self.assertIn("bpy.ops.wm.save_as_mainfile", blender_script)

        with tempfile.TemporaryDirectory() as assembly_dir:
            blend_path = Path(assembly_dir) / "failed_assembly.blend"
            with patch("oasis.forge3d.detect_dcc_executable", return_value=Path("blender.exe")):
                with patch(
                    "oasis.forge3d.subprocess.run",
                    return_value=subprocess.CompletedProcess(
                        ["blender.exe"], 1, stdout="", stderr="glTF import failed"
                    ),
                ):
                    with patch("oasis.forge3d.subprocess.Popen") as popen:
                        with self.assertRaisesRegex(RuntimeError, "glTF import failed"):
                            launch_dcc_for_actor_assembly(
                                {"body": Path("body.glb")},
                                blend_path,
                                [{"name": "Root", "parent": None, "rest_pos": [0.0, 0.0, 0.0]}],
                            )
                        popen.assert_not_called()

        with patch("oasis.forge3d.detect_dcc_executable", return_value=Path("blender.exe")):
            with patch(
                "oasis.forge3d.launch_dcc_for_actor_assembly",
                return_value={
                    "ok": True,
                    "pid": 123,
                    "dcc_exe": "blender.exe",
                    "blend_path": "sebile_assembly.blend",
                    "mesh_parts": ["body", "head"],
                },
            ) as open_assembly:
                actor_open = self.client.post(
                    "/api/oasis/ck/forge3d/open_dcc",
                    json={"editor_id": "sanctuary:actor_sebile"},
                )
        self.assertEqual(actor_open.status_code, 200, msg=actor_open.get_data(as_text=True))
        actor_parts = open_assembly.call_args.args[0]
        actor_bones = open_assembly.call_args.args[2]
        self.assertGreaterEqual(len(actor_parts), 2)
        self.assertIn("body", actor_parts)
        self.assertIn("head", actor_parts)
        self.assertTrue(any(bone["name"] == "Head" for bone in actor_bones))
        self.assertTrue(all(path.is_file() for path in actor_parts.values()))

        from io import BytesIO

        actor_mesh_upload = self.client.post(
            "/api/oasis/ck/forge3d/import_actor_slot",
            data={
                "editor_id": "sanctuary:actor_sebile",
                "slot": "body",
                "file": (BytesIO(actor_parts["body"].read_bytes()), "edited_body.glb"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(actor_mesh_upload.status_code, 200, msg=actor_mesh_upload.get_data(as_text=True))
        uploaded_mesh = actor_mesh_upload.get_json()["mesh_path"]
        self.assertTrue((PLUGINS_DIR / "staging.oesl" / Path(uploaded_mesh)).is_file())
        uploaded_actor = next(
            rec for rec in actor_mesh_upload.get_json()["records"]
            if rec["editor_id"] == "sanctuary:actor_sebile"
        )
        self.assertEqual(uploaded_actor["data"]["body_meshes"]["body"], uploaded_mesh)

        import base64
        import io
        from PIL import Image

        png_buf = io.BytesIO()
        Image.new("RGBA", (16, 16), (220, 140, 110, 255)).save(png_buf, format="PNG")
        png_b64 = base64.b64encode(png_buf.getvalue()).decode("ascii")

        imp_res = self.client.post(
            "/api/oasis/ck/forge3d/import_glb",
            json={
                "editor_id": "core:item_runed_warhammer",
                "maps": {"diffuse": png_b64},
            },
        )
        self.assertEqual(imp_res.status_code, 200, msg=imp_res.get_data(as_text=True))
        imp_data = imp_res.get_json()
        self.assertEqual(imp_data["editor_id"], "core:item_runed_warhammer")
        self.assertTrue(imp_data["pools"]["audit"]["all_conserved"])
        self.assertEqual(imp_data["pools"]["audit"]["total_delta_mg"], 0)
        imp_rec = next(r for r in imp_data["records"] if r["editor_id"] == "core:item_runed_warhammer")
        self.assertTrue(any((p.get("diffuse_map") or "").endswith("_d.png") for p in imp_rec["data"]["parts"].values()))

        # Verify oasis-game.exe --headless-smoke loads the compressed Pillow PNG via decode_png_rgba8 cleanly
        game_exe = resolve_engine_binary("oasis-game")
        smoke_png = subprocess.run(
            [
                str(game_exe),
                "--plugins",
                str(PLUGINS_DIR),
                "--opak",
                str(REPO_ROOT / "data" / "oasis" / "world.opak"),
                "--headless-smoke",
                "30",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(smoke_png.returncode, 0, msg=smoke_png.stderr)

        # Revert staged override on core:item_runed_warhammer
        rev_res = self.client.post(
            "/api/oasis/ck/forge3d/revert",
            json={"editor_id": "core:item_runed_warhammer"},
        )
        self.assertEqual(rev_res.status_code, 200, msg=rev_res.get_data(as_text=True))
        rev_rec = next(r for r in rev_res.get_json()["records"] if r["editor_id"] == "core:item_runed_warhammer")
        self.assertTrue(all(p.get("diffuse_map") is None for p in rev_rec["data"]["parts"].values()))

        # Update Light emit_offset & heat_temp_k on core:light_ember_brazier
        upd_light = self.client.post(
            "/api/oasis/ck/forge3d/update_light",
            json={
                "editor_id": "core:light_ember_brazier",
                "emit_offset": [0.0, 0.62, 0.0],
                "heat_temp_k": 980.0,
            },
        )
        self.assertEqual(upd_light.status_code, 200, msg=upd_light.get_data(as_text=True))
        upd_rec = next(r for r in upd_light.get_json()["records"] if r["editor_id"] == "core:light_ember_brazier")
        self.assertEqual(upd_rec["data"]["emit_offset"], [0.0, 0.62, 0.0])
        self.assertEqual(upd_rec["data"]["heat_temp_k"], 980.0)

        # Animation Forms: catalog count, track loading (.anim.glb + inline), staging save, and rigged .glb export/import
        cat_anim = self.client.get("/api/oasis/ck/catalog").get_json()
        anim_recs = [r for r in cat_anim["records"] if r["record_type"] == "Animation"]
        self.assertGreaterEqual(len(anim_recs), 40)
        self.assertEqual(len(cat_anim["skeleton"]["bones"]), 67)

        tr_inline = self.client.get("/api/oasis/ck/animation/tracks?editor_id=core:anim_attack_rh_swipe_left")
        self.assertEqual(tr_inline.status_code, 200)
        tr_inline_json = tr_inline.get_json()
        self.assertIn("UpperArm.R", tr_inline_json["tracks"])
        self.assertNotIn("UpperArm.L", tr_inline_json["tracks"])

        tr_glb = self.client.get("/api/oasis/ck/animation/tracks?editor_id=core:anim_idle_breathe")
        self.assertEqual(tr_glb.status_code, 200)
        self.assertGreaterEqual(len(tr_glb.get_json()["tracks"]), 18)

        exp_glb = self.client.get("/api/oasis/ck/animation/export_glb?editor_id=core:anim_attack_rh_swipe_left")
        self.assertEqual(exp_glb.status_code, 200)
        raw_anim_glb = exp_glb.data
        self.assertEqual(raw_anim_glb[:4], b"glTF")

        imp_anim = self.client.post(
            "/api/oasis/ck/animation/import_glb",
            json={
                "editor_id": "core:anim_attack_rh_swipe_left",
                "glb_base64": base64.b64encode(raw_anim_glb).decode("ascii"),
            },
        )
        self.assertEqual(imp_anim.status_code, 200, msg=imp_anim.get_data(as_text=True))
        self.assertIn("UpperArm.R", imp_anim.get_json()["tracks"])

        save_anim = self.client.post(
            "/api/oasis/ck/animation/save",
            json={
                "editor_id": "core:anim_attack_rh_swipe_left",
                "clip_name": "attack_rh_swipe_left",
                "category": "Combat 1H (Right Hand)",
                "duration_s": 0.52,
                "looping": False,
                "full_body": False,
                "preview_weapon": "sanctuary:item_short_sword",
                "tracks": {
                    "UpperArm.R": [
                        {"time_s": 0.0, "rot_deg": [-28.0, 8.0, -12.0]},
                        {"time_s": 0.26, "rot_deg": [-90.0, 12.0, -82.0]},
                        {"time_s": 0.52, "rot_deg": [-28.0, 8.0, -12.0]},
                    ]
                },
            },
        )
        self.assertEqual(save_anim.status_code, 200, msg=save_anim.get_data(as_text=True))
        saved_anim_rec = next(
            r for r in save_anim.get_json()["records"] if r["editor_id"] == "core:anim_attack_rh_swipe_left"
        )
        self.assertEqual(saved_anim_rec["winning_plugin"], "staging")
        self.assertAlmostEqual(saved_anim_rec["data"]["duration_s"], 0.52, places=3)

        if not f3d_json["dcc_ready"]:
            dcc_409 = self.client.post(
                "/api/oasis/ck/forge3d/open_dcc",
                json={"editor_id": "core:item_plush_cushion"},
            )
            self.assertEqual(dcc_409.status_code, 409)

        del_master = self.client.post(
            "/api/oasis/ck/object",
            json={"action": "delete", "editor_id": "core:item_runed_warhammer", "remove_placed_refs": True},
        )
        self.assertEqual(del_master.status_code, 200, msg=del_master.get_data(as_text=True))
        dm_data = del_master.get_json()
        self.assertFalse(any(r["editor_id"] == "core:item_runed_warhammer" for r in dm_data["records"]))
        dm_cell = next(r for r in dm_data["records"] if r["editor_id"] == "sanctuary:cell_sanctuary_pool")
        self.assertFalse(any(pr["base"] == "core:item_runed_warhammer" for pr in dm_cell["data"]["placed_refs"]))

        # Restore clean loadorder and recompile before tool & smoke checks
        LOADORDER_PATH.write_text(self.orig_loadorder, encoding="utf-8")
        staging_dir = PLUGINS_DIR / "staging.oesl"
        if staging_dir.exists():
            shutil.rmtree(staging_dir)
        if self.had_staging and (self.orig_staging_backup / "staging.oesl").exists():
            shutil.copytree(self.orig_staging_backup / "staging.oesl", staging_dir)
        self.client.post("/api/oasis/compile")

        # Verify OasisEngineTool simulate, audit_pools, inspect, list_forms, save_form, revert_form, headless_smoke
        exec_tool = _OasisEngineExecutor()
        sim_obs = exec_tool(OasisEngineAction(command="simulate", ticks=120))
        self.assertFalse(sim_obs.is_error)
        self.assertTrue(json.loads(sim_obs.text)["pools_audit"]["all_conserved"])

        audit_obs = exec_tool(OasisEngineAction(command="audit_pools"))
        self.assertFalse(audit_obs.is_error)
        self.assertTrue(json.loads(audit_obs.text)["all_conserved"])

        insp_obs = exec_tool(OasisEngineAction(command="inspect", form_or_editor_id="sanctuary:item_short_sword"))
        self.assertFalse(insp_obs.is_error)
        insp_data = json.loads(insp_obs.text)
        self.assertEqual(insp_data["editor_id"], "sanctuary:item_short_sword")
        self.assertTrue((insp_data.get("defining_file") or "").endswith(".yaml"))
        self.assertIn("staging.oesl/records/objects/", insp_data.get("staging_file") or "")

        list_obs = exec_tool(OasisEngineAction(command="list_forms", record_type="Item", query="short_sword"))
        self.assertFalse(list_obs.is_error)
        list_data = json.loads(list_obs.text)
        self.assertGreaterEqual(list_data["count"], 1)
        self.assertEqual(list_data["forms"][0]["editor_id"], "sanctuary:item_short_sword")

        edited_sword = dict(insp_data["data"])
        edited_sword["dimensions_m"] = [0.15, 0.76, 0.05]
        save_obs = exec_tool(
            OasisEngineAction(
                command="save_form",
                form_or_editor_id="sanctuary:item_short_sword",
                data=edited_sword,
            )
        )
        self.assertFalse(save_obs.is_error, msg=save_obs.text)
        save_data = json.loads(save_obs.text)
        self.assertTrue(save_data["ok"])
        self.assertTrue(save_data["pools_conserved"])
        self.assertEqual(save_data["record"]["data"]["dimensions_m"], [0.15, 0.76, 0.05])

        revert_obs = exec_tool(
            OasisEngineAction(command="revert_form", form_or_editor_id="sanctuary:item_short_sword")
        )
        self.assertFalse(revert_obs.is_error, msg=revert_obs.text)
        self.assertEqual(json.loads(revert_obs.text)["record"]["winning_plugin"], "sanctuary")

        smoke_obs = exec_tool(OasisEngineAction(command="headless_smoke", ticks=20))
        self.assertFalse(smoke_obs.is_error, msg=smoke_obs.text)
        self.assertTrue(json.loads(smoke_obs.text)["ok"])

        from types import SimpleNamespace
        from openhands.tools.terminal.definition import TerminalAction
        from sanctuary.core.openhands_harness import GitBashTerminalExecutor, is_readonly_action
        from sanctuary.core.transmission import TransmissionController
        from sanctuary.routes.chat import _format_shared_post_llm_text, _sanitize_shared_post

        term_exec = GitBashTerminalExecutor(working_dir=str(REPO_ROOT))
        term_obs = term_exec(TerminalAction(command="forge-pack validate packages/oasis/plugins/loadorder.yaml --json"))
        self.assertFalse(term_obs.is_error, msg=term_obs.text)
        self.assertTrue(json.loads(term_obs.text)["ok"])

        self.assertTrue(
            is_readonly_action(
                SimpleNamespace(tool_name="oasis_engine", action=OasisEngineAction(command="inspect", form_or_editor_id="sanctuary:item_short_sword"))
            )
        )
        self.assertFalse(
            is_readonly_action(
                SimpleNamespace(tool_name="oasis_engine", action=OasisEngineAction(command="save_form", form_or_editor_id="sanctuary:item_short_sword", data={}))
            )
        )

        tc = TransmissionController(utterance="Increase blade reach to 1.6m", has_oasis_attachment=True)
        shift = tc.shift(
            iteration=1,
            estimated_tokens=500,
            local_budget=8192,
            has_vision_attachment=False,
            cloud_available=True,
        )
        self.assertEqual(shift.tool_band, "coding")
        self.assertEqual(shift.gear, "deep")

        sanitized_sp = _sanitize_shared_post(
            {
                "authorName": "sanctuary:item_short_sword",
                "authorHandle": "Item · 0x01000102",
                "text": "Sanctuary Short Sword · Winning YAML: packages/oasis/plugins/sanctuary.oesp/records/items.yaml",
                "network": "oasis",
                "oasisForm": {
                    "editor_id": "sanctuary:item_short_sword",
                    "form_id": "0x01000102",
                    "record_type": "Item",
                    "defining_file": "packages/oasis/plugins/sanctuary.oesp/records/items.yaml",
                    "winning_file": "packages/oasis/plugins/sanctuary.oesp/records/items.yaml",
                    "staging_file": "packages/oasis/plugins/staging.oesl/records/objects/sanctuary__item_short_sword.yaml",
                    "data_json": '{\n  "item_class": "Weapon"\n}',
                },
            }
        )
        self.assertIsNotNone(sanitized_sp)
        self.assertEqual(sanitized_sp["network"], "oasis")
        llm_txt = _format_shared_post_llm_text(sanitized_sp, "Make it swing faster")
        self.assertIn("[Shared Oasis Form: sanctuary:item_short_sword (Item · 0x01000102)]", llm_txt)
        self.assertIn("Staging override YAML:", llm_txt)
        self.assertIn('"item_class": "Weapon"', llm_txt)
        self.assertTrue(llm_txt.endswith("Make it swing faster"))

        # Verify data-driven shield carry & block Animation Forms are cataloged with aegis shield preview
        shield_carry_rec = next((r for r in cdata["records"] if r["editor_id"] == "core:anim_shield_carry"), None)
        shield_block_rec = next((r for r in cdata["records"] if r["editor_id"] == "core:anim_shield_block"), None)
        self.assertIsNotNone(shield_carry_rec)
        self.assertIsNotNone(shield_block_rec)
        self.assertEqual(shield_carry_rec["data"].get("preview_weapon"), "sanctuary:item_aegis_shield")
        self.assertEqual(shield_block_rec["data"].get("preview_weapon"), "sanctuary:item_aegis_shield")

        # Verify standalone oasis-game.exe --headless-smoke
        game_exe = resolve_engine_binary("oasis-game")
        smoke = subprocess.run(
            [
                str(game_exe),
                "--plugins",
                str(PLUGINS_DIR),
                "--opak",
                str(REPO_ROOT / "data" / "oasis" / "world.opak"),
                "--headless-smoke",
                "60",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(smoke.returncode, 0, msg=smoke.stderr)
        smoke_json = json.loads(smoke.stdout)
        self.assertTrue(smoke_json["ok"])
        self.assertEqual(smoke_json["activate_key"], "KeyF")
        self.assertTrue(smoke_json["pools_conserved"])

        # Regression: game_status_dict() and /api/oasis/ck/catalog must succeed while _GAME_PROC is alive
        import oasis.routes.oasis as oasis_mod

        class _DummyLiveProc:
            pid = 42424

            @staticmethod
            def poll():
                return None

        prev_proc = oasis_mod._GAME_PROC
        try:
            oasis_mod._GAME_PROC = _DummyLiveProc()  # type: ignore[assignment]
            gs = self.client.get("/api/oasis/game/status")
            self.assertEqual(gs.status_code, 200)
            self.assertTrue(gs.get_json()["running"])
            self.assertEqual(gs.get_json()["pid"], 42424)
            cat_live = self.client.get("/api/oasis/ck/catalog")
            self.assertEqual(cat_live.status_code, 200)
            self.assertTrue(cat_live.get_json()["game"]["running"])
        finally:
            oasis_mod._GAME_PROC = prev_proc

        # Regression: ensure_slm_sidecar_started_async() must not deadlock on _DOWNLOAD_LOCK during active download
        import time
        from unittest import mock as _mock
        import oasis.slm_sidecar as slm_mod

        with slm_mod._DOWNLOAD_LOCK:
            prev_dl = dict(slm_mod._DOWNLOAD_STATE)
            slm_mod._DOWNLOAD_STATE["downloading"] = True
        try:
            with _mock.patch.object(slm_mod, "check_slm_health", return_value=False):
                t0 = time.monotonic()
                res = slm_mod.ensure_slm_sidecar_started_async()
                elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 0.5)
            self.assertEqual(res.get("auto_action"), "downloading")
        finally:
            with slm_mod._DOWNLOAD_LOCK:
                slm_mod._DOWNLOAD_STATE.update(prev_dl)

    def test_oesl_pack_export_import_and_safety(self):
        import io
        import zipfile
        from unittest import mock as _mock
        import oasis.routes.oasis as oasis_mod

        app = Flask(__name__)
        app.register_blueprint(oasis_bp)
        client = app.test_client()

        tmp_root = Path(tempfile.mkdtemp(prefix="oasis_pack_test_"))
        try:
            plugins_dir = tmp_root / "plugins"
            staging_dir = plugins_dir / "staging.oesl"
            (staging_dir / "records" / "objects").mkdir(parents=True)
            (staging_dir / "plugin.yaml").write_text(
                yaml.safe_dump({"schema_version": 1, "id": "staging", "kind": "light"}),
                encoding="utf-8",
            )
            (staging_dir / "records" / "objects" / "bench_01.yaml").write_text(
                yaml.safe_dump({"editor_id": "staging:bench_01", "name": "Test Bench"}),
                encoding="utf-8",
            )
            loadorder = plugins_dir / "loadorder.yaml"
            loadorder.write_text(
                yaml.safe_dump({"plugins": [{"path": "core.oesm", "enabled": True}, {"path": "staging.oesl", "enabled": True}]}),
                encoding="utf-8",
            )

            with (
                _mock.patch.object(oasis_mod, "PLUGINS_DIR", plugins_dir),
                _mock.patch.object(oasis_mod, "LOADORDER_PATH", loadorder),
            ):
                exp = client.post("/api/oasis/ck/pack/export", json={"pack_id": "friend_bench"})
                self.assertEqual(exp.status_code, 200)
                zip_bytes = exp.data

                with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
                    names = set(zf.namelist())
                    self.assertIn("plugin.yaml", names)
                    self.assertIn("records/objects/bench_01.yaml", names)

                imp = client.post(
                    "/api/oasis/ck/pack/import",
                    data={"file": (io.BytesIO(zip_bytes), "friend_bench.oesl.zip")},
                    content_type="multipart/form-data",
                )
                self.assertEqual(imp.status_code, 200)
                imp_json = imp.get_json()
                self.assertTrue(imp_json["ok"])
                self.assertEqual(imp_json["plugin_dir"], "friend_bench.oesl")
                self.assertTrue((plugins_dir / "friend_bench.oesl" / "records" / "objects" / "bench_01.yaml").is_file())

                lo_after = yaml.safe_load(loadorder.read_text(encoding="utf-8"))
                paths = [p["path"] for p in lo_after["plugins"]]
                self.assertLess(paths.index("friend_bench.oesl"), paths.index("staging.oesl"))

                # Zip-slip rejection
                bad_buf = io.BytesIO()
                with zipfile.ZipFile(bad_buf, "w") as zf:
                    zf.writestr("../evil.yaml", "bad: true")
                bad_resp = client.post(
                    "/api/oasis/ck/pack/import",
                    data={"file": (io.BytesIO(bad_buf.getvalue()), "evil.zip")},
                    content_type="multipart/form-data",
                )
                self.assertEqual(bad_resp.status_code, 400)

                # Disallowed extension rejection
                exe_buf = io.BytesIO()
                with zipfile.ZipFile(exe_buf, "w") as zf:
                    zf.writestr("plugin.yaml", "id: bad_ext\n")
                    zf.writestr("payload.exe", "MZ")
                exe_resp = client.post(
                    "/api/oasis/ck/pack/import",
                    data={"file": (io.BytesIO(exe_buf.getvalue()), "bad_ext.zip")},
                    content_type="multipart/form-data",
                )
                self.assertEqual(exe_resp.status_code, 400)
        finally:
            shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
