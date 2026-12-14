"""Encrypted SQLite persistence for Codex entries, tombstones, and CRDT updates."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Collection
from contextlib import closing
from pathlib import Path
from typing import Any

from shell.codex.schema import validate_entry
from shell.vault import social_vault
from shell.vault.social_vault import VaultLockedError, decrypt_data, encrypt_data

_UNSET = object()
_CODEX_DB_INIT_LOCK = threading.Lock()
_INITIALIZED_CODEX_DBS: set[tuple[Path, int]] = set()


def _database_path() -> Path:
    social_vault.DATA_DIR.mkdir(parents=True, exist_ok=True)
    return social_vault.DATA_DIR / "codex.sqlite3"


def require_unlocked() -> None:
    """Fail closed with VaultLockedError if the KeePassXC vault is locked."""
    social_vault.encrypt_data(b"")


def _connect_readonly_if_exists() -> sqlite3.Connection | None:
    """Open codex.sqlite3 for metadata-only reads without creating files or requiring unlock."""
    db_path = social_vault.DATA_DIR / "codex.sqlite3"
    if not db_path.is_file():
        return None
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def _connect() -> sqlite3.Connection:
    require_unlocked()
    db_path = _database_path()
    try:
        st = db_path.stat()
        if st.st_size > 0 and (db_path, st.st_ino) in _INITIALIZED_CODEX_DBS:
            conn = sqlite3.connect(db_path, timeout=10)
            conn.row_factory = sqlite3.Row
            return conn
    except OSError:
        pass

    with _CODEX_DB_INIT_LOCK:
        try:
            st = db_path.stat()
            if st.st_size > 0 and (db_path, st.st_ino) in _INITIALIZED_CODEX_DBS:
                conn = sqlite3.connect(db_path, timeout=10)
                conn.row_factory = sqlite3.Row
                return conn
        except OSError:
            pass

        conn = sqlite3.connect(db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS codex_entries (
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
            CREATE TABLE IF NOT EXISTS codex_deletions (
                id TEXT PRIMARY KEY,
                deleted_at INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS codex_crdt_updates (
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
            CREATE INDEX IF NOT EXISTS idx_codex_crdt_doc_chan_seq
            ON codex_crdt_updates (doc_id, channel, seq)
            """
        )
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
                _INITIALIZED_CODEX_DBS.add((db_path, st.st_ino))
        except OSError:
            pass
        return conn


def _decrypt_entry_row(row: sqlite3.Row) -> dict[str, Any]:
    raw = social_vault.decrypt_data(bytes(row["encrypted_blob"]))
    return json.loads(raw.decode("utf-8"))


def put_entry(raw_entry: dict[str, Any]) -> dict[str, Any]:
    """Validate, encrypt, and upsert a CodexEntry."""
    entry = validate_entry(raw_entry)
    blob = social_vault.encrypt_data(json.dumps(entry, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    with closing(_connect()) as conn:
        with conn:
            conn.execute(
                """
                INSERT INTO codex_entries (id, kind, domain, parent_id, updated_at, encrypted_blob)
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
            conn.execute("DELETE FROM codex_deletions WHERE id = ?", (entry["id"],))
    return entry


def get_entry(entry_id: str) -> dict[str, Any] | None:
    """Return a decrypted CodexEntry by id, or None if not found."""
    key = str(entry_id or "").strip()
    if not key:
        return None
    with closing(_connect()) as conn:
        row = conn.execute(
            "SELECT encrypted_blob FROM codex_entries WHERE id = ?",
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
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if domain:
        clauses.append("domain = ?")
        params.append(domain.strip())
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
            clauses.append("parent_id = ?")
            params.append(str(parent_id).strip())
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return where + " ORDER BY updated_at DESC, id ASC", params


def has_entry(entry_id: str) -> bool:
    """Return True if entry_id exists in codex_entries without decrypting or requiring unlock."""
    key = str(entry_id or "").strip()
    if not key:
        return False
    conn = _connect_readonly_if_exists()
    if conn is None:
        return False
    try:
        with closing(conn):
            row = conn.execute("SELECT 1 FROM codex_entries WHERE id = ?", (key,)).fetchone()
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
    conn = _connect_readonly_if_exists()
    if conn is None:
        return []
    suffix, params = _build_entry_where(
        domain=domain,
        kind=kind,
        parent_id=parent_id,
        exclude_kinds=exclude_kinds,
    )
    sql = "SELECT id, kind, domain, parent_id, updated_at FROM codex_entries" + suffix
    try:
        with closing(conn):
            rows = conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError:
        return []
    return [
        {
            "id": str(r["id"]),
            "kind": str(r["kind"]),
            "domain": str(r["domain"]),
            "parent_id": r["parent_id"],
            "updated_at": int(r["updated_at"]),
        }
        for r in rows
    ]


def iter_raw_entry_blobs() -> list[tuple[str, bytes]]:
    """Return (id, encrypted_blob) pairs for all codex_entries in one read-only query."""
    conn = _connect_readonly_if_exists()
    if conn is None:
        return []
    try:
        with closing(conn):
            rows = conn.execute(
                "SELECT id, encrypted_blob FROM codex_entries ORDER BY updated_at DESC, id ASC"
            ).fetchall()
    except sqlite3.OperationalError:
        return []
    return [(str(r["id"]), bytes(r["encrypted_blob"])) for r in rows]


def raw_entry_blob(entry_id: str) -> bytes | None:
    """Return raw encrypted_blob bytes for entry_id without decrypting."""
    key = str(entry_id or "").strip()
    if not key:
        return None
    conn = _connect_readonly_if_exists()
    if conn is None:
        return None
    try:
        with closing(conn):
            row = conn.execute(
                "SELECT encrypted_blob FROM codex_entries WHERE id = ?",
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
    with closing(_connect()) as conn:
        with conn:
            cur = conn.execute(
                "UPDATE codex_entries SET encrypted_blob = ? WHERE id = ?",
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
    """List decrypted CodexEntries filtered by optional domain, kind, parent_id, and exclude_kinds."""
    suffix, params = _build_entry_where(
        domain=domain,
        kind=kind,
        parent_id=parent_id,
        exclude_kinds=exclude_kinds,
    )
    sql = "SELECT encrypted_blob FROM codex_entries" + suffix

    with closing(_connect()) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_decrypt_entry_row(r) for r in rows]


def delete_entry(entry_id: str, deleted_at: int | None = None, *, record_tombstone: bool = True) -> bool:
    """Delete a CodexEntry and optionally record a deletion tombstone."""
    key = str(entry_id or "").strip()
    if not key:
        return False
    ts = int(deleted_at if deleted_at is not None else time.time() * 1000)
    with closing(_connect()) as conn:
        with conn:
            cur = conn.execute("DELETE FROM codex_entries WHERE id = ?", (key,))
            if record_tombstone:
                conn.execute(
                    """
                    INSERT INTO codex_deletions (id, deleted_at)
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
    db_path = social_vault.DATA_DIR / "codex.sqlite3"
    if not db_path.is_file():
        return 0
    try:
        with closing(sqlite3.connect(db_path, timeout=10)) as conn:
            with conn:
                cur = conn.execute(
                    """
                    DELETE FROM codex_deletions
                    WHERE id = ?
                       OR id = ?
                       OR id LIKE ?
                       OR id LIKE ?
                       OR id LIKE ?
                       OR id LIKE ?
                       OR id LIKE ?
                    """,
                    (
                        f"codex:program_card:{pid}",
                        f"codex:program:{pid}",
                        f"codex:session:{pid}:%",
                        f"codex:lorebook:{pid}:%",
                        f"codex:lore_entry:{pid}:%",
                        f"codex:quest:{pid}:%",
                        f"codex:databank_doc:{pid}:%",
                    ),
                )
                return int(cur.rowcount or 0)
    except sqlite3.OperationalError:
        return 0


def is_deleted(entry_id: str) -> bool:
    """Return True if entry_id has a deletion tombstone."""
    key = str(entry_id or "").strip()
    if not key:
        return False
    with closing(_connect()) as conn:
        row = conn.execute("SELECT 1 FROM codex_deletions WHERE id = ?", (key,)).fetchone()
    return row is not None


def list_deletions() -> list[dict[str, Any]]:
    """Return all deletion tombstones."""
    with closing(_connect()) as conn:
        rows = conn.execute(
            "SELECT id, deleted_at FROM codex_deletions ORDER BY deleted_at DESC"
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
                INSERT INTO codex_crdt_updates (doc_id, channel, updated_at, encrypted_blob)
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
            FROM codex_crdt_updates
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
