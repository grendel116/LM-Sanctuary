"""Server-to-server ActivityPub commons feed fetcher.

Samples active instances from the FediDB commons pool, pulls public posts via
ActivityPub JSON-LD (application/activity+json) plus Mastodon/Misskey/Lemmy/PeerTube
protocol adapters with strict SSRF protection and privacy opt-out filtering, and
returns normalized UnifiedItem records ready for FeedModule.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import html
import random
import re
import threading
from typing import Any, Callable
from urllib.parse import urljoin, urlparse

import httpx

from fediverse.services.instance_source import (
    USER_AGENT,
    assert_public_host_safe,
    get_commons_instances,
    normalize_public_domain,
    record_quarantined_domain,
)

MAX_RESPONSE_BYTES = 2 * 1024 * 1024
DEFAULT_SAMPLE_SIZE = 8
MAX_SAMPLE_SIZE = 12
DEFAULT_PER_INSTANCE_LIMIT = 15
DEFAULT_TIMEOUT_SECONDS = 4.0

AP_ACCEPT_HEADER = 'application/activity+json, application/ld+json; profile="https://www.w3.org/ns/activitystreams", application/json'

MISSKEY_FAMILY_SLUGS = frozenset({"misskey", "sharkey", "firefish", "calckey", "foundkey", "cherrypick"})
LEMMY_FAMILY_SLUGS = frozenset({"lemmy", "mbin", "kbin"})
PEERTUBE_FAMILY_SLUGS = frozenset({"peertube"})
MASTODON_FAMILY_SLUGS = frozenset({
    "mastodon",
    "pleroma",
    "akkoma",
    "pixelfed",
    "gotosocial",
    "hometown",
    "glitch",
    "iceshrimp",
    "mitra",
    "friendica",
    "honk",
    "snac",
})

_TAG_STRIP_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")
_OPTOUT_RE = re.compile(r"(?:^|[\s>#])#?(?:noindex|nobot|nosearch)\b", re.IGNORECASE)
_VIDEO_EXT_RE = re.compile(r"\.(?:mp4|webm|mov|m4v)(?:[?#]|$)", re.IGNORECASE)

_RECENT_DOMAINS_LOCK = threading.Lock()
_last_sampled_domains: set[str] = set()


def _strip_html(raw: str) -> str:
    text = _TAG_STRIP_RE.sub(" ", str(raw or ""))
    return _WHITESPACE_RE.sub(" ", html.unescape(text)).strip()


def _plain_to_html(text: str) -> str:
    clean = str(text or "").strip()
    if not clean:
        return ""
    escaped = html.escape(clean)
    return f"<p>{escaped.replace(chr(10), '<br>')}</p>"


def _resolve_https_url(raw: Any, origin: str) -> str:
    val = str(raw or "").strip()
    if not val:
        return ""
    if val.startswith("//"):
        val = f"https:{val}"
    elif val.startswith("/"):
        val = urljoin(f"{origin.rstrip('/')}/", val.lstrip("/"))
    parsed = urlparse(val)
    if parsed.scheme != "https" or not normalize_public_domain(parsed.hostname or ""):
        return ""
    return val


def _iso_timestamp(raw: Any) -> str:
    if not raw:
        return ""
    if isinstance(raw, (int, float)):
        ts = float(raw) / 1000.0 if float(raw) > 1e12 else float(raw)
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")
        except (OSError, OverflowError, ValueError):
            return ""
    text = str(raw).strip()
    if not text:
        return ""
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    except ValueError:
        return text


def _is_opt_out(account: dict[str, Any] | None, text: str = "", tags: list[str] | None = None) -> bool:
    if isinstance(account, dict):
        if account.get("discoverable") is False or account.get("indexable") is False:
            return True
        if account.get("noCrawle") is True or account.get("no_crawl") is True:
            return True
        bio = _strip_html(str(account.get("note") or account.get("description") or account.get("summary") or ""))
        if bio and _OPTOUT_RE.search(bio):
            return True
    if text and _OPTOUT_RE.search(text):
        return True
    if tags:
        for tag in tags:
            name = str(tag or "").strip().lstrip("#").lower()
            if name in {"noindex", "nobot", "nosearch"}:
                return True
    return False


def _matches_media_filter(item: dict[str, Any], media_type: str, only_media: bool) -> bool:
    atts = item.get("attachments") if isinstance(item.get("attachments"), list) else []
    if only_media and not atts:
        return False
    clean_mt = str(media_type or "any").strip().lower()
    if clean_mt in ("", "any"):
        return True
    if not atts:
        return False
    if clean_mt == "image":
        return any(str(a.get("type") or "image").lower() == "image" for a in atts if isinstance(a, dict))
    if clean_mt == "video":
        return any(
            str(a.get("type") or "").lower() in {"video", "gifv"} or bool(a.get("hlsUrl"))
            for a in atts
            if isinstance(a, dict)
        )
    return True


def _build_unified_item(
    *,
    domain: str,
    software: str,
    status_id: str,
    uri: str,
    url: str,
    content_html: str,
    content_text: str,
    date_published: str,
    author: dict[str, Any],
    attachments: list[dict[str, Any]],
    metrics: dict[str, int],
    language: str = "",
    sensitive: bool = False,
    spoiler_text: str = "",
    in_reply_to_id: str | None = None,
    link_card: dict[str, Any] | None = None,
    emojis: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    origin = f"https://{domain}"
    clean_id = str(status_id or uri or url).strip()
    if not clean_id:
        return None
    clean_text = str(content_text or "").strip() or _strip_html(content_html)
    if not clean_text and not attachments and not link_card:
        return None
    clean_html = str(content_html or "").strip() or _plain_to_html(clean_text)

    meta: dict[str, Any] = {
        "feedSource": "commons",
        "commonsInstance": domain,
        "commonsSoftware": software,
        "mastodon": {
            "statusId": clean_id,
            "uri": str(uri or url or f"{origin}/statuses/{clean_id}"),
            "visibility": "public",
            "sensitive": bool(sensitive),
            "favourited": False,
            "reblogged": False,
            "bookmarked": False,
            "pinned": False,
            "spoilerText": str(spoiler_text or ""),
            "inReplyToId": str(in_reply_to_id) if in_reply_to_id else None,
            "instanceUrl": origin,
            "emojis": emojis or [],
            **({"language": language} if language else {}),
            **({"bot": True} if author.get("bot") else {}),
        },
    }
    if link_card:
        meta["linkCard"] = link_card

    item: dict[str, Any] = {
        "id": f"mastodon:{clean_id}",
        "protocol": "mastodon",
        "url": str(url or uri or ""),
        "content_html": clean_html,
        "content_text": clean_text,
        "date_published": _iso_timestamp(date_published),
        "author": {
            "id": str(author.get("id") or author.get("handle") or ""),
            "name": str(author.get("name") or author.get("handle") or "Fediverse User"),
            "handle": str(author.get("handle") or ""),
            "avatar_url": str(author.get("avatar_url") or ""),
            "url": str(author.get("url") or ""),
            **({"bot": True} if author.get("bot") else {}),
        },
        "attachments": attachments,
        "metrics": {
            "replies": max(0, int(metrics.get("replies") or 0)),
            "reposts": max(0, int(metrics.get("reposts") or 0)),
            "likes": max(0, int(metrics.get("likes") or 0)),
        },
        "_meta": meta,
    }
    if language:
        item["language"] = language
    return item


def normalize_mastodon_public_status(raw: dict[str, Any], domain: str, software: str = "mastodon") -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    post = raw.get("reblog") if isinstance(raw.get("reblog"), dict) else raw
    if str(post.get("visibility") or "public").lower() != "public":
        return None
    account = post.get("account") if isinstance(post.get("account"), dict) else {}
    tags = [str(t.get("name") or "") for t in (post.get("tags") or []) if isinstance(t, dict)]
    content_html = str(post.get("content") or "")
    content_text = _strip_html(content_html)
    if _is_opt_out(account, content_text, tags):
        return None

    origin = f"https://{domain}"
    raw_acct = str(account.get("acct") or account.get("username") or "").strip().lstrip("@")
    handle = raw_acct if "@" in raw_acct else (f"{raw_acct}@{domain}" if raw_acct else "")

    attachments: list[dict[str, Any]] = []
    for att in post.get("media_attachments") or []:
        if not isinstance(att, dict):
            continue
        url = _resolve_https_url(att.get("url") or att.get("remote_url"), origin)
        preview = _resolve_https_url(att.get("preview_url") or att.get("url") or att.get("remote_url"), origin)
        if not url and not preview:
            continue
        raw_type = str(att.get("type") or "").lower()
        if not raw_type or raw_type == "unknown":
            raw_type = "video" if _VIDEO_EXT_RE.search(url) else "image"
        mime = "video/mp4" if raw_type in {"video", "gifv"} else ("audio/mpeg" if raw_type == "audio" else "image/jpeg")
        meta_orig = (att.get("meta") or {}).get("original") if isinstance(att.get("meta"), dict) else {}
        entry: dict[str, Any] = {
            "url": url or preview,
            "type": raw_type,
            "mime_type": mime,
            "alt_text": str(att.get("description") or ""),
        }
        if preview:
            entry["previewUrl"] = preview
        if isinstance(meta_orig, dict):
            if meta_orig.get("width"):
                entry["width"] = int(meta_orig["width"])
            if meta_orig.get("height"):
                entry["height"] = int(meta_orig["height"])
        attachments.append(entry)

    card = post.get("card") if isinstance(post.get("card"), dict) else None
    link_card = None
    if card and _resolve_https_url(card.get("url"), origin):
        link_card = {
            "url": _resolve_https_url(card.get("url"), origin),
            "title": str(card.get("title") or ""),
            "description": str(card.get("description") or ""),
            "image": _resolve_https_url(card.get("image"), origin),
            "providerName": str(card.get("provider_name") or ""),
        }

    return _build_unified_item(
        domain=domain,
        software=software,
        status_id=str(post.get("id") or ""),
        uri=str(post.get("uri") or post.get("url") or ""),
        url=str(post.get("url") or post.get("uri") or ""),
        content_html=content_html,
        content_text=content_text,
        date_published=str(post.get("created_at") or ""),
        author={
            "id": str(account.get("id") or handle),
            "name": str(account.get("display_name") or account.get("username") or handle),
            "handle": handle,
            "avatar_url": _resolve_https_url(account.get("avatar_static") or account.get("avatar"), origin),
            "url": _resolve_https_url(account.get("url"), origin) or (f"{origin}/@{account.get('username')}" if account.get("username") else ""),
            "bot": bool(account.get("bot")),
        },
        attachments=attachments,
        metrics={
            "replies": int(post.get("replies_count") or 0),
            "reposts": int(post.get("reblogs_count") or 0),
            "likes": int(post.get("favourites_count") or 0),
        },
        language=str(post.get("language") or "").strip().lower(),
        sensitive=bool(post.get("sensitive")),
        spoiler_text=str(post.get("spoiler_text") or ""),
        in_reply_to_id=post.get("in_reply_to_id"),
        link_card=link_card,
        emojis=post.get("emojis") if isinstance(post.get("emojis"), list) else [],
    )


def normalize_misskey_note(raw: dict[str, Any], domain: str, software: str = "misskey") -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    note = raw.get("renote") if isinstance(raw.get("renote"), dict) and not raw.get("text") and not raw.get("files") else raw
    if str(note.get("visibility") or "public").lower() != "public":
        return None
    user = note.get("user") if isinstance(note.get("user"), dict) else {}
    text = str(note.get("text") or "").strip()
    tags = [str(t) for t in (note.get("tags") or []) if isinstance(t, str)]
    if _is_opt_out(user, text, tags):
        return None

    origin = f"https://{domain}"
    uname = str(user.get("username") or "").strip()
    host = str(user.get("host") or domain).strip().lower()
    handle = f"{uname}@{host}" if uname else ""
    note_id = str(note.get("id") or "")
    note_url = _resolve_https_url(note.get("url") or note.get("uri"), origin) or (f"{origin}/notes/{note_id}" if note_id else "")

    attachments: list[dict[str, Any]] = []
    for f in note.get("files") or []:
        if not isinstance(f, dict):
            continue
        url = _resolve_https_url(f.get("url"), origin)
        if not url:
            continue
        mime = str(f.get("type") or "image/jpeg").lower()
        atype = "video" if mime.startswith("video/") else ("audio" if mime.startswith("audio/") else "image")
        preview = _resolve_https_url(f.get("thumbnailUrl") or url, origin)
        attachments.append({
            "url": url,
            "type": atype,
            "mime_type": mime,
            "alt_text": str(f.get("comment") or ""),
            **({"previewUrl": preview} if preview else {}),
        })

    reactions = note.get("reactions") if isinstance(note.get("reactions"), dict) else {}
    like_total = sum(int(v) for v in reactions.values() if isinstance(v, (int, float)))
    return _build_unified_item(
        domain=domain,
        software=software,
        status_id=f"{domain}:{note_id}" if note_id else "",
        uri=str(note.get("uri") or note_url),
        url=note_url,
        content_html=_plain_to_html(text),
        content_text=text,
        date_published=str(note.get("createdAt") or ""),
        author={
            "id": str(user.get("id") or handle),
            "name": str(user.get("name") or uname or handle),
            "handle": handle,
            "avatar_url": _resolve_https_url(user.get("avatarUrl"), origin),
            "url": f"https://{host}/@{uname}" if uname and host else "",
            "bot": bool(user.get("isBot")),
        },
        attachments=attachments,
        metrics={
            "replies": int(note.get("repliesCount") or 0),
            "reposts": int(note.get("renoteCount") or 0),
            "likes": like_total,
        },
        sensitive=bool(note.get("cw") or any(isinstance(f, dict) and f.get("isSensitive") for f in (note.get("files") or []))),
        spoiler_text=str(note.get("cw") or ""),
        in_reply_to_id=note.get("replyId"),
    )


def normalize_lemmy_post(raw: dict[str, Any], domain: str, software: str = "lemmy") -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    post = raw.get("post") if isinstance(raw.get("post"), dict) else {}
    creator = raw.get("creator") if isinstance(raw.get("creator"), dict) else {}
    counts = raw.get("counts") if isinstance(raw.get("counts"), dict) else {}
    if not post or post.get("deleted") or post.get("removed"):
        return None

    origin = f"https://{domain}"
    title = str(post.get("name") or "").strip()
    body = str(post.get("body") or "").strip()
    text = f"{title}\n\n{body}".strip() if title and body else (title or body)
    if _is_opt_out(creator, text):
        return None

    uname = str(creator.get("name") or "").strip()
    handle = f"{uname}@{domain}" if uname else ""
    post_url = _resolve_https_url(post.get("ap_id"), origin) or f"{origin}/post/{post.get('id')}"
    thumb = _resolve_https_url(post.get("thumbnail_url"), origin)
    ext_url = _resolve_https_url(post.get("url"), origin)

    attachments: list[dict[str, Any]] = []
    link_card = None
    if thumb and ext_url and re.search(r"\.(?:jpe?g|png|webp|gif)(?:[?#]|$)", ext_url, re.IGNORECASE):
        attachments.append({"url": ext_url, "previewUrl": thumb, "type": "image", "mime_type": "image/jpeg", "alt_text": title})
    elif ext_url and ext_url != post_url:
        link_card = {"url": ext_url, "title": title, "description": body[:200], "image": thumb, "providerName": domain}

    return _build_unified_item(
        domain=domain,
        software=software,
        status_id=f"{domain}:lemmy:{post.get('id')}",
        uri=post_url,
        url=post_url,
        content_html=_plain_to_html(text),
        content_text=text,
        date_published=str(post.get("published") or ""),
        author={
            "id": str(creator.get("id") or handle),
            "name": str(creator.get("display_name") or uname or handle),
            "handle": handle,
            "avatar_url": _resolve_https_url(creator.get("avatar"), origin),
            "url": _resolve_https_url(creator.get("actor_id"), origin),
            "bot": bool(creator.get("bot_account")),
        },
        attachments=attachments,
        metrics={
            "replies": int(counts.get("comments") or 0),
            "reposts": 0,
            "likes": int(counts.get("upvotes") or counts.get("score") or 0),
        },
        sensitive=bool(post.get("nsfw")),
        link_card=link_card,
    )


def normalize_peertube_video(raw: dict[str, Any], domain: str) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    origin = f"https://{domain}"
    title = str(raw.get("name") or "").strip()
    desc = str(raw.get("truncatedDescription") or raw.get("description") or "").strip()
    text = f"{title}\n\n{desc}".strip() if title and desc else (title or desc)
    account = raw.get("account") if isinstance(raw.get("account"), dict) else {}
    if _is_opt_out(account, text):
        return None

    uname = str(account.get("name") or "").strip()
    ahost = str(account.get("host") or domain).strip().lower()
    handle = f"{uname}@{ahost}" if uname else ""
    vid_url = _resolve_https_url(raw.get("url"), origin)
    thumb = _resolve_https_url(raw.get("previewPath") or raw.get("thumbnailPath"), origin)
    embed_url = _resolve_https_url(raw.get("embedPath"), origin)
    attachments = []
    if thumb or vid_url:
        attachments.append({
            "url": vid_url or thumb,
            "previewUrl": thumb,
            "type": "video",
            "mime_type": "video/mp4",
            "alt_text": title,
        })
    return _build_unified_item(
        domain=domain,
        software="peertube",
        status_id=f"{domain}:pt:{raw.get('uuid') or raw.get('id')}",
        uri=vid_url or embed_url,
        url=vid_url or embed_url,
        content_html=_plain_to_html(text),
        content_text=text,
        date_published=str(raw.get("publishedAt") or raw.get("createdAt") or ""),
        author={
            "id": str(account.get("id") or handle),
            "name": str(account.get("displayName") or uname or handle),
            "handle": handle,
            "avatar_url": _resolve_https_url(
                (account.get("avatar") or {}).get("path") if isinstance(account.get("avatar"), dict) else "",
                origin,
            ),
            "url": _resolve_https_url(account.get("url"), origin),
        },
        attachments=attachments,
        metrics={
            "replies": 0,
            "reposts": 0,
            "likes": int(raw.get("likes") or 0),
        },
        sensitive=bool(raw.get("nsfw")),
    )


def normalize_activitypub_object(raw: dict[str, Any], domain: str, software: str = "activitypub") -> dict[str, Any] | None:
    """Normalize a W3C ActivityPub Create/Note/Article/Video JSON-LD object into a UnifiedItem."""
    if not isinstance(raw, dict):
        return None
    obj = raw.get("object") if str(raw.get("type") or "").lower() in {"create", "announce"} and isinstance(raw.get("object"), dict) else raw
    obj_type = str(obj.get("type") or "").lower()
    if obj_type not in {"note", "article", "video", "image", "page"}:
        return None

    origin = f"https://{domain}"
    content_html = str(obj.get("content") or obj.get("summary") or "")
    content_text = _strip_html(content_html)
    tags = []
    for tag in (obj.get("tag") if isinstance(obj.get("tag"), list) else []):
        if isinstance(tag, dict) and tag.get("name"):
            tags.append(str(tag["name"]))
    if _is_opt_out(None, content_text, tags):
        return None

    attr = obj.get("attributedTo")
    author_name = domain
    author_handle = f"@{domain}"
    author_url = origin
    author_avatar = ""
    if isinstance(attr, dict):
        uname = str(attr.get("preferredUsername") or "").strip()
        author_name = str(attr.get("name") or uname or domain)
        author_handle = f"{uname}@{domain}" if uname else domain
        author_url = _resolve_https_url(attr.get("url") or attr.get("id"), origin) or origin
        icon = attr.get("icon")
        if isinstance(icon, dict):
            author_avatar = _resolve_https_url(icon.get("url"), origin)
    elif isinstance(attr, str):
        parsed_attr = urlparse(attr)
        seg = parsed_attr.path.rstrip("/").split("/")[-1].lstrip("@") if parsed_attr.path else ""
        host = normalize_public_domain(parsed_attr.hostname or "") or domain
        author_name = seg or host
        author_handle = f"{seg}@{host}" if seg else host
        author_url = _resolve_https_url(attr, origin) or origin

    attachments: list[dict[str, Any]] = []
    raw_atts = obj.get("attachment")
    if isinstance(raw_atts, dict):
        raw_atts = [raw_atts]
    for att in raw_atts if isinstance(raw_atts, list) else []:
        if not isinstance(att, dict):
            continue
        url = _resolve_https_url(att.get("url") or att.get("href"), origin)
        if not url:
            continue
        mime = str(att.get("mediaType") or "image/jpeg").lower()
        atype = "video" if mime.startswith("video/") or _VIDEO_EXT_RE.search(url) else ("audio" if mime.startswith("audio/") else "image")
        attachments.append({
            "url": url,
            "type": atype,
            "mime_type": mime,
            "alt_text": str(att.get("name") or ""),
        })

    obj_id = str(obj.get("id") or "")
    obj_url = _resolve_https_url(obj.get("url") or obj_id, origin) or obj_id
    return _build_unified_item(
        domain=domain,
        software=software,
        status_id=obj_id or obj_url,
        uri=obj_id or obj_url,
        url=obj_url,
        content_html=content_html,
        content_text=content_text,
        date_published=str(obj.get("published") or raw.get("published") or ""),
        author={
            "id": author_url or author_handle,
            "name": author_name,
            "handle": author_handle.lstrip("@"),
            "avatar_url": author_avatar,
            "url": author_url,
        },
        attachments=attachments,
        metrics={"replies": 0, "reposts": 0, "likes": 0},
        sensitive=bool(obj.get("sensitive")),
        spoiler_text=str(obj.get("summary") or "") if obj.get("sensitive") else "",
        in_reply_to_id=str(obj.get("inReplyTo")) if obj.get("inReplyTo") else None,
    )


def _safe_http_json(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: dict[str, Any] | None = None,
    resolve_dns: bool = True,
) -> tuple[int, Any]:
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise ValueError("Only HTTPS URLs are permitted")
    assert_public_host_safe(parsed.hostname or "", resolve_dns=resolve_dns)

    req_headers = {"User-Agent": USER_AGENT, "Accept": AP_ACCEPT_HEADER}
    if headers:
        req_headers.update(headers)

    with client.stream(method, url, headers=req_headers, json=json_body) as resp:
        # Validate final redirect host as well
        final_host = (resp.url.host or "").strip().lower()
        if final_host != (parsed.hostname or "").strip().lower():
            assert_public_host_safe(final_host, resolve_dns=resolve_dns)
        status = resp.status_code
        chunks: list[bytes] = []
        total = 0
        for chunk in resp.iter_bytes():
            total += len(chunk)
            if total > MAX_RESPONSE_BYTES:
                raise ValueError("Upstream response exceeded size limit")
            chunks.append(chunk)
        if status >= 400:
            return status, None
        raw_bytes = b"".join(chunks)
        if not raw_bytes:
            return status, None
        return status, httpx.Response(status_code=status, content=raw_bytes).json()


def fetch_instance_public_items(
    entry: dict[str, Any],
    *,
    limit: int = DEFAULT_PER_INSTANCE_LIMIT,
    only_media: bool = False,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    resolve_dns: bool = True,
    http_request: Callable[..., tuple[int, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Fetch public local posts from one ActivityPub/Fediverse instance using protocol dispatch."""
    domain = assert_public_host_safe(entry.get("domain") or "", resolve_dns=resolve_dns)
    software = str(entry.get("software") or "activitypub").strip().lower()
    origin = f"https://{domain}"
    per_limit = max(1, min(40, int(limit or DEFAULT_PER_INSTANCE_LIMIT)))

    def _run_with_requester(requester: Callable[..., tuple[int, Any]]) -> list[dict[str, Any]]:
        if software in MISSKEY_FAMILY_SLUGS:
            status, data = requester(
                "POST",
                f"{origin}/api/notes/local-timeline",
                headers={"Accept": "application/json"},
                json_body={"limit": per_limit, "withFiles": bool(only_media)},
            )
            if status in (401, 403, 404):
                record_quarantined_domain(domain, auth_walled=True)
                return []
            if isinstance(data, list):
                return [it for it in (normalize_misskey_note(r, domain, software) for r in data) if it]
            return []

        if software in LEMMY_FAMILY_SLUGS:
            status, data = requester(
                "GET",
                f"{origin}/api/v3/post/list?type_=Local&sort=Hot&limit={per_limit}",
                headers={"Accept": "application/json"},
            )
            if status in (401, 403, 404):
                record_quarantined_domain(domain, auth_walled=True)
                return []
            posts = data.get("posts") if isinstance(data, dict) else []
            if isinstance(posts, list):
                return [it for it in (normalize_lemmy_post(r, domain, software) for r in posts) if it]
            return []

        if software in PEERTUBE_FAMILY_SLUGS:
            status, data = requester(
                "GET",
                f"{origin}/api/v1/videos?count={per_limit}&sort=-publishedAt&isLocal=true",
                headers={"Accept": "application/json"},
            )
            if status in (401, 403, 404):
                record_quarantined_domain(domain, auth_walled=True)
                return []
            vids = data.get("data") if isinstance(data, dict) else []
            if isinstance(vids, list):
                return [it for it in (normalize_peertube_video(r, domain) for r in vids) if it]
            return []

        # Default path: Mastodon-compatible public local timeline first (Mastodon, Pleroma, Akkoma, Pixelfed, GoToSocial, etc.)
        qs = f"local=true&limit={per_limit}" + ("&only_media=true" if only_media else "")
        status, data = requester(
            "GET",
            f"{origin}/api/v1/timelines/public?{qs}",
            headers={"Accept": "application/json"},
        )
        if status == 200 and isinstance(data, list):
            return [it for it in (normalize_mastodon_public_status(r, domain, software) for r in data) if it]
        if status in (401, 403):
            record_quarantined_domain(domain, auth_walled=True)
            return []

        # Generic W3C ActivityPub JSON-LD fallback (OrderedCollection / outbox)
        if software not in MASTODON_FAMILY_SLUGS or status == 404:
            for ap_path in ("/outbox", "/api/collections/outbox"):
                ap_status, ap_data = requester("GET", f"{origin}{ap_path}")
                if ap_status != 200 or not isinstance(ap_data, dict):
                    continue
                raw_items = ap_data.get("orderedItems") or ap_data.get("items") or []
                if not raw_items and isinstance(ap_data.get("first"), str):
                    first_url = _resolve_https_url(ap_data["first"], origin)
                    if first_url and urlparse(first_url).hostname == domain:
                        p_status, p_data = requester("GET", first_url)
                        if p_status == 200 and isinstance(p_data, dict):
                            raw_items = p_data.get("orderedItems") or p_data.get("items") or []
                elif not raw_items and isinstance(ap_data.get("first"), dict):
                    raw_items = ap_data["first"].get("orderedItems") or ap_data["first"].get("items") or []
                if isinstance(raw_items, list) and raw_items:
                    return [
                        it
                        for it in (normalize_activitypub_object(r, domain, software) for r in raw_items[:per_limit])
                        if it
                    ]

        if status in (404, 422):
            record_quarantined_domain(domain, auth_walled=True)
        return []

    if http_request is not None:
        return _run_with_requester(http_request)

    with httpx.Client(timeout=timeout, follow_redirects=True, max_redirects=3) as client:
        return _run_with_requester(
            lambda method, url, headers=None, json_body=None: _safe_http_json(
                client, method, url, headers=headers, json_body=json_body, resolve_dns=resolve_dns
            )
        )


def _sample_commons_instances(
    pool: list[dict[str, Any]],
    sample_size: int,
    *,
    media_type: str = "any",
    only_media: bool = False,
    force_refresh: bool = False,
    rng: random.Random | None = None,
) -> list[dict[str, Any]]:
    if not pool or sample_size <= 0:
        return []
    count = min(len(pool), max(1, min(MAX_SAMPLE_SIZE, int(sample_size))))
    pinned = [e for e in pool if e.get("pinned")]
    rest = [e for e in pool if not e.get("pinned")]

    picked: list[dict[str, Any]] = pinned[:count]
    remaining_slots = count - len(picked)
    if remaining_slots <= 0 or not rest:
        return picked

    with _RECENT_DOMAINS_LOCK:
        avoid = set(_last_sampled_domains) if force_refresh else set()

    gen = rng or random.Random()
    candidates = list(rest)
    while len(picked) < count and candidates:
        weights = []
        for entry in candidates:
            sw = str(entry.get("software") or "").lower()
            mau = max(1, int(entry.get("monthlyActiveUsers") or 1))
            # Sublinear MAU weighting so smaller active communities still surface in the commons
            w = 1.0 + min(4.0, (mau ** 0.25) / 2.0)
            if media_type == "image" and sw == "pixelfed":
                w *= 5.0
            elif media_type == "video" and sw in PEERTUBE_FAMILY_SLUGS:
                w *= 4.0
            elif only_media and sw in ({"pixelfed"} | MISSKEY_FAMILY_SLUGS):
                w *= 2.0
            if avoid and entry["domain"] in avoid:
                w *= 0.15
            weights.append(w)
        total = sum(weights)
        target = gen.random() * total
        chosen_idx = len(candidates) - 1
        for idx, weight in enumerate(weights):
            target -= weight
            if target <= 0:
                chosen_idx = idx
                break
        picked.append(candidates.pop(chosen_idx))

    with _RECENT_DOMAINS_LOCK:
        _last_sampled_domains.clear()
        _last_sampled_domains.update(e["domain"] for e in picked)

    return picked


def harvest_commons_feed(
    *,
    limit: int = 40,
    sample_size: int = DEFAULT_SAMPLE_SIZE,
    per_instance_limit: int = DEFAULT_PER_INSTANCE_LIMIT,
    media_type: str = "any",
    only_media: bool = False,
    force_refresh: bool = False,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    resolve_dns: bool = True,
    pool_override: dict[str, Any] | None = None,
    http_request: Callable[..., tuple[int, Any]] | None = None,
    rng: random.Random | None = None,
) -> dict[str, Any]:
    """Sample instances from the FediDB commons and fetch normalized ActivityPub items in parallel."""
    pool_result = pool_override if pool_override is not None else get_commons_instances(force_refresh=False)
    pool = pool_result.get("instances") if isinstance(pool_result, dict) else []
    sampled = _sample_commons_instances(
        pool,
        sample_size,
        media_type=media_type,
        only_media=only_media or media_type != "any",
        force_refresh=force_refresh,
        rng=rng,
    )

    warnings: list[str] = []
    if pool_result.get("warning"):
        warnings.append(str(pool_result["warning"]))

    items_by_id: dict[str, dict[str, Any]] = {}
    sampled_domains: list[str] = []

    if sampled:
        max_workers = min(8, len(sampled))
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = {
                executor.submit(
                    fetch_instance_public_items,
                    entry,
                    limit=per_instance_limit,
                    only_media=only_media or media_type != "any",
                    timeout=timeout,
                    resolve_dns=resolve_dns,
                    http_request=http_request,
                ): entry
                for entry in sampled
            }
            for fut in as_completed(futures):
                entry = futures[fut]
                sampled_domains.append(entry["domain"])
                try:
                    fetched = fut.result()
                except Exception:
                    record_quarantined_domain(entry["domain"], auth_walled=False)
                    continue
                for item in fetched:
                    if not _matches_media_filter(item, media_type, only_media):
                        continue
                    key = str(item.get("_meta", {}).get("mastodon", {}).get("uri") or item.get("id") or "")
                    if key and key not in items_by_id:
                        items_by_id[key] = item

    sorted_items = sorted(
        items_by_id.values(),
        key=lambda x: str(x.get("date_published") or ""),
        reverse=True,
    )
    max_items = max(1, min(120, int(limit or 40)))
    return {
        "items": sorted_items[:max_items],
        "sampledInstances": sorted(sampled_domains),
        "poolSize": len(pool),
        "stale": bool(pool_result.get("cache", {}).get("stale")),
        "warnings": warnings,
    }
