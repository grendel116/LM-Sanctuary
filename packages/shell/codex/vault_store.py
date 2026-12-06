"""Encrypted SQLite persistence for Codex entries, tombstones, and CRDT updates."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from shell.codex.schema import validate_entry
from shell.vault import social_vault
from shell.vault.social_vault import VaultLockedError, decrypt_data, encrypt_data

_UNSET = object()


def _database_path() -> Path:
    social_vault.DATA_DIR.mkdir(parents=True, exist_ok=True)
    return social_vault.DATA_DIR / "codex.sqlite3"


def require_unlocked() -> None:
    """Fail closed with VaultLockedError if the KeePassXC vault is locked."""
    encrypt_data(b"")


def _connect() -> sqlite3.Connection:
    require_unlocked()
    conn = sqlite3.connect(_database_path(), timeout=10)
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
    return conn


def _decrypt_entry_row(row: sqlite3.Row) -> dict[str, Any]:
    raw = decrypt_data(bytes(row["encrypted_blob"]))
    return json.loads(raw.decode("utf-8"))


def put_entry(raw_entry: dict[str, Any]) -> dict[str, Any]:
    """Validate, encrypt, and upsert a CodexEntry."""
    entry = validate_entry(raw_entry)
    blob = encrypt_data(json.dumps(entry, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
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


def list_entries(
    *,
    domain: str | None = None,
    kind: str | None = None,
    parent_id: Any = _UNSET,
) -> list[dict[str, Any]]:
    """List decrypted CodexEntries filtered by optional domain, kind, and parent_id."""
    clauses: list[str] = []
    params: list[Any] = []
    if domain:
        clauses.append("domain = ?")
        params.append(domain.strip())
    if kind:
        clauses.append("kind = ?")
        params.append(kind.strip())
    if parent_id is not _UNSET:
        if parent_id is None or parent_id == "":
            clauses.append("parent_id IS NULL")
        else:
            clauses.append("parent_id = ?")
            params.append(str(parent_id).strip())

    sql = "SELECT encrypted_blob FROM codex_entries"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY updated_at DESC, id ASC"

    with closing(_connect()) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_decrypt_entry_row(r) for r in rows]


def delete_entry(entry_id: str, deleted_at: int | None = None) -> bool:
    """Delete a CodexEntry and record a deletion tombstone."""
    key = str(entry_id or "").strip()
    if not key:
        return False
    ts = int(deleted_at if deleted_at is not None else time.time() * 1000)
    with closing(_connect()) as conn:
        with conn:
            cur = conn.execute("DELETE FROM codex_entries WHERE id = ?", (key,))
            conn.execute(
                """
                INSERT INTO codex_deletions (id, deleted_at)
                VALUES (?, ?)
                ON CONFLICT(id) DO UPDATE SET deleted_at = excluded.deleted_at
                """,
                (key, ts),
            )
    return cur.rowcount > 0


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
    encrypted = encrypt_data(payload_bytes)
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
            "data": decrypt_data(bytes(row["encrypted_blob"])),
        })
    return out


__all__ = [
    "VaultLockedError",
    "append_crdt_update",
    "delete_entry",
    "get_entry",
    "is_deleted",
    "list_crdt_updates",
    "list_deletions",
    "list_entries",
    "put_entry",
    "require_unlocked",
]
