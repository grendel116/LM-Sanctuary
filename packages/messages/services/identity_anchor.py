"""Unified Identity Mapping service anchored on the user's self-hosted email address.

Maps the primary self-hosted email address in Sanctuary's encrypted vault to the user's
connected federated accounts (ActivityPub/Fediverse and Matrix) so every module can
resolve a single sovereign identity anchor without exposing secrets.
"""

from __future__ import annotations

import time
from typing import Any

from messages.services.mail_client import (
    validate_mail_host,
    validate_mail_port,
    verify_email_account,
)
from messages.services.stalwart_admin import (
    provision_stalwart_mailbox,
    validate_email_address,
    validate_mail_domain,
)
from shell.modules import shell_kernel
from shell.vault import social_vault


def _summarize_linked_accounts(accounts: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    fediverse: list[dict[str, Any]] = []
    matrix: list[dict[str, Any]] = []
    email_accounts: list[dict[str, Any]] = []

    for rec in accounts:
        meta = rec.get("meta") if isinstance(rec, dict) else None
        if not isinstance(meta, dict):
            continue
        platform = str(meta.get("platform") or "").strip().lower()
        summary = {
            "id": str(meta.get("id") or ""),
            "platform": platform,
            "handle": str(meta.get("acct") or meta.get("handle") or meta.get("email") or ""),
            "displayName": str(meta.get("displayName") or meta.get("handle") or ""),
            "instanceUrl": str(meta.get("instanceUrl") or meta.get("imapHost") or ""),
            "avatar": str(meta.get("avatar") or ""),
        }
        if platform in ("fediverse", "mastodon"):
            fediverse.append(summary)
        elif platform == "matrix":
            matrix.append(summary)
        elif platform == "email":
            email_accounts.append(summary)

    return {
        "fediverse": fediverse,
        "matrix": matrix,
        "email": email_accounts,
    }


def resolve_identity_anchor() -> dict[str, Any]:
    """Return the active Unified Identity Anchor reconciled with connected vault accounts."""
    stored = social_vault.get_identity_anchor()
    accounts = social_vault.list_social_accounts()
    grouped = _summarize_linked_accounts(accounts)

    email = str((stored or {}).get("email") or "").strip().lower()
    email_account_id = str((stored or {}).get("emailAccountId") or "").strip()
    display_name = str((stored or {}).get("displayName") or "").strip()
    provider = str((stored or {}).get("provider") or "").strip().lower()

    # If an email account exists in vault and no explicit anchor was saved yet, promote it automatically.
    if not email and grouped["email"]:
        primary_mail = grouped["email"][0]
        email = str(primary_mail.get("handle") or "").strip().lower()
        email_account_id = str(primary_mail.get("id") or "")
        display_name = display_name or str(primary_mail.get("displayName") or email)
        provider = provider or "imap"

    # If the anchored email account was removed from the vault, clear stale emailAccountId link.
    if email_account_id and not any(a["id"] == email_account_id for a in grouped["email"]):
        if grouped["email"]:
            email_account_id = grouped["email"][0]["id"]
            email = grouped["email"][0]["handle"]
        else:
            email_account_id = ""

    return {
        "anchored": bool(email or (stored or {}).get("vaultId")),
        "vaultId": str((stored or {}).get("vaultId") or ""),
        "publicKey": str((stored or {}).get("publicKey") or ""),
        "email": email,
        "emailAccountId": email_account_id,
        "displayName": display_name or (email.split("@", 1)[0] if "@" in email else ""),
        "provider": provider or ("stalwart" if email else ("vault" if (stored or {}).get("vaultId") else "")),
        "linkedAccounts": {
            "fediverse": grouped["fediverse"],
            "matrix": grouped["matrix"],
        },
        "updatedAt": int((stored or {}).get("updatedAt") or 0),
    }


def set_identity_anchor(
    *,
    email: str,
    email_account_id: str = "",
    display_name: str = "",
    provider: str = "stalwart",
) -> dict[str, Any]:
    """Persist the primary self-hosted email identity anchor encrypted in social_vault."""
    clean_email = validate_email_address(email)
    clean_display = str(display_name or "").strip()[:120] or clean_email.split("@", 1)[0]
    clean_provider = str(provider or "stalwart").strip().lower()
    if clean_provider not in {"stalwart", "imap"}:
        clean_provider = "imap"

    accounts = social_vault.list_social_accounts()
    grouped = _summarize_linked_accounts(accounts)
    resolved_account_id = str(email_account_id or "").strip()
    if not resolved_account_id:
        for item in grouped["email"]:
            if item["handle"].lower() == clean_email:
                resolved_account_id = item["id"]
                break

    existing = social_vault.get_identity_anchor() or {}
    payload = {
        **existing,
        "email": clean_email,
        "emailAccountId": resolved_account_id or f"email:{clean_email}",
        "displayName": clean_display or str(existing.get("displayName") or ""),
        "provider": clean_provider,
        "linkedAccountIds": {
            "fediverse": [a["id"] for a in grouped["fediverse"] if a.get("id")],
            "matrix": [a["id"] for a in grouped["matrix"] if a.get("id")],
        },
    }
    social_vault.save_identity_anchor(payload)
    resolved = resolve_identity_anchor()
    try:
        shell_kernel.call_capability(
            "shell.update_auth_hint",
            email=resolved.get("email", ""),
            display_name=resolved.get("displayName", ""),
            vault_id=resolved.get("vaultId", ""),
        )
    except Exception:
        pass
    return resolved


def prepare_primary_email_onboarding(data: dict[str, Any], *, mode: str = "imap") -> dict[str, Any]:
    """Validate and verify IMAP/SMTP or provision Stalwart BEFORE initializing the .kdbx vault."""
    clean_mode = str(mode or "").strip().lower()
    if clean_mode not in {"imap", "stalwart"}:
        raise ValueError("Signup mode must be 'imap' (existing email) or 'stalwart' (create self-hosted email).")

    if clean_mode == "stalwart":
        domain = validate_mail_domain(data.get("domain"))
        imap_host = validate_mail_host(data.get("imapHost") or f"mail.{domain}")
        smtp_host = validate_mail_host(data.get("smtpHost") or imap_host)
        imap_port = validate_mail_port(data.get("imapPort"), 993)
        smtp_port = validate_mail_port(data.get("smtpPort"), 465)

        # Always generate an independent high-entropy mailbox secret (never reuse the vault master password).
        provisioned = provision_stalwart_mailbox(
            admin_url=str(data.get("adminUrl") or ""),
            admin_user=str(data.get("adminUser") or "admin"),
            admin_secret=str(data.get("adminSecret") or ""),
            username=str(data.get("username") or ""),
            domain=domain,
            display_name=str(data.get("displayName") or ""),
            password=str(data.get("mailboxPassword") or ""),
        )
        email_addr = provisioned["email"]
        account_id = f"email:{email_addr}"
        meta = {
            "id": account_id,
            "platform": "email",
            "provider": "stalwart",
            "email": email_addr,
            "handle": email_addr,
            "acct": email_addr,
            "username": email_addr,
            "displayName": provisioned["displayName"],
            "imapHost": imap_host,
            "imapPort": imap_port,
            "imapSecurity": str(data.get("imapSecurity") or ("ssl" if imap_port == 993 else "starttls")).lower(),
            "smtpHost": smtp_host,
            "smtpPort": smtp_port,
            "smtpSecurity": str(data.get("smtpSecurity") or ("ssl" if smtp_port == 465 else "starttls")).lower(),
            "updatedAt": int(time.time() * 1000),
        }
        return {
            "mode": "stalwart",
            "accountId": account_id,
            "email": email_addr,
            "displayName": provisioned["displayName"],
            "provider": "stalwart",
            "meta": meta,
            "secrets": {"password": provisioned["password"]},
        }

    # mode == "imap": verify existing email mailbox credentials strictly (no fallbacks).
    email_addr = validate_email_address(data.get("email"))
    domain = email_addr.split("@", 1)[1]
    mailbox_pw = str(data.get("mailboxPassword") or data.get("password") or "").strip()
    if not mailbox_pw:
        raise ValueError("Email password is required.")

    imap_host = validate_mail_host(data.get("imapHost") or f"mail.{domain}")
    smtp_host = validate_mail_host(data.get("smtpHost") or imap_host)
    imap_port = validate_mail_port(data.get("imapPort"), 993)
    smtp_port = validate_mail_port(data.get("smtpPort"), 465)
    username = str(data.get("username") or email_addr).strip()
    display_name = str(data.get("displayName") or email_addr.split("@", 1)[0]).strip()[:120]
    provider = str(data.get("provider") or "imap").strip().lower()
    if provider not in {"stalwart", "imap"}:
        provider = "imap"

    account_id = f"email:{email_addr}"
    meta = {
        "id": account_id,
        "platform": "email",
        "provider": provider,
        "email": email_addr,
        "handle": email_addr,
        "acct": email_addr,
        "username": username,
        "displayName": display_name,
        "imapHost": imap_host,
        "imapPort": imap_port,
        "imapSecurity": str(data.get("imapSecurity") or ("ssl" if imap_port == 993 else "starttls")).lower(),
        "smtpHost": smtp_host,
        "smtpPort": smtp_port,
        "smtpSecurity": str(data.get("smtpSecurity") or ("ssl" if smtp_port == 465 else "starttls")).lower(),
        "updatedAt": int(time.time() * 1000),
    }
    secrets = {"password": mailbox_pw}
    verify_email_account(meta, secrets)
    return {
        "mode": "imap",
        "accountId": account_id,
        "email": email_addr,
        "displayName": display_name,
        "provider": provider,
        "meta": meta,
        "secrets": secrets,
    }


def commit_primary_email_onboarding(prepared: dict[str, Any]) -> dict[str, Any]:
    """Persist prepared email credentials in the unlocked encrypted vault and anchor Primary Home."""
    account_id = str(prepared["accountId"])
    meta = dict(prepared["meta"])
    secrets = dict(prepared["secrets"])
    social_vault.save_social_account(account_id, meta, secrets)
    identity = set_identity_anchor(
        email=str(prepared["email"]),
        email_account_id=account_id,
        display_name=str(prepared.get("displayName") or ""),
        provider=str(prepared.get("provider") or "imap"),
    )
    return {
        "account": meta,
        "identity": identity,
    }
