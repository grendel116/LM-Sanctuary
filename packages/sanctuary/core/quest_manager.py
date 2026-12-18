"""Quest log storage for the active program backed by Universal Archive (`vault_store`).

All reads and writes go through this module and persist encrypted `kind="quest"`
ArchiveEntry records in `shell.archive.vault_store`. A process-wide RLock serializes
read-modify-write cycles so parallel tool calls never interleave, and every due
time is stored as a timezone-aware local ISO 8601 string.
"""
from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import sys
import threading
import uuid

from cryptography.fernet import InvalidToken

from sanctuary.utils.session_data import read_legacy_file
from sanctuary.variables.settings import PROGRAMS_DIR
from shell.archive import vault_store
from shell.vault.social_vault import VaultLockedError

_lock = threading.RLock()


def _invalidate_archive_cache() -> None:
    routes_mod = sys.modules.get("shell.archive.routes")
    if routes_mod is not None:
        fn = getattr(routes_mod, "invalidate_archive_cache", None)
        if callable(fn):
            fn()


def _resolve_program(program: str | None = None) -> str:
    if program:
        return "".join("_" if ch.isspace() else ch for ch in str(program).strip()) or "sebile"
    from sebile.runner import get_active_program

    prog = get_active_program()
    return "".join("_" if ch.isspace() else ch for ch in str(prog or "sebile").strip()) or "sebile"


def _quest_log_path(program: str | None = None) -> str:
    return os.path.join(PROGRAMS_DIR, _resolve_program(program), "quest_log.json")


def _safe_quest_id(raw_id: object) -> str:
    cleaned = "".join("_" if ch.isspace() else ch for ch in str(raw_id or "").strip())
    return cleaned or f"quest_{uuid.uuid4().hex[:8]}"


def _quest_to_archive_entry(prog_id: str, quest: dict, sort_order: int = 0) -> dict:
    qid = _safe_quest_id(quest.get("id"))
    objectives = [str(o) for o in (quest.get("objectives") or [])]
    obj_text = "\n".join(f"- {o}" for o in objectives)
    vis = [f"program:{prog_id}", "gm_only"]
    payload = dict(quest)
    payload["id"] = qid
    payload["program_id"] = prog_id
    return {
        "id": f"archive:quest:{prog_id}:{qid}",
        "kind": "quest",
        "domain": "sanctuary",
        "parent_id": f"archive:program_card:{prog_id}",
        "sort_order": sort_order,
        "title": str(quest.get("title") or qid),
        "subtitle": str(quest.get("location") or ""),
        "hero_image": "",
        "tags": [prog_id],
        "keyphrases": [],
        "properties": {},
        "visibility": vis,
        "source_ref": {"adapter": "sanctuary_quest", "native_id": f"{prog_id}:{qid}"},
        "payload": payload,
        "blocks": (
            [{"id": "obj", "kind": "paragraph", "text": obj_text, "locked": True, "mentions": [], "visibility": []}]
            if obj_text
            else []
        ),
    }


def _archive_entry_to_quest(entry: dict) -> dict:
    payload = dict(entry.get("payload") or {})
    prog_id = str(payload.pop("program_id", "") or "").strip()
    eid = str(entry.get("id") or "")
    prefix = f"archive:quest:{prog_id}:" if prog_id else ""
    fallback_id = eid[len(prefix) :] if (prefix and eid.startswith(prefix)) else eid.rsplit(":", 1)[-1]
    if not payload.get("id"):
        payload["id"] = fallback_id
    if entry.get("title"):
        payload["title"] = str(entry["title"])
    blocks = entry.get("blocks") or []
    obj_blk = next((b for b in blocks if isinstance(b, dict) and b.get("id") == "obj"), None)
    if obj_blk is not None:
        payload["objectives"] = [
            line[2:].strip() if line.startswith("- ") else line.strip()
            for line in str(obj_blk.get("text") or "").splitlines()
            if line.strip()
        ]
    return payload


def _migrate_legacy_quests_if_needed(prog_id: str) -> None:
    legacy_path = os.path.join(PROGRAMS_DIR, prog_id, "quest_log.json")
    if not os.path.isfile(legacy_path):
        return
    try:
        legacy = read_legacy_file(legacy_path)
    except InvalidToken as exc:
        raise VaultLockedError(
            "Encrypted quest log could not be decrypted with the active vault key."
        ) from exc
    vault_store.require_unlocked()
    if isinstance(legacy, list):
        for idx, q in enumerate(legacy):
            if isinstance(q, dict):
                vault_store.put_entry(_quest_to_archive_entry(prog_id, q, sort_order=idx))
    os.remove(legacy_path)
    _invalidate_archive_cache()


def save_quests(quests: list[dict], program: str | None = None) -> None:
    prog_id = _resolve_program(program)
    with _lock:
        vault_store.require_unlocked()
        legacy_path = os.path.join(PROGRAMS_DIR, prog_id, "quest_log.json")
        if os.path.isfile(legacy_path):
            try:
                os.remove(legacy_path)
            except OSError:
                pass

        prefix = f"archive:quest:{prog_id}:"
        existing_ids = {
            h["id"]
            for h in vault_store.list_entry_headers(domain="sanctuary", kind="quest")
            if h["id"].startswith(prefix)
        }
        kept_ids: set[str] = set()
        for idx, q in enumerate(quests or ()):
            if not isinstance(q, dict):
                continue
            entry = _quest_to_archive_entry(prog_id, q, sort_order=idx)
            kept_ids.add(entry["id"])
            vault_store.put_entry(entry)
        for stale_id in existing_ids - kept_ids:
            vault_store.delete_entry(stale_id)
        _invalidate_archive_cache()


def _read(path: str) -> list[dict]:
    prog_id = _resolve_program(Path(path).parent.name if path else None)
    return load_quests(prog_id)


def _write(path: str, quests: list[dict]):
    prog_id = _resolve_program(Path(path).parent.name if path else None)
    save_quests(quests, program=prog_id)


def parse_due(value: str) -> datetime:
    """Parses an ISO 8601 date or datetime into an aware local datetime.

    Values without an offset are interpreted as the host's local time.
    Raises ValueError for anything that is not ISO 8601.
    """
    dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    return dt.astimezone()


def load_quests(program: str | None = None) -> list[dict]:
    prog_id = _resolve_program(program)
    with _lock:
        _migrate_legacy_quests_if_needed(prog_id)
        vault_store.require_unlocked()
        prefix = f"archive:quest:{prog_id}:"
        entries = [
            e
            for e in vault_store.list_entries(domain="sanctuary", kind="quest")
            if e["id"].startswith(prefix) and not (e.get("payload") or {}).get("bundle")
        ]
        entries.sort(key=lambda item: (item.get("sort_order", 0), item["id"]))
        return [_archive_entry_to_quest(e) for e in entries]


def add_quest(
    title: str,
    objectives: list[str],
    due: datetime,
    location: str,
    reminder_minutes: int,
    recurrence: str = "",
    auto_prompt: str = "",
    program: str | None = None,
) -> dict | None:
    """Appends a quest. Returns the new quest, or None when an open quest already has this title."""
    prog_id = _resolve_program(program)
    with _lock:
        quests = load_quests(prog_id)
        if any(q.get("title") == title for q in quests):
            return None
        now = datetime.now().astimezone()
        quest = {
            "id": f"quest_{int(now.timestamp())}_{uuid.uuid4().hex[:6]}",
            "title": title,
            "objectives": objectives,
            "location": location,
            "due": due.isoformat(timespec="minutes"),
            "reminder_minutes": reminder_minutes,
            "created_at": now.isoformat(timespec="seconds"),
        }
        if recurrence:
            quest["recurrence"] = recurrence
        if auto_prompt:
            quest["auto_prompt"] = auto_prompt
        quests.append(quest)
        save_quests(quests, program=prog_id)
        return quest


def advance_quest_schedule(
    quest_id: str,
    next_due: datetime | None,
    last_run: datetime,
    program: str | None = None,
) -> dict | None:
    """Mark an automated quest run complete and advance `due` (or clear `auto_prompt` if one-shot)."""
    prog_id = _resolve_program(program)
    with _lock:
        quests = load_quests(prog_id)
        updated = None
        for q in quests:
            if q.get("id") == quest_id:
                q["last_run_at"] = last_run.isoformat(timespec="seconds")
                if next_due is not None:
                    q["due"] = next_due.isoformat(timespec="minutes")
                else:
                    q["auto_completed"] = True
                updated = dict(q)
                break
        if updated is not None:
            save_quests(quests, program=prog_id)
        return updated


def remove_quest(quest_id: str, program: str | None = None) -> dict | None:
    """Removes a quest by id and returns it, or None when it does not exist."""
    prog_id = _resolve_program(program)
    with _lock:
        quests = load_quests(prog_id)
        removed = next((q for q in quests if q.get("id") == quest_id), None)
        if removed:
            save_quests([q for q in quests if q.get("id") != quest_id], program=prog_id)
        return removed
