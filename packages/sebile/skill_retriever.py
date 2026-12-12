"""
Skill Retriever: Two-tier retrieval plus direct ProgramPayload + AGENTS.md resolution.

Tier 1 (Toolbelt): A compact list of available capabilities with tool call syntax.
Tier 2 (Vector Retrieved): Full SKILL.md instruction blocks triggered by keywords or
vector similarity (`retrieval: vector`) alongside `retrieval: always` skills.

For `ProgramPayload` execution in Sebile, `resolve_program_skills` and
`resolve_program_context` resolve the declared `skills` list directly against
`SKILLS_DIR` (`.agents/skills/<skill-name>/SKILL.md`) plus root `AGENTS.md`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import os
from pathlib import Path
import sys
import threading
from typing import Any

import numpy as np

from sebile.types import ProgramPayload
from shell import paths as _shell_paths
from shell.paths import ROOT_DIR, SKILLS_DIR

_INITIAL_ROOT_DIR = ROOT_DIR
_INITIAL_SKILLS_DIR = SKILLS_DIR

# Module-level caches for parsed SKILL.md records and workspace AGENTS.md
_skill_cache = None
_skill_mtime: float = 0.0
_skill_cache_dir: str = ""
_REGISTRY_LOCK = threading.Lock()
_AGENTS_MD_CACHE: dict[str, tuple[float, str]] = {}


def _resolve_skills_dir(override: str | os.PathLike[str] | None = None) -> Path:
    if override is not None:
        return Path(override)
    if SKILLS_DIR != _INITIAL_SKILLS_DIR:
        return Path(SKILLS_DIR)
    return Path(_shell_paths.SKILLS_DIR)


def _resolve_root_dir(override: str | os.PathLike[str] | None = None) -> Path:
    if override is not None:
        return Path(override)
    if ROOT_DIR != _INITIAL_ROOT_DIR:
        return Path(ROOT_DIR)
    return Path(_shell_paths.ROOT_DIR)


def _strip_frontmatter_and_html_comments(raw: str) -> str:
    """Strip optional leading YAML frontmatter and HTML comments without regex."""
    text = str(raw or "").strip()
    if text.startswith("---"):
        end_fm = text.find("\n---", 3)
        if end_fm != -1:
            text = text[end_fm + 4 :].strip()
    while True:
        c_start = text.find("<!--")
        if c_start == -1:
            break
        c_end = text.find("-->", c_start + 4)
        if c_end == -1:
            break
        text = (text[:c_start] + text[c_end + 3 :]).strip()
    return text


def extract_agents_rules(raw: str) -> str:
    """Return the bounded `<rules>...</rules>` contract when present."""
    text = str(raw or "")
    start = text.find("<rules>")
    end = text.find("</rules>", start + len("<rules>"))
    if start < 0 or end < 0:
        return ""
    return text[start : end + len("</rules>")].strip()


def load_agents_md(
    workspace_dir: str | os.PathLike[str] | None = None,
    *,
    fallback_to_root: bool = True,
) -> str:
    """Load the single workspace `AGENTS.md` (mtime-cached, zero regex), falling back to ROOT_DIR."""
    candidates: list[str] = []
    clean_ws = str(workspace_dir or "").strip()
    resolved_root = _resolve_root_dir()

    if clean_ws:
        candidates.append(str(Path(clean_ws) / "AGENTS.md"))
    elif resolved_root == _INITIAL_ROOT_DIR and "sanctuary.tools.tools" in sys.modules:
        try:
            tools_mod = sys.modules["sanctuary.tools.tools"]
            resolver = getattr(tools_mod, "resolve_coding_workspace", None)
            if callable(resolver):
                ws_root, _, _ = resolver("")
                if ws_root:
                    candidates.append(os.path.join(ws_root, "AGENTS.md"))
        except Exception:
            pass

    if not clean_ws or fallback_to_root:
        root_agents = str(resolved_root / "AGENTS.md")
        if root_agents not in candidates:
            candidates.append(root_agents)

    for cand in candidates:
        if not os.path.isfile(cand):
            continue
        try:
            mtime = os.path.getmtime(cand)
            cached = _AGENTS_MD_CACHE.get(cand)
            if cached and cached[0] == mtime:
                return cached[1]
            with open(cand, "r", encoding="utf-8") as f:
                cleaned = _strip_frontmatter_and_html_comments(f.read())
            _AGENTS_MD_CACHE[cand] = (mtime, cleaned)
            return cleaned
        except OSError as e:
            print(f"[skill_retriever] Error reading AGENTS.md from {cand}: {e}")
    return ""


def _parse_skill_frontmatter(skill_text: str) -> tuple:
    """Parse AgentSkills / GreenPT-compatible YAML frontmatter from a SKILL.md file."""
    metadata: dict[str, Any] = {}
    body = skill_text

    if skill_text.startswith("---"):
        parts = skill_text.split("---", 2)
        if len(parts) >= 3:
            frontmatter = parts[1].strip()
            body = parts[2].strip()

            current_key = None
            block_lines: list[str] = []
            for raw_line in frontmatter.splitlines():
                if current_key and (raw_line.startswith("  ") or raw_line.startswith("\t")):
                    block_lines.append(raw_line.strip())
                    continue
                if current_key:
                    metadata[current_key] = " ".join(block_lines).strip()
                    current_key = None
                    block_lines = []

                line = raw_line.strip()
                if ":" in line:
                    key, _, value = line.partition(":")
                    key = key.strip()
                    value = value.strip()
                    if value in ("|", ">", "|-", ">-"):
                        current_key = key
                        block_lines = []
                    else:
                        metadata[key] = value.strip('"').strip("'")

            if current_key:
                metadata[current_key] = " ".join(block_lines).strip()

    return metadata, body


def _parse_skill_triggers(metadata: Mapping[str, Any]) -> list[str]:
    triggers_raw = str(metadata.get("triggers") or "")
    return [
        t.strip().strip("'\"").lower()
        for t in triggers_raw.strip("[]").split(",")
        if t.strip().strip("'\"")
    ]


def _build_skill_record(
    metadata: Mapping[str, Any],
    body: str,
    fallback_name: str,
    *,
    default_retrieval: str = "always",
    skill_path: str = "",
) -> dict[str, Any]:
    raw_name = str(metadata.get("name") or fallback_name).strip() or fallback_name
    record: dict[str, Any] = {
        "name": raw_name,
        "title": str(metadata.get("title") or "").strip()
        or raw_name.replace("_", " ").replace("-", " ").title(),
        "description": str(metadata.get("description") or "")[:500],
        "summary": str(metadata.get("summary") or ""),
        "retrieval": str(metadata.get("retrieval") or default_retrieval),
        "triggers": _parse_skill_triggers(metadata),
        "instruction_body": body,
        "vector": None,
    }
    if skill_path:
        record["path"] = skill_path
    return record


def _find_skill_md_in_dir(skill_dir: Path) -> Path | None:
    if not skill_dir.is_dir():
        return None
    direct = skill_dir / "SKILL.md"
    if direct.is_file():
        return direct
    for item in sorted(skill_dir.iterdir()):
        if item.is_file() and item.name.lower() == "skill.md":
            return item
    return None


def _validate_skill_name(skill_name: Any) -> str:
    if not isinstance(skill_name, str):
        raise TypeError(f"skill name must be a str, got {type(skill_name).__name__}")
    clean = skill_name.strip()
    if not clean or clean in (".", "..") or any(ch in clean for ch in ("/", "\\", "\x00")):
        raise ValueError(f"Invalid skill name: {skill_name!r}")
    return clean


def resolve_skill_record(
    skill_name: str,
    *,
    skills_dir: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Resolve one skill by directory name or frontmatter `name` inside `SKILLS_DIR`."""
    clean = _validate_skill_name(skill_name)
    sdir = _resolve_skills_dir(skills_dir)
    if not sdir.is_dir():
        raise FileNotFoundError(f"Skill {clean!r} not found: directory {sdir} does not exist")

    sdir_resolved = sdir.resolve()
    skill_path = _find_skill_md_in_dir(sdir / clean)
    matched_dir_name = clean

    if skill_path is None:
        for child in sorted(sdir.iterdir()):
            if not child.is_dir():
                continue
            cand = _find_skill_md_in_dir(child)
            if cand is None:
                continue
            try:
                meta, _ = _parse_skill_frontmatter(cand.read_text(encoding="utf-8"))
            except OSError:
                continue
            if str(meta.get("name") or "").strip() == clean:
                skill_path = cand
                matched_dir_name = child.name
                break

    if skill_path is None:
        raise FileNotFoundError(f"Skill {clean!r} not found in {sdir}")
    if not skill_path.resolve().is_relative_to(sdir_resolved):
        raise ValueError(f"Skill path {skill_path} escapes {sdir}")

    skill_text = skill_path.read_text(encoding="utf-8")
    metadata, body = _parse_skill_frontmatter(skill_text)
    return _build_skill_record(
        metadata,
        body,
        matched_dir_name,
        default_retrieval="manual",
        skill_path=str(skill_path),
    )


def resolve_program_skills(
    payload: ProgramPayload | Sequence[str],
    *,
    skills_dir: str | os.PathLike[str] | None = None,
    strict: bool = True,
) -> list[dict[str, Any]]:
    """Resolve `ProgramPayload.skills` directly against `SKILLS_DIR`."""
    if isinstance(payload, ProgramPayload):
        raw_names = list(payload.skills)
    elif isinstance(payload, Sequence) and not isinstance(payload, (str, bytes)):
        raw_names = list(payload)
    else:
        raise TypeError(
            f"resolve_program_skills expects ProgramPayload or sequence of skill names, got {type(payload).__name__}"
        )

    sdir = _resolve_skills_dir(skills_dir)
    resolved: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw_names:
        clean = _validate_skill_name(item)
        if clean in seen:
            continue
        try:
            rec = resolve_skill_record(clean, skills_dir=sdir)
        except FileNotFoundError:
            if strict:
                raise
            continue
        seen.add(clean)
        resolved.append(rec)
    return resolved


def resolve_program_context(
    payload: ProgramPayload,
    *,
    skills_dir: str | os.PathLike[str] | None = None,
    root_dir: str | os.PathLike[str] | None = None,
    include_persona: bool = True,
    strict: bool = True,
) -> str:
    """Compile root `AGENTS.md`, `ProgramPayload` persona prompt, and resolved `SKILL.md` bodies."""
    if not isinstance(payload, ProgramPayload):
        raise TypeError(
            f"resolve_program_context expects ProgramPayload, got {type(payload).__name__}"
        )

    agents_md = (
        load_agents_md(root_dir, fallback_to_root=False)
        if root_dir is not None
        else load_agents_md()
    )
    records = resolve_program_skills(payload, skills_dir=skills_dir, strict=strict)

    sections: list[str] = []
    if agents_md:
        sections.append(f"# WORKSPACE AGENTS.MD\n\n{agents_md}")
    if include_persona and payload.persona_prompt.strip():
        sections.append(payload.persona_prompt.strip())
    if records:
        sections.append(format_skill_records(records))
    return "\n\n".join(sections)


def _get_skill_registry() -> list:
    """Walk `SKILLS_DIR`, parse `retrieval:` skills, embed descriptions, and cache results."""
    global _skill_cache, _skill_mtime, _skill_cache_dir
    skills_dir = str(_resolve_skills_dir())

    if not os.path.exists(skills_dir):
        _skill_cache = []
        _skill_cache_dir = skills_dir
        _skill_mtime = 0.0
        return _skill_cache

    skill_files = []
    latest_mtime = 0.0
    for root, _dirs, files in os.walk(skills_dir):
        for file in files:
            if file.lower() == "skill.md":
                sp = os.path.join(root, file)
                skill_files.append((root, sp))
                try:
                    mtime = os.path.getmtime(sp)
                    if mtime > latest_mtime:
                        latest_mtime = mtime
                except OSError:
                    pass

    if _skill_cache is not None and _skill_cache_dir == skills_dir and latest_mtime == _skill_mtime:
        return _skill_cache

    with _REGISTRY_LOCK:
        if _skill_cache is not None and _skill_cache_dir == skills_dir and latest_mtime == _skill_mtime:
            return _skill_cache

        records = []
        descriptions_to_embed = []
        embed_indices = []

        for root, skill_path in skill_files:
            try:
                with open(skill_path, "r", encoding="utf-8") as sf:
                    skill_text = sf.read()
            except Exception as e:
                print(f"[skill_retriever] Error reading {skill_path}: {e}")
                continue

            metadata, body = _parse_skill_frontmatter(skill_text)
            if "retrieval" not in metadata:
                continue

            record = _build_skill_record(
                metadata,
                body,
                os.path.basename(root),
                default_retrieval="always",
                skill_path=skill_path,
            )

            idx = len(records)
            records.append(record)

            if record["retrieval"] == "vector" and record["description"]:
                descriptions_to_embed.append(record["description"])
                embed_indices.append(idx)

        if descriptions_to_embed:
            try:
                from sanctuary.skills.vectorized_databank.databank import get_embedding_model

                model = get_embedding_model()
                vectors = model.encode(descriptions_to_embed)
                for i, vec in enumerate(vectors):
                    records[embed_indices[i]]["vector"] = vec
                print(f"[skill_retriever] Embedded {len(descriptions_to_embed)} skill descriptions for vector retrieval.")
            except Exception as e:
                print(f"[skill_retriever] Embedding unavailable (relying on keyword triggers): {e}")

        _skill_cache = records
        _skill_cache_dir = skills_dir
        _skill_mtime = latest_mtime
        return _skill_cache


def _keyword_match(query: str, record: dict) -> bool:
    """Checks if the query contains any of the skill's trigger keywords on word boundaries."""
    query_lower = query.lower()
    q_len = len(query_lower)
    for trigger in record["triggers"]:
        if not trigger:
            continue
        t_len = len(trigger)
        need_start = trigger[0].isalnum() or trigger[0] == "_"
        need_end = trigger[-1].isalnum() or trigger[-1] == "_"
        idx = query_lower.find(trigger)
        while idx != -1:
            ok_start = (not need_start) or idx == 0 or not (query_lower[idx - 1].isalnum() or query_lower[idx - 1] == "_")
            end_idx = idx + t_len
            ok_end = (not need_end) or end_idx == q_len or not (query_lower[end_idx].isalnum() or query_lower[end_idx] == "_")
            if ok_start and ok_end:
                return True
            idx = query_lower.find(trigger, idx + 1)
    return False


def retrieve_matched_skill_records(
    query: str,
    story_active: bool = False,
    threshold: float = 0.50,
    top_k: int = 2,
    query_vector=None,
) -> list:
    """Return ordered list of matched skill record dicts (`always` + matched `vector` skills)."""
    if not query:
        return []

    story_mode_allowed = {"portrait_generation", "log_journaling", "vectorized_databank"}
    registry = _get_skill_registry()

    always_records = []
    matched_records = []
    keyword_matched_names = set()
    vector_candidates = []

    for record in registry:
        if story_active and record["name"] not in story_mode_allowed:
            continue

        if record["retrieval"] == "always":
            always_records.append(record)
        elif record["retrieval"] == "vector":
            if record["triggers"] and _keyword_match(query, record):
                matched_records.append(record)
                keyword_matched_names.add(record["name"])
                print(f"[skill_retriever] Keyword matched '{record['name']}'")
            elif record["vector"] is not None:
                vector_candidates.append(record)

    if vector_candidates and len(matched_records) < top_k:
        try:
            from sanctuary.skills.vectorized_databank.databank import get_embedding_model

            if query_vector is None:
                model = get_embedding_model()
                query_vector = model.encode(query)
            query_norm = np.linalg.norm(query_vector)

            if query_norm > 0:
                scored = []
                for record in vector_candidates:
                    if record["name"] in keyword_matched_names:
                        continue
                    skill_vector = np.array(record["vector"])
                    skill_norm = np.linalg.norm(skill_vector)
                    if skill_norm == 0:
                        continue
                    similarity = float(np.dot(query_vector, skill_vector) / (query_norm * skill_norm))
                    if similarity >= threshold:
                        scored.append((similarity, record))

                scored.sort(key=lambda x: x[0], reverse=True)
                remaining_slots = top_k - len(matched_records)

                for score, record in scored[:remaining_slots]:
                    matched_records.append(record)
                    print(f"[skill_retriever] Vector matched '{record['name']}' (score: {score:.3f})")

        except Exception as e:
            print(f"[skill_retriever] Vector retrieval error: {e}")

    return always_records + matched_records


def format_skill_records(records: list) -> str:
    """Format matched skill records into a single compact instruction block."""
    if not records:
        return ""

    all_blocks = []
    for rec in records:
        summary = rec.get("summary", "").strip()
        header = f"## Skill Instruction: {rec['name']}"
        if summary:
            header += f"\nTag: {summary}"
        all_blocks.append(f"{header}\n\n{rec['instruction_body']}")

    preamble = (
        "# MATCHED SKILL GUIDANCE\n"
        "Use your structured tools when relevant to follow the domain guidance below:\n\n"
    )
    return preamble + "\n\n".join(all_blocks)


def retrieve_skill_instructions(
    query: str,
    story_active: bool = False,
    threshold: float = 0.35,
    top_k: int = 2,
    query_vector=None,
) -> str:
    """Retrieves full instruction blocks for matched skills."""
    records = retrieve_matched_skill_records(
        query=query,
        story_active=story_active,
        threshold=threshold,
        top_k=top_k,
        query_vector=query_vector,
    )
    return format_skill_records(records)
