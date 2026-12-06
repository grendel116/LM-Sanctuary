#!/usr/bin/env python3
"""Postmortem analyzer & failure-to-eval exporter for Sanctuary OpenHands trajectories."""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _traces_dir(root: Path) -> Path:
    return root / "data" / "sanctuary" / "logs" / "harness_traces"


def analyze_trajectories(traces_dir: Path, last_n: int = 20) -> dict[str, Any]:
    runs_path = traces_dir / "runs.jsonl"
    runs: list[dict[str, Any]] = []
    if runs_path.is_file():
        with open(runs_path, "r", encoding="utf-8") as f:
            for ln in f:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    obj = json.loads(ln)
                    if isinstance(obj, dict):
                        runs.append(obj)
                except Exception:
                    continue
    recent = runs[-max(1, last_n):]
    err_counts: dict[str, int] = {}
    slow_tools: list[tuple[float, str, str]] = []
    high_step_runs: list[dict[str, Any]] = []
    unverified_mutations = 0

    for r in recent:
        if int(r.get("tool_calls", 0)) >= 25 or r.get("status") in ("error", "stuck"):
            high_step_runs.append({
                "session_id": r.get("session_id"),
                "turns": r.get("turns"),
                "tool_calls": r.get("tool_calls"),
                "status": r.get("status"),
                "trajectory_file": r.get("trajectory_file"),
            })
        if r.get("mutated_files") and not r.get("verified", True):
            unverified_mutations += 1
        for item in r.get("error_tools") or ():
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                key = f"{item[0]}: {str(item[1])[:100]}"
                err_counts[key] = err_counts.get(key, 0) + 1
        tfile = r.get("trajectory_file")
        if tfile and os.path.isfile(tfile):
            try:
                with open(tfile, "r", encoding="utf-8") as tf:
                    for tln in tf:
                        ev = json.loads(tln)
                        dur = float(ev.get("duration_s") or 0.0)
                        if dur >= 5.0:
                            slow_tools.append((dur, str(ev.get("tool") or ""), str(ev.get("args") or "")[:100]))
            except Exception:
                pass

    slow_tools.sort(reverse=True)
    top_errors = sorted(err_counts.items(), key=lambda kv: kv[1], reverse=True)[:10]
    proposals: list[str] = []
    for err_sig, cnt in top_errors:
        if cnt >= 2:
            proposals.append(f"Recurring error ({cnt}x): {err_sig} -> add self-healing or AGENTS.md rule.")
    if unverified_mutations:
        proposals.append(f"{unverified_mutations} mutating run(s) finished without verification; ensure verify.py covers those paths.")

    return {
        "sample_size": len(recent),
        "high_step_or_failed_runs": high_step_runs,
        "top_errors": top_errors,
        "slowest_tool_calls": slow_tools[:10],
        "proposals": proposals,
    }


def emit_eval_fixture(trajectory_path: Path, out_dir: Path) -> Path:
    events: list[dict[str, Any]] = []
    with open(trajectory_path, "r", encoding="utf-8") as f:
        for ln in f:
            ln = ln.strip()
            if not ln:
                continue
            try:
                ev = json.loads(ln)
                if isinstance(ev, dict):
                    events.append({
                        "turn": ev.get("turn"),
                        "tool": ev.get("tool"),
                        "args": ev.get("args"),
                        "is_error": bool(ev.get("is_error")),
                        "duration_s": ev.get("duration_s"),
                    })
            except Exception:
                continue
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"eval_{trajectory_path.stem}_{int(time.time())}.json"
    fixture = {
        "source_trajectory": trajectory_path.name,
        "event_count": len(events),
        "error_events": [e for e in events if e.get("is_error")],
        "events": events[:100],
    }
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(fixture, f, indent=2, ensure_ascii=False)
    return out_file


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Analyze Sanctuary OpenHands harness trajectories.")
    parser.add_argument("--last", type=int, default=20, help="Number of recent runs to inspect.")
    parser.add_argument("--traces-dir", default=None, help="Override harness_traces directory.")
    parser.add_argument("--emit-eval", default=None, help="Path to a per-run trajectory JSONL to export as an eval fixture.")
    parser.add_argument("--eval-dir", default=None, help="Destination directory for emitted eval fixtures.")
    args = parser.parse_args(argv)

    root = _repo_root()
    if args.emit_eval:
        tpath = Path(args.emit_eval)
        edir = Path(args.eval_dir) if args.eval_dir else (root / "tests" / "sanctuary" / "evals")
        written = emit_eval_fixture(tpath, edir)
        print(f"EMITTED_EVAL: {written}")
        return 0

    tdir = Path(args.traces_dir) if args.traces_dir else _traces_dir(root)
    report = analyze_trajectories(tdir, last_n=args.last)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
