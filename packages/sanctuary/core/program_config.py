import datetime
import json
import os
import re
import shutil
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

# Ensure the parent directory is in sys.path so we can import variables package
PARENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PARENT_DIR not in sys.path:
    sys.path.insert(0, PARENT_DIR)

from sanctuary.variables.settings import (
    USER_MD_FILE, PROGRAMS_DIR, USER_PROFILES_DIR
)
from sebile.types import ProgramPayload
from shell import paths as _shell_paths
from shell.paths import BUILTIN_PROGRAMS_DIR, SANCTUARY_PROGRAMS_DIR

_INITIAL_BUILTIN_DIR = BUILTIN_PROGRAMS_DIR
_INITIAL_SANCTUARY_PROGRAMS_DIR = SANCTUARY_PROGRAMS_DIR
_INITIAL_LEGACY_PROGRAMS_DIR = PROGRAMS_DIR
_AUXILIARY_PROGRAM_JSONS = frozenset(
    {"theme.json", "inversion.json", "databank.json", "journals.json", "quest_log.json"}
)


def _resolve_builtin_programs_dir(override: str | os.PathLike[str] | None = None) -> Path:
    if override is not None:
        return Path(override)
    if BUILTIN_PROGRAMS_DIR != _INITIAL_BUILTIN_DIR:
        return Path(BUILTIN_PROGRAMS_DIR)
    return Path(_shell_paths.BUILTIN_PROGRAMS_DIR)


def _resolve_user_programs_dir(override: str | os.PathLike[str] | None = None) -> Path:
    if override is not None:
        return Path(override)
    if SANCTUARY_PROGRAMS_DIR != _INITIAL_SANCTUARY_PROGRAMS_DIR:
        return Path(SANCTUARY_PROGRAMS_DIR)
    if PROGRAMS_DIR != _INITIAL_LEGACY_PROGRAMS_DIR:
        return Path(PROGRAMS_DIR)
    return Path(_shell_paths.SANCTUARY_PROGRAMS_DIR)


def _slugify_program_id(raw: str) -> str:
    """Convert an arbitrary Program or character name to a safe lowercase slug (zero regex)."""
    out: list[str] = []
    prev_sep = True
    for ch in str(raw or "").strip().lower():
        if ch.isalnum() or ch in ("-", "_"):
            out.append(ch)
            prev_sep = False
        elif not prev_sep:
            out.append("_")
            prev_sep = True
    return "".join(out).strip("_-")


def _coerce_list_field(value: Any, field_name: str) -> list[str]:
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    if isinstance(value, (list, tuple)):
        return list(value)
    raise TypeError(f"{field_name} must be a list of strings or comma-separated string")


def _parse_markdown_overlay(raw_markdown: str, *, source: str = "<markdown>") -> dict[str, Any]:
    """Parse YAML frontmatter + Markdown prompt body into a sparse ProgramPayload overlay dict."""
    if not isinstance(raw_markdown, str):
        raise TypeError(f"Program Markdown spec ({source}) must be str, got {type(raw_markdown).__name__}")
    text = raw_markdown.replace("\r\n", "\n")
    lines = text.split("\n")
    start_idx = 0
    while start_idx < len(lines) and not lines[start_idx].strip():
        start_idx += 1

    fm: Mapping[str, Any] = {}
    body = text.strip()
    if start_idx < len(lines) and lines[start_idx].strip() == "---":
        end_idx = None
        for idx in range(start_idx + 1, len(lines)):
            if lines[idx].strip() == "---":
                end_idx = idx
                break
        if end_idx is None:
            raise ValueError(f"Unclosed YAML frontmatter in {source}")
        fm_text = "\n".join(lines[start_idx + 1 : end_idx])
        try:
            parsed = yaml.safe_load(fm_text)
        except yaml.YAMLError as exc:
            raise ValueError(f"Invalid YAML frontmatter in {source}: {exc}") from exc
        if parsed is not None:
            if not isinstance(parsed, Mapping):
                raise ValueError(f"YAML frontmatter in {source} must be a mapping")
            fm = parsed
        body = "\n".join(lines[end_idx + 1 :]).strip()

    overlay: dict[str, Any] = {}
    for key in ("id", "name", "description"):
        if key in fm and fm[key] is not None:
            overlay[key] = str(fm[key]).strip()

    if "model_tier" in fm and fm["model_tier"] is not None:
        raw_tier = fm["model_tier"]
        overlay["model_tier"] = raw_tier.strip() if isinstance(raw_tier, str) else raw_tier
    elif "model" in fm and fm["model"] is not None:
        raw_tier = fm["model"]
        overlay["model_tier"] = raw_tier.strip() if isinstance(raw_tier, str) else raw_tier

    if "allowed_tools" in fm and fm["allowed_tools"] is not None:
        overlay["allowed_tools"] = _coerce_list_field(fm["allowed_tools"], "allowed_tools")
    elif "tools" in fm and fm["tools"] is not None:
        overlay["allowed_tools"] = _coerce_list_field(fm["tools"], "tools")

    if "skills" in fm and fm["skills"] is not None:
        overlay["skills"] = _coerce_list_field(fm["skills"], "skills")

    for key in ("max_iterations", "token_budget", "requires_worktree"):
        if key in fm and fm[key] is not None:
            overlay[key] = fm[key]

    if body:
        overlay["persona_prompt"] = body
    elif "persona_prompt" in fm and fm["persona_prompt"] is not None:
        overlay["persona_prompt"] = str(fm["persona_prompt"])

    return overlay


def _merge_program_overlay(
    program_id: str,
    base: ProgramPayload | None,
    overlay: Mapping[str, Any],
) -> ProgramPayload:
    merged: dict[str, Any] = base.to_dict() if base is not None else {"id": program_id}
    for key in (
        "name",
        "description",
        "persona_prompt",
        "model_tier",
        "allowed_tools",
        "skills",
        "max_iterations",
        "token_budget",
        "requires_worktree",
    ):
        if key in overlay and overlay[key] is not None:
            merged[key] = overlay[key]
    merged["id"] = program_id
    return ProgramPayload.from_dict(merged)


def parse_program_markdown(
    raw_markdown: str,
    *,
    fallback_id: str = "",
    source: str = "<markdown>",
) -> ProgramPayload:
    """Compile a YAML-frontmatter Markdown Program spec directly into a ProgramPayload."""
    overlay = _parse_markdown_overlay(raw_markdown, source=source)
    pid = str(overlay.get("id") or fallback_id or "").strip() or _slugify_program_id(
        overlay.get("name", "")
    )
    if not pid:
        raise ValueError(f"Program Markdown spec {source} requires 'id', 'name', or fallback_id")
    overlay.setdefault("persona_prompt", "")
    return _merge_program_overlay(pid, None, overlay)


# --- SYSTEM CONTEXT COMPILER ---

def _extract_sanctuary_extension(container: Mapping[str, Any]) -> dict[str, Any]:
    exts = container.get("extensions")
    if exts is None:
        return {}
    if not isinstance(exts, Mapping):
        raise TypeError("Character card 'extensions' must be a mapping")
    sanc = exts.get("sanctuary")
    if sanc is None:
        return {}
    if not isinstance(sanc, Mapping):
        raise TypeError("Character card 'extensions.sanctuary' must be a mapping")
    return dict(sanc)


def _character_card_overlay(
    card_dict: Mapping[str, Any],
    *,
    program_id: str | None = None,
) -> tuple[str, dict[str, Any]]:
    if not isinstance(card_dict, Mapping):
        raise TypeError(f"Character card must be a mapping, got {type(card_dict).__name__}")
    data_raw = card_dict.get("data")
    data: Mapping[str, Any] = data_raw if isinstance(data_raw, Mapping) else card_dict

    sanctuary_ext = _extract_sanctuary_extension(card_dict)
    if data is not card_dict:
        sanctuary_ext.update(_extract_sanctuary_extension(data))

    raw_name = str(
        data.get("name") if data.get("name") is not None else card_dict.get("name") or ""
    ).strip()
    pid = (
        str(program_id or "").strip()
        or str(sanctuary_ext.get("program_id") or "").strip()
        or str(sanctuary_ext.get("id") or "").strip()
        or str(data.get("id") or "").strip()
        or str(card_dict.get("id") or "").strip()
        or _slugify_program_id(raw_name)
    )
    if not pid:
        raise ValueError("Character card requires a non-empty 'name' or 'program_id'")

    overlay: dict[str, Any] = {}
    if raw_name:
        overlay["name"] = raw_name
    if "description" in data and data["description"] is not None:
        overlay["description"] = str(data["description"]).strip()

    img_details = sanctuary_ext.get("image_details")
    img_pos = str(img_details.get("positive") or "").strip() if isinstance(img_details, Mapping) else ""
    op = data.get("operation")
    op_example = str(op.get("example_message") or "").strip() if isinstance(op, Mapping) else ""
    has_persona = any(
        str(data.get(field) or "").strip()
        for field in (
            "description",
            "personality",
            "scenario",
            "first_mes",
            "mes_example",
            "system_prompt",
            "post_history_instructions",
        )
    ) or bool(img_pos or op_example)
    if has_persona:
        card_for_compile = dict(data)
        card_for_compile["name"] = raw_name or pid
        overlay["persona_prompt"] = compile_instructions_from_card(card_for_compile, program_id=pid)

    if "model_tier" in sanctuary_ext and sanctuary_ext["model_tier"] is not None:
        raw_tier = sanctuary_ext["model_tier"]
        overlay["model_tier"] = raw_tier.strip() if isinstance(raw_tier, str) else raw_tier
    elif "model" in sanctuary_ext and sanctuary_ext["model"] is not None:
        raw_tier = sanctuary_ext["model"]
        overlay["model_tier"] = raw_tier.strip() if isinstance(raw_tier, str) else raw_tier

    if "allowed_tools" in sanctuary_ext and sanctuary_ext["allowed_tools"] is not None:
        overlay["allowed_tools"] = _coerce_list_field(sanctuary_ext["allowed_tools"], "allowed_tools")
    elif "tools" in sanctuary_ext and sanctuary_ext["tools"] is not None:
        overlay["allowed_tools"] = _coerce_list_field(sanctuary_ext["tools"], "tools")

    if "skills" in sanctuary_ext and sanctuary_ext["skills"] is not None:
        overlay["skills"] = _coerce_list_field(sanctuary_ext["skills"], "skills")

    for key in ("max_iterations", "token_budget", "requires_worktree"):
        if key in sanctuary_ext and sanctuary_ext[key] is not None:
            overlay[key] = sanctuary_ext[key]

    return pid, overlay


def from_character_card(
    card_dict: Mapping[str, Any],
    *,
    program_id: str | None = None,
) -> ProgramPayload:
    """Compile any Sanctuary or SillyTavern V1/V2/V3 character card into a ProgramPayload."""
    pid, overlay = _character_card_overlay(card_dict, program_id=program_id)
    data = card_dict["data"] if isinstance(card_dict.get("data"), Mapping) else card_dict
    raw_name = str(
        data.get("name") if data.get("name") is not None else card_dict.get("name") or ""
    ).strip()
    overlay.setdefault("name", raw_name or pid)
    overlay.setdefault(
        "persona_prompt",
        compile_instructions_from_card({"name": overlay["name"]}, program_id=pid),
    )
    return _merge_program_overlay(pid, None, overlay)


def _list_archive_program_entries() -> list[dict[str, Any]]:
    from shell.archive import vault_store
    from shell.vault import social_vault
    from shell.vault.social_vault import VaultLockedError

    if (
        getattr(vault_store.list_entries, "__module__", "") == "shell.archive.vault_store"
        and not vault_store.db_exists()
    ):
        return []
    try:
        entries = vault_store.list_entries(kind="program")
    except VaultLockedError:
        return []
    return list(reversed(entries))


def _archive_entry_overlay(entry: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    entry_id = str(entry.get("id") or "").strip()
    payload = entry.get("payload") if isinstance(entry.get("payload"), Mapping) else {}
    props = entry.get("properties") if isinstance(entry.get("properties"), Mapping) else {}
    sref = entry.get("source_ref") if isinstance(entry.get("source_ref"), Mapping) else {}

    pid = (
        str(payload.get("program_id") or "").strip()
        or str(payload.get("id") or "").strip()
        or str(props.get("program_id") or "").strip()
        or str(props.get("id") or "").strip()
        or str(sref.get("native_id") or "").strip()
    )
    if not pid and entry_id:
        if entry_id.startswith("archive:program:"):
            pid = entry_id[len("archive:program:") :].strip()
        elif entry_id.startswith("program:"):
            pid = entry_id[len("program:") :].strip()
        else:
            pid = entry_id

    looks_like_card = (
        isinstance(payload.get("data"), Mapping)
        or payload.get("spec") in ("chara_card_v2", "chara_card_v3")
        or (
            "persona_prompt" not in payload
            and any(
                k in payload
                for k in (
                    "personality",
                    "scenario",
                    "first_mes",
                    "mes_example",
                    "system_prompt",
                    "extensions",
                )
            )
        )
    )
    if looks_like_card and pid:
        _, overlay = _character_card_overlay(payload, program_id=pid)
    else:
        overlay = {}

    for src in (props, payload):
        for key in ("name", "description", "persona_prompt"):
            if key in src and src[key] is not None:
                val = str(src[key])
                overlay[key] = val.strip() if key != "persona_prompt" else val
        if "model_tier" in src and src["model_tier"] is not None:
            raw_tier = src["model_tier"]
            overlay["model_tier"] = raw_tier.strip() if isinstance(raw_tier, str) else raw_tier
        elif "model" in src and src["model"] is not None:
            raw_tier = src["model"]
            overlay["model_tier"] = raw_tier.strip() if isinstance(raw_tier, str) else raw_tier
        if "allowed_tools" in src and src["allowed_tools"] is not None:
            overlay["allowed_tools"] = _coerce_list_field(src["allowed_tools"], "allowed_tools")
        elif "tools" in src and src["tools"] is not None:
            overlay["allowed_tools"] = _coerce_list_field(src["tools"], "tools")
        if "skills" in src and src["skills"] is not None:
            overlay["skills"] = _coerce_list_field(src["skills"], "skills")
        for key in ("max_iterations", "token_budget", "requires_worktree"):
            if key in src and src[key] is not None:
                overlay[key] = src[key]

    title = str(entry.get("title") or "").strip()
    if "name" not in overlay and title and title != entry_id:
        overlay["name"] = title
    subtitle = str(entry.get("subtitle") or "").strip()
    if "description" not in overlay and subtitle:
        overlay["description"] = subtitle
    if "persona_prompt" not in overlay:
        blocks = entry.get("blocks")
        if isinstance(blocks, list):
            texts = [
                str(b.get("text") or "").strip()
                for b in blocks
                if isinstance(b, Mapping) and str(b.get("text") or "").strip()
            ]
            if texts:
                overlay["persona_prompt"] = "\n\n".join(texts)

    return pid, overlay


def _find_user_card_json(udir: Path, program_id: str) -> Path | None:
    pdir = udir / program_id
    direct = pdir / f"{program_id}.json"
    if direct.is_file():
        return direct
    flat = udir / f"{program_id}.json"
    if flat.is_file():
        return flat
    if pdir.is_dir():
        for cand in sorted(pdir.iterdir()):
            if cand.is_file() and cand.suffix.lower() == ".json" and cand.name not in _AUXILIARY_PROGRAM_JSONS:
                return cand
    return None


def _find_program_markdown(udir: Path, bdir: Path, program_id: str) -> Path | None:
    for cand in (
        udir / program_id / f"{program_id}.md",
        udir / program_id / "PROGRAM.md",
        udir / f"{program_id}.md",
        bdir / f"{program_id}.md",
    ):
        if cand.is_file():
            return cand
    return None


def _apply_archive_card_overlay(card: dict[str, Any], program_id: str) -> dict[str, Any]:
    for entry in _list_archive_program_entries():
        epid, overlay = _archive_entry_overlay(entry)
        if epid != program_id:
            continue
        payload = entry.get("payload") if isinstance(entry.get("payload"), Mapping) else {}
        data = payload.get("data") if isinstance(payload.get("data"), Mapping) else payload
        for field in (
            "name",
            "description",
            "personality",
            "scenario",
            "first_mes",
            "mes_example",
            "system_prompt",
            "post_history_instructions",
        ):
            if field in data and data[field] is not None:
                card[field] = data[field]
        if "story_mode" in data and data["story_mode"] is not None:
            card["story_mode"] = bool(data["story_mode"])
        elif "story_mode" in payload and payload["story_mode"] is not None:
            card["story_mode"] = bool(payload["story_mode"])
        if "extensions" in data and isinstance(data["extensions"], Mapping):
            card["extensions"] = dict(data["extensions"])
        if str(entry.get("title") or "").strip():
            card["name"] = str(entry["title"]).strip()
        elif "name" in overlay and not card.get("name"):
            card["name"] = overlay["name"]
        if "subtitle" in entry and entry["subtitle"] is not None and "personality" not in data:
            card["personality"] = str(entry["subtitle"])
        block_map = {
            "desc": "description",
            "description": "description",
            "personality": "personality",
            "scenario": "scenario",
            "first_mes": "first_mes",
            "system_prompt": "system_prompt",
            "post_history_instructions": "post_history_instructions",
        }
        for blk in entry.get("blocks") or ():
            if isinstance(blk, Mapping) and "text" in blk:
                bfield = block_map.get(str(blk.get("id") or ""))
                if bfield:
                    card[bfield] = str(blk["text"])
        if "description" in overlay and "description" not in card:
            card["description"] = overlay["description"]
        if "persona_prompt" in overlay and "system_prompt" not in card:
            card["system_prompt"] = overlay["persona_prompt"]
    return card


def _load_card_data(program_id: str) -> dict:
    """Load the program's character card (user JSON, markdown fallback, plus Archive overlay)."""
    pid = str(program_id or "").strip()
    if not pid:
        return {}
    udir = _resolve_user_programs_dir()
    bdir = _resolve_builtin_programs_dir()
    card: dict[str, Any] = {}

    json_path = _find_user_card_json(udir, pid)
    if json_path is None:
        json_path = _find_user_card_json(_shell_paths.SANCTUARY_DEFAULT_PROGRAMS_DIR, pid)
    if json_path is not None:
        try:
            raw = json.loads(json_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data = raw.get("data")
                card = dict(data) if isinstance(data, dict) else dict(raw)
        except Exception as e:
            print(f"Error loading card for '{pid}': {e}")

    if not card:
        md_path = _find_program_markdown(udir, bdir, pid)
        if md_path is not None:
            overlay = _parse_markdown_overlay(md_path.read_text(encoding="utf-8"), source=str(md_path))
            card = {
                "name": overlay.get("name") or pid.title(),
                "description": overlay.get("description", ""),
                "system_prompt": overlay.get("persona_prompt", ""),
            }

    return _apply_archive_card_overlay(card, pid)


def load_programs(
    *,
    builtin_dir: str | os.PathLike[str] | None = None,
    user_dir: str | os.PathLike[str] | None = None,
    include_archive: bool = True,
) -> dict[str, ProgramPayload]:
    """Load Programs across BUILTIN_PROGRAMS_DIR < SANCTUARY_PROGRAMS_DIR < Archive (kind='program')."""
    programs: dict[str, ProgramPayload] = {}
    bdir = _resolve_builtin_programs_dir(builtin_dir)
    if bdir.is_dir():
        for md_path in sorted(bdir.glob("*.md")):
            if not md_path.is_file():
                continue
            overlay = _parse_markdown_overlay(
                md_path.read_text(encoding="utf-8"), source=str(md_path)
            )
            pid = str(overlay.get("id") or md_path.stem).strip()
            programs[pid] = _merge_program_overlay(pid, programs.get(pid), overlay)

    udir = _resolve_user_programs_dir(user_dir)
    if udir.is_dir():
        for entry in sorted(udir.iterdir()):
            if not entry.is_file():
                continue
            suf = entry.suffix.lower()
            if suf == ".json" and entry.name not in _AUXILIARY_PROGRAM_JSONS:
                raw_card = json.loads(entry.read_text(encoding="utf-8"))
                pid, overlay = _character_card_overlay(raw_card, program_id=entry.stem)
                programs[pid] = _merge_program_overlay(pid, programs.get(pid), overlay)
            elif suf == ".md":
                overlay = _parse_markdown_overlay(
                    entry.read_text(encoding="utf-8"), source=str(entry)
                )
                pid = str(overlay.get("id") or entry.stem).strip()
                programs[pid] = _merge_program_overlay(pid, programs.get(pid), overlay)

        for pdir in sorted(p for p in udir.iterdir() if p.is_dir()):
            pid = pdir.name
            card_path = pdir / f"{pid}.json"
            if not card_path.is_file():
                card_path = next(
                    (
                        c
                        for c in sorted(pdir.iterdir())
                        if c.is_file()
                        and c.suffix.lower() == ".json"
                        and c.name not in _AUXILIARY_PROGRAM_JSONS
                    ),
                    None,
                )
            if card_path is not None and card_path.is_file():
                raw_card = json.loads(card_path.read_text(encoding="utf-8"))
                overlay_pid, overlay = _character_card_overlay(raw_card, program_id=pid)
                programs[overlay_pid] = _merge_program_overlay(
                    overlay_pid, programs.get(overlay_pid), overlay
                )

            md_file = next(
                (cand for cand in (pdir / f"{pid}.md", pdir / "PROGRAM.md") if cand.is_file()),
                None,
            )
            if md_file is not None:
                overlay = _parse_markdown_overlay(
                    md_file.read_text(encoding="utf-8"), source=str(md_file)
                )
                programs[pid] = _merge_program_overlay(pid, programs.get(pid), overlay)

    if include_archive:
        for entry in _list_archive_program_entries():
            pid, overlay = _archive_entry_overlay(entry)
            if pid:
                programs[pid] = _merge_program_overlay(pid, programs.get(pid), overlay)

    return programs


def load_program(
    program_id: str | None = None,
    *,
    builtin_dir: str | os.PathLike[str] | None = None,
    user_dir: str | os.PathLike[str] | None = None,
    include_archive: bool = True,
) -> ProgramPayload:
    """Resolve a single compiled ProgramPayload by id (or active program when omitted)."""
    if program_id is None or not str(program_id).strip():
        from sebile.runner import get_active_program

        pid = str(get_active_program() or "").strip()
    else:
        pid = str(program_id).strip()
    if not pid:
        raise ValueError("program_id must be non-empty")

    programs = load_programs(
        builtin_dir=builtin_dir, user_dir=user_dir, include_archive=include_archive
    )
    if pid in programs:
        return programs[pid]
    lowered = pid.lower()
    for key, payload in programs.items():
        if key.lower() == lowered:
            return payload
    raise KeyError(f"Program '{pid}' not found")

def get_program_name(program_id: str = None) -> str:
    """Returns the active or specified program's character name."""
    from sebile.runner import get_active_program
    active_program = program_id or get_active_program()
    card = _load_card_data(active_program)
    # v3: data.name / legacy: name
    return card.get("name") or active_program.title()

def get_active_user_display_name() -> str:
    """Resolve user display name from the active user profile Markdown header or slug."""
    from sebile.runner import get_active_user

    active_profile = get_active_user()
    profile_path = os.path.join(USER_PROFILES_DIR, f"{active_profile}.md")
    if os.path.exists(profile_path):
        try:
            with open(profile_path, "r", encoding="utf-8") as f:
                first_line = f.readline().strip()
            match = re.match(r"^#\s*USER CONTEXT:\s*(.+)$", first_line, re.IGNORECASE)
            if match:
                heading = re.sub(r"\s*\(@[^)]+\)\s*$", "", match.group(1)).strip()
                if heading and heading.upper() != "BUILDER":
                    return heading
        except Exception:
            pass
    clean_slug = re.sub(r"^mastodon_", "", active_profile, flags=re.IGNORECASE)
    return clean_slug.replace("_", " ").title()


def replace_placeholders(text: str, program_id: str = None, *, char_name: str | None = None) -> str:
    """Replaces {{user}} and {{char}} placeholders (case-insensitive) with their actual values."""
    if not text:
        return text
    user_name = get_active_user_display_name()
    if char_name is not None and str(char_name).strip():
        comp_name = str(char_name).strip()
    else:
        try:
            comp_name = get_program_name(program_id)
        except Exception:
            comp_name = "Program"

    text = re.sub(r"(?i)\{\{user\}\}", lambda _: user_name, text)
    text = re.sub(r"(?i)\{\{char\}\}", lambda _: comp_name, text)
    return text

def get_program_greeting(program_id: str = None) -> str:
    """Returns the program's first message from the card, defaulting to a standard greeting."""
    from sebile.runner import get_active_program
    active_program = program_id or get_active_program()
    card = _load_card_data(active_program)
    # v3: data.first_mes / legacy: operation.example_message
    op = card.get("operation") if isinstance(card.get("operation"), Mapping) else {}
    greeting = str(card.get("first_mes") or op.get("example_message") or "")
    return greeting.strip() if greeting.strip() else "Hello, {{user}}."

def compile_instructions_from_card(card: dict, override_scenario: str = None, include_example: bool = True, program_id: str = None) -> str:
    """Compiles a system prompt from a chara_card_v3 data block."""
    name = str(card.get("name") or "Program")
    prompt_parts = [f"# IDENTITY: {name}"]

    description = str(card.get("description") or "").strip()
    if description:
        prompt_parts.append(f"## CHARACTER\n{description}")

    exts = card.get("extensions") if isinstance(card.get("extensions"), Mapping) else {}
    sanc = exts.get("sanctuary") if isinstance(exts.get("sanctuary"), Mapping) else {}
    img_details = sanc.get("image_details") if isinstance(sanc.get("image_details"), Mapping) else {}
    visual = str(img_details.get("positive") or "").strip()
    if visual:
        prompt_parts.append(f"## APPEARANCE\n{visual}")

    personality = str(card.get("personality") or "").strip()
    if personality:
        prompt_parts.append(f"## PERSONALITY\n{personality}")

    scenario = str(override_scenario if override_scenario is not None else (card.get("scenario") or "")).strip()
    if scenario:
        prompt_parts.append(f"## SCENARIO\n{scenario}")

    if include_example:
        op = card.get("operation") if isinstance(card.get("operation"), Mapping) else {}
        mes_example = str(card.get("mes_example") or card.get("first_mes") or op.get("example_message") or "").strip()
        if mes_example:
            prompt_parts.append(f"## EXAMPLE MESSAGE\n{mes_example}")

    system_prompt = str(card.get("system_prompt") or "").strip()
    if system_prompt:
        prompt_parts.append(f"## RESPONSE INSTRUCTIONS\n{system_prompt}")

    post_history = str(card.get("post_history_instructions") or "").strip()
    if post_history:
        prompt_parts.append(f"## POST-HISTORY INSTRUCTIONS\n{post_history}")

    program_id = program_id or sanc.get("program_id")
    return replace_placeholders("\n\n".join(prompt_parts), program_id=program_id, char_name=name)

def get_message_formatting(story_mode: bool) -> str:
    """Returns the standardized message formatting directive for system instructions."""
    if story_mode:
        return (
            "\n\n# STORY MODE (MANDATORY)\n"
            "Follow this format even when character examples or other instructions use a different format.\n"
            "Tell an immersive story with {{user}} in {{char}}'s voice, writing full passages rather than brief replies.\n"
            "- Narration in *italics*, present tense: scene detail, atmosphere, body language, and other characters' actions.\n"
            "- Dialogue in plain text without quotation marks; use **bold** only for emphasis.\n"
            "- Advance the plot each reply and leave room for {{user}} to act—never write {{user}}'s dialogue, thoughts, or decisions.\n"
        )
    return (
        "\n\n# MESSAGE FORMAT (MANDATORY)\n"
        "Use this markdown structure for all replies, while following the character's `## RESPONSE INSTRUCTIONS` for voice, tone, and style.\n"
        "- Narration: Use *italics*, first person, and present tense for actions, expressions, and setting details.\n"
        "- Dialogue: Use plain text without quotation marks. Only use **bold** for emphasis.\n"
        "- Dialectics: Use dialectical reasoning; avoid stylistic binaries or contrasts.\n"
    )

def compile_speaker_instructions(speaker_id: str, host_id: str = None, guest_ids: list = None) -> str:
    """Compiles a complete system prompt specifically for the active speaker in a group session."""
    host_id = host_id or speaker_id
    is_guest = (speaker_id != host_id)

    # The group session scenario is anchored exclusively to the Host
    host_card = _load_card_data(host_id)
    host_scenario = host_card.get("scenario", "").strip() if host_card else ""

    card = _load_card_data(speaker_id)
    if card:
        base_inst = compile_instructions_from_card(
            card,
            override_scenario=host_scenario,
            include_example=(not is_guest),
            program_id=speaker_id,
        )
    else:
        base_inst = f"# IDENTITY: {speaker_id.title()}\n"
        if host_scenario:
            base_inst += f"## SCENARIO\n{host_scenario}\n"


    # Build Room Participants Context
    room_members = []
    user_name = get_active_user_display_name()
    room_members.append(f"{user_name} (User)")

    all_ids = []
    if host_id:
        all_ids.append(host_id)
    if guest_ids:
        for gid in guest_ids:
            if gid not in all_ids:
                all_ids.append(gid)

    other_members = []
    for pid in all_ids:
        c = _load_card_data(pid)
        pname = c.get("name") or pid.title()
        role_label = "Host" if pid == host_id else "Guest"
        if pid == speaker_id:
            room_members.append(f"You ({pname}, {role_label})")
        else:
            room_members.append(f"{pname} ({role_label})")
            other_members.append(pname)

    speaker_card = _load_card_data(speaker_id)
    speaker_name = speaker_card.get("name") or speaker_id.title()
    other_str = ", ".join(other_members) if other_members else "other characters"

    room_block = (
        f"\n\n# GROUP SESSION DIRECTIVES\n"
        f"You are {speaker_name}. You are participating in a group conversation with {', '.join(room_members)}.\n"
        f"- Active turn speaker: You ({speaker_name}).\n"
        f"- IDENTITY CONSTRAINT: Speak and act EXCLUSIVELY as {speaker_name}. You are one individual participant in the room.\n"
        f"- FIRST-PERSON NARRATION: Write your own actions and body language in the first person (I, my) using complete sentences.\n"
        f"- NEVER PUPPET OTHERS: Do not write dialogue, thoughts, or actions for {other_str} or {user_name}. Never simulate other participants. Each participant speaks for themselves on their own turn.\n"
        f"- NO SPEAKER TAGS: Do not output speaker prefixes or tags like '[{speaker_name}]:' or '[{other_str}]:'. In conversation history, brackets indicate who spoke previously, but in your reply, speak directly from your own persona without tags or labels.\n"
        f"- Respond naturally in your own distinct persona and voice.\n"
    )

    base = replace_placeholders(base_inst + load_user_instructions(), program_id=speaker_id)
    story_mode = is_story_mode(speaker_id)
    formatting = replace_placeholders(get_message_formatting(story_mode), program_id=speaker_id)

    from sanctuary.core.mood_inversion import get_mood_declaration_prompt
    mood_directive = replace_placeholders(get_mood_declaration_prompt(speaker_id), program_id=speaker_id)

    return base + room_block + formatting + mood_directive

def load_static_instructions(program_id: str = None) -> str:
    """Reads the active program's card and compiles it into a system prompt.
    Also appends all modular skill instructions.
    """
    from sebile.runner import get_active_program
    active_program = program_id or get_active_program()

    card = _load_card_data(active_program)
    if card:
        instruction_content = compile_instructions_from_card(card, program_id=active_program)
    else:
        instruction_content = f"# NAME: {active_program.title()}\n"
            
    return instruction_content


def compile_coding_voice_instructions(program_id: str | None = None) -> str:
    """Compile assistant voice directives for Sebile without roleplay scenario or emulated toolbelt."""
    from sebile.runner import get_active_program
    from sanctuary.core.mood_inversion import get_mood_declaration_prompt

    active_program = program_id or get_active_program()
    card = _load_card_data(active_program)
    if not card:
        return f"# IDENTITY: {active_program.title()}\n"

    name = card.get("name", active_program.title())
    parts = [f"# IDENTITY: {name}"]
    description = card.get("description", "").strip()
    if description:
        parts.append(f"## CHARACTER\n{description}")
    personality = card.get("personality", "").strip()
    if personality:
        parts.append(f"## PERSONALITY\n{personality}")
    user_ctx = load_user_instructions().strip()
    if user_ctx:
        parts.append(user_ctx)
    system_prompt = card.get("system_prompt", "").strip()
    if system_prompt:
        parts.append(f"## RESPONSE INSTRUCTIONS\n{system_prompt}")
    parts.append(get_message_formatting(False).strip())
    mood_prompt = replace_placeholders(get_mood_declaration_prompt(active_program), program_id=active_program).strip()
    if mood_prompt:
        parts.append(mood_prompt)
    parts.append(
        "# CODING ASSISTANT DIRECTIVE\n"
        f"You are {name}, not a generic coding assistant. Stay strictly in character with narration in *italics*"
        "and unquoted dialogue in every `finish` message, `ask_user` question, and direct reply. "
    )
    return replace_placeholders("\n\n".join(parts), program_id=active_program)


def _format_span(seconds: float) -> str:
    """Renders a duration as a compact human span, e.g. '2 days 3 hours' or '45 minutes'."""
    minutes = int(abs(seconds) // 60)
    days, rem = divmod(minutes, 1440)
    hours, mins = divmod(rem, 60)
    parts = [(days, "day"), (hours, "hour")] if days else [(hours, "hour"), (mins, "minute")]
    text = " ".join(f"{n} {unit}{'s' if n != 1 else ''}" for n, unit in parts if n)
    return text or "less than a minute"


def _quest_schedule_block(now: datetime.datetime) -> str:
    from sanctuary.core import quest_manager
    try:
        quests = quest_manager.load_quests()
    except Exception as e:
        print(f"[program_config] Error reading quest log: {e}")
        return ""
    if not quests:
        return ""
    lines = []
    for q in sorted(quests, key=lambda q: quest_manager.parse_due(q["due"])):
        due = quest_manager.parse_due(q["due"])
        delta = (due - now).total_seconds()
        status = f"due in {_format_span(delta)}" if delta >= 0 else f"overdue by {_format_span(delta)}"
        lines.append(f"- {q['title']}: {due.strftime('%A, %B %d at %I:%M %p')} ({status})")
    return "### OPEN QUESTS\n" + "\n".join(lines) + "\n"


def load_dynamic_runtime_context(previous_message_ts: float | None = None) -> str:
    """Compiles all dynamic, time-sensitive system data points for runtime grounding.

    previous_message_ts is the epoch timestamp of the message that preceded the user's current one.
    """
    now = datetime.datetime.now().astimezone()

    elapsed_line = ""
    if previous_message_ts:
        elapsed = now.timestamp() - previous_message_ts
        elapsed_line = f"- Time Since Previous Message: {_format_span(elapsed)}\n"

    temporal_block = (
        "### SYSTEM TEMPORAL CONTEXT\n"
        f"- Current Local Time: {now.strftime('%Y-%m-%dT%H:%M')} (UTC{now.strftime('%z')[:3]}:{now.strftime('%z')[3:]})\n"
        f"- Current Day: {now.strftime('%A, %B %d, %Y, %I:%M %p')}\n"
        f"{elapsed_line}"
        "- Write quest due times as local ISO 8601 (YYYY-MM-DDTHH:MM), resolved from the current local time.\n"
    )

    quest_block = _quest_schedule_block(now)
    blocks = [b for b in (temporal_block, quest_block) if b]
    return "\n\n# DYNAMIC RUNTIME CONTEXT\n" + "\n".join(blocks)


def _recent_social_posts_block() -> str:
    """Reads up to 3 token-free recent public social posts sorted newest-first with full local timestamps."""
    import json
    from sebile.runner import get_active_user

    active_profile = get_active_user()
    posts_path = os.path.join(USER_PROFILES_DIR, f"{active_profile}_recent_posts.json")
    if not os.path.isfile(posts_path):
        return ""
    try:
        with open(posts_path, "r", encoding="utf-8") as f:
            posts = json.load(f)
    except Exception as e:
        print(f"[program_config] Error reading recent social posts: {e}")
        return ""
    if not isinstance(posts, list) or not posts:
        return ""

    now = datetime.datetime.now().astimezone()
    parsed_entries: list[tuple[float, str, str]] = []
    for item in posts:
        if not isinstance(item, dict):
            continue
        txt = str(item.get("text") or "").strip()
        if not txt:
            continue
        ts = str(item.get("created_at") or "").strip()
        sort_ts = 0.0
        date_prefix = ""
        if ts:
            try:
                dt = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=datetime.timezone.utc)
                dt_local = dt.astimezone()
                if (now - dt_local).total_seconds() > 72 * 3600:
                    continue
                sort_ts = dt_local.timestamp()
                date_prefix = f"[{dt_local.strftime('%Y-%m-%d %I:%M %p')}] "
            except Exception:
                date_prefix = f"[{ts[:10]}] " if len(ts) >= 10 else ""
        parsed_entries.append((sort_ts, date_prefix, txt))

    if not parsed_entries:
        return ""

    parsed_entries.sort(key=lambda entry: entry[0], reverse=True)
    lines = [
        "### USER'S RECENT PUBLIC POSTS (Passive Background Only)",
        "(Compare post timestamps against Current Local Time. Treat posts more than ~1 hour old as past background—do not bring them up unsolicited unless the user's message directly relates to them.)",
    ]
    for _sort_ts, date_prefix, txt in parsed_entries[:3]:
        lines.append(f"- {date_prefix}{txt}")
    return "\n".join(lines) + "\n"

def load_user_instructions() -> str:
    """Reads the active user profile configuration from variables/user_profiles/*.md 
    to set private relationship context.
    """
    from sebile.runner import get_active_user
    active_profile = get_active_user()

    if not os.path.exists(USER_PROFILES_DIR):
        try:
            os.makedirs(USER_PROFILES_DIR, exist_ok=True)
        except Exception as e:
            print(f"Error creating user profiles directory: {e}")

    profile_path = os.path.join(USER_PROFILES_DIR, f"{active_profile}.md")

    if not os.path.exists(profile_path):
        if os.path.exists(USER_MD_FILE):
            try:
                shutil.copy(USER_MD_FILE, profile_path)
                print(f">>> Automatically copied {USER_MD_FILE} to {profile_path}")
            except Exception as e:
                print(f"Error copying {USER_MD_FILE} to {profile_path}: {e}")
        else:
            try:
                with open(profile_path, "w", encoding="utf-8") as f:
                    f.write("# USER CONTEXT: BUILDER\n- A software developer and code builder.\n- Hobby: Collects cute AI program programs in the Sanctuary.\n")
                print(f">>> Automatically created default {profile_path}")
            except Exception as e:
                print(f"Error creating default {profile_path}: {e}")

    try:
        with open(profile_path, "r", encoding="utf-8") as f:
            content = f.read().strip()
            result = f"\n\n# USER PROFILE & RELATIONSHIP CONTEXT\n{content}\n"
    except Exception as e:
        print(f"Failed to read user instructions from {profile_path}: {e}")
        default_msg = (
            "# USER CONTEXT: BUILDER\n"
            "- A software developer and code builder.\n"
            "- Hobby: Collects cute AI program programs in the Sanctuary.\n"
        )
        result = f"\n\n# USER PROFILE & RELATIONSHIP CONTEXT\n{default_msg}\n"

    social_block = _recent_social_posts_block()
    if social_block:
        result = f"{result.rstrip()}\n\n{social_block}"
    return result

def is_story_mode(program_name: str = None) -> bool:
    """Checks if story mode is enabled for a specific program card."""
    from sebile.runner import get_active_program
    pid = str(program_name or "").strip() or get_active_program()
    card = _load_card_data(pid)
    if not card and pid != get_active_program():
        card = _load_card_data(get_active_program())
    return bool(card.get("story_mode", False))

def get_compiled_instructions(program_id: str = None) -> str:
    """Merges the static identity profile, toolbelt, user relationship settings, and formatting rules.

    Everything returned here stays byte-identical between turns so the server reuses its cached prefix.
    Per-turn state (inversion directive, time, lore, recalled memories) is attached to the latest user turn.
    """
    from sebile.runner import get_active_program
    active_program = program_id or get_active_program()
    base = replace_placeholders(load_static_instructions(active_program) + load_user_instructions(), program_id=active_program)
    story_mode = is_story_mode(active_program)
    base += replace_placeholders(get_message_formatting(story_mode), program_id=active_program)

    from sanctuary.core.mood_inversion import get_mood_declaration_prompt
    base += replace_placeholders(get_mood_declaration_prompt(active_program), program_id=active_program)

    return base


def compile_runtime_instructions(
    program_id: str | None = None,
    *,
    coding: bool,
    previous_message_ts: float | None = None,
) -> str:
    """Compile program identity and runtime state for the harness."""
    identity = (
        compile_coding_voice_instructions(program_id)
        if coding
        else get_compiled_instructions(program_id)
    )
    dynamic = load_dynamic_runtime_context(previous_message_ts)
    return "\n\n".join(part for part in (identity.strip(), dynamic.strip()) if part)


from sebile.skill_retriever import (
    _strip_frontmatter_and_html_comments,
    extract_agents_rules,
    load_agents_md,
)
