"""Unit tests for Archive domain adapters, write-through sync, lore/journal enrichment, and Oasis SLM lore."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml
from flask import Flask

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGES_DIR = REPO_ROOT / "packages"
SANCTUARY_DIR = PACKAGES_DIR / "sanctuary"
for p in (str(PACKAGES_DIR), str(SANCTUARY_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from browser.routes.browser_vault import browser_vault_bp
from fediverse.routes.social_drafts import social_drafts_bp
from fediverse.routes.social_linked_posts import social_linked_posts_bp
from oasis import slm_sidecar
from sanctuary.tools import journals, lorebook
from sanctuary.utils.session_data import write_session_data
from shell.archive import archive_bp, archive_graph, unregister_adapter_provider, vault_store
from shell.archive.routes import invalidate_archive_cache, register_adapter_provider
from shell.archive.adapters import (
    BrowserAdapter,
    FediverseAdapter,
    OasisAdapter,
    SanctuaryAdapter,
    register_all_adapters,
)
from shell.vault import social_vault


class ArchiveAdaptersTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = Path(tempfile.mkdtemp(prefix="archive_adapters_test_"))
        self.vault_dir = self.temp_dir / "vault"
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        self.programs_dir = self.temp_dir / "programs"
        self.programs_dir.mkdir(parents=True, exist_ok=True)
        self.staging_records_dir = self.temp_dir / "staging_records"

        self._orig_data_dir = social_vault.DATA_DIR
        self._orig_auth_user = os.environ.get("AUTH_USER")
        self._orig_auth_pass = os.environ.get("AUTH_PASS")
        social_vault.DATA_DIR = self.vault_dir
        social_vault.clear_cached_vault_key()
        os.environ["AUTH_USER"] = "archive-test-user"
        os.environ["AUTH_PASS"] = "archive-test-pass"
        archive_graph.clear()

        from sanctuary.core import quest_manager
        from sanctuary.variables import settings as vs

        self._patches = [
            patch.object(vs, "PROGRAMS_DIR", str(self.programs_dir)),
            patch.object(journals, "PROGRAMS_DIR", str(self.programs_dir)),
            patch.object(quest_manager, "PROGRAMS_DIR", str(self.programs_dir)),
            patch("shell.archive.adapters._default_oasis_catalog", return_value={}),
        ]
        for p in self._patches:
            p.start()

        self.app = Flask(__name__)
        self.app.register_blueprint(archive_bp)
        self.app.register_blueprint(browser_vault_bp)
        self.app.register_blueprint(social_drafts_bp)
        self.app.register_blueprint(social_linked_posts_bp)
        self.client = self.app.test_client()

        register_all_adapters()

    def tearDown(self) -> None:
        for p in reversed(getattr(self, "_patches", [])):
            p.stop()
        for name in ("browser", "fediverse", "sanctuary", "oasis", "sebile"):
            unregister_adapter_provider(name)
        archive_graph.clear()
        social_vault.clear_cached_vault_key()
        social_vault.DATA_DIR = self._orig_data_dir
        if self._orig_auth_user is None:
            os.environ.pop("AUTH_USER", None)
        else:
            os.environ["AUTH_USER"] = self._orig_auth_user
        if self._orig_auth_pass is None:
            os.environ.pop("AUTH_PASS", None)
        else:
            os.environ["AUTH_PASS"] = self._orig_auth_pass
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_browser_bookmark_bidirectional_sync(self) -> None:
        res = self.client.put(
            "/api/browser/bookmarks/bm_1",
            json={
                "bookmark": {
                    "id": "bm_1",
                    "url": "https://example.org/docs",
                    "title": "Example Docs",
                    "folder": "Ref",
                    "createdAt": 1000,
                    "updatedAt": 1000,
                }
            },
        )
        self.assertEqual(res.status_code, 200)

        # Projected in Archive
        c_res = self.client.get("/api/archive/entries/archive:bookmark:bm_1")
        self.assertEqual(c_res.status_code, 200)
        entry = c_res.get_json()["entry"]
        self.assertEqual(entry["title"], "Example Docs")
        self.assertEqual(entry["payload"]["url"], "https://example.org/docs")

        # Annotate in Archive with blocks + update title -> writes back to browser vault
        entry["title"] = "Updated Docs"
        entry["blocks"] = [{"id": "n1", "kind": "paragraph", "text": "Great [[archive:article:guide]]"}]
        entry["updated_at"] = 2000
        p_res = self.client.put("/api/archive/entries/archive:bookmark:bm_1", json={"entry": entry})
        self.assertEqual(p_res.status_code, 200)
        bms = social_vault.list_browser_bookmarks()["bookmarks"]
        self.assertEqual(bms[0]["title"], "Updated Docs")

        # Update via browser_vault.py -> preserves Archive blocks overlay
        self.client.put(
            "/api/browser/bookmarks/bm_1",
            json={
                "bookmark": {
                    "id": "bm_1",
                    "url": "https://example.org/v2",
                    "title": "Docs V2",
                    "folder": "Ref",
                    "createdAt": 1000,
                    "updatedAt": 3000,
                }
            },
        )
        c_res2 = self.client.get("/api/archive/entries/archive:bookmark:bm_1")
        entry2 = c_res2.get_json()["entry"]
        self.assertEqual(entry2["title"], "Docs V2")
        self.assertEqual(entry2["blocks"][0]["text"], "Great [[archive:article:guide]]")

        # Delete via browser_vault.py -> gone from Archive
        d_res = self.client.delete("/api/browser/bookmarks/bm_1")
        self.assertEqual(d_res.status_code, 204)
        self.assertEqual(self.client.get("/api/archive/entries/archive:bookmark:bm_1").status_code, 404)

    def test_fediverse_saved_post_and_draft_projection_and_sync(self) -> None:
        self.assertEqual(
            self.client.put(
                "/api/social/linked-posts/canon_1",
                json={
                    "record": {
                        "canonicalId": "canon_1",
                        "mastodonStatusId": "12345",
                        "mastodonInstance": "mastodon.social",
                        "updatedAt": 1000,
                    }
                },
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.put(
                "/api/social/drafts/draft_1",
                json={
                    "draft": {
                        "id": "draft_1",
                        "text": "Hello Fediverse",
                        "platforms": ["mastodon"],
                        "updatedAt": 1000,
                    }
                },
            ).status_code,
            200,
        )

        entries = self.client.get("/api/archive/entries?domain=fediverse").get_json()["entries"]
        ids = {e["id"] for e in entries}
        # Internal social_linked_posts cross-post ID maps must not pollute Archive
        self.assertNotIn("archive:saved_post:canon_1", ids)
        self.assertIn("archive:social_draft:draft_1", ids)

        # Edit draft via Archive -> writes back to social_drafts
        draft_entry = self.client.get("/api/archive/entries/archive:social_draft:draft_1").get_json()["entry"]
        draft_entry["blocks"] = [{"id": "blk_0", "kind": "paragraph", "text": "Edited via Archive"}]
        draft_entry["updated_at"] = 2000
        self.assertEqual(
            self.client.put("/api/archive/entries/archive:social_draft:draft_1", json={"entry": draft_entry}).status_code,
            200,
        )
        self.assertEqual(social_vault.list_social_drafts()["drafts"][0]["text"], "Edited via Archive")

        # Explicitly saved post in vault_store persists cleanly with real title/author
        self.assertEqual(
            self.client.put(
                "/api/archive/entries/archive:saved_post:post_1",
                json={
                    "entry": {
                        "id": "archive:saved_post:post_1",
                        "kind": "saved_post",
                        "domain": "fediverse",
                        "title": "Alice: Starlight note",
                        "payload": {"author": "alice", "text": "Starlight note"},
                    }
                },
            ).status_code,
            200,
        )
        saved_entry = self.client.get("/api/archive/entries/archive:saved_post:post_1").get_json()["entry"]
        self.assertEqual(saved_entry["title"], "Alice: Starlight note")

    def test_sanctuary_projection_writeback_and_journal_lore_enrichment(self) -> None:
        prog_dir = self.programs_dir / "aria"
        (prog_dir / "lorebooks").mkdir(parents=True, exist_ok=True)
        card_path = prog_dir / "aria.json"
        card_path.write_text(
            json.dumps({
                "spec": "chara_card_v3",
                "data": {
                    "name": "Aria",
                    "description": "Keeper of the archives.",
                    "personality": "Calm",
                    "character_book": {
                        "name": "Aria Book",
                        "entries": [{"comment": "Vault Tend", "keys": ["archivist"], "content": "Aria tends the Vault."}],
                    },
                },
            }),
            encoding="utf-8",
        )
        write_session_data(
            str(prog_dir / "journals.json"),
            [{"id": "j_1", "keyphrases": ["moon"], "content": "Moonlight over the spire.", "timestamp": 100.0}],
        )
        write_session_data(
            str(prog_dir / "databank.json"),
            {"documents": [{"id": "doc_1", "name": "Guide.pdf", "source_type": "file", "timestamp": 100.0}], "chunks": []},
        )
        write_session_data(
            str(prog_dir / "quest_log.json"),
            [{"id": "q_1", "title": "Find Relic", "objectives": ["Search pool"], "location": "Pool", "due": "2026-12-07T10:00:00+00:00"}],
        )

        with patch("sanctuary.variables.settings.PROGRAMS_DIR", str(self.programs_dir)):
            entries = self.client.get("/api/archive/entries?domain=sanctuary").get_json()["entries"]
            ids = {e["id"] for e in entries}
            self.assertIn("archive:program_card:aria", ids)
            self.assertIn("archive:journal:j_1", ids)
            self.assertIn("archive:databank_doc:aria:doc_1", ids)
            self.assertIn("archive:quest:aria:q_1", ids)
            self.assertTrue(any(eid.startswith("archive:lore_entry:aria:") for eid in ids))
            lore_entry = next(e for e in entries if e["kind"] == "lore_entry")
            self.assertEqual(lore_entry["title"], "Vault Tend")

            # ABAC visibility check: program:other cannot see aria's entries
            other_entries = self.client.get("/api/archive/entries?domain=sanctuary&principal=program:other").get_json()["entries"]
            self.assertEqual(other_entries, [])

            # Write-through program_card
            card_entry = self.client.get("/api/archive/entries/archive:program_card:aria").get_json()["entry"]
            card_entry["title"] = "Aria Prime"
            self.assertEqual(
                self.client.put("/api/archive/entries/archive:program_card:aria", json={"entry": card_entry}).status_code,
                200,
            )
            updated_card = json.loads(card_path.read_text(encoding="utf-8"))
            self.assertEqual(updated_card["data"]["name"], "Aria Prime")

            # Write-through journal
            j_entry = self.client.get("/api/archive/entries/archive:journal:j_1").get_json()["entry"]
            j_entry["blocks"] = [{"id": "content", "kind": "paragraph", "text": "Updated moonlight note."}]
            self.assertEqual(
                self.client.put("/api/archive/entries/archive:journal:j_1", json={"entry": j_entry}).status_code,
                200,
            )
            self.assertEqual(journals.get_journal_entries("aria")[0]["content"], "Updated moonlight note.")

            # Enrich match_journals & get_active_lore with program:aria Archive article (and exclude gm_only)
            vault_store.put_entry({
                "id": "archive:article:starlight",
                "kind": "article",
                "domain": "archive",
                "title": "Starlight",
                "keyphrases": ["starlight"],
                "visibility": ["program:aria"],
                "blocks": [{"id": "b1", "kind": "paragraph", "text": "Starlight powers the obelisk."}],
            })
            vault_store.put_entry({
                "id": "archive:article:gm_secret",
                "kind": "article",
                "domain": "archive",
                "title": "GM Secret",
                "keyphrases": ["starlight"],
                "visibility": ["gm_only"],
                "blocks": [{"id": "b1", "kind": "paragraph", "text": "Secret GM plot."}],
            })

            j_hits = journals.match_journals("Tell me about starlight", program_id="aria")
            self.assertTrue(any("Starlight powers the obelisk." in h["content"] for h in j_hits))
            self.assertFalse(any("Secret GM plot." in h["content"] for h in j_hits))

            before, _after = lorebook.get_active_lore(
                "aria",
                [{"role": "user", "text": "What is starlight?"}],
                programs_dir=str(self.programs_dir),
            )
            self.assertTrue(any("Starlight powers the obelisk." in b for b in before))
            self.assertFalse(any("Secret GM plot." in b for b in before))

    def test_oasis_projection_public_export_and_slm_lore(self) -> None:
        fake_catalog = {
            "records": [{"editor_id": "cell_sanctuary_pool", "record_type": "Cell", "data": {"display_name": "Sanctuary Pool"}}],
            "scripts": [{"id": "core:sit", "plugin_id": "core", "rel_path": "scripts/sit.rhai", "source": "fn on_interact(ctx) {}"}],
        }
        oasis_adapter = OasisAdapter(
            catalog_fn=lambda: fake_catalog,
            staging_records_dir=self.staging_records_dir,
        )
        register_adapter_provider("oasis", oasis_adapter)

        entries = self.client.get("/api/archive/entries?domain=oasis").get_json()["entries"]
        by_id = {e["id"]: e for e in entries}
        self.assertIn("archive:oasis_form:cell_sanctuary_pool", by_id)
        self.assertEqual(by_id["archive:oasis_form:cell_sanctuary_pool"]["title"], "Sanctuary Pool")
        self.assertIn("archive:oasis_script:core:sit", by_id)

        # Public article export to staging.oesl/records/articles/*.yaml stripping gm_only blocks
        self.client.put(
            "/api/archive/entries/archive:article:pool_lore",
            json={
                "entry": {
                    "id": "archive:article:pool_lore",
                    "kind": "article",
                    "domain": "oasis",
                    "title": "Pool Lore",
                    "visibility": ["public"],
                    "blocks": [
                        {"id": "pub", "kind": "paragraph", "text": "Ancient healing waters.", "visibility": ["public"]},
                        {"id": "sec", "kind": "paragraph", "text": "GM ONLY TRAP", "visibility": ["gm_only"]},
                    ],
                }
            },
        )
        exported_yaml = self.staging_records_dir / "articles" / "pool_lore.yaml"
        self.assertTrue(exported_yaml.is_file())
        parsed = yaml.safe_load(exported_yaml.read_text(encoding="utf-8"))
        self.assertEqual(len(parsed["blocks"]), 1)
        self.assertEqual(parsed["blocks"][0]["text"], "Ancient healing waters.")

        # 1-hop SLM World Lore snippet for cell:cell_sanctuary_pool
        vault_store.put_entry({
            "id": "archive:article:pool_guide",
            "kind": "article",
            "domain": "oasis",
            "title": "Pool Guide",
            "visibility": ["program:sebile"],
            "blocks": [
                {"id": "b1", "kind": "paragraph", "text": "Linked to [[archive:oasis_form:cell_sanctuary_pool]]"},
                {"id": "b2", "kind": "paragraph", "text": "GM SECRET", "visibility": ["gm_only"]},
            ],
        })
        archive_graph.clear()
        snippet = slm_sidecar._archive_world_lore_snippet("cell_sanctuary_pool", "program:sebile")
        self.assertTrue(snippet.startswith("[World Lore]"))
        self.assertLessEqual(len(snippet), 300)
        self.assertIn("Pool Guide", snippet)
        self.assertNotIn("GM SECRET", snippet)

        # Fail-safe when vault is locked
        archive_graph.clear()
        with patch("shell.archive.vault_store.require_unlocked", side_effect=social_vault.VaultLockedError("locked")):
            self.assertEqual(slm_sidecar._archive_world_lore_snippet("cell_sanctuary_pool", "program:sebile"), "")

    def test_program_card_block_sync_and_newer_disk_card_precedence(self) -> None:
        import time

        prog_dir = self.programs_dir / "aria"
        prog_dir.mkdir(parents=True, exist_ok=True)
        card_path = prog_dir / "aria.json"
        card_path.write_text(
            json.dumps({
                "spec": "chara_card_v3",
                "data": {
                    "name": "Aria",
                    "description": "Keeper of archives.",
                    "personality": "Warm",
                    "scenario": " Quiet hall.",
                    "first_mes": "Hey there.",
                    "system_prompt": "Old response style.",
                },
            }),
            encoding="utf-8",
        )

        # 1. Editing the system_prompt block via PUT syncs disk JSON, stored vault payload, and response
        entry = self.client.get("/api/archive/entries/archive:program_card:aria").get_json()["entry"]
        for blk in entry["blocks"]:
            if blk.get("id") == "system_prompt":
                blk["text"] = "Casual contractions: I'm, That's."
        put_res = self.client.put("/api/archive/entries/archive:program_card:aria", json={"entry": entry})
        self.assertEqual(put_res.status_code, 200)
        put_entry = put_res.get_json()["entry"]
        self.assertEqual(put_entry["payload"]["system_prompt"], "Casual contractions: I'm, That's.")
        stored = vault_store.get_entry("archive:program_card:aria")
        self.assertEqual(stored["payload"]["system_prompt"], "Casual contractions: I'm, That's.")
        disk_raw = json.loads(card_path.read_text(encoding="utf-8"))
        self.assertEqual(disk_raw["data"]["system_prompt"], "Casual contractions: I'm, That's.")

        # 2. When disk JSON is newer than vault updated_at, GET surfaces disk prompt while keeping Archive metadata
        stale_vault = dict(stored)
        stale_vault["properties"] = {"custom_flag": True}
        stale_vault["payload"] = {**stored["payload"], "system_prompt": "Stale vault prompt.", "tabs": [{"id": "custom_tab"}]}
        stale_vault["updated_at"] = 1_000_000
        vault_store.put_entry(stale_vault)

        disk_raw["data"]["system_prompt"] = "Disk edited prompt."
        card_path.write_text(json.dumps(disk_raw), encoding="utf-8")
        future_ts = time.time() + 10.0
        os.utime(card_path, (future_ts, future_ts))
        invalidate_archive_cache()

        merged = self.client.get("/api/archive/entries/archive:program_card:aria").get_json()["entry"]
        self.assertEqual(merged["payload"]["system_prompt"], "Disk edited prompt.")
        sys_blk = next(b for b in merged["blocks"] if b.get("id") == "system_prompt")
        self.assertEqual(sys_blk["text"], "Disk edited prompt.")
        self.assertTrue(merged["properties"].get("custom_flag"))
        self.assertEqual(merged["payload"].get("tabs"), [{"id": "custom_tab"}])

    def test_adapter_error_isolation_tombstone_recovery_blank_stub_and_rename_purge(self) -> None:
        from shell.archive.adapters import rename_program_archive_data, sync_program_card_to_archive

        prog_dir = self.programs_dir / "rue"
        prog_dir.mkdir(parents=True, exist_ok=True)
        card_path = prog_dir / "rue.json"
        card_path.write_text(
            json.dumps({
                "spec": "chara_card_v3",
                "data": {
                    "name": "Rue",
                    "description": "Keeper of starlight.",
                    "scenario": "Rooftop greenhouse",
                    "first_mes": "Welcome back.",
                    "system_prompt": "Stay concise.",
                },
            }),
            encoding="utf-8",
        )

        # 1. Poison archive_deletions while vault is locked, then call sync_program_card_to_archive while locked
        vault_store.put_entry({
            "id": "archive:program_card:rue",
            "kind": "program_card",
            "domain": "sanctuary",
            "title": "Rue",
        })
        vault_store.delete_entry("archive:program_card:rue")
        self.assertTrue(vault_store.is_deleted("archive:program_card:rue"))

        with patch("shell.archive.vault_store.get_entry", side_effect=social_vault.VaultLockedError("locked")):
            sync_program_card_to_archive("rue")
        self.assertFalse(vault_store.is_deleted("archive:program_card:rue"))

        # 2. Broken unrelated adapter (e.g., OasisAdapter ValueError) must not break GET/list; VaultLockedError still 503s
        class _BrokenOasis:
            def list_entries(self):
                raise ValueError("Unsupported record_type for record file: 'Map'")

        class _LockedAdapter:
            def list_entries(self):
                raise social_vault.VaultLockedError("locked")

        register_adapter_provider("oasis", _BrokenOasis())
        invalidate_archive_cache()
        res = self.client.get("/api/archive/entries/archive:program_card:rue")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["entry"]["title"], "Rue")
        self.assertTrue(vault_store.has_entry("archive:program_card:rue"))

        register_adapter_provider("oasis", _LockedAdapter())
        invalidate_archive_cache()
        self.assertEqual(self.client.get("/api/archive/entries/archive:program_card:rue").status_code, 503)

        register_adapter_provider("oasis", OasisAdapter(catalog_fn=lambda: {}, staging_records_dir=self.staging_records_dir))

        # 3. Corrupted blank vault stub (title == id and blocks == []) recovers locked blocks & title
        vault_store.put_entry({
            "id": "archive:program_card:rue",
            "kind": "program_card",
            "domain": "sanctuary",
            "title": "archive:program_card:rue",
            "blocks": [],
            "payload": {},
        })
        invalidate_archive_cache()
        repaired = self.client.get("/api/archive/entries/archive:program_card:rue").get_json()["entry"]
        self.assertEqual(repaired["title"], "Rue")
        block_ids = {b["id"] for b in repaired["blocks"]}
        self.assertTrue({"desc", "scenario", "first_mes", "system_prompt"}.issubset(block_ids))

        # 4. Renaming program on disk & calling rename_program_archive_data migrates/removes old card; orphans purge
        new_dir = self.programs_dir / "rue_prime"
        shutil.move(prog_dir, new_dir)
        shutil.move(new_dir / "rue.json", new_dir / "rue_prime.json")
        rename_program_archive_data("rue", "rue_prime", "Rue Prime")
        self.assertFalse(vault_store.has_entry("archive:program_card:rue"))

        vault_store.put_entry({
            "id": "archive:program_card:ghost_prog",
            "kind": "program_card",
            "domain": "sanctuary",
            "title": "Ghost Prog",
        })
        invalidate_archive_cache()
        all_ids = {e["id"] for e in self.client.get("/api/archive/entries").get_json()["entries"]}
        self.assertIn("archive:program_card:rue_prime", all_ids)
        self.assertNotIn("archive:program_card:ghost_prog", all_ids)
        self.assertFalse(vault_store.has_entry("archive:program_card:ghost_prog"))


if __name__ == "__main__":
    unittest.main()
