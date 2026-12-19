"""Stateless Flask Blueprint exposing /api/social/* bridge endpoints for browser/APK clients."""

from __future__ import annotations

import html
import re
from urllib.parse import parse_qsl, urlencode, urlparse

from flask import Blueprint, jsonify, make_response, request

from shell.utils.link_preview import fetch_link_preview
from shell.modules import shell_kernel


def translate_with_local_llm(*args, **kwargs):
    if not shell_kernel.list_manifests():
        shell_kernel.discover()
    fn = shell_kernel.get_capability("llm.translate")
    return fn(*args, **kwargs) if callable(fn) else None


def score_items_for_concepts(*args, **kwargs):
    if not shell_kernel.list_manifests():
        shell_kernel.discover()
    fn = shell_kernel.get_capability("llm.semantic_score")
    return fn(*args, **kwargs) if callable(fn) else {"scores": {}, "available": False}

social_bridge_bp = Blueprint("social_bridge", __name__, url_prefix="/api/social")


def _err(exc: Exception, status: int = 400):
    return jsonify({"error": str(exc)}), status


@social_bridge_bp.route("/link-preview", methods=["POST"])
def social_link_preview():
    data = request.get_json(silent=True) or {}
    url = str(data.get("url") or "").strip()
    if not url:
        return jsonify({"error": "Missing URL"}), 400
    try:
        return jsonify({"card": fetch_link_preview(url)})
    except Exception as exc:
        return _err(exc)


@social_bridge_bp.route("/translate", methods=["POST"])
def social_translate_post():
    data = request.get_json(silent=True) or {}
    text = str(data.get("text") or "").strip()
    spoiler_text = str(data.get("spoilerText") or "").strip()
    if not text and not spoiler_text:
        return jsonify({"error": "Post text is required"}), 400
    result = translate_with_local_llm(
        text,
        spoiler_text=spoiler_text,
        source_lang=str(data.get("sourceLang") or "auto"),
        target_lang=str(data.get("targetLang") or "en"),
    )
    if result is None:
        return jsonify({"available": False}), 503
    return jsonify(result)


@social_bridge_bp.route("/feed/semantic-score", methods=["POST"])
def social_feed_semantic_score():
    data = request.get_json(silent=True) or {}
    items = data.get("items") if isinstance(data.get("items"), list) else []
    boost = data.get("boostConcepts") if isinstance(data.get("boostConcepts"), list) else []
    dampen = data.get("dampenConcepts") if isinstance(data.get("dampenConcepts"), list) else []
    pos_ex = data.get("positiveExamples") if isinstance(data.get("positiveExamples"), list) else []
    neg_ex = data.get("negativeExamples") if isinstance(data.get("negativeExamples"), list) else []
    archived_taste = data.get("archivedTaste") if isinstance(data.get("archivedTaste"), dict) else None
    evicted_pos = data.get("evictedPositive") if isinstance(data.get("evictedPositive"), list) else []
    evicted_neg = data.get("evictedNegative") if isinstance(data.get("evictedNegative"), list) else []
    include_axes = bool(data.get("includeAxes", False))
    return jsonify(
        score_items_for_concepts(
            items,
            boost,
            dampen,
            positive_examples=pos_ex,
            negative_examples=neg_ex,
            archived_taste=archived_taste,
            evicted_positive=evicted_pos,
            evicted_negative=evicted_neg,
            include_axes=include_axes,
        )
    )


_YT_EMBED_PATH_RE = re.compile(r"^/embed/[A-Za-z0-9_-]{11}$")
_VIMEO_EMBED_PATH_RE = re.compile(r"^/video/[0-9]{5,15}$")
_SAFE_EMBED_QUERY_KEYS = frozenset({"autoplay", "rel", "dnt"})


def _validate_video_embed_url(raw_url: str) -> str:
    text = str(raw_url or "").strip()
    if not text:
        raise ValueError("Missing embed URL")
    parsed = urlparse(text)
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if (
        parsed.scheme != "https"
        or parsed.port is not None
        or parsed.username
        or parsed.password
    ):
        raise ValueError("Only direct HTTPS embed URLs are permitted")
    if host == "www.youtube-nocookie.com" and _YT_EMBED_PATH_RE.match(parsed.path or ""):
        pass
    elif host == "player.vimeo.com" and _VIMEO_EMBED_PATH_RE.match(parsed.path or ""):
        pass
    else:
        raise ValueError("Unsupported video embed provider or path")

    safe_params = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k in _SAFE_EMBED_QUERY_KEYS and v.isalnum()
    ]
    query = urlencode(safe_params)
    base = f"https://{host}{parsed.path}"
    return f"{base}?{query}" if query else base


@social_bridge_bp.route("/video-embed", methods=["GET"])
def social_video_embed():
    raw_src = str(request.args.get("src") or "").strip()
    try:
        safe_src = _validate_video_embed_url(raw_src)
    except ValueError as exc:
        return _err(exc, 400)

    escaped_src = html.escape(safe_src, quote=True)
    doc = (
        "<!doctype html><html><head>"
        '<meta charset="utf-8">'
        '<meta name="referrer" content="strict-origin-when-cross-origin">'
        "<style>html,body,iframe{margin:0;padding:0;width:100%;height:100%;border:0;background:#000;overflow:hidden;display:block}</style>"
        "</head><body>"
        f'<iframe src="{escaped_src}" allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture" '
        'allowfullscreen referrerpolicy="strict-origin-when-cross-origin"></iframe>'
        "</body></html>"
    )
    resp = make_response(doc, 200)
    resp.headers["Content-Type"] = "text/html; charset=utf-8"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    resp.headers["Content-Security-Policy"] = (
        "default-src 'none'; style-src 'unsafe-inline'; "
        "frame-src https://www.youtube-nocookie.com https://www.youtube.com https://player.vimeo.com; "
        "frame-ancestors 'self' http://127.0.0.1:* http://localhost:* https://127.0.0.1:* https://localhost:*;"
    )
    return resp
