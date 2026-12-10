"""Surgical workspace & Oasis staging checkpoint/rollback for coding turns (zero regex).

Preserves all pre-existing uncommitted/untracked user files untouched while reverting
files created, modified, or deleted by an interrupted or deleted coding turn.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from shell.paths import SANCTUARY_DATA_DIR

_CHECKPOINT_ROOT = SANCTUARY_DATA_DIR / "state" / "turn_checkpoints"
_CHECKPOINT_LOCK = threading.Lock()
_SKIP_NONGIT_DIRS = frozenset({
    ".git",
    ".venv",
    "node_modules",
    "data",
    "dist",
    "__pycache__",
    ".openhands",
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
        _run_git(
            ["rm", "-r", "--cached", "--ignore-unmatch", "-q", "--", ".openhands"],
            cwd=cwd,
            env=env,
            timeout=10.0,
        )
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
        if rel_path and not rel_path.startswith(".openhands/"):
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
                if mid_turn or not ckpt.get("post_tree"):
                    after_tree, _ = _write_worktree_tree(cwd)
                else:
                    after_tree = str(ckpt["post_tree"])
                diffs = _diff_git_trees(cwd, after_tree, pre_tree)
                to_checkout: list[str] = []
                for status, rel_path in diffs:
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
                        rc_rt, _, _ = _run_git(["read-tree", pre_tree], cwd=cwd, env=env, timeout=10.0)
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
                                restored.extend(to_checkout)
                    finally:
                        tmp_idx.unlink(missing_ok=True)

                staged_tree = str(ckpt.get("staged_tree") or "").strip()
                if staged_tree:
                    rc_cur, out_cur, _ = _run_git(["write-tree"], cwd=cwd, timeout=10.0)
                    cur_staged = out_cur.decode("utf-8", errors="replace").strip() if rc_cur == 0 else ""
                    if cur_staged and cur_staged != staged_tree:
                        _run_git(["read-tree", staged_tree], cwd=cwd, timeout=10.0)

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
                        from oasis.routes.oasis import compile_world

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
