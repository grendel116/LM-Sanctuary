"""Encrypted SQLite persistence for Archive entries, tombstones, and CRDT updates."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from collections.abc import Collection
from contextlib import closing
from pathlib import Path
from typing import Any

from shell.archive.schema import validate_entry
from shell.vault import social_vault
from shell.vault.social_vault import VaultLockedError, decrypt_data, encrypt_data

_UNSET = object()
_ARCHIVE_DB_INIT_LOCK = threading.Lock()
_INITIALIZED_ARCHIVE_DBS: set[tuple[Path, int]] = set()


def _database_path() -> Path:
    social_vault.DATA_DIR.mkdir(parents=True, exist_ok=True)
    return social_vault.DATA_DIR / "archive.sqlite3"


def _legacy_codex_database_path() -> Path:
    return social_vault.DATA_DIR / "codex.sqlite3"


def db_exists() -> bool:
    """Return True if archive.sqlite3 (or legacy codex.sqlite3) exists on disk."""
    return (social_vault.DATA_DIR / "archive.sqlite3").is_file() or _legacy_codex_database_path().is_file()


def require_unlocked() -> None:
    """Fail closed with VaultLockedError if the KeePassXC vault is locked."""
    social_vault.encrypt_data(b"")


def _rewrite_legacy_id(value: Any) -> Any:
    if isinstance(value, str) and value.startswith("codex:"):
        return "archive:" + value[len("codex:") :]
    return value


def _rewrite_legacy_value(obj: Any) -> Any:
    if isinstance(obj, str):
        out = obj
        if out.startswith("codex:"):
            out = "archive:" + out[len("codex:") :]
        if "[[codex:" in out:
            out = out.replace("[[codex:", "[[archive:")
        if "/api/codex/" in out:
            out = out.replace("/api/codex/", "/api/archive/")
        return out
    if isinstance(obj, list):
        return [_rewrite_legacy_value(item) for item in obj]
    if isinstance(obj, dict):
        rewritten: dict[str, Any] = {}
        for k, v in obj.items():
            if k == "domain" and v == "codex":
                rewritten[k] = "archive"
            else:
                rewritten[k] = _rewrite_legacy_value(v)
        return rewritten
    return obj


def _create_archive_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS archive_entries (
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
        """
        CREATE TABLE IF NOT EXISTS archive_deletions (
            id TEXT PRIMARY KEY,
            deleted_at INTEGER NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS archive_crdt_updates (
            doc_id TEXT NOT NULL,
            channel TEXT NOT NULL,
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            updated_at INTEGER NOT NULL,
            encrypted_blob BLOB NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_archive_crdt_doc_chan_seq
        ON archive_crdt_updates (doc_id, channel, seq)
        """
    )


def _migrate_legacy_codex_maps() -> None:
    legacy_maps = social_vault.DATA_DIR / "codex_maps"
    new_maps = social_vault.DATA_DIR / "archive_maps"
    if legacy_maps.is_dir() and not new_maps.exists():
        os.replace(legacy_maps, new_maps)


def _migrate_legacy_codex_db(db_path: Path) -> None:
    """Atomically migrate legacy codex.sqlite3 into archive.sqlite3 while preserving a backup."""
    legacy_path = _legacy_codex_database_path()
    if db_path.is_file() or not legacy_path.is_file():
        return

    tmp_path = db_path.with_name("archive.sqlite3.migrating")
    if tmp_path.exists():
        tmp_path.unlink()

    try:
        with closing(sqlite3.connect(legacy_path, timeout=10)) as src_conn:
            src_conn.row_factory = sqlite3.Row
            tables = {
                str(r[0])
                for r in src_conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            with closing(sqlite3.connect(tmp_path, timeout=10)) as dst_conn:
                dst_conn.row_factory = sqlite3.Row
                _create_archive_schema(dst_conn)
                with dst_conn:
                    if "codex_entries" in tables:
                        rows = src_conn.execute(
                            "SELECT id, kind, domain, parent_id, updated_at, encrypted_blob FROM codex_entries"
                        ).fetchall()
                        for row in rows:
                            raw_bytes = social_vault.decrypt_data(bytes(row["encrypted_blob"]))
                            raw_entry = json.loads(raw_bytes.decode("utf-8"))
                            migrated_raw = _rewrite_legacy_value(raw_entry)
                            if not migrated_raw.get("id"):
                                migrated_raw["id"] = _rewrite_legacy_id(str(row["id"]))
                            if migrated_raw.get("domain") == "codex":
                                migrated_raw["domain"] = "archive"
                            entry = validate_entry(migrated_raw)
                            blob = social_vault.encrypt_data(
                                json.dumps(entry, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                            )
                            dst_conn.execute(
                                """
                                INSERT INTO archive_entries (id, kind, domain, parent_id, updated_at, encrypted_blob)
                                VALUES (?, ?, ?, ?, ?, ?)
                                ON CONFLICT(id) DO UPDATE SET
                                    kind = excluded.kind,
                                    domain = excluded.domain,
                                    parent_id = excluded.parent_id,
                                    updated_at = excluded.updated_at,
                                    encrypted_blob = excluded.encrypted_blob
                                """,
                                (
                                    entry["id"],
                                    entry["kind"],
                                    entry["domain"],
                                    entry["parent_id"],
                                    int(entry["updated_at"]),
                                    blob,
                                ),
                            )
                    if "codex_deletions" in tables:
                        for row in src_conn.execute("SELECT id, deleted_at FROM codex_deletions").fetchall():
                            new_id = str(_rewrite_legacy_id(str(row["id"])))
                            dst_conn.execute(
                                """
                                INSERT INTO archive_deletions (id, deleted_at)
                                VALUES (?, ?)
                                ON CONFLICT(id) DO UPDATE SET deleted_at = excluded.deleted_at
                                """,
                                (new_id, int(row["deleted_at"])),
                            )
                    if "codex_crdt_updates" in tables:
                        for row in src_conn.execute(
                            "SELECT doc_id, channel, seq, updated_at, encrypted_blob FROM codex_crdt_updates ORDER BY seq ASC"
                        ).fetchall():
                            new_doc_id = str(_rewrite_legacy_id(str(row["doc_id"])))
                            dst_conn.execute(
                                """
                                INSERT INTO archive_crdt_updates (doc_id, channel, seq, updated_at, encrypted_blob)
                                VALUES (?, ?, ?, ?, ?)
                                """,
                                (
                                    new_doc_id,
                                    str(row["channel"]),
                                    int(row["seq"]),
                                    int(row["updated_at"]),
                                    bytes(row["encrypted_blob"]),
                                ),
                            )

        os.replace(tmp_path, db_path)
        bak_path = legacy_path.with_name("codex.sqlite3.migrated.bak")
        if bak_path.exists():
            bak_path = legacy_path.with_name(f"codex.sqlite3.migrated.{int(time.time())}.bak")
        os.replace(legacy_path, bak_path)
        _migrate_legacy_codex_maps()
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def _connect_readonly_if_exists() -> tuple[sqlite3.Connection, bool] | None:
    """Open archive.sqlite3 (or pre-migration codex.sqlite3) for metadata-only reads without unlocking."""
    db_path = social_vault.DATA_DIR / "archive.sqlite3"
    if db_path.is_file():
        conn = sqlite3.connect(db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn, False
    legacy_path = _legacy_codex_database_path()
    if legacy_path.is_file():
        conn = sqlite3.connect(legacy_path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn, True
    return None


def _connect() -> sqlite3.Connection:
    require_unlocked()
    db_path = _database_path()
    try:
        st = db_path.stat()
        if st.st_size > 0 and (db_path, st.st_ino) in _INITIALIZED_ARCHIVE_DBS:
            conn = sqlite3.connect(db_path, timeout=10)
            conn.row_factory = sqlite3.Row
            return conn
    except OSError:
        pass

    with _ARCHIVE_DB_INIT_LOCK:
        try:
            st = db_path.stat()
            if st.st_size > 0 and (db_path, st.st_ino) in _INITIALIZED_ARCHIVE_DBS:
                conn = sqlite3.connect(db_path, timeout=10)
                conn.row_factory = sqlite3.Row
                return conn
        except OSError:
            pass

        if not db_path.is_file() and _legacy_codex_database_path().is_file():
            _migrate_legacy_codex_db(db_path)
        else:
            _migrate_legacy_codex_maps()

        conn = sqlite3.connect(db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        _create_archive_schema(conn)
        if conn.in_transaction:
            conn.commit()
        row = conn.execute("PRAGMA freelist_count").fetchone()
        if row is not None and int(row[0]) > 500:
            try:
                conn.execute("VACUUM")
            except sqlite3.OperationalError:
                pass
        try:
            st = db_path.stat()
            if st.st_size > 0:
                _INITIALIZED_ARCHIVE_DBS.add((db_path, st.st_ino))
        except OSError:
            pass
        return conn


def _decrypt_entry_row(row: sqlite3.Row) -> dict[str, Any]:
    raw = social_vault.decrypt_data(bytes(row["encrypted_blob"]))
    return json.loads(raw.decode("utf-8"))


def put_entry(raw_entry: dict[str, Any]) -> dict[str, Any]:
    """Validate, encrypt, and upsert an ArchiveEntry."""
    entry = validate_entry(raw_entry)
    blob = social_vault.encrypt_data(json.dumps(entry, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    with closing(_connect()) as conn:
        with conn:
            conn.execute(
                """
                INSERT INTO archive_entries (id, kind, domain, parent_id, updated_at, encrypted_blob)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    kind = excluded.kind,
                    domain = excluded.domain,
                    parent_id = excluded.parent_id,
                    updated_at = excluded.updated_at,
                    encrypted_blob = excluded.encrypted_blob
                """,
                (
                    entry["id"],
                    entry["kind"],
                    entry["domain"],
                    entry["parent_id"],
                    int(entry["updated_at"]),
                    blob,
                ),
            )
            conn.execute("DELETE FROM archive_deletions WHERE id = ?", (entry["id"],))
    return entry


def get_entry(entry_id: str) -> dict[str, Any] | None:
    """Return a decrypted ArchiveEntry by id, or None if not found."""
    key = str(entry_id or "").strip()
    if not key:
        return None
    with closing(_connect()) as conn:
        row = conn.execute(
            "SELECT encrypted_blob FROM archive_entries WHERE id = ?",
            (key,),
        ).fetchone()
    if row is None:
        return None
    return _decrypt_entry_row(row)


def _build_entry_where(
    *,
    domain: str | None = None,
    kind: str | None = None,
    parent_id: Any = _UNSET,
    exclude_kinds: Collection[str] | None = None,
    legacy: bool = False,
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if domain:
        clean_domain = domain.strip()
        if legacy and clean_domain == "archive":
            clauses.append("domain IN (?, ?)")
            params.extend(["archive", "codex"])
        else:
            clauses.append("domain = ?")
            params.append(clean_domain)
    if kind:
        clauses.append("kind = ?")
        params.append(kind.strip())
    if exclude_kinds:
        excluded = [str(k).strip() for k in exclude_kinds if str(k).strip()]
        if excluded:
            placeholders = ",".join("?" for _ in excluded)
            clauses.append(f"kind NOT IN ({placeholders})")
            params.extend(excluded)
    if parent_id is not _UNSET:
        if parent_id is None or parent_id == "":
            clauses.append("parent_id IS NULL")
        else:
            clean_parent = str(parent_id).strip()
            if legacy and clean_parent.startswith("archive:"):
                legacy_parent = "codex:" + clean_parent[len("archive:") :]
                clauses.append("parent_id IN (?, ?)")
                params.extend([clean_parent, legacy_parent])
            else:
                clauses.append("parent_id = ?")
                params.append(clean_parent)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return where + " ORDER BY updated_at DESC, id ASC", params


def has_entry(entry_id: str) -> bool:
    """Return True if entry_id exists in archive_entries without decrypting or requiring unlock."""
    key = str(entry_id or "").strip()
    if not key:
        return False
    opened = _connect_readonly_if_exists()
    if opened is None:
        return False
    conn, is_legacy = opened
    table = "codex_entries" if is_legacy else "archive_entries"
    try:
        with closing(conn):
            if is_legacy and key.startswith("archive:"):
                legacy_key = "codex:" + key[len("archive:") :]
                row = conn.execute(
                    f"SELECT 1 FROM {table} WHERE id = ? OR id = ?",
                    (key, legacy_key),
                ).fetchone()
            else:
                row = conn.execute(f"SELECT 1 FROM {table} WHERE id = ?", (key,)).fetchone()
        return row is not None
    except sqlite3.OperationalError:
        return False


def list_entry_headers(
    *,
    domain: str | None = None,
    kind: str | None = None,
    parent_id: Any = _UNSET,
    exclude_kinds: Collection[str] | None = None,
) -> list[dict[str, Any]]:
    """List plaintext entry metadata columns without decrypting blobs or requiring unlock."""
    opened = _connect_readonly_if_exists()
    if opened is None:
        return []
    conn, is_legacy = opened
    table = "codex_entries" if is_legacy else "archive_entries"
    suffix, params = _build_entry_where(
        domain=domain,
        kind=kind,
        parent_id=parent_id,
        exclude_kinds=exclude_kinds,
        legacy=is_legacy,
    )
    sql = f"SELECT id, kind, domain, parent_id, updated_at FROM {table}" + suffix
    try:
        with closing(conn):
            rows = conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError:
        return []
    out: list[dict[str, Any]] = []
    for r in rows:
        raw_id = str(r["id"])
        raw_domain = str(r["domain"])
        raw_parent = r["parent_id"]
        if is_legacy:
            raw_id = str(_rewrite_legacy_id(raw_id))
            if raw_domain == "codex":
                raw_domain = "archive"
            raw_parent = _rewrite_legacy_id(raw_parent)
        out.append(
            {
                "id": raw_id,
                "kind": str(r["kind"]),
                "domain": raw_domain,
                "parent_id": raw_parent,
                "updated_at": int(r["updated_at"]),
            }
        )
    return out


def iter_raw_entry_blobs() -> list[tuple[str, bytes]]:
    """Return (id, encrypted_blob) pairs for all archive_entries in one read-only query."""
    opened = _connect_readonly_if_exists()
    if opened is None:
        return []
    conn, is_legacy = opened
    table = "codex_entries" if is_legacy else "archive_entries"
    try:
        with closing(conn):
            rows = conn.execute(
                f"SELECT id, encrypted_blob FROM {table} ORDER BY updated_at DESC, id ASC"
            ).fetchall()
    except sqlite3.OperationalError:
        return []
    return [
        (str(_rewrite_legacy_id(str(r["id"]))) if is_legacy else str(r["id"]), bytes(r["encrypted_blob"]))
        for r in rows
    ]


def raw_entry_blob(entry_id: str) -> bytes | None:
    """Return raw encrypted_blob bytes for entry_id without decrypting."""
    key = str(entry_id or "").strip()
    if not key:
        return None
    opened = _connect_readonly_if_exists()
    if opened is None:
        return None
    conn, is_legacy = opened
    table = "codex_entries" if is_legacy else "archive_entries"
    try:
        with closing(conn):
            if is_legacy and key.startswith("archive:"):
                legacy_key = "codex:" + key[len("archive:") :]
                row = conn.execute(
                    f"SELECT encrypted_blob FROM {table} WHERE id = ? OR id = ?",
                    (key, legacy_key),
                ).fetchone()
            else:
                row = conn.execute(
                    f"SELECT encrypted_blob FROM {table} WHERE id = ?",
                    (key,),
                ).fetchone()
    except sqlite3.OperationalError:
        return None
    return bytes(row["encrypted_blob"]) if row is not None else None


def replace_raw_entry_blob(entry_id: str, encrypted_blob: bytes) -> bool:
    """Replace ciphertext blob in place during key recovery."""
    key = str(entry_id or "").strip()
    if not key:
        return False
    require_unlocked()
    db_path = social_vault.DATA_DIR / "archive.sqlite3"
    if not db_path.is_file() and _legacy_codex_database_path().is_file():
        legacy_key = "codex:" + key[len("archive:") :] if key.startswith("archive:") else key
        with closing(sqlite3.connect(_legacy_codex_database_path(), timeout=10)) as conn:
            with conn:
                cur = conn.execute(
                    "UPDATE codex_entries SET encrypted_blob = ? WHERE id = ? OR id = ?",
                    (encrypted_blob, key, legacy_key),
                )
        return cur.rowcount > 0
    with closing(_connect()) as conn:
        with conn:
            cur = conn.execute(
                "UPDATE archive_entries SET encrypted_blob = ? WHERE id = ?",
                (encrypted_blob, key),
            )
    return cur.rowcount > 0


def list_entries(
    *,
    domain: str | None = None,
    kind: str | None = None,
    parent_id: Any = _UNSET,
    exclude_kinds: Collection[str] | None = None,
) -> list[dict[str, Any]]:
    """List decrypted ArchiveEntries filtered by optional domain, kind, parent_id, and exclude_kinds."""
    suffix, params = _build_entry_where(
        domain=domain,
        kind=kind,
        parent_id=parent_id,
        exclude_kinds=exclude_kinds,
    )
    sql = "SELECT encrypted_blob FROM archive_entries" + suffix

    with closing(_connect()) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_decrypt_entry_row(r) for r in rows]


def delete_entry(entry_id: str, deleted_at: int | None = None, *, record_tombstone: bool = True) -> bool:
    """Delete an ArchiveEntry and optionally record a deletion tombstone."""
    key = str(entry_id or "").strip()
    if not key:
        return False
    ts = int(deleted_at if deleted_at is not None else time.time() * 1000)
    with closing(_connect()) as conn:
        with conn:
            cur = conn.execute("DELETE FROM archive_entries WHERE id = ?", (key,))
            if record_tombstone:
                conn.execute(
                    """
                    INSERT INTO archive_deletions (id, deleted_at)
                    VALUES (?, ?)
                    ON CONFLICT(id) DO UPDATE SET deleted_at = excluded.deleted_at
                    """,
                    (key, ts),
                )
    return cur.rowcount > 0


def clear_deletion_tombstones_for_program(program_id: str) -> int:
    """Remove plaintext deletion tombstones for a recreated/on-disk program (safe while vault locked)."""
    pid = str(program_id or "").strip()
    if not pid:
        return 0
    total = 0
    for db_path, table, prefix in (
        (social_vault.DATA_DIR / "archive.sqlite3", "archive_deletions", "archive"),
        (_legacy_codex_database_path(), "codex_deletions", "codex"),
    ):
        if not db_path.is_file():
            continue
        try:
            with closing(sqlite3.connect(db_path, timeout=10)) as conn:
                with conn:
                    cur = conn.execute(
                        f"""
                        DELETE FROM {table}
                        WHERE id = ?
                           OR id = ?
                           OR id LIKE ?
                           OR id LIKE ?
                           OR id LIKE ?
                           OR id LIKE ?
                           OR id LIKE ?
                        """,
                        (
                            f"{prefix}:program_card:{pid}",
                            f"{prefix}:program:{pid}",
                            f"{prefix}:session:{pid}:%",
                            f"{prefix}:lorebook:{pid}:%",
                            f"{prefix}:lore_entry:{pid}:%",
                            f"{prefix}:quest:{pid}:%",
                            f"{prefix}:databank_doc:{pid}:%",
                        ),
                    )
                    total += int(cur.rowcount or 0)
        except sqlite3.OperationalError:
            pass
    return total


def is_deleted(entry_id: str) -> bool:
    """Return True if entry_id has a deletion tombstone."""
    key = str(entry_id or "").strip()
    if not key:
        return False
    with closing(_connect()) as conn:
        row = conn.execute("SELECT 1 FROM archive_deletions WHERE id = ?", (key,)).fetchone()
    return row is not None


def list_deletions() -> list[dict[str, Any]]:
    """Return all deletion tombstones."""
    with closing(_connect()) as conn:
        rows = conn.execute(
            "SELECT id, deleted_at FROM archive_deletions ORDER BY deleted_at DESC"
        ).fetchall()
    return [{"id": r["id"], "deleted_at": int(r["deleted_at"])} for r in rows]


def append_crdt_update(
    doc_id: str,
    channel: str,
    payload_bytes: bytes,
    updated_at: int | None = None,
) -> int:
    """Encrypt and append a CRDT update blob for (doc_id, channel), returning seq."""
    if not doc_id or not channel:
        raise ValueError("doc_id and channel are required")
    ts = int(updated_at if updated_at is not None else time.time() * 1000)
    encrypted = social_vault.encrypt_data(payload_bytes)
    with closing(_connect()) as conn:
        with conn:
            cur = conn.execute(
                """
                INSERT INTO archive_crdt_updates (doc_id, channel, updated_at, encrypted_blob)
                VALUES (?, ?, ?, ?)
                """,
                (doc_id, channel, ts, encrypted),
            )
            return int(cur.lastrowid)


def list_crdt_updates(
    doc_id: str,
    channel: str,
    since_seq: int = 0,
) -> list[dict[str, Any]]:
    """Return decrypted CRDT update records for (doc_id, channel) after since_seq."""
    with closing(_connect()) as conn:
        rows = conn.execute(
            """
            SELECT seq, updated_at, encrypted_blob
            FROM archive_crdt_updates
            WHERE doc_id = ? AND channel = ? AND seq > ?
            ORDER BY seq ASC
            """,
            (doc_id, channel, int(since_seq)),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        out.append({
            "seq": int(row["seq"]),
            "updated_at": int(row["updated_at"]),
            "data": social_vault.decrypt_data(bytes(row["encrypted_blob"])),
        })
    return out


__all__ = [
    "VaultLockedError",
    "append_crdt_update",
    "clear_deletion_tombstones_for_program",
    "db_exists",
    "delete_entry",
    "get_entry",
    "has_entry",
    "is_deleted",
    "iter_raw_entry_blobs",
    "list_crdt_updates",
    "list_deletions",
    "list_entries",
    "list_entry_headers",
    "put_entry",
    "raw_entry_blob",
    "replace_raw_entry_blob",
    "require_unlocked",
]
