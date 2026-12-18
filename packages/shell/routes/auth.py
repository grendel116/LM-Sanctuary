# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sovereign Vault-as-Identity Auth endpoints (/api/auth/*).

The encrypted .kdbx 4.0 vault IS the user's portable sovereign identity:
- Creating a Sanctuary requires only a Display Name + Password (zero domains, DNS, or servers).
- Inside the unlocked vault, Sanctuary seals an Ed25519 cryptographic identity keypair + short Vault ID.
- Signing in with your password unlocks .kdbx and opens all connected open protocols (Email, ActivityPub, Matrix).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from flask import Blueprint, jsonify, request

from shell.paths import VAULT_AUTH_HINT_PATH
from shell.routes.keepassxc import (
    get_vault_status_payload,
    initialize_vault_with_password,
    lock_vault_session,
    unlock_vault_with_password,
)
from shell.vault import social_vault
from shell.vault.keepassxc_client import (
    KeePassXCAuthError,
    KeePassXCLockedError,
    KeePassXCMigrationPasswordError,
    KeePassXCUnavailableError,
    get_keepassxc_bridge,
)

auth_bp = Blueprint("auth", __name__, url_prefix="/api/auth")


def _auth_hint_path() -> Path:
    return social_vault.DATA_DIR / VAULT_AUTH_HINT_PATH.name


def read_auth_hint() -> dict[str, str]:
    """Read ONLY the non-secret sign-in display hint (displayName, vaultId, optional email)."""
    path = _auth_hint_path()
    if not path.is_file():
        return {"displayName": "", "vaultId": "", "email": ""}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {"displayName": "", "vaultId": "", "email": ""}
        return {
            "displayName": str(raw.get("displayName") or "").strip()[:120],
            "vaultId": str(raw.get("vaultId") or "").strip()[:64],
            "email": str(raw.get("email") or "").strip().lower(),
        }
    except Exception:
        return {"displayName": "", "vaultId": "", "email": ""}


def write_auth_hint(*, display_name: str = "", vault_id: str = "", email: str = "") -> dict[str, str]:
    """Persist ONLY non-secret UI display metadata (never passwords, tokens, or private keys)."""
    existing = read_auth_hint()
    clean_display = str(display_name if display_name != "" else existing.get("displayName", "")).strip()[:120]
    clean_vault_id = str(vault_id if vault_id != "" else existing.get("vaultId", "")).strip()[:64]
    clean_email = str(email if email != "" else existing.get("email", "")).strip().lower()
    path = _auth_hint_path()

    if not clean_display and not clean_vault_id and not clean_email:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        return {"displayName": "", "vaultId": "", "email": ""}

    payload = {
        "displayName": clean_display,
        "vaultId": clean_vault_id,
        "email": clean_email,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    tmp.replace(path)
    return payload


def _generate_vault_keypair() -> dict[str, str]:
    priv = Ed25519PrivateKey.generate()
    priv_raw = priv.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    pub_raw = priv.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    digest = hashlib.sha256(pub_raw).hexdigest()[:16]
    vault_id = f"sanctuary:{digest[:4]}-{digest[4:8]}-{digest[8:12]}-{digest[12:16]}"
    return {
        "vaultId": vault_id,
        "publicKey": base64.b64encode(pub_raw).decode("ascii"),
        "privateKey": base64.b64encode(priv_raw).decode("ascii"),
    }


def _public_identity_view(stored: dict[str, Any]) -> dict[str, Any]:
    """Return ONLY safe public identity fields (never expose privateKey over HTTP)."""
    vault_id = str(stored.get("vaultId") or "").strip()
    email = str(stored.get("email") or "").strip().lower()
    display_name = str(stored.get("displayName") or "").strip() or (
        email.split("@", 1)[0] if "@" in email else "Sanctuary"
    )
    return {
        "anchored": bool(vault_id or email),
        "vaultId": vault_id,
        "publicKey": str(stored.get("publicKey") or ""),
        "displayName": display_name,
        "email": email,
        "emailAccountId": str(stored.get("emailAccountId") or ""),
        "provider": str(stored.get("provider") or "vault"),
        "createdAt": int(stored.get("createdAt") or 0),
        "updatedAt": int(stored.get("updatedAt") or 0),
    }


def ensure_vault_identity(*, display_name: str = "") -> dict[str, Any]:
    """Ensure the unlocked vault has a sealed Ed25519 identity record; return public view."""
    stored = social_vault.get_identity_anchor() or {}
    clean_display = str(display_name or "").strip()[:120]
    changed = False

    if not stored.get("vaultId") or not stored.get("publicKey") or not stored.get("privateKey"):
        kp = _generate_vault_keypair()
        stored = {
            **stored,
            "vaultId": kp["vaultId"],
            "publicKey": kp["publicKey"],
            "privateKey": kp["privateKey"],
            "provider": stored.get("provider") or "vault",
            "createdAt": int(stored.get("createdAt") or int(time.time() * 1000)),
        }
        changed = True

    if clean_display and stored.get("displayName") != clean_display:
        stored["displayName"] = clean_display
        changed = True
    elif not stored.get("displayName"):
        # Derive a friendly default name from any existing connected account if upgrading a legacy vault
        fallback_name = ""
        try:
            for rec in social_vault.list_social_accounts():
                meta = rec.get("meta") if isinstance(rec, dict) else None
                if isinstance(meta, dict):
                    cand = str(meta.get("displayName") or meta.get("handle") or "").strip()
                    if cand:
                        fallback_name = cand[:120]
                        break
        except Exception:
            pass
        stored["displayName"] = fallback_name or "Sanctuary"
        changed = True

    if changed:
        social_vault.save_identity_anchor(stored)

    pub = _public_identity_view(stored)
    write_auth_hint(
        display_name=pub["displayName"],
        vault_id=pub["vaultId"],
        email=pub["email"],
    )
    return pub


def _read_public_identity_if_unlocked() -> dict[str, Any] | None:
    if not get_keepassxc_bridge().is_unlocked():
        return None
    try:
        stored = social_vault.get_identity_anchor()
        if not stored or not stored.get("vaultId"):
            return ensure_vault_identity()
        return _public_identity_view(stored)
    except social_vault.VaultLockedError:
        return None


def _auth_status_payload() -> dict[str, Any]:
    vault = get_vault_status_payload()
    initialized = bool(vault.get("initialized"))
    unlocked = bool(vault.get("database_unlocked"))
    hint = read_auth_hint()
    identity = _read_public_identity_if_unlocked() if unlocked else None

    if identity:
        if (
            identity.get("displayName") != hint.get("displayName")
            or identity.get("vaultId") != hint.get("vaultId")
            or identity.get("email") != hint.get("email")
        ):
            hint = write_auth_hint(
                display_name=identity.get("displayName", ""),
                vault_id=identity.get("vaultId", ""),
                email=identity.get("email", ""),
            )

    return {
        "initialized": initialized,
        "unlocked": unlocked,
        "signedIn": bool(initialized and unlocked),
        "vaultIdHint": hint.get("vaultId", ""),
        "displayNameHint": hint.get("displayName", ""),
        "emailHint": hint.get("email", ""),
        "vaultMode": vault.get("vault_mode", "local"),
        "staleEncryptedFiles": vault.get("stale_encrypted_files") or [],
        "identity": identity if unlocked else None,
        "vault": vault,
    }


@auth_bp.before_request
def _guard_auth():
    if request.method == "OPTIONS":
        return None
    ok, status, msg = social_vault.verify_trusted_vault_request(request)
    if not ok:
        return jsonify({"error": msg}), status
    if (
        request.path != "/api/auth/status"
        and not social_vault.is_loopback_addr(request.remote_addr)
        and os.getenv("SANCTUARY_ALLOW_REMOTE_KEEPASSXC", "").strip() != "1"
    ):
        return jsonify({
            "error": "Sign-in and vault access are restricted to localhost."
        }), 403
    return None


@auth_bp.errorhandler(KeePassXCAuthError)
def _handle_auth_err(_exc):
    return jsonify({"error": "Invalid password.", "auth_failed": True}), 401


@auth_bp.errorhandler(KeePassXCLockedError)
@auth_bp.errorhandler(social_vault.VaultLockedError)
def _handle_locked_err(exc):
    return jsonify({"error": str(exc), "locked": True}), 503


@auth_bp.errorhandler(KeePassXCMigrationPasswordError)
def _handle_migration_err(exc):
    return jsonify({"error": str(exc), "needs_previous_password": True}), 409


@auth_bp.errorhandler(KeePassXCUnavailableError)
def _handle_unavailable_err(exc):
    return jsonify({"error": str(exc), "unavailable": True}), 503


@auth_bp.route("/status", methods=["GET"])
def auth_status():
    return jsonify(_auth_status_payload())


@auth_bp.route("/signin", methods=["POST"])
def auth_signin():
    """Unlock the .kdbx vault with your password to sign into your Sovereign Identity."""
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body required."}), 400

    password = str(data.get("password") or "")
    prev_pw = str(data.get("previousPassword") or "")

    if not password:
        return jsonify({"error": "Password is required."}), 400

    bridge = get_keepassxc_bridge()
    if not bridge.is_initialized():
        return jsonify({"error": "No Sanctuary vault exists yet. Create your Sanctuary first.", "initialized": False}), 409

    unlock_vault_with_password(password, previous_password=prev_pw)
    ensure_vault_identity()
    return jsonify(_auth_status_payload())


@auth_bp.route("/signup", methods=["POST"])
def auth_signup():
    """Create a local sovereign .kdbx vault + Ed25519 identity with Display Name + Password."""
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body required."}), 400

    bridge = get_keepassxc_bridge()
    if bridge.is_initialized():
        return jsonify({"error": "A Sanctuary vault already exists. Please sign in instead.", "initialized": True}), 409

    display_name = str(data.get("displayName") or data.get("name") or "").strip()[:120]
    password = str(data.get("password") or "")
    if not display_name:
        return jsonify({"error": "Display name is required."}), 400
    if len(password) < 8:
        return jsonify({"error": "Password must be at least 8 characters."}), 400

    initialize_vault_with_password(password)
    ensure_vault_identity(display_name=display_name)
    return jsonify(_auth_status_payload()), 201


@auth_bp.route("/identity", methods=["PATCH"])
def update_vault_identity():
    """Update the sovereign vault identity's display name (requires unlocked vault)."""
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body required."}), 400
    if not get_keepassxc_bridge().is_unlocked():
        raise KeePassXCLockedError("Sign in to unlock your vault first.")
    display_name = str(data.get("displayName") or "").strip()[:120]
    if not display_name:
        return jsonify({"error": "Display name is required."}), 400
    ensure_vault_identity(display_name=display_name)
    return jsonify(_auth_status_payload())


@auth_bp.route("/signout", methods=["POST"])
def auth_signout():
    """Sign out and lock the .kdbx vault immediately."""
    lock_vault_session()
    return jsonify(_auth_status_payload())
