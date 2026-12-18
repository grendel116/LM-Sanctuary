"""Surgical workspace & Oasis staging checkpoint/rollback for coding turns (zero regex).

Preserves all pre-existing uncommitted/untracked user files untouched while reverting
files created, modified, or deleted by an interrupted or deleted coding turn.
"""

from __future__ import annotations

import asyncio
import atexit
from collections.abc import Callable
import hashlib
import inspect
import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from shell import paths as _shell_paths
from shell.paths import ROOT_DIR, SEBILE_STATE_DIR, WORKTREES_DIR, _clear_readonly

_INITIAL_ROOT_DIR = ROOT_DIR
_INITIAL_WORKTREES_DIR = WORKTREES_DIR

_CHECKPOINT_ROOT = SEBILE_STATE_DIR / "turn_checkpoints"
_CHECKPOINT_LOCK = threading.Lock()
_SKIP_NONGIT_DIRS = frozenset({
    ".git",
    ".venv",
    "node_modules",
    "data",
    "dist",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
})
_MAX_NONGIT_FILE_BYTES = 8 * 1024 * 1024


def _safe_slug(value: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in str(value or "default"))
    return cleaned[:64] or "default"


def _run_git(
    args: list[str],
    *,
    cwd: str,
    env: dict[str, str] | None = None,
    stdin_bytes: bytes | None = None,
    timeout: float = 20.0,
) -> tuple[int, bytes, str]:
    proc = subprocess.run(
        ["git", "-C", cwd, *args],
        env=env,
        input=stdin_bytes,
        stdin=subprocess.DEVNULL if stdin_bytes is None else None,
        capture_output=True,
        timeout=timeout,
    )
    return proc.returncode, proc.stdout or b"", (proc.stderr or b"").decode("utf-8", errors="replace").strip()


def _is_git_worktree(cwd: str) -> bool:
    if not cwd or not os.path.isdir(cwd):
        return False
    try:
        rc, out, _ = _run_git(["rev-parse", "--is-inside-work-tree"], cwd=cwd, timeout=5.0)
        return rc == 0 and out.decode("utf-8", errors="replace").strip().lower() == "true"
    except Exception:
        return False


def _resolve_real_git_index(cwd: str) -> Path | None:
    rc, out, _ = _run_git(["rev-parse", "--git-path", "index"], cwd=cwd, timeout=5.0)
    if rc != 0:
        return None
    raw = out.decode("utf-8", errors="replace").strip()
    if not raw:
        return None
    cand = Path(raw)
    return cand if cand.is_absolute() else (Path(cwd) / cand).resolve()


def _get_head_oid(cwd: str) -> str:
    rc, out, _ = _run_git(["rev-parse", "--verify", "HEAD"], cwd=cwd, timeout=5.0)
    return out.decode("utf-8", errors="replace").strip() if rc == 0 else ""


def _tree_blob_map(cwd: str, tree_oid: str, paths: list[str]) -> dict[str, str]:
    """Return `{rel_posix_path: blob_oid}` for `paths` inside `tree_oid`."""
    if not tree_oid or not paths:
        return {}
    blobs: dict[str, str] = {}
    for start in range(0, len(paths), 200):
        chunk = paths[start : start + 200]
        rc, out, _ = _run_git(
            ["ls-tree", "-r", "-z", tree_oid, "--", *chunk],
            cwd=cwd,
            timeout=15.0,
        )
        if rc != 0 or not out:
            continue
        for entry in out.split(b"\0"):
            if not entry or b"\t" not in entry:
                continue
            meta, raw_path = entry.split(b"\t", 1)
            parts = meta.decode("utf-8", errors="replace").split()
            if len(parts) >= 3:
                rel = raw_path.decode("utf-8", errors="surrogateescape").replace("\\", "/")
                blobs[rel] = parts[2]
    return blobs


def _write_worktree_tree(cwd: str) -> tuple[str, str]:
    """Snapshot `(worktree_tree_oid, staged_index_tree_oid)` without mutating `.git/index` or `HEAD`."""
    rc_idx, out_idx, _ = _run_git(["write-tree"], cwd=cwd, timeout=10.0)
    staged_tree = out_idx.decode("utf-8", errors="replace").strip() if rc_idx == 0 else ""

    fd, tmp_idx_str = tempfile.mkstemp(prefix="sanctuary_git_idx_")
    os.close(fd)
    tmp_idx = Path(tmp_idx_str)
    try:
        real_idx = _resolve_real_git_index(cwd)
        if real_idx is not None and real_idx.is_file():
            shutil.copy2(real_idx, tmp_idx)
        else:
            tmp_idx.unlink(missing_ok=True)
        env = dict(os.environ, GIT_INDEX_FILE=str(tmp_idx))
        rc_add, _, err_add = _run_git(
            ["add", "-A"],
            cwd=cwd,
            env=env,
            timeout=25.0,
        )
        if rc_add != 0:
            raise RuntimeError(f"git add -A failed in temp index: {err_add}")
        rc_wt, out_wt, err_wt = _run_git(["write-tree"], cwd=cwd, env=env, timeout=15.0)
        if rc_wt != 0:
            raise RuntimeError(f"git write-tree failed in temp index: {err_wt}")
        return out_wt.decode("utf-8", errors="replace").strip(), staged_tree
    finally:
        tmp_idx.unlink(missing_ok=True)


def _diff_git_trees(cwd: str, from_tree: str, to_tree: str) -> list[tuple[str, str]]:
    """Return `[(status, rel_posix_path), ...]` transforming `from_tree` -> `to_tree`."""
    if not from_tree or not to_tree or from_tree == to_tree:
        return []
    rc, out, _ = _run_git(
        ["diff-tree", "-r", "-z", "--no-renames", "--name-status", from_tree, to_tree],
        cwd=cwd,
        timeout=15.0,
    )
    if rc != 0 or not out:
        return []
    tokens = [tok.decode("utf-8", errors="surrogateescape") for tok in out.split(b"\0") if tok]
    pairs: list[tuple[str, str]] = []
    idx = 0
    while idx + 1 < len(tokens):
        status = tokens[idx][:1]
        rel_path = tokens[idx + 1].replace("\\", "/")
        if rel_path:
            pairs.append((status, rel_path))
        idx += 2
    return pairs


def _oasis_staging_dir(cwd: str) -> Path | None:
    plugins_dir = Path(cwd) / "packages" / "oasis" / "plugins"
    if not plugins_dir.is_dir():
        return None
    return plugins_dir / "staging.oesl"


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _scan_dir_digests(
    root_dir: Path,
    *,
    skip_dirs: frozenset[str] = frozenset(),
    max_bytes: int = 0,
) -> dict[str, str]:
    if not root_dir.is_dir():
        return {}
    digests: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(root_dir):
        if skip_dirs:
            dirnames[:] = [d for d in dirnames if d not in skip_dirs and not d.startswith(".git")]
        for fn in filenames:
            if fn.endswith(".blend1"):
                continue
            full = Path(dirpath) / fn
            try:
                st = full.stat()
                if max_bytes and st.st_size > max_bytes:
                    continue
                rel = full.relative_to(root_dir).as_posix()
                digests[rel] = _file_sha256(full)
            except OSError:
                continue
    return digests


def _snapshot_dir_files(
    src_dir: Path,
    dst_dir: Path,
    *,
    skip_dirs: frozenset[str] = frozenset(),
    max_bytes: int = 0,
) -> dict[str, str]:
    digests = _scan_dir_digests(src_dir, skip_dirs=skip_dirs, max_bytes=max_bytes)
    for rel in digests:
        src = src_dir / rel
        dst = dst_dir / rel
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        except OSError:
            continue
    return digests


def _prune_empty_parents(target: Path, stop_root: Path) -> None:
    cur = target.parent
    resolved_root = stop_root.resolve()
    while True:
        try:
            cur_res = cur.resolve()
            if cur_res == resolved_root or resolved_root not in cur_res.parents:
                break
            if any(cur.iterdir()):
                break
            cur.rmdir()
            cur = cur.parent
        except OSError:
            break


def _restore_snapshot_dir(
    target_dir: Path,
    backup_subdir: Path,
    pre_digests: dict[str, str],
    *,
    had_dir: bool,
    allowed_paths: set[str] | None = None,
    skip_dirs: frozenset[str] = frozenset(),
    max_bytes: int = 0,
) -> tuple[list[str], list[str]]:
    restored: list[str] = []
    removed: list[str] = []
    if not had_dir:
        if target_dir.is_dir():
            cur_digests = _scan_dir_digests(target_dir, skip_dirs=skip_dirs, max_bytes=max_bytes)
            shutil.rmtree(target_dir, ignore_errors=True)
            removed.extend(sorted(cur_digests))
        return restored, removed

    target_dir.mkdir(parents=True, exist_ok=True)
    cur_digests = _scan_dir_digests(target_dir, skip_dirs=skip_dirs, max_bytes=max_bytes)

    for rel in sorted(set(cur_digests) - set(pre_digests)):
        if allowed_paths is not None and rel not in allowed_paths:
            continue
        victim = target_dir / rel
        if victim.is_file() or victim.is_symlink():
            try:
                victim.unlink()
                _prune_empty_parents(victim, target_dir)
                removed.append(rel)
            except OSError:
                pass

    for rel, pre_sha in sorted(pre_digests.items()):
        if allowed_paths is not None and rel not in allowed_paths:
            continue
        if cur_digests.get(rel) == pre_sha:
            continue
        src = backup_subdir / rel
        dst = target_dir / rel
        if src.is_file():
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                restored.append(rel)
            except OSError:
                pass

    return restored, removed


def discard_workspace_checkpoint(ckpt: dict[str, Any] | None) -> None:
    """Delete any on-disk backup directory owned by `ckpt`."""
    if not isinstance(ckpt, dict):
        return
    bdir = str(ckpt.get("backup_dir") or "").strip()
    if bdir and os.path.isdir(bdir):
        shutil.rmtree(bdir, ignore_errors=True)


def capture_workspace_checkpoint(cwd: str, *, session_id: str = "") -> dict[str, Any] | None:
    """Capture pre-mutation workspace state for `cwd`."""
    if not cwd or not os.path.isdir(cwd):
        return None
    resolved_cwd = str(Path(cwd).resolve())
    ckpt_id = f"{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
    backup_root = _CHECKPOINT_ROOT / _safe_slug(session_id or "default") / ckpt_id

    try:
        if _is_git_worktree(resolved_cwd):
            pre_tree, staged_tree = _write_worktree_tree(resolved_cwd)
            head_oid = _get_head_oid(resolved_cwd)
            staging_dir = _oasis_staging_dir(resolved_cwd)
            had_staging = bool(staging_dir and staging_dir.is_dir())
            staging_digests = (
                _snapshot_dir_files(staging_dir, backup_root / "staging.oesl")
                if staging_dir and had_staging
                else {}
            )
            return {
                "id": ckpt_id,
                "cwd": resolved_cwd,
                "kind": "git",
                "head_oid": head_oid,
                "pre_tree": pre_tree,
                "staged_tree": staged_tree,
                "had_staging_dir": had_staging,
                "staging_digests": staging_digests,
                "backup_dir": str(backup_root) if had_staging else "",
                "rolled_back": False,
                "created_at": time.time(),
            }

        file_digests = _snapshot_dir_files(
            Path(resolved_cwd),
            backup_root / "files",
            skip_dirs=_SKIP_NONGIT_DIRS,
            max_bytes=_MAX_NONGIT_FILE_BYTES,
        )
        return {
            "id": ckpt_id,
            "cwd": resolved_cwd,
            "kind": "files",
            "file_digests": file_digests,
            "backup_dir": str(backup_root),
            "rolled_back": False,
            "created_at": time.time(),
        }
    except Exception as exc:
        shutil.rmtree(backup_root, ignore_errors=True)
        print(f"[Checkpoint] Failed to capture workspace checkpoint for {resolved_cwd}: {exc}", flush=True)
        return None


def finalize_workspace_checkpoint(
    ckpt: dict[str, Any] | None,
    *,
    previous_ckpt: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Finalize a completed turn's checkpoint; returns `None` if no files changed on disk."""
    if not isinstance(ckpt, dict) or ckpt.get("rolled_back"):
        return None
    cwd = str(ckpt.get("cwd") or "")
    if not cwd or not os.path.isdir(cwd):
        discard_workspace_checkpoint(ckpt)
        return None

    try:
        if ckpt.get("kind") == "git":
            post_tree, _ = _write_worktree_tree(cwd)
            git_changes = _diff_git_trees(cwd, str(ckpt.get("pre_tree") or ""), post_tree)
            staging_dir = _oasis_staging_dir(cwd)
            pre_staging = ckpt.get("staging_digests") if isinstance(ckpt.get("staging_digests"), dict) else {}
            cur_staging = _scan_dir_digests(staging_dir) if (staging_dir and staging_dir.is_dir()) else {}
            staging_changed = cur_staging != pre_staging
            staging_touched = sorted(
                {
                    k
                    for k in (set(pre_staging) | set(cur_staging))
                    if pre_staging.get(k) != cur_staging.get(k)
                }
            )
            if not git_changes and not staging_changed:
                discard_workspace_checkpoint(ckpt)
                return None
            if not staging_changed:
                discard_workspace_checkpoint(ckpt)
                ckpt["backup_dir"] = ""
                ckpt.pop("staging_digests", None)
            else:
                ckpt["staging_touched_paths"] = staging_touched
            ckpt["post_tree"] = post_tree
            ckpt["touched_paths"] = [p for _, p in git_changes]
            ckpt["staging_changed"] = staging_changed
        else:
            pre_files = ckpt.get("file_digests") if isinstance(ckpt.get("file_digests"), dict) else {}
            cur_files = _scan_dir_digests(
                Path(cwd),
                skip_dirs=_SKIP_NONGIT_DIRS,
                max_bytes=_MAX_NONGIT_FILE_BYTES,
            )
            touched = sorted(
                {
                    k
                    for k in (set(pre_files) | set(cur_files))
                    if pre_files.get(k) != cur_files.get(k)
                }
            )
            if not touched:
                discard_workspace_checkpoint(ckpt)
                return None
            ckpt["touched_paths"] = touched

        if isinstance(previous_ckpt, dict) and previous_ckpt.get("id") != ckpt.get("id"):
            discard_workspace_checkpoint(previous_ckpt)
        return ckpt
    except Exception as exc:
        print(f"[Checkpoint] Failed to finalize workspace checkpoint: {exc}", flush=True)
        discard_workspace_checkpoint(ckpt)
        return None


def _apply_tree_delta(
    cwd_path: Path,
    from_tree: str,
    to_tree: str,
    *,
    expected_current_tree: str = "",
    protected_tree: str = "",
) -> tuple[list[str], list[str]]:
    """Apply tree delta `from_tree -> to_tree` onto `cwd_path` via a temp index (preserving `.git/index`)."""
    cwd = str(cwd_path)
    diffs = _diff_git_trees(cwd, from_tree, to_tree)
    cand_paths = [rel_path for _, rel_path in diffs]
    live_tree = expected_current_tree or from_tree
    cur_blobs = _tree_blob_map(cwd, live_tree, cand_paths) if (expected_current_tree or protected_tree) else {}
    from_blobs = _tree_blob_map(cwd, from_tree, cand_paths) if expected_current_tree else cur_blobs
    prot_blobs = _tree_blob_map(cwd, protected_tree, cand_paths) if protected_tree else {}

    updated: list[str] = []
    removed: list[str] = []
    to_checkout: list[str] = []
    for status, rel_path in diffs:
        # Skip paths altered externally after finalize or committed at a newer HEAD.
        if expected_current_tree and cur_blobs.get(rel_path) != from_blobs.get(rel_path):
            continue
        if protected_tree and cur_blobs.get(rel_path) == prot_blobs.get(rel_path):
            continue
        target = (cwd_path / rel_path).resolve()
        if cwd_path not in target.parents:
            continue
        if status == "D":
            if target.is_file() or target.is_symlink():
                try:
                    target.unlink()
                    _prune_empty_parents(target, cwd_path)
                    removed.append(rel_path)
                except OSError:
                    pass
        else:
            to_checkout.append(rel_path)

    if to_checkout:
        fd, tmp_idx_str = tempfile.mkstemp(prefix="sanctuary_restore_idx_")
        os.close(fd)
        tmp_idx = Path(tmp_idx_str)
        tmp_idx.unlink(missing_ok=True)
        try:
            env = dict(os.environ, GIT_INDEX_FILE=str(tmp_idx))
            rc_rt, _, _ = _run_git(["read-tree", to_tree], cwd=cwd, env=env, timeout=10.0)
            if rc_rt == 0:
                payload = b"\0".join(p.encode("utf-8") for p in to_checkout) + b"\0"
                rc_co, _, _ = _run_git(
                    ["checkout-index", "-f", "--stdin", "-z"],
                    cwd=cwd,
                    env=env,
                    stdin_bytes=payload,
                    timeout=20.0,
                )
                if rc_co == 0:
                    updated.extend(to_checkout)
        finally:
            tmp_idx.unlink(missing_ok=True)
    return updated, removed


def restore_workspace_checkpoint(
    ckpt: dict[str, Any] | None,
    *,
    mid_turn: bool = False,
) -> dict[str, Any] | None:
    """Surgically revert workspace & Oasis staging mutations recorded in `ckpt` (idempotent)."""
    if not isinstance(ckpt, dict):
        return None
    with _CHECKPOINT_LOCK:
        if ckpt.get("rolled_back"):
            return None
        ckpt["rolled_back"] = True

    cwd = str(ckpt.get("cwd") or "")
    if not cwd or not os.path.isdir(cwd):
        discard_workspace_checkpoint(ckpt)
        return None

    restored: list[str] = []
    removed: list[str] = []
    oasis_restored = False
    cwd_path = Path(cwd).resolve()

    try:
        if ckpt.get("kind") == "git":
            pre_tree = str(ckpt.get("pre_tree") or "").strip()
            rc_cat, _, _ = _run_git(["cat-file", "-e", f"{pre_tree}^{{tree}}"], cwd=cwd, timeout=5.0)
            if pre_tree and rc_cat == 0:
                cur_head = _get_head_oid(cwd)
                ckpt_head = str(ckpt.get("head_oid") or "").strip()
                cur_worktree_tree, _ = _write_worktree_tree(cwd)
                prot_tree = ""
                if cur_head and ckpt_head != cur_head:
                    rc_ht, out_ht, _ = _run_git(["rev-parse", f"{cur_head}^{{tree}}"], cwd=cwd, timeout=5.0)
                    if rc_ht == 0:
                        prot_tree = out_ht.decode("utf-8", errors="replace").strip()
                if not mid_turn and ckpt.get("post_tree"):
                    delta_restored, delta_removed = _apply_tree_delta(
                        cwd_path,
                        str(ckpt["post_tree"]),
                        pre_tree,
                        expected_current_tree=cur_worktree_tree,
                        protected_tree=prot_tree,
                    )
                else:
                    delta_restored, delta_removed = _apply_tree_delta(
                        cwd_path,
                        cur_worktree_tree,
                        pre_tree,
                        protected_tree=prot_tree,
                    )
                restored.extend(delta_restored)
                removed.extend(delta_removed)

                rolled_paths = [*delta_restored, *delta_removed]
                staged_tree = str(ckpt.get("staged_tree") or "").strip()
                if rolled_paths and staged_tree:
                    same_head = bool(ckpt_head and cur_head and cur_head == ckpt_head)
                    target_tree = staged_tree if same_head else (cur_head or staged_tree)
                    for start in range(0, len(rolled_paths), 200):
                        chunk = rolled_paths[start : start + 200]
                        _run_git(["reset", "-q", target_tree, "--", *chunk], cwd=cwd, timeout=10.0)

            staging_dir = _oasis_staging_dir(cwd)
            should_check_staging = mid_turn or bool(ckpt.get("staging_changed"))
            if staging_dir is not None and should_check_staging:
                pre_staging = ckpt.get("staging_digests") if isinstance(ckpt.get("staging_digests"), dict) else {}
                allowed_staging = (
                    None
                    if mid_turn
                    else set(ckpt.get("staging_touched_paths") or ()) or None
                )
                bdir = Path(str(ckpt.get("backup_dir") or "")) if ckpt.get("backup_dir") else Path("")
                s_rest, s_rem = _restore_snapshot_dir(
                    staging_dir,
                    bdir / "staging.oesl",
                    pre_staging,
                    had_dir=bool(ckpt.get("had_staging_dir", True)),
                    allowed_paths=allowed_staging,
                )
                if s_rest or s_rem:
                    oasis_restored = True
                    restored.extend(f"packages/oasis/plugins/staging.oesl/{p}" for p in s_rest)
                    removed.extend(f"packages/oasis/plugins/staging.oesl/{p}" for p in s_rem)
                    try:
                        from shell.modules import shell_kernel

                        if not shell_kernel.list_manifests():
                            shell_kernel.discover()
                        compile_world = shell_kernel.get_capability("oasis.compile_world")
                        if callable(compile_world):
                            compile_world()
                    except Exception as comp_exc:
                        print(f"[Checkpoint] Oasis world.opak recompile after rollback failed: {comp_exc}", flush=True)
        else:
            pre_files = ckpt.get("file_digests") if isinstance(ckpt.get("file_digests"), dict) else {}
            allowed_files = None if mid_turn else (set(ckpt.get("touched_paths") or ()) or None)
            bdir = Path(str(ckpt.get("backup_dir") or ""))
            f_rest, f_rem = _restore_snapshot_dir(
                cwd_path,
                bdir / "files",
                pre_files,
                had_dir=True,
                allowed_paths=allowed_files,
                skip_dirs=_SKIP_NONGIT_DIRS,
                max_bytes=_MAX_NONGIT_FILE_BYTES,
            )
            restored.extend(f_rest)
            removed.extend(f_rem)

        all_changed = [*restored, *removed]
        if any(p.startswith("packages/") and "/web/" in p for p in all_changed):
            build_script = cwd_path / "scripts" / "buildWeb.js"
            if build_script.is_file() and not os.environ.get("SANCTUARY_SKIP_ROLLBACK_WEB_BUILD"):
                try:
                    subprocess.run(
                        ["node", str(build_script)],
                        cwd=cwd,
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        timeout=20,
                    )
                except Exception:
                    pass
        if any("oasis" in p or ".oes" in p for p in all_changed):
            oasis_restored = True
    finally:
        discard_workspace_checkpoint(ckpt)

    if not restored and not removed and not oasis_restored:
        return None
    return {
        "restored": restored,
        "removed": removed,
        "oasis_restored": oasis_restored,
        "count": len(restored) + len(removed),
    }


_WORKTREE_LOCK = threading.RLock()
_ACTIVE_WORKTREES: dict[str, "WorktreeSandbox"] = {}
_MERGED_WORKTREE_CHECKPOINTS: dict[str, dict[str, Any]] = {}
_MAX_MERGED_CHECKPOINTS = 64


class WorktreeMergeError(RuntimeError):
    """Raised when merging an isolated git worktree back into the workspace fails."""


def _resolve_repo_dir(override: str | os.PathLike[str] | None = None) -> Path:
    if override is not None:
        return Path(override)
    if ROOT_DIR != _INITIAL_ROOT_DIR:
        return Path(ROOT_DIR)
    return Path(_shell_paths.ROOT_DIR)


def _resolve_worktrees_dir(override: str | os.PathLike[str] | None = None) -> Path:
    if override is not None:
        return Path(override)
    if WORKTREES_DIR != _INITIAL_WORKTREES_DIR:
        return Path(WORKTREES_DIR)
    return Path(_shell_paths.WORKTREES_DIR)


def validate_worktree_task_id(task_id: str) -> str:
    """Validate an ephemeral worktree `task_id` as a safe single directory component."""
    if not isinstance(task_id, str):
        raise ValueError(f"task_id must be a string, got {type(task_id).__name__}")
    clean = task_id.strip()
    if not clean or clean in (".", "..", ".gitkeep"):
        raise ValueError(f"Invalid worktree task_id: {task_id!r}")
    if any(ch in ("/", "\\", ":", "\x00") or ord(ch) < 32 for ch in clean):
        raise ValueError(f"Invalid path characters in worktree task_id: {task_id!r}")
    return clean


def _force_remove_worktree(repo_dir: Path, wt_path: Path) -> None:
    cwd = str(repo_dir)
    if wt_path.exists():
        _run_git(["worktree", "remove", "--force", str(wt_path)], cwd=cwd, timeout=15.0)
    if wt_path.exists():
        shutil.rmtree(wt_path, onexc=_clear_readonly)
    if _is_git_worktree(cwd):
        _run_git(["worktree", "prune"], cwd=cwd, timeout=15.0)


def _record_merged_checkpoint(task_id: str, ckpt: dict[str, Any]) -> None:
    with _WORKTREE_LOCK:
        _MERGED_WORKTREE_CHECKPOINTS.pop(task_id, None)
        _MERGED_WORKTREE_CHECKPOINTS[task_id] = ckpt
        while len(_MERGED_WORKTREE_CHECKPOINTS) > _MAX_MERGED_CHECKPOINTS:
            oldest_key = next(iter(_MERGED_WORKTREE_CHECKPOINTS))
            evicted = _MERGED_WORKTREE_CHECKPOINTS.pop(oldest_key, None)
            if evicted is not None:
                discard_workspace_checkpoint(evicted)


class WorktreeSandbox:
    """Ephemeral `git worktree` sandbox under `WORKTREES_DIR` with diff extraction, 3-way merge & rollback."""

    def __init__(
        self,
        task_id: str,
        *,
        repo_dir: str | os.PathLike[str] | None = None,
        worktrees_dir: str | os.PathLike[str] | None = None,
        session_id: str = "",
        sync_dirty: bool = True,
        merge_on_verify: bool = True,
        merge_on_close: bool = False,
    ) -> None:
        self.task_id = validate_worktree_task_id(task_id)
        self.repo_dir = _resolve_repo_dir(repo_dir).expanduser().resolve()
        self.worktrees_dir = _resolve_worktrees_dir(worktrees_dir).expanduser().resolve()
        self.path = (self.worktrees_dir / self.task_id).resolve()
        if not self.path.is_relative_to(self.worktrees_dir) or self.path == self.worktrees_dir:
            raise ValueError(f"Worktree path {self.path} escapes {self.worktrees_dir}")
        self.session_id = str(session_id or self.task_id).strip() or self.task_id
        self.sync_dirty = bool(sync_dirty)
        self.merge_on_verify = bool(merge_on_verify)
        self.merge_on_close = bool(merge_on_close)
        self.baseline_tree = ""
        self.verified = False
        self.merged = False
        self.pruned = False
        self.checkpoint: dict[str, Any] | None = None
        self._merge_result: dict[str, Any] | None = None

    def open(self) -> "WorktreeSandbox":
        if not _is_git_worktree(str(self.repo_dir)):
            raise RuntimeError(f"Repository is not a git worktree: {self.repo_dir}")
        rc_top, out_top, err_top = _run_git(["rev-parse", "--show-toplevel"], cwd=str(self.repo_dir), timeout=5.0)
        if rc_top != 0 or not out_top.strip():
            raise RuntimeError(f"Could not resolve git repository root for {self.repo_dir}: {err_top}")
        self.repo_dir = Path(out_top.decode("utf-8", errors="replace").strip()).resolve()
        rc_head, _, err_head = _run_git(["rev-parse", "--verify", "HEAD"], cwd=str(self.repo_dir), timeout=5.0)
        if rc_head != 0:
            raise RuntimeError(f"Repository has no valid HEAD commit for worktree creation: {err_head}")

        self.worktrees_dir.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            _force_remove_worktree(self.repo_dir, self.path)
        else:
            _run_git(["worktree", "prune"], cwd=str(self.repo_dir), timeout=10.0)

        rc_add, _, err_add = _run_git(
            ["worktree", "add", "--detach", str(self.path), "HEAD"],
            cwd=str(self.repo_dir),
            timeout=25.0,
        )
        if rc_add != 0:
            raise RuntimeError(f"git worktree add failed for {self.path}: {err_add}")

        try:
            if self.sync_dirty:
                base_tree, _ = _write_worktree_tree(str(self.repo_dir))
                rc_rst, _, err_rst = _run_git(
                    ["read-tree", "--reset", "-u", base_tree],
                    cwd=str(self.path),
                    timeout=20.0,
                )
                if rc_rst != 0:
                    raise RuntimeError(f"Failed to sync working tree snapshot into {self.path}: {err_rst}")
                self.baseline_tree = base_tree
            else:
                rc_ht, out_ht, err_ht = _run_git(
                    ["rev-parse", "HEAD^{tree}"],
                    cwd=str(self.repo_dir),
                    timeout=5.0,
                )
                if rc_ht != 0 or not out_ht.strip():
                    raise RuntimeError(f"Failed to resolve HEAD tree: {err_ht}")
                self.baseline_tree = out_ht.decode("utf-8", errors="replace").strip()
        except Exception:
            _force_remove_worktree(self.repo_dir, self.path)
            raise

        self.pruned = False
        with _WORKTREE_LOCK:
            _ACTIVE_WORKTREES[self.task_id] = self
        return self

    def extract_diff_sync(self) -> str:
        if not self.path.is_dir() or not self.baseline_tree:
            raise RuntimeError(f"Worktree '{self.task_id}' is not open at {self.path}")
        wt_tree, _ = _write_worktree_tree(str(self.path))
        if wt_tree == self.baseline_tree:
            return ""
        rc_diff, out_diff, err_diff = _run_git(
            ["diff", "--no-ext-diff", "--full-index", self.baseline_tree, wt_tree],
            cwd=str(self.repo_dir),
            timeout=20.0,
        )
        if rc_diff != 0:
            raise RuntimeError(f"git diff failed for worktree '{self.task_id}': {err_diff}")
        return out_diff.decode("utf-8", errors="replace").replace("\r\n", "\n")

    async def extract_diff(self) -> str:
        return await asyncio.to_thread(self.extract_diff_sync)

    def mark_verified(self, verified: bool = True) -> None:
        self.verified = bool(verified)

    async def verify(
        self,
        check: Callable[[Path], Any] | None = None,
        *,
        merge: bool | None = None,
    ) -> bool:
        if check is None:
            ok = True
        elif inspect.iscoroutinefunction(check):
            ok = bool(await check(self.path))
        else:
            res = await asyncio.to_thread(check, self.path)
            if inspect.isawaitable(res):
                res = await res
            ok = bool(res)
        self.verified = ok
        should_merge = self.merge_on_verify if merge is None else bool(merge)
        if ok and should_merge and not self.merged:
            await self.merge()
        return self.verified

    def merge_sync(self) -> dict[str, Any]:
        with _WORKTREE_LOCK:
            if self.merged and self._merge_result is not None:
                return dict(self._merge_result)
            if not self.path.is_dir() or not self.baseline_tree:
                raise RuntimeError(f"Worktree '{self.task_id}' is not open at {self.path}")

            wt_tree, _ = _write_worktree_tree(str(self.path))
            if wt_tree == self.baseline_tree:
                self.merged = True
                self._merge_result = {
                    "merged": True,
                    "changed": False,
                    "diff": "",
                    "touched_paths": [],
                    "checkpoint": None,
                }
                return dict(self._merge_result)

            diff_text = self.extract_diff_sync()
            repo_now_tree, _ = _write_worktree_tree(str(self.repo_dir))
            rc_mt, out_mt, err_mt = _run_git(
                ["merge-tree", "--write-tree", f"--merge-base={self.baseline_tree}", repo_now_tree, wt_tree],
                cwd=str(self.repo_dir),
                timeout=20.0,
            )
            mt_stdout = out_mt.decode("utf-8", errors="replace").strip()
            if rc_mt != 0 or not mt_stdout:
                detail = mt_stdout or err_mt or "unknown merge-tree conflict"
                raise WorktreeMergeError(f"Merge conflict in worktree '{self.task_id}': {detail}")

            merged_tree = mt_stdout.splitlines()[0].strip()
            expected_diffs = _diff_git_trees(str(self.repo_dir), repo_now_tree, merged_tree)
            ckpt = capture_workspace_checkpoint(str(self.repo_dir), session_id=self.session_id)
            updated, removed = _apply_tree_delta(self.repo_dir, repo_now_tree, merged_tree)
            if expected_diffs and not (updated or removed):
                if ckpt is not None:
                    discard_workspace_checkpoint(ckpt)
                raise WorktreeMergeError(f"Failed to check out merged files for worktree '{self.task_id}'")
            final_ckpt = finalize_workspace_checkpoint(ckpt)
            self.checkpoint = final_ckpt
            if final_ckpt is not None:
                _record_merged_checkpoint(self.task_id, final_ckpt)
            touched = sorted(set(updated) | set(removed))
            self.merged = True
            self._merge_result = {
                "merged": True,
                "changed": bool(touched),
                "diff": diff_text,
                "touched_paths": touched,
                "checkpoint": final_ckpt,
            }
            return dict(self._merge_result)

    async def merge(self) -> dict[str, Any]:
        return await asyncio.to_thread(self.merge_sync)

    def rollback_sync(self) -> dict[str, Any] | None:
        return rollback_worktree_merge(self.checkpoint or self.task_id)

    async def rollback(self) -> dict[str, Any] | None:
        return await asyncio.to_thread(self.rollback_sync)

    def prune_sync(self) -> None:
        with _WORKTREE_LOCK:
            if _ACTIVE_WORKTREES.get(self.task_id) is self:
                _ACTIVE_WORKTREES.pop(self.task_id, None)
        if not self.pruned:
            _force_remove_worktree(self.repo_dir, self.path)
            self.pruned = True

    async def prune(self) -> None:
        await asyncio.to_thread(self.prune_sync)

    def _exit_sync(self, had_exception: bool) -> None:
        try:
            if (
                not had_exception
                and not self.merged
                and self.path.is_dir()
                and ((self.verified and self.merge_on_verify) or self.merge_on_close)
            ):
                self.merge_sync()
        finally:
            self.prune_sync()

    def __enter__(self) -> "WorktreeSandbox":
        return self.open()

    def __exit__(self, exc_type, exc, tb) -> None:
        self._exit_sync(exc_type is not None)

    async def __aenter__(self) -> "WorktreeSandbox":
        return await asyncio.to_thread(self.open)

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await asyncio.to_thread(self._exit_sync, exc_type is not None)


def rollback_worktree_merge(target: str | dict[str, Any] | None) -> dict[str, Any] | None:
    """Roll back files merged from a `WorktreeSandbox` by `task_id` or finalized checkpoint dict."""
    if target is None:
        return None
    with _WORKTREE_LOCK:
        if isinstance(target, str):
            ckpt = _MERGED_WORKTREE_CHECKPOINTS.pop(target.strip(), None)
        elif isinstance(target, dict):
            ckpt = target
            target_id = ckpt.get("id")
            if target_id:
                for key in [k for k, v in _MERGED_WORKTREE_CHECKPOINTS.items() if v.get("id") == target_id]:
                    _MERGED_WORKTREE_CHECKPOINTS.pop(key, None)
        else:
            return None
    if not isinstance(ckpt, dict):
        return None
    return restore_workspace_checkpoint(ckpt, mid_turn=False)


def close_active_worktrees(*, merge_unverified: bool = False, allow_merge: bool = True) -> list[dict[str, Any]]:
    """Prune active ephemeral worktrees (optionally merging verified or `merge_on_close` ones)."""
    with _WORKTREE_LOCK:
        active = list(_ACTIVE_WORKTREES.values())
    outcomes: list[dict[str, Any]] = []
    for sb in active:
        outcome: dict[str, Any] = {"task_id": sb.task_id, "merged": False, "pruned": False}
        try:
            if (
                allow_merge
                and not sb.merged
                and sb.path.is_dir()
                and (sb.verified or sb.merge_on_close or merge_unverified)
            ):
                res = sb.merge_sync()
                outcome.update(res)
        except Exception as exc:
            outcome["error"] = str(exc)
        finally:
            try:
                sb.prune_sync()
                outcome["pruned"] = True
            except Exception as exc:
                outcome.setdefault("error", str(exc))
        outcomes.append(outcome)
    return outcomes


atexit.register(lambda: close_active_worktrees(allow_merge=False))
