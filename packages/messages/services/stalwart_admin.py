"""Stalwart Mail Server HTTP Management API client for self-hosted email onboarding.

Provisions real `user@domain.com` mailboxes on a self-hosted Stalwart instance via
`POST /api/principal`. Admin secrets are used strictly in-memory for the provisioning
call and are never persisted or logged.
"""

from __future__ import annotations

import ipaddress
import re
import secrets
from typing import Any, Callable
from urllib.parse import urlparse

import httpx

USER_AGENT = "LM-Sanctuary/2.0 (Stalwart-Onboarding)"
DEFAULT_QUOTA_BYTES = 1024 * 1024 * 1024  # 1 GiB

_LOCAL_PART_RE = re.compile(r"^[a-z0-9][a-z0-9._+-]{0,62}[a-z0-9]$|^[a-z0-9]$")
_DOMAIN_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")


class StalwartProvisionError(RuntimeError):
    """Raised when Stalwart mailbox provisioning fails."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def validate_mail_domain(raw: Any) -> str:
    domain = str(raw or "").strip().lower().rstrip(".")
    if not domain or "." not in domain or len(domain) > 253:
        raise ValueError("A valid mail domain (e.g. example.com) is required")
    labels = domain.split(".")
    if len(labels) < 2 or len(labels[-1]) < 2 or labels[-1].isdigit():
        raise ValueError(f"Invalid mail domain: {raw!r}")
    if not all(_DOMAIN_LABEL_RE.match(lbl) for lbl in labels):
        raise ValueError(f"Invalid mail domain: {raw!r}")
    return domain


def validate_mail_username(raw: Any) -> str:
    user = str(raw or "").strip().lower()
    if "@" in user:
        user = user.split("@", 1)[0]
    if not user or not _LOCAL_PART_RE.match(user) or ".." in user:
        raise ValueError("Username must use letters, digits, '.', '_', '+', or '-' (no leading/trailing punctuation)")
    return user


def validate_email_address(raw: Any) -> str:
    text = str(raw or "").strip().lower()
    if "@" not in text or text.count("@") != 1:
        raise ValueError("A valid email address (user@domain.com) is required")
    local, domain = text.split("@", 1)
    clean_local = validate_mail_username(local)
    clean_domain = validate_mail_domain(domain)
    return f"{clean_local}@{clean_domain}"


def _is_private_or_loopback_host(host: str) -> bool:
    low = host.strip().lower().rstrip(".")
    if low == "localhost" or low.endswith(".local") or low.endswith(".ts.net"):
        return True
    try:
        addr = ipaddress.ip_address(low)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        return bool(addr.is_loopback or addr.is_private or (isinstance(addr, ipaddress.IPv4Address) and addr in _CGNAT_NET))
    except ValueError:
        return False


def validate_stalwart_admin_url(raw: Any) -> str:
    text = str(raw or "").strip().rstrip("/")
    if not text:
        raise ValueError("Stalwart Management API URL is required")
    parsed = urlparse(text)
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        raise ValueError("Stalwart Management API URL must start with https:// or http://")
    if parsed.scheme == "http" and not _is_private_or_loopback_host(parsed.hostname):
        raise ValueError("HTTPS is required for public Stalwart Management API endpoints (HTTP allowed only on loopback/LAN/Tailscale)")
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")


def generate_mailbox_password() -> str:
    return secrets.token_urlsafe(18)


def _default_post_principal(
    url: str,
    *,
    auth: tuple[str, str],
    payload: dict[str, Any],
    timeout: float = 12.0,
) -> tuple[int, Any]:
    with httpx.Client(timeout=timeout, follow_redirects=False, headers={"User-Agent": USER_AGENT}) as client:
        resp = client.post(url, auth=auth, json=payload)
        try:
            body = resp.json()
        except Exception:
            body = {"text": resp.text[:300]}
        return resp.status_code, body


def provision_stalwart_mailbox(
    *,
    admin_url: str,
    admin_user: str,
    admin_secret: str,
    username: str,
    domain: str,
    display_name: str = "",
    password: str = "",
    quota_bytes: int = DEFAULT_QUOTA_BYTES,
    post_fn: Callable[..., tuple[int, Any]] | None = None,
) -> dict[str, Any]:
    """Provision a real mailbox principal on Stalwart Mail Server via POST /api/principal."""
    base_url = validate_stalwart_admin_url(admin_url)
    clean_admin = str(admin_user or "admin").strip()
    clean_secret = str(admin_secret or "").strip()
    if not clean_admin or not clean_secret:
        raise ValueError("Stalwart admin username and secret are required for signup provisioning")

    clean_user = validate_mail_username(username)
    clean_domain = validate_mail_domain(domain)
    email_addr = f"{clean_user}@{clean_domain}"
    mailbox_password = str(password or "").strip() or generate_mailbox_password()
    if len(mailbox_password) < 8:
        raise ValueError("Mailbox password must be at least 8 characters")
    clean_display = str(display_name or clean_user).strip()[:120] or clean_user

    principal_payload = {
        "type": "individual",
        "name": email_addr,
        "description": clean_display,
        "secrets": [mailbox_password],
        "emails": [email_addr],
        "quota": max(0, int(quota_bytes or DEFAULT_QUOTA_BYTES)),
        "roles": ["user"],
    }

    poster = post_fn or _default_post_principal
    endpoint = f"{base_url}/api/principal"
    try:
        status, body = poster(endpoint, auth=(clean_admin, clean_secret), payload=principal_payload)
    except Exception as exc:
        raise StalwartProvisionError(f"Could not reach Stalwart server at {base_url}: {exc}", status_code=502) from exc

    if status in (200, 201, 204):
        return {
            "email": email_addr,
            "username": clean_user,
            "domain": clean_domain,
            "principalName": email_addr,
            "displayName": clean_display,
            "password": mailbox_password,
        }
    if status in (401, 403):
        raise StalwartProvisionError("Stalwart rejected the admin credentials (HTTP 401/403).", status_code=401)
    if status == 409:
        raise StalwartProvisionError(f"Email address {email_addr} is already provisioned on Stalwart.", status_code=409)

    detail = ""
    if isinstance(body, dict):
        detail = str(body.get("details") or body.get("error") or body.get("message") or body.get("text") or "").strip()
    raise StalwartProvisionError(
        f"Stalwart provisioning failed (HTTP {status}){f': {detail}' if detail else ''}",
        status_code=502 if status >= 500 else 400,
    )
