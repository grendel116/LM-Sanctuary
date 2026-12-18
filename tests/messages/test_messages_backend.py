"""Tests for Stalwart provisioning, Unified Identity Anchor, IMAP/SMTP mail parsing/threading, and /api/messages/* routes."""

from __future__ import annotations

import base64
from email.message import EmailMessage
from pathlib import Path

from flask import Flask
import pytest

from messages.routes.mail import messages_bp
from messages.services import identity_anchor, mail_client, stalwart_admin
from shell.vault import social_vault


def _make_raw_email(
    *,
    subject: str,
    from_addr: str,
    to_addr: str,
    body_text: str,
    body_html: str = "",
    msg_id: str = "<m1@example.com>",
    in_reply_to: str = "",
    references: str = "",
    date: str = "Fri, 18 Dec 2026 12:00:00 +0000",
    attachment: tuple[str, str, bytes] | None = None,
) -> bytes:
    msg = EmailMessage()
    msg["From"] = from_addr
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg["Date"] = date
    msg["Message-ID"] = msg_id
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    if references:
        msg["References"] = references
    msg.set_content(body_text)
    if body_html:
        msg.add_alternative(body_html, subtype="html")
    if attachment:
        fname, ctype, data = attachment
        mt, _, st = ctype.partition("/")
        msg.add_attachment(data, maintype=mt, subtype=st, filename=fname)
    return msg.as_bytes()


def test_stalwart_provisioning_validation_and_payload():
    captured = {}

    def fake_post(url: str, *, auth: tuple[str, str], payload: dict):
        captured["url"] = url
        captured["auth"] = auth
        captured["payload"] = payload
        return 201, {"data": 1}

    res = stalwart_admin.provision_stalwart_mailbox(
        admin_url="http://127.0.0.1:8080",
        admin_user="admin",
        admin_secret="super-secret",
        username="Davy",
        domain="Sanctuary.Social",
        display_name="Davy Rhodes",
        post_fn=fake_post,
    )
    assert res["email"] == "davy@sanctuary.social"
    assert len(res["password"]) >= 16
    assert captured["url"] == "http://127.0.0.1:8080/api/principal"
    assert captured["auth"] == ("admin", "super-secret")
    assert captured["payload"]["emails"] == ["davy@sanctuary.social"]
    assert captured["payload"]["type"] == "individual"

    # Rejects cleartext HTTP on public hosts
    with pytest.raises(ValueError, match="HTTPS is required"):
        stalwart_admin.validate_stalwart_admin_url("http://mail.example.com:8080")

    # Surfaces 409 conflict cleanly
    with pytest.raises(stalwart_admin.StalwartProvisionError) as conflict_exc:
        stalwart_admin.provision_stalwart_mailbox(
            admin_url="https://mail.example.com:8080",
            admin_user="admin",
            admin_secret="secret",
            username="davy",
            domain="example.com",
            post_fn=lambda *_a, **_kw: (409, {"error": "duplicate"}),
        )
    assert conflict_exc.value.status_code == 409


def test_rfc822_parsing_sanitization_attachments_and_threading():
    raw1 = _make_raw_email(
        subject="Welcome to Sanctuary",
        from_addr="Alice <alice@example.org>",
        to_addr="davy@sanctuary.social",
        body_text="First message body",
        body_html='<p>Hello</p><script>alert(1)</script><a href="javascript:evil()" onclick="x()">link</a>',
        msg_id="<root-1@example.org>",
        date="Fri, 18 Dec 2026 10:00:00 +0000",
        attachment=("notes.txt", "text/plain", b"hello attachment"),
    )
    raw2 = _make_raw_email(
        subject="Re: Welcome to Sanctuary",
        from_addr="Davy <davy@sanctuary.social>",
        to_addr="alice@example.org",
        body_text="Thanks Alice!",
        msg_id="<reply-2@sanctuary.social>",
        in_reply_to="<root-1@example.org>",
        references="<root-1@example.org>",
        date="Fri, 18 Dec 2026 11:00:00 +0000",
    )

    m1 = mail_client.parse_rfc822_message(raw1, uid="101", folder="INBOX", flags=("\\Seen",))
    m2 = mail_client.parse_rfc822_message(raw2, uid="102", folder="INBOX", flags=())

    assert "<script>" not in m1["htmlBody"].lower()
    assert "javascript:" not in m1["htmlBody"].lower()
    assert "onclick" not in m1["htmlBody"].lower()
    assert len(m1["attachments"]) == 1
    assert m1["attachments"][0]["filename"] == "notes.txt"
    extracted = mail_client.extract_attachment_bytes(raw1, m1["attachments"][0]["partId"])
    assert extracted == ("notes.txt", "text/plain", b"hello attachment")

    threads = mail_client.group_messages_into_threads([m2, m1], folder="INBOX")
    assert len(threads) == 1
    thr = threads[0]
    assert thr["messageCount"] == 2
    assert thr["unreadCount"] == 1
    assert thr["hasAttachments"] is True
    assert thr["subject"] == "Welcome to Sanctuary"
    assert [m["uid"] for m in thr["messages"]] == ["101", "102"]


def test_messages_routes_provision_identity_mapping_cache_and_alerts(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(social_vault, "DATA_DIR", tmp_path)
    monkeypatch.setattr(
        stalwart_admin,
        "_default_post_principal",
        lambda _url, *, auth, payload, timeout=12.0: (201, {"ok": True}),
    )

    # Seed existing Fediverse and Matrix accounts in vault before provisioning email
    social_vault.save_social_account(
        "fediverse:davy@fosstodon.org",
        {"id": "fediverse:davy@fosstodon.org", "platform": "fediverse", "acct": "davy@fosstodon.org", "instanceUrl": "https://fosstodon.org"},
        {"accessToken": "masto_tok"},
    )
    social_vault.save_social_account(
        "matrix:@davy:inference.coop",
        {"id": "matrix:@davy:inference.coop", "platform": "matrix", "acct": "@davy:inference.coop", "instanceUrl": "https://matrix.inference.coop"},
        {"accessToken": "mx_tok"},
    )

    app = Flask(__name__)
    app.register_blueprint(messages_bp)
    client = app.test_client()

    # 1. Provision real Stalwart mailbox and anchor unified identity
    prov = client.post(
        "/api/messages/email/provision",
        json={
            "adminUrl": "http://127.0.0.1:8080",
            "adminUser": "admin",
            "adminSecret": "one-time-admin-secret",
            "username": "davy",
            "domain": "sanctuary.social",
            "displayName": "Davy Rhodes",
        },
    )
    assert prov.status_code == 201, prov.get_data(as_text=True)
    body = prov.get_json()
    assert body["provisioned"] is True
    assert body["account"]["email"] == "davy@sanctuary.social"
    assert body["identity"]["anchored"] is True
    assert body["identity"]["email"] == "davy@sanctuary.social"
    assert body["identity"]["linkedAccounts"]["fediverse"][0]["handle"] == "davy@fosstodon.org"
    assert body["identity"]["linkedAccounts"]["matrix"][0]["handle"] == "@davy:inference.coop"

    # Admin secret must NEVER touch the vault DB on disk
    raw_db = (tmp_path / "accounts.sqlite3").read_bytes()
    assert b"one-time-admin-secret" not in raw_db

    # 2. Seed encrypted email cache and verify /threads + /alerts return encrypted-at-rest threads
    cached_msg = mail_client.parse_rfc822_message(
        _make_raw_email(
            subject="Encrypted Alert Test",
            from_addr="friend@example.net",
            to_addr="davy@sanctuary.social",
            body_text="Super secret mail content",
            msg_id="<alert-1@example.net>",
        ),
        uid="501",
        folder="INBOX",
        flags=(),
    )
    social_vault.save_email_cache(
        "mail:email:davy@sanctuary.social:INBOX",
        {"messages": [cached_msg], "syncedAt": 1766000000000},
    )
    raw_db_after = (tmp_path / "accounts.sqlite3").read_bytes()
    assert b"Super secret mail content" not in raw_db_after

    r_threads = client.get("/api/messages/email/threads?folder=INBOX")
    assert r_threads.status_code == 200
    t_json = r_threads.get_json()
    assert t_json["connected"] is True
    assert t_json["unreadTotal"] == 1
    assert t_json["threads"][0]["subject"] == "Encrypted Alert Test"

    r_alerts = client.get("/api/messages/alerts")
    assert r_alerts.status_code == 200
    alerts = r_alerts.get_json()["alerts"]
    assert len(alerts) == 1
    assert alerts[0]["protocol"] == "email"
    assert alerts[0]["subject"] == "Encrypted Alert Test"
    assert alerts[0]["threadId"] == t_json["threads"][0]["threadId"]
