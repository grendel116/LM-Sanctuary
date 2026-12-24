"""Working plan/task/walkthrough artifacts in ARTIFACTS_DIR with Archive projection & promotion (zero regex)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import os
from pathlib import Path
import time
from typing import Any
import uuid

from shell import paths as _shell_paths
from shell.paths import ARTIFACTS_DIR

_INITIAL_ARTIFACTS_DIR = ARTIFACTS_DIR
VALID_ARTIFACT_TYPES: tuple[str, ...] = ("plan", "task", "walkthrough")
_DIRECTIVE_KEYS = frozenset({"id", "program", "after", "depends_on", "verify", "timeout"})

_GENERIC_HEADINGS = frozenset({
    "goal",
    "goals",
    "planned changes",
    "changes",
    "verification",
    "plan",
    "implementation plan",
    "risks",
    "summary",
    "overview",
    "not changed",
    "out of scope",
    "context",
    "background",
    "notes",
})

_VALID_STATUSES = frozenset({"pending", "in_progress", "done", "skipped", "clear"})
_STATUS_MARKERS = {
    "done": "[x]",
    "in_progress": "[~]",
    "skipped": "[-]",
    "pending": "[ ]",
}
_CHECKBOX_TO_STATUS = {
    "[x]": "done",
    "[X]": "done",
    "[~]": "in_progress",
    "[-]": "skipped",
    "[ ]": "pending",
}


def _strip_md_inline(text: str) -> str:
    return text.replace("**", "").replace("__", "").replace("`", "").strip()


def _resolve_artifacts_dir(override: str | os.PathLike[str] | None = None) -> Path:
    if override is not None:
        return Path(override)
    if ARTIFACTS_DIR != _INITIAL_ARTIFACTS_DIR:
        return Path(ARTIFACTS_DIR)
    return Path(_shell_paths.ARTIFACTS_DIR)


def _invalidate_archive_safely() -> None:
    try:
        from shell.archive.routes import invalidate_archive_cache

        invalidate_archive_cache()
    except Exception:
        pass


def validate_artifact_session_id(session_id: str) -> str:
    """Validate `session_id` as a safe single directory component inside `ARTIFACTS_DIR`."""
    if not isinstance(session_id, str):
        raise ValueError(f"session_id must be a string, got {type(session_id).__name__}")
    clean = session_id.strip()
    if not clean or clean in (".", "..", ".gitkeep"):
        raise ValueError(f"Invalid artifact session_id: {session_id!r}")
    if any(ch.isspace() or ch in ("/", "\\", ":", "\x00") or ord(ch) < 32 for ch in clean):
        raise ValueError(f"Invalid characters in artifact session_id: {session_id!r}")
    return clean


def validate_artifact_type(artifact_type: str) -> str:
    """Validate artifact kind (`plan`, `task`, or `walkthrough`)."""
    if not isinstance(artifact_type, str):
        raise ValueError(f"artifact_type must be a string, got {type(artifact_type).__name__}")
    clean = artifact_type.strip().lower()
    if clean.endswith(".md"):
        clean = clean[:-3]
    if clean not in VALID_ARTIFACT_TYPES:
        raise ValueError(f"Unsupported artifact_type {artifact_type!r}; expected {VALID_ARTIFACT_TYPES}")
    return clean


def artifact_entry_id(session_id: str, artifact_type: str) -> str:
    """Return canonical Archive entry ID `archive:artifact:<session_id>:<artifact_type>`."""
    return f"archive:artifact:{validate_artifact_session_id(session_id)}:{validate_artifact_type(artifact_type)}"


def parse_artifact_entry_id(entry_id: str) -> tuple[str, str] | None:
    """Parse `archive:artifact:<session_id>:<artifact_type>` -> `(session_id, artifact_type)` or None."""
    raw = str(entry_id or "").strip()
    prefix = "archive:artifact:"
    if not raw.startswith(prefix):
        return None
    rest = raw[len(prefix) :]
    if ":" not in rest:
        return None
    raw_sid, raw_type = rest.rsplit(":", 1)
    try:
        return validate_artifact_session_id(raw_sid), validate_artifact_type(raw_type)
    except ValueError:
        return None


def artifact_path(
    session_id: str,
    artifact_type: str,
    *,
    artifacts_dir: str | os.PathLike[str] | None = None,
) -> Path:
    """Return sandboxed path `<ARTIFACTS_DIR>/<session_id>/<artifact_type>.md`."""
    clean_sid = validate_artifact_session_id(session_id)
    clean_type = validate_artifact_type(artifact_type)
    base = _resolve_artifacts_dir(artifacts_dir).expanduser().resolve()
    target = (base / clean_sid / f"{clean_type}.md").resolve()
    if not target.is_relative_to(base) or target == base:
        raise ValueError(f"Artifact path {target} escapes {base}")
    return target


def strip_inline_directives(text: str) -> tuple[str, dict[str, str]]:
    """Extract `[key=value]` task directives structurally while preserving `[[wiki]]` links."""
    directives: dict[str, str] = {}
    kept: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        if text.startswith("[[", i):
            close = text.find("]]", i + 2)
            if close != -1:
                kept.append(text[i : close + 2])
                i = close + 2
                continue
        if text[i] == "[":
            close = text.find("]", i + 1)
            if close != -1 and "\n" not in text[i:close]:
                inner = text[i + 1 : close]
                if "=" in inner:
                    key, _, val = inner.partition("=")
                    ckey = key.strip().lower()
                    if ckey in _DIRECTIVE_KEYS and val.strip():
                        directives[ckey] = val.strip()
                        i = close + 1
                        continue
        kept.append(text[i])
        i += 1
    clean_title = " ".join("".join(kept).split()).strip()
    return clean_title, directives


def _parse_checkbox_task_line(raw_line: str) -> tuple[str, str, dict[str, str]] | None:
    stripped = raw_line.strip()
    rest = ""
    if stripped.startswith(("- ", "* ")):
        rest = stripped[2:].lstrip()
    else:
        dot = stripped.find(". ")
        if dot > 0 and stripped[:dot].isdigit():
            rest = stripped[dot + 2 :].lstrip()
    for prefix, status in _CHECKBOX_TO_STATUS.items():
        if rest.startswith(prefix):
            body = rest[len(prefix) :].strip()
            title, directives = strip_inline_directives(body)
            return status, title or body, directives
    return None


def _extract_comment_line(raw_line: str) -> tuple[str, bool] | None:
    """Return `(comment_text, is_explicit_user_comment)` if `raw_line` is a comment/callout."""
    stripped = raw_line.strip()
    if stripped.startswith(">"):
        inner = stripped[1:].lstrip()
        low = inner.lower()
        for tag in ("[user]:", "[comment]:", "user:", "comment:"):
            if low.startswith(tag):
                return inner[len(tag) :].strip(), True
        for alert in ("[!note]", "[!important]", "[!warning]", "[!tip]", "[!caution]"):
            if low.startswith(alert):
                return inner, False
    if stripped.startswith("<!--") and stripped.endswith("-->"):
        inner = stripped[4:-3].strip()
        low = inner.lower()
        for tag in ("comment:", "user:"):
            if low.startswith(tag):
                return inner[len(tag) :].strip(), True
    return None


def parse_artifact_feedback(markdown: str) -> dict[str, Any]:
    """Parse task checkboxes, directives, inline user comments, and `[[wiki]]` mentions (zero regex)."""
    from shell.archive.schema import parse_mentions

    steps: list[dict[str, Any]] = []
    comments: list[str] = []
    in_fence = False
    for raw_line in str(markdown or "").replace("\r\n", "\n").split("\n"):
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not stripped:
            continue
        cb = _parse_checkbox_task_line(raw_line)
        if cb is not None:
            status, title, directives = cb
            steps.append({
                "index": len(steps) + 1,
                "title": _strip_md_inline(title),
                "status": status,
                "directives": directives,
                "raw_line": stripped,
            })
            continue
        cm = _extract_comment_line(raw_line)
        if cm is not None and cm[1] and cm[0]:
            comments.append(cm[0])
    return {
        "steps": steps,
        "user_comments": comments,
        "mentions": parse_mentions(str(markdown or "")),
    }


def markdown_to_archive_blocks(markdown: str) -> list[dict[str, Any]]:
    """Convert Markdown text into normalized Archive blocks (preserving `[[wiki]]` & checklists)."""
    from shell.archive.schema import parse_mentions

    lines = str(markdown or "").replace("\r\n", "\n").split("\n")
    blocks: list[dict[str, Any]] = []
    para_buf: list[str] = []
    quote_buf: list[str] = []

    def _add_block(kind: str, text: str, **extra: Any) -> None:
        blk: dict[str, Any] = {
            "id": f"blk_{len(blocks)}",
            "kind": kind,
            "text": text,
            "mentions": parse_mentions(text),
            "visibility": [],
        }
        blk.update(extra)
        blocks.append(blk)

    def _flush_para() -> None:
        if not para_buf:
            return
        body = "\n".join(para_buf).strip()
        para_buf.clear()
        if body:
            _add_block("paragraph", body)

    def _flush_quote() -> None:
        if not quote_buf:
            return
        body = "\n".join(quote_buf).strip()
        quote_buf.clear()
        if body:
            _add_block("quote", body)

    i = 0
    n = len(lines)
    while i < n:
        raw = lines[i]
        stripped = raw.strip()
        if stripped.startswith("```"):
            _flush_para()
            _flush_quote()
            lang = stripped[3:].strip()
            i += 1
            code_lines: list[str] = []
            while i < n and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            if i < n:
                i += 1
            _add_block("code", "\n".join(code_lines), language=lang)
            continue

        if not stripped:
            _flush_para()
            _flush_quote()
            i += 1
            continue

        if stripped in ("---", "***", "___"):
            _flush_para()
            _flush_quote()
            _add_block("divider", "")
            i += 1
            continue

        if stripped.startswith("#"):
            hashes = len(stripped) - len(stripped.lstrip("#"))
            if 1 <= hashes <= 3 and len(stripped) > hashes and stripped[hashes] == " ":
                _flush_para()
                _flush_quote()
                _add_block("heading", stripped[hashes + 1 :].strip(), level=hashes)
                i += 1
                continue

        cm = _extract_comment_line(raw)
        if cm is not None:
            _flush_para()
            _flush_quote()
            comment_body, is_user = cm
            _add_block("callout", comment_body, role="user_comment" if is_user else "note")
            i += 1
            continue

        if stripped.startswith(">"):
            _flush_para()
            quote_buf.append(stripped[1:].lstrip())
            i += 1
            continue

        _flush_quote()
        para_buf.append(raw)
        i += 1

    _flush_para()
    _flush_quote()
    return blocks


def archive_blocks_to_markdown(blocks: Sequence[dict[str, Any]]) -> str:
    """Serialize Archive blocks back into clean Markdown."""
    sections: list[str] = []
    for blk in blocks or ():
        if not isinstance(blk, dict):
            continue
        kind = str(blk.get("kind") or "paragraph").strip()
        text = str(blk.get("text") or "")
        if kind == "divider":
            sections.append("---")
        elif kind == "heading":
            level = max(1, min(3, int(blk.get("level") or 2)))
            sections.append(f"{'#' * level} {text.strip()}")
        elif kind == "code":
            lang = str(blk.get("language") or "").strip()
            sections.append(f"```{lang}\n{text}\n```")
        elif kind == "callout":
            stripped = text.strip()
            if stripped.startswith("[!"):
                sections.append("\n".join(f"> {ln}".rstrip() for ln in text.splitlines()))
            elif stripped.lower().startswith(("[user]:", "[comment]:")):
                sections.append(f"> {stripped}")
            else:
                sections.append(f"> [user]: {stripped}")
        elif kind == "quote":
            sections.append("\n".join(f"> {ln}".rstrip() for ln in text.splitlines()))
        else:
            if text.strip():
                sections.append(text.rstrip())
    return ("\n\n".join(sections) + "\n") if sections else ""


def _apply_user_feedback_to_markdown(new_md: str, existing_md: str, artifact_type: str) -> str:
    if not existing_md.strip():
        return new_md
    feedback = parse_artifact_feedback(existing_md)
    done_by_title = {
        s["title"].strip().lower(): s["status"]
        for s in feedback["steps"]
        if s["status"] in ("done", "skipped")
    }
    out_lines: list[str] = []
    for raw_line in new_md.replace("\r\n", "\n").split("\n"):
        if artifact_type in ("task", "plan") and done_by_title:
            cb = _parse_checkbox_task_line(raw_line)
            if cb is not None and cb[0] == "pending":
                prev = done_by_title.get(_strip_md_inline(cb[1]).strip().lower())
                if prev in ("done", "skipped"):
                    marker = _STATUS_MARKERS[prev]
                    idx = raw_line.find("[ ]")
                    if idx != -1:
                        raw_line = raw_line[:idx] + marker + raw_line[idx + 3 :]
        out_lines.append(raw_line)
    merged = "\n".join(out_lines)
    new_comments = set(parse_artifact_feedback(merged)["user_comments"])
    extra_comments = [c for c in feedback["user_comments"] if c and c not in new_comments]
    if extra_comments:
        merged = merged.rstrip() + "\n\n" + "\n".join(f"> [user]: {c}" for c in extra_comments) + "\n"
    elif not merged.endswith("\n"):
        merged += "\n"
    return merged


def _infer_artifact_title(session_id: str, artifact_type: str, markdown: str) -> str:
    for line in markdown.splitlines():
        s = line.strip()
        if s.startswith("#"):
            text = s.lstrip("#").strip()
            if text:
                return text[:120]
    return f"{artifact_type.title()} ({session_id})"


def read_artifact(
    session_id: str,
    artifact_type: str,
    *,
    artifacts_dir: str | os.PathLike[str] | None = None,
) -> str:
    """Read raw Markdown from `ARTIFACTS_DIR/<session_id>/<artifact_type>.md` (or `""` if absent)."""
    target = artifact_path(session_id, artifact_type, artifacts_dir=artifacts_dir)
    if not target.is_file():
        return ""
    return target.read_text(encoding="utf-8")


def write_artifact(
    session_id: str,
    artifact_type: str,
    markdown: str,
    *,
    title: str | None = None,
    artifacts_dir: str | os.PathLike[str] | None = None,
    preserve_user_edits: bool = True,
) -> Path:
    """Atomically persist `plan.md`, `task.md`, or `walkthrough.md` and refresh Archive projection."""
    clean_sid = validate_artifact_session_id(session_id)
    clean_type = validate_artifact_type(artifact_type)
    target = artifact_path(clean_sid, clean_type, artifacts_dir=artifacts_dir)
    target.parent.mkdir(parents=True, exist_ok=True)

    final_md = str(markdown or "").replace("\r\n", "\n")
    if final_md and not final_md.endswith("\n"):
        final_md += "\n"
    if preserve_user_edits and target.is_file():
        existing_md = target.read_text(encoding="utf-8")
        final_md = _apply_user_feedback_to_markdown(final_md, existing_md, clean_type)

    tmp_path = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp_path.write_text(final_md, encoding="utf-8")
        os.replace(tmp_path, target)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)

    eff_title = (title or "").strip() or _infer_artifact_title(clean_sid, clean_type, final_md)
    eid = artifact_entry_id(clean_sid, clean_type)
    try:
        from shell.archive import vault_store
        from shell.archive.graph import archive_graph
        from shell.vault import social_vault
        from shell.vault.social_vault import VaultLockedError

        if (social_vault.DATA_DIR / "archive.sqlite3").is_file() or getattr(
            vault_store.get_entry, "__module__", ""
        ) != "shell.archive.vault_store":
            try:
                existing = vault_store.get_entry(eid)
            except (VaultLockedError, PermissionError, OSError):
                existing = None
            if existing is not None:
                updated = dict(existing)
                updated["title"] = eff_title
                updated["subtitle"] = f"{clean_type}.md · {clean_sid}"
                updated["blocks"] = markdown_to_archive_blocks(final_md)
                updated["payload"] = {
                    **(existing.get("payload") or {}),
                    "session_id": clean_sid,
                    "artifact_type": clean_type,
                    "path": str(target),
                    "status": "working",
                    "markdown": final_md,
                }
                updated["updated_at"] = int(time.time())
                saved = vault_store.put_entry(updated)
                archive_graph.upsert_entry(saved)
    except Exception:
        pass
    _invalidate_archive_safely()
    return target


def sync_artifacts_into_meta(
    session_id: str,
    meta: dict[str, Any],
    *,
    artifacts_dir: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Sync checkbox toggles and `> [user]:` comments from `task.md`/`plan.md` into `meta['coding_state']`."""
    if not isinstance(meta, dict):
        return {}
    raw_task = read_artifact(session_id, "task", artifacts_dir=artifacts_dir)
    raw_plan = read_artifact(session_id, "plan", artifacts_dir=artifacts_dir)
    source = raw_task or raw_plan
    if not source.strip():
        return {}
    feedback = parse_artifact_feedback(source)
    cs = meta.setdefault("coding_state", {})
    if feedback["user_comments"]:
        cs["user_comments"] = list(feedback["user_comments"])
    else:
        cs.pop("user_comments", None)

    steps = cs.get("steps")
    if isinstance(steps, list) and steps and feedback["steps"]:
        by_title = {s["title"].strip().lower(): s["status"] for s in feedback["steps"]}
        for idx, step in enumerate(steps):
            title_key = str(step.get("title") or "").strip().lower()
            matched_status = by_title.get(title_key)
            if matched_status is None and idx < len(feedback["steps"]):
                matched_status = feedback["steps"][idx]["status"]
            if matched_status in ("pending", "in_progress", "done", "skipped"):
                step["status"] = matched_status
        cs["active"] = any(s.get("status") not in ("done", "skipped") for s in steps)
    elif feedback["steps"]:
        cs["steps"] = [
            {"index": s["index"], "title": s["title"], "status": s["status"]}
            for s in feedback["steps"][:12]
        ]
        cs["active"] = any(s["status"] not in ("done", "skipped") for s in cs["steps"])
    return feedback


def project_artifact_to_archive(
    session_id: str,
    artifact_type: str,
    *,
    artifacts_dir: str | os.PathLike[str] | None = None,
) -> dict[str, Any] | None:
    """Build a Archive `kind='artifact'` projection dict for an existing working artifact file."""
    clean_sid = validate_artifact_session_id(session_id)
    clean_type = validate_artifact_type(artifact_type)
    target = artifact_path(clean_sid, clean_type, artifacts_dir=artifacts_dir)
    if not target.is_file():
        return None
    raw_md = target.read_text(encoding="utf-8")
    feedback = parse_artifact_feedback(raw_md)
    blocks = markdown_to_archive_blocks(raw_md)
    return {
        "id": artifact_entry_id(clean_sid, clean_type),
        "kind": "artifact",
        "domain": "archive",
        "parent_id": None,
        "sort_order": 0,
        "title": _infer_artifact_title(clean_sid, clean_type, raw_md),
        "subtitle": f"{clean_type}.md · {clean_sid}",
        "hero_image": "",
        "tags": ["sebile", "artifact", clean_type],
        "keyphrases": [clean_sid, clean_type, *feedback["mentions"][:8]],
        "properties": {
            "session_id": clean_sid,
            "artifact_type": clean_type,
            "step_count": len(feedback["steps"]),
            "done_count": sum(1 for s in feedback["steps"] if s["status"] == "done"),
        },
        "visibility": ["private"],
        "source_ref": {"adapter": "sebile", "native_id": f"{clean_sid}/{clean_type}.md"},
        "payload": {
            "session_id": clean_sid,
            "artifact_type": clean_type,
            "path": str(target),
            "status": "working",
            "markdown": raw_md,
            "user_comments": feedback["user_comments"],
        },
        "blocks": blocks,
        "updated_at": int(target.stat().st_mtime),
    }


def list_archive_artifacts(*, artifacts_dir: str | os.PathLike[str] | None = None) -> list[dict[str, Any]]:
    """List Archive projections for all working `.md` files under `ARTIFACTS_DIR`."""
    base = _resolve_artifacts_dir(artifacts_dir)
    if not base.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for session_dir in sorted(base.iterdir()):
        if not session_dir.is_dir() or session_dir.name.startswith("."):
            continue
        try:
            sid = validate_artifact_session_id(session_dir.name)
        except ValueError:
            continue
        for atype in VALID_ARTIFACT_TYPES:
            item = project_artifact_to_archive(sid, atype, artifacts_dir=base)
            if item is not None:
                out.append(item)
    return out


def get_archive_artifact(
    entry_id: str,
    *,
    artifacts_dir: str | os.PathLike[str] | None = None,
) -> dict[str, Any] | None:
    parsed = parse_artifact_entry_id(entry_id)
    if parsed is None:
        return None
    return project_artifact_to_archive(parsed[0], parsed[1], artifacts_dir=artifacts_dir)


def write_archive_artifact_edit(
    entry: dict[str, Any],
    *,
    artifacts_dir: str | os.PathLike[str] | None = None,
) -> Path | None:
    """Write Archive `PUT` block/comment/checkbox edits back to the working Markdown file."""
    parsed = parse_artifact_entry_id(str(entry.get("id") or ""))
    if parsed is None:
        return None
    sid, atype = parsed
    blocks = entry.get("blocks")
    if isinstance(blocks, list) and blocks:
        new_md = archive_blocks_to_markdown(blocks)
    else:
        payload = entry.get("payload") if isinstance(entry.get("payload"), dict) else {}
        new_md = str(payload.get("markdown") or "")
    target = artifact_path(sid, atype, artifacts_dir=artifacts_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp_path.write_text(new_md, encoding="utf-8")
        os.replace(tmp_path, target)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
    _invalidate_archive_safely()
    return target


def delete_archive_artifact(
    entry_id: str,
    *,
    artifacts_dir: str | os.PathLike[str] | None = None,
) -> bool:
    parsed = parse_artifact_entry_id(entry_id)
    if parsed is None:
        return False
    target = artifact_path(parsed[0], parsed[1], artifacts_dir=artifacts_dir)
    if not target.is_file():
        return False
    target.unlink()
    try:
        if target.parent.is_dir() and not any(target.parent.iterdir()):
            target.parent.rmdir()
    except OSError:
        pass
    _invalidate_archive_safely()
    return True


def promote_artifact(
    session_id: str,
    artifact_type: str,
    *,
    target_id: str | None = None,
    target_kind: str = "artifact",
    title: str | None = None,
    tags: Sequence[str] = (),
    remove_working: bool = False,
    artifacts_dir: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Promote a working artifact under `ARTIFACTS_DIR` into an encrypted permanent Archive vault entry."""
    from shell.archive import vault_store
    from shell.archive.graph import archive_graph

    clean_sid = validate_artifact_session_id(session_id)
    clean_type = validate_artifact_type(artifact_type)
    src = artifact_path(clean_sid, clean_type, artifacts_dir=artifacts_dir)
    if not src.is_file():
        raise FileNotFoundError(f"Working artifact not found: {src}")

    raw_md = src.read_text(encoding="utf-8")
    feedback = parse_artifact_feedback(raw_md)
    perm_id = str(target_id or f"archive:promoted:{clean_sid}:{clean_type}").strip()
    eff_title = (title or "").strip() or _infer_artifact_title(clean_sid, clean_type, raw_md)
    merged_tags: list[str] = []
    seen_tags: set[str] = set()
    for raw_tag in ("sebile", "promoted", clean_type, *(tags or ())):
        t = str(raw_tag or "").strip()
        if t and t not in seen_tags:
            seen_tags.add(t)
            merged_tags.append(t)

    entry = {
        "id": perm_id,
        "kind": str(target_kind or "artifact").strip() or "artifact",
        "domain": "archive",
        "parent_id": None,
        "sort_order": 0,
        "title": eff_title,
        "subtitle": f"Promoted {clean_type}.md ({clean_sid})",
        "hero_image": "",
        "tags": merged_tags,
        "keyphrases": [clean_sid, clean_type, *feedback["mentions"][:8]],
        "properties": {"session_id": clean_sid, "artifact_type": clean_type, "status": "promoted"},
        "visibility": ["private"],
        "source_ref": {"adapter": "vault", "native_id": f"{clean_sid}/{clean_type}.md"},
        "payload": {
            "session_id": clean_sid,
            "artifact_type": clean_type,
            "status": "promoted",
            "promoted_from": artifact_entry_id(clean_sid, clean_type),
            "markdown": raw_md,
        },
        "blocks": markdown_to_archive_blocks(raw_md),
        "updated_at": int(time.time()),
    }
    saved = vault_store.put_entry(entry)
    archive_graph.upsert_entry(saved)

    if remove_working:
        working_eid = artifact_entry_id(clean_sid, clean_type)
        delete_archive_artifact(working_eid, artifacts_dir=artifacts_dir)
        vault_store.delete_entry(working_eid)
        archive_graph.remove_entry(working_eid)

    _invalidate_archive_safely()
    return saved


def _append_ledger(cs: dict[str, Any], entry: str) -> None:
    clean = " ".join(str(entry or "").split()).strip()
    if not clean:
        return
    ledger = cs.setdefault("ledger", [])
    if ledger and ledger[-1] == clean:
        return
    ledger.append(clean)
    if len(ledger) > 4:
        del ledger[:-4]


def extract_plan_steps(plan_md: str) -> list[dict[str, Any]]:
    """Extract up to 12 ordered steps from markdown headings or top-level numbered/task items."""
    lines = (plan_md or "").splitlines()
    titles: list[str] = []
    in_fence = False

    # Pass 1: #, ##, ### headings excluding generic boilerplate headings
    for raw in lines:
        s = raw.strip()
        if s.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if s.startswith("#"):
            hashes = len(s) - len(s.lstrip("#"))
            if 1 <= hashes <= 3 and len(s) > hashes and s[hashes] == " ":
                title = _strip_md_inline(s[hashes + 1 :].strip())
                if title and title.lower().rstrip(":") not in _GENERIC_HEADINGS:
                    titles.append(title[:120])

    # Pass 2: numbered items (1. ... / 1) ...) or task/bold bullets if no step headings
    if not titles:
        in_fence = False
        for raw in lines:
            if raw.startswith("  ") or raw.startswith("\t"):
                continue
            s = raw.strip()
            if s.startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence or not s:
                continue
            title = ""
            for num in range(1, 13):
                for sep in (f"{num}. ", f"{num}) "):
                    if s.startswith(sep):
                        title = _strip_md_inline(s[len(sep) :])
                        break
                if title:
                    break
            if not title and (s.startswith("- [ ] ") or s.startswith("- [x] ") or s.startswith("- [X] ")):
                title = _strip_md_inline(s[6:])
            elif not title and s.startswith("- **"):
                end_bold = s.find("**", 4)
                if end_bold != -1:
                    title = _strip_md_inline(s[4:end_bold])
                else:
                    title = _strip_md_inline(s[2:])
            if title:
                titles.append(title[:120])

    if not titles:
        return [{"index": 1, "title": "Carry out approved implementation plan", "status": "pending"}]

    return [
        {"index": idx, "title": title, "status": "pending"}
        for idx, title in enumerate(titles[:12], start=1)
    ]


def record_intent_step(meta: dict[str, Any], intent: str) -> str:
    """Record the active coding intent in `coding_state` and `intent_chain` without duplicating consecutive entries."""
    clean = " ".join(str(intent or "").split()).strip()[:160]
    if not clean or not isinstance(meta, dict):
        return clean
    cs = meta.setdefault("coding_state", {})
    cs["intent"] = clean
    ic = meta.get("intent_chain")
    if not isinstance(ic, dict):
        ic = {}
    history = [str(x).strip() for x in (ic.get("history") or ()) if str(x).strip()]
    prev = str(ic.get("current") or "").strip()
    if prev and prev != clean and (not history or history[-1] != prev):
        history.append(prev)
        if len(history) > 8:
            del history[:-8]
    ic["current"] = clean
    ic["history"] = history
    meta["intent_chain"] = ic
    return clean


def active_plan_step_summary(meta: dict[str, Any] | None) -> tuple[int, str]:
    """Return `(step_index, step_title)` for the current `in_progress` or next unfinished `/plan` step."""
    if not isinstance(meta, dict) or not has_active_plan(meta):
        return 0, ""
    steps = (meta.get("coding_state") or {}).get("steps") or []
    in_prog = next((s for s in steps if s.get("status") == "in_progress"), None)
    target = in_prog or next((s for s in steps if s.get("status") not in ("done", "skipped")), None)
    if not isinstance(target, dict):
        return 0, ""
    return int(target.get("index") or 0), str(target.get("title") or "").strip()


def stage_plan(meta: dict[str, Any], plan_md: str) -> None:
    """Persist the latest proposed conversational plan so follow-up approval survives history trimming."""
    cs = meta.setdefault("coding_state", {})
    cs["staged_plan_markdown"] = (plan_md or "").strip()[:4000]


def has_staged_plan(meta: dict[str, Any] | None) -> bool:
    if not isinstance(meta, dict):
        return False
    cs = meta.get("coding_state")
    return isinstance(cs, dict) and bool(str(cs.get("staged_plan_markdown") or "").strip())


def activate_plan(meta: dict[str, Any], plan_md: str) -> dict[str, Any]:
    """Activate an approved plan, preserving done/skipped status for matching step titles."""
    clean = (plan_md or "").strip()[:4000]
    cs = meta.setdefault("coding_state", {})
    prior_status = {
        str(s.get("title") or "").strip().lower(): s.get("status")
        for s in (cs.get("steps") or [])
        if s.get("status") in ("done", "skipped")
    }
    new_steps = extract_plan_steps(clean)
    for st in new_steps:
        prev = prior_status.get(st["title"].lower())
        if prev:
            st["status"] = prev
    cs["plan_markdown"] = clean
    cs["steps"] = new_steps
    cs["active"] = any(s.get("status") not in ("done", "skipped") for s in new_steps)
    cs.setdefault("ledger", [])
    return cs


def has_active_plan(meta: dict[str, Any] | None) -> bool:
    if not isinstance(meta, dict):
        return False
    cs = meta.get("coding_state")
    if not isinstance(cs, dict) or not cs.get("active"):
        return False
    return any(s.get("status") not in ("done", "skipped") for s in (cs.get("steps") or []))


def format_plan_checklist(cs: dict[str, Any]) -> str:
    steps = cs.get("steps") or []
    done_count = sum(1 for s in steps if s.get("status") in ("done", "skipped"))
    lines = [f"[Plan Progress: {done_count}/{len(steps)} done]"]
    for s in steps:
        marker = _STATUS_MARKERS.get(s.get("status", "pending"), "[ ]")
        lines.append(f"{s.get('index')}. {marker} {s.get('title', '')}")
    return "\n".join(lines)


def update_step_status(meta: dict[str, Any], step: int, status: str, note: str = "") -> str:
    norm = str(status or "").strip().lower()
    if norm in ("completed", "complete"):
        norm = "done"
    if norm not in _VALID_STATUSES:
        return "Error: status must be pending, in_progress, done, skipped, or clear."

    cs = meta.setdefault("coding_state", {})
    steps = cs.get("steps") or []
    try:
        step_num = int(step)
    except (TypeError, ValueError):
        return "Error: step must be an integer."

    if step_num == 0 and norm in ("done", "clear", "skipped"):
        if norm == "clear":
            cs["steps"] = []
            cs["plan_markdown"] = ""
        else:
            for s in steps:
                s["status"] = "done"
        cs["active"] = False
        if note and note.strip():
            _append_ledger(cs, note.strip()[:140])
        return "[Plan completed and cleared]"

    if not steps:
        return "Error: No active implementation plan in this session."

    target = next((s for s in steps if s.get("index") == step_num), None)
    if target is None:
        return f"Error: Step {step_num} out of range (1..{len(steps)})."

    target["status"] = "pending" if norm == "clear" else norm
    if norm == "in_progress":
        record_intent_step(meta, f"Step {step_num}: {target.get('title', '')}")
    if note and note.strip():
        _append_ledger(cs, f"Step {step_num} ({target['status']}): {note.strip()[:140]}")

    if all(s.get("status") in ("done", "skipped") for s in steps):
        cs["active"] = False
        cs.pop("intent", None)

    return format_plan_checklist(cs)


def format_coding_state_block(
    meta: dict[str, Any] | None,
    *,
    recalled_notes: Sequence[Mapping[str, Any]] | None = None,
) -> str:
    if not isinstance(meta, dict) and not recalled_notes:
        return ""
    cs = (meta.get("coding_state") or {}) if isinstance(meta, dict) else {}
    if isinstance(cs, dict) and cs.get("coding_ended") and not (isinstance(meta, dict) and has_active_plan(meta)):
        return ""
    last_turn = (meta.get("last_coding_turn") or {}) if isinstance(meta, dict) else {}
    ic = (meta.get("intent_chain") or {}) if isinstance(meta, dict) else {}
    sections: list[str] = []

    if isinstance(cs, dict) and isinstance(meta, dict) and has_active_plan(meta):
        sections.append(
            "## Active Implementation Plan (# ACTIVE IMPLEMENTATION PLAN)\n"
            + format_plan_checklist(cs)
            + '\nCall `update_plan_step(step=N, status="in_progress"|"done", note="...")` as you start and finish each step. '
            "Resume from the first unfinished step.\n\n"
            + str(cs.get("plan_markdown") or "")
        )

    raw_intent = (
        (cs.get("intent") if isinstance(cs, dict) else None)
        or (ic.get("current") if isinstance(ic, dict) else None)
        or (last_turn.get("objective") if isinstance(last_turn, dict) else None)
        or ""
    )
    active_intent = str(raw_intent).strip()
    prior_intents = [
        str(x).strip()
        for x in ((ic.get("history") if isinstance(ic, dict) else None) or ())
        if str(x).strip() and str(x).strip() != active_intent
    ]
    if active_intent:
        intent_lines = ["## Active Intent", f"- **Current Goal:** {active_intent}"]
        if prior_intents:
            intent_lines.append("- **Intent Trail:** " + " -> ".join(prior_intents[-4:]))
        sections.append("\n".join(intent_lines))

    ledger_items = [
        str(x).strip()
        for x in ((cs.get("ledger") if isinstance(cs, dict) else None) or ())
        if str(x).strip()
    ]
    note_lines: list[str] = []
    seen_note_bodies: set[str] = set()
    for n in (recalled_notes or ())[:3]:
        if not isinstance(n, Mapping):
            continue
        body = " ".join(str(n.get("content") or "").split()).strip()
        if not body or body in seen_note_bodies:
            continue
        seen_note_bodies.add(body)
        kps = [str(k).strip().lower() for k in (n.get("keyphrases") or ()) if str(k).strip()]
        is_wb = str(n.get("id") or "").startswith("wb_summary_") or "whiteboard_summary" in kps
        label = "[Whiteboard Summary] " if is_wb else "[Recent Note] "
        note_lines.append(f"- {label}{body[:420]}")
    if not note_lines:
        for item in ledger_items[-2:]:
            note_lines.append(f"- {item[:180]}")
    if note_lines:
        sections.append("## Coding Whiteboard (Bounded Context)\n" + "\n".join(note_lines))

    if isinstance(last_turn, dict) and any(
        last_turn.get(k) for k in ("objective", "latest_direction", "technical_summary", "edited_files", "read_files")
    ):
        lines: list[str] = ["## Prior Coding Session State"]
        if last_turn.get("objective"):
            lines.append(f"- **Objective:** {last_turn['objective']}")
        if last_turn.get("latest_direction"):
            lines.append(f"- **Latest Direction:** {last_turn['latest_direction']}")
        if last_turn.get("edited_files"):
            lines.append(f"- **Edited Files:** {', '.join(last_turn['edited_files'])}")
        if last_turn.get("read_files"):
            lines.append(f"- **Read Files:** {', '.join(last_turn['read_files'])}")
        if last_turn.get("technical_summary"):
            lines.append(f"- **Summary:** {last_turn['technical_summary']}")
        sections.append("\n".join(lines))

    if not sections:
        return ""

    header = (
        "# CODING WHITEBOARD (Persisted Across Turns)\n"
        "You are viewing your persisted coding whiteboard—it stays hidden during casual chat and automatically re-opens whenever coding work begins or resumes.\n\n"
    )
    return header + "\n\n".join(sections)


def record_last_coding_turn(
    meta: dict[str, Any],
    *,
    objective: str = "",
    latest_direction: str = "",
    technical_summary: str,
    edited_files: list[str],
    read_files: list[str],
    oasis_forms: list[str] | None = None,
    git_diff_stat: str = "",
) -> None:
    """Persist structured non-plan coding handoff in encrypted session metadata."""
    if not isinstance(meta, dict):
        return

    def _clean_list(items: Sequence[str] | None) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for raw in items or ():
            s = str(raw or "").strip()
            if s and s not in seen:
                seen.add(s)
                out.append(s)
            if len(out) >= 12:
                break
        return out

    existing = meta.get("last_coding_turn") or {}
    persisted_objective = str(existing.get("objective") or "").strip()
    clean_objective = str(objective or "").strip() or persisted_objective

    def _merge_list(field: str, current: Sequence[str] | None) -> list[str]:
        combined = [
            *(existing.get(field) or ()),
            *(current or ()),
        ]
        return _clean_list([str(item) for item in combined])

    meta["last_coding_turn"] = {
        "objective": clean_objective[:700],
        "latest_direction": str(latest_direction or "").strip()[:700],
        "technical_summary": str(technical_summary or "").strip()[:2400],
        "edited_files": _merge_list("edited_files", edited_files),
        "read_files": _merge_list("read_files", read_files),
    }
