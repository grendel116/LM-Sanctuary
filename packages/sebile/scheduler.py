"""Sebile supervisor & Quest automation scheduler (parallel WorktreeSandbox fan-out + verifier gates, zero regex)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import inspect
import json
import os
from pathlib import Path
import threading
from typing import Any

from sanctuary.core import quest_manager
from sebile.artifacts import (
    _resolve_artifacts_dir,
    artifact_entry_id,
    parse_artifact_feedback,
    promote_artifact,
    read_artifact,
    strip_inline_directives,
    validate_artifact_session_id,
    write_artifact,
)
from sebile.types import ProgramPayload, RunResult
from sebile.worktrees import WorktreeMergeError, WorktreeSandbox
from shell import paths as _shell_paths

_STOP_EVENT = threading.Event()
_THREAD: threading.Thread | None = None
_LOCK = threading.Lock()


@dataclass(slots=True)
class SubtaskSpec:
    """Single decomposed unit of work executed inside an isolated `WorktreeSandbox`."""

    id: str
    title: str
    prompt: str = ""
    program_id: str = "sebile"
    payload: ProgramPayload | None = None
    depends_on: list[str] = field(default_factory=list)
    verifier: str = "auto"  # "auto" | "gecko-verifier" | "forge-pack" | "none"
    verifier_args: dict[str, Any] = field(default_factory=dict)
    status: str = "pending"


@dataclass(slots=True)
class SubtaskOutcome:
    """Structured result recorded for each subtask in a scheduled execution."""

    id: str
    title: str
    status: str  # "merged" | "done" | "skipped" | "failed"
    program_id: str
    run_result: RunResult | None = None
    verified: bool = False
    verifier_used: str = "none"
    verifier_output: str = ""
    diff: str = ""
    touched_paths: list[str] = field(default_factory=list)
    checkpoint: dict[str, Any] | None = None
    error: str | None = None


@dataclass(slots=True)
class ScheduleResult:
    """Aggregate result returned by `SebileScheduler.execute_plan`."""

    session_id: str
    status: str  # "completed" | "partial" | "failed"
    subtasks: list[SubtaskOutcome]
    plan_path: Path
    task_path: Path
    walkthrough_path: Path
    promoted_entry: dict[str, Any] | None = None

    @property
    def ok(self) -> bool:
        return self.status == "completed"


def _clean_slug_id(raw: str, fallback: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in str(raw or "").strip())
    return cleaned.strip("_-")[:48] or fallback


def _extract_leading_at_program(text: str) -> tuple[str, str]:
    tokens = text.split()
    program = ""
    kept: list[str] = []
    for tok in tokens:
        if not program and tok.startswith("@") and len(tok) > 1:
            cand = tok[1:].strip(".,;:()[]{}")
            if cand and all(ch.isalnum() or ch in ("-", "_") for ch in cand):
                program = cand
                continue
        kept.append(tok)
    return " ".join(kept).strip(), program


def _infer_verifier_kind(text: str, program_id: str, diff_text: str = "") -> str:
    pid = (program_id or "").strip().lower()
    haystack = f"{pid}\n{text}\n{diff_text}".lower()
    oasis_tokens = (
        "oasis-specialist",
        "oasis-modeler",
        ".oesm",
        ".oesp",
        ".oesl",
        "loadorder.yaml",
        "forge-pack",
        "forge_pack",
        "packages/oasis/",
    )
    if any(tok in haystack for tok in oasis_tokens):
        return "forge-pack"
    browser_tokens = (
        "gecko-verifier",
        "gecko",
        "packages/browser/",
        "browser_action",
        "webextension",
        "/web/",
        "components/",
    )
    if any(tok in haystack for tok in browser_tokens):
        return "gecko-verifier"
    return "none"


def _strip_plan_prefix(goal_or_plan: str) -> str:
    text = str(goal_or_plan or "").strip()
    if text.lower().startswith("/plan"):
        rest = text[5:].strip()
        if rest:
            return rest
    return text


def _llm_decompose_goal(clean_goal: str) -> list[dict[str, Any]] | None:
    try:
        from shell import v1_client

        if not v1_client.is_v1_enabled(require_coop_extensions=False):
            return None
        res = v1_client.chat_completion_step(
            [
                {
                    "role": "system",
                    "content": (
                        "Decompose the software goal into a compact JSON array of independent subtasks. "
                        'Each item: {"id","title","program_id","depends_on":[...],"verifier":"auto|gecko-verifier|forge-pack|none"}.'
                    ),
                },
                {"role": "user", "content": clean_goal},
            ],
            tier="fast",
            temperature=0.1,
            timeout=15.0,
        )
        raw = str(res.get("content") or "").strip()
        start = raw.find("[")
        end = raw.rfind("]")
        if start == -1 or end <= start:
            return None
        parsed = json.loads(raw[start : end + 1])
        return parsed if isinstance(parsed, list) and parsed else None
    except Exception:
        return None


def decompose_plan_to_subtasks(
    goal_or_plan: str,
    *,
    default_program: str = "sebile",
    use_llm: bool = False,
) -> list[SubtaskSpec]:
    """Parse `/plan` markdown or goal text into an ordered `SubtaskSpec` DAG (zero regex)."""
    clean_input = _strip_plan_prefix(goal_or_plan)
    if not clean_input:
        raise ValueError("goal_or_plan must be non-empty")

    raw_items: list[tuple[str, str, dict[str, str]]] = []
    in_fence = False
    for raw_line in clean_input.replace("\r\n", "\n").split("\n"):
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not stripped:
            continue

        item_status = "pending"
        body = ""
        if stripped.startswith(("- ", "* ")):
            rest = stripped[2:].lstrip()
            for marker, st_name in (
                ("[x]", "done"),
                ("[X]", "done"),
                ("[-]", "skipped"),
                ("[~]", "pending"),
                ("[ ]", "pending"),
            ):
                if rest.startswith(marker):
                    item_status = st_name
                    body = rest[len(marker) :].strip()
                    break
            else:
                body = rest
        else:
            dot = stripped.find(". ")
            paren = stripped.find(") ")
            sep_idx = dot if (dot > 0 and stripped[:dot].isdigit()) else (paren if (paren > 0 and stripped[:paren].isdigit()) else -1)
            if sep_idx != -1:
                rest = stripped[sep_idx + 2 :].lstrip()
                for marker, st_name in (("[x]", "done"), ("[X]", "done"), ("[-]", "skipped"), ("[ ]", "pending")):
                    if rest.startswith(marker):
                        item_status = st_name
                        body = rest[len(marker) :].strip()
                        break
                else:
                    body = rest
            elif stripped.startswith("## "):
                cand = stripped[3:].strip()
                if cand and cand.lower().rstrip(":") not in ("goal", "plan", "tasks", "task", "summary", "verification"):
                    body = cand

        if body:
            title_no_dir, directives = strip_inline_directives(body)
            clean_title, at_prog = _extract_leading_at_program(title_no_dir)
            if at_prog and "program" not in directives:
                directives["program"] = at_prog
            raw_items.append((clean_title or body, item_status, directives))

    if not raw_items and use_llm:
        llm_rows = _llm_decompose_goal(clean_input)
        if llm_rows:
            specs: list[SubtaskSpec] = []
            for idx, row in enumerate(llm_rows[:12], 1):
                if not isinstance(row, dict) or not str(row.get("title") or "").strip():
                    continue
                sid = _clean_slug_id(str(row.get("id") or f"step_{idx}"), f"step_{idx}")
                pid = str(row.get("program_id") or default_program).strip() or default_program
                title = str(row.get("title")).strip()
                ver = str(row.get("verifier") or "auto").strip().lower()
                if ver == "auto":
                    ver = _infer_verifier_kind(title, pid)
                deps = [
                    _clean_slug_id(str(d), "")
                    for d in (row.get("depends_on") or ())
                    if str(d).strip()
                ]
                specs.append(
                    SubtaskSpec(
                        id=sid,
                        title=title,
                        prompt=str(row.get("prompt") or title),
                        program_id=pid,
                        depends_on=[d for d in deps if d and d != sid],
                        verifier=ver,
                    )
                )
            if specs:
                return specs

    if not raw_items:
        raw_items.append((clean_input.splitlines()[0].strip()[:200], "pending", {}))

    specs = []
    seen_ids: set[str] = set()
    for idx, (title, item_status, directives) in enumerate(raw_items[:12], 1):
        sid = _clean_slug_id(directives.get("id") or f"step_{idx}", f"step_{idx}")
        while sid in seen_ids:
            sid = f"{sid}_{idx}"
        seen_ids.add(sid)
        pid = directives.get("program") or default_program or "sebile"
        raw_deps = directives.get("after") or directives.get("depends_on") or ""
        deps = [_clean_slug_id(p, "") for p in raw_deps.split(",") if p.strip()]
        ver = (directives.get("verify") or "auto").strip().lower()
        if ver == "auto":
            ver = _infer_verifier_kind(title, pid)
        specs.append(
            SubtaskSpec(
                id=sid,
                title=title,
                prompt=f"{title}\n\nGoal context:\n{clean_input}",
                program_id=pid,
                depends_on=[d for d in deps if d and d != sid],
                verifier=ver,
                status=item_status,
            )
        )
    return specs


def render_task_markdown(
    goal: str,
    subtasks: Sequence[SubtaskSpec],
    *,
    user_comments: Sequence[str] = (),
) -> str:
    """Render `task.md` checklist preserving inline directives and user comments."""
    lines = [f"# Task Checklist: {goal.strip().splitlines()[0][:100] if goal.strip() else 'Sebile Plan'}", ""]
    marker_map = {"done": "[x]", "in_progress": "[~]", "skipped": "[-]", "pending": "[ ]", "failed": "[ ]"}
    for spec in subtasks:
        marker = marker_map.get(spec.status, "[ ]")
        tags = f"[id={spec.id}] [program={spec.program_id}]"
        if spec.depends_on:
            tags += f" [after={','.join(spec.depends_on)}]"
        if spec.verifier and spec.verifier != "none":
            tags += f" [verify={spec.verifier}]"
        lines.append(f"- {marker} {spec.title} {tags}")
    if user_comments:
        lines.append("")
        for comment in user_comments:
            if str(comment or "").strip():
                lines.append(f"> [user]: {str(comment).strip()}")
    return "\n".join(lines) + "\n"


def render_walkthrough_markdown(
    goal: str,
    outcomes: Sequence[SubtaskOutcome],
    *,
    plan_entry_id: str = "",
    task_entry_id: str = "",
) -> str:
    """Render `walkthrough.md` summarizing merged/verified subtasks and Archive backlinks."""
    heading = goal.strip().splitlines()[0][:100] if goal.strip() else "Sebile Execution"
    lines = [f"# Walkthrough: {heading}", ""]
    refs = [f"[[{ref}]]" for ref in (plan_entry_id, task_entry_id) if ref]
    if refs:
        lines.append(f"Linked artifacts: {' · '.join(refs)}")
        lines.append("")
    lines.append("## Subtasks")
    for oc in outcomes:
        files_text = f" (`{', '.join(oc.touched_paths[:6])}`)" if oc.touched_paths else ""
        ver_text = f" [verifier={oc.verifier_used}: {'PASS' if oc.verified else oc.verifier_output or 'FAIL'}]"
        err_text = f" — Error: {oc.error}" if oc.error else ""
        lines.append(f"- `{oc.id}` ({oc.program_id}) -> **{oc.status}**{files_text}{ver_text}{err_text}")
    return "\n".join(lines) + "\n"


class SebileScheduler:
    """Multi-worker supervisor decomposing `/plan` goals across parallel `WorktreeSandbox` workers."""

    def __init__(
        self,
        *,
        repo_dir: str | os.PathLike[str] | None = None,
        artifacts_dir: str | os.PathLike[str] | None = None,
        worktrees_dir: str | os.PathLike[str] | None = None,
        max_workers: int = 4,
        runner_fn: Callable[..., RunResult] | None = None,
        verifier_fn: Callable[..., Any] | None = None,
    ) -> None:
        self.repo_dir = Path(repo_dir).expanduser().resolve() if repo_dir is not None else Path(_shell_paths.ROOT_DIR).resolve()
        self.artifacts_dir = Path(artifacts_dir).expanduser().resolve() if artifacts_dir is not None else None
        self.worktrees_dir = Path(worktrees_dir).expanduser().resolve() if worktrees_dir is not None else None
        self.max_workers = max(1, int(max_workers or 1))
        self._runner_fn = runner_fn
        self._verifier_fn = verifier_fn

    def _effective_artifacts_dir(self) -> Path:
        return _resolve_artifacts_dir(self.artifacts_dir).expanduser().resolve()

    def _resolve_payload(self, spec: SubtaskSpec) -> ProgramPayload:
        if isinstance(spec.payload, ProgramPayload):
            return spec.payload
        from sanctuary.core import program_config

        try:
            payload = program_config.load_program(spec.program_id or "sebile")
        except Exception:
            payload = ProgramPayload(id=spec.program_id or "sebile", allowed_tools=["*"])
        if not payload.allowed_tools:
            payload = ProgramPayload(
                id=payload.id,
                name=payload.name,
                description=payload.description,
                persona_prompt=payload.persona_prompt,
                model_tier=payload.model_tier,
                allowed_tools=["*"],
                skills=payload.skills,
                max_iterations=payload.max_iterations,
                token_budget=payload.token_budget,
                requires_worktree=payload.requires_worktree,
            )
        return payload

    def _invoke_runner(self, payload: ProgramPayload, task_prompt: str, wt_path: Path, session_id: str, *, read_only: bool) -> RunResult:
        fn = self._runner_fn
        if fn is None:
            from sebile import runner as sebile_runner

            fn = sebile_runner.run_program
        return fn(payload, task_prompt, wt_path, session_id=session_id, read_only=read_only)

    async def _verify_subtask(
        self,
        spec: SubtaskSpec,
        payload: ProgramPayload,
        wt_path: Path,
        diff_text: str,
        session_id: str,
    ) -> tuple[bool, str, str]:
        if self._verifier_fn is not None:
            if inspect.iscoroutinefunction(self._verifier_fn):
                res = await self._verifier_fn(spec, wt_path, diff_text)
            else:
                res = await asyncio.to_thread(self._verifier_fn, spec, wt_path, diff_text)
                if inspect.isawaitable(res):
                    res = await res
            if isinstance(res, tuple):
                return bool(res[0]), spec.verifier, str(res[1] if len(res) > 1 else "")
            return bool(res), spec.verifier, "custom verifier"

        eff_verifier = (spec.verifier or "auto").strip().lower()
        if eff_verifier == "auto":
            eff_verifier = _infer_verifier_kind(f"{spec.title}\n{spec.prompt}", payload.id, diff_text)

        if eff_verifier == "none":
            return True, "none", "verification skipped"

        if eff_verifier == "forge-pack":
            from sebile.tools import ToolContext, execute_tool

            loadorder_path = str(spec.verifier_args.get("loadorder_path") or "packages/oasis/plugins/loadorder.yaml")
            ctx = ToolContext(workdir=wt_path, program_id=payload.id, session_id=session_id, read_only=True)
            out = await asyncio.to_thread(
                execute_tool,
                "forge_pack",
                {"subcommand": "validate", "loadorder_path": loadorder_path},
                ctx,
                allowed_tools=["forge_pack"],
                catch_errors=True,
            )
            ok = not str(out or "").lstrip().startswith("Error:")
            return ok, "forge-pack", str(out or "")

        if eff_verifier == "gecko-verifier":
            from sanctuary.core import program_config

            try:
                v_payload = program_config.load_program("gecko-verifier")
            except Exception:
                v_payload = ProgramPayload(
                    id="gecko-verifier",
                    name="Gecko Verifier",
                    model_tier="fast",
                    allowed_tools=["read_file", "search_code", "browser_action", "open_in_browser", "http_probe"],
                )
            verify_prompt = (
                f"Verify subtask `{spec.id}` ({spec.title}) inside `{wt_path}`.\n"
                f"Unified diff to review:\n```diff\n{diff_text or '(no changes)'}\n```"
            )
            v_res = await asyncio.to_thread(
                self._invoke_runner,
                v_payload,
                verify_prompt,
                wt_path,
                f"{session_id}:verify:{spec.id}",
                read_only=True,
            )
            summary = str(v_res.summary or v_res.error or "").strip()
            ok = bool(v_res.ok) and not summary.upper().startswith(("FAIL:", "FAILED:"))
            return ok, "gecko-verifier", summary

        raise ValueError(f"Unknown verifier kind {eff_verifier!r} for subtask {spec.id!r}")

    @staticmethod
    def _validate_dag(specs: Sequence[SubtaskSpec]) -> dict[str, SubtaskSpec]:
        by_id: dict[str, SubtaskSpec] = {}
        for spec in specs:
            if spec.id in by_id:
                raise ValueError(f"Duplicate subtask id: {spec.id!r}")
            by_id[spec.id] = spec
        for spec in specs:
            for dep in spec.depends_on:
                if dep not in by_id:
                    raise ValueError(f"Subtask {spec.id!r} depends on unknown id {dep!r}")
                if dep == spec.id:
                    raise ValueError(f"Subtask {spec.id!r} cannot depend on itself")

        visiting: set[str] = set()
        visited: set[str] = set()

        def _visit(nid: str) -> None:
            if nid in visited:
                return
            if nid in visiting:
                raise ValueError(f"Cycle detected in subtask dependencies involving {nid!r}")
            visiting.add(nid)
            for dep in by_id[nid].depends_on:
                _visit(dep)
            visiting.remove(nid)
            visited.add(nid)

        for nid in by_id:
            _visit(nid)
        return by_id

    async def execute_plan(
        self,
        session_id: str,
        goal_or_plan: str,
        *,
        subtasks: Sequence[SubtaskSpec] | None = None,
        default_program: str = "sebile",
        use_llm_decompose: bool = False,
        promote_on_complete: bool = False,
    ) -> ScheduleResult:
        """Decompose `/plan` into `task.md`, run DAG waves in parallel `WorktreeSandbox`es, verify & merge."""
        clean_sid = validate_artifact_session_id(session_id)
        art_dir = self._effective_artifacts_dir()
        existing_task_md = read_artifact(clean_sid, "task", artifacts_dir=art_dir)
        existing_plan_md = read_artifact(clean_sid, "plan", artifacts_dir=art_dir)
        task_fb = parse_artifact_feedback(existing_task_md)
        plan_fb = parse_artifact_feedback(existing_plan_md)
        user_comments = list(dict.fromkeys([*plan_fb["user_comments"], *task_fb["user_comments"]]))
        done_by_title = {
            s["title"].strip().lower(): s["status"]
            for s in task_fb["steps"]
            if s["status"] in ("done", "skipped")
        }

        spec_list = list(subtasks) if subtasks is not None else decompose_plan_to_subtasks(
            goal_or_plan, default_program=default_program, use_llm=use_llm_decompose
        )
        for spec in spec_list:
            prior_status = done_by_title.get(spec.title.strip().lower())
            if prior_status in ("done", "skipped"):
                spec.status = prior_status
        by_id = self._validate_dag(spec_list)

        clean_goal = _strip_plan_prefix(goal_or_plan)
        plan_path = write_artifact(
            clean_sid,
            "plan",
            clean_goal,
            artifacts_dir=art_dir,
            preserve_user_edits=False,
        )
        task_path = write_artifact(
            clean_sid,
            "task",
            render_task_markdown(clean_goal, spec_list, user_comments=user_comments),
            artifacts_dir=art_dir,
            preserve_user_edits=False,
        )

        outcomes_by_id: dict[str, SubtaskOutcome] = {}
        for spec in spec_list:
            if spec.status in ("done", "skipped"):
                outcomes_by_id[spec.id] = SubtaskOutcome(
                    id=spec.id,
                    title=spec.title,
                    status=spec.status,
                    program_id=spec.program_id,
                    verified=(spec.status == "done"),
                    verifier_used="prior_checkbox",
                )

        semaphore = asyncio.Semaphore(self.max_workers)
        comment_block = (
            "\n\n# USER COMMENTS\n" + "\n".join(f"- {c}" for c in user_comments)
            if user_comments
            else ""
        )

        async def _execute_one(spec: SubtaskSpec):
            wt_id = _clean_slug_id(f"{clean_sid}__{spec.id}", spec.id)
            sandbox = WorktreeSandbox(
                wt_id,
                repo_dir=self.repo_dir,
                worktrees_dir=self.worktrees_dir,
                session_id=clean_sid,
                merge_on_verify=False,
            )
            async with semaphore:
                await sandbox.__aenter__()
                try:
                    payload = self._resolve_payload(spec)
                    prompt = (spec.prompt or spec.title) + comment_block
                    run_res = await asyncio.to_thread(
                        self._invoke_runner,
                        payload,
                        prompt,
                        sandbox.path,
                        f"{clean_sid}:{spec.id}",
                        read_only=False,
                    )
                    diff_text = await sandbox.extract_diff()
                    if run_res.ok:
                        verified, v_used, v_out = await self._verify_subtask(
                            spec, payload, sandbox.path, diff_text, clean_sid
                        )
                    else:
                        verified, v_used, v_out = False, spec.verifier, run_res.error or run_res.summary or "worker failed"
                    return spec, sandbox, run_res, verified, v_used, v_out, diff_text, None
                except Exception as exc:
                    return spec, sandbox, None, False, spec.verifier, "", "", f"{type(exc).__name__}: {exc}"

        while True:
            pending = [s for s in spec_list if s.id not in outcomes_by_id]
            if not pending:
                break

            blocked_any = False
            for spec in pending:
                if any(outcomes_by_id.get(dep) and outcomes_by_id[dep].status == "failed" for dep in spec.depends_on):
                    spec.status = "skipped"
                    outcomes_by_id[spec.id] = SubtaskOutcome(
                        id=spec.id,
                        title=spec.title,
                        status="skipped",
                        program_id=spec.program_id,
                        error="Skipped because a dependency failed.",
                    )
                    blocked_any = True
            if blocked_any:
                write_artifact(
                    clean_sid,
                    "task",
                    render_task_markdown(clean_goal, spec_list, user_comments=user_comments),
                    artifacts_dir=art_dir,
                    preserve_user_edits=False,
                )
                continue

            ready = [
                s
                for s in pending
                if all(dep in outcomes_by_id and outcomes_by_id[dep].status != "failed" for dep in s.depends_on)
            ]
            if not ready:
                break

            for spec in ready:
                spec.status = "in_progress"
            write_artifact(
                clean_sid,
                "task",
                render_task_markdown(clean_goal, spec_list, user_comments=user_comments),
                artifacts_dir=art_dir,
                preserve_user_edits=False,
            )

            wave_results = await asyncio.gather(*(_execute_one(spec) for spec in ready))
            for spec, sandbox, run_res, verified, v_used, v_out, diff_text, run_err in wave_results:
                try:
                    if run_err is not None or not (run_res and run_res.ok and verified):
                        spec.status = "failed"
                        err_msg = run_err or (run_res.error if run_res and run_res.error else v_out or "verification failed")
                        outcomes_by_id[spec.id] = SubtaskOutcome(
                            id=spec.id,
                            title=spec.title,
                            status="failed",
                            program_id=spec.program_id,
                            run_result=run_res,
                            verified=bool(verified),
                            verifier_used=v_used,
                            verifier_output=v_out,
                            diff=diff_text,
                            error=err_msg,
                        )
                    else:
                        sandbox.mark_verified(True)
                        merge_res = await sandbox.merge()
                        spec.status = "done"
                        outcomes_by_id[spec.id] = SubtaskOutcome(
                            id=spec.id,
                            title=spec.title,
                            status="merged",
                            program_id=spec.program_id,
                            run_result=run_res,
                            verified=True,
                            verifier_used=v_used,
                            verifier_output=v_out,
                            diff=diff_text,
                            touched_paths=list(merge_res.get("touched_paths") or []),
                            checkpoint=merge_res.get("checkpoint"),
                        )
                except WorktreeMergeError as exc:
                    spec.status = "failed"
                    outcomes_by_id[spec.id] = SubtaskOutcome(
                        id=spec.id,
                        title=spec.title,
                        status="failed",
                        program_id=spec.program_id,
                        run_result=run_res,
                        verified=bool(verified),
                        verifier_used=v_used,
                        verifier_output=v_out,
                        diff=diff_text,
                        error=str(exc),
                    )
                finally:
                    await sandbox.__aexit__(None, None, None)

            write_artifact(
                clean_sid,
                "task",
                render_task_markdown(clean_goal, spec_list, user_comments=user_comments),
                artifacts_dir=art_dir,
                preserve_user_edits=False,
            )

        ordered_outcomes = [outcomes_by_id[s.id] for s in spec_list if s.id in outcomes_by_id]
        walkthrough_md = render_walkthrough_markdown(
            clean_goal,
            ordered_outcomes,
            plan_entry_id=artifact_entry_id(clean_sid, "plan"),
            task_entry_id=artifact_entry_id(clean_sid, "task"),
        )
        walkthrough_path = write_artifact(
            clean_sid,
            "walkthrough",
            walkthrough_md,
            artifacts_dir=art_dir,
            preserve_user_edits=False,
        )

        failed_cnt = sum(1 for o in ordered_outcomes if o.status == "failed")
        merged_cnt = sum(1 for o in ordered_outcomes if o.status in ("merged", "done"))
        if failed_cnt == 0:
            overall_status = "completed"
        elif merged_cnt > 0:
            overall_status = "partial"
        else:
            overall_status = "failed"

        promoted = None
        if promote_on_complete and overall_status == "completed":
            promoted = promote_artifact(clean_sid, "walkthrough", artifacts_dir=art_dir)

        return ScheduleResult(
            session_id=clean_sid,
            status=overall_status,
            subtasks=ordered_outcomes,
            plan_path=plan_path,
            task_path=task_path,
            walkthrough_path=walkthrough_path,
            promoted_entry=promoted,
        )


def _match_cron_field(field: str, value: int, min_val: int, max_val: int) -> bool:
    for part in field.split(","):
        part = part.strip()
        if not part:
            continue
        step = 1
        if "/" in part:
            part, step_str = part.split("/", 1)
            step = max(1, int(step_str))
        if part == "*":
            if (value - min_val) % step == 0:
                return True
        elif "-" in part:
            lo_s, hi_s = part.split("-", 1)
            lo, hi = int(lo_s), int(hi_s)
            if lo <= value <= hi and (value - lo) % step == 0:
                return True
        else:
            target = int(part)
            if max_val == 6 and target == 7:
                target = 0
            if value == target:
                return True
    return False


def compute_next_due(recurrence: str, after: datetime) -> datetime | None:
    """Compute the next aware `datetime` strictly after `after` for `recurrence`."""
    spec = (recurrence or "").strip().lower()
    if not spec:
        return None
    base = after.replace(second=0, microsecond=0)
    if spec == "hourly":
        return base + timedelta(hours=1)
    if spec == "daily":
        return base + timedelta(days=1)
    if spec == "weekly":
        return base + timedelta(days=7)

    parts = spec.split()
    if len(parts) != 5:
        return None

    minute_f, hour_f, dom_f, month_f, dow_f = parts
    candidate = base + timedelta(minutes=1)
    for _ in range(366 * 24 * 60):
        cron_dow = (candidate.weekday() + 1) % 7  # 0 = Sunday .. 6 = Saturday
        if (
            _match_cron_field(month_f, candidate.month, 1, 12)
            and _match_cron_field(dom_f, candidate.day, 1, 31)
            and _match_cron_field(dow_f, cron_dow, 0, 6)
            and _match_cron_field(hour_f, candidate.hour, 0, 23)
            and _match_cron_field(minute_f, candidate.minute, 0, 59)
        ):
            return candidate
        candidate += timedelta(minutes=1)
    return None


def _execute_scheduled_program(program_id: str, session_id: str, prompt_msg: str) -> None:
    """Execute a scheduled quest prompt through `sebile.runner.run_program`."""
    import time
    import uuid
    from sanctuary.core import program_config
    from sebile import runner
    from shell.paths import ROOT_DIR

    try:
        payload = program_config.load_program(program_id or "sebile")
    except Exception:
        payload = ProgramPayload(id=program_id or "sebile", allowed_tools=["*"])
    if not payload.allowed_tools:
        payload = ProgramPayload(
            id=payload.id,
            name=payload.name,
            description=payload.description,
            persona_prompt=payload.persona_prompt,
            model_tier=payload.model_tier,
            allowed_tools=["*"],
            skills=payload.skills,
            max_iterations=payload.max_iterations,
            token_budget=payload.token_budget,
            requires_worktree=payload.requires_worktree,
        )

    workdir = Path(ROOT_DIR).resolve()
    try:
        from sanctuary.tools import tools as tools_mod

        ws_root, _, _ = tools_mod.resolve_coding_workspace("")
        if ws_root and Path(ws_root).is_dir():
            workdir = Path(ws_root).resolve()
    except Exception:
        pass

    res = runner.run_program(payload, prompt_msg, workdir, session_id=session_id)

    try:
        import sanctuary.state as st

        if getattr(st, "runner", None) is not None and hasattr(st.runner, "_upsert_history_message"):
            reply = res.summary or (f"Error: {res.error}" if res.error else "")
            st.runner._ensure_session_loaded(session_id)
            st.runner._upsert_history_message(
                session_id,
                {"id": f"quest_{uuid.uuid4().hex}", "role": "user", "text": prompt_msg, "timestamp": time.time()},
            )
            if reply:
                st.runner._upsert_history_message(
                    session_id,
                    {"id": f"prgm_{uuid.uuid4().hex}", "role": "program", "text": reply, "timestamp": time.time()},
                )
            st.runner._save_session_to_disk(session_id)
    except Exception:
        pass


def evaluate_due_automations(now: datetime | None = None, execute_callback=None) -> list[str]:
    """Check active program quests and run any due `auto_prompt` automations."""
    from sebile.runner import get_active_program, get_active_session
    from shell.vault.social_vault import VaultLockedError

    current_time = now or datetime.now().astimezone()
    program_id = get_active_program()
    try:
        quests = quest_manager.load_quests(program_id)
    except VaultLockedError:
        return []
    triggered: list[str] = []

    for quest in quests:
        auto_prompt = str(quest.get("auto_prompt") or "").strip()
        recurrence = str(quest.get("recurrence") or "").strip()
        if not auto_prompt and not recurrence:
            continue
        if quest.get("auto_completed") and not recurrence:
            continue

        raw_due = str(quest.get("due") or "").strip()
        if not raw_due:
            continue
        try:
            due_dt = quest_manager.parse_due(raw_due)
        except ValueError:
            continue

        if due_dt > current_time:
            continue

        next_due = compute_next_due(recurrence, current_time) if recurrence else None
        quest_manager.advance_quest_schedule(
            quest["id"], next_due=next_due, last_run=current_time, program=program_id
        )
        if not auto_prompt:
            continue

        triggered.append(quest["id"])
        prompt_msg = f"[Scheduled Quest: {quest.get('title', 'Automation')}]\n{auto_prompt}"
        session_id = get_active_session()
        if callable(execute_callback):
            execute_callback(program_id, session_id, prompt_msg)
        else:
            try:
                _execute_scheduled_program(program_id, session_id, prompt_msg)
            except Exception as exc:
                print(f"[scheduler] Automation '{quest.get('title')}' failed: {exc}", flush=True)

    return triggered


def _loop(poll_seconds: float = 30.0) -> None:
    while not _STOP_EVENT.wait(poll_seconds):
        try:
            evaluate_due_automations()
        except Exception as exc:
            print(f"[scheduler] Loop error: {exc}", flush=True)


def start_scheduler(poll_seconds: float = 30.0) -> None:
    global _THREAD
    with _LOCK:
        if _THREAD is not None and _THREAD.is_alive():
            return
        _STOP_EVENT.clear()
        _THREAD = threading.Thread(
            target=_loop, kwargs={"poll_seconds": poll_seconds}, name="sanctuary-quest-scheduler", daemon=True
        )
        _THREAD.start()


def stop_scheduler() -> None:
    _STOP_EVENT.set()
