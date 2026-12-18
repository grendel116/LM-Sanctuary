"""Flask Blueprint and optional WebSocket handler for the Shell-level Archive API."""

from __future__ import annotations

import base64
from pathlib import Path
import logging
import threading
import time
from typing import Any

from flask import Blueprint, jsonify, request, send_file

logger = logging.getLogger(__name__)

from shell.archive import crdt_sync, tiler, vault_store
from shell.archive.graph import archive_graph
from shell.archive.schema import InvalidArchiveEntry, filter_for_principal
from shell.paths import OASIS_DIR
from shell.vault import social_vault
from shell.vault.social_vault import VaultLockedError

archive_bp = Blueprint("archive", __name__, url_prefix="/api/archive")

_ADAPTER_LOCK = threading.RLock()
_ADAPTER_PROVIDERS: dict[str, Any] = {}

_CACHE_LOCK = threading.RLock()
_CACHED_BY_ID: dict[str, dict[str, Any]] | None = None
_CACHE_TS: float = 0.0
_CACHE_TTL_S: float = 15.0
_INTERNAL_CONTAINER_KINDS = ("session", "lorebook")


def invalidate_archive_cache() -> None:
    """Drop the in-memory Archive index cache (never persisted to disk)."""
    global _CACHED_BY_ID, _CACHE_TS
    with _CACHE_LOCK:
        _CACHED_BY_ID = None
        _CACHE_TS = 0.0


def register_adapter_provider(name: str, provider: Any) -> None:
    """Register a domain adapter provider for Archive live projection & write-through."""
    key = str(name or "").strip()
    if not key:
        raise ValueError("Adapter provider name must be non-empty")
    with _ADAPTER_LOCK:
        _ADAPTER_PROVIDERS[key] = provider
    invalidate_archive_cache()


def unregister_adapter_provider(name: str) -> None:
    """Remove a registered domain adapter provider."""
    with _ADAPTER_LOCK:
        _ADAPTER_PROVIDERS.pop(str(name or "").strip(), None)
    invalidate_archive_cache()


def _get_providers() -> list[tuple[str, Any]]:
    with _ADAPTER_LOCK:
        return list(_ADAPTER_PROVIDERS.items())


def _merge_adapter_and_vault(adapter_entry: dict[str, Any], vault_entry: dict[str, Any]) -> dict[str, Any]:
    a_payload = adapter_entry.get("payload") if isinstance(adapter_entry.get("payload"), dict) else {}
    v_payload = vault_entry.get("payload") if isinstance(vault_entry.get("payload"), dict) else {}
    a_blocks = adapter_entry.get("blocks") if isinstance(adapter_entry.get("blocks"), list) else []
    v_blocks = vault_entry.get("blocks") if isinstance(vault_entry.get("blocks"), list) else []

    if (
        adapter_entry.get("kind") == "program_card"
        and int(adapter_entry.get("updated_at") or 0) > int(vault_entry.get("updated_at") or 0)
    ):
        merged = dict(vault_entry)
        for key in ("title", "subtitle", "hero_image", "tags", "updated_at"):
            if key in adapter_entry and adapter_entry[key] is not None:
                merged[key] = adapter_entry[key]
        if a_payload or v_payload:
            merged["payload"] = {**v_payload, **a_payload}
        if a_blocks:
            a_by_id = {b["id"]: b for b in a_blocks if isinstance(b, dict) and b.get("id")}
            extra_blocks = [
                blk
                for blk in v_blocks
                if isinstance(blk, dict) and not blk.get("locked") and blk.get("id") not in a_by_id
            ]
            merged["blocks"] = [dict(b) for b in a_blocks] + extra_blocks
        return merged

    merged = dict(adapter_entry)
    merged.update(vault_entry)
    if (
        isinstance(vault_entry.get("title"), str)
        and vault_entry["title"].strip() == adapter_entry.get("id")
        and adapter_entry.get("title")
    ):
        merged["title"] = adapter_entry["title"]
    if a_payload or v_payload:
        merged["payload"] = {**a_payload, **v_payload}
    if adapter_entry.get("source_ref") and not vault_entry.get("source_ref"):
        merged["source_ref"] = adapter_entry["source_ref"]
    if a_blocks and "blocks" in vault_entry:
        if not v_blocks:
            merged["blocks"] = [dict(b) for b in a_blocks]
        else:
            a_by_id = {b["id"]: b for b in a_blocks if isinstance(b, dict) and b.get("id")}
            was_blank_stub = (
                vault_entry.get("title") == adapter_entry.get("id")
                and all(not str(b.get("text") or "").strip() for b in v_blocks if isinstance(b, dict))
            )
            merged_blocks = []
            seen_ids: set[str] = set()
            for blk in v_blocks:
                if not isinstance(blk, dict):
                    continue
                bid = blk.get("id")
                if bid:
                    seen_ids.add(bid)
                tmpl = a_by_id.get(bid) if bid else None
                if tmpl:
                    next_blk = dict(blk)
                    for flag in ("locked", "editable", "placeholder"):
                        if flag in tmpl:
                            next_blk[flag] = tmpl[flag]
                    if was_blank_stub and tmpl.get("locked") and tmpl.get("text"):
                        next_blk["text"] = tmpl["text"]
                    merged_blocks.append(next_blk)
                else:
                    merged_blocks.append(blk)
            missing_locked = [
                dict(b)
                for b in a_blocks
                if isinstance(b, dict) and b.get("locked") and b.get("id") and b["id"] not in seen_ids
            ]
            if missing_locked:
                merged_blocks = missing_locked + merged_blocks
            merged["blocks"] = merged_blocks
    return merged


def _collect_all_entries(force: bool = False) -> list[dict[str, Any]]:
    """Load vault entries + live adapter projections, respecting deletion tombstones."""
    global _CACHED_BY_ID, _CACHE_TS
    try:
        vault_store.require_unlocked()
    except VaultLockedError:
        invalidate_archive_cache()
        archive_graph.clear()
        raise

    with _CACHE_LOCK:
        if not force and _CACHED_BY_ID is not None and (time.monotonic() - _CACHE_TS) < _CACHE_TTL_S:
            return list(_CACHED_BY_ID.values())

    deleted_ids = {d["id"] for d in vault_store.list_deletions()}
    by_id: dict[str, dict[str, Any]] = {}
    for entry in vault_store.list_entries(exclude_kinds=_INTERNAL_CONTAINER_KINDS):
        by_id[entry["id"]] = entry

    providers = _get_providers()
    sanctuary_provider = next((p for name, p in providers if name == "sanctuary"), None)
    disk_program_ids: set[str] = set()
    cleared_pids: set[str] = set()

    for _name, provider in providers:
        list_fn = getattr(provider, "list_entries", None)
        if not callable(list_fn):
            continue
        try:
            provider_entries = list_fn() or ()
        except VaultLockedError:
            raise
        except Exception as exc:
            logger.warning("[archive] Adapter %r list_entries failed: %s", _name, exc)
            continue

        for raw in provider_entries:
            if not isinstance(raw, dict) or not raw.get("id"):
                continue
            eid = str(raw["id"])
            if _name == "sanctuary" and raw.get("kind") == "program_card" and eid.startswith("archive:program_card:"):
                pid = eid[len("archive:program_card:") :].strip()
                if pid:
                    disk_program_ids.add(pid)
                    if eid in deleted_ids and pid not in cleared_pids:
                        cleared_pids.add(pid)
                        vault_store.clear_deletion_tombstones_for_program(pid)
                        deleted_ids.discard(eid)
                        deleted_ids = {
                            did
                            for did in deleted_ids
                            if not (
                                did.startswith(f"archive:session:{pid}:")
                                or did.startswith(f"archive:lorebook:{pid}:")
                                or did.startswith(f"archive:lore_entry:{pid}:")
                                or did.startswith(f"archive:quest:{pid}:")
                                or did.startswith(f"archive:databank_doc:{pid}:")
                                or did == f"archive:program:{pid}"
                            )
                        }
            if eid in deleted_ids:
                continue
            if eid in by_id:
                by_id[eid] = _merge_adapter_and_vault(raw, by_id[eid])
            else:
                if _name == "sanctuary" and raw.get("kind") == "program_card":
                    try:
                        by_id[eid] = vault_store.put_entry(raw)
                        continue
                    except VaultLockedError:
                        raise
                    except Exception as exc:
                        logger.warning("[archive] Failed to backfill %s: %s", eid, exc)
                by_id[eid] = raw

    if sanctuary_provider is not None:
        orphan_card_ids = [
            eid
            for eid, item in list(by_id.items())
            if item.get("kind") == "program_card"
            and eid.startswith("archive:program_card:")
            and eid[len("archive:program_card:") :].strip() not in disk_program_ids
        ]
        for orphan_id in orphan_card_ids:
            try:
                if sanctuary_provider.get_entry(orphan_id) is None:
                    by_id.pop(orphan_id, None)
                    vault_store.delete_entry(orphan_id, record_tombstone=False)
            except Exception as exc:
                logger.warning("[archive] Failed to purge orphan %s: %s", orphan_id, exc)

    entries = list(by_id.values())
    archive_graph.rebuild(entries)
    with _CACHE_LOCK:
        _CACHED_BY_ID = by_id
        _CACHE_TS = time.monotonic()
    return entries


def _find_entry(entry_id: str) -> dict[str, Any] | None:
    _collect_all_entries()
    with _CACHE_LOCK:
        if _CACHED_BY_ID and entry_id in _CACHED_BY_ID:
            return _CACHED_BY_ID[entry_id]

    providers = _get_providers()
    sanctuary_provider = next((p for name, p in providers if name == "sanctuary"), None)
    if entry_id.startswith("archive:program_card:") and sanctuary_provider is not None:
        pid = entry_id[len("archive:program_card:") :].strip()
        disk_entry = sanctuary_provider.get_entry(entry_id)
        if disk_entry is not None and vault_store.is_deleted(entry_id):
            vault_store.clear_deletion_tombstones_for_program(pid)
        elif disk_entry is None:
            if vault_store.has_entry(entry_id):
                vault_store.delete_entry(entry_id, record_tombstone=False)
            return None

    vault_entry = vault_store.get_entry(entry_id)
    if vault_entry is not None:
        for _name, provider in providers:
            get_fn = getattr(provider, "get_entry", None)
            if callable(get_fn):
                try:
                    adapter_entry = get_fn(entry_id)
                except VaultLockedError:
                    raise
                except Exception as exc:
                    logger.warning("[archive] Adapter %r get_entry(%s) failed: %s", _name, entry_id, exc)
                    continue
                if isinstance(adapter_entry, dict):
                    return _merge_adapter_and_vault(adapter_entry, vault_entry)
        return vault_entry

    if vault_store.is_deleted(entry_id):
        return None

    for _name, provider in providers:
        get_fn = getattr(provider, "get_entry", None)
        if callable(get_fn):
            try:
                adapter_entry = get_fn(entry_id)
            except VaultLockedError:
                raise
            except Exception as exc:
                logger.warning("[archive] Adapter %r get_entry(%s) failed: %s", _name, entry_id, exc)
                continue
            if isinstance(adapter_entry, dict):
                if _name == "sanctuary" and adapter_entry.get("kind") == "program_card":
                    try:
                        return vault_store.put_entry(adapter_entry)
                    except VaultLockedError:
                        raise
                    except Exception:
                        pass
                return adapter_entry
    return None


def _build_tree(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    nodes: dict[str, dict[str, Any]] = {}
    for entry in entries:
        node = dict(entry)
        node["children"] = []
        nodes[entry["id"]] = node

    roots: list[dict[str, Any]] = []
    for node in nodes.values():
        pid = node.get("parent_id")
        if pid and pid in nodes and pid != node["id"]:
            nodes[pid]["children"].append(node)
        else:
            roots.append(node)

    def _sort_recursive(items: list[dict[str, Any]]) -> None:
        items.sort(key=lambda item: (item.get("sort_order", 0), str(item.get("title") or "").lower(), item["id"]))
        for child in items:
            _sort_recursive(child["children"])

    _sort_recursive(roots)
    return roots


def _resolve_mentions(entry: dict[str, Any], principal: str | None) -> list[dict[str, Any]]:
    mention_ids: list[str] = []
    seen: set[str] = set()
    for block in entry.get("blocks") or ():
        if not isinstance(block, dict):
            continue
        for mid in block.get("mentions") or ():
            if mid not in seen:
                seen.add(mid)
                mention_ids.append(mid)

    resolved: list[dict[str, Any]] = []
    for mid in mention_ids:
        target = archive_graph.entries.get(mid) or _find_entry(mid)
        if target is None:
            resolved.append({"id": mid, "exists": False})
            continue
        filtered = filter_for_principal(target, principal)
        if filtered is None:
            continue
        resolved.append({
            "id": filtered["id"],
            "exists": True,
            "title": filtered.get("title", filtered["id"]),
            "kind": filtered.get("kind", "article"),
            "domain": filtered.get("domain", "archive"),
        })
    return resolved


def _safe_map_roots(slug: str) -> list[Path]:
    clean = tiler.slugify_map_id(slug)
    return [
        OASIS_DIR / "plugins" / "staging.oesl" / "maps" / clean,
        social_vault.DATA_DIR / "archive_maps" / clean,
        social_vault.DATA_DIR / "codex_maps" / clean,
    ]


@archive_bp.errorhandler(VaultLockedError)
def _handle_vault_locked(exc: VaultLockedError):
    return jsonify({"error": str(exc), "locked": True}), 503


@archive_bp.errorhandler(InvalidArchiveEntry)
def _handle_invalid_entry(exc: InvalidArchiveEntry):
    return jsonify({"error": str(exc)}), 400


@archive_bp.get("/entries")
def get_entries():
    domain = request.args.get("domain") or None
    kind = request.args.get("kind") or None
    tag = request.args.get("tag") or None
    parent_id = request.args.get("parent_id")
    q = (request.args.get("q") or "").strip().lower()
    principal = request.args.get("principal") or None
    want_tree = request.args.get("tree") in ("1", "true", "yes")

    if kind in _INTERNAL_CONTAINER_KINDS:
        source_entries = vault_store.list_entries(domain=domain, kind=kind)
    else:
        source_entries = _collect_all_entries()

    items: list[dict[str, Any]] = []
    for raw in source_entries:
        if domain and raw.get("domain") != domain:
            continue
        if kind and raw.get("kind") != kind:
            continue
        if tag and tag not in (raw.get("tags") or ()):
            continue
        if parent_id is not None:
            if parent_id == "" and raw.get("parent_id") is not None:
                continue
            if parent_id != "" and raw.get("parent_id") != parent_id:
                continue
        filtered = filter_for_principal(raw, principal)
        if filtered is None:
            continue
        if q:
            haystack = " ".join([
                filtered["id"],
                str(filtered.get("title") or ""),
                str(filtered.get("subtitle") or ""),
                " ".join(filtered.get("tags") or ()),
                " ".join(filtered.get("keyphrases") or ()),
            ]).lower()
            if q not in haystack:
                continue
        items.append(filtered)

    items.sort(key=lambda item: (item.get("sort_order", 0), str(item.get("title") or "").lower(), item["id"]))
    resp: dict[str, Any] = {"ok": True, "entries": items}
    if want_tree:
        resp["tree"] = _build_tree(items)
    return jsonify(resp)


@archive_bp.get("/entries/<path:entry_id>")
def get_entry(entry_id: str):
    principal = request.args.get("principal") or None
    _collect_all_entries()
    entry = _find_entry(entry_id)
    if entry is None:
        return jsonify({"error": f"Archive entry not found: {entry_id}"}), 404
    filtered = filter_for_principal(entry, principal)
    if filtered is None:
        return jsonify({"error": "Forbidden"}), 403
    return jsonify({
        "ok": True,
        "entry": filtered,
        "backlinks": archive_graph.get_backlinks(entry_id, principal=principal),
        "mentions": _resolve_mentions(filtered, principal),
    })


@archive_bp.put("/entries/<path:entry_id>")
def put_entry(entry_id: str):
    body = request.get_json(silent=True) or {}
    raw = body.get("entry") if isinstance(body.get("entry"), dict) else body
    if not isinstance(raw, dict):
        return jsonify({"error": "JSON body must be an object"}), 400
    payload = dict(raw)
    payload["id"] = entry_id

    saved = vault_store.put_entry(payload)
    for _name, provider in _get_providers():
        put_fn = getattr(provider, "put_entry", None)
        if callable(put_fn):
            put_fn(saved)

    refreshed = vault_store.get_entry(entry_id)
    if refreshed is not None:
        saved = refreshed
    archive_graph.upsert_entry(saved)
    invalidate_archive_cache()
    return jsonify({"ok": True, "entry": saved})


@archive_bp.delete("/entries/<path:entry_id>")
def delete_entry(entry_id: str):
    existed = vault_store.delete_entry(entry_id)
    for _name, provider in _get_providers():
        del_fn = getattr(provider, "delete_entry", None)
        if callable(del_fn):
            if del_fn(entry_id):
                existed = True
    archive_graph.remove_entry(entry_id)
    invalidate_archive_cache()
    return jsonify({"ok": True, "deleted": existed, "id": entry_id})


@archive_bp.post("/artifacts/promote")
def promote_archive_artifact():
    vault_store.require_unlocked()
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        return jsonify({"error": "JSON body must be an object"}), 400

    from shell.modules import shell_kernel

    if not shell_kernel.list_manifests():
        shell_kernel.discover()
    parse_artifact_entry_id = shell_kernel.get_capability("sebile.artifacts.parse_entry_id")
    promote_artifact = shell_kernel.get_capability("sebile.artifacts.promote")
    if not callable(parse_artifact_entry_id) or not callable(promote_artifact):
        return jsonify({"error": "Artifact promotion requires the Sebile module."}), 501

    session_id = str(body.get("session_id") or "").strip()
    artifact_type = str(body.get("artifact_type") or "").strip()
    raw_entry_id = str(body.get("entry_id") or "").strip()
    if (not session_id or not artifact_type) and raw_entry_id:
        parsed = parse_artifact_entry_id(raw_entry_id)
        if parsed is None:
            return jsonify({"error": f"Invalid artifact entry_id: {raw_entry_id!r}"}), 400
        session_id, artifact_type = parsed

    try:
        promoted = promote_artifact(
            session_id,
            artifact_type,
            target_id=body.get("target_id"),
            target_kind=str(body.get("target_kind") or "artifact"),
            title=body.get("title"),
            tags=body.get("tags") or (),
            remove_working=bool(body.get("remove_working", False)),
        )
    except FileNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except (ValueError, TypeError) as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"ok": True, "entry": promoted})


@archive_bp.get("/graph")
def get_graph():
    principal = request.args.get("principal") or None
    target_id = (request.args.get("target_id") or "").strip()
    hops = request.args.get("hops", default=1, type=int)
    _collect_all_entries()
    if target_id:
        data = archive_graph.neighbors(target_id, hops=hops, principal=principal)
    else:
        data = archive_graph.full_graph(principal=principal)
    return jsonify({"ok": True, **data})


@archive_bp.get("/search")
def search_entries():
    q = request.args.get("q") or ""
    domain = request.args.get("domain") or None
    kind = request.args.get("kind") or None
    tag = request.args.get("tag") or None
    principal = request.args.get("principal") or None
    semantic = request.args.get("semantic") in ("1", "true", "yes")
    limit = request.args.get("limit", default=25, type=int)
    _collect_all_entries()
    results = archive_graph.search_targets(
        q,
        domain=domain,
        kind=kind,
        tag=tag,
        principal=principal,
        semantic=semantic,
        limit=limit,
    )
    return jsonify({"ok": True, "results": results})


@archive_bp.post("/maps/upload_and_slice")
def upload_and_slice_map():
    vault_store.require_unlocked()
    if "file" in request.files:
        f = request.files["file"]
        image_bytes = f.read()
        slug = tiler.slugify_map_id(request.form.get("slug") or Path(f.filename or "map").stem)
        tile_size = int(request.form.get("tile_size") or 256)
        entry_id = (request.form.get("entry_id") or "").strip()
        title = (request.form.get("title") or slug).strip()
    else:
        body = request.get_json(silent=True) or {}
        b64 = body.get("image_b64") or ""
        if not b64:
            return jsonify({"error": "Missing file upload or image_b64"}), 400
        try:
            image_bytes = base64.b64decode(b64, validate=True)
        except Exception as exc:
            return jsonify({"error": f"Invalid base64 image: {exc}"}), 400
        slug = tiler.slugify_map_id(body.get("slug") or body.get("entry_id") or "map")
        tile_size = int(body.get("tile_size") or 256)
        entry_id = str(body.get("entry_id") or "").strip()
        title = str(body.get("title") or slug).strip()

    out_dir = social_vault.DATA_DIR / "archive_maps" / slug
    info = tiler.slice_image_to_xyz_tiles(image_bytes, out_dir, tile_size=tile_size)
    tile_tpl = f"/api/archive/maps/{slug}/tiles/{{z}}/{{x}}/{{y}}.png"

    saved_entry = None
    if entry_id:
        existing = vault_store.get_entry(entry_id) or {}
        payload = dict(existing.get("payload") or {})
        payload.update({
            "slug": slug,
            "tile_url_template": tile_tpl,
            "width": info["width"],
            "height": info["height"],
            "max_zoom": info["max_zoom"],
            "tile_size": info["tile_size"],
        })
        saved_entry = vault_store.put_entry({
            **existing,
            "id": entry_id,
            "kind": "map",
            "domain": existing.get("domain") or "archive",
            "title": existing.get("title") or title,
            "payload": payload,
        })
        archive_graph.upsert_entry(saved_entry)
        invalidate_archive_cache()

    return jsonify({
        "ok": True,
        "slug": slug,
        "tile_url_template": tile_tpl,
        "entry": saved_entry,
        **info,
    })


@archive_bp.post("/maps/bake_cell")
def bake_cell_map():
    vault_store.require_unlocked()
    body = request.get_json(silent=True) or {}
    cell_id = str(body.get("cell_id") or "").strip()
    if not cell_id:
        return jsonify({"error": "cell_id is required"}), 400
    tile_size = int(body.get("tile_size") or 256)
    try:
        info = tiler.bake_cell_orthomap(cell_id, tile_size=tile_size)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 404

    slug = info["slug"]
    tile_tpl = f"/api/archive/maps/{slug}/tiles/{{z}}/{{x}}/{{y}}.png"
    entry_id = str(body.get("entry_id") or "").strip()
    saved_entry = None
    if entry_id or body.get("create_entry"):
        eid = entry_id or f"archive:map:{slug}"
        existing = vault_store.get_entry(eid) or {}
        payload = dict(existing.get("payload") or {})
        payload.update({
            "slug": slug,
            "cell_id": cell_id,
            "tile_url_template": tile_tpl,
            "bounds_world_m": info["bounds_world_m"],
            "width": info["width"],
            "height": info["height"],
            "max_zoom": info["max_zoom"],
            "tile_size": info["tile_size"],
        })
        saved_entry = vault_store.put_entry({
            **existing,
            "id": eid,
            "kind": "map",
            "domain": existing.get("domain") or "oasis",
            "title": existing.get("title") or str(body.get("title") or cell_id),
            "payload": payload,
        })
        archive_graph.upsert_entry(saved_entry)
        invalidate_archive_cache()

    return jsonify({
        "ok": True,
        "tile_url_template": tile_tpl,
        "entry": saved_entry,
        **info,
    })


@archive_bp.get("/maps/<slug>/tiles/<int:z>/<int:x>/<int:y>.png")
def get_map_tile(slug: str, z: int, x: int, y: int):
    if z < 0 or x < 0 or y < 0:
        return jsonify({"error": "Invalid tile coordinates"}), 400
    for root in _safe_map_roots(slug):
        candidate = root / str(z) / str(x) / f"{y}.png"
        if candidate.is_file():
            return send_file(candidate, mimetype="image/png")
    return jsonify({"error": "Tile not found"}), 404


@archive_bp.post("/discover")
def discover_archive():
    body = request.get_json(silent=True) or {}
    entry_id = str(body.get("entry_id") or "").strip()
    if not entry_id:
        entries = _collect_all_entries()
        return jsonify({"ok": True, "count": len(entries)})

    entry = _find_entry(entry_id)
    if entry is None:
        return jsonify({"error": f"Archive entry not found: {entry_id}"}), 404

    principal = str(body.get("principal") or "").strip()
    pin_id = str(body.get("pin_id") or "").strip()
    discovered = body.get("discovered", True)

    updated = dict(entry)
    if pin_id:
        payload = dict(updated.get("payload") or {})
        pins = [dict(p) for p in (payload.get("pins") or ())]
        for pin in pins:
            if str(pin.get("id") or "") == pin_id and principal:
                vis = list(pin.get("visibility") or [])
                if discovered and principal not in vis:
                    vis.append(principal)
                elif not discovered and principal in vis:
                    vis.remove(principal)
                pin["visibility"] = vis
        payload["pins"] = pins
        updated["payload"] = payload
    elif principal:
        vis = list(updated.get("visibility") or ["private"])
        if discovered and principal not in vis:
            vis.append(principal)
        elif not discovered and principal in vis:
            vis.remove(principal)
        updated["visibility"] = vis or ["private"]

    saved = vault_store.put_entry(updated)
    archive_graph.upsert_entry(saved)
    invalidate_archive_cache()
    return jsonify({"ok": True, "entry": saved})


@archive_bp.post("/sync/<path:entry_id>/<channel>")
def sync_entry_channel(entry_id: str, channel: str):
    body = request.get_json(silent=True) or {}
    principal = body.get("principal") or request.args.get("principal") or None
    try:
        result = crdt_sync.sync_channel(
            entry_id,
            channel,
            update_b64=body.get("update"),
            state_vector_b64=body.get("state_vector"),
            ops=body.get("ops"),
            principal=principal,
        )
    except PermissionError as exc:
        return jsonify({"error": str(exc)}), 403
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    invalidate_archive_cache()
    return jsonify(result)


def register_archive_ws(app) -> bool:
    """Register optional WebSocket CRDT sync endpoint if flask-sock is installed."""
    try:
        from flask_sock import Sock
    except ImportError:
        return False

    import json

    sock = Sock(app)

    @sock.route("/api/archive/ws/<path:entry_id>/<channel>")
    def archive_ws(ws, entry_id: str, channel: str):
        while True:
            raw = ws.receive()
            if raw is None:
                break
            try:
                msg = json.loads(raw) if isinstance(raw, str) else {}
                res = crdt_sync.sync_channel(
                    entry_id,
                    channel,
                    update_b64=msg.get("update"),
                    state_vector_b64=msg.get("state_vector"),
                    ops=msg.get("ops"),
                    principal=msg.get("principal"),
                )
                ws.send(json.dumps(res))
            except VaultLockedError as exc:
                ws.send(json.dumps({"error": str(exc), "locked": True}))
            except (PermissionError, ValueError) as exc:
                ws.send(json.dumps({"error": str(exc)}))

    return True


__all__ = [
    "archive_bp",
    "invalidate_archive_cache",
    "register_adapter_provider",
    "register_archive_ws",
    "unregister_adapter_provider",
]
