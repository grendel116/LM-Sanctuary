"""FediDB instance source ("Feed Commons") with local JSON caching and user overrides.

Fetches active ActivityPub instances from FediDB (MAU >= 1), validates public hostnames
against SSRF targets, caches locally under data/fediverse/fedidb_instances.json (24h TTL),
and merges user-editable include/exclude overrides from data/fediverse/commons_overrides.json.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import httpx

from shell.paths import (
    FEDIVERSE_COMMONS_OVERRIDES_PATH,
    FEDIVERSE_FEDIDB_CACHE_PATH,
)

FEDIDB_SERVERS_URL = "https://api.fedidb.org/v1/servers"
FEDIDB_DEFAULT_LIMIT = 100
FEDIDB_TTL_SECONDS = 24 * 3600
TRANSIENT_QUARANTINE_SECONDS = 15 * 60
AUTH_WALL_QUARANTINE_SECONDS = 24 * 3600
USER_AGENT = "LM-Sanctuary/2.0 (+https://github.com/grendel116/LM-Sanctuary)"

_DOMAIN_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_BLOCKED_SUFFIXES = (
    ".local",
    ".localhost",
    ".internal",
    ".lan",
    ".home",
    ".arpa",
    ".ts.net",
)
_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")

_CACHE_LOCK = threading.Lock()
_QUARANTINE_LOCK = threading.Lock()
_quarantined_hosts: dict[str, float] = {}


def normalize_public_domain(raw: Any) -> str:
    """Return a clean lowercase public DNS hostname, or '' if invalid/local/IP."""
    text = str(raw or "").strip().lower()
    if not text:
        return ""
    if "://" in text:
        parsed = urlparse(text)
        if parsed.scheme != "https" or parsed.port is not None or parsed.username or parsed.password:
            return ""
        host = (parsed.hostname or "").strip().lower().rstrip(".")
    else:
        host = text.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0].strip().rstrip(".")
        if ":" in host or "@" in host:
            return ""
    if not host or "." not in host or len(host) > 253:
        return ""
    if host == "localhost" or any(host.endswith(sfx) for sfx in _BLOCKED_SUFFIXES):
        return ""
    try:
        ipaddress.ip_address(host)
        return ""
    except ValueError:
        pass
    labels = host.split(".")
    if len(labels) < 2 or len(labels[-1]) < 2 or labels[-1].isdigit():
        return ""
    if not all(_DOMAIN_LABEL_RE.match(lbl) for lbl in labels):
        return ""
    return host


def is_public_ip(ip_str: str) -> bool:
    """Return True only for globally routable public IPs (blocks RFC1918, loopback, link-local, CGNAT)."""
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    if isinstance(addr, ipaddress.IPv4Address) and addr in _CGNAT_NET:
        return False
    return bool(addr.is_global) and not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def assert_public_host_safe(domain: str, *, resolve_dns: bool = True) -> str:
    """Validate domain syntax and optionally verify all resolved DNS A/AAAA IPs are public."""
    clean = normalize_public_domain(domain)
    if not clean:
        raise ValueError(f"Invalid or disallowed public domain: {domain!r}")
    if resolve_dns:
        try:
            infos = socket.getaddrinfo(clean, 443, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise ValueError(f"DNS lookup failed for {clean}: {exc}") from exc
        if not infos:
            raise ValueError(f"No DNS records resolved for {clean}")
        for info in infos:
            ip_str = info[4][0]
            if not is_public_ip(ip_str):
                raise ValueError(f"Blocked non-public IP {ip_str} for {clean}")
    return clean


def record_quarantined_domain(domain: str, *, auth_walled: bool = False, now: float | None = None) -> None:
    clean = normalize_public_domain(domain)
    if not clean:
        return
    ts = time.time() if now is None else float(now)
    ttl = AUTH_WALL_QUARANTINE_SECONDS if auth_walled else TRANSIENT_QUARANTINE_SECONDS
    with _QUARANTINE_LOCK:
        _quarantined_hosts[clean] = ts + ttl


def is_quarantined_domain(domain: str, *, now: float | None = None) -> bool:
    clean = normalize_public_domain(domain)
    if not clean:
        return True
    ts = time.time() if now is None else float(now)
    with _QUARANTINE_LOCK:
        expiry = _quarantined_hosts.get(clean, 0.0)
        if expiry <= ts:
            _quarantined_hosts.pop(clean, None)
            return False
        return True


def clear_quarantine_for_tests() -> None:
    with _QUARANTINE_LOCK:
        _quarantined_hosts.clear()


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp_path, path)


def _read_json_file(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except (OSError, ValueError):
        return None


def _extract_mau(row: dict[str, Any]) -> int:
    stats = row.get("stats") if isinstance(row.get("stats"), dict) else {}
    for candidate in (
        stats.get("monthly_active_users"),
        row.get("monthly_active_users"),
        stats.get("active_users_monthly"),
        row.get("active_users_monthly"),
        stats.get("mau"),
    ):
        try:
            if candidate is not None and candidate != "":
                return max(0, int(candidate))
        except (TypeError, ValueError):
            continue
    return 0


def _extract_int(row: dict[str, Any], *keys: str) -> int:
    stats = row.get("stats") if isinstance(row.get("stats"), dict) else {}
    for key in keys:
        for src in (stats, row):
            val = src.get(key)
            if val is not None and val != "":
                try:
                    return max(0, int(val))
                except (TypeError, ValueError):
                    continue
    return 0


def normalize_fedidb_server_row(row: Any) -> dict[str, Any] | None:
    """Normalize a single FediDB server payload to a commons instance record, or None if inactive/invalid."""
    if not isinstance(row, dict):
        return None
    if row.get("stats_held"):
        return None
    domain = normalize_public_domain(row.get("domain") or row.get("host") or "")
    if not domain:
        return None
    mau = _extract_mau(row)
    if mau < 1:
        return None

    sw = row.get("software")
    if isinstance(sw, dict):
        software = str(sw.get("slug") or sw.get("name") or "activitypub").strip().lower() or "activitypub"
        sw_version = str(sw.get("version") or "").strip()
    else:
        software = str(sw or "activitypub").strip().lower() or "activitypub"
        sw_version = ""

    raw_loc = row.get("location")
    if isinstance(raw_loc, dict):
        loc_parts = [str(raw_loc.get(k) or "").strip() for k in ("city", "country") if raw_loc.get(k)]
        location = ", ".join(loc_parts)[:64]
    else:
        location = str(raw_loc or row.get("country") or "").strip()[:64]

    return {
        "domain": domain,
        "software": software,
        "softwareVersion": sw_version,
        "monthlyActiveUsers": mau,
        "userCount": _extract_int(row, "user_count", "users_total"),
        "statusCount": _extract_int(row, "status_count", "statuses_total"),
        "openRegistration": row.get("open_registration") is not False,
        "description": str(row.get("description") or "").strip()[:240],
        "location": location,
        "source": "fedidb",
    }


def load_commons_overrides(overrides_path: Path | None = None) -> dict[str, list[str]]:
    path = overrides_path or FEDIVERSE_COMMONS_OVERRIDES_PATH
    data = _read_json_file(path) or {}
    include_raw = data.get("include") if isinstance(data.get("include"), list) else []
    exclude_raw = data.get("exclude") if isinstance(data.get("exclude"), list) else []
    include = list(dict.fromkeys(d for d in (normalize_public_domain(x) for x in include_raw) if d))
    exclude = list(dict.fromkeys(d for d in (normalize_public_domain(x) for x in exclude_raw) if d))
    return {"include": include, "exclude": exclude}


def save_commons_overrides(
    *,
    include: list[str] | None = None,
    exclude: list[str] | None = None,
    overrides_path: Path | None = None,
) -> dict[str, list[str]]:
    path = overrides_path or FEDIVERSE_COMMONS_OVERRIDES_PATH
    current = load_commons_overrides(path)
    next_include = current["include"] if include is None else []
    next_exclude = current["exclude"] if exclude is None else []

    if include is not None:
        if not isinstance(include, list):
            raise ValueError("include must be a list of domains")
        seen: set[str] = set()
        for raw in include:
            clean = normalize_public_domain(raw)
            if not clean:
                raise ValueError(f"Invalid public domain in include: {raw!r}")
            if clean not in seen:
                seen.add(clean)
                next_include.append(clean)

    if exclude is not None:
        if not isinstance(exclude, list):
            raise ValueError("exclude must be a list of domains")
        seen_ex: set[str] = set()
        for raw in exclude:
            clean = normalize_public_domain(raw)
            if not clean:
                raise ValueError(f"Invalid public domain in exclude: {raw!r}")
            if clean not in seen_ex:
                seen_ex.add(clean)
                next_exclude.append(clean)

    exclude_set = set(next_exclude)
    next_include = [d for d in next_include if d not in exclude_set]
    payload = {
        "include": next_include,
        "exclude": next_exclude,
        "updatedAt": int(time.time() * 1000),
    }
    _atomic_write_json(path, payload)
    return {"include": next_include, "exclude": next_exclude}


def _default_fetch_fedidb_json(url: str, timeout: float = 8.0) -> Any:
    with httpx.Client(
        timeout=timeout,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    ) as client:
        resp = client.get(url)
        resp.raise_for_status()
        return resp.json()


def fetch_fedidb_instances(
    *,
    limit: int = FEDIDB_DEFAULT_LIMIT,
    timeout: float = 8.0,
    fetch_json: Callable[[str, float], Any] | None = None,
) -> list[dict[str, Any]]:
    """Fetch active ActivityPub instances (MAU >= 1) directly from FediDB."""
    clean_limit = max(1, min(200, int(limit or FEDIDB_DEFAULT_LIMIT)))
    url = f"{FEDIDB_SERVERS_URL}?limit={clean_limit}"
    loader = fetch_json or _default_fetch_fedidb_json
    payload = loader(url, timeout)
    rows = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), list) else (
        payload if isinstance(payload, list) else []
    )
    by_domain: dict[str, dict[str, Any]] = {}
    for row in rows:
        norm = normalize_fedidb_server_row(row)
        if not norm:
            continue
        prev = by_domain.get(norm["domain"])
        if prev is None or norm["monthlyActiveUsers"] > prev["monthlyActiveUsers"]:
            by_domain[norm["domain"]] = norm
    return sorted(by_domain.values(), key=lambda x: (-x["monthlyActiveUsers"], x["domain"]))


def get_commons_instances(
    *,
    force_refresh: bool = False,
    include_quarantined: bool = False,
    cache_path: Path | None = None,
    overrides_path: Path | None = None,
    ttl_seconds: int = FEDIDB_TTL_SECONDS,
    fetch_json: Callable[[str, float], Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Return active FediDB commons instances merged with local user include/exclude overrides."""
    c_path = cache_path or FEDIVERSE_FEDIDB_CACHE_PATH
    o_path = overrides_path or FEDIVERSE_COMMONS_OVERRIDES_PATH
    ts = time.time() if now is None else float(now)

    with _CACHE_LOCK:
        cached = _read_json_file(c_path)
        cached_instances = cached.get("instances") if isinstance(cached, dict) and isinstance(cached.get("instances"), list) else []
        fetched_at = float(cached.get("fetchedAt", 0) or 0) if isinstance(cached, dict) else 0.0
        expires_at = float(cached.get("expiresAt", 0) or 0) if isinstance(cached, dict) else 0.0

        stale = False
        warning = ""
        cache_source = "cache"
        base_instances = cached_instances

        needs_fetch = force_refresh or not cached_instances or expires_at <= ts
        if needs_fetch:
            try:
                fresh = fetch_fedidb_instances(fetch_json=fetch_json)
                if fresh:
                    base_instances = fresh
                    fetched_at = ts
                    expires_at = ts + max(60, int(ttl_seconds))
                    cache_source = "fedidb"
                    _atomic_write_json(
                        c_path,
                        {
                            "fetchedAt": fetched_at,
                            "expiresAt": expires_at,
                            "instances": base_instances,
                        },
                    )
                elif cached_instances:
                    stale = True
                    cache_source = "stale_cache"
                    warning = "FediDB returned no active instances; using cached commons pool."
            except Exception as exc:
                if cached_instances:
                    stale = True
                    cache_source = "stale_cache"
                    warning = f"FediDB refresh failed ({exc}); using cached commons pool."
                else:
                    cache_source = "empty"
                    warning = f"Unable to reach FediDB ({exc})."

    overrides = load_commons_overrides(o_path)
    exclude_set = set(overrides["exclude"])
    merged: dict[str, dict[str, Any]] = {}

    for raw in base_instances:
        if not isinstance(raw, dict):
            continue
        dom = normalize_public_domain(raw.get("domain"))
        if not dom or dom in exclude_set:
            continue
        merged[dom] = {**raw, "domain": dom}

    for user_dom in overrides["include"]:
        if user_dom in exclude_set:
            continue
        if user_dom in merged:
            merged[user_dom] = {**merged[user_dom], "pinned": True}
        else:
            merged[user_dom] = {
                "domain": user_dom,
                "software": "activitypub",
                "softwareVersion": "",
                "monthlyActiveUsers": 1,
                "userCount": 0,
                "statusCount": 0,
                "openRegistration": True,
                "description": "User-added commons instance",
                "location": "",
                "source": "user",
                "pinned": True,
            }

    final_list = []
    for entry in merged.values():
        if not include_quarantined and not entry.get("pinned") and is_quarantined_domain(entry["domain"], now=ts):
            continue
        final_list.append(entry)

    final_list.sort(key=lambda x: (0 if x.get("pinned") else 1, -int(x.get("monthlyActiveUsers") or 0), x["domain"]))
    return {
        "instances": final_list,
        "totalCount": len(final_list),
        "overrides": overrides,
        "cache": {
            "fetchedAt": int(fetched_at * 1000) if fetched_at else 0,
            "expiresAt": int(expires_at * 1000) if expires_at else 0,
            "stale": stale,
            "source": cache_source,
        },
        **({"warning": warning} if warning else {}),
    }
