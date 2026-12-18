"""Verify unconditionally available, encrypted storage for shared Sanctuary social accounts."""

import os
from pathlib import Path
import shutil
import sys
import tempfile

from flask import Flask

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGES_DIR = REPO_ROOT / "packages"
SANCTUARY_DIR = PACKAGES_DIR / "sanctuary"
if str(SANCTUARY_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / 'packages'))

from fediverse.routes.social_accounts import social_accounts_bp
from shell.vault import social_vault


def run_tests():
    original_data_dir = social_vault.DATA_DIR
    old_user = os.environ.get("AUTH_USER")
    old_pass = os.environ.get("AUTH_PASS")
    temp_dir = Path(tempfile.mkdtemp(prefix="social_vault_test_"))
    try:
        social_vault.DATA_DIR = temp_dir
        os.environ["AUTH_USER"] = "vault-user"
        os.environ["AUTH_PASS"] = "vault-password"
        app = Flask(__name__)
        app.register_blueprint(social_accounts_bp)
        client = app.test_client()

        assert client.get("/api/social/accounts").status_code == 200

        account_id = "fediverse:u_alice_1"
        secret_token = "access_token_not_plaintext"
        record = {
            "meta": {"id": account_id, "platform": "fediverse", "handle": "alice_secret@mastodon.test"},
            "secrets": {"accessToken": secret_token},
        }
        saved = client.put(
            f"/api/social/accounts/{account_id}",
            json=record,
        )
        assert saved.status_code == 200, saved.get_data(as_text=True)
        assert saved.get_json()["meta"]["id"] == account_id

        raw_db = (temp_dir / "accounts.sqlite3").read_bytes()
        assert secret_token.encode("utf-8") not in raw_db
        assert b"alice_secret@mastodon.test" not in raw_db
        key_file = (temp_dir / "social_vault.key").read_bytes()
        assert key_file.startswith(b"DPAPI1:" if os.name == "nt" else b"RAW1:")
        loaded = client.get("/api/social/accounts")
        assert loaded.status_code == 200
        assert loaded.get_json()["accounts"][0]["secrets"]["accessToken"] == secret_token

        os.environ.pop("AUTH_USER", None)
        os.environ.pop("AUTH_PASS", None)
        assert client.get("/api/social/accounts").status_code == 200
        assert client.delete(f"/api/social/accounts/{account_id}").status_code == 204
        assert client.get("/api/social/accounts").get_json()["accounts"] == []

        mx_id = "matrix:8a9b0c1d2e3f4a5b6c7d"
        mx_secret = "mdat_secret_matrix_oidc_token"
        mx_saved = client.put(
            f"/api/social/accounts/{mx_id}",
            json={
                "meta": {
                    "id": mx_id,
                    "platform": "matrix",
                    "instanceUrl": "https://matrix.inference.coop",
                    "handle": "@grendel116:inference.coop",
                    "acct": "@grendel116:inference.coop",
                },
                "secrets": {"accessToken": mx_secret, "refreshToken": "mref_123"},
            },
        )
        assert mx_saved.status_code == 200, mx_saved.get_data(as_text=True)
        raw_db_mx = (temp_dir / "accounts.sqlite3").read_bytes()
        assert mx_secret.encode("utf-8") not in raw_db_mx
        assert b"grendel116" not in raw_db_mx
        loaded_mx = client.get("/api/social/accounts").get_json()["accounts"]
        assert len(loaded_mx) == 1
        assert loaded_mx[0]["meta"]["platform"] == "matrix"
        assert loaded_mx[0]["secrets"]["accessToken"] == mx_secret

        # Stale client PUT must NEVER overwrite a newer server-rotated Matrix refresh token
        server_ts = int(loaded_mx[0]["meta"]["updatedAt"])
        rotated = social_vault.save_social_account(
            mx_id,
            {**loaded_mx[0]["meta"], "updatedAt": server_ts + 5000},
            {"accessToken": "mdat_rotated_new", "refreshToken": "mref_rotated_new", "clientId": "cid_1"},
        )
        assert rotated["secrets"]["refreshToken"] == "mref_rotated_new"
        stale_put = client.put(
            f"/api/social/accounts/{mx_id}",
            json={
                "meta": {**loaded_mx[0]["meta"], "updatedAt": server_ts + 100},
                "secrets": {"accessToken": mx_secret, "refreshToken": "mref_123"},
            },
        )
        assert stale_put.status_code == 200
        after_stale = client.get("/api/social/accounts").get_json()["accounts"][0]
        assert after_stale["secrets"]["accessToken"] == "mdat_rotated_new"
        assert after_stale["secrets"]["refreshToken"] == "mref_rotated_new"
        assert after_stale["secrets"]["clientId"] == "cid_1"

        assert client.delete(f"/api/social/accounts/{mx_id}").status_code == 204

        # Legacy Threads & Bluesky rows are auto-purged on list, and saving them fails closed
        cipher = social_vault._fernet()
        for legacy_id, legacy_platform in (("threads:legacy_user", "threads"), ("bluesky:did:plc:legacy", "bluesky")):
            with social_vault._connect() as conn:
                conn.execute(
                    "INSERT INTO social_accounts(account_id, platform, metadata_json, encrypted_secrets, updated_at) VALUES (?, ?, ?, ?, ?)",
                    (
                        legacy_id,
                        legacy_platform,
                        cipher.encrypt(f'{{"id":"{legacy_id}","platform":"{legacy_platform}","handle":"old"}}'.encode("utf-8")),
                        cipher.encrypt(b'{"accessToken":"tok"}'),
                        12345,
                    ),
                )
                conn.commit()
            assert social_vault.list_social_accounts() == []
            with social_vault._connect() as conn:
                row = conn.execute("SELECT 1 FROM social_accounts WHERE account_id = ?", (legacy_id,)).fetchone()
                assert row is None
            rejected = client.put(
                f"/api/social/accounts/{legacy_id}",
                json={"meta": {"id": legacy_id, "platform": legacy_platform, "handle": "old"}, "secrets": {"accessToken": "tok"}},
            )
            assert rejected.status_code == 400

        print("SERVER_SOCIAL_ACCOUNT_VAULT_VERIFIED")
    finally:
        social_vault.DATA_DIR = original_data_dir
        if old_user is None:
            os.environ.pop("AUTH_USER", None)
        else:
            os.environ["AUTH_USER"] = old_user
        if old_pass is None:
            os.environ.pop("AUTH_PASS", None)
        else:
            os.environ["AUTH_PASS"] = old_pass
        shutil.rmtree(temp_dir, ignore_errors=True)


if __name__ == "__main__":
    run_tests()
