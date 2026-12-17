"""Domain adapters projecting Browser, Fediverse, Sanctuary, and Oasis into Codex."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
from typing import Any

import yaml

from shell.codex import vault_store
from shell.codex.graph import codex_graph
from shell.codex.routes import invalidate_codex_cache, register_adapter_provider
from shell.codex.schema import filter_for_principal
from shell.paths import OASIS_DIR
from shell.vault import social_vault
from shell.vault.social_vault import VaultLockedError


def _safe_slug(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9_]+", "_", str(raw or "").lower()).strip("_")
    return slug or "entry"


def _sync_vault_overlay(entry_id: str, updates: dict[str, Any]) -> None:
    """If a Codex overlay exists in vault_store for entry_id, update its projected fields."""
    existing = vault_store.get_entry(entry_id)
    if existing is None:
        return
    merged = dict(existing)
    for key in ("title", "subtitle", "updated_at"):
        if key in updates and updates[key] is not None:
            merged[key] = updates[key]
    if "payload" in updates and isinstance(updates["payload"], dict):
        merged["payload"] = {**(existing.get("payload") or {}), **updates["payload"]}
    saved = vault_store.put_entry(merged)
    codex_graph.upsert_entry(saved)
    invalidate_codex_cache()


def _delete_vault_overlay(entry_id: str) -> None:
    if vault_store.delete_entry(entry_id):
        codex_graph.remove_entry(entry_id)
    invalidate_codex_cache()


def _bookmark_to_codex(bm: dict[str, Any]) -> dict[str, Any]:
    bid = str(bm.get("id") or "")
    folder = str(bm.get("folder") or "").strip()
    return {
        "id": f"codex:bookmark:{bid}",
        "kind": "bookmark",
        "domain": "browser",
        "parent_id": None,
        "sort_order": 0,
        "title": str(bm.get("title") or bm.get("url") or bid),
        "subtitle": str(bm.get("url") or ""),
        "hero_image": "",
        "tags": [folder] if folder else [],
        "keyphrases": [],
        "properties": {},
        "visibility": ["private"],
        "source_ref": {"adapter": "browser", "native_id": bid},
        "payload": {
            "url": str(bm.get("url") or ""),
            "folder": folder,
            "createdAt": int(bm.get("createdAt") or 0),
            "updatedAt": int(bm.get("updatedAt") or 0),
        },
        "blocks": [],
        "updated_at": int(bm.get("updatedAt") or 0),
    }


class BrowserAdapter:
    """Projects browser bookmarks into Codex and syncs edits back to social_vault."""

    def list_entries(self) -> list[dict[str, Any]]:
        data = social_vault.list_browser_bookmarks()
        return [_bookmark_to_codex(bm) for bm in data.get("bookmarks") or () if bm.get("id")]

    def get_entry(self, entry_id: str) -> dict[str, Any] | None:
        if not entry_id.startswith("codex:bookmark:"):
            return None
        bid = entry_id[len("codex:bookmark:") :]
        for bm in social_vault.list_browser_bookmarks().get("bookmarks") or ():
            if bm.get("id") == bid:
                return _bookmark_to_codex(bm)
        return None

    def put_entry(self, entry: dict[str, Any]) -> None:
        eid = str(entry.get("id") or "")
        if not eid.startswith("codex:bookmark:"):
            return
        bid = eid[len("codex:bookmark:") :]
        payload = entry.get("payload") or {}
        url = str(payload.get("url") or entry.get("subtitle") or "").strip()
        if not url:
            return
        tags = entry.get("tags") or []
        folder = str(payload.get("folder") or (tags[0] if tags else "") or "").strip()
        bookmark = {
            "id": bid,
            "url": url,
            "title": str(entry.get("title") or "").strip(),
            "folder": folder,
            "createdAt": int(payload.get("createdAt") or entry.get("updated_at") or 0),
            "updatedAt": int(entry.get("updated_at") or payload.get("updatedAt") or 0),
        }
        social_vault.save_browser_bookmark(bid, bookmark)

    def delete_entry(self, entry_id: str) -> bool:
        if not entry_id.startswith("codex:bookmark:"):
            return False
        bid = entry_id[len("codex:bookmark:") :]
        social_vault.delete_browser_bookmark(bid)
        return True


def sync_browser_bookmark_to_codex(bookmark: dict[str, Any]) -> None:
    """Sync a bookmark saved via browser_vault.py into any existing Codex overlay."""
    bid = str(bookmark.get("id") or "").strip()
    if not bid:
        return
    projected = _bookmark_to_codex(bookmark)
    _sync_vault_overlay(
        projected["id"],
        {
            "title": projected["title"],
            "subtitle": projected["subtitle"],
            "payload": projected["payload"],
            "updated_at": projected["updated_at"],
        },
    )
    invalidate_codex_cache()


def delete_browser_bookmark_from_codex(bookmark_id: str) -> None:
    bid = str(bookmark_id or "").strip()
    if bid:
        _delete_vault_overlay(f"codex:bookmark:{bid}")
        invalidate_codex_cache()


def _draft_to_codex(draft: dict[str, Any]) -> dict[str, Any]:
    did = str(draft.get("id") or "")
    text = str(draft.get("text") or "")
    platforms = draft.get("platforms") if isinstance(draft.get("platforms"), list) else []
    blocks = (
        [{"id": "blk_0", "kind": "paragraph", "text": text, "locked": True, "mentions": [], "visibility": []}]
        if text
        else []
    )
    return {
        "id": f"codex:social_draft:{did}",
        "kind": "social_draft",
        "domain": "fediverse",
        "parent_id": None,
        "sort_order": 0,
        "title": (text or str(draft.get("cw") or did))[:120],
        "subtitle": ", ".join(str(p) for p in platforms),
        "hero_image": "",
        "tags": [str(p) for p in platforms],
        "keyphrases": [],
        "properties": {},
        "visibility": ["private"],
        "source_ref": {"adapter": "fediverse_draft", "native_id": did},
        "payload": dict(draft),
        "blocks": blocks,
        "updated_at": int(draft.get("updatedAt") or 0),
    }


class FediverseAdapter:
    """Projects social_drafts into Codex with write-through (saved_post entries live in vault_store)."""

    def list_entries(self) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        for draft in social_vault.list_social_drafts().get("drafts") or ():
            if draft.get("id"):
                entries.append(_draft_to_codex(draft))
        return entries

    def get_entry(self, entry_id: str) -> dict[str, Any] | None:
        if entry_id.startswith("codex:social_draft:"):
            did = entry_id[len("codex:social_draft:") :]
            for draft in social_vault.list_social_drafts().get("drafts") or ():
                if draft.get("id") == did:
                    return _draft_to_codex(draft)
        return None

    def put_entry(self, entry: dict[str, Any]) -> None:
        eid = str(entry.get("id") or "")
        payload = entry.get("payload") or {}
        if eid.startswith("codex:social_draft:"):
            did = eid[len("codex:social_draft:") :]
            draft = dict(payload)
            draft["id"] = did
            blocks = entry.get("blocks") or []
            if blocks and isinstance(blocks[0], dict) and "text" in blocks[0]:
                draft["text"] = str(blocks[0]["text"])
            draft["updatedAt"] = int(entry.get("updated_at") or draft.get("updatedAt") or 0)
            social_vault.save_social_draft(did, draft)

    def delete_entry(self, entry_id: str) -> bool:
        if entry_id.startswith("codex:social_draft:"):
            did = entry_id[len("codex:social_draft:") :]
            social_vault.delete_social_draft(did)
            return True
        return False


def sync_social_draft_to_codex(draft: dict[str, Any]) -> None:
    did = str(draft.get("id") or "").strip()
    if not did:
        return
    projected = _draft_to_codex(draft)
    _sync_vault_overlay(
        projected["id"],
        {
            "title": projected["title"],
            "subtitle": projected["subtitle"],
            "payload": projected["payload"],
            "updated_at": projected["updated_at"],
        },
    )
    invalidate_codex_cache()


def delete_social_draft_from_codex(draft_id: str) -> None:
    did = str(draft_id or "").strip()
    if did:
        _delete_vault_overlay(f"codex:social_draft:{did}")
        invalidate_codex_cache()


def _programs_dir() -> str:
    from sanctuary.variables.settings import PROGRAMS_DIR

    return PROGRAMS_DIR


def _program_vis(program_id: str) -> list[str]:
    return [f"program:{program_id}", "gm_only"]


class SanctuaryAdapter:
    """Projects Sanctuary program cards, journals, lore, databank docs, and quests."""

    def get_entry(self, entry_id: str) -> dict[str, Any] | None:
        if entry_id.startswith("codex:program_card:"):
            prog_id = entry_id[len("codex:program_card:") :].strip()
            if not prog_id:
                return None
            prog_path = os.path.join(_programs_dir(), prog_id)
            if not os.path.isdir(prog_path):
                return None
            for item in self._project_program(prog_id, prog_path):
                if item.get("id") == entry_id:
                    return item
        elif entry_id.startswith("codex:lore_entry:"):
            parts = entry_id.split(":", 3)
            if len(parts) < 4:
                return None
            prog_id = parts[2].strip()
            if not prog_id:
                return None
            prog_path = os.path.join(_programs_dir(), prog_id)
            if os.path.isdir(prog_path):
                for item in self._project_program(prog_id, prog_path):
                    if item.get("id") == entry_id:
                        return item
            try:
                lb_entries = vault_store.list_entries(domain="sanctuary", kind="lorebook")
            except VaultLockedError:
                raise
            except Exception:
                lb_entries = []
            for lb_entry in lb_entries:
                payload = lb_entry.get("payload") or {}
                book = payload.get("book")
                if not isinstance(book, dict):
                    continue
                lb_pid = str(payload.get("program_id") or "").strip()
                if not lb_pid:
                    lb_parts = str(lb_entry.get("id") or "").split(":", 3)
                    lb_pid = lb_parts[2] if len(lb_parts) >= 4 else ""
                if lb_pid != prog_id:
                    continue
                fname = str(payload.get("filename") or lb_entry.get("subtitle") or "lorebook.json")
                vis = lb_entry.get("visibility") or _program_vis(prog_id)
                for item in self._project_lorebook(prog_id, fname, book, vis):
                    if item.get("id") == entry_id:
                        return item
        return None

    def _project_program(self, prog_id: str, prog_path: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        vis = _program_vis(prog_id)

        # 1. program_card + embedded character_book
        card_path = os.path.join(prog_path, f"{prog_id}.json")
        if os.path.isfile(card_path):
            try:
                with open(card_path, "r", encoding="utf-8") as f:
                    raw_card = json.load(f)
                data = raw_card.get("data", raw_card)
                desc = str(data.get("description") or "")
                profile_png = os.path.join(prog_path, "portraits", "profile.png")
                hero_img = f"/programs/{prog_id}/profile.png" if os.path.isfile(profile_png) else ""
                card_tags = [str(t).strip() for t in (data.get("tags") or ()) if str(t).strip()]
                img_details = ((data.get("extensions") or {}).get("sanctuary") or {}).get("image_details") or {}
                tts_voice = str(raw_card.get("tts_voice") or data.get("tts_voice") or "af_heart")
                try:
                    from sebile.runner import _load_settings

                    settings = _load_settings() or {}
                    tts_voice = str(
                        (settings.get("program_voices") or {}).get(prog_id)
                        or settings.get("tts_voice")
                        or tts_voice
                    )
                except Exception:
                    pass
                theme_payload: dict[str, str] = {}
                theme_path = os.path.join(prog_path, "theme.json")
                if os.path.isfile(theme_path):
                    try:
                        with open(theme_path, "r", encoding="utf-8") as tf:
                            raw_theme = json.load(tf)
                        if isinstance(raw_theme, dict):
                            for tk in ("program_bubble", "primary_accent", "action_color", "quote_color"):
                                tv = raw_theme.get(tk)
                                if isinstance(tv, str) and tv.strip():
                                    theme_payload[tk] = tv.strip()
                    except Exception:
                        pass
                card_blocks: list[dict[str, Any]] = [
                    {"id": "desc", "kind": "paragraph", "text": desc, "locked": True, "placeholder": "Character description...", "mentions": [], "visibility": []},
                    {"id": "scenario_h", "kind": "heading", "text": "Scenario", "locked": True, "editable": False, "mentions": [], "visibility": []},
                    {"id": "scenario", "kind": "paragraph", "text": str(data.get("scenario") or ""), "locked": True, "placeholder": "Scenario & world context...", "mentions": [], "visibility": []},
                    {"id": "greeting_h", "kind": "heading", "text": "First Message", "locked": True, "editable": False, "mentions": [], "visibility": []},
                    {"id": "first_mes", "kind": "callout", "variant": "speech-bubble", "text": str(data.get("first_mes") or ""), "locked": True, "placeholder": "Opening greeting...", "mentions": [], "visibility": []},
                    {"id": "directives_h", "kind": "heading", "text": "Response Instructions", "locked": True, "editable": False, "mentions": [], "visibility": []},
                    {"id": "system_prompt", "kind": "paragraph", "text": str(data.get("system_prompt") or ""), "locked": True, "placeholder": "Response style & directives...", "mentions": [], "visibility": []},
                ]
                if data.get("post_history_instructions"):
                    card_blocks.append({"id": "post_history_h", "kind": "heading", "text": "Post-History Instructions", "locked": True, "editable": False, "mentions": [], "visibility": []})
                    card_blocks.append({"id": "post_history_instructions", "kind": "paragraph", "text": str(data["post_history_instructions"]), "locked": True, "mentions": [], "visibility": []})
                out.append({
                    "id": f"codex:program_card:{prog_id}",
                    "kind": "program_card",
                    "domain": "sanctuary",
                    "parent_id": None,
                    "sort_order": 0,
                    "title": str(data.get("name") or prog_id),
                    "subtitle": str(data.get("personality") or "")[:160],
                    "hero_image": hero_img,
                    "tags": list(dict.fromkeys([prog_id, *card_tags])),
                    "keyphrases": [],
                    "properties": {},
                    "visibility": list(vis),
                    "source_ref": {"adapter": "sanctuary_program_card", "native_id": prog_id},
                    "payload": {
                        "program_id": prog_id,
                        "name": data.get("name", ""),
                        "description": desc,
                        "personality": data.get("personality", ""),
                        "scenario": data.get("scenario", ""),
                        "first_mes": data.get("first_mes", ""),
                        "system_prompt": data.get("system_prompt", ""),
                        "post_history_instructions": data.get("post_history_instructions", ""),
                        "tts_voice": tts_voice,
                        "story_mode": bool(data.get("story_mode", raw_card.get("story_mode", False))),
                        "positive_prompt": img_details.get("positive", ""),
                        "negative_prompt": img_details.get("negative", ""),
                        "theme": theme_payload,
                    },
                    "blocks": card_blocks,
                    "updated_at": int(os.path.getmtime(card_path) * 1000),
                })
                cb = data.get("character_book")
                if isinstance(cb, dict):
                    out.extend(self._project_lorebook(prog_id, "__card__", cb, vis))
            except Exception:
                pass

        # Legacy one-way migration for any remaining on-disk Program files:
        # collect migrated vault entries on the transition pass so _collect_all_entries()
        # does not miss records written after its initial vault_store.list_entries() scan.
        db_path = os.path.join(prog_path, "databank.json")
        if os.path.isfile(db_path):
            from sanctuary.utils.session_data import read_session_data

            read_session_data(db_path)
            for doc_entry in vault_store.list_entries(domain="sanctuary", kind="databank_doc"):
                if doc_entry["id"].startswith(f"codex:databank_doc:{prog_id}:"):
                    out.append(doc_entry)

        j_path = os.path.join(prog_path, "journals.json")
        if os.path.isfile(j_path):
            from sanctuary.tools import journals

            journals.get_journal_entries(prog_id)
            for j_entry in vault_store.list_entries(domain="sanctuary", kind="journal"):
                if j_entry.get("parent_id") == f"codex:program_card:{prog_id}":
                    out.append(j_entry)

        q_path = os.path.join(prog_path, "quest_log.json")
        if os.path.isfile(q_path):
            from sanctuary.core.quest_manager import load_quests

            load_quests(prog_id)
            for q_entry in vault_store.list_entries(domain="sanctuary", kind="quest"):
                if q_entry["id"].startswith(f"codex:quest:{prog_id}:"):
                    out.append(q_entry)

        lore_dir = os.path.join(prog_path, "lorebooks")
        if os.path.isdir(lore_dir) and any(f.endswith(".json") for f in os.listdir(lore_dir)):
            from sanctuary.tools import lorebook

            lorebook._migrate_legacy_lorebooks_if_needed(prog_id, _programs_dir(), strict=True)

        return out

    def list_entries(self) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        pdir = _programs_dir()
        if os.path.isdir(pdir):
            for prog_id in sorted(os.listdir(pdir)):
                prog_path = os.path.join(pdir, prog_id)
                if not os.path.isdir(prog_path):
                    continue
                entries.extend(self._project_program(prog_id, prog_path))

        # Project lore_entry items from Universal Codex lorebook records
        for lb_entry in vault_store.list_entries(domain="sanctuary", kind="lorebook"):
            payload = lb_entry.get("payload") or {}
            book = payload.get("book")
            if not isinstance(book, dict):
                continue
            prog_id = str(payload.get("program_id") or "").strip()
            if not prog_id:
                parts = str(lb_entry.get("id") or "").split(":", 3)
                prog_id = parts[2] if len(parts) >= 4 else ""
            if not prog_id:
                continue
            fname = str(payload.get("filename") or lb_entry.get("subtitle") or "lorebook.json")
            vis = lb_entry.get("visibility") or _program_vis(prog_id)
            entries.extend(self._project_lorebook(prog_id, fname, book, vis))

        return entries

    def _project_lorebook(
        self, prog_id: str, source_name: str, book: dict[str, Any], vis: list[str]
    ) -> list[dict[str, Any]]:
        from sanctuary.tools.lorebook import _parse_lorebook

        out: list[dict[str, Any]] = []
        book_label = str(book.get("name") or source_name.replace(".json", "")).strip()
        for idx, parsed in enumerate(_parse_lorebook(book)):
            keys = parsed.get("keys") or []
            slug = _safe_slug(source_name.replace(".json", ""))
            entry_title = str(parsed.get("name") or "").strip() or ", ".join(keys[:3]) or f"{prog_id} lore {idx}"
            key_preview = ", ".join(str(k) for k in keys[:4])
            subtitle = f"{book_label} · {key_preview}".strip(" ·") if key_preview else book_label
            out.append({
                "id": f"codex:lore_entry:{prog_id}:{slug}_{idx}",
                "kind": "lore_entry",
                "domain": "sanctuary",
                "parent_id": f"codex:program_card:{prog_id}",
                "sort_order": parsed.get("order", 100),
                "title": entry_title,
                "subtitle": subtitle,
                "hero_image": "",
                "tags": [prog_id],
                "keyphrases": keys,
                "properties": {},
                "visibility": list(vis),
                "source_ref": {"adapter": "sanctuary_lore", "native_id": f"{prog_id}:{source_name}:{idx}"},
                "payload": {
                    "program_id": prog_id,
                    "source": source_name,
                    "book_name": book_label,
                    "keys": keys,
                    "secondary_keys": parsed.get("secondary_keys", []),
                    "order": parsed.get("order", 100),
                    "position": parsed.get("position", "before"),
                },
                "blocks": [{"id": "content", "kind": "paragraph", "text": parsed["content"], "locked": True, "mentions": [], "visibility": []}],
                "updated_at": 0,
            })
        return out

    def put_entry(self, entry: dict[str, Any]) -> None:
        eid = str(entry.get("id") or "")
        payload = entry.get("payload") or {}
        if eid.startswith("codex:program_card:"):
            prog_id = eid[len("codex:program_card:") :]
            card_path = os.path.join(_programs_dir(), prog_id, f"{prog_id}.json")
            has_disk_card = os.path.isfile(card_path)
            if has_disk_card:
                with open(card_path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                target = raw["data"] if isinstance(raw.get("data"), dict) else raw
            else:
                raw = {}
                target = {}
            for field in ("name", "description", "personality", "scenario", "first_mes", "system_prompt", "post_history_instructions"):
                if field in payload:
                    target[field] = payload[field]
            if "story_mode" in payload:
                target["story_mode"] = bool(payload["story_mode"])
            if "tts_voice" in payload and payload["tts_voice"]:
                voice_val = str(payload["tts_voice"])
                target["tts_voice"] = voice_val
                try:
                    from sebile.runner import set_tts_voice_for_program

                    set_tts_voice_for_program(prog_id, voice_val)
                except Exception:
                    pass
            if "positive_prompt" in payload or "negative_prompt" in payload:
                img_details = target.setdefault("extensions", {}).setdefault("sanctuary", {}).setdefault("image_details", {})
                if "positive_prompt" in payload:
                    img_details["positive"] = payload["positive_prompt"]
                if "negative_prompt" in payload:
                    img_details["negative"] = payload["negative_prompt"]
            if entry.get("title"):
                target["name"] = str(entry["title"])
            blocks = entry.get("blocks") or []
            if entry.get("subtitle") is not None and "personality" not in payload:
                target["personality"] = str(entry["subtitle"])
            block_field_map = {
                "name": "name",
                "desc": "description",
                "description": "description",
                "personality": "personality",
                "scenario": "scenario",
                "first_mes": "first_mes",
                "system_prompt": "system_prompt",
                "post_history_instructions": "post_history_instructions",
            }
            for blk in blocks:
                if not isinstance(blk, dict) or "text" not in blk:
                    continue
                target_field = block_field_map.get(str(blk.get("id") or ""))
                if target_field:
                    target[target_field] = str(blk["text"])
            if blocks and isinstance(blocks[0], dict) and "text" in blocks[0] and "description" not in payload and not any(
                isinstance(b, dict) and b.get("id") == "desc" for b in blocks
            ):
                target["description"] = str(blocks[0]["text"])
            if has_disk_card:
                tmp_path = f"{card_path}.tmp"
                with open(tmp_path, "w", encoding="utf-8") as f:
                    json.dump(raw, f, indent=2, ensure_ascii=False)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_path, card_path)
                new_updated_at = int(os.path.getmtime(card_path) * 1000)
            else:
                new_updated_at = int(entry.get("updated_at") or int(time.time() * 1000))
            new_payload = dict(payload)
            for field in ("name", "description", "personality", "scenario", "first_mes", "system_prompt", "post_history_instructions"):
                if field in target:
                    new_payload[field] = target[field]
            if "story_mode" in target:
                new_payload["story_mode"] = bool(target["story_mode"])
            new_title = str(target.get("name") or entry.get("title") or prog_id)
            new_subtitle = str(target.get("personality") if "personality" in target else (entry.get("subtitle") or ""))[:160]
            if (
                new_payload != payload
                or entry.get("title") != new_title
                or entry.get("subtitle") != new_subtitle
                or int(entry.get("updated_at") or 0) != new_updated_at
            ):
                synced = dict(entry)
                synced["title"] = new_title
                synced["subtitle"] = new_subtitle
                synced["payload"] = new_payload
                synced["updated_at"] = new_updated_at
                try:
                    vault_store.put_entry(synced)
                except VaultLockedError:
                    pass
            try:
                from sanctuary import state as sanctuary_state
                from sebile import runner as prog_runner

                active_runner = getattr(sanctuary_state, "runner", None)
                if active_runner is not None and isinstance(getattr(active_runner, "_sys_prompt_cache", None), dict):
                    active_runner._sys_prompt_cache.clear()
                updated_name = str(target.get("name") or "").strip()
                if updated_name and hasattr(prog_runner, "_update_program_references"):
                    prog_runner._update_program_references(prog_id, prog_id, updated_name)
                if hasattr(prog_runner, "broadcast_status"):
                    prog_runner.broadcast_status()
            except Exception:
                pass
            return

        if eid.startswith("codex:journal:"):
            blocks = entry.get("blocks") or []
            content = (
                str(blocks[0]["text"])
                if (blocks and isinstance(blocks[0], dict) and "text" in blocks[0])
                else str(payload.get("content") or entry.get("title") or "")
            ).strip()[:300]
            kps = [str(k).strip().lower() for k in (entry.get("keyphrases") or payload.get("keyphrases") or ()) if str(k).strip()]
            new_payload = dict(payload)
            changed = False
            if new_payload.get("content") != content:
                new_payload["content"] = content
                changed = True
            if new_payload.get("keyphrases") != kps:
                new_payload["keyphrases"] = kps
                changed = True
            if changed:
                synced = dict(entry)
                synced["payload"] = new_payload
                vault_store.put_entry(synced)
            return

        if eid.startswith("codex:quest:"):
            blocks = entry.get("blocks") or []
            obj_blk = next((b for b in blocks if isinstance(b, dict) and b.get("id") == "obj"), None)
            new_objectives = None
            if obj_blk is not None:
                new_objectives = [
                    line[2:].strip() if line.startswith("- ") else line.strip()
                    for line in str(obj_blk.get("text") or "").splitlines()
                    if line.strip()
                ]
            new_payload = dict(payload)
            changed = False
            if entry.get("title") and new_payload.get("title") != str(entry["title"]):
                new_payload["title"] = str(entry["title"])
                changed = True
            if new_objectives is not None and new_payload.get("objectives") != new_objectives:
                new_payload["objectives"] = new_objectives
                changed = True
            if changed:
                synced = dict(entry)
                synced["payload"] = new_payload
                vault_store.put_entry(synced)
            return

        if eid.startswith("codex:lore_entry:"):
            parts = eid.split(":", 3)
            if len(parts) < 4:
                return
            prog_id, rest = parts[2], parts[3]
            if "_" not in rest:
                return
            slug_part, idx_str = rest.rsplit("_", 1)
            try:
                target_idx = int(idx_str)
            except ValueError:
                return
            blocks = entry.get("blocks") or []
            content_blk = next((b for b in blocks if isinstance(b, dict) and b.get("id") == "content"), None)
            if content_blk is None and blocks and isinstance(blocks[0], dict):
                content_blk = blocks[0]
            new_content = str(content_blk.get("text") or "") if content_blk else None
            new_keys = [str(k).strip() for k in (entry.get("keyphrases") or payload.get("keys") or ()) if str(k).strip()]
            source_name = str(payload.get("source") or "")
            if source_name == "__card__" or slug_part == "card":
                card_path = os.path.join(_programs_dir(), prog_id, f"{prog_id}.json")
                if os.path.isfile(card_path):
                    with open(card_path, "r", encoding="utf-8") as f:
                        raw = json.load(f)
                    cb = (raw.get("data") or raw).get("character_book")
                    raw_entries = cb.get("entries") if isinstance(cb, dict) else None
                    if isinstance(raw_entries, list) and 0 <= target_idx < len(raw_entries):
                        item = raw_entries[target_idx]
                        if entry.get("title"):
                            item["comment" if "comment" in item else "name"] = str(entry["title"])
                        if new_content is not None:
                            item["content"] = new_content
                        if new_keys:
                            item["keys"] = new_keys
                        tmp_path = f"{card_path}.tmp"
                        with open(tmp_path, "w", encoding="utf-8") as f:
                            json.dump(raw, f, indent=2, ensure_ascii=False)
                            f.flush()
                            os.fsync(f.fileno())
                        os.replace(tmp_path, card_path)
            elif source_name:
                from sanctuary.tools import lorebook

                book = lorebook.get_lorebook(prog_id, source_name, _programs_dir())
                raw_entries = book.get("entries") if isinstance(book, dict) else None
                entry_list = list(raw_entries.values()) if isinstance(raw_entries, dict) else raw_entries
                if isinstance(entry_list, list) and 0 <= target_idx < len(entry_list):
                    item = entry_list[target_idx]
                    if entry.get("title"):
                        item["comment" if "comment" in item else "name"] = str(entry["title"])
                    if new_content is not None:
                        item["content"] = new_content
                    if new_keys:
                        item["keys"] = new_keys
                    lorebook.import_lorebook(prog_id, book, source_name, _programs_dir())

    def delete_entry(self, entry_id: str) -> bool:
        return False


_OPAK_CACHE: tuple[str, int, dict[str, Any]] | None = None


def sync_program_card_to_codex(prog_id: str) -> None:
    """Upsert a Sanctuary program card as a primary Codex entry, clearing any prior tombstone."""
    pid = str(prog_id or "").strip()
    if not pid:
        return
    # Clear stale deletion tombstones first (safe even if vault is currently locked).
    vault_store.clear_deletion_tombstones_for_program(pid)
    adapter = SanctuaryAdapter()
    projected = adapter.get_entry(f"codex:program_card:{pid}")
    if projected is not None:
        try:
            existing = vault_store.get_entry(projected["id"])
            if existing is not None:
                merged = dict(existing)
                for key in ("title", "subtitle", "tags", "hero_image", "updated_at"):
                    if key in projected and projected[key] is not None:
                        merged[key] = projected[key]
                p_blocks = projected.get("blocks") if isinstance(projected.get("blocks"), list) else []
                e_blocks = existing.get("blocks") if isinstance(existing.get("blocks"), list) else []
                if p_blocks:
                    p_by_id = {b["id"]: b for b in p_blocks if isinstance(b, dict) and b.get("id")}
                    extra_blocks = [
                        blk
                        for blk in e_blocks
                        if isinstance(blk, dict) and not blk.get("locked") and blk.get("id") not in p_by_id
                    ]
                    merged["blocks"] = [dict(b) for b in p_blocks] + extra_blocks
                if isinstance(projected.get("payload"), dict):
                    merged["payload"] = {**(existing.get("payload") or {}), **projected["payload"]}
                saved = vault_store.put_entry(merged)
            else:
                saved = vault_store.put_entry(dict(projected))
            codex_graph.upsert_entry(saved)
        except VaultLockedError:
            pass
    invalidate_codex_cache()


def rename_program_codex_data(old_id: str, new_id: str, new_name: str | None = None) -> None:
    """Migrate Codex program_card and child entries when a program is renamed."""
    old_pid = str(old_id or "").strip()
    new_pid = str(new_id or "").strip()
    if not new_pid:
        return
    vault_store.clear_deletion_tombstones_for_program(new_pid)
    if not old_pid or old_pid == new_pid:
        sync_program_card_to_codex(new_pid)
        return

    old_card_id = f"codex:program_card:{old_pid}"
    new_card_id = f"codex:program_card:{new_pid}"
    try:
        old_card = vault_store.get_entry(old_card_id)
        if old_card is not None and vault_store.get_entry(new_card_id) is None:
            migrated_card = dict(old_card)
            migrated_card["id"] = new_card_id
            if new_name:
                migrated_card["title"] = str(new_name).strip()
            migrated_payload = dict(old_card.get("payload") or {})
            migrated_payload["program_id"] = new_pid
            if new_name:
                migrated_payload["name"] = str(new_name).strip()
            migrated_card["payload"] = migrated_payload
            migrated_card["visibility"] = _program_vis(new_pid)
            saved_new = vault_store.put_entry(migrated_card)
            codex_graph.upsert_entry(saved_new)

        if vault_store.has_entry(old_card_id):
            vault_store.delete_entry(old_card_id, record_tombstone=True)
            codex_graph.remove_entry(old_card_id)

        old_prefixes = (
            (f"codex:session:{old_pid}:", f"codex:session:{new_pid}:"),
            (f"codex:lorebook:{old_pid}:", f"codex:lorebook:{new_pid}:"),
            (f"codex:quest:{old_pid}:", f"codex:quest:{new_pid}:"),
            (f"codex:databank_doc:{old_pid}:", f"codex:databank_doc:{new_pid}:"),
        )
        for header in vault_store.list_entry_headers():
            hid = str(header.get("id") or "")
            is_child = header.get("parent_id") == old_card_id or any(hid.startswith(p) for p, _ in old_prefixes)
            if not is_child:
                continue
            entry = vault_store.get_entry(hid)
            if entry is None:
                continue
            next_id = hid
            for old_p, new_p in old_prefixes:
                if hid.startswith(old_p):
                    next_id = new_p + hid[len(old_p) :]
                    break
            updated = dict(entry)
            updated["id"] = next_id
            if updated.get("parent_id") == old_card_id:
                updated["parent_id"] = new_card_id
            payload = dict(updated.get("payload") or {})
            if payload.get("program_id") == old_pid:
                payload["program_id"] = new_pid
            updated["payload"] = payload
            vis = list(updated.get("visibility") or [])
            updated["visibility"] = [
                f"program:{new_pid}" if v == f"program:{old_pid}" else v
                for v in vis
            ] or _program_vis(new_pid)
            saved_child = vault_store.put_entry(updated)
            codex_graph.upsert_entry(saved_child)
            if next_id != hid:
                vault_store.delete_entry(hid, record_tombstone=True)
                codex_graph.remove_entry(hid)
    except VaultLockedError:
        pass
    sync_program_card_to_codex(new_pid)


def _default_oasis_catalog() -> dict[str, Any]:
    global _OPAK_CACHE
    import struct
    from oasis.routes.oasis import OPAK_PATH, _read_opak_payload

    if OPAK_PATH.is_file():
        st = OPAK_PATH.stat()
        key = (str(OPAK_PATH), st.st_mtime_ns)
        if _OPAK_CACHE is not None and _OPAK_CACHE[0] == key[0] and _OPAK_CACHE[1] == key[1]:
            return _OPAK_CACHE[2]
        raw = OPAK_PATH.read_bytes()
        if len(raw) >= 44 and raw[:4] == b"OPAK":
            body_len = struct.unpack_from("<I", raw, 40)[0]
            parsed = json.loads(raw[44 : 44 + body_len].decode("utf-8"))
            catalog = {
                "records": [r for r in (parsed.get("records") or ()) if not r.get("deleted")],
                "scripts": parsed.get("scripts") or [],
            }
            _OPAK_CACHE = (key[0], key[1], catalog)
            return catalog
    payload = _read_opak_payload()
    return {
        "records": [r for r in (payload.get("records") or ()) if not r.get("deleted")],
        "scripts": payload.get("scripts") or [],
    }


def _staging_records_dir() -> Path:
    return Path(OASIS_DIR) / "plugins" / "staging.oesl" / "records"


class OasisAdapter:
    """Projects Oasis CK forms and Rhai scripts, and exports public articles/maps to staging.oesl."""

    def __init__(self, catalog_fn=None, staging_records_dir: Path | None = None) -> None:
        self._catalog_fn = catalog_fn or _default_oasis_catalog
        self._staging_records_dir = staging_records_dir

    def _records_dir(self) -> Path:
        return self._staging_records_dir or _staging_records_dir()

    def list_entries(self) -> list[dict[str, Any]]:
        try:
            catalog = self._catalog_fn() or {}
        except Exception:
            return []
        try:
            from oasis.routes.oasis import staging_override_relpath
        except Exception:
            staging_override_relpath = None

        entries: list[dict[str, Any]] = []
        for rec in catalog.get("records") or ():
            eid = str(rec.get("editor_id") or "").strip()
            if not eid:
                continue
            rtype = str(rec.get("record_type") or "Item")
            data = rec.get("data") if isinstance(rec.get("data"), dict) else {}
            rec_payload = dict(rec)
            if callable(staging_override_relpath) and not rec_payload.get("staging_file"):
                try:
                    rec_payload["staging_file"] = staging_override_relpath(eid, rtype)
                except ValueError:
                    rec_payload["staging_file"] = f"records/{rtype.lower()}/{eid}.yaml"
            entries.append({
                "id": f"codex:oasis_form:{eid}",
                "kind": "oasis_form",
                "domain": "oasis",
                "parent_id": None,
                "sort_order": 0,
                "title": str(data.get("display_name") or data.get("clip_name") or rec.get("name") or rec.get("title") or eid),
                "subtitle": rtype,
                "hero_image": "",
                "tags": [rtype.lower()],
                "keyphrases": [eid],
                "properties": {},
                "visibility": ["public"],
                "source_ref": {"adapter": "oasis_form", "native_id": eid},
                "payload": rec_payload,
                "blocks": [],
                "updated_at": 0,
            })

        for scr in catalog.get("scripts") or ():
            hdr = scr.get("header") if isinstance(scr.get("header"), dict) else {}
            sid = str(hdr.get("id") or scr.get("id") or "").strip()
            if not sid:
                continue
            disp = str(hdr.get("display_name") or sid)
            entries.append({
                "id": f"codex:oasis_script:{sid}",
                "kind": "oasis_script",
                "domain": "oasis",
                "parent_id": None,
                "sort_order": 0,
                "title": disp,
                "subtitle": str(scr.get("rel_path") or ""),
                "hero_image": "",
                "tags": ["rhai"],
                "keyphrases": [sid],
                "properties": {},
                "visibility": ["public"],
                "source_ref": {"adapter": "oasis_script", "native_id": sid},
                "payload": dict(scr),
                "blocks": [],
                "updated_at": 0,
            })
        return entries

    def _export_path(self, entry: dict[str, Any]) -> Path:
        kind = entry.get("kind")
        subdir = "maps" if kind == "map" else "articles"
        raw_id = str(entry.get("id") or "")
        tail = raw_id.split(":")[-1] if ":" in raw_id else raw_id
        return self._records_dir() / subdir / f"{_safe_slug(tail)}.yaml"

    def put_entry(self, entry: dict[str, Any]) -> None:
        kind = entry.get("kind")
        if kind not in ("article", "map"):
            return
        vis = entry.get("visibility") or []
        payload = entry.get("payload") or {}
        if "public" not in vis:
            return
        if entry.get("domain") != "oasis" and not payload.get("export_to_oasis"):
            return

        # Strip every non-public block, pin, node, or edge before writing to staging.oesl
        public_copy = filter_for_principal(entry, "player:__oasis_public__")
        if public_copy is None:
            return
        doc: dict[str, Any] = {
            "id": public_copy["id"],
            "kind": kind,
            "title": public_copy.get("title", ""),
            "subtitle": public_copy.get("subtitle", ""),
            "tags": public_copy.get("tags", []),
            "blocks": public_copy.get("blocks", []),
        }
        if kind == "map":
            pub_payload = public_copy.get("payload") or {}
            doc["pins"] = pub_payload.get("pins", [])
            if pub_payload.get("tiles_url"):
                doc["tiles_url"] = pub_payload["tiles_url"]
        out_path = self._export_path(public_copy)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True), encoding="utf-8")

    def delete_entry(self, entry_id: str) -> bool:
        for subdir in ("articles", "maps"):
            tail = entry_id.split(":")[-1] if ":" in entry_id else entry_id
            candidate = self._records_dir() / subdir / f"{_safe_slug(tail)}.yaml"
            if candidate.is_file():
                candidate.unlink()
                return True
        return False


class SebileArtifactAdapter:
    """Projects active Sebile working artifacts into Codex and writes block edits back to disk."""

    def list_entries(self) -> list[dict[str, Any]]:
        from sebile.artifacts import list_codex_artifacts

        return list_codex_artifacts()

    def get_entry(self, entry_id: str) -> dict[str, Any] | None:
        if not str(entry_id or "").startswith("codex:artifact:"):
            return None
        from sebile.artifacts import get_codex_artifact

        return get_codex_artifact(entry_id)

    def put_entry(self, entry: dict[str, Any]) -> None:
        if not str(entry.get("id") or "").startswith("codex:artifact:"):
            return
        from sebile.artifacts import write_codex_artifact_edit

        write_codex_artifact_edit(entry)

    def delete_entry(self, entry_id: str) -> bool:
        if not str(entry_id or "").startswith("codex:artifact:"):
            return False
        from sebile.artifacts import delete_codex_artifact

        return delete_codex_artifact(entry_id)


def register_all_adapters() -> None:
    """Register all 5 domain adapters with shell.codex."""
    register_adapter_provider("browser", BrowserAdapter())
    register_adapter_provider("fediverse", FediverseAdapter())
    register_adapter_provider("sanctuary", SanctuaryAdapter())
    register_adapter_provider("oasis", OasisAdapter())
    register_adapter_provider("sebile", SebileArtifactAdapter())
