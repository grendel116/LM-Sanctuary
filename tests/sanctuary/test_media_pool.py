"""Verify SHA-256 content-addressed media pool, visibility boundaries, and legacy upload compatibility."""

from __future__ import annotations

import hashlib
import io
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGES_DIR = REPO_ROOT / "packages"
if str(PACKAGES_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGES_DIR))

from shell.paths import ensure_packages_path

ensure_packages_path()

from flask import Flask
from sanctuary.routes.media import media_bp
from sanctuary.utils import media_pool, utils as sanctuary_utils
from shell.vault.social_vault import VaultLockedError


class MediaPoolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sanctuary_media_pool_"))
        self.orig_pool_root = media_pool.MEDIA_POOL_ROOT
        media_pool.MEDIA_POOL_ROOT = self.tmp / "media"
        self.old_auth = os.environ.get("SANCTUARY_REQUIRE_AUTH")
        os.environ["SANCTUARY_REQUIRE_AUTH"] = "0"

    def tearDown(self):
        media_pool.MEDIA_POOL_ROOT = self.orig_pool_root
        if self.old_auth is None:
            os.environ.pop("SANCTUARY_REQUIRE_AUTH", None)
        else:
            os.environ["SANCTUARY_REQUIRE_AUTH"] = self.old_auth
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_store_deduplication_and_scope_separation(self):
        payload = b"\x89PNG\r\n\x1a\nfake-png-bytes"
        expected_hash = hashlib.sha256(payload).hexdigest()

        first = media_pool.store_media_bytes(payload, ".png", scope="private")
        second = media_pool.store_media_bytes(payload, ".png", scope="private")
        self.assertEqual(first["hash"], expected_hash)
        self.assertEqual(first["file_path"], f"/images/media/{expected_hash}.png")
        self.assertEqual(first["uri"], f"sanctuary://media/{expected_hash}.png")
        self.assertEqual(first["local_path"], second["local_path"])
        self.assertTrue(Path(first["local_path"]).is_file())

        shared = media_pool.store_media_bytes(payload, ".png", scope="shared")
        self.assertNotEqual(shared["local_path"], first["local_path"])
        self.assertEqual(shared["scope"], "shared")

        resolved_path, resolved_scope = media_pool.resolve_media_pool_path(f"{expected_hash}.png")
        self.assertEqual(resolved_path, first["local_path"])
        self.assertEqual(resolved_scope, "private")
        self.assertEqual(media_pool.resolve_media_pool_path("../etc/passwd"), (None, None))
        self.assertEqual(
            sanctuary_utils._get_safe_local_path(f"/images/media/{expected_hash}.png"),
            first["local_path"],
        )

    def test_upload_and_serve_route_with_vault_lock_gate(self):
        app = Flask(__name__)
        app.register_blueprint(media_bp)
        client = app.test_client()

        raw = b"hello-sanctuary-media"
        with mock.patch.object(media_pool, "require_private_media_unlocked", return_value=None):
            up = client.post(
                "/upload_media",
                data={"file": (io.BytesIO(raw), "sample.png")},
                content_type="multipart/form-data",
            )
            self.assertEqual(up.status_code, 200)
            up_json = up.get_json()
            self.assertTrue(up_json["file_path"].startswith("/images/media/"))
            self.assertEqual(up_json["media_hash"], hashlib.sha256(raw).hexdigest())
            self.assertEqual(up_json["uri"], f"sanctuary://media/{up_json['media_hash']}.png")

            served = client.get(up_json["file_path"])
            self.assertEqual(served.status_code, 200)
            self.assertEqual(served.data, raw)

        with mock.patch.object(media_pool, "require_private_media_unlocked", side_effect=VaultLockedError("locked")):
            locked_resp = client.get(up_json["file_path"])
            self.assertEqual(locked_resp.status_code, 503)
            self.assertTrue(locked_resp.get_json()["locked"])


if __name__ == "__main__":
    unittest.main()
