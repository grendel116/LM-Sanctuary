"""Visibility-partitioned pycrdt CRDT sync and encrypted delta persistence."""

from __future__ import annotations

import base64
import threading
from typing import Any

import pycrdt

from shell.archive import vault_store
from shell.archive.schema import is_visible_to, parse_mentions

_DOC_LOCK = threading.RLock()


def validate_channel(channel: str) -> str:
    """Validate and normalize a Archive CRDT visibility channel."""
    ch = str(channel or "").strip()
    if ch in ("public", "private", "gm_only"):
        return ch
    if ch.startswith("player:") and len(ch) > len("player:"):
        return ch
    if ch.startswith("program:") and len(ch) > len("program:"):
        return ch
    raise ValueError(f"Invalid CRDT channel: {channel!r}")


def is_channel_authorized(channel: str, principal: str | None) -> bool:
    """Return True if principal is authorized to read/sync the given CRDT channel."""
    ch = validate_channel(channel)
    return is_visible_to([ch], principal)


def _load_channel_doc(entry_id: str, channel: str) -> tuple[pycrdt.Doc, int]:
    doc = pycrdt.Doc()
    doc.get("blocks", type=pycrdt.Map)
    updates = vault_store.list_crdt_updates(entry_id, channel, since_seq=0)
    last_seq = 0
    for item in updates:
        raw = item["data"]
        if raw:
            doc.apply_update(raw)
        last_seq = max(last_seq, int(item["seq"]))
    return doc, last_seq


def _apply_block_ops(doc: pycrdt.Doc, ops: list[dict[str, Any]]) -> bytes:
    prev_sv = doc.get_state()
    blocks_map = doc.get("blocks", type=pycrdt.Map)
    for op in ops:
        if not isinstance(op, dict):
            continue
        action = str(op.get("op") or "upsert").strip().lower()
        bid = str(op.get("id") or (op.get("block") or {}).get("id") or "").strip()
        if not bid:
            continue
        if action == "delete":
            if bid in blocks_map:
                del blocks_map[bid]
        else:
            block = dict(op.get("block") or {})
            block["id"] = bid
            if "text" in block:
                block["mentions"] = parse_mentions(str(block.get("text") or ""))
            blocks_map[bid] = block
    return doc.get_update(prev_sv)


def sync_channel(
    entry_id: str,
    channel: str,
    *,
    update_b64: str | None = None,
    state_vector_b64: str | None = None,
    ops: list[dict[str, Any]] | None = None,
    principal: str | None = None,
) -> dict[str, Any]:
    """Merge incoming pycrdt update or JSON block ops for (entry_id, channel) and return delta."""
    eid = str(entry_id or "").strip()
    if not eid:
        raise ValueError("entry_id is required")
    ch = validate_channel(channel)
    if not is_channel_authorized(ch, principal):
        raise PermissionError(f"Principal {principal!r} is not authorized for channel {ch!r}")

    vault_store.require_unlocked()

    with _DOC_LOCK:
        doc, last_seq = _load_channel_doc(eid, ch)

        if update_b64:
            try:
                incoming = base64.b64decode(update_b64, validate=True)
            except Exception as exc:
                raise ValueError("Invalid base64 in 'update'") from exc
            if incoming:
                doc.apply_update(incoming)
                last_seq = vault_store.append_crdt_update(eid, ch, incoming)

        if ops:
            diff = _apply_block_ops(doc, ops)
            if diff:
                last_seq = vault_store.append_crdt_update(eid, ch, diff)

        sv_bytes: bytes | None = None
        if state_vector_b64:
            try:
                sv_bytes = base64.b64decode(state_vector_b64, validate=True)
            except Exception as exc:
                raise ValueError("Invalid base64 in 'state_vector'") from exc

        delta = doc.get_update(sv_bytes) if sv_bytes else doc.get_update()
        server_sv = doc.get_state()
        blocks_py = doc.get("blocks", type=pycrdt.Map).to_py()

    return {
        "ok": True,
        "entry_id": eid,
        "channel": ch,
        "seq": last_seq,
        "state_vector": base64.b64encode(server_sv).decode("ascii"),
        "delta": base64.b64encode(delta).decode("ascii"),
        "blocks": blocks_py,
    }


__all__ = ["is_channel_authorized", "sync_channel", "validate_channel"]
