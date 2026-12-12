"""Workspace hygiene for the REPO_MAP boundaries (docs/REPO_MAP.md).

    python scripts/clean_workspace.py --purge-tmp   # empty data/tmp/{scratch,artifacts,worktrees}, keep .gitkeep
    python scripts/clean_workspace.py --check       # warn about runtime junk inside packages/; exit 1 if any

`--check` lists, under packages/:
  - untracked or git-ignored files (runtime writes, downloads, build output), collapsed per directory;
  - backup/merge leftovers (*.bak, *.orig, *.rej, *.tmp, *~), tracked or not;
  - loose media: tracked media files outside an `assets/` dir or an Oasis plugin folder (*.oesm/*.oesp/*.oesl).
`__pycache__/`, `*.pyc`, and Cargo `packages/oasis/engine/target/` are skipped: tools write them beside source by design.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "packages"))

from shell.paths import ROOT_DIR, purge_tmp  # noqa: E402

BACKUP_SUFFIXES = (".bak", ".orig", ".rej", ".tmp", "~")
MEDIA_SUFFIXES = frozenset({
    ".mp3", ".wav", ".ogg", ".flac", ".m4a", ".mp4", ".webm", ".mov",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff",
    ".glb", ".gltf", ".blend", ".fbx", ".obj",
})
PLUGIN_SUFFIXES = (".oesm", ".oesp", ".oesl")


def _git_ls(*args: str) -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z", *args, "--", "packages"],
        cwd=ROOT_DIR, check=True, capture_output=True, text=True, encoding="utf-8",
    ).stdout
    return [p for p in out.split("\0") if p]


def _is_skippable_generated(rel: str) -> bool:
    parts = rel.split("/")
    if "__pycache__" in parts or rel.endswith(".pyc"):
        return True
    norm = rel.rstrip("/")
    return norm == "packages/oasis/engine/target" or norm.startswith("packages/oasis/engine/target/")


def _is_loose_media(rel: str) -> bool:
    parts = rel.split("/")
    if Path(rel).suffix.lower() not in MEDIA_SUFFIXES:
        return False
    return "assets" not in parts[:-1] and not any(p.endswith(PLUGIN_SUFFIXES) for p in parts[:-1])


def check() -> int:
    deleted = set(_git_ls("--deleted"))
    tracked = [p for p in _git_ls("--cached") if p not in deleted]
    untracked = _git_ls("--others", "--exclude-standard")
    ignored = _git_ls("--others", "--ignored", "--exclude-standard", "--directory")
    findings = {
        "untracked files": [p for p in untracked if not _is_skippable_generated(p)],
        "git-ignored runtime files/dirs": [p for p in ignored if not _is_skippable_generated(p)],
        "backup/merge leftovers": [p for p in tracked + untracked if p.endswith(BACKUP_SUFFIXES)],
        "loose media outside assets/ or plugin folders": [p for p in tracked if _is_loose_media(p)],
    }
    total = 0
    for label, paths in findings.items():
        if paths:
            total += len(paths)
            print(f"WARNING: {len(paths)} {label} in packages/:")
            for p in sorted(paths):
                print(f"  {p}")
    print("packages/ is clean." if not total else f"{total} finding(s); packages/ must hold source only (docs/REPO_MAP.md).")
    return 1 if total else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--purge-tmp", action="store_true", help="empty data/tmp scratch/artifacts/worktrees and prune git worktrees")
    parser.add_argument("--check", action="store_true", help="warn about runtime artifacts, backups and loose media in packages/")
    args = parser.parse_args(argv)
    if not (args.purge_tmp or args.check):
        parser.error("pass --purge-tmp and/or --check")
    if args.purge_tmp:
        purge_tmp()
        print("Purged data/tmp/{scratch,artifacts,worktrees}.")
    return check() if args.check else 0


if __name__ == "__main__":
    sys.exit(main())
