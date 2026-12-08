"""Encrypted session-persisted implementation plan & work ledger helpers (zero regex)."""

from __future__ import annotations

import json
from typing import Any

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


def _strip_md_inline(text: str) -> str:
    return text.replace("**", "").replace("__", "").replace("`", "").strip()


def _append_ledger(cs: dict[str, Any], entry: str) -> None:
    clean = " ".join(str(entry or "").split()).strip()
    if not clean:
        return
    ledger = cs.setdefault("ledger", [])
    if ledger and ledger[-1] == clean:
        return
    ledger.append(clean)
    if len(ledger) > 12:
        del ledger[:-12]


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


def stage_plan(meta: dict[str, Any], plan_md: str) -> None:
    """Persist the latest proposed ```sanctuary-plan block so Proceed survives history trimming."""
    cs = meta.setdefault("coding_state", {})
    cs["staged_plan_markdown"] = (plan_md or "").strip()[:4000]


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
    if note and note.strip():
        _append_ledger(cs, f"Step {step_num} ({target['status']}): {note.strip()[:140]}")

    if all(s.get("status") in ("done", "skipped") for s in steps):
        cs["active"] = False

    return format_plan_checklist(cs)


def format_coding_state_block(meta: dict[str, Any] | None) -> str:
    cs = (meta or {}).get("coding_state") or {}
    if not isinstance(cs, dict) or not has_active_plan(meta):
        return ""
    return (
        "# ACTIVE IMPLEMENTATION PLAN (Persisted Across Turns)\n"
        + format_plan_checklist(cs)
        + '\nCall `update_plan_step(step=N, status="in_progress"|"done", note="...")` as you start and finish each step. '
        "Resume from the first unfinished step.\n\n"
        + str(cs.get("plan_markdown") or "")
    )


def record_last_coding_turn(
    meta: dict[str, Any],
    *,
    objective: str = "",
    latest_direction: str = "",
    technical_summary: str,
    edited_files: list[str],
    read_files: list[str],
    oasis_forms: list[str],
    git_diff_stat: str = "",
) -> None:
    """Persist structured non-plan coding handoff in encrypted session metadata."""
    if not isinstance(meta, dict):
        return

    def _clean_list(items: list[str]) -> list[str]:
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
    clean_objective = persisted_objective or str(objective or "").strip()
    def _merge_list(field: str, current: list[str]) -> list[str]:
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
        "oasis_forms": _merge_list("oasis_forms", oasis_forms),
        "git_diff_stat": str(git_diff_stat or "").strip()[:1200],
    }


def format_last_coding_turn_block(meta: dict[str, Any] | None) -> str:
    """Format `[Prior Coding Turn Handoff]` for follow-up/revision coding turns."""
    lct = (meta or {}).get("last_coding_turn") if isinstance(meta, dict) else None
    if not isinstance(lct, dict):
        return ""
    lines: list[str] = []
    edited = [str(p).strip() for p in (lct.get("edited_files") or ()) if str(p).strip()]
    read = [str(p).strip() for p in (lct.get("read_files") or ()) if str(p).strip()]
    forms = [str(f).strip() for f in (lct.get("oasis_forms") or ()) if str(f).strip()]
    diff_stat = str(lct.get("git_diff_stat") or "").strip()
    tech_sum = str(lct.get("technical_summary") or "").strip()
    objective = str(lct.get("objective") or "").strip()
    direction = str(lct.get("latest_direction") or "").strip()
    if objective:
        lines.append("Objective: " + objective)
    if direction:
        lines.append("Latest direction: " + direction)
    if edited:
        lines.append("Edited files: " + ", ".join(edited))
    if read:
        lines.append("Read files: " + ", ".join(read))
    if forms:
        lines.append("Oasis forms: " + ", ".join(forms))
    if diff_stat:
        lines.append("Working tree diff:\n" + diff_stat)
    if tech_sum:
        lines.append("Technical summary:\n" + tech_sum)
    if not lines:
        return ""
    return "[Prior Coding Turn Handoff]\n" + "\n".join(lines)
