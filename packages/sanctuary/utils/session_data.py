"""Encrypted Universal Archive persistence helpers for Sanctuary sessions, journals, quests, and databanks."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from shell.archive import vault_store
from shell.vault import social_vault
from shell.vault.social_vault import VaultLockedError, decrypt_data, encrypt_data

_ENCRYPTED_PREFIX = b"LM_SANCTUARY_SESSION_V1\n"
_PROTECTED_PATTERNS = ("*/sessions/*.json", "*/journals.json", "*/quest_log.json", "*/databank.json")
_ORIG_DECRYPT_DATA = decrypt_data
_UNDECRYPTABLE_CACHE_LOCK = threading.Lock()
_undecryptable_cache: tuple[tuple[Any, ...], list[str]] | None = None


def _invalidate_undecryptable_cache() -> None:
    global _undecryptable_cache
    with _UNDECRYPTABLE_CACHE_LOCK:
        _undecryptable_cache = None


def _invalidate_archive_cache() -> None:
    routes_mod = sys.modules.get("shell.archive.routes")
    if routes_mod is not None:
        fn = getattr(routes_mod, "invalidate_archive_cache", None)
        if callable(fn):
            fn()


def _safe_id_part(raw: str, fallback: str = "item") -> str:
    cleaned = "".join("_" if ch.isspace() else ch for ch in str(raw or "").strip())
    return cleaned or fallback


def _classify_target(path: str | os.PathLike[str]) -> tuple[str, str, str]:
    """Map a legacy filesystem target path to (kind_bucket, program_id, item_id)."""
    p = Path(path)
    if p.parent.name == "sessions" and p.suffix == ".json":
        prog_id = _safe_id_part(p.parent.parent.name, "sebile")
        safe_sid = _safe_id_part(p.stem, "default")
        return "session", prog_id, safe_sid
    if p.name == "journals.json":
        return "journals", _safe_id_part(p.parent.name, "sebile"), ""
    if p.name == "quest_log.json":
        return "quests", _safe_id_part(p.parent.name, "sebile"), ""
    if p.name == "databank.json":
        return "databank", _safe_id_part(p.parent.name, "sebile"), ""
    slug = "".join(ch if (ch.isalnum() or ch in "-_.:") else "_" for ch in str(p))
    return "generic", "_legacy", _safe_id_part(slug, "data")


def _session_entry_id(prog_id: str, session_id: str) -> str:
    return f"archive:session:{_safe_id_part(prog_id, 'sebile')}:{_safe_id_part(session_id, 'default')}"


def _session_updated_ms(data: Any) -> int:
    if isinstance(data, dict):
        msgs = data.get("messages")
        if isinstance(msgs, list):
            best = 0
            for m in msgs:
                if isinstance(m, dict) and isinstance(m.get("timestamp"), (int, float)):
                    val = float(m["timestamp"])
                    ms = int(val if val >= 1e12 else val * 1000.0)
                    if ms > best:
                        best = ms
            if best > 0:
                return best
    return int(time.time() * 1000)


def read_legacy_file(path: str | os.PathLike[str]) -> Any:
    """Read and optionally decrypt a legacy on-disk JSON/Fernet Sanctuary file."""
    target = Path(path)
    raw = target.read_bytes()
    if raw.startswith(_ENCRYPTED_PREFIX):
        plaintext = decrypt_data(raw[len(_ENCRYPTED_PREFIX) :])
        return json.loads(plaintext.decode("utf-8"))
    return json.loads(raw.decode("utf-8"))


def _write_databank(prog_id: str, data: Any) -> None:
    vault_store.require_unlocked()
    docs = list(data.get("documents") or []) if isinstance(data, dict) else []
    chunks = list(data.get("chunks") or []) if isinstance(data, dict) else []

    chunks_by_doc: dict[str, list[dict[str, Any]]] = {}
    for ch in chunks:
        if isinstance(ch, dict):
            did = _safe_id_part(str(ch.get("doc_id") or ""), "")
            if did:
                chunks_by_doc.setdefault(did, []).append(dict(ch))

    prefix = f"archive:databank_doc:{prog_id}:"
    existing_ids = {
        h["id"]
        for h in vault_store.list_entry_headers(domain="sanctuary", kind="databank_doc")
        if h["id"].startswith(prefix)
    }

    vis = [f"program:{prog_id}", "gm_only"]
    kept_ids: set[str] = set()
    for doc in docs:
        if not isinstance(doc, dict):
            continue
        did = _safe_id_part(str(doc.get("id") or ""), "")
        if not did:
            continue
        eid = f"{prefix}{did}"
        kept_ids.add(eid)
        doc_chunks = chunks_by_doc.get(did, [])
        ordered_texts = [
            str(c.get("text") or "").strip()
            for c in sorted(doc_chunks, key=lambda item: int(item.get("chunk_index") or 0))
            if str(c.get("text") or "").strip()
        ]
        full_text = "\n\n".join(ordered_texts)
        doc_title = str(doc.get("name") or doc.get("title") or did)
        ts_val = doc.get("timestamp")
        updated_ms = int(float(ts_val) * 1000) if isinstance(ts_val, (int, float)) else int(time.time() * 1000)
        vault_store.put_entry({
            "id": eid,
            "kind": "databank_doc",
            "domain": "sanctuary",
            "parent_id": f"archive:program_card:{prog_id}",
            "sort_order": 0,
            "title": doc_title,
            "subtitle": str(doc.get("source_type") or ""),
            "hero_image": "",
            "tags": [prog_id],
            "keyphrases": [],
            "properties": {},
            "visibility": list(vis),
            "source_ref": {"adapter": "sanctuary_databank", "native_id": f"{prog_id}:{did}"},
            "payload": {
                "program_id": prog_id,
                "doc_id": did,
                "name": str(doc.get("name") or doc.get("title") or ""),
                "source_type": str(doc.get("source_type") or ""),
                "timestamp": ts_val if isinstance(ts_val, (int, float)) else 0,
                "chunk_count": len(doc_chunks),
                "content": full_text,
                "doc": dict(doc),
                "chunks": doc_chunks,
            },
            "blocks": [
                {
                    "id": "content",
                    "kind": "paragraph",
                    "text": full_text,
                    "locked": True,
                    "editable": False,
                    "mentions": [],
                    "visibility": list(vis),
                }
            ] if full_text else [],
            "updated_at": updated_ms,
        })

    for stale_id in existing_ids - kept_ids:
        vault_store.delete_entry(stale_id)
    _invalidate_archive_cache()


def _read_databank(prog_id: str) -> dict[str, list[dict[str, Any]]]:
    vault_store.require_unlocked()
    prefix = f"archive:databank_doc:{prog_id}:"
    documents: list[dict[str, Any]] = []
    chunks: list[dict[str, Any]] = []
    entries = [
        e
        for e in vault_store.list_entries(domain="sanctuary", kind="databank_doc")
        if e["id"].startswith(prefix)
    ]
    entries.sort(key=lambda item: (int(item.get("updated_at") or 0), item["id"]))
    for entry in entries:
        payload = entry.get("payload") or {}
        doc_obj = payload.get("doc")
        if isinstance(doc_obj, dict):
            documents.append(dict(doc_obj))
        else:
            documents.append({
                "id": payload.get("doc_id") or entry["id"][len(prefix) :],
                "name": payload.get("name") or entry.get("title") or "",
                "source_type": payload.get("source_type") or "",
                "timestamp": payload.get("timestamp") or 0,
            })
        for ch in payload.get("chunks") or ():
            if isinstance(ch, dict):
                chunks.append(dict(ch))
    return {"documents": documents, "chunks": chunks}


def write_session_data(path: str | os.PathLike[str], data: Any) -> None:
    """Persist Sanctuary session, journal, quest, or databank data as encrypted Archive entries."""
    bucket, prog_id, item_id = _classify_target(path)
    target = Path(path)

    if bucket == "session":
        mem = data.get("memory_state") if isinstance(data, dict) else None
        custom_title = str(mem.get("title") or "").strip() if isinstance(mem, dict) else ""
        vault_store.put_entry({
            "id": _session_entry_id(prog_id, item_id),
            "kind": "session",
            "domain": "sanctuary",
            "parent_id": f"archive:program_card:{prog_id}",
            "title": custom_title or item_id,
            "tags": [prog_id],
            "visibility": [f"program:{prog_id}", "gm_only"],
            "source_ref": {"adapter": "sanctuary_session", "native_id": f"{prog_id}:{item_id}"},
            "payload": {"program_id": prog_id, "session_id": item_id, "data": data},
            "blocks": [],
            "updated_at": _session_updated_ms(data),
        })
    elif bucket == "journals":
        if isinstance(data, list):
            from sanctuary.tools import journals

            journals.save_journal_entries(data, prog_id)
        else:
            vault_store.put_entry({
                "id": f"archive:journal:{prog_id}:__bundle__",
                "kind": "journal",
                "domain": "sanctuary",
                "parent_id": f"archive:program_card:{prog_id}",
                "title": f"{prog_id} journals",
                "tags": [prog_id],
                "visibility": [f"program:{prog_id}", "gm_only"],
                "source_ref": {"adapter": "sanctuary_journal_bundle", "native_id": prog_id},
                "payload": {"program_id": prog_id, "bundle": True, "data": data},
                "blocks": [],
            })
            _invalidate_archive_cache()
    elif bucket == "quests":
        if isinstance(data, list):
            from sanctuary.core import quest_manager

            quest_manager.save_quests(data, prog_id)
        else:
            vault_store.put_entry({
                "id": f"archive:quest:{prog_id}:__bundle__",
                "kind": "quest",
                "domain": "sanctuary",
                "parent_id": f"archive:program_card:{prog_id}",
                "title": f"{prog_id} quests",
                "tags": [prog_id],
                "visibility": [f"program:{prog_id}", "gm_only"],
                "source_ref": {"adapter": "sanctuary_quest_bundle", "native_id": prog_id},
                "payload": {"program_id": prog_id, "bundle": True, "data": data},
                "blocks": [],
            })
            _invalidate_archive_cache()
    elif bucket == "databank":
        _write_databank(prog_id, data)
    else:
        vault_store.put_entry({
            "id": _session_entry_id(prog_id, item_id),
            "kind": "session",
            "domain": "sanctuary",
            "title": item_id,
            "visibility": ["private"],
            "payload": {"program_id": prog_id, "session_id": item_id, "data": data},
            "blocks": [],
        })

    if target.is_file():
        target.unlink(missing_ok=True)
    _invalidate_undecryptable_cache()


def read_session_data(path: str | os.PathLike[str]) -> Any:
    """Read Sanctuary data from Archive vault_store, one-way migrating any legacy disk file."""
    target = Path(path)
    if target.is_file():
        try:
            data = read_legacy_file(target)
        except InvalidToken as exc:
            raise VaultLockedError(
                "Encrypted session data could not be decrypted with the active vault key."
            ) from exc
        write_session_data(target, data)
        return data

    bucket, prog_id, item_id = _classify_target(path)
    if bucket == "session":
        entry = vault_store.get_entry(_session_entry_id(prog_id, item_id))
        if entry is None:
            raise FileNotFoundError(str(target))
        return (entry.get("payload") or {}).get("data")
    if bucket == "journals":
        bundle = vault_store.get_entry(f"archive:journal:{prog_id}:__bundle__")
        if bundle is not None and (bundle.get("payload") or {}).get("bundle"):
            return (bundle.get("payload") or {}).get("data")
        from sanctuary.tools import journals

        return journals.get_journal_entries(prog_id)
    if bucket == "quests":
        from sanctuary.core import quest_manager

        return quest_manager.load_quests(prog_id)
    if bucket == "databank":
        return _read_databank(prog_id)

    entry = vault_store.get_entry(_session_entry_id(prog_id, item_id))
    if entry is None:
        raise FileNotFoundError(str(target))
    return (entry.get("payload") or {}).get("data")


def has_session_data(path: str | os.PathLike[str]) -> bool:
    """Check whether data exists on disk or in Archive vault_store without decrypting or requiring unlock."""
    target = Path(path)
    if target.is_file():
        return True
    bucket, prog_id, item_id = _classify_target(path)
    if bucket == "session" or bucket == "generic":
        return vault_store.has_entry(_session_entry_id(prog_id, item_id))
    if bucket == "journals":
        if vault_store.has_entry(f"archive:journal:{prog_id}:__bundle__"):
            return True
        parent = f"archive:program_card:{prog_id}"
        return any(
            h.get("parent_id") == parent
            for h in vault_store.list_entry_headers(domain="sanctuary", kind="journal")
        )
    if bucket == "quests":
        prefix = f"archive:quest:{prog_id}:"
        return any(
            h["id"].startswith(prefix)
            for h in vault_store.list_entry_headers(domain="sanctuary", kind="quest")
        )
    if bucket == "databank":
        prefix = f"archive:databank_doc:{prog_id}:"
        return any(
            h["id"].startswith(prefix)
            for h in vault_store.list_entry_headers(domain="sanctuary", kind="databank_doc")
        )
    return False


def session_updated_at(path: str | os.PathLike[str]) -> float:
    """Return session modification timestamp in epoch seconds from file or Archive metadata."""
    target = Path(path)
    if target.is_file():
        try:
            return target.stat().st_mtime
        except OSError:
            return 0.0
    bucket, prog_id, item_id = _classify_target(path)
    if bucket == "session":
        eid = _session_entry_id(prog_id, item_id)
        for h in vault_store.list_entry_headers(domain="sanctuary", kind="session"):
            if h["id"] == eid:
                return float(h.get("updated_at") or 0) / 1000.0
    return 0.0


def delete_session_data(path: str | os.PathLike[str]) -> bool:
    """Delete a legacy disk file and/or corresponding Archive session entry."""
    target = Path(path)
    removed = False
    if target.is_file():
        try:
            target.unlink()
            removed = True
        except OSError:
            pass
    bucket, prog_id, item_id = _classify_target(path)
    if bucket == "session":
        from sanctuary.tools.journals import delete_session_coding_notes

        if delete_session_coding_notes(prog_id, item_id) > 0:
            removed = True
    if bucket in ("session", "generic"):
        eid = _session_entry_id(prog_id, item_id)
        if vault_store.has_entry(eid):
            if vault_store.delete_entry(eid):
                removed = True
    return removed


def list_program_sessions(program_id: str, programs_dir: str | os.PathLike[str] | None = None) -> list[str]:
    """List session IDs for a Program from Archive vault_store headers and any unmigrated files."""
    pid = _safe_id_part(program_id, "sebile")
    prefix = f"archive:session:{pid}:"
    found: list[str] = []
    seen: set[str] = set()

    for h in vault_store.list_entry_headers(domain="sanctuary", kind="session"):
        eid = h["id"]
        if eid.startswith(prefix):
            sid = eid[len(prefix) :]
            if sid and sid not in seen:
                seen.add(sid)
                found.append(sid)

    if programs_dir:
        sessions_dir = Path(programs_dir) / pid / "sessions"
        if sessions_dir.is_dir():
            for fname in sorted(sessions_dir.iterdir()):
                if fname.is_file() and fname.suffix == ".json":
                    sid = fname.stem
                    if sid and sid not in seen:
                        seen.add(sid)
                        found.append(sid)
    return found


def list_programs_with_sessions(programs_dir: str | os.PathLike[str] | None = None) -> list[str]:
    """List program IDs that have sessions in Archive vault_store or folders in programs_dir."""
    found: list[str] = []
    seen: set[str] = set()
    prefix = "archive:session:"
    for h in vault_store.list_entry_headers(domain="sanctuary", kind="session"):
        eid = h["id"]
        if eid.startswith(prefix):
            rest = eid[len(prefix) :]
            if ":" in rest:
                pid = rest.split(":", 1)[0]
                if pid and pid != "_legacy" and pid not in seen:
                    seen.add(pid)
                    found.append(pid)

    if programs_dir:
        root = Path(programs_dir)
        if root.is_dir():
            for entry in sorted(root.iterdir()):
                if entry.is_dir() and entry.name not in seen:
                    seen.add(entry.name)
                    found.append(entry.name)
    return found


def delete_program_archive_data(program_id: str) -> int:
    """Delete all Archive vault_store records belonging to program_id."""
    pid = _safe_id_part(program_id, "")
    if not pid:
        return 0
    parent_card = f"archive:program_card:{pid}"
    session_parent_prefix = f"archive:session:{pid}:"
    matching_ids = [
        h["id"]
        for h in vault_store.list_entry_headers()
        if (
            h.get("parent_id") == parent_card
            or str(h.get("parent_id") or "").startswith(session_parent_prefix)
            or h["id"] in (parent_card, f"archive:program:{pid}")
            or h["id"].startswith(f"archive:session:{pid}:")
            or h["id"].startswith(f"archive:quest:{pid}:")
            or h["id"].startswith(f"archive:databank_doc:{pid}:")
            or h["id"].startswith(f"archive:lorebook:{pid}:")
        )
    ]
    if not matching_ids:
        _invalidate_archive_cache()
        return 0
    vault_store.require_unlocked()
    from shell.archive.graph import archive_graph
    deleted = 0
    for eid in matching_ids:
        if vault_store.delete_entry(eid):
            archive_graph.remove_entry(eid)
            deleted += 1
    _invalidate_archive_cache()
    return deleted


def _decrypt_any_active(ciphertext: bytes) -> bytes:
    """Try module-level decrypt_data and fall back to social_vault.decrypt_data if patched independently."""
    try:
        return decrypt_data(ciphertext)
    except InvalidToken:
        if social_vault.decrypt_data is not decrypt_data:
            return social_vault.decrypt_data(ciphertext)
        raise


def _active_probe_key() -> tuple[str, int] | None:
    cached_key = getattr(social_vault, "_kxc_cached_key", None)
    cached_fernet = getattr(social_vault, "_kxc_cached_fernet", None)
    if cached_key is not None and cached_fernet is not None:
        return (str(cached_key[0]), id(cached_fernet[1]))
    return None


def find_undecryptable_files(programs_dir: str | os.PathLike[str]) -> list[str]:
    """Identify legacy encrypted files and Archive entries written under an older .kdbx vault key."""
    global _undecryptable_cache
    if (
        not social_vault.is_keepassxc_vault_enabled()
        and decrypt_data is _ORIG_DECRYPT_DATA
        and getattr(social_vault.decrypt_data, "__module__", "") == "shell.vault.social_vault"
    ):
        return []
    root = Path(programs_dir)
    disk_targets: list[tuple[str, Path, int, int]] = []
    if root.is_dir():
        for pattern in _PROTECTED_PATTERNS:
            for path in sorted(root.glob(pattern)):
                try:
                    pst = path.stat()
                    disk_targets.append((path.relative_to(root).as_posix(), path, pst.st_mtime_ns, pst.st_size))
                except OSError:
                    continue

    archive_db = social_vault.DATA_DIR / "archive.sqlite3"
    try:
        db_st = archive_db.stat()
        archive_sig: tuple[int, int] | None = (db_st.st_mtime_ns, db_st.st_size)
    except OSError:
        archive_sig = None

    can_cache = (
        decrypt_data is _ORIG_DECRYPT_DATA
        and getattr(social_vault.decrypt_data, "__module__", "") == "shell.vault.social_vault"
        and getattr(social_vault.decrypt_data, "__name__", "") == "decrypt_data"
    )
    probe_key = _active_probe_key() if can_cache else None
    disk_sig = tuple((rel, mtime_ns, size) for rel, _p, mtime_ns, size in disk_targets)
    if can_cache and probe_key is not None:
        cache_key = (
            str(root),
            str(social_vault.DATA_DIR),
            archive_sig,
            disk_sig,
            id(decrypt_data),
            id(social_vault.decrypt_data),
            probe_key,
        )
        with _UNDECRYPTABLE_CACHE_LOCK:
            if _undecryptable_cache is not None and _undecryptable_cache[0] == cache_key:
                return list(_undecryptable_cache[1])

    stale: list[str] = []
    for rel, path, _mtime, _size in disk_targets:
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        if not raw.startswith(_ENCRYPTED_PREFIX):
            continue
        try:
            _decrypt_any_active(raw[len(_ENCRYPTED_PREFIX) :])
        except InvalidToken:
            stale.append(rel)
        except VaultLockedError:
            return []

    for eid, blob in vault_store.iter_raw_entry_blobs():
        try:
            _decrypt_any_active(blob)
        except InvalidToken:
            stale.append(f"archive/{eid}")
        except VaultLockedError:
            return []

    if can_cache:
        probe_after = _active_probe_key()
        if probe_after is not None:
            cache_key = (
                str(root),
                str(social_vault.DATA_DIR),
                archive_sig,
                disk_sig,
                id(decrypt_data),
                id(social_vault.decrypt_data),
                probe_after,
            )
            with _UNDECRYPTABLE_CACHE_LOCK:
                _undecryptable_cache = (cache_key, list(stale))
    return stale


def reencrypt_with_donor_keys(programs_dir: str | os.PathLike[str], donor_keys: list[bytes]) -> int:
    """Recover stale-key files and Archive entries using previous .kdbx donor Fernet keys."""
    if not donor_keys:
        return 0
    root = Path(programs_dir)
    reencrypted = 0

    if root.is_dir():
        targets: list[Path] = []
        for pattern in _PROTECTED_PATTERNS:
            targets.extend(root.glob(pattern))
        for path in targets:
            try:
                raw = path.read_bytes()
            except OSError:
                continue
            if not raw.startswith(_ENCRYPTED_PREFIX):
                continue
            ciphertext = raw[len(_ENCRYPTED_PREFIX) :]
            try:
                _decrypt_any_active(ciphertext)
                continue
            except (InvalidToken, VaultLockedError):
                pass
            for dk in donor_keys:
                try:
                    plaintext = Fernet(dk).decrypt(ciphertext)
                    parsed = json.loads(plaintext.decode("utf-8"))
                except Exception:
                    continue
                write_session_data(path, parsed)
                reencrypted += 1
                break

    for eid, blob in vault_store.iter_raw_entry_blobs():
        try:
            _decrypt_any_active(blob)
            continue
        except (InvalidToken, VaultLockedError):
            pass
        for dk in donor_keys:
            try:
                plaintext = Fernet(dk).decrypt(blob)
                json.loads(plaintext.decode("utf-8"))
            except Exception:
                continue
            vault_store.replace_raw_entry_blob(eid, encrypt_data(plaintext))
            reencrypted += 1
            break

    _invalidate_undecryptable_cache()
    return reencrypted


def migrate_session_files(programs_dir: str | os.PathLike[str]) -> tuple[int, list[str]]:
    """One-way migrate legacy Sanctuary data files and standalone lorebooks into Archive vault_store."""
    root = Path(programs_dir)
    if not root.is_dir():
        return 0, []

    migrated = 0
    failures: list[str] = []
    targets: list[Path] = []
    for pattern in _PROTECTED_PATTERNS:
        targets.extend(sorted(root.glob(pattern)))
    lore_targets = sorted(root.glob("*/lorebooks/*.json"))

    if not targets and not lore_targets:
        return 0, []

    try:
        vault_store.require_unlocked()
    except VaultLockedError:
        return 0, []

    for path in targets:
        try:
            data = read_legacy_file(path)
            write_session_data(path, data)
            migrated += 1
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, InvalidToken, VaultLockedError) as exc:
            failures.append(f"{path}: {exc}")

    if lore_targets:
        from sanctuary.tools import lorebook

        for lpath in lore_targets:
            try:
                book_data = json.loads(lpath.read_text(encoding="utf-8"))
                prog_id = lpath.parent.parent.name
                lorebook.import_lorebook(prog_id, book_data, lpath.name, str(root))
                migrated += 1
            except (OSError, UnicodeDecodeError, json.JSONDecodeError, VaultLockedError) as exc:
                failures.append(f"{lpath}: {exc}")

    return migrated, failures
