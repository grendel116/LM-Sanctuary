"""Tests for Sovereign Vault-as-Identity Auth endpoints (/api/auth/*)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from shell.app import create_shell_app
from shell.vault import keepassxc_client, social_vault


@pytest.fixture()
def isolated_auth_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Spin up an isolated Shell + Messages Flask app with a fresh vault dir."""
    vault_dir = tmp_path / "vault"
    vault_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(social_vault, "DATA_DIR", vault_dir)
    social_vault.clear_cached_vault_key()

    bridge = keepassxc_client.InAppKeePassVault(
        data_dir=vault_dir,
        on_lock_callback=social_vault.clear_cached_vault_key,
    )
    monkeypatch.setattr(keepassxc_client, "_DEFAULT_BRIDGE", bridge)

    app = create_shell_app(enabled_modules=("messages",), run_startup=False)
    app.testing = True
    yield app, vault_dir, bridge
    bridge.close()
    social_vault.clear_cached_vault_key()


def test_vault_signup_signin_signout_and_keypair_sealing(isolated_auth_app):
    app, vault_dir, bridge = isolated_auth_app
    client = app.test_client()

    # 1. Uninitialized status
    status = client.get("/api/auth/status").get_json()
    assert status["initialized"] is False
    assert status["unlocked"] is False
    assert status["signedIn"] is False
    assert status["vaultIdHint"] == ""

    # Validation checks (no name or short password rejected without initializing vault)
    assert client.post("/api/auth/signup", json={"displayName": "", "password": "vault-password-123"}).status_code == 400
    assert client.post("/api/auth/signup", json={"displayName": "Davy", "password": "short"}).status_code == 400
    assert bridge.is_initialized() is False

    # 2. Create Sanctuary vault + Ed25519 sovereign identity (zero domains/servers required)
    res = client.post("/api/auth/signup", json={
        "displayName": "Davy Rhodes",
        "password": "vault-master-password-123",
    })
    assert res.status_code == 201
    body = res.get_json()
    assert body["signedIn"] is True
    assert body["initialized"] is True
    assert body["unlocked"] is True
    identity = body["identity"]
    assert identity["displayName"] == "Davy Rhodes"
    assert identity["vaultId"].startswith("sanctuary:")
    assert len(identity["publicKey"]) > 20
    # Private key must NEVER be exposed over HTTP
    assert "privateKey" not in identity

    # Sealed private key exists inside encrypted social_vault record
    stored = social_vault.get_identity_anchor()
    assert stored is not None
    assert stored["vaultId"] == identity["vaultId"]
    assert len(stored["privateKey"]) > 20

    # Non-secret auth_hint.json contains display metadata only
    hint_path = vault_dir / "auth_hint.json"
    hint_text = hint_path.read_text(encoding="utf-8")
    hint_json = json.loads(hint_text)
    assert hint_json["displayName"] == "Davy Rhodes"
    assert hint_json["vaultId"] == identity["vaultId"]
    assert "vault-master-password-123" not in hint_text
    assert stored["privateKey"] not in hint_text

    # Duplicate signup rejected
    assert client.post("/api/auth/signup", json={"displayName": "Other", "password": "another-password-123"}).status_code == 409

    # 3. Sign out locks .kdbx and fails closed on protected endpoints
    out = client.post("/api/auth/signout").get_json()
    assert out["signedIn"] is False
    assert out["unlocked"] is False
    assert out["displayNameHint"] == "Davy Rhodes"
    assert out["vaultIdHint"] == identity["vaultId"]
    assert out["identity"] is None
    assert client.get("/api/messages/identity").status_code == 503

    # 4. Wrong password rejected (401) and keeps vault locked
    assert client.post("/api/auth/signin", json={"password": "wrong-password-999"}).status_code == 401
    assert bridge.is_unlocked() is False

    # 5. Correct password unlocks .kdbx and restores the exact same Vault Identity
    signed_in = client.post("/api/auth/signin", json={"password": "vault-master-password-123"})
    assert signed_in.status_code == 200
    in_body = signed_in.get_json()
    assert in_body["signedIn"] is True
    assert in_body["identity"]["vaultId"] == identity["vaultId"]
    assert in_body["identity"]["publicKey"] == identity["publicKey"]
    assert "privateKey" not in in_body["identity"]

    # 6. Rename displayName via PATCH /api/auth/identity preserves keypair
    renamed = client.patch("/api/auth/identity", json={"displayName": "Davy R."})
    assert renamed.status_code == 200
    assert renamed.get_json()["identity"]["displayName"] == "Davy R."
    assert renamed.get_json()["identity"]["vaultId"] == identity["vaultId"]


def test_legacy_vault_automatically_upgrades_to_vault_identity_on_signin(isolated_auth_app):
    app, _vault_dir, bridge = isolated_auth_app
    client = app.test_client()

    # Create a legacy .kdbx vault with no identity_anchor yet
    assert client.post("/api/keepassxc/setup", json={"password": "legacy-password-123"}).status_code == 200
    assert client.post("/api/keepassxc/lock").status_code == 200
    assert bridge.is_unlocked() is False

    # Signing in with password automatically mints & seals a Vault Identity and signs straight in
    res = client.post("/api/auth/signin", json={"password": "legacy-password-123"})
    assert res.status_code == 200
    body = res.get_json()
    assert body["signedIn"] is True
    assert body["unlocked"] is True
    assert body["identity"]["vaultId"].startswith("sanctuary:")
    assert "privateKey" not in body["identity"]
