"""Tests for Shell Kernel Python module discovery, boundaries, and partial-module boot."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from shell.modules import ShellKernel, shell_kernel
from shell.paths import PACKAGES_DIR, SHELL_DIR

_PEER_IMPORT_RE = re.compile(
    r"^\s*(?:from|import)\s+(sanctuary|fediverse|messages|browser|oasis|sebile)\b",
    re.MULTILINE,
)


def test_repo_wide_python_module_boundaries() -> None:
    """Enforce zero unauthorized peer-to-peer Python imports across all packages."""
    allowed_peers: dict[str, set[str]] = {
        "shell": set(),
        "browser": set(),
        "fediverse": set(),
        "messages": set(),
        "oasis": set(),
        "sanctuary": {"sebile"},
        "sebile": {"sanctuary"},
    }
    shell_checked = [
        SHELL_DIR / "app.py",
        SHELL_DIR / "modules.py",
        SHELL_DIR / "v1_client.py",
        *sorted((SHELL_DIR / "archive").glob("*.py")),
        *sorted((SHELL_DIR / "routes").glob("*.py")),
    ]
    violations: list[str] = []
    for pkg, allowed in allowed_peers.items():
        files = shell_checked if pkg == "shell" else sorted((PACKAGES_DIR / pkg).rglob("*.py"))
        for path in files:
            if "__pycache__" in path.parts:
                continue
            text = path.read_text(encoding="utf-8")
            hits = {
                target
                for target in _PEER_IMPORT_RE.findall(text)
                if target != pkg and target not in allowed
            }
            if hits:
                violations.append(f"{path.relative_to(PACKAGES_DIR)}: {sorted(hits)}")
    assert violations == [], f"Found forbidden peer-to-peer Python imports:\n{violations}"


def test_fediverse_only_boot_degrades_llm_bridge_gracefully() -> None:
    from shell.app import create_shell_app

    prev_manifests = list(shell_kernel.list_manifests())
    try:
        app = create_shell_app(enabled_modules=["fediverse"], run_startup=False)
        client = app.test_client()
        tr = client.post("/api/social/translate", json={"text": "bonjour"})
        assert tr.status_code == 503
        assert tr.get_json() == {"available": False}

        sc = client.post("/api/social/feed/semantic-score", json={"items": [], "boostConcepts": ["art"]})
        assert sc.status_code == 200
        assert sc.get_json()["available"] is False
    finally:
        shell_kernel.reset_for_tests()
        for m in prev_manifests:
            shell_kernel.register_manifest(m)


def test_discover_all_backend_modules_orders_dependencies() -> None:
    kernel = ShellKernel()
    manifests = kernel.discover(PACKAGES_DIR)
    ids = [m.id for m in manifests]
    assert set(ids) == {"browser", "fediverse", "messages", "oasis", "sanctuary", "sebile"}
    assert ids.index("sebile") < ids.index("sanctuary")
    payload = kernel.list_modules_payload()
    assert len(payload["modules"]) == 6
    assert "identity.anchor" in payload["capabilities"]
    assert "oasis.default_catalog" in payload["capabilities"]
    assert "sebile.artifacts.promote" in payload["capabilities"]
    assert "vault.sync_api_keys" in payload["capabilities"]


def test_discover_missing_required_dependency_fails_loud() -> None:
    kernel = ShellKernel()
    with pytest.raises(RuntimeError, match="requires missing module 'sebile'"):
        kernel.discover(PACKAGES_DIR, enabled_ids=["sanctuary"])


def test_partial_module_flask_boot_oasis_only() -> None:
    from shell.app import create_shell_app

    prev_manifests = list(shell_kernel.list_manifests())
    try:
        app = create_shell_app(enabled_modules=["oasis"], run_startup=False)
        client = app.test_client()
        res = client.get("/api/shell/modules")
        assert res.status_code == 200
        body = res.get_json()
        assert [m["id"] for m in body["modules"]] == ["oasis"]
        assert "oasis" in app.blueprints
        assert "chat" not in app.blueprints
        assert "social_bridge" not in app.blueprints
    finally:
        shell_kernel.reset_for_tests()
        for m in prev_manifests:
            shell_kernel.register_manifest(m)
