"""Unit tests for Shell-level Archive schema, encrypted vault store, graph, tiler, CRDT sync, and routes."""

from __future__ import annotations

import base64
import io
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from flask import Flask
from PIL import Image
import pycrdt

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGES_DIR = REPO_ROOT / "packages"
if str(PACKAGES_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGES_DIR))

from shell.archive import (
    InvalidArchiveEntry,
    archive_bp,
    archive_graph,
    filter_for_principal,
    parse_mentions,
    register_adapter_provider,
    unregister_adapter_provider,
    validate_entry,
)
from shell.archive.tiler import bake_cell_orthomap, slice_image_to_xyz_tiles
from shell.vault import social_vault
from shell.vault.keepassxc_client import KeePassXCLockedError


class _DummyAdapter:
    def __init__(self, entries):
        self._entries = {e["id"]: e for e in entries}
        self.written = []
        self.deleted = []

    def list_entries(self):
        return list(self._entries.values())

    def get_entry(self, entry_id):
        return self._entries.get(entry_id)

    def put_entry(self, entry):
        self.written.append(entry["id"])
        self._entries[entry["id"]] = entry

    def delete_entry(self, entry_id):
        self.deleted.append(entry_id)
        return self._entries.pop(entry_id, None) is not None


class ArchiveCoreAndVaultTests(unittest.TestCase):
    def setUp(self):
        self._orig_data_dir = social_vault.DATA_DIR
        self._temp_dir = Path(tempfile.mkdtemp(prefix="archive_test_"))
        social_vault.DATA_DIR = self._temp_dir
        social_vault.clear_cached_vault_key()
        archive_graph.clear()

        self.app = Flask(__name__)
        self.app.register_blueprint(archive_bp)
        self.client = self.app.test_client()

    def tearDown(self):
        unregister_adapter_provider("test_adapter")
        social_vault.clear_cached_vault_key()
        social_vault.DATA_DIR = self._orig_data_dir
        archive_graph.clear()
        shutil.rmtree(self._temp_dir, ignore_errors=True)

    def test_schema_mention_parser_and_validation(self):
        text = "Meet [[archive:article:sebile|Sebile]] and @oasis:cell_pool; email a@b.com ignored."
        mentions = parse_mentions(text)
        self.assertEqual(mentions, ["archive:article:sebile", "oasis:cell_pool"])

        entry = validate_entry({
            "id": "archive:article:intro",
            "kind": "article",
            "domain": "archive",
            "title": "Intro",
            "blocks": [{"id": "b1", "kind": "paragraph", "text": text}],
        })
        self.assertEqual(entry["blocks"][0]["mentions"], ["archive:article:sebile", "oasis:cell_pool"])

        with self.assertRaises(InvalidArchiveEntry):
            validate_entry({"id": "bad id", "kind": "article", "domain": "archive"})
        with self.assertRaises(InvalidArchiveEntry):
            validate_entry({"id": "ok", "kind": "unknown_kind", "domain": "archive"})

    def test_abac_principal_isolation(self):
        entry = validate_entry({
            "id": "archive:map:vault_keep",
            "kind": "map",
            "domain": "archive",
            "title": "Vault Keep",
            "visibility": ["public"],
            "blocks": [
                {"id": "pub", "kind": "paragraph", "text": "Public hall", "visibility": ["public"]},
                {"id": "gm", "kind": "callout", "text": "Trapdoor lever", "visibility": ["gm_only"]},
                {"id": "alice", "kind": "paragraph", "text": "Alice clue", "visibility": ["player:alice"]},
                {"id": "sebile", "kind": "paragraph", "text": "Sebile note", "visibility": ["program:sebile"]},
            ],
            "payload": {
                "pins": [
                    {"id": "p_pub", "label": "Gate", "visibility": ["public"]},
                    {"id": "p_gm", "label": "Secret", "visibility": ["gm_only"]},
                    {"id": "p_bob", "label": "Bob Stash", "visibility": ["player:bob"]},
                ],
                "nodes": [
                    {"id": "n1", "label": "Public Node", "visibility": ["public"]},
                    {"id": "n2", "label": "GM Node", "visibility": ["gm_only"]},
                ],
                "edges": [
                    {"id": "e1", "source": "n1", "target": "n2", "visibility": ["public"]},
                ],
            },
        })

        gm_view = filter_for_principal(entry, "gm")
        self.assertEqual(len(gm_view["blocks"]), 4)
        self.assertEqual(len(gm_view["payload"]["pins"]), 3)
        self.assertEqual(len(gm_view["payload"]["edges"]), 1)

        alice_view = filter_for_principal(entry, "player:alice")
        self.assertEqual([b["id"] for b in alice_view["blocks"]], ["pub", "alice"])
        self.assertEqual([p["id"] for p in alice_view["payload"]["pins"]], ["p_pub"])
        self.assertEqual([n["id"] for n in alice_view["payload"]["nodes"]], ["n1"])
        self.assertEqual(alice_view["payload"]["edges"], [])

        prog_view = filter_for_principal(entry, "program:sebile")
        self.assertEqual([b["id"] for b in prog_view["blocks"]], ["pub", "sebile"])

        gm_only_entry = validate_entry({
            "id": "archive:article:secret",
            "kind": "article",
            "domain": "archive",
            "visibility": ["gm_only"],
        })
        self.assertIsNone(filter_for_principal(gm_only_entry, "player:alice"))
        self.assertIsNotNone(filter_for_principal(gm_only_entry, "owner"))

    def test_zero_plaintext_in_sqlite_and_503_when_locked(self):
        secret_text = "ULTRA_SECRET_VAULT_PHRASE_98765"
        res = self.client.put(
            "/api/archive/entries/archive:article:secret_lore",
            json={
                "kind": "article",
                "domain": "archive",
                "title": "Classified Chronicle",
                "visibility": ["gm_only"],
                "blocks": [{"id": "b1", "kind": "paragraph", "text": secret_text}],
            },
        )
        self.assertEqual(res.status_code, 200)

        db_bytes = (self._temp_dir / "archive.sqlite3").read_bytes()
        self.assertNotIn(secret_text.encode("utf-8"), db_bytes)
        self.assertNotIn(b"Classified Chronicle", db_bytes)

        # Simulate KeePassXC enabled & locked -> all Archive endpoints must fail closed with 503
        (self._temp_dir / "social_vault.key").write_bytes(b"KXC1:deadbeef")
        social_vault.clear_cached_vault_key()

        class _LockedBridge:
            def get_database_hash(self, **_kwargs):
                raise KeePassXCLockedError("locked")

        with patch("shell.vault.keepassxc_client.get_keepassxc_bridge", return_value=_LockedBridge()):
            locked_list = self.client.get("/api/archive/entries")
            self.assertEqual(locked_list.status_code, 503)
            self.assertTrue(locked_list.get_json()["locked"])

            locked_put = self.client.put("/api/archive/entries/archive:article:x", json={"title": "X"})
            self.assertEqual(locked_put.status_code, 503)
            self.assertTrue(locked_put.get_json()["locked"])

            locked_sync = self.client.post("/api/archive/sync/archive:article:x/public", json={})
            self.assertEqual(locked_sync.status_code, 503)

    def test_link_rename_resilience_backlinks_and_tree(self):
        self.client.put(
            "/api/archive/entries/archive:article:citadel",
            json={"kind": "article", "domain": "archive", "title": "Old Citadel Name", "visibility": ["public"]},
        )
        self.client.put(
            "/api/archive/entries/archive:article:chronicle",
            json={
                "kind": "article",
                "domain": "archive",
                "parent_id": "archive:article:citadel",
                "title": "Chronicle",
                "visibility": ["public"],
                "blocks": [
                    {"id": "b1", "kind": "paragraph", "text": "See [[archive:article:citadel|Old Citadel Name]]."}
                ],
            },
        )

        # Rename target title — backlink from chronicle must remain intact
        self.client.put(
            "/api/archive/entries/archive:article:citadel",
            json={"kind": "article", "domain": "archive", "title": "Renamed Obsidian Spire", "visibility": ["public"]},
        )
        detail = self.client.get("/api/archive/entries/archive:article:citadel").get_json()
        self.assertEqual([b["id"] for b in detail["backlinks"]], ["archive:article:chronicle"])

        tree_resp = self.client.get("/api/archive/entries?tree=1").get_json()
        self.assertEqual(len(tree_resp["tree"]), 1)
        self.assertEqual(tree_resp["tree"][0]["children"][0]["id"], "archive:article:chronicle")

        graph_resp = self.client.get("/api/archive/graph?target_id=archive:article:citadel&hops=1").get_json()
        self.assertEqual({n["id"] for n in graph_resp["nodes"]}, {"archive:article:citadel", "archive:article:chronicle"})

    def test_adapter_projection_and_write_through(self):
        adapter = _DummyAdapter([
            {
                "id": "archive:bookmark:bm1",
                "kind": "bookmark",
                "domain": "browser",
                "title": "MDN Docs",
                "visibility": ["private"],
                "payload": {"url": "https://developer.mozilla.org"},
                "blocks": [],
                "tags": [],
                "keyphrases": [],
                "properties": {},
                "source_ref": {"adapter": "browser", "native_id": "bm1"},
                "updated_at": 100,
            }
        ])
        register_adapter_provider("test_adapter", adapter)

        res = self.client.get("/api/archive/entries?domain=browser").get_json()
        self.assertEqual(len(res["entries"]), 1)
        self.assertEqual(res["entries"][0]["id"], "archive:bookmark:bm1")

        self.client.put(
            "/api/archive/entries/archive:bookmark:bm1",
            json={"kind": "bookmark", "domain": "browser", "title": "MDN Updated"},
        )
        self.assertIn("archive:bookmark:bm1", adapter.written)

        self.client.delete("/api/archive/entries/archive:bookmark:bm1")
        self.assertIn("archive:bookmark:bm1", adapter.deleted)
        res_after = self.client.get("/api/archive/entries?domain=browser").get_json()
        self.assertEqual(res_after["entries"], [])

    def test_xyz_tile_slicing_and_bake_cell_orthomap(self):
        img = Image.new("RGBA", (512, 512), (40, 80, 120, 255))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        png_bytes = buf.getvalue()

        tiles_dir = self._temp_dir / "tiles_out"
        meta = slice_image_to_xyz_tiles(png_bytes, tiles_dir, tile_size=256)
        self.assertEqual(meta["max_zoom"], 1)
        self.assertTrue((tiles_dir / "0" / "0" / "0.png").is_file())
        self.assertTrue((tiles_dir / "1" / "1" / "1.png").is_file())

        upload_res = self.client.post(
            "/api/archive/maps/upload_and_slice",
            json={
                "slug": "test_world_map",
                "entry_id": "archive:map:test_world_map",
                "title": "Test World Map",
                "image_b64": base64.b64encode(png_bytes).decode("ascii"),
            },
        )
        self.assertEqual(upload_res.status_code, 200)
        tile_res = self.client.get("/api/archive/maps/test_world_map/tiles/0/0/0.png")
        self.assertEqual(tile_res.status_code, 200)
        self.assertEqual(tile_res.mimetype, "image/png")
        tile_res.close()

        fake_catalog = {
            "records": [
                {
                    "editor_id": "sanctuary:cell_test",
                    "record_type": "Cell",
                    "deleted": False,
                    "data": {
                        "bounds_m": [14.0, 6.0, 14.0],
                        "water_pool": {"center": [0.0, -0.5, 0.0], "size": [4.0, 1.0, 4.0]},
                        "placed_refs": [
                            {"ref_id": "pillar_1", "base": "core:object_pillar", "position": [2.0, 0.0, 2.0]},
                        ],
                    },
                }
            ]
        }
        bake_out = self._temp_dir / "baked_cell"
        with patch("oasis.routes.oasis.build_ck_catalog", return_value=fake_catalog):
            baked = bake_cell_orthomap("sanctuary:cell_test", out_dir=bake_out, image_size=512)
        self.assertTrue(Path(baked["image_path"]).is_file())
        self.assertTrue((bake_out / "0" / "0" / "0.png").is_file())
        self.assertEqual(len(baked["bounds_world_m"]), 4)

    def test_crdt_offline_merge_and_channel_isolation(self):
        # Two offline pycrdt clients edit distinct blocks on the "public" channel
        c1 = pycrdt.Doc()
        c1.get("blocks", type=pycrdt.Map)["b1"] = {"id": "b1", "text": "From client 1"}
        u1 = base64.b64encode(c1.get_update()).decode("ascii")

        c2 = pycrdt.Doc()
        c2.get("blocks", type=pycrdt.Map)["b2"] = {"id": "b2", "text": "From client 2"}
        u2 = base64.b64encode(c2.get_update()).decode("ascii")

        r1 = self.client.post(
            "/api/archive/sync/archive:article:shared/public",
            json={"update": u1, "principal": "player:alice"},
        )
        self.assertEqual(r1.status_code, 200)

        r2 = self.client.post(
            "/api/archive/sync/archive:article:shared/public",
            json={"update": u2, "principal": "player:bob"},
        )
        self.assertEqual(r2.status_code, 200)
        merged_blocks = r2.get_json()["blocks"]
        self.assertIn("b1", merged_blocks)
        self.assertIn("b2", merged_blocks)

        # GM writes a secret block to gm_only channel
        gm_res = self.client.post(
            "/api/archive/sync/archive:article:shared/gm_only",
            json={"ops": [{"op": "upsert", "id": "gm_secret", "block": {"text": "Hidden dragon"}}], "principal": "gm"},
        )
        self.assertEqual(gm_res.status_code, 200)
        self.assertIn("gm_secret", gm_res.get_json()["blocks"])

        # Player cannot read/sync gm_only or another player's channel, and gm_secret never leaks to public
        forbid = self.client.post(
            "/api/archive/sync/archive:article:shared/gm_only",
            json={"principal": "player:alice"},
        )
        self.assertEqual(forbid.status_code, 403)

        pub_check = self.client.post(
            "/api/archive/sync/archive:article:shared/public",
            json={"principal": "player:alice"},
        ).get_json()
        self.assertNotIn("gm_secret", pub_check["blocks"])

    def test_legacy_codex_sqlite_and_maps_migrate_atomically_on_unlock(self) -> None:
        import json
        import sqlite3
        from contextlib import closing
        from shell.archive import vault_store

        legacy_db = social_vault.DATA_DIR / "codex.sqlite3"
        archive_db = social_vault.DATA_DIR / "archive.sqlite3"
        legacy_maps = social_vault.DATA_DIR / "codex_maps" / "old_map" / "0" / "0"
        legacy_maps.mkdir(parents=True, exist_ok=True)
        (legacy_maps / "0.png").write_bytes(b"png-bytes")

        legacy_entry = {
            "id": "codex:article:legacy_doc",
            "kind": "article",
            "domain": "codex",
            "parent_id": "codex:folder:world",
            "title": "Legacy Note",
            "subtitle": "",
            "hero_image": "/api/codex/maps/old_map/tiles/0/0/0.png",
            "tags": ["lore"],
            "keyphrases": [],
            "visibility": ["private"],
            "sort_order": 0,
            "properties": {},
            "source_ref": {},
            "payload": {"linked": "codex:article:other"},
            "blocks": [{"id": "b1", "kind": "paragraph", "text": "See [[codex:article:other]]", "visibility": ["private"]}],
            "updated_at": 1700000000000,
        }
        blob = social_vault.encrypt_data(json.dumps(legacy_entry).encode("utf-8"))
        crdt_blob = social_vault.encrypt_data(b"crdt-update-bytes")
        orig_key_bytes = (social_vault.DATA_DIR / "social_vault.key").read_bytes()

        with closing(sqlite3.connect(legacy_db)) as conn:
            conn.execute(
                """
                CREATE TABLE codex_entries (
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    domain TEXT NOT NULL,
                    parent_id TEXT,
                    updated_at INTEGER NOT NULL,
                    encrypted_blob BLOB NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE TABLE codex_deletions (id TEXT PRIMARY KEY, deleted_at INTEGER NOT NULL)"
            )
            conn.execute(
                """
                CREATE TABLE codex_crdt_updates (
                    doc_id TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    updated_at INTEGER NOT NULL,
                    encrypted_blob BLOB NOT NULL
                )
                """
            )
            with conn:
                conn.execute(
                    "INSERT INTO codex_entries VALUES (?, ?, ?, ?, ?, ?)",
                    ("codex:article:legacy_doc", "article", "codex", "codex:folder:world", 1700000000000, blob),
                )
                conn.execute("INSERT INTO codex_deletions VALUES (?, ?)", ("codex:article:deleted_one", 1700000001000))
                conn.execute(
                    "INSERT INTO codex_crdt_updates (doc_id, channel, updated_at, encrypted_blob) VALUES (?, ?, ?, ?)",
                    ("codex:article:legacy_doc", "public", 1700000002000, crdt_blob),
                )

        # While locked, read-only metadata checks see legacy entries without mutating disk, and unlocked ops fail closed
        (social_vault.DATA_DIR / "social_vault.key").write_bytes(b"KXC1:deadbeef")
        social_vault.clear_cached_vault_key()

        class _LockedBridge:
            def get_database_hash(self, **_kwargs):
                raise KeePassXCLockedError("locked")

        with patch("shell.vault.keepassxc_client.get_keepassxc_bridge", return_value=_LockedBridge()):
            self.assertTrue(vault_store.db_exists())
            self.assertTrue(vault_store.has_entry("archive:article:legacy_doc"))
            headers = vault_store.list_entry_headers(domain="archive")
            self.assertEqual(len(headers), 1)
            self.assertEqual(headers[0]["id"], "archive:article:legacy_doc")
            self.assertEqual(headers[0]["parent_id"], "archive:folder:world")
            with self.assertRaises(vault_store.VaultLockedError):
                vault_store.get_entry("archive:article:legacy_doc")
            self.assertFalse(archive_db.is_file())
            self.assertTrue(legacy_db.is_file())

        # Unlocking migrates atomically to archive.sqlite3 + archive_maps and backs up codex.sqlite3
        (social_vault.DATA_DIR / "social_vault.key").write_bytes(orig_key_bytes)
        social_vault.clear_cached_vault_key()

        migrated = vault_store.get_entry("archive:article:legacy_doc")
        self.assertIsNotNone(migrated)
        self.assertEqual(migrated["id"], "archive:article:legacy_doc")
        self.assertEqual(migrated["domain"], "archive")
        self.assertEqual(migrated["parent_id"], "archive:folder:world")
        self.assertEqual(migrated["hero_image"], "/api/archive/maps/old_map/tiles/0/0/0.png")
        self.assertEqual(migrated["payload"]["linked"], "archive:article:other")
        self.assertIn("[[archive:article:other]]", migrated["blocks"][0]["text"])
        self.assertTrue(vault_store.is_deleted("archive:article:deleted_one"))
        updates = vault_store.list_crdt_updates("archive:article:legacy_doc", "public")
        self.assertEqual(len(updates), 1)
        self.assertEqual(updates[0]["data"], b"crdt-update-bytes")

        self.assertTrue(archive_db.is_file())
        self.assertFalse(legacy_db.is_file())
        self.assertTrue((social_vault.DATA_DIR / "codex.sqlite3.migrated.bak").is_file())
        self.assertTrue((social_vault.DATA_DIR / "archive_maps" / "old_map" / "0" / "0" / "0.png").is_file())


if __name__ == "__main__":
    unittest.main()
