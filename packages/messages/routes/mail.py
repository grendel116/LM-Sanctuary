"""Flask Blueprint exposing /api/messages/* endpoints for Self-Hosted Email, Identity Anchor, and Alerts."""

from __future__ import annotations

import time
from flask import Blueprint, Response, jsonify, request

from messages.services.identity_anchor import resolve_identity_anchor, set_identity_anchor
from messages.services.mail_client import (
    MailClientError,
    STANDARD_FOLDERS,
    fetch_attachment_for_uid,
    get_primary_email_account,
    get_unread_mail_alerts,
    save_email_draft,
    send_email,
    sync_folder_threads,
    update_message_flags,
    validate_mail_host,
    validate_mail_port,
    verify_email_account,
    get_thread_by_id,
)
from messages.services.stalwart_admin import (
    StalwartProvisionError,
    provision_stalwart_mailbox,
    validate_email_address,
    validate_mail_domain,
)
from shell.vault import social_vault

messages_bp = Blueprint("messages", __name__, url_prefix="/api/messages")


def _guard_vault_request():
    ok, status, message = social_vault.verify_trusted_vault_request(request)
    if not ok:
        return jsonify({"error": message}), status
    return None


def _vault_locked_response(exc: Exception):
    return jsonify({"error": str(exc), "vault_locked": True}), 503


def _parse_bool(raw: str | None) -> bool:
    return str(raw or "").strip().lower() in {"1", "true", "yes", "on"}


@messages_bp.route("/identity", methods=["GET"])
def get_unified_identity():
    denied = _guard_vault_request()
    if denied is not None:
        return denied
    try:
        return jsonify(resolve_identity_anchor())
    except social_vault.VaultLockedError as exc:
        return _vault_locked_response(exc)


@messages_bp.route("/identity", methods=["PUT"])
def put_unified_identity():
    denied = _guard_vault_request()
    if denied is not None:
        return denied
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body required"}), 400
    try:
        updated = set_identity_anchor(
            email=str(data.get("email") or ""),
            email_account_id=str(data.get("emailAccountId") or ""),
            display_name=str(data.get("displayName") or ""),
            provider=str(data.get("provider") or "stalwart"),
        )
        return jsonify(updated)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except social_vault.VaultLockedError as exc:
        return _vault_locked_response(exc)


@messages_bp.route("/email/provision", methods=["POST"])
def provision_self_hosted_email():
    """Provision a real user@domain.com mailbox on Stalwart, store credentials in vault, and anchor identity."""
    denied = _guard_vault_request()
    if denied is not None:
        return denied
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body required"}), 400
    try:
        domain = validate_mail_domain(data.get("domain"))
        imap_host = validate_mail_host(data.get("imapHost") or f"mail.{domain}")
        smtp_host = validate_mail_host(data.get("smtpHost") or imap_host)
        imap_port = validate_mail_port(data.get("imapPort"), 993)
        smtp_port = validate_mail_port(data.get("smtpPort"), 465)

        provisioned = provision_stalwart_mailbox(
            admin_url=str(data.get("adminUrl") or ""),
            admin_user=str(data.get("adminUser") or "admin"),
            admin_secret=str(data.get("adminSecret") or ""),
            username=str(data.get("username") or ""),
            domain=domain,
            display_name=str(data.get("displayName") or ""),
            password=str(data.get("password") or ""),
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
        secrets = {"password": provisioned["password"]}
        social_vault.save_social_account(account_id, meta, secrets)
        identity = set_identity_anchor(
            email=email_addr,
            email_account_id=account_id,
            display_name=provisioned["displayName"],
            provider="stalwart",
        )
        return jsonify({
            "provisioned": True,
            "account": meta,
            "identity": identity,
        }), 201
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except StalwartProvisionError as exc:
        return jsonify({"error": str(exc)}), exc.status_code
    except social_vault.VaultLockedError as exc:
        return _vault_locked_response(exc)


@messages_bp.route("/email/connect", methods=["POST"])
def connect_existing_email():
    """Verify and connect an existing Stalwart or standard IMAP/SMTP mailbox into the encrypted vault."""
    denied = _guard_vault_request()
    if denied is not None:
        return denied
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body required"}), 400
    try:
        email_addr = validate_email_address(data.get("email"))
        domain = email_addr.split("@", 1)[1]
        password = str(data.get("password") or "").strip()
        if not password:
            raise ValueError("Email password or app password is required")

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
        secrets = {"password": password}

        if not bool(data.get("skipVerify")):
            verify_email_account(meta, secrets)

        social_vault.save_social_account(account_id, meta, secrets)
        identity = set_identity_anchor(
            email=email_addr,
            email_account_id=account_id,
            display_name=display_name,
            provider=provider,
        )
        return jsonify({
            "connected": True,
            "account": meta,
            "identity": identity,
        })
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except MailClientError as exc:
        return jsonify({"error": str(exc)}), 400
    except social_vault.VaultLockedError as exc:
        return _vault_locked_response(exc)


@messages_bp.route("/email/folders", methods=["GET"])
def list_email_folders():
    denied = _guard_vault_request()
    if denied is not None:
        return denied
    try:
        account = get_primary_email_account()
        if not account:
            return jsonify({"connected": False, "folders": []})
        return jsonify({
            "connected": True,
            "email": account["meta"].get("email", ""),
            "folders": [{"id": f, "label": f} for f in STANDARD_FOLDERS],
        })
    except social_vault.VaultLockedError as exc:
        return _vault_locked_response(exc)


@messages_bp.route("/email/threads", methods=["GET"])
def list_email_threads():
    denied = _guard_vault_request()
    if denied is not None:
        return denied
    try:
        account = get_primary_email_account()
        if not account:
            return jsonify({"connected": False, "folder": "INBOX", "threads": [], "unreadTotal": 0})
        folder = str(request.args.get("folder") or "INBOX").strip()
        limit = int(request.args.get("limit") or 50)
        force_sync = _parse_bool(request.args.get("sync"))
        res = sync_folder_threads(account, folder=folder, limit=limit, force_sync=force_sync)
        return jsonify({"connected": True, "email": account["meta"].get("email", ""), **res})
    except MailClientError as exc:
        return jsonify({"error": str(exc)}), 502
    except social_vault.VaultLockedError as exc:
        return _vault_locked_response(exc)


@messages_bp.route("/email/threads/<thread_id>", methods=["GET"])
def get_email_thread(thread_id: str):
    denied = _guard_vault_request()
    if denied is not None:
        return denied
    try:
        account = get_primary_email_account()
        if not account:
            return jsonify({"error": "No email account connected"}), 404
        folder = str(request.args.get("folder") or "INBOX").strip()
        thr = get_thread_by_id(account, thread_id, folder=folder)
        if not thr:
            return jsonify({"error": "Email thread not found"}), 404
        return jsonify({"thread": thr})
    except MailClientError as exc:
        return jsonify({"error": str(exc)}), 502
    except social_vault.VaultLockedError as exc:
        return _vault_locked_response(exc)


@messages_bp.route("/email/send", methods=["POST"])
def send_email_route():
    denied = _guard_vault_request()
    if denied is not None:
        return denied
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body required"}), 400
    try:
        account = get_primary_email_account()
        if not account:
            return jsonify({"error": "Connect or provision an email account first"}), 400
        raw_to = data.get("to")
        to_list = [raw_to] if isinstance(raw_to, str) else (raw_to if isinstance(raw_to, list) else [])
        raw_cc = data.get("cc")
        cc_list = [raw_cc] if isinstance(raw_cc, str) else (raw_cc if isinstance(raw_cc, list) else [])
        raw_bcc = data.get("bcc")
        bcc_list = [raw_bcc] if isinstance(raw_bcc, str) else (raw_bcc if isinstance(raw_bcc, list) else [])
        res = send_email(
            account,
            to=to_list,
            cc=cc_list,
            bcc=bcc_list,
            subject=str(data.get("subject") or ""),
            body_text=str(data.get("bodyText") or data.get("text") or ""),
            body_html=str(data.get("bodyHtml") or ""),
            in_reply_to=str(data.get("inReplyTo") or ""),
            references=data.get("references") if isinstance(data.get("references"), list) else None,
            attachments=data.get("attachments") if isinstance(data.get("attachments"), list) else None,
        )
        return jsonify(res)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except MailClientError as exc:
        return jsonify({"error": str(exc)}), 502
    except social_vault.VaultLockedError as exc:
        return _vault_locked_response(exc)


@messages_bp.route("/email/drafts", methods=["POST"])
def save_email_draft_route():
    denied = _guard_vault_request()
    if denied is not None:
        return denied
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body required"}), 400
    try:
        account = get_primary_email_account()
        if not account:
            return jsonify({"error": "Connect or provision an email account first"}), 400
        raw_to = data.get("to")
        to_list = [raw_to] if isinstance(raw_to, str) else (raw_to if isinstance(raw_to, list) else [])
        raw_cc = data.get("cc")
        cc_list = [raw_cc] if isinstance(raw_cc, str) else (raw_cc if isinstance(raw_cc, list) else [])
        res = save_email_draft(
            account,
            to=to_list,
            cc=cc_list,
            subject=str(data.get("subject") or ""),
            body_text=str(data.get("bodyText") or data.get("text") or ""),
            in_reply_to=str(data.get("inReplyTo") or ""),
            references=data.get("references") if isinstance(data.get("references"), list) else None,
        )
        return jsonify(res)
    except MailClientError as exc:
        return jsonify({"error": str(exc)}), 502
    except social_vault.VaultLockedError as exc:
        return _vault_locked_response(exc)


@messages_bp.route("/email/messages/<uid>", methods=["PATCH"])
def patch_email_message(uid: str):
    denied = _guard_vault_request()
    if denied is not None:
        return denied
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body required"}), 400
    try:
        account = get_primary_email_account()
        if not account:
            return jsonify({"error": "No email account connected"}), 404
        res = update_message_flags(
            account,
            folder=str(data.get("folder") or "INBOX"),
            uid=uid,
            read=data.get("read") if isinstance(data.get("read"), bool) else None,
            action=str(data.get("action") or ""),
        )
        return jsonify(res)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except MailClientError as exc:
        return jsonify({"error": str(exc)}), 502
    except social_vault.VaultLockedError as exc:
        return _vault_locked_response(exc)


@messages_bp.route("/email/attachments/<uid>/<part_id>", methods=["GET"])
def get_email_attachment(uid: str, part_id: str):
    denied = _guard_vault_request()
    if denied is not None:
        return denied
    try:
        account = get_primary_email_account()
        if not account:
            return jsonify({"error": "No email account connected"}), 404
        folder = str(request.args.get("folder") or "INBOX").strip()
        filename, ctype, data = fetch_attachment_for_uid(account, folder=folder, uid=uid, part_id=part_id)
        safe_name = filename.replace('"', "").replace("\r", "").replace("\n", "")
        return Response(
            data,
            mimetype=ctype or "application/octet-stream",
            headers={
                "Content-Disposition": f'attachment; filename="{safe_name}"',
                "X-Content-Type-Options": "nosniff",
            },
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except MailClientError as exc:
        return jsonify({"error": str(exc)}), 404
    except social_vault.VaultLockedError as exc:
        return _vault_locked_response(exc)


@messages_bp.route("/alerts", methods=["GET"])
def get_messages_alerts():
    """Return lightweight unread mail alerts for the passive Activity dashboard."""
    denied = _guard_vault_request()
    if denied is not None:
        return denied
    try:
        account = get_primary_email_account()
        if not account:
            return jsonify({"connected": False, "alerts": []})
        force_sync = _parse_bool(request.args.get("sync"))
        limit = int(request.args.get("limit") or 15)
        alerts = get_unread_mail_alerts(account, limit=limit, force_sync=force_sync)
        return jsonify({
            "connected": True,
            "email": account["meta"].get("email", ""),
            "alerts": alerts,
        })
    except social_vault.VaultLockedError as exc:
        return _vault_locked_response(exc)
