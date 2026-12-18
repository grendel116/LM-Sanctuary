"""Tests for FediDB instance source (Feed Commons), ActivityPub fetcher, and /api/fediverse/* routes."""

from __future__ import annotations

from pathlib import Path
import random

from flask import Flask
import pytest

from fediverse.routes.fediverse_commons import fediverse_commons_bp
from fediverse.services import activitypub_feed, instance_source


def test_normalize_public_domain_and_ssrf_guards():
    assert instance_source.normalize_public_domain("Mastodon.Social") == "mastodon.social"
    assert instance_source.normalize_public_domain("https://fosstodon.org/about") == "fosstodon.org"
    assert instance_source.normalize_public_domain("http://mastodon.social") == ""
    assert instance_source.normalize_public_domain("localhost") == ""
    assert instance_source.normalize_public_domain("127.0.0.1") == ""
    assert instance_source.normalize_public_domain("100.64.0.1") == ""
    assert instance_source.normalize_public_domain("mybox.local") == ""
    assert instance_source.normalize_public_domain("node.tailnet.ts.net") == ""

    assert instance_source.is_public_ip("93.184.216.34") is True
    assert instance_source.is_public_ip("127.0.0.1") is False
    assert instance_source.is_public_ip("10.0.0.5") is False
    assert instance_source.is_public_ip("100.100.10.1") is False
    assert instance_source.is_public_ip("169.254.169.254") is False
    assert instance_source.is_public_ip("::1") is False


def test_fedidb_instance_source_filters_caches_and_applies_overrides(tmp_path: Path):
    instance_source.clear_quarantine_for_tests()
    cache_path = tmp_path / "fedidb_instances.json"
    overrides_path = tmp_path / "commons_overrides.json"
    fetch_calls = []

    def fake_fetch(url: str, _timeout: float):
        fetch_calls.append(url)
        return {
            "data": [
                {
                    "domain": "mastodon.social",
                    "software": {"slug": "mastodon", "version": "4.3.0"},
                    "stats": {"monthly_active_users": 250000, "user_count": 1000000},
                    "open_registration": True,
                },
                {
                    "domain": "tiny.social",
                    "software": {"slug": "gotosocial", "version": "0.17.0"},
                    "stats": {"monthly_active_users": 3},
                    "open_registration": False,
                },
                {
                    "domain": "dead.example",
                    "software": {"slug": "mastodon"},
                    "stats": {"monthly_active_users": 0},
                },
                {
                    "domain": "held.example",
                    "software": {"slug": "mastodon"},
                    "stats": {"monthly_active_users": 500},
                    "stats_held": True,
                },
                {
                    "domain": "127.0.0.1",
                    "software": {"slug": "mastodon"},
                    "stats": {"monthly_active_users": 99},
                },
            ]
        }

    # 1. Cold fetch populates local cache and filters strictly to active public instances (MAU >= 1)
    res1 = instance_source.get_commons_instances(
        cache_path=cache_path,
        overrides_path=overrides_path,
        fetch_json=fake_fetch,
        now=1000.0,
    )
    assert len(fetch_calls) == 1
    assert cache_path.is_file()
    assert [i["domain"] for i in res1["instances"]] == ["mastodon.social", "tiny.social"]
    assert res1["cache"]["source"] == "fedidb"
    assert res1["cache"]["stale"] is False

    # 2. Second call within TTL hits disk cache without calling FediDB
    res2 = instance_source.get_commons_instances(
        cache_path=cache_path,
        overrides_path=overrides_path,
        fetch_json=lambda *_a: pytest.fail("Should have used fresh local cache"),
        now=1500.0,
    )
    assert res2["cache"]["source"] == "cache"
    assert [i["domain"] for i in res2["instances"]] == ["mastodon.social", "tiny.social"]

    # 3. User include/exclude overrides merge cleanly
    saved = instance_source.save_commons_overrides(
        include=["pixelfed.social", "tiny.social"],
        exclude=["mastodon.social"],
        overrides_path=overrides_path,
    )
    assert saved == {"include": ["pixelfed.social", "tiny.social"], "exclude": ["mastodon.social"]}
    res3 = instance_source.get_commons_instances(
        cache_path=cache_path,
        overrides_path=overrides_path,
        now=1600.0,
    )
    domains3 = [i["domain"] for i in res3["instances"]]
    assert "mastodon.social" not in domains3
    assert set(domains3) == {"pixelfed.social", "tiny.social"}
    assert all(i.get("pinned") for i in res3["instances"])

    # 4. Expired cache with upstream failure falls back to stale cache cleanly
    def failing_fetch(_url: str, _timeout: float):
        raise RuntimeError("FediDB 503")

    res4 = instance_source.get_commons_instances(
        cache_path=cache_path,
        overrides_path=overrides_path,
        fetch_json=failing_fetch,
        now=1000.0 + instance_source.FEDIDB_TTL_SECONDS + 10,
    )
    assert res4["cache"]["stale"] is True
    assert res4["cache"]["source"] == "stale_cache"
    assert "warning" in res4


def test_activitypub_commons_fetcher_handles_mastodon_misskey_and_jsonld_and_respects_opt_out():
    instance_source.clear_quarantine_for_tests()
    pool = {
        "instances": [
            {"domain": "masto.example", "software": "mastodon", "monthlyActiveUsers": 1000, "pinned": True},
            {"domain": "miss.example", "software": "misskey", "monthlyActiveUsers": 500, "pinned": True},
            {"domain": "ap.example", "software": "writefreely", "monthlyActiveUsers": 50, "pinned": True},
        ],
        "cache": {"stale": False},
    }

    def fake_http(method: str, url: str, headers=None, json_body=None):
        if "masto.example/api/v1/timelines/public" in url:
            return 200, [
                {
                    "id": "101",
                    "uri": "https://masto.example/users/alice/statuses/101",
                    "url": "https://masto.example/@alice/101",
                    "created_at": "2026-12-18T12:00:00Z",
                    "content": "<p>Hello open Fediverse!</p>",
                    "visibility": "public",
                    "favourites_count": 5,
                    "reblogs_count": 2,
                    "replies_count": 1,
                    "account": {
                        "id": "a1",
                        "username": "alice",
                        "acct": "alice",
                        "display_name": "Alice",
                        "discoverable": True,
                    },
                    "media_attachments": [],
                },
                {
                    "id": "102",
                    "uri": "https://masto.example/users/private/statuses/102",
                    "url": "https://masto.example/@private/102",
                    "created_at": "2026-12-18T12:01:00Z",
                    "content": "<p>Do not index me #noindex</p>",
                    "visibility": "public",
                    "account": {"id": "a2", "username": "private", "discoverable": False},
                },
            ]
        if "miss.example/api/notes/local-timeline" in url and method == "POST":
            return 200, [
                {
                    "id": "n1",
                    "text": "Fresh from Sharkey/Misskey",
                    "createdAt": "2026-12-18T12:05:00Z",
                    "visibility": "public",
                    "user": {"id": "u1", "username": "bob", "name": "Bob"},
                    "reactions": {"❤️": 4, "🔥": 2},
                    "repliesCount": 1,
                    "renoteCount": 0,
                    "files": [],
                }
            ]
        if "ap.example/api/v1/timelines/public" in url:
            return 404, None
        if "ap.example/outbox" in url:
            return 200, {
                "@context": "https://www.w3.org/ns/activitystreams",
                "type": "OrderedCollection",
                "orderedItems": [
                    {
                        "type": "Create",
                        "published": "2026-12-18T12:10:00Z",
                        "object": {
                            "id": "https://ap.example/notes/ap-1",
                            "type": "Note",
                            "url": "https://ap.example/notes/ap-1",
                            "content": "<p>Pure W3C ActivityPub Note</p>",
                            "published": "2026-12-18T12:10:00Z",
                            "attributedTo": {
                                "preferredUsername": "carol",
                                "name": "Carol",
                                "url": "https://ap.example/@carol",
                            },
                        },
                    }
                ],
            }
        return 404, None

    res = activitypub_feed.harvest_commons_feed(
        limit=20,
        sample_size=3,
        resolve_dns=False,
        pool_override=pool,
        http_request=fake_http,
        rng=random.Random(42),
    )
    texts = [it["content_text"] for it in res["items"]]
    assert texts == [
        "Pure W3C ActivityPub Note",
        "Fresh from Sharkey/Misskey",
        "Hello open Fediverse!",
    ]
    assert all("Do not index me" not in t for t in texts)
    assert res["items"][0]["_meta"]["commonsSoftware"] == "writefreely"
    assert res["items"][1]["metrics"]["likes"] == 6
    assert res["items"][2]["author"]["handle"] == "alice@masto.example"


def test_fediverse_commons_flask_routes(tmp_path: Path, monkeypatch):
    cache_path = tmp_path / "fedidb_instances.json"
    overrides_path = tmp_path / "commons_overrides.json"
    monkeypatch.setattr(instance_source, "FEDIVERSE_FEDIDB_CACHE_PATH", cache_path)
    monkeypatch.setattr(instance_source, "FEDIVERSE_COMMONS_OVERRIDES_PATH", overrides_path)
    monkeypatch.setattr(
        instance_source,
        "_default_fetch_fedidb_json",
        lambda _url, _timeout=8.0: {
            "data": [
                {
                    "domain": "fosstodon.org",
                    "software": {"slug": "mastodon"},
                    "stats": {"monthly_active_users": 12000},
                }
            ]
        },
    )

    app = Flask(__name__)
    app.register_blueprint(fediverse_commons_bp)
    client = app.test_client()

    r_list = client.get("/api/fediverse/instances")
    assert r_list.status_code == 200
    body = r_list.get_json()
    assert body["totalCount"] == 1
    assert body["instances"][0]["domain"] == "fosstodon.org"

    r_bad = client.put("/api/fediverse/instances/overrides", json={"include": ["127.0.0.1"]})
    assert r_bad.status_code == 400

    r_ok = client.put(
        "/api/fediverse/instances/overrides",
        json={"include": ["pixelfed.social"], "exclude": ["fosstodon.org"]},
    )
    assert r_ok.status_code == 200
    assert r_ok.get_json() == {"include": ["pixelfed.social"], "exclude": ["fosstodon.org"]}

    r_after = client.get("/api/fediverse/instances")
    assert [i["domain"] for i in r_after.get_json()["instances"]] == ["pixelfed.social"]
