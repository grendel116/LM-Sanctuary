"""Tests for Sebile working artifacts, Archive `kind='artifact'` sync/promotion, and `SebileScheduler` DAG waves."""

from __future__ import annotations

import ast
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from unittest import mock

from flask import Flask
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGES_DIR = REPO_ROOT / "packages"
if str(PACKAGES_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGES_DIR))

from sebile import (  # noqa: E402
    ProgramPayload,
    RunResult,
    ScheduleResult,
    SebileScheduler,
    SubtaskSpec,
    artifacts,
    promote_artifact,
    read_artifact,
    scheduler,
    worktrees,
    write_artifact,
)
from shell import paths as shell_paths  # noqa: E402
from shell.archive import archive_bp, archive_graph, vault_store  # noqa: E402
from shell.archive.adapters import register_all_adapters  # noqa: E402
from shell.archive.routes import invalidate_archive_cache, unregister_adapter_provider  # noqa: E402
from shell.vault import social_vault  # noqa: E402


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "base.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-m", "baseline")
    return repo


@pytest.fixture(autouse=True)
def _isolated_archive_and_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    art_dir = tmp_path / "artifacts"
    wt_dir = tmp_path / "worktrees"
    ckpt_dir = tmp_path / "checkpoints"
    vault_dir = tmp_path / "vault"
    progs_dir = tmp_path / "programs"
    for d in (art_dir, wt_dir, ckpt_dir, vault_dir, progs_dir):
        d.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(shell_paths, "ARTIFACTS_DIR", art_dir)
    monkeypatch.setattr(shell_paths, "WORKTREES_DIR", wt_dir)
    monkeypatch.setattr(worktrees, "_CHECKPOINT_ROOT", ckpt_dir)
    monkeypatch.setattr(social_vault, "DATA_DIR", vault_dir)
    monkeypatch.setenv("AUTH_USER", "")
    monkeypatch.setenv("AUTH_PASS", "")
    os.environ.pop("AUTH_USER", None)
    os.environ.pop("AUTH_PASS", None)
    social_vault.clear_cached_vault_key()
    archive_graph.clear()
    invalidate_archive_cache()
    worktrees._ACTIVE_WORKTREES.clear()
    worktrees._MERGED_WORKTREE_CHECKPOINTS.clear()

    from sanctuary.core import quest_manager
    from sanctuary.variables import settings as vs
    from sanctuary.tools import journals

    monkeypatch.setattr(vs, "PROGRAMS_DIR", str(progs_dir))
    monkeypatch.setattr(journals, "PROGRAMS_DIR", str(progs_dir))
    monkeypatch.setattr(quest_manager, "PROGRAMS_DIR", str(progs_dir))

    with mock.patch("shell.archive.adapters._default_oasis_catalog", return_value={}):
        register_all_adapters()
        yield {
            "tmp": tmp_path,
            "artifacts_dir": art_dir,
            "worktrees_dir": wt_dir,
            "vault_dir": vault_dir,
            "programs_dir": progs_dir,
        }

    for name in ("browser", "fediverse", "sanctuary", "oasis", "sebile"):
        unregister_adapter_provider(name)
    social_vault.clear_cached_vault_key()
    archive_graph.clear()
    invalidate_archive_cache()


def test_working_artifacts_archive_backlinks_inline_edits_and_promotion(
    _isolated_archive_and_tmp: dict[str, Path],
) -> None:
    vault_dir = _isolated_archive_and_tmp["vault_dir"]
    art_dir = _isolated_archive_and_tmp["artifacts_dir"]

    app = Flask(__name__)
    app.register_blueprint(archive_bp)
    client = app.test_client()

    # Target Archive article for [[wiki]] backlink verification
    put_guide = client.put(
        "/api/archive/entries/archive:article:arch_guide",
        json={"kind": "article", "domain": "archive", "title": "Architecture Guide", "blocks": []},
    )
    assert put_guide.status_code == 200

    p_path = write_artifact(
        "sess_42",
        "plan",
        "# Plan Overview\n\nFollow [[archive:article:arch_guide]] conventions.\n\n- [ ] Build parser [id=parse]\n",
    )
    t_path = write_artifact(
        "sess_42",
        "task",
        "# Task Checklist\n\n- [ ] Step One [id=one]\n- [ ] Step Two [id=two]\n\n> [user]: Keep it minimal.\n",
    )
    assert p_path == (art_dir / "sess_42" / "plan.md").resolve()
    assert t_path == (art_dir / "sess_42" / "task.md").resolve()

    res_list = client.get("/api/archive/entries?kind=artifact")
    assert res_list.status_code == 200
    entries = {e["id"]: e for e in res_list.get_json()["entries"]}
    assert "archive:artifact:sess_42:plan" in entries
    assert "archive:artifact:sess_42:task" in entries
    assert entries["archive:artifact:sess_42:task"]["payload"]["user_comments"] == ["Keep it minimal."]

    # Backlink from plan.md -> archive:article:arch_guide resolves via GET /api/archive/entries/<id>
    res_guide = client.get("/api/archive/entries/archive:article:arch_guide")
    assert res_guide.status_code == 200
    backlinks = {b["id"] for b in res_guide.get_json()["backlinks"]}
    assert "archive:artifact:sess_42:plan" in backlinks

    # User edits checkbox & adds comment block in Archive PUT -> written straight back to task.md on disk
    task_entry = dict(entries["archive:artifact:sess_42:task"])
    edited_blocks = []
    for blk in task_entry["blocks"]:
        nb = dict(blk)
        if nb["kind"] == "paragraph" and "- [ ] Step One" in nb["text"]:
            nb["text"] = nb["text"].replace("- [ ] Step One", "- [x] Step One")
        edited_blocks.append(nb)
    edited_blocks.append({"id": "usr_note_1", "kind": "callout", "text": "Use typed dataclasses."})
    task_entry["blocks"] = edited_blocks
    res_put = client.put("/api/archive/entries/archive:artifact:sess_42:task", json={"entry": task_entry})
    assert res_put.status_code == 200

    disk_task_md = read_artifact("sess_42", "task")
    assert "- [x] Step One" in disk_task_md
    assert "Use typed dataclasses." in disk_task_md
    fb = artifacts.parse_artifact_feedback(disk_task_md)
    assert fb["steps"][0]["status"] == "done"
    assert "Keep it minimal." in fb["user_comments"]
    assert "Use typed dataclasses." in fb["user_comments"]

    # Between-turn meta sync reflects user checkbox & comments
    meta: dict = {}
    artifacts.activate_plan(meta, "- [ ] Step One\n- [ ] Step Two\n")
    artifacts.sync_artifacts_into_meta("sess_42", meta)
    assert meta["coding_state"]["steps"][0]["status"] == "done"
    assert meta["coding_state"]["steps"][1]["status"] == "pending"
    assert "Use typed dataclasses." in meta["coding_state"]["user_comments"]

    # Promote via HTTP route (remove_working=True) -> persists encrypted in vault_store even after tmp wipe
    prom_res = client.post(
        "/api/archive/artifacts/promote",
        json={"entry_id": "archive:artifact:sess_42:plan", "remove_working": True, "tags": ["shipped"]},
    )
    assert prom_res.status_code == 200
    prom_entry = prom_res.get_json()["entry"]
    assert prom_entry["id"] == "archive:promoted:sess_42:plan"
    assert prom_entry["payload"]["status"] == "promoted"
    assert not p_path.exists()
    raw_vault_bytes = (vault_dir / "archive.sqlite3").read_bytes()
    assert b"Follow [[archive:article:arch_guide]]" not in raw_vault_bytes
    assert b"Build parser" not in raw_vault_bytes

    res_prom = client.get("/api/archive/entries/archive:promoted:sess_42:plan")
    assert res_prom.status_code == 200
    assert "shipped" in res_prom.get_json()["entry"]["tags"]


def test_scheduler_parallel_worktrees_between_turn_edits_and_verifiers(
    tmp_path: Path, _isolated_archive_and_tmp: dict[str, Path]
) -> None:
    repo = _init_repo(tmp_path)

    # Pre-populate task.md with a completed [x] step + skipped [-] step + user comment before execute_plan
    write_artifact(
        "plan_sess",
        "task",
        (
            "# Task Checklist\n\n"
            "- [x] Pre-completed setup [id=pre_done]\n"
            "- [-] User skipped step [id=pre_skip]\n"
            "- [ ] Oasis worker change [id=oasis_w] [program=oasis-specialist] [verify=forge-pack]\n"
            "- [ ] UI Browser tweak [id=ui_w] [program=sebile] [verify=gecko-verifier]\n"
            "- [ ] Final integration [id=final] [program=sebile] [after=oasis_w,ui_w] [verify=none]\n\n"
            "> [user]: Preserve ASCII headers.\n"
        ),
    )

    barrier = threading.Barrier(2, timeout=4.0)
    calls: list[dict] = []
    calls_lock = threading.Lock()

    def _fake_runner(payload: ProgramPayload, task: str, workdir: Path, **kwargs) -> RunResult:
        session_id = str(kwargs.get("session_id") or "")
        read_only = bool(kwargs.get("read_only", False))
        with calls_lock:
            calls.append({"payload": payload, "workdir": Path(workdir), "session_id": session_id, "read_only": read_only, "task": task})

        if read_only and payload.id == "gecko-verifier":
            assert "# Preserve ASCII headers" not in task  # prompt checks diff cleanly
            return RunResult(status="completed", summary="PASS: UI change verified.", program_id="gecko-verifier")

        if session_id.endswith(":oasis_w") or session_id.endswith(":ui_w"):
            barrier.wait()

        if session_id.endswith(":oasis_w"):
            assert payload.id == "oasis-specialist"
            assert "oasis-engine" in payload.skills
            assert "Preserve ASCII headers." in task
            (Path(workdir) / "oasis_out.txt").write_text("OASIS_OK\n", encoding="utf-8")
            return RunResult(status="completed", summary="Wrote oasis_out.txt", program_id=payload.id)

        if session_id.endswith(":ui_w"):
            (Path(workdir) / "ui_out.txt").write_text("UI_OK\n", encoding="utf-8")
            return RunResult(status="completed", summary="Wrote ui_out.txt", program_id=payload.id)

        if session_id.endswith(":final"):
            # Wave 2 must see both Wave 1 merged outputs inside its clean worktree
            assert (Path(workdir) / "oasis_out.txt").is_file()
            assert (Path(workdir) / "ui_out.txt").is_file()
            (Path(workdir) / "summary.txt").write_text("MERGED_BOTH\n", encoding="utf-8")
            return RunResult(status="completed", summary="Merged final integration", program_id=payload.id)

        return RunResult(status="failed", summary="", error="unexpected call", program_id=payload.id)

    def _fake_forge_tool(name, arguments, ctx, **kwargs):
        assert name == "forge_pack"
        assert ctx.read_only is True
        return json.dumps({"ok": True, "validated": True})

    sched = SebileScheduler(repo_dir=repo, max_workers=3, runner_fn=_fake_runner)
    goal_md = (
        "/plan Ship multi-worker update linked to [[archive:article:release]]\n"
        "- [ ] Pre-completed setup [id=pre_done]\n"
        "- [ ] User skipped step [id=pre_skip]\n"
        "- [ ] Oasis worker change [id=oasis_w] [program=oasis-specialist] [verify=forge-pack]\n"
        "- [ ] UI Browser tweak [id=ui_w] [program=sebile] [verify=gecko-verifier]\n"
        "- [ ] Final integration [id=final] [program=sebile] [after=oasis_w,ui_w] [verify=none]\n"
    )

    with mock.patch("sebile.tools.execute_tool", side_effect=_fake_forge_tool):
        res = asyncio.run(sched.execute_plan("plan_sess", goal_md, promote_on_complete=True))

    assert isinstance(res, ScheduleResult) and res.ok is True
    by_id = {o.id: o for o in res.subtasks}
    assert by_id["pre_done"].status == "done"
    assert by_id["pre_skip"].status == "skipped"
    assert by_id["oasis_w"].status == "merged" and by_id["oasis_w"].verifier_used == "forge-pack"
    assert by_id["ui_w"].status == "merged" and by_id["ui_w"].verifier_used == "gecko-verifier"
    assert by_id["final"].status == "merged"
    assert (repo / "oasis_out.txt").read_text(encoding="utf-8") == "OASIS_OK\n"
    assert (repo / "ui_out.txt").read_text(encoding="utf-8") == "UI_OK\n"
    assert (repo / "summary.txt").read_text(encoding="utf-8") == "MERGED_BOTH\n"
    assert "[[archive:artifact:plan_sess:plan]]" in read_artifact("plan_sess", "walkthrough")
    assert res.promoted_entry is not None and res.promoted_entry["id"] == "archive:promoted:plan_sess:walkthrough"
    assert not (tmp_path / "worktrees" / "plan_sess__oasis_w").exists()
    assert not (tmp_path / "worktrees" / "plan_sess__ui_w").exists()
    # Neither pre_done nor pre_skip invoked runner_fn
    ran_sids = {c["session_id"] for c in calls}
    assert "plan_sess:pre_done" not in ran_sids
    assert "plan_sess:pre_skip" not in ran_sids


def test_scheduler_verifier_failure_blocks_merge_and_prunes_worktree(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)

    def _runner_with_failing_verifier(payload: ProgramPayload, task: str, workdir: Path, **kwargs) -> RunResult:
        if kwargs.get("read_only") and payload.id == "gecko-verifier":
            return RunResult(status="completed", summary="FAIL: /api/browser health check failed", program_id="gecko-verifier")
        (Path(workdir) / "unverified.js").write_text("export const x = 1;\n", encoding="utf-8")
        return RunResult(status="completed", summary="Edited unverified.js", program_id=payload.id)

    sched = SebileScheduler(repo_dir=repo, runner_fn=_runner_with_failing_verifier)
    res = asyncio.run(
        sched.execute_plan(
            "fail_sess",
            "- [ ] Patch browser component [id=ui_bad] [verify=gecko-verifier]\n"
            "- [ ] Followup task [id=dep] [after=ui_bad] [verify=none]\n",
        )
    )
    assert res.status == "failed"
    assert res.subtasks[0].status == "failed"
    assert res.subtasks[1].status == "skipped"
    assert not (repo / "unverified.js").exists()
    assert not (tmp_path / "worktrees" / "fail_sess__ui_bad").exists()


def test_dag_cycle_and_artifacts_scheduler_zero_regex() -> None:
    with pytest.raises(ValueError, match="Cycle"):
        SebileScheduler._validate_dag([
            SubtaskSpec(id="a", title="A", depends_on=["b"]),
            SubtaskSpec(id="b", title="B", depends_on=["a"]),
        ])

    for path in (REPO_ROOT / "packages" / "sebile" / "artifacts.py", REPO_ROOT / "packages" / "sebile" / "scheduler.py"):
        mods = [
            *(
                alias.name
                for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
                if isinstance(node, (ast.Import, ast.ImportFrom))
                for alias in node.names
            ),
            *(
                node.module
                for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
                if isinstance(node, ast.ImportFrom) and node.module
            ),
        ]
        assert "re" not in mods, f"Unexpected regex import in {path}"
