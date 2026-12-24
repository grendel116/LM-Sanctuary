"""Encrypted Universal Archive persistence and matching for Program journals."""

from __future__ import annotations

import os
import re
import sys
import threading
import time
import uuid

from cryptography.fernet import InvalidToken

from sanctuary.utils.session_data import read_legacy_file
from sanctuary.variables.settings import PROGRAMS_DIR
from shell.archive import vault_store
from shell.vault import social_vault
from shell.vault.social_vault import VaultLockedError

_lock = threading.RLock()


def _invalidate_archive_cache() -> None:
    routes_mod = sys.modules.get("shell.archive.routes")
    if routes_mod is not None:
        fn = getattr(routes_mod, "invalidate_archive_cache", None)
        if callable(fn):
            fn()


def _resolve_program(program_id: str | None = None) -> str:
    if program_id:
        return "".join("_" if ch.isspace() else ch for ch in str(program_id).strip()) or "sebile"
    from sebile.runner import get_active_program

    prog = get_active_program()
    return "".join("_" if ch.isspace() else ch for ch in str(prog or "sebile").strip()) or "sebile"


def _get_journals_path(program_id: str = None) -> str:
    return os.path.join(PROGRAMS_DIR, _resolve_program(program_id), "journals.json")


def _safe_journal_id(raw_id: object) -> str:
    cleaned = "".join("_" if ch.isspace() else ch for ch in str(raw_id or "").strip())
    return cleaned or str(uuid.uuid4())


def _entry_belongs_to_program(raw: dict, prog_id: str) -> bool:
    payload = raw.get("payload") or {}
    if payload.get("bundle"):
        return False
    if payload.get("program_id") == prog_id:
        return True
    if raw.get("parent_id") == f"archive:program_card:{prog_id}":
        return True
    native = str((raw.get("source_ref") or {}).get("native_id") or "")
    if native.startswith(f"{prog_id}:"):
        return True
    return f"program:{prog_id}" in (raw.get("visibility") or ())


def _journal_to_archive_entry(prog_id: str, item: dict) -> dict:
    jid = _safe_journal_id(item.get("id"))
    kps = [str(k).strip().lower() for k in (item.get("keyphrases") or ()) if str(k).strip()]
    content = str(item.get("content") or "").strip()[:300]
    ts = float(item.get("timestamp") if item.get("timestamp") is not None else time.time())
    vis = [f"program:{prog_id}", "gm_only"]
    payload = {
        "program_id": prog_id,
        "id": jid,
        "keyphrases": kps,
        "content": content,
        "timestamp": ts,
    }
    if item.get("vector"):
        payload["vector"] = list(item["vector"])
    return {
        "id": f"archive:journal:{jid}",
        "kind": "journal",
        "domain": "sanctuary",
        "parent_id": f"archive:program_card:{prog_id}",
        "sort_order": 0,
        "title": (content or jid)[:80],
        "subtitle": ", ".join(kps[:4]),
        "hero_image": "",
        "tags": [prog_id],
        "keyphrases": kps,
        "properties": {},
        "visibility": vis,
        "source_ref": {"adapter": "sanctuary_journal", "native_id": f"{prog_id}:{jid}"},
        "payload": payload,
        "blocks": (
            [{"id": "content", "kind": "paragraph", "text": content, "locked": True, "mentions": [], "visibility": []}]
            if content
            else []
        ),
        "updated_at": int(ts * 1000),
    }


def _archive_entry_to_journal(raw: dict) -> dict:
    payload = raw.get("payload") or {}
    raw_id = str(raw.get("id") or "")
    jid = str(payload.get("id") or (raw_id[len("archive:journal:") :] if raw_id.startswith("archive:journal:") else raw_id))
    blocks = raw.get("blocks") or []
    blk_text = (
        str(blocks[0]["text"]).strip()[:300]
        if (blocks and isinstance(blocks[0], dict) and "text" in blocks[0])
        else None
    )
    content = blk_text if blk_text is not None else str(payload.get("content") or "").strip()[:300]
    kps = [str(k).strip().lower() for k in (raw.get("keyphrases") or payload.get("keyphrases") or ()) if str(k).strip()]
    ts_raw = payload.get("timestamp")
    ts = float(ts_raw) if ts_raw is not None else (float(raw.get("updated_at") or 0) / 1000.0)
    out = {"id": jid, "keyphrases": kps, "content": content, "timestamp": ts}
    if payload.get("vector"):
        out["vector"] = list(payload["vector"])
    return out


def _migrate_legacy_journals_if_needed(prog_id: str) -> None:
    legacy_path = os.path.join(PROGRAMS_DIR, prog_id, "journals.json")
    if not os.path.isfile(legacy_path):
        return
    try:
        legacy = read_legacy_file(legacy_path)
    except InvalidToken as exc:
        raise VaultLockedError(
            "Encrypted journals could not be decrypted with the active vault key."
        ) from exc
    vault_store.require_unlocked()
    if isinstance(legacy, list):
        for item in legacy:
            if isinstance(item, dict):
                vault_store.put_entry(_journal_to_archive_entry(prog_id, item))
    os.remove(legacy_path)
    _invalidate_archive_cache()


def get_journal_entries(program_id: str = None) -> list:
    prog_id = _resolve_program(program_id)
    with _lock:
        _migrate_legacy_journals_if_needed(prog_id)
        vault_store.require_unlocked()
        rows = vault_store.list_entries(domain="sanctuary", kind="journal")
        entries = [_archive_entry_to_journal(r) for r in rows if _entry_belongs_to_program(r, prog_id)]
        entries.sort(key=lambda item: (float(item.get("timestamp") or 0), str(item.get("id") or "")))
        return entries


def save_journal_entries(entries: list, program_id: str = None):
    prog_id = _resolve_program(program_id)
    with _lock:
        vault_store.require_unlocked()
        legacy_path = os.path.join(PROGRAMS_DIR, prog_id, "journals.json")
        if os.path.isfile(legacy_path):
            try:
                os.remove(legacy_path)
            except OSError:
                pass

        existing_ids = {
            r["id"]
            for r in vault_store.list_entries(domain="sanctuary", kind="journal")
            if _entry_belongs_to_program(r, prog_id)
        }
        kept_ids: set[str] = set()
        for item in entries or ():
            if not isinstance(item, dict):
                continue
            archive_entry = _journal_to_archive_entry(prog_id, item)
            kept_ids.add(archive_entry["id"])
            vault_store.put_entry(archive_entry)
        for stale_id in existing_ids - kept_ids:
            vault_store.delete_entry(stale_id)
        _invalidate_archive_cache()


def add_journal_entry(keyphrases_str: str, content: str, program_id: str = None) -> dict:
    prog_id = _resolve_program(program_id)
    with _lock:
        _migrate_legacy_journals_if_needed(prog_id)
        keyphrases = [k.strip().lower() for k in keyphrases_str.split(",") if k.strip()]
        entry = {
            "id": str(uuid.uuid4()),
            "keyphrases": keyphrases,
            "content": content.strip()[:300],
            "timestamp": time.time(),
        }
        try:
            from sanctuary.skills.vectorized_databank.databank import get_embedding_model

            vec = get_embedding_model().encode(entry["content"])
            entry["vector"] = vec.tolist()
        except Exception:
            pass

        vault_store.put_entry(_journal_to_archive_entry(prog_id, entry))
        _invalidate_archive_cache()
        return entry


def delete_journal_entry(entry_id: str, program_id: str = None) -> bool:
    prog_id = _resolve_program(program_id)
    with _lock:
        _migrate_legacy_journals_if_needed(prog_id)
        archive_id = entry_id if str(entry_id).startswith("archive:journal:") else f"archive:journal:{entry_id}"
        existing = vault_store.get_entry(archive_id)
        if existing is None or not _entry_belongs_to_program(existing, prog_id):
            return False
        deleted = vault_store.delete_entry(archive_id)
        if deleted:
            _invalidate_archive_cache()
        return deleted


def _archive_article_entries(program_id: str) -> list:
    try:
        from shell.archive.schema import filter_for_principal

        if (
            getattr(vault_store.list_entries, "__module__", "") == "shell.archive.vault_store"
            and not vault_store.db_exists()
        ):
            return []

        principal = f"program:{program_id}"
        out = []
        for raw in vault_store.list_entries(kind="article"):
            kps = [str(k).strip().lower() for k in (raw.get("keyphrases") or ()) if str(k).strip()]
            if not kps:
                continue
            filtered = filter_for_principal(raw, principal)
            if filtered is None:
                continue
            text_parts = [
                str(b.get("text") or "").strip()
                for b in (filtered.get("blocks") or ())
                if isinstance(b, dict) and b.get("text")
            ]
            content = "\n".join(text_parts).strip() or str(filtered.get("subtitle") or filtered.get("title") or "").strip()
            if not content:
                continue
            out.append({
                "id": filtered["id"],
                "keyphrases": kps,
                "content": content[:300],
                "timestamp": float(filtered.get("updated_at") or 0) / 1000.0,
                "source": "archive",
            })
        return out
    except Exception:
        return []


def match_journals(user_message: str, program_id: str = None, query_vector=None) -> list:
    """Finds top 3 matching journal entries using keyword matching and semantic similarity."""
    if not user_message:
        return []

    pid = _resolve_program(program_id)
    entries = get_journal_entries(pid)
    archive_entries = _archive_article_entries(pid)
    all_candidates = list(entries) + archive_entries
    if not all_candidates:
        return []

    msg_clean = user_message.lower()

    memory_keywords = {"journal", "journals", "memory", "memories", "remember", "remembering", "recollect", "recalled", "notes", "past", "history"}
    has_memory_keyword = any(re.search(r"\b" + re.escape(kw) + r"\b", msg_clean) for kw in memory_keywords)

    matched = []
    for entry in all_candidates:
        kps = entry.get("keyphrases", [])
        content = entry.get("content", "")
        if not content:
            continue

        score = 0
        for kp in kps:
            if len(kp) <= 3:
                pattern = r"\b" + re.escape(kp) + r"\b"
                if re.search(pattern, msg_clean):
                    score += 1
            elif kp in msg_clean:
                score += len(kp)

        if score > 0:
            matched.append((score, entry))

    matched.sort(key=lambda x: (x[0], x[1].get("timestamp", 0)), reverse=True)
    if matched:
        return [item[1] for item in matched[:3]]

    try:
        import numpy as np
        from sanctuary.skills.vectorized_databank.databank import get_embedding_model

        if query_vector is None:
            query_vector = get_embedding_model().encode(user_message)
        query_norm = np.linalg.norm(query_vector)
        if query_norm > 0:
            missing_indices = [i for i, e in enumerate(entries) if e.get("content") and not e.get("vector")]
            if missing_indices:
                model = get_embedding_model()
                missing_texts = [entries[i]["content"] for i in missing_indices]
                vecs = model.encode(missing_texts)
                needs_save = False
                for idx, vec in zip(missing_indices, vecs):
                    entries[idx]["vector"] = vec.tolist()
                    needs_save = True
                if needs_save:
                    save_journal_entries(entries, pid)

            semantic_matched = []
            for entry in entries:
                stored_vec = entry.get("vector")
                if not stored_vec or not entry.get("content"):
                    continue
                content_vec = np.array(stored_vec)
                content_norm = np.linalg.norm(content_vec)
                if content_norm == 0:
                    continue
                similarity = float(np.dot(query_vector, content_vec) / (query_norm * content_norm))
                if similarity >= 0.28:
                    semantic_matched.append((similarity, entry))

            semantic_matched.sort(key=lambda x: x[0], reverse=True)
            if semantic_matched:
                return [item[1] for item in semantic_matched[:3]]
    except Exception as e:
        print(f"[Journals] Semantic matching notice: {e}")

    if has_memory_keyword:
        sorted_recent = sorted(entries, key=lambda x: x.get("timestamp", 0), reverse=True)
        return sorted_recent[:3]

    return []


_CODING_NOTE_CAP = 400
_WHITEBOARD_SUMMARY_CAP = 800
_WHITEBOARD_RECENT_MAX = 2


def _safe_session_id(session_id: str | None = None) -> str:
    cleaned = "".join(c for c in str(session_id or "").strip() if c.isalnum() or c in "-_")
    return cleaned or "default"


def _entry_session_id(raw: dict, prog_id: str) -> str:
    payload = raw.get("payload") or {}
    raw_sid = payload.get("session_id")
    if raw_sid:
        return _safe_session_id(str(raw_sid))
    parent = str(raw.get("parent_id") or "")
    prefix = f"archive:session:{prog_id}:"
    if parent.startswith(prefix):
        return _safe_session_id(parent[len(prefix):])
    return "default"


def _entry_belongs_to_coding_session(raw: dict, prog_id: str, session_id: str | None = None) -> bool:
    if not _entry_belongs_to_program(raw, prog_id):
        return False
    return _entry_session_id(raw, prog_id) == _safe_session_id(session_id)


def _whiteboard_summary_id(prog_id: str, session_id: str | None = None) -> str:
    return f"wb_summary_{_safe_journal_id(prog_id)}_{_safe_session_id(session_id)}"


def _is_whiteboard_summary(entry: dict, prog_id: str | None = None) -> bool:
    eid = str(entry.get("id") or "")
    if eid.startswith("wb_summary_"):
        return True
    kps = [str(k).strip().lower() for k in (entry.get("keyphrases") or ())]
    return "whiteboard_summary" in kps


def _split_topic_kv(clean_line: str) -> tuple[str, str]:
    for sep in ("=", ":"):
        if sep in clean_line:
            head, _, tail = clean_line.partition(sep)
            key = head.strip().lower()
            if 2 <= len(key) <= 28 and "/" not in key and " " not in key:
                return key, tail.strip()
    return "", clean_line


def _note_topic_prefix(clean_line: str) -> str:
    key, _ = _split_topic_kv(clean_line)
    return key


def _merge_whiteboard_summary(existing_summary: str, additions: list[str], cap: int = _WHITEBOARD_SUMMARY_CAP) -> str:
    parts: list[str] = []
    seen: set[str] = set()
    topic_idx: dict[str, int] = {}

    def _upsert(raw_item: str, max_len: int | None = None) -> None:
        clean = " ".join(str(raw_item or "").lstrip("-•* ").split()).strip()
        if not clean:
            return
        if max_len and len(clean) > max_len:
            clean = clean[: max_len - 3].rstrip() + "..."
        key, val = _split_topic_kv(clean)
        packed = f"{key}={val}" if key else clean
        low = packed.lower()
        if low in seen:
            return
        if key and key in topic_idx:
            old_part = parts[topic_idx[key]]
            seen.discard(old_part.lower())
            parts[topic_idx[key]] = packed
        else:
            if key:
                topic_idx[key] = len(parts)
            parts.append(packed)
        seen.add(low)

    for line in (existing_summary or "").splitlines():
        for seg in line.split(" | "):
            _upsert(seg)
    for item in additions:
        _upsert(item, max_len=200)
    while parts and len(" | ".join(parts)) > cap:
        parts.pop(0)
    return " | ".join(parts)[:cap].rstrip()


def clear_coding_whiteboard_summary(program_id: str | None = None, session_id: str | None = None) -> bool:
    """Remove any prior task's rolled-up whiteboard summary when starting a fresh /plan."""
    prog_id = _resolve_program(program_id)
    sid = _safe_session_id(session_id)
    wb_id = _whiteboard_summary_id(prog_id, sid)
    with _lock:
        vault_store.require_unlocked()
        if vault_store.get_entry(wb_id) is None:
            return False
        vault_store.delete_entry(wb_id)
        return True


def compact_coding_whiteboard(
    program_id: str | None = None,
    extra_summary: str = "",
    session_id: str | None = None,
) -> dict | None:
    """Enforce bounded per-session whiteboard: at most 1 rolled-up summary + 2 most recent notes."""
    prog_id = _resolve_program(program_id)
    sid = _safe_session_id(session_id)
    with _lock:
        vault_store.require_unlocked()
        rows = vault_store.list_entries(domain="sanctuary", kind="coding_note")
        entries = [_archive_entry_to_coding_note(r) for r in rows if _entry_belongs_to_coding_session(r, prog_id, sid)]
        summary_entry = next((e for e in entries if _is_whiteboard_summary(e, prog_id)), None)
        recent_notes = [e for e in entries if not _is_whiteboard_summary(e, prog_id)]
        recent_notes.sort(key=lambda item: (float(item.get("timestamp") or 0), str(item.get("id") or "")))

        overflow = recent_notes[:-_WHITEBOARD_RECENT_MAX] if len(recent_notes) > _WHITEBOARD_RECENT_MAX else []
        kept_recent = recent_notes[-_WHITEBOARD_RECENT_MAX:]
        kept_blob = " ".join(str(e.get("content") or "").lower() for e in kept_recent)
        fold_texts = [e.get("content", "") for e in overflow if e.get("content")]

        # If a kept recent note updates a `topic:` already present in the existing whiteboard summary,
        # refresh that topic bullet in wb_summary immediately so stale hypotheses don't linger.
        existing_summary_text = (summary_entry or {}).get("content", "")
        if existing_summary_text:
            existing_topics = {
                _note_topic_prefix(" ".join(seg.lstrip("-•* ").split()).strip())
                for line in existing_summary_text.splitlines()
                for seg in line.split(" | ")
            }
            existing_topics.discard("")
            for kn in kept_recent:
                kcontent = str(kn.get("content") or "").strip()
                ktopic = _note_topic_prefix(" ".join(kcontent.lstrip("-•* ").split()).strip())
                if ktopic and ktopic in existing_topics:
                    fold_texts.append(kcontent)

        if extra_summary and extra_summary.strip():
            clean_extra = extra_summary.strip()
            # Skip folding end_coding summary if its core findings are already in the kept recent notes
            sig_words = [w for w in re.findall(r"[a-z0-9_]{4,}", clean_extra.lower()) if w not in {"task", "audit", "complete", "found", "confirmed", "leak", "leaks"}]
            overlap = sum(1 for w in sig_words if w in kept_blob)
            if not sig_words or (overlap / len(sig_words)) < 0.65:
                fold_texts.append(clean_extra)

        if not fold_texts and not overflow:
            return summary_entry

        merged_text = _merge_whiteboard_summary(
            (summary_entry or {}).get("content", ""),
            fold_texts,
            cap=_WHITEBOARD_SUMMARY_CAP,
        )
        merged_kps: list[str] = ["whiteboard_summary"]
        for src in ([summary_entry] if summary_entry else []) + overflow:
            for k in (src.get("keyphrases") or ()):
                kl = str(k).strip().lower()
                if kl and kl not in merged_kps and len(merged_kps) < 8:
                    merged_kps.append(kl)

        for old_item in overflow:
            old_archive_id = f"archive:coding_note:{_safe_journal_id(old_item.get('id'))}"
            vault_store.delete_entry(old_archive_id)

        if merged_text:
            wb_entry = {
                "id": _whiteboard_summary_id(prog_id, sid),
                "session_id": sid,
                "keyphrases": merged_kps,
                "content": merged_text,
                "timestamp": time.time(),
            }
            vault_store.put_entry(_coding_note_to_archive_entry(prog_id, wb_entry, session_id=sid))
            _invalidate_archive_cache()
            return wb_entry
        _invalidate_archive_cache()
        return summary_entry


def _coding_note_to_archive_entry(prog_id: str, item: dict, session_id: str | None = None) -> dict:
    nid = _safe_journal_id(item.get("id"))
    sid = _safe_session_id(session_id if session_id is not None else item.get("session_id"))
    kps = [str(k).strip().lower() for k in (item.get("keyphrases") or ()) if str(k).strip()]
    content = str(item.get("content") or "").strip()[:_CODING_NOTE_CAP]
    ts = float(item.get("timestamp") if item.get("timestamp") is not None else time.time())
    vis = [f"program:{prog_id}", "gm_only"]
    payload = {
        "program_id": prog_id,
        "session_id": sid,
        "id": nid,
        "keyphrases": kps,
        "content": content,
        "timestamp": ts,
    }
    if item.get("vector"):
        payload["vector"] = list(item["vector"])
    return {
        "id": f"archive:coding_note:{nid}",
        "kind": "coding_note",
        "domain": "sanctuary",
        "parent_id": f"archive:session:{prog_id}:{sid}",
        "sort_order": 0,
        "title": (content or nid)[:80],
        "subtitle": ", ".join(kps[:4]),
        "hero_image": "",
        "tags": [prog_id, f"session:{sid}", "coding_note"],
        "keyphrases": kps,
        "properties": {},
        "visibility": vis,
        "source_ref": {"adapter": "sanctuary_coding_note", "native_id": f"{prog_id}:{sid}:{nid}"},
        "payload": payload,
        "blocks": (
            [{"id": "content", "kind": "code", "text": content, "locked": True, "mentions": [], "visibility": []}]
            if content
            else []
        ),
        "updated_at": int(ts * 1000),
    }


def _archive_entry_to_coding_note(raw: dict) -> dict:
    payload = raw.get("payload") or {}
    raw_id = str(raw.get("id") or "")
    prefix = "archive:coding_note:"
    nid = str(payload.get("id") or (raw_id[len(prefix) :] if raw_id.startswith(prefix) else raw_id))
    blocks = raw.get("blocks") or []
    blk_text = (
        str(blocks[0]["text"]).strip()[:_CODING_NOTE_CAP]
        if (blocks and isinstance(blocks[0], dict) and "text" in blocks[0])
        else None
    )
    content = blk_text if blk_text is not None else str(payload.get("content") or "").strip()[:_CODING_NOTE_CAP]
    kps = [str(k).strip().lower() for k in (raw.get("keyphrases") or payload.get("keyphrases") or ()) if str(k).strip()]
    ts_raw = payload.get("timestamp")
    ts = float(ts_raw) if ts_raw is not None else (float(raw.get("updated_at") or 0) / 1000.0)
    out = {"id": nid, "keyphrases": kps, "content": content, "timestamp": ts}
    if payload.get("session_id"):
        out["session_id"] = _safe_session_id(str(payload["session_id"]))
    if payload.get("vector"):
        out["vector"] = list(payload["vector"])
    return out


def get_coding_notes(program_id: str | None = None, session_id: str | None = None) -> list:
    prog_id = _resolve_program(program_id)
    sid = _safe_session_id(session_id)
    with _lock:
        vault_store.require_unlocked()
        rows = vault_store.list_entries(domain="sanctuary", kind="coding_note")
        entries = [_archive_entry_to_coding_note(r) for r in rows if _entry_belongs_to_coding_session(r, prog_id, sid)]
        entries.sort(key=lambda item: (float(item.get("timestamp") or 0), str(item.get("id") or "")))
        return entries


def save_coding_notes(entries: list, program_id: str | None = None, session_id: str | None = None) -> None:
    prog_id = _resolve_program(program_id)
    sid = _safe_session_id(session_id)
    with _lock:
        vault_store.require_unlocked()
        existing_ids = {
            r["id"]
            for r in vault_store.list_entries(domain="sanctuary", kind="coding_note")
            if _entry_belongs_to_coding_session(r, prog_id, sid)
        }
        kept_ids: set[str] = set()
        for item in entries or ():
            if not isinstance(item, dict):
                continue
            archive_entry = _coding_note_to_archive_entry(prog_id, item, session_id=sid)
            kept_ids.add(archive_entry["id"])
            vault_store.put_entry(archive_entry)
        for stale_id in existing_ids - kept_ids:
            vault_store.delete_entry(stale_id)
        _invalidate_archive_cache()


def add_coding_note(
    keyphrases_str: str,
    content: str,
    program_id: str | None = None,
    session_id: str | None = None,
) -> dict:
    prog_id = _resolve_program(program_id)
    sid = _safe_session_id(session_id)
    with _lock:
        vault_store.require_unlocked()
        keyphrases = [k.strip().lower() for k in str(keyphrases_str or "").split(",") if k.strip()]
        entry = {
            "id": str(uuid.uuid4()),
            "session_id": sid,
            "keyphrases": keyphrases,
            "content": str(content or "").strip()[:_CODING_NOTE_CAP],
            "timestamp": time.time(),
        }
        try:
            from sanctuary.skills.vectorized_databank.databank import get_embedding_model

            vec = get_embedding_model().encode(entry["content"])
            entry["vector"] = vec.tolist()
        except Exception:
            pass
        vault_store.put_entry(_coding_note_to_archive_entry(prog_id, entry, session_id=sid))
        _invalidate_archive_cache()
    compact_coding_whiteboard(prog_id, session_id=sid)
    return entry


def delete_coding_note(
    entry_id: str,
    program_id: str | None = None,
    session_id: str | None = None,
) -> bool:
    prog_id = _resolve_program(program_id)
    sid = _safe_session_id(session_id)
    with _lock:
        vault_store.require_unlocked()
        raw_id = str(entry_id or "").strip()
        archive_id = raw_id if raw_id.startswith("archive:coding_note:") else f"archive:coding_note:{raw_id}"
        existing = vault_store.get_entry(archive_id)
        if existing is None or not _entry_belongs_to_coding_session(existing, prog_id, sid):
            return False
        deleted = vault_store.delete_entry(archive_id)
        if deleted:
            _invalidate_archive_cache()
        return deleted


def delete_session_coding_notes(program_id: str, session_id: str) -> int:
    """Delete all coding notes localized to (program_id, session_id)."""
    prog_id = _resolve_program(program_id)
    sid = _safe_session_id(session_id)
    with _lock:
        headers = vault_store.list_entry_headers(domain="sanctuary", kind="coding_note")
        if not headers:
            return 0
        vault_store.require_unlocked()
        rows = vault_store.list_entries(domain="sanctuary", kind="coding_note")
        deleted = 0
        for row in rows:
            if _entry_belongs_to_coding_session(row, prog_id, sid):
                if vault_store.delete_entry(row["id"]):
                    deleted += 1
        if deleted:
            _invalidate_archive_cache()
        return deleted


def match_coding_notes(
    query: str,
    program_id: str | None = None,
    query_vector=None,
    *,
    limit: int = 3,
    fallback_recent: bool = False,
    session_id: str | None = None,
) -> list:
    """Return the bounded per-session whiteboard: 1 rolled-up summary + up to 2 recent notes."""
    pid = _resolve_program(program_id)
    entries = get_coding_notes(pid, session_id=session_id)
    if not entries:
        return []
    summary_entries = [e for e in entries if _is_whiteboard_summary(e, pid)]
    recent_entries = sorted(
        [e for e in entries if not _is_whiteboard_summary(e, pid)],
        key=lambda x: x.get("timestamp", 0),
        reverse=True,
    )[:_WHITEBOARD_RECENT_MAX]
    whiteboard = summary_entries[:1] + list(reversed(recent_entries))
    return whiteboard[:max(1, min(limit, 3))]

    msg_clean = str(query or "").strip().lower()
    if not msg_clean:
        if fallback_recent:
            return sorted(entries, key=lambda x: x.get("timestamp", 0), reverse=True)[:limit]
        return []

    matched = []
    tokens = [tok for tok in re.split(r"[^a-z0-9_./:-]+", msg_clean) if len(tok) >= 3]
    for entry in entries:
        kps = entry.get("keyphrases", [])
        content = entry.get("content", "")
        if not content:
            continue
        score = 0
        low_content = content.lower()
        for kp in kps:
            if len(kp) <= 3:
                if re.search(r"\b" + re.escape(kp) + r"\b", msg_clean):
                    score += 2
            elif kp in msg_clean:
                score += len(kp) + 2
        for tok in tokens:
            if any(tok in kp for kp in kps):
                score += 2
            elif tok in low_content:
                score += 1
        if score > 0:
            matched.append((score, entry))

    matched.sort(key=lambda x: (x[0], x[1].get("timestamp", 0)), reverse=True)
    if matched:
        return [item[1] for item in matched[:limit]]

    try:
        import numpy as np
        from sanctuary.skills.vectorized_databank.databank import get_embedding_model

        if query_vector is None:
            query_vector = get_embedding_model().encode(query)
        query_norm = np.linalg.norm(query_vector)
        if query_norm > 0:
            semantic_matched = []
            for entry in entries:
                stored_vec = entry.get("vector")
                if not stored_vec or not entry.get("content"):
                    continue
                content_vec = np.array(stored_vec)
                content_norm = np.linalg.norm(content_vec)
                if content_norm == 0:
                    continue
                similarity = float(np.dot(query_vector, content_vec) / (query_norm * content_norm))
                if similarity >= 0.28:
                    semantic_matched.append((similarity, entry))
            semantic_matched.sort(key=lambda x: x[0], reverse=True)
            if semantic_matched:
                return [item[1] for item in semantic_matched[:limit]]
    except Exception:
        pass

    if fallback_recent:
        return sorted(entries, key=lambda x: x.get("timestamp", 0), reverse=True)[:limit]
    return []
