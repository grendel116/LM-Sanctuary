"""Canonical ArchiveEntry schema, zero-regex mention parser, and ABAC principal filter."""

from __future__ import annotations

import copy
import time
from typing import Any

VALID_KINDS = frozenset({
    "article",
    "artifact",
    "folder",
    "bookmark",
    "program",
    "program_card",
    "journal",
    "coding_note",
    "databank_doc",
    "lore_entry",
    "lorebook",
    "quest",
    "session",
    "saved_post",
    "social_draft",
    "oasis_form",
    "oasis_script",
    "map",
    "board",
})

VALID_DOMAINS = frozenset({
    "archive",
    "browser",
    "sanctuary",
    "fediverse",
    "oasis",
})

VALID_BLOCK_KINDS = frozenset({
    "paragraph",
    "heading",
    "callout",
    "quote",
    "code",
    "divider",
})

_OWNER_PRINCIPALS = frozenset({"", "gm", "owner"})
_MENTION_PREFIX_BOUNDARY = frozenset({" ", "\t", "\n", "\r", "(", "[", "{", '"', "'", "<", ">", ","})
_MENTION_TRAILING_STRIP = ".,;:!?)'\"]}>"


class InvalidArchiveEntry(ValueError):
    """Raised when a ArchiveEntry payload fails schema validation."""


def parse_mentions(text: str) -> list[str]:
    """Extract [[target_id|label]], [[target_id]], and @target_id mentions without regex."""
    if not text or not isinstance(text, str):
        return []
    found: list[str] = []
    seen: set[str] = set()

    def _add(target: str) -> None:
        cleaned = target.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            found.append(cleaned)

    # 1. Scan [[target_id|label]] or [[target_id]]
    idx = 0
    length = len(text)
    while idx < length:
        start = text.find("[[", idx)
        if start == -1:
            break
        end = text.find("]]", start + 2)
        if end == -1:
            break
        inner = text[start + 2 : end]
        pipe = inner.find("|")
        target = inner[:pipe] if pipe != -1 else inner
        if "\n" not in target:
            _add(target)
        idx = end + 2

    # 2. Scan @target_id
    idx = 0
    while idx < length:
        at = text.find("@", idx)
        if at == -1:
            break
        if at == 0 or text[at - 1] in _MENTION_PREFIX_BOUNDARY:
            end = at + 1
            while end < length and not text[end].isspace() and text[end] not in ('"', "'", "<", ">"):
                end += 1
            token = text[at + 1 : end].rstrip(_MENTION_TRAILING_STRIP)
            if token and not token.startswith("@"):
                _add(token)
            idx = end
        else:
            idx = at + 1

    return found


def _normalize_str_list(val: Any) -> list[str]:
    if not val:
        return []
    if isinstance(val, str):
        s = val.strip()
        return [s] if s else []
    if isinstance(val, (list, tuple, set)):
        out: list[str] = []
        seen: set[str] = set()
        for item in val:
            s = str(item).strip()
            if s and s not in seen:
                seen.add(s)
                out.append(s)
        return out
    raise InvalidArchiveEntry("Expected list of strings")


def _normalize_visibility(val: Any, default: list[str] | None = None) -> list[str]:
    if val is None:
        return list(default) if default is not None else ["private"]
    items = _normalize_str_list(val)
    if not items and default is not None:
        return list(default)
    for item in items:
        if item in ("private", "public", "gm_only"):
            continue
        if item.startswith("program:") and len(item) > len("program:"):
            continue
        if item.startswith("player:") and len(item) > len("player:"):
            continue
        raise InvalidArchiveEntry(f"Invalid visibility scope: {item!r}")
    return items


def _normalize_block(raw: Any, index: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise InvalidArchiveEntry(f"Block at index {index} must be an object")
    bkind = str(raw.get("kind") or "paragraph").strip()
    if bkind not in VALID_BLOCK_KINDS:
        raise InvalidArchiveEntry(f"Invalid block kind: {bkind!r}")
    bid = str(raw.get("id") or f"blk_{index}").strip()
    text = str(raw.get("text") or "")
    parsed = parse_mentions(text)
    explicit = _normalize_str_list(raw.get("mentions"))
    mentions: list[str] = []
    seen: set[str] = set()
    for m in (*parsed, *explicit):
        if m not in seen:
            seen.add(m)
            mentions.append(m)
    vis = _normalize_visibility(raw.get("visibility"), default=[]) if "visibility" in raw and raw.get("visibility") is not None else []
    out = dict(raw)
    out["id"] = bid
    out["kind"] = bkind
    out["text"] = text
    out["mentions"] = mentions
    out["visibility"] = vis
    if raw.get("locked"):
        out["locked"] = True
    if raw.get("editable") is False:
        out["editable"] = False
    if raw.get("placeholder"):
        out["placeholder"] = str(raw["placeholder"])
    return out


def validate_entry(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize a ArchiveEntry dictionary."""
    if not isinstance(raw, dict):
        raise InvalidArchiveEntry("Entry must be a JSON object")

    entry_id = str(raw.get("id") or "").strip()
    if not entry_id or any(ch.isspace() for ch in entry_id):
        raise InvalidArchiveEntry("Entry 'id' must be a non-empty string without whitespace")

    kind = str(raw.get("kind") or "article").strip()
    if kind not in VALID_KINDS:
        raise InvalidArchiveEntry(f"Invalid kind: {kind!r}")

    domain = str(raw.get("domain") or "archive").strip()
    if domain not in VALID_DOMAINS:
        raise InvalidArchiveEntry(f"Invalid domain: {domain!r}")

    parent_raw = raw.get("parent_id")
    parent_id = str(parent_raw).strip() if parent_raw is not None and str(parent_raw).strip() else None

    sort_raw = raw.get("sort_order", 0)
    try:
        sort_order = int(sort_raw) if isinstance(sort_raw, (int, bool)) else float(sort_raw)
    except (TypeError, ValueError) as exc:
        raise InvalidArchiveEntry("Invalid 'sort_order'") from exc

    title = str(raw.get("title") if raw.get("title") is not None else entry_id).strip() or entry_id
    subtitle = str(raw.get("subtitle") or "")
    hero_image = str(raw.get("hero_image") or "")

    tags = _normalize_str_list(raw.get("tags"))
    keyphrases = _normalize_str_list(raw.get("keyphrases"))

    props_raw = raw.get("properties")
    if props_raw is None:
        properties: dict[str, Any] = {}
    elif isinstance(props_raw, dict):
        properties = dict(props_raw)
    else:
        raise InvalidArchiveEntry("'properties' must be an object")

    visibility = _normalize_visibility(raw.get("visibility"), default=["private"])

    sref_raw = raw.get("source_ref")
    if sref_raw is None:
        source_ref: dict[str, Any] = {}
    elif isinstance(sref_raw, dict):
        source_ref = {
            "adapter": str(sref_raw.get("adapter") or "").strip(),
            "native_id": str(sref_raw.get("native_id") or "").strip(),
        }
    else:
        raise InvalidArchiveEntry("'source_ref' must be an object")

    payload_raw = raw.get("payload")
    if payload_raw is None:
        payload: dict[str, Any] = {}
    elif isinstance(payload_raw, dict):
        payload = copy.deepcopy(payload_raw)
    else:
        raise InvalidArchiveEntry("'payload' must be an object")

    blocks_raw = raw.get("blocks")
    if blocks_raw is None:
        blocks: list[dict[str, Any]] = []
    elif isinstance(blocks_raw, list):
        blocks = [_normalize_block(b, i) for i, b in enumerate(blocks_raw)]
    else:
        raise InvalidArchiveEntry("'blocks' must be a list")

    updated_raw = raw.get("updated_at")
    if updated_raw is None:
        updated_at = int(time.time() * 1000)
    else:
        try:
            updated_at = int(updated_raw)
        except (TypeError, ValueError) as exc:
            raise InvalidArchiveEntry("Invalid 'updated_at'") from exc

    return {
        "id": entry_id,
        "kind": kind,
        "domain": domain,
        "parent_id": parent_id,
        "sort_order": sort_order,
        "title": title,
        "subtitle": subtitle,
        "hero_image": hero_image,
        "tags": tags,
        "keyphrases": keyphrases,
        "properties": properties,
        "visibility": visibility,
        "source_ref": source_ref,
        "payload": payload,
        "blocks": blocks,
        "updated_at": updated_at,
    }


def is_visible_to(visibility: list[str] | None, principal: str | None) -> bool:
    """Return True if principal is authorized to see an item with the given visibility list."""
    norm_principal = (principal or "").strip()
    if principal is None or norm_principal in _OWNER_PRINCIPALS:
        return True
    scopes = visibility if visibility else ["private"]
    if "public" in scopes:
        return True
    if norm_principal in scopes:
        return True
    return False


def filter_for_principal(entry: dict[str, Any], principal: str | None) -> dict[str, Any] | None:
    """Return a copy of entry with unauthorized blocks, pins, nodes, and edges stripped."""
    if not isinstance(entry, dict):
        return None
    if not is_visible_to(entry.get("visibility"), principal):
        return None

    filtered = copy.deepcopy(entry)
    norm_principal = (principal or "").strip()
    if principal is None or norm_principal in _OWNER_PRINCIPALS:
        return filtered

    blocks = filtered.get("blocks")
    if isinstance(blocks, list):
        filtered["blocks"] = [
            b for b in blocks
            if isinstance(b, dict) and (not b.get("visibility") or is_visible_to(b.get("visibility"), norm_principal))
        ]

    payload = filtered.get("payload")
    if isinstance(payload, dict):
        pins = payload.get("pins")
        if isinstance(pins, list):
            payload["pins"] = [
                p for p in pins
                if isinstance(p, dict) and (not p.get("visibility") or is_visible_to(p.get("visibility"), norm_principal))
            ]

        nodes = payload.get("nodes")
        visible_node_ids: set[str] | None = None
        if isinstance(nodes, list):
            kept_nodes = [
                n for n in nodes
                if isinstance(n, dict) and (not n.get("visibility") or is_visible_to(n.get("visibility"), norm_principal))
            ]
            payload["nodes"] = kept_nodes
            visible_node_ids = {str(n.get("id")) for n in kept_nodes if n.get("id") is not None}

        edges = payload.get("edges")
        if isinstance(edges, list):
            kept_edges = []
            for edge in edges:
                if not isinstance(edge, dict):
                    continue
                if edge.get("visibility") and not is_visible_to(edge.get("visibility"), norm_principal):
                    continue
                if visible_node_ids is not None:
                    src = edge.get("source") if "source" in edge else edge.get("from")
                    dst = edge.get("target") if "target" in edge else edge.get("to")
                    if (src is not None and str(src) not in visible_node_ids) or (
                        dst is not None and str(dst) not in visible_node_ids
                    ):
                        continue
                kept_edges.append(edge)
            payload["edges"] = kept_edges

    return filtered
