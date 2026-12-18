"""Flask Blueprint exposing FediDB instance commons and ActivityPub feed endpoints."""

from __future__ import annotations

from flask import Blueprint, jsonify, request

from fediverse.services.activitypub_feed import harvest_commons_feed
from fediverse.services.instance_source import (
    get_commons_instances,
    load_commons_overrides,
    save_commons_overrides,
)

fediverse_commons_bp = Blueprint("fediverse_commons", __name__, url_prefix="/api/fediverse")


def _parse_bool(raw: str | None) -> bool:
    return str(raw or "").strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(raw: str | None, default: int, *, low: int, high: int) -> int:
    try:
        val = int(raw) if raw is not None else default
    except (TypeError, ValueError):
        val = default
    return max(low, min(high, val))


@fediverse_commons_bp.route("/instances", methods=["GET"])
def fediverse_list_instances():
    force_refresh = _parse_bool(request.args.get("refresh"))
    include_quarantined = _parse_bool(request.args.get("include_quarantined"))
    result = get_commons_instances(
        force_refresh=force_refresh,
        include_quarantined=include_quarantined,
    )
    return jsonify(result)


@fediverse_commons_bp.route("/instances/overrides", methods=["GET"])
def fediverse_get_instance_overrides():
    return jsonify(load_commons_overrides())


@fediverse_commons_bp.route("/instances/overrides", methods=["PUT"])
def fediverse_put_instance_overrides():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "JSON object body required"}), 400
    include = data.get("include") if "include" in data else None
    exclude = data.get("exclude") if "exclude" in data else None
    try:
        saved = save_commons_overrides(include=include, exclude=exclude)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(saved)


@fediverse_commons_bp.route("/commons", methods=["GET"])
def fediverse_get_commons_feed():
    limit = _parse_int(request.args.get("limit"), 40, low=1, high=120)
    sample = _parse_int(request.args.get("sample"), 8, low=1, high=12)
    per_instance = _parse_int(request.args.get("per_instance"), 15, low=1, high=40)
    media = str(request.args.get("media") or "any").strip().lower()
    if media not in {"any", "image", "video"}:
        media = "any"
    only_media = _parse_bool(request.args.get("only_media"))
    refresh = _parse_bool(request.args.get("refresh"))

    result = harvest_commons_feed(
        limit=limit,
        sample_size=sample,
        per_instance_limit=per_instance,
        media_type=media,
        only_media=only_media,
        force_refresh=refresh,
    )
    return jsonify(result)
