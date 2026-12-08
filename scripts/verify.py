#!/usr/bin/env python3
"""Deterministic, diff-aware fast-failing verifier for LM-Sanctuary."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path


def _repo_root(cwd: str | None) -> Path:
    return Path(cwd or os.getcwd()).resolve()


def _discover_touched_files(root: Path) -> list[str]:
    files: set[str] = set()
    for args in (
        ["git", "-C", str(root), "diff", "--name-only", "HEAD"],
        ["git", "-C", str(root), "ls-files", "--others", "--exclude-standard"],
    ):
        try:
            proc = subprocess.run(args, capture_output=True, text=True, timeout=10)
            if proc.returncode == 0:
                for ln in (proc.stdout or "").splitlines():
                    p = ln.strip().replace("\\", "/")
                    if p and not p.startswith((".git/", "dist/", "data/", "packages/oasis/engine/target/")):
                        files.add(p)
        except Exception:
            pass
    return sorted(files)


def _workspace_python(root: Path) -> str:
    win_py = root / ".venv" / "Scripts" / "python.exe"
    if win_py.is_file():
        return str(win_py)
    nix_py = root / ".venv" / "bin" / "python"
    if nix_py.is_file():
        return str(nix_py)
    return sys.executable


def _plan_checks(root: Path, files: list[str]) -> tuple[list[tuple[str, list[str], Path]], list[str]]:
    py = _workspace_python(root)
    checks: list[tuple[str, list[str], Path]] = []
    seen_keys: set[str] = set()
    notes: list[str] = []

    def add(key: str, cmd: list[str], cwd: Path | None = None) -> None:
        if key not in seen_keys:
            seen_keys.add(key)
            checks.append((key, cmd, cwd or root))

    needs_web_build = False
    js_test_globs: set[str] = set()
    oasis_crates: set[str] = set()
    needs_oasis_check = False
    sanctuary_py_tests: set[str] = set()
    needs_codex_py = False
    needs_oasis_py = False

    for raw in files:
        p = raw.strip().replace("\\", "/")
        if not p:
            continue
        if p.startswith("packages/") and "/web/" in p:
            needs_web_build = True
            pkg = p.split("/")[1]
            tdir = root / "tests" / pkg
            if tdir.is_dir():
                for tf in sorted(tdir.glob("*.test.js")):
                    js_test_globs.add(str(tf.relative_to(root)).replace("\\", "/"))
        if p.startswith("packages/browser/gecko/"):
            notes.append(
                f"Gecko files touched ({p}): run `{py} packages/browser/gecko/bootstrap_gecko.py --rebrand-dist dist/browser/lm-sanctuary`"
            )
        if p.startswith("packages/oasis/engine/"):
            needs_oasis_check = True
            parts = p.split("/")
            if len(parts) >= 5 and parts[3] == "crates":
                oasis_crates.add(parts[4])
        if p.startswith("packages/shell/codex/") or p == "tests/shell/test_codex_adapters.py" or p == "tests/shell/test_codex_core_and_vault.py":
            needs_codex_py = True
        if p in ("packages/sanctuary/core/openhands_harness.py", "packages/sanctuary/core/transmission.py", "packages/sanctuary/runners/runner.py"):
            sanctuary_py_tests.update([
                "tests/sanctuary/test_harness_gearing.py",
                "tests/sanctuary/test_honey_harness.py",
                "tests/sanctuary/test_transmission_and_coding.py",
            ])
        elif p.startswith("packages/sanctuary/") or p.startswith("tests/sanctuary/"):
            stem = Path(p).stem
            cand = root / "tests" / "sanctuary" / f"test_{stem}.py"
            if p.startswith("tests/sanctuary/test_") and p.endswith(".py"):
                sanctuary_py_tests.add(p)
            elif cand.is_file():
                sanctuary_py_tests.add(str(cand.relative_to(root)).replace("\\", "/"))
            else:
                sanctuary_py_tests.add("tests/sanctuary/test_harness_gearing.py")
        if p.startswith("packages/oasis/") and p.endswith(".py") or p == "tests/oasis/test_oasis_routes.py":
            needs_oasis_py = True
        if p.startswith("tests/") and p.endswith(".test.js"):
            js_test_globs.add(p)

    if needs_web_build:
        add("buildWeb", ["node", "scripts/buildWeb.js"])
    if js_test_globs:
        add("node_tests", ["node", "--test", "--test-reporter=tap", *sorted(js_test_globs)])
    if needs_codex_py:
        add("codex_py", [py, "-m", "unittest", "tests/shell/test_codex_adapters.py", "tests/shell/test_codex_core_and_vault.py"])
    if sanctuary_py_tests:
        existing = [t for t in sorted(sanctuary_py_tests) if (root / t).is_file()]
        if existing:
            add("sanctuary_py", [py, "-m", "unittest", *existing])
    if needs_oasis_py and (root / "tests" / "oasis" / "test_oasis_routes.py").is_file():
        add("oasis_py", [py, "-m", "unittest", "tests/oasis/test_oasis_routes.py"])
    if needs_oasis_check:
        eng_dir = root / "packages" / "oasis" / "engine"
        if eng_dir.is_dir():
            add("cargo_check", ["cargo", "check", "--workspace"], cwd=eng_dir)
            for crate in sorted(oasis_crates):
                add(f"cargo_test_{crate}", ["cargo", "test", "-p", crate], cwd=eng_dir)

    return checks, notes


def run_verify(files: list[str] | None = None, cwd: str | None = None, timeout_s: int = 120) -> tuple[int, str]:
    root = _repo_root(cwd)
    touched = list(files) if files is not None else _discover_touched_files(root)
    if not touched:
        return 0, "VERIFY_OK: no touched files detected."

    checks, notes = _plan_checks(root, touched)
    if not checks and not notes:
        return 0, f"VERIFY_OK: no automated checks mapped for {len(touched)} file(s)."

    lines: list[str] = []
    failed = False
    for name, cmd, run_cwd in checks:
        resolved = shutil.which(cmd[0])
        if resolved is None:
            lines.append(f"FAIL [{name}] executable not on PATH: {cmd[0]}; install it or extend PATH")
            failed = True
            continue
        cmd = [resolved, *cmd[1:]]
        try:
            proc = subprocess.run(cmd, cwd=str(run_cwd), capture_output=True, text=True, timeout=timeout_s)
        except subprocess.TimeoutExpired:
            lines.append(f"FAIL [{name}] timeout after {timeout_s}s: {' '.join(cmd)}")
            failed = True
            continue
        except OSError as exc:
            lines.append(f"FAIL [{name}] could not launch: {exc}")
            failed = True
            continue

        if proc.returncode == 0:
            lines.append(f"PASS [{name}]")
        else:
            failed = True
            combined = "\n".join(p for p in (proc.stdout or "", proc.stderr or "") if p).splitlines()
            tail = "\n".join(combined[-35:])
            lines.append(f"FAIL [{name}] (exit {proc.returncode}): {' '.join(cmd)}\n{tail}")

    for n in notes:
        lines.append(f"NOTE: {n}")

    status = "VERIFY_FAIL" if failed else "VERIFY_OK"
    return (1 if failed else 0), f"{status}\n" + "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Diff-aware fast-failing verifier for LM-Sanctuary.")
    parser.add_argument("--files", nargs="*", default=None, help="Explicit list of touched files.")
    parser.add_argument("--cwd", default=None, help="Repository root.")
    parser.add_argument("--timeout", type=int, default=480, help="Per-check timeout in seconds.")
    args = parser.parse_args(argv)
    code, summary = run_verify(files=args.files, cwd=args.cwd, timeout_s=args.timeout)
    print(summary)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
