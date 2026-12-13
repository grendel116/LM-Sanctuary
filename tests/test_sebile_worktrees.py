"""Unit tests for `sebile.worktrees.WorktreeSandbox` & checkpoint rollback integration."""

from __future__ import annotations

import asyncio
from pathlib import Path
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGES_DIR = REPO_ROOT / "packages"
if str(PACKAGES_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGES_DIR))

from sebile import (  # noqa: E402
    WorktreeMergeError,
    WorktreeSandbox,
    close_active_worktrees,
    rollback_worktree_merge,
    worktrees,
)
from shell import paths as shell_paths  # noqa: E402


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "shared.py").write_text(
        "LINE_1 = 'one'\nLINE_2 = 'two'\nLINE_3 = 'three'\nLINE_4 = 'four'\nLINE_5 = 'five'\n",
        encoding="utf-8",
    )
    (repo / "victim.py").write_text("KEEP = True\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-m", "baseline")
    return repo


@pytest.fixture(autouse=True)
def _isolated_worktree_dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    wt_dir = tmp_path / "worktrees"
    wt_dir.mkdir(parents=True, exist_ok=True)
    (wt_dir / ".gitkeep").write_text("", encoding="utf-8")
    monkeypatch.setattr(shell_paths, "WORKTREES_DIR", wt_dir)
    monkeypatch.setattr(worktrees, "_CHECKPOINT_ROOT", tmp_path / "checkpoints")
    worktrees._ACTIVE_WORKTREES.clear()
    worktrees._MERGED_WORKTREE_CHECKPOINTS.clear()
    return wt_dir


def test_async_worktree_sandbox_lifecycle_diff_verify_abort_and_prune(
    tmp_path: Path, _isolated_worktree_dirs: Path
) -> None:
    repo = _init_repo(tmp_path)
    (repo / "shared.py").write_text(
        "LINE_1 = 'dirty_one'\nLINE_2 = 'two'\nLINE_3 = 'three'\nLINE_4 = 'four'\nLINE_5 = 'five'\n",
        encoding="utf-8",
    )
    (repo / "user_note.txt").write_text("untracked user note\n", encoding="utf-8")

    async def _scenario() -> None:
        async with WorktreeSandbox("task-alpha", repo_dir=repo) as sb:
            assert sb.path == (_isolated_worktree_dirs / "task-alpha").resolve()
            assert sb.path.is_dir()
            assert "dirty_one" in (sb.path / "shared.py").read_text(encoding="utf-8")
            assert (sb.path / "user_note.txt").read_text(encoding="utf-8") == "untracked user note\n"

            (sb.path / "feature.py").write_text("ENABLED = True\n", encoding="utf-8")
            diff_text = await sb.extract_diff()
            assert "feature.py" in diff_text
            assert "+ENABLED = True" in diff_text

            verified = await sb.verify(lambda wt: (wt / "feature.py").is_file())
            assert verified is True
            assert sb.merged is True
            assert (repo / "feature.py").read_text(encoding="utf-8") == "ENABLED = True\n"

        assert not (_isolated_worktree_dirs / "task-alpha").exists()
        assert (_isolated_worktree_dirs / ".gitkeep").is_file()
        assert "task-alpha" not in _git(repo, "worktree", "list", "--porcelain")

        # Mark verified & verify __aexit__ merges automatically on clean exit, while exceptions skip merge
        async with WorktreeSandbox("task-on-exit", repo_dir=repo) as sb2:
            (sb2.path / "on_exit.txt").write_text("merged on exit\n", encoding="utf-8")
            sb2.mark_verified(True)
        assert (repo / "on_exit.txt").read_text(encoding="utf-8") == "merged on exit\n"
        assert not (_isolated_worktree_dirs / "task-on-exit").exists()

        with pytest.raises(RuntimeError, match="abort"):
            async with WorktreeSandbox("task-abort", repo_dir=repo) as sb_bad:
                (sb_bad.path / "should_not_land.txt").write_text("bad\n", encoding="utf-8")
                sb_bad.mark_verified(True)
                raise RuntimeError("abort")
        assert not (repo / "should_not_land.txt").exists()
        assert not (_isolated_worktree_dirs / "task-abort").exists()

    asyncio.run(_scenario())


def test_parallel_worktrees_three_way_merge_and_conflict_failure(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)

    async def _scenario() -> None:
        async with (
            WorktreeSandbox("worker-top", repo_dir=repo) as sb1,
            WorktreeSandbox("worker-bottom", repo_dir=repo) as sb2,
        ):
            s1 = (sb1.path / "shared.py").read_text(encoding="utf-8").replace("'one'", "'worker_top'")
            (sb1.path / "shared.py").write_text(s1, encoding="utf-8")
            (sb1.path / "added_1.py").write_text("ONE = 1\n", encoding="utf-8")

            s2 = (sb2.path / "shared.py").read_text(encoding="utf-8").replace("'five'", "'worker_bottom'")
            (sb2.path / "shared.py").write_text(s2, encoding="utf-8")
            (sb2.path / "victim.py").unlink()
            (sb2.path / "added_2.py").write_text("TWO = 2\n", encoding="utf-8")

            assert await sb1.verify()
            assert await sb2.verify()

        merged_text = (repo / "shared.py").read_text(encoding="utf-8")
        assert "LINE_1 = 'worker_top'" in merged_text
        assert "LINE_5 = 'worker_bottom'" in merged_text
        assert (repo / "added_1.py").is_file()
        assert (repo / "added_2.py").is_file()
        assert not (repo / "victim.py").exists()

        # Overlapping edits raise WorktreeMergeError without leaving conflict markers in repo_dir
        async with (
            WorktreeSandbox("conflict-a", repo_dir=repo) as ca,
            WorktreeSandbox("conflict-b", repo_dir=repo) as cb,
        ):
            (ca.path / "shared.py").write_text("LINE_1 = 'from_a'\n", encoding="utf-8")
            (cb.path / "shared.py").write_text("LINE_1 = 'from_b'\n", encoding="utf-8")
            await ca.merge()
            with pytest.raises(WorktreeMergeError):
                await cb.merge()
        assert "<<<<<<<" not in (repo / "shared.py").read_text(encoding="utf-8")
        assert (repo / "shared.py").read_text(encoding="utf-8") == "LINE_1 = 'from_a'\n"

    asyncio.run(_scenario())


def test_app_close_merges_and_deleted_turn_rollback_preserves_user_dirty_files(
    tmp_path: Path, _isolated_worktree_dirs: Path
) -> None:
    repo = _init_repo(tmp_path)
    (repo / "shared.py").write_text(
        "LINE_1 = 'user_dirty'\nLINE_2 = 'two'\nLINE_3 = 'three'\nLINE_4 = 'four'\nLINE_5 = 'five'\n",
        encoding="utf-8",
    )
    (repo / "notes.md").write_text("keep me\n", encoding="utf-8")

    # Open worktree stays alive; app shutdown (`close_active_worktrees`) merges merge_on_close and prunes
    sb_close = WorktreeSandbox("close-task", repo_dir=repo, session_id="sess_del", merge_on_close=True).open()
    assert sb_close.path.is_dir()
    (sb_close.path / "shared.py").write_text(
        "LINE_1 = 'user_dirty'\nLINE_2 = 'two'\nLINE_3 = 'three'\nLINE_4 = 'four'\nLINE_5 = 'from_close'\n",
        encoding="utf-8",
    )
    (sb_close.path / "created.py").write_text("CREATED = 1\n", encoding="utf-8")
    (sb_close.path / "victim.py").unlink()

    sb_unverified = WorktreeSandbox("unverified-task", repo_dir=repo).open()
    (sb_unverified.path / "discard.py").write_text("NOPE = 1\n", encoding="utf-8")

    outcomes = close_active_worktrees()
    assert len(outcomes) == 2
    assert not sb_close.path.exists()
    assert not sb_unverified.path.exists()
    assert "LINE_5 = 'from_close'" in (repo / "shared.py").read_text(encoding="utf-8")
    assert (repo / "created.py").is_file()
    assert not (repo / "victim.py").exists()
    assert not (repo / "discard.py").exists()

    # Rollback on deleted turn cleanly restores repo mutations while preserving pre-existing dirty/untracked files
    rb = rollback_worktree_merge("close-task")
    assert rb is not None and rb["count"] >= 3
    assert (repo / "shared.py").read_text(encoding="utf-8").startswith("LINE_1 = 'user_dirty'\n")
    assert "LINE_5 = 'five'" in (repo / "shared.py").read_text(encoding="utf-8")
    assert (repo / "victim.py").read_text(encoding="utf-8") == "KEEP = True\n"
    assert not (repo / "created.py").exists()
    assert (repo / "notes.md").read_text(encoding="utf-8") == "keep me\n"
    assert (_isolated_worktree_dirs / ".gitkeep").is_file()


@pytest.mark.parametrize("bad_id", ["", " ", ".", "..", ".gitkeep", "../escape", "a/b", "a\\b", "bad:id"])
def test_invalid_worktree_task_ids_rejected(tmp_path: Path, bad_id: str) -> None:
    with pytest.raises(ValueError):
        WorktreeSandbox(bad_id, repo_dir=tmp_path)


def test_checkpoint_rollback_preserves_subsequent_external_commits_and_git_index(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)

    # 1. Finalized checkpoint rollback after an external git commit advances HEAD.
    ckpt_fin = worktrees.capture_workspace_checkpoint(str(repo), session_id="ext_fin")
    assert ckpt_fin is not None and ckpt_fin.get("head_oid")
    (repo / "turn_only.py").write_text("TURN_ONLY = 1\n", encoding="utf-8")
    (repo / "shared.py").write_text("TURN_SHARED = 1\n", encoding="utf-8")
    final_ckpt = worktrees.finalize_workspace_checkpoint(ckpt_fin)
    assert final_ckpt is not None

    # Simulate Antigravity making changes + committing those paths to HEAD after the turn ended.
    (repo / "shared.py").write_text("ANTIGRAVITY_COMMIT = 2\n", encoding="utf-8")
    (repo / "victim.py").unlink()
    (repo / "ext_added.py").write_text("EXT = True\n", encoding="utf-8")
    _git(repo, "add", "shared.py", "victim.py", "ext_added.py")
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-m", "external work")

    rb_fin = worktrees.restore_workspace_checkpoint(final_ckpt, mid_turn=False)
    assert rb_fin is not None
    assert not (repo / "turn_only.py").exists()
    assert (repo / "shared.py").read_text(encoding="utf-8") == "ANTIGRAVITY_COMMIT = 2\n"
    assert not (repo / "victim.py").exists()
    assert (repo / "ext_added.py").read_text(encoding="utf-8") == "EXT = True\n"
    assert _git(repo, "status", "--porcelain") == ""

    # 1b. If an external commit committed everything the turn produced, rollback is a clean no-op.
    ckpt_committed = worktrees.capture_workspace_checkpoint(str(repo), session_id="ext_all")
    assert ckpt_committed is not None
    (repo / "committed_turn.py").write_text("COMMITTED = 1\n", encoding="utf-8")
    fin_committed = worktrees.finalize_workspace_checkpoint(ckpt_committed)
    assert fin_committed is not None
    _git(repo, "add", "-A")
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-m", "commit all")
    assert worktrees.restore_workspace_checkpoint(fin_committed, mid_turn=False) is None
    assert (repo / "committed_turn.py").read_text(encoding="utf-8") == "COMMITTED = 1\n"
    assert _git(repo, "status", "--porcelain") == ""

    # 2. Mid-turn checkpoint rollback when an external commit landed while the turn was open.
    ckpt_mid = worktrees.capture_workspace_checkpoint(str(repo), session_id="ext_mid")
    assert ckpt_mid is not None
    (repo / "turn_uncommitted.py").write_text("UNCOMMITTED_TURN = 1\n", encoding="utf-8")
    (repo / "shared.py").write_text("UNCOMMITTED_SHARED = 1\n", encoding="utf-8")

    # External commit touches a separate tracked file + adds a new file, advancing HEAD.
    (repo / "ext_mid_file.py").write_text("MID_EXT = True\n", encoding="utf-8")
    _git(repo, "add", "ext_mid_file.py")
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-m", "external mid-turn commit")

    rb_mid = worktrees.restore_workspace_checkpoint(ckpt_mid, mid_turn=True)
    assert rb_mid is not None
    assert not (repo / "turn_uncommitted.py").exists()
    assert (repo / "shared.py").read_text(encoding="utf-8") == "ANTIGRAVITY_COMMIT = 2\n"
    assert (repo / "ext_mid_file.py").read_text(encoding="utf-8") == "MID_EXT = True\n"
    assert _git(repo, "status", "--porcelain") == ""
