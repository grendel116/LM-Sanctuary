"""Tests for Oasis `audit-assets` CLI and Sebile whiteboard topic replacement."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
PACKAGES_DIR = ROOT_DIR / "packages"
if str(PACKAGES_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGES_DIR))

from oasis import cli as oasis_cli
from sanctuary.tools import journals


def test_audit_assets_clean_and_query(monkeypatch, tmp_path: Path) -> None:
    pkg_plugins = tmp_path / "packages" / "oasis" / "plugins"
    core_dir = pkg_plugins / "core.oesm"
    sanc_dir = pkg_plugins / "sanctuary.oesp"
    (core_dir / "meshes").mkdir(parents=True)
    (sanc_dir / "records" / "items").mkdir(parents=True)
    (sanc_dir / "meshes" / "armor").mkdir(parents=True)

    mesh_file = sanc_dir / "meshes" / "armor" / "demo_wrap.glb"
    mesh_file.write_bytes(b"glTF-demo-bytes")
    rec_file = sanc_dir / "records" / "items" / "demo_wrap.yaml"
    rec_file.write_text("mesh_path: meshes/armor/demo_wrap.glb\n", encoding="utf-8")

    monkeypatch.setattr(oasis_cli, "ROOT_DIR", tmp_path)

    res = oasis_cli.execute_cli(["audit-assets", "--query", "demo_wrap"])
    assert res["ok"] is True
    assert res["forbidden_engine_plugins_exists"] is False
    assert res["missing_ref_count"] == 0
    assert any(m["path"].endswith("demo_wrap.glb") and m["bytes"] == 15 for m in res["disk_matches"])


def test_audit_assets_flags_missing_refs_and_forbidden_engine_plugins(monkeypatch, tmp_path: Path) -> None:
    pkg_plugins = tmp_path / "packages" / "oasis" / "plugins"
    sanc_dir = pkg_plugins / "sanctuary.oesp"
    (pkg_plugins / "core.oesm").mkdir(parents=True)
    (sanc_dir / "records" / "items").mkdir(parents=True)
    (tmp_path / "packages" / "oasis" / "engine" / "plugins").mkdir(parents=True)

    rec_file = sanc_dir / "records" / "items" / "broken.yaml"
    rec_file.write_text("mesh_path: meshes/armor/nonexistent.glb\n", encoding="utf-8")

    monkeypatch.setattr(oasis_cli, "ROOT_DIR", tmp_path)

    res = oasis_cli.execute_cli(["audit-assets"])
    assert res["ok"] is False
    assert res["forbidden_engine_plugins_exists"] is True
    assert res["missing_ref_count"] == 1
    assert res["missing_refs"][0]["missing"] == "meshes/armor/nonexistent.glb"


def test_whiteboard_summary_replaces_stale_topic_bullets() -> None:
    existing = (
        "- root_cause: guessed wrong folder\n"
        "- paths: data/oasis/plugins/old.yaml"
    )
    additions = [
        "root_cause: moved in commit 26fc1cf",
        "next: rebuild world.opak",
    ]
    merged = journals._merge_whiteboard_summary(existing, additions, cap=800)
    lines = merged.splitlines()

    assert "- root_cause: moved in commit 26fc1cf" in lines
    assert "- root_cause: guessed wrong folder" not in lines
    assert "- paths: data/oasis/plugins/old.yaml" in lines
    assert "- next: rebuild world.opak" in lines
    assert len(lines) == 3
