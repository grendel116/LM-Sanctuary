"""IMAP/SMTP email client with threading, HTML sanitization, attachments, and encrypted vault cache.

Uses Python's standard library (`imaplib`, `smtplib`, `email`) with strict TLS/STARTTLS
and stores synced mailbox caches exclusively through `shell.vault.social_vault` (never plaintext).
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
from email import message_from_bytes, policy
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import formatdate, getaddresses, make_msgid, parsedate_to_datetime
import hashlib
import html
import imaplib
import re
import smtplib
import ssl
import time
from typing import Any

from messages.services.stalwart_admin import validate_email_address
from shell.vault import social_vault

STANDARD_FOLDERS: tuple[str, ...] = ("INBOX", "Sent", "Drafts", "Archive", "Trash")
MAX_ATTACHMENT_BYTES = 15 * 1024 * 1024
DEFAULT_IMAP_TIMEOUT = 15.0
DEFAULT_SMTP_TIMEOUT = 15.0

_HOST_RE = re.compile(r"^[a-zA-Z0-9._-]{1,253}$")
_SUBJECT_PREFIX_RE = re.compile(r"^(?:(?:re|fwd|fw|aw|sv)\s*(?:\[\d+\])?:\s*)+", re.IGNORECASE)
_DANGEROUS_BLOCK_RE = re.compile(
    r"<(script|iframe|object|embed|applet|style|link|meta|base|form)[^>]*>.*?</\1>|<(script|iframe|object|embed|applet|style|link|meta|base)[^>]*/?>",
    re.IGNORECASE | re.DOTALL,
)
_EVENT_HANDLER_RE = re.compile(r"\s+on[a-z]+\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+)", re.IGNORECASE)
_JS_URI_RE = re.compile(r"(href|src)\s*=\s*(['\"])\s*(?:javascript|vbscript|data:text/html):[^'\"]*\2", re.IGNORECASE)
_TAG_STRIP_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_MSGID_RE = re.compile(r"<[^>]+>")

_FOLDER_ALIASES: dict[str, tuple[str, ...]] = {
    "INBOX": ("INBOX", "Inbox"),
    "Sent": ("Sent", "Sent Items", "Sent Messages", "INBOX.Sent", "[Gmail]/Sent Mail"),
    "Drafts": ("Drafts", "Draft", "INBOX.Drafts", "[Gmail]/Drafts"),
    "Archive": ("Archive", "Archives", "INBOX.Archive", "All Mail", "[Gmail]/All Mail"),
    "Trash": ("Trash", "Deleted", "Deleted Items", "Deleted Messages", "Bin", "INBOX.Trash", "[Gmail]/Trash"),
}


class MailClientError(RuntimeError):
    """Raised when an IMAP or SMTP operation fails."""


def validate_mail_host(raw: Any) -> str:
    host = str(raw or "").strip()
    if "://" in host:
        host = host.split("://", 1)[1]
    host = host.split("/", 1)[0].split(":", 1)[0].strip()
    if not host or not _HOST_RE.match(host):
        raise ValueError(f"Invalid mail server hostname: {raw!r}")
    return host


def validate_mail_port(raw: Any, default: int) -> int:
    try:
        port = int(raw) if raw not in (None, "") else int(default)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid mail server port: {raw!r}") from exc
    if port < 1 or port > 65535:
        raise ValueError(f"Mail server port out of range: {port}")
    return port


def sanitize_email_html(raw_html: str) -> str:
    """Strip executable/embedded tags, event handlers, and javascript: URIs from email HTML."""
    text = str(raw_html or "")
    if not text:
        return ""
    cleaned = _DANGEROUS_BLOCK_RE.sub("", text)
    cleaned = _EVENT_HANDLER_RE.sub("", cleaned)
    cleaned = _JS_URI_RE.sub(r'\1="#"', cleaned)
    return cleaned.strip()


def _strip_html(raw_html: str) -> str:
    no_scripts = _DANGEROUS_BLOCK_RE.sub(" ", str(raw_html or ""))
    plain = _TAG_STRIP_RE.sub(" ", no_scripts)
    return _WS_RE.sub(" ", html.unescape(plain)).strip()


def _decode_mime_header(raw: Any) -> str:
    if not raw:
        return ""
    try:
        return str(make_header(decode_header(str(raw)))).strip()
    except Exception:
        return str(raw).strip()


def _parse_address_list(raw_values: list[str] | str | None) -> list[dict[str, str]]:
    if not raw_values:
        return []
    vals = [raw_values] if isinstance(raw_values, str) else list(raw_values)
    out: list[dict[str, str]] = []
    for name, addr in getaddresses([str(v) for v in vals if v]):
        clean_addr = str(addr or "").strip().lower()
        clean_name = _decode_mime_header(name)
        if clean_addr:
            out.append({"name": clean_name or clean_addr.split("@", 1)[0], "email": clean_addr})
    return out


def _normalize_msg_id(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    m = _MSGID_RE.search(text)
    return m.group(0).strip().lower() if m else text.lower()


def _parse_references(raw: Any) -> list[str]:
    text = str(raw or "").strip()
    if not text:
        return []
    found = [m.group(0).strip().lower() for m in _MSGID_RE.finditer(text)]
    if found:
        return list(dict.fromkeys(found))
    return [tok.strip().lower() for tok in text.split() if tok.strip()]


def normalize_subject_for_thread(subject: str) -> str:
    clean = _SUBJECT_PREFIX_RE.sub("", str(subject or "").strip()).strip().lower()
    return _WS_RE.sub(" ", clean)


def _parse_date_utc(raw: Any) -> tuple[str, int]:
    if not raw:
        return "", 0
    try:
        dt = parsedate_to_datetime(str(raw))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt_utc = dt.astimezone(timezone.utc)
        return dt_utc.isoformat().replace("+00:00", "Z"), int(dt_utc.timestamp() * 1000)
    except Exception:
        return str(raw), 0


def parse_rfc822_message(
    raw_bytes: bytes,
    *,
    uid: str,
    folder: str = "INBOX",
    flags: tuple[str, ...] | list[str] = (),
) -> dict[str, Any]:
    """Parse an RFC 5322 email byte payload into a structured message dict."""
    msg = message_from_bytes(raw_bytes, policy=policy.default)
    flag_set = {str(f).lower() for f in flags}

    subject = _decode_mime_header(msg.get("Subject")) or "(No subject)"
    from_list = _parse_address_list(msg.get_all("From"))
    to_list = _parse_address_list(msg.get_all("To"))
    cc_list = _parse_address_list(msg.get_all("Cc"))
    sender = from_list[0] if from_list else {"name": "Unknown", "email": ""}

    date_iso, ts_ms = _parse_date_utc(msg.get("Date"))
    msg_id = _normalize_msg_id(msg.get("Message-ID"))
    in_reply_to = _normalize_msg_id(msg.get("In-Reply-To"))
    references = _parse_references(msg.get("References"))

    text_parts: list[str] = []
    html_parts: list[str] = []
    attachments: list[dict[str, Any]] = []

    if msg.is_multipart():
        part_idx = 0
        for part in msg.walk():
            if part.is_multipart():
                continue
            part_idx += 1
            ctype = str(part.get_content_type() or "application/octet-stream").lower()
            disp = str(part.get_content_disposition() or "").lower()
            filename = _decode_mime_header(part.get_filename())
            payload = part.get_payload(decode=True) or b""

            if disp == "attachment" or filename:
                attachments.append({
                    "partId": str(part_idx),
                    "filename": filename or f"attachment-{part_idx}",
                    "contentType": ctype,
                    "size": len(payload),
                })
                continue

            charset = part.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except LookupError:
                decoded = payload.decode("utf-8", errors="replace")

            if ctype == "text/plain":
                text_parts.append(decoded)
            elif ctype == "text/html":
                html_parts.append(decoded)
    else:
        ctype = str(msg.get_content_type() or "text/plain").lower()
        payload = msg.get_payload(decode=True) or b""
        charset = msg.get_content_charset() or "utf-8"
        try:
            decoded = payload.decode(charset, errors="replace")
        except LookupError:
            decoded = payload.decode("utf-8", errors="replace")
        if ctype == "text/html":
            html_parts.append(decoded)
        else:
            text_parts.append(decoded)

    text_body = "\n\n".join(p.strip() for p in text_parts if p and p.strip()).strip()
    raw_html = "\n".join(p for p in html_parts if p and p.strip()).strip()
    html_body = sanitize_email_html(raw_html) if raw_html else ""
    if not text_body and html_body:
        text_body = _strip_html(html_body)
    snippet = _WS_RE.sub(" ", text_body).strip()[:180]

    return {
        "uid": str(uid),
        "folder": str(folder),
        "messageId": msg_id,
        "inReplyTo": in_reply_to,
        "references": references,
        "subject": subject,
        "from": sender,
        "to": to_list,
        "cc": cc_list,
        "date": date_iso,
        "timestampMs": ts_ms,
        "read": "\\seen" in flag_set,
        "flagged": "\\flagged" in flag_set,
        "snippet": snippet,
        "textBody": text_body,
        "htmlBody": html_body,
        "attachments": attachments,
    }


def extract_attachment_bytes(raw_bytes: bytes, part_id: str) -> tuple[str, str, bytes] | None:
    """Extract (filename, content_type, data) for a specific attachment partId."""
    msg = message_from_bytes(raw_bytes, policy=policy.default)
    if not msg.is_multipart():
        return None
    target = str(part_id or "").strip()
    part_idx = 0
    for part in msg.walk():
        if part.is_multipart():
            continue
        part_idx += 1
        if str(part_idx) != target:
            continue
        filename = _decode_mime_header(part.get_filename()) or f"attachment-{part_idx}"
        ctype = str(part.get_content_type() or "application/octet-stream").lower()
        payload = part.get_payload(decode=True) or b""
        return filename, ctype, payload
    return None


def group_messages_into_threads(messages: list[dict[str, Any]], folder: str = "INBOX") -> list[dict[str, Any]]:
    """Group email messages into conversation threads using References / In-Reply-To / Subject."""
    if not messages:
        return []

    # Sort oldest-first while building Union-Find / root map so roots stabilize.
    ordered = sorted(messages, key=lambda m: (int(m.get("timestampMs") or 0), str(m.get("uid") or "")))
    msg_id_to_root: dict[str, str] = {}
    subject_to_root: dict[str, str] = {}
    threads_by_key: dict[str, list[dict[str, Any]]] = {}

    for item in ordered:
        mid = str(item.get("messageId") or "").strip().lower()
        irt = str(item.get("inReplyTo") or "").strip().lower()
        refs = [str(r).strip().lower() for r in (item.get("references") or []) if r]
        norm_subj = normalize_subject_for_thread(item.get("subject") or "")

        root_key = ""
        for ref in refs:
            if ref in msg_id_to_root:
                root_key = msg_id_to_root[ref]
                break
        if not root_key and irt and irt in msg_id_to_root:
            root_key = msg_id_to_root[irt]
        if not root_key and mid and mid in msg_id_to_root:
            root_key = msg_id_to_root[mid]
        if not root_key and norm_subj and norm_subj != "(no subject)" and norm_subj in subject_to_root:
            root_key = subject_to_root[norm_subj]
        if not root_key:
            seed = refs[0] if refs else (irt or mid or f"{folder}:{item.get('uid')}")
            root_key = f"thr_{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:16]}"

        if mid:
            msg_id_to_root[mid] = root_key
        if irt:
            msg_id_to_root.setdefault(irt, root_key)
        for ref in refs:
            msg_id_to_root.setdefault(ref, root_key)
        if norm_subj and norm_subj != "(no subject)":
            subject_to_root.setdefault(norm_subj, root_key)

        threads_by_key.setdefault(root_key, []).append(item)

    threads: list[dict[str, Any]] = []
    for thread_id, msgs in threads_by_key.items():
        msgs.sort(key=lambda m: (int(m.get("timestampMs") or 0), str(m.get("uid") or "")))
        latest = msgs[-1]
        participants: list[dict[str, str]] = []
        seen_emails: set[str] = set()
        for m in msgs:
            for person in [m.get("from"), *(m.get("to") or [])]:
                if not isinstance(person, dict):
                    continue
                em = str(person.get("email") or "").strip().lower()
                if em and em not in seen_emails:
                    seen_emails.add(em)
                    participants.append({"name": str(person.get("name") or em), "email": em})

        unread_count = sum(1 for m in msgs if not m.get("read"))
        has_attachments = any(bool(m.get("attachments")) for m in msgs)
        threads.append({
            "threadId": thread_id,
            "folder": folder,
            "subject": str(msgs[0].get("subject") or latest.get("subject") or "(No subject)"),
            "participants": participants,
            "snippet": str(latest.get("snippet") or ""),
            "unreadCount": unread_count,
            "messageCount": len(msgs),
            "hasAttachments": has_attachments,
            "latestDate": str(latest.get("date") or ""),
            "latestTimestampMs": int(latest.get("timestampMs") or 0),
            "latestUid": str(latest.get("uid") or ""),
            "from": latest.get("from") or {"name": "Unknown", "email": ""},
            "messages": msgs,
        })

    threads.sort(key=lambda t: (int(t.get("latestTimestampMs") or 0), str(t.get("latestUid") or "")), reverse=True)
    return threads


def _open_imap(meta: dict[str, Any], secrets: dict[str, Any], timeout: float = DEFAULT_IMAP_TIMEOUT) -> imaplib.IMAP4:
    host = validate_mail_host(meta.get("imapHost"))
    port = validate_mail_port(meta.get("imapPort"), 993)
    security = str(meta.get("imapSecurity") or ("ssl" if port == 993 else "starttls")).strip().lower()
    username = str(meta.get("username") or meta.get("email") or "").strip()
    password = str(secrets.get("password") or "").strip()
    if not username or not password:
        raise MailClientError("Email username and password are missing from vault.")

    ctx = ssl.create_default_context()
    try:
        if security == "ssl":
            conn: imaplib.IMAP4 = imaplib.IMAP4_SSL(host, port, ssl_context=ctx, timeout=timeout)
        else:
            conn = imaplib.IMAP4(host, port, timeout=timeout)
            if security == "starttls":
                conn.starttls(ssl_context=ctx)
        conn.login(username, password)
        return conn
    except Exception as exc:
        raise MailClientError(f"IMAP login failed on {host}:{port}: {exc}") from exc


def _resolve_imap_mailbox(conn: imaplib.IMAP4, folder: str) -> str:
    clean = str(folder or "INBOX").strip() or "INBOX"
    candidates = list(_FOLDER_ALIASES.get(clean, (clean,)))
    if clean not in candidates:
        candidates.insert(0, clean)

    available: list[str] = []
    try:
        status, raw_list = conn.list()
        if status == "OK" and raw_list:
            for entry in raw_list:
                line = entry.decode("utf-8", errors="ignore") if isinstance(entry, bytes) else str(entry)
                # IMAP LIST format: (\Flags) "delimiter" "Mailbox Name"
                parts = line.rsplit('"', 2)
                if len(parts) == 3 and parts[1].strip():
                    available.append(parts[1].strip())
                else:
                    tok = line.strip().split()[-1].strip('"')
                    if tok:
                        available.append(tok)
    except Exception:
        pass

    avail_lower = {name.lower(): name for name in available}
    for cand in candidates:
        hit = avail_lower.get(cand.lower())
        if hit:
            return hit
    return clean


def _parse_imap_flags(header_bytes: bytes) -> list[str]:
    text = header_bytes.decode("utf-8", errors="ignore")
    m = re.search(r"FLAGS\s*\(([^)]*)\)", text, re.IGNORECASE)
    if not m:
        return []
    return [tok.strip() for tok in m.group(1).split() if tok.strip()]


def verify_email_account(meta: dict[str, Any], secrets: dict[str, Any]) -> dict[str, Any]:
    """Verify IMAP credentials against the configured server and return normalized folders."""
    conn = _open_imap(meta, secrets)
    try:
        folders = []
        for role in STANDARD_FOLDERS:
            folders.append({"id": role, "label": role, "mailbox": _resolve_imap_mailbox(conn, role)})
        return {"ok": True, "folders": folders}
    finally:
        try:
            conn.logout()
        except Exception:
            pass


def _cache_key(account_id: str, folder: str) -> str:
    return f"mail:{account_id}:{folder}"


def get_primary_email_account() -> dict[str, Any] | None:
    for rec in social_vault.list_social_accounts():
        if str(rec.get("meta", {}).get("platform") or "").lower() == "email":
            return rec
    return None


def sync_folder_threads(
    account: dict[str, Any],
    *,
    folder: str = "INBOX",
    limit: int = 50,
    force_sync: bool = True,
) -> dict[str, Any]:
    """Fetch and thread messages for a folder, backed by encrypted social_vault email_cache."""
    meta = account.get("meta") or {}
    secrets = account.get("secrets") or {}
    account_id = str(meta.get("id") or "")
    clean_folder = folder if folder in STANDARD_FOLDERS else "INBOX"
    ckey = _cache_key(account_id, clean_folder)

    cached = social_vault.get_email_cache(ckey)
    if not force_sync and cached and isinstance(cached.get("messages"), list):
        threads = group_messages_into_threads(cached["messages"], clean_folder)
        return {
            "folder": clean_folder,
            "threads": threads,
            "unreadTotal": sum(t["unreadCount"] for t in threads),
            "syncedAt": int(cached.get("syncedAt") or 0),
            "source": "cache",
        }

    try:
        conn = _open_imap(meta, secrets)
    except MailClientError as exc:
        if cached and isinstance(cached.get("messages"), list):
            threads = group_messages_into_threads(cached["messages"], clean_folder)
            return {
                "folder": clean_folder,
                "threads": threads,
                "unreadTotal": sum(t["unreadCount"] for t in threads),
                "syncedAt": int(cached.get("syncedAt") or 0),
                "source": "stale_cache",
                "warning": str(exc),
            }
        raise

    messages: list[dict[str, Any]] = []
    try:
        mailbox = _resolve_imap_mailbox(conn, clean_folder)
        sel_status, _ = conn.select(f'"{mailbox}"', readonly=True)
        if sel_status != "OK":
            # Folder may not exist yet (e.g. empty Archive/Drafts on fresh Stalwart mailbox)
            synced_at = int(time.time() * 1000)
            social_vault.save_email_cache(ckey, {"messages": [], "syncedAt": synced_at})
            return {"folder": clean_folder, "threads": [], "unreadTotal": 0, "syncedAt": synced_at, "source": "imap"}

        search_status, search_data = conn.uid("SEARCH", None, "ALL")
        if search_status == "OK" and search_data and search_data[0]:
            all_uids = [u.decode("ascii", errors="ignore") for u in search_data[0].split() if u]
            target_uids = all_uids[-max(1, min(100, int(limit or 50))):]
            for uid in reversed(target_uids):
                f_status, f_data = conn.uid("FETCH", uid, "(FLAGS BODY.PEEK[])")
                if f_status != "OK" or not f_data:
                    continue
                for part in f_data:
                    if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], (bytes, bytearray)):
                        flags = _parse_imap_flags(part[0] if isinstance(part[0], bytes) else b"")
                        messages.append(parse_rfc822_message(bytes(part[1]), uid=uid, folder=clean_folder, flags=flags))
                        break
    finally:
        try:
            conn.logout()
        except Exception:
            pass

    synced_at = int(time.time() * 1000)
    social_vault.save_email_cache(ckey, {"messages": messages, "syncedAt": synced_at})
    threads = group_messages_into_threads(messages, clean_folder)
    return {
        "folder": clean_folder,
        "threads": threads,
        "unreadTotal": sum(t["unreadCount"] for t in threads),
        "syncedAt": synced_at,
        "source": "imap",
    }


def get_thread_by_id(account: dict[str, Any], thread_id: str, *, folder: str = "INBOX") -> dict[str, Any] | None:
    res = sync_folder_threads(account, folder=folder, force_sync=False)
    for thr in res.get("threads") or []:
        if thr.get("threadId") == thread_id:
            return thr
    # Refresh once from IMAP if not found in cache
    res_fresh = sync_folder_threads(account, folder=folder, force_sync=True)
    for thr in res_fresh.get("threads") or []:
        if thr.get("threadId") == thread_id:
            return thr
    return None


def build_outgoing_email(
    *,
    from_email: str,
    from_name: str = "",
    to: list[str],
    cc: list[str] | None = None,
    bcc: list[str] | None = None,
    subject: str = "",
    body_text: str = "",
    body_html: str = "",
    in_reply_to: str = "",
    references: list[str] | None = None,
    attachments: list[dict[str, Any]] | None = None,
) -> EmailMessage:
    clean_from = validate_email_address(from_email)
    clean_to = [validate_email_address(addr) for addr in (to or []) if str(addr or "").strip()]
    clean_cc = [validate_email_address(addr) for addr in (cc or []) if str(addr or "").strip()]
    clean_bcc = [validate_email_address(addr) for addr in (bcc or []) if str(addr or "").strip()]
    if not clean_to:
        raise ValueError("At least one valid recipient (to) email address is required")

    msg = EmailMessage()
    msg["From"] = f"{from_name} <{clean_from}>" if from_name and from_name != clean_from else clean_from
    msg["To"] = ", ".join(clean_to)
    if clean_cc:
        msg["Cc"] = ", ".join(clean_cc)
    if clean_bcc:
        msg["Bcc"] = ", ".join(clean_bcc)
    msg["Subject"] = str(subject or "(No subject)").strip()
    msg["Date"] = formatdate(localtime=False)
    domain = clean_from.split("@", 1)[1]
    msg["Message-ID"] = make_msgid(domain=domain)
    if in_reply_to:
        msg["In-Reply-To"] = _normalize_msg_id(in_reply_to)
    if references:
        clean_refs = [_normalize_msg_id(r) for r in references if str(r or "").strip()]
        if clean_refs:
            msg["References"] = " ".join(clean_refs)

    plain = str(body_text or "").strip() or _strip_html(body_html)
    msg.set_content(plain)
    if body_html:
        msg.add_alternative(sanitize_email_html(body_html), subtype="html")

    total_att_bytes = 0
    for att in attachments or []:
        if not isinstance(att, dict):
            continue
        fname = str(att.get("filename") or "attachment").strip() or "attachment"
        ctype = str(att.get("contentType") or "application/octet-stream").strip().lower()
        raw_b64 = str(att.get("dataBase64") or "").strip()
        if not raw_b64:
            continue
        data = base64.b64decode(raw_b64)
        total_att_bytes += len(data)
        if total_att_bytes > MAX_ATTACHMENT_BYTES:
            raise ValueError("Attachments exceed the 15 MiB limit")
        maintype, _, subtype = ctype.partition("/")
        msg.add_attachment(data, maintype=maintype or "application", subtype=subtype or "octet-stream", filename=fname)

    return msg


def send_email(
    account: dict[str, Any],
    *,
    to: list[str],
    cc: list[str] | None = None,
    bcc: list[str] | None = None,
    subject: str = "",
    body_text: str = "",
    body_html: str = "",
    in_reply_to: str = "",
    references: list[str] | None = None,
    attachments: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Send an email via SMTP and append a copy to the IMAP Sent folder."""
    meta = account.get("meta") or {}
    secrets = account.get("secrets") or {}
    from_email = str(meta.get("email") or meta.get("handle") or "").strip()
    from_name = str(meta.get("displayName") or "").strip()

    msg = build_outgoing_email(
        from_email=from_email,
        from_name=from_name,
        to=to,
        cc=cc,
        bcc=bcc,
        subject=subject,
        body_text=body_text,
        body_html=body_html,
        in_reply_to=in_reply_to,
        references=references,
        attachments=attachments,
    )

    host = validate_mail_host(meta.get("smtpHost") or meta.get("imapHost"))
    port = validate_mail_port(meta.get("smtpPort"), 465)
    security = str(meta.get("smtpSecurity") or ("ssl" if port == 465 else "starttls")).strip().lower()
    username = str(meta.get("username") or from_email).strip()
    password = str(secrets.get("password") or "").strip()
    if not username or not password:
        raise MailClientError("SMTP credentials are missing from vault.")

    ctx = ssl.create_default_context()
    try:
        if security == "ssl":
            with smtplib.SMTP_SSL(host, port, context=ctx, timeout=DEFAULT_SMTP_TIMEOUT) as smtp:
                smtp.login(username, password)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=DEFAULT_SMTP_TIMEOUT) as smtp:
                smtp.ehlo()
                if security == "starttls":
                    smtp.starttls(context=ctx)
                    smtp.ehlo()
                smtp.login(username, password)
                smtp.send_message(msg)
    except Exception as exc:
        raise MailClientError(f"SMTP send failed on {host}:{port}: {exc}") from exc

    # Best-effort append to IMAP Sent folder (without Bcc header)
    sent_copy = EmailMessage()
    sent_bytes = msg.as_bytes()
    try:
        if "Bcc" in msg:
            del msg["Bcc"]
            sent_bytes = msg.as_bytes()
        conn = _open_imap(meta, secrets)
        try:
            sent_box = _resolve_imap_mailbox(conn, "Sent")
            conn.append(f'"{sent_box}"', "\\Seen", imaplib.Time2Internaldate(time.time()), sent_bytes)
        finally:
            try:
                conn.logout()
            except Exception:
                pass
    except Exception:
        pass

    return {
        "sent": True,
        "messageId": str(msg["Message-ID"] or ""),
        "subject": str(msg["Subject"] or ""),
        "to": to,
    }


def save_email_draft(
    account: dict[str, Any],
    *,
    to: list[str] | None = None,
    cc: list[str] | None = None,
    subject: str = "",
    body_text: str = "",
    in_reply_to: str = "",
    references: list[str] | None = None,
) -> dict[str, Any]:
    meta = account.get("meta") or {}
    secrets = account.get("secrets") or {}
    from_email = str(meta.get("email") or meta.get("handle") or "").strip()
    msg = EmailMessage()
    msg["From"] = from_email
    if to:
        msg["To"] = ", ".join(str(x).strip() for x in to if str(x).strip())
    if cc:
        msg["Cc"] = ", ".join(str(x).strip() for x in cc if str(x).strip())
    msg["Subject"] = str(subject or "").strip()
    msg["Date"] = formatdate(localtime=False)
    if in_reply_to:
        msg["In-Reply-To"] = _normalize_msg_id(in_reply_to)
    if references:
        msg["References"] = " ".join(_normalize_msg_id(r) for r in references if str(r or "").strip())
    msg.set_content(str(body_text or ""))

    conn = _open_imap(meta, secrets)
    try:
        drafts_box = _resolve_imap_mailbox(conn, "Drafts")
        conn.append(f'"{drafts_box}"', "\\Draft \\Seen", imaplib.Time2Internaldate(time.time()), msg.as_bytes())
    finally:
        try:
            conn.logout()
        except Exception:
            pass
    return {"saved": True, "folder": "Drafts"}


def update_message_flags(
    account: dict[str, Any],
    *,
    folder: str = "INBOX",
    uid: str,
    read: bool | None = None,
    action: str = "",
) -> dict[str, Any]:
    """Update read/unread flag, archive, or delete an email message via IMAP."""
    meta = account.get("meta") or {}
    secrets = account.get("secrets") or {}
    clean_uid = str(uid or "").strip()
    if not clean_uid or not clean_uid.isdigit():
        raise ValueError("Valid numeric IMAP UID is required")
    clean_folder = folder if folder in STANDARD_FOLDERS else "INBOX"
    clean_action = str(action or "").strip().lower()

    conn = _open_imap(meta, secrets)
    try:
        src_box = _resolve_imap_mailbox(conn, clean_folder)
        sel_status, _ = conn.select(f'"{src_box}"', readonly=False)
        if sel_status != "OK":
            raise MailClientError(f"Could not open IMAP folder {clean_folder}")

        if read is True:
            conn.uid("STORE", clean_uid, "+FLAGS.SILENT", "(\\Seen)")
        elif read is False:
            conn.uid("STORE", clean_uid, "-FLAGS.SILENT", "(\\Seen)")

        if clean_action in ("archive", "delete"):
            target_role = "Archive" if clean_action == "archive" else "Trash"
            if clean_folder != target_role:
                dst_box = _resolve_imap_mailbox(conn, target_role)
                conn.uid("COPY", clean_uid, f'"{dst_box}"')
            conn.uid("STORE", clean_uid, "+FLAGS.SILENT", "(\\Deleted)")
            conn.expunge()
    finally:
        try:
            conn.logout()
        except Exception:
            pass

    # Update local encrypted cache immediately so UI reflects mutation without waiting
    account_id = str(meta.get("id") or "")
    ckey = _cache_key(account_id, clean_folder)
    cached = social_vault.get_email_cache(ckey)
    if cached and isinstance(cached.get("messages"), list):
        next_msgs = []
        for m in cached["messages"]:
            if str(m.get("uid")) == clean_uid:
                if clean_action in ("archive", "delete"):
                    continue
                if read is not None:
                    m = {**m, "read": bool(read)}
            next_msgs.append(m)
        social_vault.save_email_cache(ckey, {**cached, "messages": next_msgs})

    return {"ok": True, "uid": clean_uid, "folder": clean_folder, "read": read, "action": clean_action}


def fetch_attachment_for_uid(
    account: dict[str, Any],
    *,
    folder: str = "INBOX",
    uid: str,
    part_id: str,
) -> tuple[str, str, bytes]:
    clean_uid = str(uid or "").strip()
    if not clean_uid or not clean_uid.isdigit():
        raise ValueError("Valid numeric IMAP UID is required")
    clean_folder = folder if folder in STANDARD_FOLDERS else "INBOX"
    meta = account.get("meta") or {}
    secrets = account.get("secrets") or {}

    conn = _open_imap(meta, secrets)
    try:
        src_box = _resolve_imap_mailbox(conn, clean_folder)
        sel_status, _ = conn.select(f'"{src_box}"', readonly=True)
        if sel_status != "OK":
            raise MailClientError(f"Could not open IMAP folder {clean_folder}")
        f_status, f_data = conn.uid("FETCH", clean_uid, "(BODY.PEEK[])")
        if f_status != "OK" or not f_data:
            raise MailClientError("Message not found")
        for part in f_data:
            if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], (bytes, bytearray)):
                extracted = extract_attachment_bytes(bytes(part[1]), part_id)
                if extracted is None:
                    raise MailClientError("Attachment part not found")
                return extracted
        raise MailClientError("Message body unavailable")
    finally:
        try:
            conn.logout()
        except Exception:
            pass


def get_unread_mail_alerts(account: dict[str, Any] | None, *, limit: int = 15, force_sync: bool = False) -> list[dict[str, Any]]:
    """Build passive new-mail alert summaries for the Activity dashboard."""
    if not account:
        return []
    try:
        synced = sync_folder_threads(account, folder="INBOX", limit=40, force_sync=force_sync)
    except Exception:
        return []
    alerts: list[dict[str, Any]] = []
    for thr in synced.get("threads") or []:
        if int(thr.get("unreadCount") or 0) <= 0:
            continue
        sender = thr.get("from") or {}
        alerts.append({
            "id": f"email:alert:{thr['threadId']}",
            "protocol": "email",
            "kind": "email",
            "threadId": thr["threadId"],
            "folder": "INBOX",
            "subject": thr.get("subject") or "(No subject)",
            "snippet": thr.get("snippet") or "",
            "unreadCount": int(thr.get("unreadCount") or 1),
            "date": thr.get("latestDate") or "",
            "timestampMs": int(thr.get("latestTimestampMs") or 0),
            "from": {
                "name": str(sender.get("name") or sender.get("email") or "Sender"),
                "email": str(sender.get("email") or ""),
            },
        })
        if len(alerts) >= max(1, min(50, int(limit or 15))):
            break
    return alerts
