"""
tools/lorebook.py — ST-compatible lorebook engine.

Loads World Info entries from:
  1. data.character_book in the active program's card JSON
  2. Standalone .json files in core/programs/<program>/lorebooks/

Normalizes both ST standalone dict-of-entries and chara_card_v3
list-of-entries formats into a single internal schema, then
keyword-scans recent chat messages to return triggered content.
"""

from __future__ import annotations

import copy
import json
import os
import random
import sys


# Common conversational words that appear in everyday non-clinical / non-lore chat;
# an entry matching ONLY a single word from this set will not fire unless corroborated
# by a second matched key on the same entry.
_WEAK_SINGLE_KEYS = frozenset({
    "always", "never", "everyone", "nobody", "nothing", "everything",
    "should", "must", "maybe", "plan", "goals", "direction", "objectives",
    "start", "stop", "quit", "change", "used", "mean", "late", "missed",
    "forgot", "cancel", "noticed", "however", "inconsistent", "unclear",
    "vague", "terrible", "awful", "worst", "weird", "alone", "stuck",
    "failure", "ruined", "disaster", "impossible", "believe", "thinking",
    "thoughts", "pattern", "physical", "holding", "stored", "trapped",
    "tension", "tightness", "stomach", "chest", "throat", "shoulders",
    "jaw", "relationship", "trust", "connection", "emotional", "accept",
    "fighting", "resisting", "intense", "survive", "aware", "identity",
    "conditions", "means", "ends",
})


# ---------------------------------------------------------------------------
# Normalisation
# ---------------------------------------------------------------------------

def _normalise_entry(raw: dict) -> dict | None:
    if raw.get("disable", False):
        return None
    if not raw.get("enabled", True):
        return None

    content = (raw.get("content") or "").strip()
    if not content:
        return None

    # Primary keys — standalone uses 'key', v3 uses 'keys'
    keys = raw.get("keys") or raw.get("key") or []
    if isinstance(keys, str):
        keys = [k.strip() for k in keys.split(",") if k.strip()]

    sec_keys = raw.get("secondary_keys") or raw.get("keysecondary") or []
    if isinstance(sec_keys, str):
        sec_keys = [k.strip() for k in sec_keys.split(",") if k.strip()]

    # Position: ST standalone 0=before, 1=after; v3 string
    pos_raw = raw.get("position", 0)
    if isinstance(pos_raw, str):
        position = "after" if "after" in pos_raw else "before"
    else:
        position = "after" if pos_raw == 1 else "before"

    order = raw.get("insertion_order") or raw.get("order") or 100
    scan_depth = raw.get("scan_depth") if raw.get("scan_depth") is not None else raw.get("depth")

    return {
        "name":          str(raw.get("name") or raw.get("comment") or "").strip(),
        "keys":          [k.lower().strip() for k in keys if str(k).strip()],
        "secondary_keys":[k.lower().strip() for k in sec_keys if str(k).strip()],
        "content":       content,
        "constant":      bool(raw.get("constant", False)),
        "selective":     bool(raw.get("selective", False)),
        "position":      position,
        "order":         int(order),
        "scan_depth":    int(scan_depth) if scan_depth is not None else None,
        "probability":   int(raw.get("probability", 100)),
    }


def _parse_lorebook(book: dict) -> list[dict]:
    raw_entries = book.get("entries", [])
    if isinstance(raw_entries, dict):
        raw_entries = list(raw_entries.values())
    return [e for raw in raw_entries if (e := _normalise_entry(raw)) is not None]


# ---------------------------------------------------------------------------
# Structural Matching & Budgeting
# ---------------------------------------------------------------------------

def _normalize_word_stream(text: str) -> str:
    """Lowercase word stream preserving internal apostrophes/hyphens, padded with single spaces."""
    if not text:
        return ""
    s = text.lower().replace("\u2019", "'").replace("\u2018", "'")
    chars: list[str] = []
    n = len(s)
    for i, ch in enumerate(s):
        if ch.isalnum():
            chars.append(ch)
        elif ch in ("'", "-") and 0 < i < n - 1 and s[i - 1].isalnum() and s[i + 1].isalnum():
            chars.append(ch)
        else:
            chars.append(" ")
    joined = " ".join("".join(chars).split())
    return f" {joined} " if joined else ""


def _strip_asterisk_narration(text: str) -> str:
    """Remove single-asterisk *narration* spans while preserving **bold** dialogue emphasis."""
    if "*" not in text:
        return text
    out: list[str] = []
    i = 0
    n = len(text)
    in_italics = False
    while i < n:
        if text[i : i + 2] == "**":
            if not in_italics:
                out.append("**")
            i += 2
            continue
        if text[i] == "*":
            in_italics = not in_italics
            i += 1
            continue
        if not in_italics:
            out.append(text[i])
        i += 1
    return "".join(out)


def _extract_dialogue_text(msg: dict) -> tuple[str, str]:
    """Return (role, clean_dialogue) excluding tool outputs, hidden artifacts, and third-party shared post bodies."""
    if not isinstance(msg, dict):
        return "", ""
    role = str(msg.get("role") or "")
    if role not in ("user", "program", "assistant"):
        return "", ""
    msg_id = str(msg.get("id") or "")
    if msg_id.startswith(("tool_", "itm_", "sys_", "port_", "quest_")):
        return "", ""
    raw = str(msg.get("text") or "").strip()
    if not raw or raw.startswith("[Tool Response from") or raw.lower().startswith("[system:"):
        return "", ""
    if raw.startswith(("[Shared post by ", "[Shared webpage from ")):
        if msg.get("user_note") is not None:
            raw = str(msg.get("user_note") or "").strip()
        elif "\n\n" in raw:
            raw = raw.split("\n\n")[-1].strip()
        else:
            raw = ""
    if role in ("program", "assistant"):
        raw = _strip_asterisk_narration(raw).strip()
        role = "assistant"
    return (role, raw) if raw else ("", "")


def _matched_keys(keys: list[str], norm_stream: str, *, multiword_only: bool = False) -> list[str]:
    if not norm_stream:
        return []
    hits: list[str] = []
    for k in keys:
        if not k:
            continue
        if multiword_only and (" " not in k or len(k) < 12):
            continue
        nk = _normalize_word_stream(k).strip()
        if nk and f" {nk} " in norm_stream:
            hits.append(nk)
    return hits


def _score_entry_trigger(
    entry: dict,
    latest_user_stream: str,
    window_user_stream: str,
    window_assistant_stream: str,
) -> tuple[bool, tuple[int, int, int, int]]:
    """Return (triggered, priority_key) ranked by constant > latest-user hit > specificity > order."""
    if entry["constant"]:
        return True, (3, 1000, -entry["order"], 0)

    user_hits = _matched_keys(entry["keys"], window_user_stream)
    asst_hits = _matched_keys(entry["keys"], window_assistant_stream, multiword_only=True)
    all_hits = list(dict.fromkeys(user_hits + asst_hits))
    if not all_hits:
        return False, (0, 0, 0, 0)

    strong_hits = [h for h in all_hits if " " in h or h not in _WEAK_SINGLE_KEYS]
    entry_has_strong_keys = any(" " in k or k not in _WEAK_SINGLE_KEYS for k in entry["keys"])
    if not strong_hits and (entry_has_strong_keys or len(all_hits) < 2):
        return False, (0, 0, 0, 0)

    if entry["selective"] and entry["secondary_keys"]:
        sec_hits = _matched_keys(entry["secondary_keys"], window_user_stream) or _matched_keys(
            entry["secondary_keys"], window_assistant_stream, multiword_only=True
        )
        if not sec_hits:
            return False, (0, 0, 0, 0)

    if entry["probability"] < 100 and random.randint(1, 100) > entry["probability"]:
        return False, (0, 0, 0, 0)

    latest_hits = _matched_keys(entry["keys"], latest_user_stream)
    latest_strong = any(" " in h or h not in _WEAK_SINGLE_KEYS for h in latest_hits)
    recency_tier = 2 if latest_strong else (1 if user_hits else 0)
    specificity = max(len(h) + (8 if " " in h else 0) for h in (strong_hits or all_hits)) + 4 * len(strong_hits)
    return True, (recency_tier, specificity, -entry["order"], len(all_hits))


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

DEFAULT_SCAN_DEPTH = 4  # dialogue messages
DEFAULT_LORE_MAX_CHARS = 2400
DEFAULT_LORE_MAX_ENTRIES = 3


def _invalidate_archive_cache() -> None:
    routes_mod = sys.modules.get("shell.archive.routes")
    if routes_mod is not None:
        fn = getattr(routes_mod, "invalidate_archive_cache", None)
        if callable(fn):
            fn()


def _safe_lorebook_filename(filename: str) -> str:
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in str(filename or "lorebook"))
    if not safe.endswith(".json"):
        safe += ".json"
    return safe


def _lorebook_entry_id(program_id: str, filename: str) -> str:
    pid = "".join("_" if ch.isspace() else ch for ch in str(program_id or "sebile").strip()) or "sebile"
    return f"archive:lorebook:{pid}:{_safe_lorebook_filename(filename)}"


def _migrate_legacy_lorebooks_if_needed(
    program_id: str,
    programs_dir: str | None = None,
    *,
    strict: bool = False,
) -> None:
    if programs_dir is None:
        from sanctuary.variables.settings import PROGRAMS_DIR

        programs_dir = PROGRAMS_DIR
    lorebooks_dir = os.path.join(programs_dir, program_id, "lorebooks")
    if not os.path.isdir(lorebooks_dir):
        return
    files = [f for f in sorted(os.listdir(lorebooks_dir)) if f.endswith(".json")]
    if not files:
        return

    from shell.archive import vault_store
    from shell.vault.social_vault import VaultLockedError

    try:
        vault_store.require_unlocked()
    except VaultLockedError:
        if strict:
            raise
        return

    for fname in files:
        fpath = os.path.join(lorebooks_dir, fname)
        try:
            with open(fpath, encoding="utf-8") as f:
                book_data = json.load(f)
            if isinstance(book_data, dict):
                import_lorebook(program_id, book_data, fname, programs_dir)
        except VaultLockedError:
            if strict:
                raise
            return
        except Exception as e:
            print(f"[lorebook] Error migrating {fname}: {e}")


def _archive_lore_entries(program_id: str) -> list[dict]:
    try:
        from shell.archive import archive_graph, vault_store
        from shell.archive.schema import filter_for_principal
        from shell.vault import social_vault

        if (
            getattr(vault_store.list_entries, "__module__", "") == "shell.archive.vault_store"
            and not vault_store.db_exists()
        ):
            return []

        principal = f"program:{program_id}"
        out: list[dict] = []
        included_ids: set[str] = set()
        by_id: dict[str, dict] = {}
        lore_prefix = f"archive:lorebook:{program_id}:"

        for raw in vault_store.list_entries(exclude_kinds=("session",)):
            eid = str(raw.get("id") or "")
            if eid:
                by_id[eid] = raw
            kind = raw.get("kind")

            if kind == "lorebook":
                if not eid.startswith(lore_prefix):
                    continue
                filtered = filter_for_principal(raw, principal)
                if filtered is None:
                    continue
                book = (filtered.get("payload") or {}).get("book")
                if isinstance(book, dict):
                    out.extend(_parse_lorebook(book))
                    included_ids.add(eid)
                continue

            if kind != "article":
                continue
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
            included_ids.add(eid)
            out.append({
                "keys": kps,
                "secondary_keys": [],
                "content": content,
                "constant": False,
                "selective": False,
                "position": "before",
                "order": 100,
                "scan_depth": None,
                "probability": 100,
            })

        # Also enrich with visible graph backlinks mentioning this Program's card
        if by_id and archive_graph.entries:
            for target_id in (f"archive:program_card:{program_id}", f"archive:program:{program_id}"):
                for link in archive_graph.get_backlinks(target_id, principal=principal):
                    src_id = str(link.get("id") or "")
                    if not src_id or src_id in included_ids or src_id not in by_id:
                        continue
                    filtered = filter_for_principal(by_id[src_id], principal)
                    if filtered is None:
                        continue
                    kps = [str(k).strip().lower() for k in (filtered.get("keyphrases") or ()) if str(k).strip()]
                    if not kps:
                        title_key = str(filtered.get("title") or "").strip().lower()
                        if title_key:
                            kps = [title_key]
                    if not kps:
                        continue
                    text_parts = [
                        str(b.get("text") or "").strip()
                        for b in (filtered.get("blocks") or ())
                        if isinstance(b, dict) and b.get("text")
                    ]
                    content = "\n".join(text_parts).strip() or str(filtered.get("subtitle") or "").strip()
                    if not content:
                        continue
                    included_ids.add(src_id)
                    out.append({
                        "keys": kps,
                        "secondary_keys": [],
                        "content": content,
                        "constant": False,
                        "selective": False,
                        "position": "before",
                        "order": 100,
                        "scan_depth": None,
                        "probability": 100,
                    })
        return out
    except Exception:
        return []


def get_active_lore(
    program_id: str,
    recent_messages: list[dict],
    programs_dir: str | None = None,
    max_chars: int = DEFAULT_LORE_MAX_CHARS,
    max_entries: int = DEFAULT_LORE_MAX_ENTRIES,
) -> tuple[list[str], list[str]]:
    """
    Return (before_entries, after_entries) — triggered lore content strings
    bounded to `max_entries` and `max_chars` so World Info never crowds out chat history.
    """
    if programs_dir is None:
        from sanctuary.variables.settings import PROGRAMS_DIR
        programs_dir = PROGRAMS_DIR

    program_dir = os.path.join(programs_dir, program_id)
    all_entries: list[dict] = []

    # 1. character_book from card
    card_path = os.path.join(program_dir, f"{program_id}.json")
    if os.path.exists(card_path):
        try:
            with open(card_path, encoding="utf-8") as f:
                card_raw = json.load(f)
            cb = card_raw.get("data", card_raw).get("character_book")
            if cb:
                all_entries.extend(_parse_lorebook(cb))
        except Exception as e:
            print(f"[lorebook] Error reading card: {e}")

    # 2. Standalone lorebook files
    lorebooks_dir = os.path.join(program_dir, "lorebooks")
    if os.path.isdir(lorebooks_dir):
        for fname in sorted(os.listdir(lorebooks_dir)):
            if not fname.endswith(".json"):
                continue
            try:
                with open(os.path.join(lorebooks_dir, fname), encoding="utf-8") as f:
                    all_entries.extend(_parse_lorebook(json.load(f)))
            except Exception as e:
                print(f"[lorebook] Error reading {fname}: {e}")

    all_entries.extend(_archive_lore_entries(program_id))

    if not all_entries:
        return [], []

    # 3. Build clean dialogue scan window (never scanning tool outputs or third-party shared post bodies)
    max_depth = max(
        (e["scan_depth"] for e in all_entries if e["scan_depth"] is not None),
        default=DEFAULT_SCAN_DEPTH,
    )
    dialogue_pairs: list[tuple[str, str]] = []
    for m in recent_messages:
        role, clean_txt = _extract_dialogue_text(m)
        if clean_txt:
            dialogue_pairs.append((role, clean_txt))

    window = dialogue_pairs[-max_depth:] if max_depth > 0 else dialogue_pairs[-DEFAULT_SCAN_DEPTH:]
    latest_user_txt = next((txt for role, txt in reversed(window) if role == "user"), "")
    latest_user_stream = _normalize_word_stream(latest_user_txt)
    window_user_stream = _normalize_word_stream(" ".join(txt for role, txt in window if role == "user"))
    window_assistant_stream = _normalize_word_stream(" ".join(txt for role, txt in window if role == "assistant"))

    # 4. Evaluate, rank by relevance/specificity, and cap within budget
    scored: list[tuple[tuple[int, int, int, int], dict]] = []
    for e in all_entries:
        ok, prio = _score_entry_trigger(e, latest_user_stream, window_user_stream, window_assistant_stream)
        if ok:
            scored.append((prio, e))

    scored.sort(key=lambda item: item[0], reverse=True)
    selected: list[dict] = []
    used_chars = 0
    for _, entry in scored:
        if not entry["constant"] and max_entries > 0 and len(selected) >= max_entries:
            continue
        c_len = len(entry["content"])
        if not entry["constant"] and max_chars > 0 and used_chars + c_len > max_chars and selected:
            continue
        if not entry["constant"] and max_chars > 0 and c_len > max_chars and not selected:
            clipped = dict(entry)
            clipped["content"] = entry["content"][:max_chars].rstrip()
            selected.append(clipped)
            used_chars += len(clipped["content"])
            continue
        selected.append(entry)
        used_chars += c_len

    selected.sort(key=lambda e: e["order"])
    before = [e["content"] for e in selected if e["position"] == "before"]
    after  = [e["content"] for e in selected if e["position"] == "after"]
    return before, after


# ---------------------------------------------------------------------------
# File management helpers
# ---------------------------------------------------------------------------

def list_lorebooks(program_id: str, programs_dir: str | None = None) -> list[dict]:
    if programs_dir is None:
        from sanctuary.variables.settings import PROGRAMS_DIR

        programs_dir = PROGRAMS_DIR

    from shell.archive import vault_store

    _migrate_legacy_lorebooks_if_needed(program_id, programs_dir, strict=True)
    vault_store.require_unlocked()

    results = []

    card_path = os.path.join(programs_dir, program_id, f"{program_id}.json")
    if os.path.exists(card_path):
        try:
            with open(card_path, encoding="utf-8") as f:
                card_raw = json.load(f)
            cb = card_raw.get("data", card_raw).get("character_book")
            if cb:
                results.append({
                    "id": "__card__",
                    "name": cb.get("name") or f"{program_id} (embedded)",
                    "source": "card",
                    "entry_count": len(_parse_lorebook(cb)),
                })
        except Exception:
            pass

    prefix = f"archive:lorebook:{program_id}:"
    archive_books = [
        e
        for e in vault_store.list_entries(domain="sanctuary", kind="lorebook")
        if e["id"].startswith(prefix)
    ]
    archive_books.sort(key=lambda item: str((item.get("payload") or {}).get("filename") or item["id"]))
    for entry in archive_books:
        payload = entry.get("payload") or {}
        fname = str(payload.get("filename") or entry["id"][len(prefix) :])
        book = payload.get("book") or {}
        results.append({
            "id": fname,
            "name": (book.get("name") if isinstance(book, dict) else None) or fname.replace(".json", ""),
            "source": "archive",
            "entry_count": len(_parse_lorebook(book)) if isinstance(book, dict) else 0,
            "filename": fname,
        })

    return results


def get_lorebook(program_id: str, filename: str, programs_dir: str | None = None) -> dict | None:
    if programs_dir is None:
        from sanctuary.variables.settings import PROGRAMS_DIR

        programs_dir = PROGRAMS_DIR

    from shell.archive import vault_store

    _migrate_legacy_lorebooks_if_needed(program_id, programs_dir, strict=True)
    vault_store.require_unlocked()
    entry = vault_store.get_entry(_lorebook_entry_id(program_id, filename))
    if entry is None:
        return None
    book = (entry.get("payload") or {}).get("book")
    return copy.deepcopy(book) if isinstance(book, dict) else None


def import_lorebook(program_id: str, book_data: dict, filename: str, programs_dir: str | None = None) -> str:
    if programs_dir is None:
        from sanctuary.variables.settings import PROGRAMS_DIR

        programs_dir = PROGRAMS_DIR

    from shell.archive import vault_store

    safe = _safe_lorebook_filename(filename)
    eid = _lorebook_entry_id(program_id, safe)
    book_name = str((book_data or {}).get("name") or safe[:-5]).strip() or safe[:-5]
    vis = [f"program:{program_id}", "gm_only"]
    vault_store.put_entry({
        "id": eid,
        "kind": "lorebook",
        "domain": "sanctuary",
        "parent_id": f"archive:program_card:{program_id}",
        "sort_order": 0,
        "title": book_name,
        "subtitle": safe,
        "hero_image": "",
        "tags": [program_id],
        "keyphrases": [],
        "properties": {},
        "visibility": vis,
        "source_ref": {"adapter": "sanctuary_lorebook", "native_id": f"{program_id}:{safe}"},
        "payload": {
            "program_id": program_id,
            "filename": safe,
            "name": book_name,
            "book": copy.deepcopy(book_data) if isinstance(book_data, dict) else {},
        },
        "blocks": [],
    })

    lorebooks_dir = os.path.join(programs_dir, program_id, "lorebooks")
    legacy_path = os.path.join(lorebooks_dir, safe)
    if os.path.isfile(legacy_path):
        try:
            os.remove(legacy_path)
            if os.path.isdir(lorebooks_dir) and not os.listdir(lorebooks_dir):
                os.rmdir(lorebooks_dir)
        except OSError:
            pass
    _invalidate_archive_cache()
    return eid


def delete_lorebook(program_id: str, filename: str, programs_dir: str | None = None) -> bool:
    if programs_dir is None:
        from sanctuary.variables.settings import PROGRAMS_DIR

        programs_dir = PROGRAMS_DIR

    from shell.archive import vault_store

    vault_store.require_unlocked()
    safe = _safe_lorebook_filename(filename)
    removed = vault_store.delete_entry(_lorebook_entry_id(program_id, safe))
    for candidate in dict.fromkeys((filename, safe)):
        fpath = os.path.join(programs_dir, program_id, "lorebooks", candidate)
        if os.path.isfile(fpath):
            try:
                os.remove(fpath)
                removed = True
            except OSError:
                pass
    if removed:
        _invalidate_archive_cache()
    return removed
