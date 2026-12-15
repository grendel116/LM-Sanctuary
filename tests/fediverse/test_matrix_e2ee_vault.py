"""Tests for encrypted Matrix E2EE vault persistence in accounts.sqlite3 and /api/social/matrix/e2ee routes."""

from __future__ import annotations

import base64
import hashlib
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

import pytest
from flask import Flask

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGES_DIR = REPO_ROOT / "packages"
if str(PACKAGES_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGES_DIR))

from fediverse.routes.social_accounts import social_accounts_bp
from shell.routes.keepassxc import keepassxc_bp
from shell.vault import keepassxc_client, social_vault


@pytest.fixture()
def vault_env():
    original_data_dir = social_vault.DATA_DIR
    original_bridge = keepassxc_client._DEFAULT_BRIDGE
    old_user = os.environ.get("AUTH_USER")
    old_pass = os.environ.get("AUTH_PASS")
    temp_dir = Path(tempfile.mkdtemp(prefix="matrix_e2ee_vault_test_"))

    bridge = keepassxc_client.InAppKeePassVault(
        data_dir=temp_dir,
        on_lock_callback=social_vault.clear_cached_vault_key,
        argon2_memory_kib=8192,
        argon2_iterations=1,
        argon2_lanes=1,
    )

    social_vault.DATA_DIR = temp_dir
    social_vault.clear_cached_vault_key()
    keepassxc_client._DEFAULT_BRIDGE = bridge

    app = Flask(__name__)
    app.register_blueprint(social_accounts_bp)
    app.register_blueprint(keepassxc_bp)
    client = app.test_client()

    try:
        yield {
            "temp_dir": temp_dir,
            "bridge": bridge,
            "app": app,
            "client": client,
        }
    finally:
        social_vault.DATA_DIR = original_data_dir
        social_vault.clear_cached_vault_key()
        keepassxc_client._DEFAULT_BRIDGE = original_bridge
        if old_user is None:
            os.environ.pop("AUTH_USER", None)
        else:
            os.environ["AUTH_USER"] = old_user
        if old_pass is None:
            os.environ.pop("AUTH_PASS", None)
        else:
            os.environ["AUTH_PASS"] = old_pass
        shutil.rmtree(temp_dir, ignore_errors=True)


def test_matrix_e2ee_sqlite_encryption_and_account_delete_cascade(vault_env):
    temp_dir: Path = vault_env["temp_dir"]
    client = vault_env["client"]

    account_id = "matrix:11223344556677889900"
    secret_ed_d = "SUPER_SECRET_ED25519_PRIVATE_KEY_MATERIAL"
    secret_ratchet = "MEGOLM_RATCHET_SECRET_BYTES_DO_NOT_LEAK"
    state_payload = {
        "version": 1,
        "accountId": account_id,
        "userId": "@alice:inference.coop",
        "deviceId": "SANCTUARY01",
        "deviceKeys": {
            "ed25519Public": "edPubBase64",
            "ed25519PrivateJwk": {"kty": "OKP", "crv": "Ed25519", "d": secret_ed_d, "x": "edPubBase64"},
        },
        "outboundMegolmSessions": {
            "!room:inference.coop": {"ratchetBase64": secret_ratchet, "messageIndex": 3},
        },
    }

    # Initial GET returns None
    res_empty = client.get(f"/api/social/matrix/e2ee?account_id={account_id}")
    assert res_empty.status_code == 200
    assert res_empty.get_json() == {"state": None}

    # Save via PUT /api/social/matrix/e2ee
    res_put = client.put(
        "/api/social/matrix/e2ee",
        json={"account_id": account_id, "state": state_payload},
    )
    assert res_put.status_code == 200
    assert res_put.get_json() == {"ok": True}

    # Verify schema and ciphertext at rest in accounts.sqlite3
    db_path = temp_dir / "accounts.sqlite3"
    assert db_path.is_file()
    raw_db = db_path.read_bytes()
    assert secret_ed_d.encode("utf-8") not in raw_db
    assert secret_ratchet.encode("utf-8") not in raw_db
    assert b"@alice:inference.coop" not in raw_db

    with sqlite3.connect(db_path) as conn:
        cols = {
            row[1]: row[2]
            for row in conn.execute("PRAGMA table_info(matrix_e2ee_state)").fetchall()
        }
        assert cols == {
            "account_id": "TEXT",
            "encrypted_blob": "BLOB",
            "updated_at": "INTEGER",
        }

    # Read back via GET and direct Python API
    res_get = client.get(f"/api/social/matrix/e2ee?account_id={account_id}")
    assert res_get.status_code == 200
    assert res_get.get_json() == {"state": state_payload}
    assert social_vault.get_matrix_e2ee_state(account_id) == state_payload

    # Create matching social account and verify delete_social_account cascades to matrix_e2ee_state
    acc_put = client.put(
        f"/api/social/accounts/{account_id}",
        json={
            "meta": {
                "id": account_id,
                "platform": "matrix",
                "handle": "@alice:inference.coop",
                "instanceUrl": "https://matrix.inference.coop",
            },
            "secrets": {"accessToken": "mdat_token_xyz"},
        },
    )
    assert acc_put.status_code == 200
    acc_del = client.delete(f"/api/social/accounts/{account_id}")
    assert acc_del.status_code == 204
    assert social_vault.get_matrix_e2ee_state(account_id) is None


def test_keepassxc_lock_fails_closed_503_with_zero_kdbx_writes(vault_env):
    temp_dir: Path = vault_env["temp_dir"]
    client = vault_env["client"]

    setup_res = client.post("/api/keepassxc/setup", json={"password": "correct-horse-battery-staple"})
    assert setup_res.status_code == 200

    kdbx_path = temp_dir / "sanctuary.kdbx"
    assert kdbx_path.is_file()
    kdbx_bytes_before = kdbx_path.read_bytes()
    kdbx_hash_before = hashlib.sha256(kdbx_bytes_before).hexdigest()
    kdbx_stat_before = kdbx_path.stat()

    account_id = "matrix:kdbx_zero_write_account"
    e2ee_state = {
        "version": 1,
        "userId": "@bob:matrix.org",
        "deviceId": "BOBDEV99",
        "oneTimeKeys": {"AAAAAQ": {"key": "otk_pub_1", "private": "otk_priv_1"}},
    }

    assert client.put(
        "/api/social/matrix/e2ee",
        json={"account_id": account_id, "state": e2ee_state},
    ).status_code == 200

    loaded = client.get(f"/api/social/matrix/e2ee?account_id={account_id}")
    assert loaded.status_code == 200
    assert loaded.get_json() == {"state": e2ee_state}

    # Update state multiple times (simulating Megolm ratchet advances) and confirm zero .kdbx file writes
    for idx in range(1, 5):
        e2ee_state["ratchetIdx"] = idx
        assert client.put(
            "/api/social/matrix/e2ee",
            json={"account_id": account_id, "state": e2ee_state},
        ).status_code == 200

    kdbx_stat_after = kdbx_path.stat()
    kdbx_hash_after = hashlib.sha256(kdbx_path.read_bytes()).hexdigest()
    assert kdbx_hash_after == kdbx_hash_before
    assert kdbx_stat_after.st_mtime_ns == kdbx_stat_before.st_mtime_ns

    # Lock vault -> Python API raises VaultLockedError, HTTP endpoints return 503
    lock_res = client.post("/api/keepassxc/lock")
    assert lock_res.status_code == 200

    with pytest.raises(social_vault.VaultLockedError):
        social_vault.get_matrix_e2ee_state(account_id)
    with pytest.raises(social_vault.VaultLockedError):
        social_vault.get_matrix_e2ee_state("matrix:nonexistent_while_locked")
    with pytest.raises(social_vault.VaultLockedError):
        social_vault.save_matrix_e2ee_state(account_id, {"x": 1})
    with pytest.raises(social_vault.VaultLockedError):
        social_vault.delete_matrix_e2ee_state(account_id)

    res_locked_get = client.get(f"/api/social/matrix/e2ee?account_id={account_id}")
    assert res_locked_get.status_code == 503
    assert res_locked_get.get_json()["locked"] is True

    res_locked_put = client.put(
        "/api/social/matrix/e2ee",
        json={"account_id": account_id, "state": {"x": 2}},
    )
    assert res_locked_put.status_code == 503
    assert res_locked_put.get_json()["locked"] is True

    res_locked_del = client.delete(f"/api/social/matrix/e2ee?account_id={account_id}")
    assert res_locked_del.status_code == 503
    assert res_locked_del.get_json()["locked"] is True

    # Unlock vault -> state decrypts cleanly, DELETE removes it cleanly with zero .kdbx writes
    unlock_res = client.post("/api/keepassxc/unlock", json={"password": "correct-horse-battery-staple"})
    assert unlock_res.status_code == 200

    unlocked_get = client.get(f"/api/social/matrix/e2ee?account_id={account_id}")
    assert unlocked_get.status_code == 200
    assert unlocked_get.get_json()["state"]["ratchetIdx"] == 4

    del_res = client.delete(f"/api/social/matrix/e2ee?account_id={account_id}")
    assert del_res.status_code == 200
    assert del_res.get_json() == {"ok": True, "deleted": True}
    assert client.get(f"/api/social/matrix/e2ee?account_id={account_id}").get_json() == {"state": None}
    assert hashlib.sha256(kdbx_path.read_bytes()).hexdigest() == kdbx_hash_before


def test_trusted_vault_origin_auth_and_validation_guards(vault_env):
    client = vault_env["client"]
    account_id = "matrix:guard_test"

    # Cross-origin and cross-site requests blocked with 403
    assert client.get(
        f"/api/social/matrix/e2ee?account_id={account_id}",
        headers={"Origin": "https://evil.example"},
    ).status_code == 403
    assert client.put(
        "/api/social/matrix/e2ee",
        json={"account_id": account_id, "state": {}},
        headers={"Sec-Fetch-Site": "cross-site"},
    ).status_code == 403

    # Remote IP requires Basic Auth when AUTH_USER and AUTH_PASS are configured
    os.environ["AUTH_USER"] = "sanctuary_admin"
    os.environ["AUTH_PASS"] = "sanctuary_secret"
    unauth_remote = client.get(
        f"/api/social/matrix/e2ee?account_id={account_id}",
        environ_base={"REMOTE_ADDR": "100.88.12.34"},
    )
    assert unauth_remote.status_code == 401

    basic = base64.b64encode(b"sanctuary_admin:sanctuary_secret").decode("ascii")
    auth_remote = client.put(
        "/api/social/matrix/e2ee",
        json={"account_id": account_id, "state": {"ok": 1}},
        headers={"Authorization": f"Basic {basic}"},
        environ_base={"REMOTE_ADDR": "100.88.12.34"},
    )
    assert auth_remote.status_code == 200

    # Validation errors return 400
    assert client.get("/api/social/matrix/e2ee").status_code == 400
    assert client.put("/api/social/matrix/e2ee", json={"account_id": "", "state": {}}).status_code == 400
    assert client.put("/api/social/matrix/e2ee", json={"account_id": account_id, "state": []}).status_code == 400
    assert client.delete("/api/social/matrix/e2ee").status_code == 400


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
