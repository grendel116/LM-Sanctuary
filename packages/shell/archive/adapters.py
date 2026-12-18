"""Core Archive adapters and kernel-delegated adapter registry shims."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

import yaml

from shell.archive import vault_store
from shell.archive.graph import archive_graph
from shell.archive.routes import invalidate_archive_cache, register_adapter_provider
from shell.archive.schema import filter_for_principal
from shell.modules import shell_kernel
from shell.paths import OASIS_DIR
from shell.vault import social_vault


def _safe_slug(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9_]+", "_", str(raw or "").lower()).strip("_")
    return slug or "entry"


def _ensure_kernel_discovered() -> None:
    if not shell_kernel.list_manifests():
        shell_kernel.discover()


def _sync_vault_overlay(entry_id: str, updates: dict[str, Any]) -> None:
    """If an Archive overlay exists in vault_store for entry_id, update its projected fields."""
    existing = vault_store.get_entry(entry_id)
    if existing is None:
        return
    merged = dict(existing)
    for key in ("title", "subtitle", "updated_at"):
        if key in updates and updates[key] is not None:
            merged[key] = updates[key]
    if "payload" in updates and isinstance(updates["payload"], dict):
        merged["payload"] = {**(existing.get("payload") or {}), **updates["payload"]}
    saved = vault_store.put_entry(merged)
    archive_graph.upsert_entry(saved)
    invalidate_archive_cache()


def _delete_vault_overlay(entry_id: str) -> None:
    if vault_store.delete_entry(entry_id):
        archive_graph.remove_entry(entry_id)
    invalidate_archive_cache()


def _bookmark_to_archive(bm: dict[str, Any]) -> dict[str, Any]:
    bid = str(bm.get("id") or "")
    folder = str(bm.get("folder") or "").strip()
    return {
        "id": f"archive:bookmark:{bid}",
        "kind": "bookmark",
        "domain": "browser",
        "parent_id": None,
        "sort_order": 0,
        "title": str(bm.get("title") or bm.get("url") or bid),
        "subtitle": str(bm.get("url") or ""),
        "hero_image": "",
        "tags": [folder] if folder else [],
        "keyphrases": [],
        "properties": {},
        "visibility": ["private"],
        "source_ref": {"adapter": "browser", "native_id": bid},
        "payload": {
            "url": str(bm.get("url") or ""),
            "folder": folder,
            "createdAt": int(bm.get("createdAt") or 0),
            "updatedAt": int(bm.get("updatedAt") or 0),
        },
        "blocks": [],
        "updated_at": int(bm.get("updatedAt") or 0),
    }


class BrowserAdapter:
    """Projects browser bookmarks into Archive and syncs edits back to social_vault."""

    def list_entries(self) -> list[dict[str, Any]]:
        data = social_vault.list_browser_bookmarks()
        return [_bookmark_to_archive(bm) for bm in data.get("bookmarks") or () if bm.get("id")]

    def get_entry(self, entry_id: str) -> dict[str, Any] | None:
        if not entry_id.startswith("archive:bookmark:"):
            return None
        bid = entry_id[len("archive:bookmark:") :]
        for bm in social_vault.list_browser_bookmarks().get("bookmarks") or ():
            if bm.get("id") == bid:
                return _bookmark_to_archive(bm)
        return None

    def put_entry(self, entry: dict[str, Any]) -> None:
        eid = str(entry.get("id") or "")
        if not eid.startswith("archive:bookmark:"):
            return
        bid = eid[len("archive:bookmark:") :]
        payload = entry.get("payload") or {}
        url = str(payload.get("url") or entry.get("subtitle") or "").strip()
        if not url:
            return
        tags = entry.get("tags") or []
        folder = str(payload.get("folder") or (tags[0] if tags else "") or "").strip()
        bookmark = {
            "id": bid,
            "url": url,
            "title": str(entry.get("title") or "").strip(),
            "folder": folder,
            "createdAt": int(payload.get("createdAt") or entry.get("updated_at") or 0),
            "updatedAt": int(entry.get("updated_at") or payload.get("updatedAt") or 0),
        }
        social_vault.save_browser_bookmark(bid, bookmark)

    def delete_entry(self, entry_id: str) -> bool:
        if not entry_id.startswith("archive:bookmark:"):
            return False
        bid = entry_id[len("archive:bookmark:") :]
        social_vault.delete_browser_bookmark(bid)
        return True


def sync_browser_bookmark_to_archive(bookmark: dict[str, Any]) -> None:
    """Sync a bookmark saved via browser_vault.py into any existing Archive overlay."""
    bid = str(bookmark.get("id") or "").strip()
    if not bid:
        return
    projected = _bookmark_to_archive(bookmark)
    _sync_vault_overlay(
        projected["id"],
        {
            "title": projected["title"],
            "subtitle": projected["subtitle"],
            "payload": projected["payload"],
            "updated_at": projected["updated_at"],
        },
    )
    invalidate_archive_cache()


def delete_browser_bookmark_from_archive(bookmark_id: str) -> None:
    bid = str(bookmark_id or "").strip()
    if bid:
        _delete_vault_overlay(f"archive:bookmark:{bid}")
        invalidate_archive_cache()


def _draft_to_archive(draft: dict[str, Any]) -> dict[str, Any]:
    did = str(draft.get("id") or "")
    text = str(draft.get("text") or "")
    platforms = draft.get("platforms") if isinstance(draft.get("platforms"), list) else []
    blocks = (
        [{"id": "blk_0", "kind": "paragraph", "text": text, "locked": True, "mentions": [], "visibility": []}]
        if text
        else []
    )
    return {
        "id": f"archive:social_draft:{did}",
        "kind": "social_draft",
        "domain": "fediverse",
        "parent_id": None,
        "sort_order": 0,
        "title": (text or str(draft.get("cw") or did))[:120],
        "subtitle": ", ".join(str(p) for p in platforms),
        "hero_image": "",
        "tags": [str(p) for p in platforms],
        "keyphrases": [],
        "properties": {},
        "visibility": ["private"],
        "source_ref": {"adapter": "fediverse_draft", "native_id": did},
        "payload": dict(draft),
        "blocks": blocks,
        "updated_at": int(draft.get("updatedAt") or 0),
    }


class FediverseAdapter:
    """Projects social_drafts into Archive with write-through (saved_post entries live in vault_store)."""

    def list_entries(self) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        for draft in social_vault.list_social_drafts().get("drafts") or ():
            if draft.get("id"):
                entries.append(_draft_to_archive(draft))
        return entries

    def get_entry(self, entry_id: str) -> dict[str, Any] | None:
        if entry_id.startswith("archive:social_draft:"):
            did = entry_id[len("archive:social_draft:") :]
            for draft in social_vault.list_social_drafts().get("drafts") or ():
                if draft.get("id") == did:
                    return _draft_to_archive(draft)
        return None

    def put_entry(self, entry: dict[str, Any]) -> None:
        eid = str(entry.get("id") or "")
        payload = entry.get("payload") or {}
        if eid.startswith("archive:social_draft:"):
            did = eid[len("archive:social_draft:") :]
            draft = dict(payload)
            draft["id"] = did
            blocks = entry.get("blocks") or []
            if blocks and isinstance(blocks[0], dict) and "text" in blocks[0]:
                draft["text"] = str(blocks[0]["text"])
            elif entry.get("title") and not draft.get("text"):
                draft["text"] = str(entry["title"])
            social_vault.save_social_draft(did, draft)

    def delete_entry(self, entry_id: str) -> bool:
        if entry_id.startswith("archive:social_draft:"):
            did = entry_id[len("archive:social_draft:") :]
            social_vault.delete_social_draft(did)
            return True
        return False


def sync_social_draft_to_archive(draft: dict[str, Any]) -> None:
    did = str(draft.get("id") or "").strip()
    if not did:
        return
    projected = _draft_to_archive(draft)
    _sync_vault_overlay(
        projected["id"],
        {
            "title": projected["title"],
            "subtitle": projected["subtitle"],
            "payload": projected["payload"],
            "updated_at": projected["updated_at"],
        },
    )
    invalidate_archive_cache()


def delete_social_draft_from_archive(draft_id: str) -> None:
    did = str(draft_id or "").strip()
    if did:
        _delete_vault_overlay(f"archive:social_draft:{did}")
        invalidate_archive_cache()


def SanctuaryAdapter(*args: Any, **kwargs: Any):
    """Compat factory resolving SanctuaryAdapter from the discovered sanctuary module."""
    _ensure_kernel_discovered()
    cls = shell_kernel.call_capability("sanctuary.adapter_cls")
    if cls is None:
        raise RuntimeError("Sanctuary module is not installed or registered.")
    return cls(*args, **kwargs)


def sync_program_card_to_archive(prog_id: str) -> None:
    _ensure_kernel_discovered()
    shell_kernel.call_capability("sanctuary.sync_program_card", prog_id)


def rename_program_archive_data(old_id: str, new_id: str, new_name: str | None = None) -> None:
    _ensure_kernel_discovered()
    shell_kernel.call_capability("sanctuary.rename_program_archive", old_id, new_id, new_name)


def _default_oasis_catalog() -> dict[str, Any]:
    _ensure_kernel_discovered()
    return shell_kernel.call_capability("oasis.default_catalog", default={"records": [], "scripts": []})


def _staging_records_dir() -> Path:
    return Path(OASIS_DIR) / "plugins" / "staging.oesl" / "records"


class OasisAdapter:
    """Projects Oasis CK forms and Rhai scripts, and exports public articles/maps to staging.oesl."""

    def __init__(self, catalog_fn=None, staging_records_dir: Path | None = None) -> None:
        self._catalog_fn = catalog_fn
        self._staging_records_dir = staging_records_dir

    def _records_dir(self) -> Path:
        return self._staging_records_dir or _staging_records_dir()

    def list_entries(self) -> list[dict[str, Any]]:
        try:
            fn = self._catalog_fn or _default_oasis_catalog
            catalog = fn() or {}
        except Exception:
            return []
        _ensure_kernel_discovered()
        staging_override_relpath = shell_kernel.get_capability("oasis.staging_override_relpath")

        entries: list[dict[str, Any]] = []
        for rec in catalog.get("records") or ():
            eid = str(rec.get("editor_id") or "").strip()
            if not eid:
                continue
            rtype = str(rec.get("record_type") or "Item")
            data = rec.get("data") if isinstance(rec.get("data"), dict) else {}
            rec_payload = dict(rec)
            if callable(staging_override_relpath) and not rec_payload.get("staging_file"):
                try:
                    rec_payload["staging_file"] = staging_override_relpath(eid, rtype)
                except ValueError:
                    rec_payload["staging_file"] = f"records/{rtype.lower()}/{eid}.yaml"
            disp = str(data.get("display_name") or data.get("name") or eid)
            entries.append({
                "id": f"archive:oasis_form:{eid}",
                "kind": "oasis_form",
                "domain": "oasis",
                "parent_id": None,
                "sort_order": 0,
                "title": disp,
                "subtitle": f"{rtype} · {eid}",
                "hero_image": "",
                "tags": [rtype.lower()],
                "keyphrases": [eid],
                "properties": {"record_type": rtype},
                "visibility": ["public"],
                "source_ref": {"adapter": "oasis_form", "native_id": eid},
                "payload": rec_payload,
                "blocks": [],
                "updated_at": 0,
            })
        for scr in catalog.get("scripts") or ():
            sid = str(scr.get("id") or scr.get("editor_id") or scr.get("rel_path") or "").strip()
            if not sid:
                continue
            disp = str(scr.get("name") or sid)
            entries.append({
                "id": f"archive:oasis_script:{sid}",
                "kind": "oasis_script",
                "domain": "oasis",
                "parent_id": None,
                "sort_order": 0,
                "title": disp,
                "subtitle": str(scr.get("rel_path") or ""),
                "hero_image": "",
                "tags": ["rhai"],
                "keyphrases": [sid],
                "properties": {},
                "visibility": ["public"],
                "source_ref": {"adapter": "oasis_script", "native_id": sid},
                "payload": dict(scr),
                "blocks": [],
                "updated_at": 0,
            })
        return entries

    def _export_path(self, entry: dict[str, Any]) -> Path:
        kind = entry.get("kind")
        subdir = "maps" if kind == "map" else "articles"
        raw_id = str(entry.get("id") or "")
        tail = raw_id.split(":")[-1] if ":" in raw_id else raw_id
        return self._records_dir() / subdir / f"{_safe_slug(tail)}.yaml"

    def put_entry(self, entry: dict[str, Any]) -> None:
        kind = entry.get("kind")
        if kind not in ("article", "map"):
            return
        vis = entry.get("visibility") or []
        payload = entry.get("payload") or {}
        if "public" not in vis:
            return
        if entry.get("domain") != "oasis" and not payload.get("export_to_oasis"):
            return

        public_copy = filter_for_principal(entry, "player:__oasis_public__")
        if public_copy is None:
            return
        doc: dict[str, Any] = {
            "id": public_copy["id"],
            "kind": kind,
            "title": public_copy.get("title", ""),
            "subtitle": public_copy.get("subtitle", ""),
            "tags": public_copy.get("tags", []),
            "blocks": public_copy.get("blocks", []),
        }
        if kind == "map":
            pub_payload = public_copy.get("payload") or {}
            doc["pins"] = pub_payload.get("pins", [])
            if pub_payload.get("tiles_url"):
                doc["tiles_url"] = pub_payload["tiles_url"]
        out_path = self._export_path(public_copy)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True), encoding="utf-8")

    def delete_entry(self, entry_id: str) -> bool:
        for subdir in ("articles", "maps"):
            tail = entry_id.split(":")[-1] if ":" in entry_id else entry_id
            candidate = self._records_dir() / subdir / f"{_safe_slug(tail)}.yaml"
            if candidate.is_file():
                candidate.unlink()
                return True
        return False


class SebileArtifactAdapter:
    """Projects active Sebile working artifacts into Archive via registered kernel capabilities."""

    def list_entries(self) -> list[dict[str, Any]]:
        _ensure_kernel_discovered()
        return shell_kernel.call_capability("sebile.artifacts.list", default=[])

    def get_entry(self, entry_id: str) -> dict[str, Any] | None:
        if not str(entry_id or "").startswith("archive:artifact:"):
            return None
        _ensure_kernel_discovered()
        return shell_kernel.call_capability("sebile.artifacts.get", entry_id, default=None)

    def put_entry(self, entry: dict[str, Any]) -> None:
        if not str(entry.get("id") or "").startswith("archive:artifact:"):
            return
        _ensure_kernel_discovered()
        shell_kernel.call_capability("sebile.artifacts.write", entry)

    def delete_entry(self, entry_id: str) -> bool:
        if not str(entry_id or "").startswith("archive:artifact:"):
            return False
        _ensure_kernel_discovered()
        return bool(shell_kernel.call_capability("sebile.artifacts.delete", entry_id, default=False))


def register_all_adapters() -> None:
    """Discover installed modules and register their Archive adapter providers."""
    _ensure_kernel_discovered()
    for manifest in shell_kernel.list_manifests():
        adapters = manifest.archive_adapters() or ()
        items = adapters.items() if isinstance(adapters, dict) else adapters
        for name, provider in items:
            register_adapter_provider(name, provider)
