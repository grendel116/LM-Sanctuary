"""OpenAI-compatible `/v1` client for LM-Sanctuary (Gear 2 chat, streaming tool calls, model limit discovery, and optional cooperative `/v1` extensions)."""

from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import os
import threading
import time
from typing import Any
from urllib.parse import urlparse

import requests

from shell.paths import SANCTUARY_PROJECT_SETTINGS_PATH

DEFAULT_V1_BASE_URL = "https://gateway.inference.coop/v1"
FAST_CLOUD_MODEL = "glm-5.3-flash"
DEEP_CLOUD_MODEL = "glm-5.3"
VISION_CLOUD_MODEL = "deepseek-v4.1-flash-1017"
RERANK_MODEL = "green-rerank"

VALID_ROUTING_POLICIES = frozenset({"auto", "local_only", "eco_flash", "private_tee", "sovereign_zdr"})

PROVIDER_ROLE_DEFAULTS: dict[str, dict[str, str]] = {
    "greenpt": {
        "fast": "glm-5.3-flash",
        "deep": "glm-5.3",
        "vision": "deepseek-v4.1-flash-1017",
        "private": "glm-5.3",
    },
    "inference_coop": {
        "fast": "glm-flash-green",
        "deep": "greenpt/glm-5.3",
        "vision": "deepseek-flash-green",
        "private": "glm-tee",
        "private_fast": "tinfoil/gpt-oss-120b",
        "private_vision": "deepseek-flash-tee",
        "zdr_deep": "regolo/apertus-70b",
        "zdr_fast": "regolo/mistral-small-4-119b",
        "zdr_vision": "regolo/gemma4-31b",
        "image": "regolo/qwen-image",
    },
    "tinfoil": {
        "fast": "gpt-oss-120b",
        "deep": "glm-5.3",
        "vision": "deepseek-v4-1-flash",
        "private": "glm-5.3",
        "private_fast": "gpt-oss-120b",
    },
    "regolo": {
        "fast": "mistral-small-4-119b",
        "deep": "apertus-70b",
        "vision": "gemma4-31b",
        "private": "apertus-70b",
        "zdr_deep": "apertus-70b",
        "zdr_fast": "mistral-small-4-119b",
        "zdr_vision": "gemma4-31b",
        "image": "qwen-image",
    },
}

from shell.paths import SEBILE_STATE_DIR
_SETTINGS_PATH = str(SANCTUARY_PROJECT_SETTINGS_PATH)
_SKILL_SYNC_CACHE_PATH = str(SEBILE_STATE_DIR / "greenpt_skills_sync.json")

_STATE_LOCK = threading.Lock()
_QUOTA_COOLDOWN_SECONDS = 120.0
_OFFLINE_COOLDOWN_SECONDS = 30.0
_quota_exhausted_until: float = 0.0
_quota_exhausted_key_fp: str = ""
_network_offline_until: float = 0.0
_network_offline_host: str = ""
_MODEL_INFO_CACHE: dict[str, dict[str, dict[str, Any]]] = {}
_STREAM_RETRY_DELAYS: tuple[float, ...] = (0.5, 1.5)

_ORIG_POST = requests.post
_ORIG_GET = requests.get
_ORIG_PATCH = requests.patch
_HTTP_SESSION = requests.Session()


def _http_post(url: str, **kwargs):
    fn = requests.post if requests.post is not _ORIG_POST else _HTTP_SESSION.post
    return fn(url, **kwargs)


def _http_get(url: str, **kwargs):
    fn = requests.get if requests.get is not _ORIG_GET else _HTTP_SESSION.get
    return fn(url, **kwargs)


def _http_patch(url: str, **kwargs):
    fn = requests.patch if requests.patch is not _ORIG_PATCH else _HTTP_SESSION.patch
    return fn(url, **kwargs)


class V1QuotaError(RuntimeError):
    """Raised when the configured `/v1` endpoint rejects a call with HTTP 402 (no credits)."""


def _key_fingerprint(api_key: str) -> str:
    if not api_key:
        return ""
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:12]


def _is_kdbx_vault_active() -> bool:
    try:
        from shell.vault.social_vault import is_keepassxc_vault_enabled

        return is_keepassxc_vault_enabled()
    except Exception:
        return False


def _resolve_api_key(raw: dict[str, Any]) -> tuple[str, str]:
    """Resolve the `/v1` API key and an unavailable reason if missing or locked."""
    in_vault = raw.get("v1_api_key_in_vault") or raw.get("greenpt_api_key_in_vault")
    has_plain = bool(str(raw.get("v1_api_key") or raw.get("greenpt_api_key") or "").strip())
    use_vault = bool(in_vault) or (
        "v1_api_key_in_vault" not in raw
        and "greenpt_api_key_in_vault" not in raw
        and not has_plain
        and _is_kdbx_vault_active()
    )
    if use_vault:
        try:
            from shell.vault.keepassxc_client import get_keepassxc_bridge

            bridge = get_keepassxc_bridge()
            if not bridge.is_unlocked():
                return "", "vault locked: unlock the Sanctuary Vault to use Cloud /v1"
            if raw.get("greenpt_api_key_in_vault") and not raw.get("v1_api_key_in_vault"):
                key = (bridge.get_secret("greenpt_api_key") or bridge.get_secret("v1_api_key") or "").strip()
            else:
                key = (bridge.get_secret("v1_api_key") or bridge.get_secret("greenpt_api_key") or "").strip()
            return key, "" if key else "Cloud API key missing from the unlocked vault"
        except Exception as exc:
            return "", f"vault unavailable ({exc})"

    key = (
        str(raw.get("v1_api_key") or "").strip()
        or str(raw.get("greenpt_api_key") or "").strip()
        or os.getenv("V1_API_KEY", "").strip()
        or os.getenv("CLOUD_API_KEY", "").strip()
        or os.getenv("INFERENCE_COOP_API_KEY", "").strip()
        or os.getenv("GREENPT_API_KEY", "").strip()
    )
    return key, "" if key else "no Cloud API key configured"


def get_v1_settings(settings_path: str | None = None) -> dict[str, Any]:
    """Load OpenAI-compatible `/v1` settings from `project_settings.json` + env vars."""
    target_path = settings_path or _SETTINGS_PATH
    raw: dict[str, Any] = {}
    if os.path.isfile(target_path):
        try:
            with open(target_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                raw = loaded
        except (OSError, json.JSONDecodeError):
            raw = {}

    api_key, key_unavailable_reason = _resolve_api_key(raw)
    base_url = (
        str(raw.get("v1_base_url") or "").strip()
        or str(raw.get("greenpt_base_url") or "").strip()
        or os.getenv("V1_BASE_URL", "").strip()
        or os.getenv("CLOUD_BASE_URL", "").strip()
        or os.getenv("GREENPT_BASE_URL", "").strip()
        or DEFAULT_V1_BASE_URL
    ).rstrip("/")

    policy = (
        str(raw.get("routing_policy") or "").strip().lower()
        or os.getenv("SANCTUARY_ROUTING_POLICY", "auto").strip().lower()
    )
    if policy not in VALID_ROUTING_POLICIES:
        policy = "auto"

    provider = detect_v1_provider(base_url)

    default_model = (
        str(raw.get("sebile_model") or raw.get("v1_default_model") or "").strip()
        or os.getenv("SEBILE_MODEL", "").strip()
        or os.getenv("V1_DEFAULT_MODEL", "").strip()
        or DEEP_CLOUD_MODEL
    )
    if provider == "inference_coop" and default_model == DEEP_CLOUD_MODEL:
        if policy == "private_tee":
            default_model = "glm-tee"
        elif policy == "sovereign_zdr":
            default_model = "regolo/apertus-70b"
        else:
            default_model = "greenpt/glm-5.3"

    fast_model = (
        str(raw.get("cloud_fast_model") or "").strip()
        or os.getenv("CLOUD_FAST_MODEL", "").strip()
    )
    vision_model = (
        str(raw.get("cloud_vision_model") or "").strip()
        or os.getenv("CLOUD_VISION_MODEL", "").strip()
    )
    private_model = (
        str(raw.get("cloud_private_model") or "").strip()
        or os.getenv("CLOUD_PRIVATE_MODEL", "").strip()
    )
    checkpoint_model = (
        str(raw.get("v1_checkpoint_model") or "").strip()
        or str(raw.get("cloud_checkpoint_model") or "").strip()
        or os.getenv("V1_CHECKPOINT_MODEL", "").strip()
        or os.getenv("CLOUD_CHECKPOINT_MODEL", "").strip()
    )
    image_model = (
        str(raw.get("v1_image_model") or "").strip()
        or str(raw.get("cloud_image_model") or "").strip()
        or os.getenv("V1_IMAGE_MODEL", "").strip()
        or os.getenv("CLOUD_IMAGE_MODEL", "").strip()
    )

    def _int_setting(keys: tuple[str, ...], env_keys: tuple[str, ...], default: int, minimum: int) -> tuple[int, bool]:
        raw_val: Any = None
        for k in keys:
            cand = raw.get(k)
            if cand not in (None, ""):
                raw_val = cand
                break
        if raw_val in (None, ""):
            for ek in env_keys:
                cand = os.getenv(ek, "").strip()
                if cand:
                    raw_val = cand
                    break
        if raw_val not in (None, ""):
            try:
                parsed = int(str(raw_val).strip())
                if parsed >= minimum:
                    return parsed, True
            except (TypeError, ValueError):
                pass
        return default, False

    context_tokens, context_tokens_explicit = _int_setting(
        ("v1_context_tokens", "cloud_context_tokens"),
        ("V1_CONTEXT_TOKENS", "CLOUD_CONTEXT_TOKENS"),
        262144,
        32768,
    )
    max_output_tokens, max_output_tokens_explicit = _int_setting(
        ("v1_max_output_tokens", "cloud_max_output_tokens"),
        ("V1_MAX_OUTPUT_TOKENS", "CLOUD_MAX_OUTPUT_TOKENS"),
        65536,
        4096,
    )

    return {
        "api_key": api_key,
        "key_unavailable_reason": key_unavailable_reason,
        "base_url": base_url,
        "provider": provider,
        "routing_policy": policy,
        "default_model": default_model,
        "fast_model": fast_model,
        "vision_model": vision_model,
        "private_model": private_model,
        "checkpoint_model": checkpoint_model,
        "image_model": image_model,
        "context_tokens": context_tokens,
        "context_tokens_explicit": context_tokens_explicit,
        "max_output_tokens": max_output_tokens,
        "max_output_tokens_explicit": max_output_tokens_explicit,
    }


def _normalize_v1_base_url(raw_url: str) -> str:
    clean = (raw_url or "").strip().rstrip("/")
    if not clean:
        return ""
    parsed = urlparse(clean)
    path = (parsed.path or "").rstrip("/")
    if path.endswith("/chat/completions"):
        clean = clean[: -len("/chat/completions")].rstrip("/")
        path = (urlparse(clean).path or "").rstrip("/")
    if not path:
        return f"{clean}/v1"
    return clean


def resolve_local_v1_base_url() -> str:
    """Resolve the local llama-server OpenAI-compatible `/v1` base URL."""
    raw = os.getenv("LOCAL_SERVER_URL", "").strip()
    if not raw:
        try:
            from shell.modules import shell_kernel

            raw = str(shell_kernel.call_capability("llm.default_local_server_url", default="") or "").strip()
        except Exception:
            raw = ""
    return _normalize_v1_base_url(raw or "http://127.0.0.1:8080/v1")


def is_local_endpoint(base_url: str) -> bool:
    host = (urlparse(base_url or "").hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "0.0.0.0", "::1")


def detect_v1_provider(base_url: str | None = None) -> str:
    """Identify the configured OpenAI-compatible `/v1` provider family by hostname."""
    if base_url is None:
        base_url = get_v1_settings()["base_url"]
    host = (urlparse(base_url or "").hostname or "").lower()
    if host in ("127.0.0.1", "localhost", "0.0.0.0", "::1"):
        return "local"
    if host == "greenpt.ai" or host.endswith(".greenpt.ai"):
        return "greenpt"
    if host == "inference.coop" or host.endswith(".inference.coop"):
        return "inference_coop"
    if host == "tinfoil.sh" or host.endswith(".tinfoil.sh"):
        return "tinfoil"
    if host == "regolo.ai" or host.endswith(".regolo.ai"):
        return "regolo"
    return "custom"


def supports_coop_extensions(base_url: str | None = None) -> bool:
    """Return True if `base_url` exposes EU cooperative `/v1/tools/*`, `/v1/rerank`, and `/v1/skills` extensions."""
    url = base_url if base_url is not None else get_v1_settings()["base_url"]
    host = (urlparse(url or "").hostname or "").lower()
    return host in ("greenpt.ai", "api.greenpt.ai", "api.eu.greenpt.ai")


def is_quota_exhausted(api_key: str | None = None) -> bool:
    cfg = get_v1_settings()
    fp = _key_fingerprint(api_key if api_key is not None else cfg.get("api_key", ""))
    with _STATE_LOCK:
        if not _quota_exhausted_until:
            return False
        if fp != _quota_exhausted_key_fp or time.monotonic() >= _quota_exhausted_until:
            return False
        return True


def mark_quota_exhausted(api_key: str | None = None, cooldown: float = _QUOTA_COOLDOWN_SECONDS) -> None:
    cfg = get_v1_settings()
    fp = _key_fingerprint(api_key if api_key is not None else cfg.get("api_key", ""))
    with _STATE_LOCK:
        global _quota_exhausted_until, _quota_exhausted_key_fp
        _quota_exhausted_key_fp = fp
        _quota_exhausted_until = time.monotonic() + max(5.0, cooldown)


def clear_quota_cooldown() -> None:
    with _STATE_LOCK:
        global _quota_exhausted_until, _quota_exhausted_key_fp, _network_offline_until, _network_offline_host
        _quota_exhausted_until = 0.0
        _quota_exhausted_key_fp = ""
        _network_offline_until = 0.0
        _network_offline_host = ""
        _MODEL_INFO_CACHE.clear()


def invalidate_local_model_cache() -> None:
    with _STATE_LOCK:
        stale = [k for k in _MODEL_INFO_CACHE if is_local_endpoint(k)]
        for k in stale:
            _MODEL_INFO_CACHE.pop(k, None)


def mark_endpoint_unreachable(base_url: str | None = None, cooldown: float = _OFFLINE_COOLDOWN_SECONDS) -> None:
    url = base_url if base_url is not None else get_v1_settings()["base_url"]
    if is_local_endpoint(url):
        return
    host = (urlparse(url or "").hostname or "").lower()
    if not host:
        return
    with _STATE_LOCK:
        global _network_offline_until, _network_offline_host
        _network_offline_host = host
        _network_offline_until = time.monotonic() + max(5.0, cooldown)


def is_endpoint_unreachable(base_url: str | None = None) -> bool:
    url = base_url if base_url is not None else get_v1_settings()["base_url"]
    if is_local_endpoint(url):
        return False
    host = (urlparse(url or "").hostname or "").lower()
    with _STATE_LOCK:
        if not _network_offline_until or host != _network_offline_host:
            return False
        return time.monotonic() < _network_offline_until


def v1_unavailable_reason(require_coop_extensions: bool = False) -> str:
    """Return a short reason string if Cloud `/v1` is unavailable, or '' when ready."""
    cfg = get_v1_settings()
    if cfg["routing_policy"] == "local_only":
        return "routing_policy=local_only"
    if not cfg["api_key"] and not is_local_endpoint(cfg["base_url"]):
        return cfg["key_unavailable_reason"] or "no Cloud API key configured"
    if require_coop_extensions and not supports_coop_extensions(cfg["base_url"]):
        return "endpoint does not advertise cooperative /v1 extensions"
    if is_quota_exhausted(cfg["api_key"]):
        return "HTTP 402 / budget quota cooldown"
    if is_endpoint_unreachable(cfg["base_url"]):
        return "endpoint unreachable (offline cooldown)"
    return ""


def is_v1_enabled(require_coop_extensions: bool = False) -> bool:
    """Return True when `/v1` routing is permitted, configured, and not in 402 cooldown."""
    return not v1_unavailable_reason(require_coop_extensions)


def _auth_headers(api_key: str, json_body: bool = True) -> dict[str, str]:
    headers: dict[str, str] = {}
    if json_body:
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


_LITELLM_BUDGET_TOKENS = (
    "budget has been exceeded",
    "exceededbudget",
    "max_budget",
    "key budget",
    "team budget",
    "insufficient credits",
    "out of credits",
    "insufficient_quota",
)


def _check_quota_or_budget(resp: requests.Response, api_key: str) -> None:
    code = resp.status_code
    if code == 402:
        mark_quota_exhausted(api_key)
        raise V1QuotaError(f"HTTP 402: {resp.text[:240]}")
    if code in (400, 422, 429):
        body_low = (resp.text or "").lower()
        if any(tok in body_low for tok in _LITELLM_BUDGET_TOKENS):
            mark_quota_exhausted(api_key)
            raise V1QuotaError(f"HTTP {code} budget exhausted: {resp.text[:240]}")


def _first_positive_int(obj: dict[str, Any], keys: tuple[str, ...], minimum: int) -> int | None:
    sources = [obj]
    top = obj.get("top_provider")
    if isinstance(top, dict):
        sources.append(top)
    for src in sources:
        for key in keys:
            val = src.get(key)
            if val in (None, "", False):
                continue
            try:
                num = int(val)
                if num >= minimum:
                    return num
            except (TypeError, ValueError):
                continue
    return None


def _parse_v1_models_payload(body: Any) -> dict[str, dict[str, Any]]:
    rows = body.get("data") if isinstance(body, dict) else body
    fetched: dict[str, dict[str, Any]] = {}
    if not isinstance(rows, list):
        return fetched
    for item in rows:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("id") or "").strip()
        if not mid:
            continue
        ctx = _first_positive_int(
            item, ("context_length", "contextWindowTokens", "max_model_len", "context_window"), 4096
        )
        out_max = _first_positive_int(
            item, ("max_output_tokens", "maxOutputTokens", "max_completion_tokens"), 1024
        )
        uncapped = (
            ("maxOutputTokens" in item and item["maxOutputTokens"] is None)
            or ("max_output_tokens" in item and item["max_output_tokens"] is None)
        )
        params = item.get("supported_parameters")
        supports_re = ("reasoning_effort" in params) if isinstance(params, list) else None
        fetched[mid] = {
            "context_tokens": ctx,
            "max_output_tokens": out_max,
            "output_uncapped": uncapped,
            "supports_reasoning_effort": supports_re,
        }
    return fetched


def list_v1_models(force_refresh: bool = False, timeout: float = 5.0) -> dict[str, Any]:
    """Query the configured `/v1/models` endpoint (provider-agnostic) and return discovered model IDs."""
    cfg = get_v1_settings()
    base = cfg["base_url"]
    provider = cfg["provider"]
    if not base:
        return {"ok": False, "provider": provider, "base_url": base, "models": [], "error": "no /v1 base URL configured"}
    if not cfg["api_key"] and not is_local_endpoint(base):
        return {
            "ok": False,
            "provider": provider,
            "base_url": base,
            "models": [],
            "error": cfg["key_unavailable_reason"] or "no Cloud API key configured",
        }
    if force_refresh:
        with _STATE_LOCK:
            _MODEL_INFO_CACHE.pop(base, None)
    with _STATE_LOCK:
        cached = _MODEL_INFO_CACHE.get(base)
    if cached is not None and not force_refresh:
        return {"ok": True, "provider": provider, "base_url": base, "models": sorted(cached.keys())}

    try:
        resp = _http_get(f"{base}/models", headers=_auth_headers(cfg["api_key"]), timeout=timeout)
        _check_quota_or_budget(resp, cfg["api_key"])
        if resp.status_code != 200:
            return {
                "ok": False,
                "provider": provider,
                "base_url": base,
                "models": [],
                "error": f"HTTP {resp.status_code}: {resp.text[:160]}",
            }
        fetched = _parse_v1_models_payload(resp.json() if resp.content else {})
        with _STATE_LOCK:
            _MODEL_INFO_CACHE[base] = fetched
        return {"ok": True, "provider": provider, "base_url": base, "models": sorted(fetched.keys())}
    except V1QuotaError as exc:
        return {"ok": False, "provider": provider, "base_url": base, "models": [], "error": str(exc)}
    except Exception as exc:
        return {"ok": False, "provider": provider, "base_url": base, "models": [], "error": f"{type(exc).__name__}: {exc}"}


def _lookup_cached_model_entry(
    cached_models: dict[str, dict[str, Any]] | None,
    model_id: str,
    provider: str = "",
) -> dict[str, Any]:
    if not cached_models or not model_id:
        return {}
    clean = model_id.strip()
    if clean in cached_models:
        return cached_models[clean]
    bare = clean.split("/", 1)[-1] if "/" in clean else clean
    if bare in cached_models:
        return cached_models[bare]
    if provider and f"{provider}/{bare}" in cached_models:
        return cached_models[f"{provider}/{bare}"]
    low_clean = clean.lower()
    low_bare = bare.lower()
    for key, val in cached_models.items():
        k_low = key.lower()
        k_bare = k_low.split("/", 1)[-1] if "/" in k_low else k_low
        if k_low == low_clean or k_bare == low_bare:
            return val
    return {}


def get_v1_model_info(model: str) -> dict[str, Any]:
    """Return context_tokens, max_output_tokens, output_uncapped, and supports_reasoning_effort via `/v1/models` + `/v1/pricing`."""
    cfg = get_v1_settings()
    base = cfg["base_url"]
    model_id = (model or "").strip()

    with _STATE_LOCK:
        cached_models = _MODEL_INFO_CACHE.get(base)

    if cached_models is None and is_v1_enabled():
        fetched: dict[str, dict[str, Any]] = {}
        try:
            resp = _http_get(f"{base}/models", headers=_auth_headers(cfg["api_key"]), timeout=4.0)
            if resp.status_code == 200 and resp.content:
                fetched = _parse_v1_models_payload(resp.json())
        except Exception:
            pass

        if detect_v1_provider(base) == "greenpt" and (
            not fetched or any(v.get("context_tokens") is None for v in fetched.values())
        ):
            try:
                p_resp = _http_get(f"{base}/pricing", headers=_auth_headers(cfg["api_key"]), timeout=4.0)
                if p_resp.status_code == 200 and p_resp.content:
                    p_body = p_resp.json()
                    p_rows = p_body.get("data") if isinstance(p_body, dict) else p_body
                    if isinstance(p_rows, list):
                        has_models_filter = bool(fetched)
                        for p_item in p_rows:
                            if not isinstance(p_item, dict):
                                continue
                            mid = str(p_item.get("id") or "").strip()
                            if not mid or (has_models_filter and mid not in fetched):
                                continue
                            p_ctx = _first_positive_int(p_item, ("contextWindowTokens", "context_length"), 4096)
                            p_out = _first_positive_int(p_item, ("maxOutputTokens", "max_output_tokens"), 1024)
                            p_uncapped = "maxOutputTokens" in p_item and p_item["maxOutputTokens"] is None
                            cur = fetched.setdefault(
                                mid,
                                {
                                    "context_tokens": None,
                                    "max_output_tokens": None,
                                    "output_uncapped": False,
                                    "supports_reasoning_effort": None,
                                },
                            )
                            if cur["context_tokens"] is None and p_ctx is not None:
                                cur["context_tokens"] = p_ctx
                            if cur["max_output_tokens"] is None and p_out is not None:
                                cur["max_output_tokens"] = p_out
                            if cur["max_output_tokens"] is None and p_uncapped:
                                cur["output_uncapped"] = True
            except Exception:
                pass

        with _STATE_LOCK:
            _MODEL_INFO_CACHE[base] = fetched
            cached_models = fetched

    entry = _lookup_cached_model_entry(cached_models, model_id, cfg["provider"])
    ctx_tokens = (
        cfg["context_tokens"]
        if cfg["context_tokens_explicit"]
        else (entry.get("context_tokens") or cfg["context_tokens"])
    )
    output_uncapped = bool(entry.get("output_uncapped") and not cfg["max_output_tokens_explicit"])
    out_tokens = (
        cfg["max_output_tokens"]
        if cfg["max_output_tokens_explicit"]
        else (entry.get("max_output_tokens") or cfg["max_output_tokens"])
    )
    return {
        "context_tokens": int(ctx_tokens),
        "max_output_tokens": int(out_tokens),
        "output_uncapped": output_uncapped,
        "supports_reasoning_effort": entry.get("supports_reasoning_effort"),
    }


def normalize_skill_slug(name: str) -> str:
    raw = (name or "").strip().lower()
    out: list[str] = []
    prev_dash = False
    for ch in raw:
        if ch.isalnum() or ch in "_-":
            out.append(ch)
            prev_dash = False
        elif not prev_dash:
            out.append("-")
            prev_dash = True
    slug = "".join(out).strip("-_")
    return slug[:64] or "sanctuary-skill"


def websearch(
    query: str,
    count: int = 6,
    full_page_content: str | bool = "auto",
    timeout: float = 12.0,
) -> list[dict[str, str]]:
    """Query cooperative `/v1/tools/websearch`."""
    clean_q = (query or "").strip()
    if not clean_q:
        return []
    reason = v1_unavailable_reason(require_coop_extensions=True)
    if reason:
        raise RuntimeError(reason)

    cfg = get_v1_settings()
    resp = _http_post(
        f"{cfg['base_url']}/tools/websearch",
        headers=_auth_headers(cfg["api_key"]),
        json={
            "query": clean_q,
            "count": max(1, min(10, int(count))),
            "fullPageContent": full_page_content,
        },
        timeout=timeout,
    )
    _check_quota_or_budget(resp, cfg["api_key"])
    if resp.status_code != 200:
        raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")

    payload = resp.json() if resp.content else {}
    raw_items = (
        payload.get("results")
        or payload.get("web")
        or payload.get("data")
        or (payload if isinstance(payload, list) else [])
    )
    if isinstance(raw_items, dict):
        raw_items = raw_items.get("results") or []

    parsed: list[dict[str, str]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or item.get("link") or "").strip()
        if not url:
            continue
        title = str(item.get("title") or "Web Result").strip()
        passage = str(item.get("relevant_content") or "").strip()
        snippet = str(
            item.get("snippet") or item.get("description") or item.get("content") or ""
        ).strip()
        combined = f"{snippet}\n{passage}".strip() if (passage and snippet and passage != snippet) else (passage or snippet)
        parsed.append(
            {
                "title": title,
                "url": url,
                "content": combined[:2400],
                "source": "Cloud Search",
            }
        )
    return parsed


def scrape_markdown(url: str, timeout: float = 20.0) -> str:
    """Scrape clean Markdown from a JS/cookie-gated page via `/v1/tools/crawl/scrape`."""
    clean_url = (url or "").strip()
    if not clean_url or not is_v1_enabled(require_coop_extensions=True):
        return ""

    cfg = get_v1_settings()
    resp = _http_post(
        f"{cfg['base_url']}/tools/crawl/scrape",
        headers=_auth_headers(cfg["api_key"]),
        json={"url": clean_url, "format": "markdown"},
        timeout=timeout,
    )
    _check_quota_or_budget(resp, cfg["api_key"])
    if resp.status_code != 200:
        return ""

    data = resp.json() if resp.content else {}
    if not isinstance(data, dict):
        return ""
    nested = data.get("data") if isinstance(data.get("data"), dict) else {}
    text = (
        data.get("markdown")
        or data.get("content")
        or nested.get("markdown")
        or nested.get("content")
        or ""
    )
    return str(text).strip()


def convert_document(file_path: str, filename: str | None = None, timeout: float = 45.0) -> str:
    """Convert PDF/DOCX/PPTX/XLSX/image files to Markdown via Docling OCR `/v1/tools/documents/convert/file`."""
    if not file_path or not os.path.isfile(file_path) or not is_v1_enabled(require_coop_extensions=True):
        return ""

    cfg = get_v1_settings()
    fname = filename or os.path.basename(file_path)
    mime = mimetypes.guess_type(fname)[0] or "application/octet-stream"
    headers = _auth_headers(cfg["api_key"], json_body=False)
    endpoint = f"{cfg['base_url']}/tools/documents/convert/file"

    with open(file_path, "rb") as fp:
        resp = _http_post(
            endpoint,
            headers=headers,
            files={"files": (fname, fp, mime)},
            data={"to_formats": "md"},
            timeout=timeout,
        )
    _check_quota_or_budget(resp, cfg["api_key"])
    if resp.status_code != 200:
        return ""

    data = resp.json() if resp.content else {}
    if not isinstance(data, dict):
        return ""
    doc_obj = data.get("document") if isinstance(data.get("document"), dict) else {}
    text = (
        doc_obj.get("md_content")
        or data.get("md_content")
        or data.get("markdown")
        or data.get("text")
        or data.get("content")
        or ""
    )
    return str(text).strip()


def rerank(
    query: str,
    documents: list[str],
    top_n: int = 5,
    model: str = RERANK_MODEL,
    timeout: float = 8.0,
) -> list[tuple[int, float]]:
    """Rerank candidate chunks via `POST /v1/rerank`. Returns `[(index, score), ...]`."""
    if not query or len(documents) <= 1 or not is_v1_enabled(require_coop_extensions=True):
        return []

    cfg = get_v1_settings()
    resp = _http_post(
        f"{cfg['base_url']}/rerank",
        headers=_auth_headers(cfg["api_key"]),
        json={
            "model": model,
            "query": query,
            "documents": documents,
            "top_n": max(1, min(int(top_n), len(documents))),
        },
        timeout=timeout,
    )
    _check_quota_or_budget(resp, cfg["api_key"])
    if resp.status_code != 200:
        return []

    data = resp.json() if resp.content else {}
    items = data.get("results") or data.get("data") or []
    ranked: list[tuple[int, float]] = []
    for item in items:
        if not isinstance(item, dict) or "index" not in item:
            continue
        idx = int(item["index"])
        score = float(item.get("relevance_score", item.get("score", 0.0)))
        if 0 <= idx < len(documents):
            ranked.append((idx, score))
    ranked.sort(key=lambda pair: pair[1], reverse=True)
    return ranked


def _load_skill_sync_cache() -> dict[str, Any]:
    if not os.path.isfile(_SKILL_SYNC_CACHE_PATH):
        return {}
    try:
        with open(_SKILL_SYNC_CACHE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_skill_sync_cache(cache: dict[str, Any]) -> None:
    try:
        os.makedirs(os.path.dirname(_SKILL_SYNC_CACHE_PATH), exist_ok=True)
        tmp = f"{_SKILL_SYNC_CACHE_PATH}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cache, f, indent=2, ensure_ascii=False)
        os.replace(tmp, _SKILL_SYNC_CACHE_PATH)
    except OSError:
        pass


def format_skill_payload(record: dict[str, Any]) -> dict[str, str]:
    """Normalize a Sanctuary skill record into the `/v1/skills` schema."""
    slug = normalize_skill_slug(str(record.get("name") or "skill"))
    raw_title = str(record.get("title") or slug.replace("_", " ").replace("-", " ").title()).strip()
    raw_desc = str(record.get("description") or raw_title).strip()
    raw_instr = str(record.get("instruction_body") or record.get("instructions") or "").strip()
    return {
        "name": slug,
        "title": raw_title[:120],
        "description": raw_desc[:500],
        "instructions": raw_instr[:20000],
    }


def sync_skill(record: dict[str, Any], timeout: float = 10.0) -> str | None:
    """Ensure `record` is synced to `/v1/skills` and return its slug name."""
    if not is_v1_enabled(require_coop_extensions=True):
        return None

    payload = format_skill_payload(record)
    if not payload["instructions"]:
        return None

    cfg = get_v1_settings()
    cache_key = f"{cfg['base_url']}::{payload['name']}"
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()

    cache = _load_skill_sync_cache()
    cached_entry = cache.get(cache_key)
    if isinstance(cached_entry, dict) and cached_entry.get("sha256") == digest:
        return payload["name"]

    headers = _auth_headers(cfg["api_key"])
    base = cfg["base_url"]
    skill_id = cached_entry.get("id") if isinstance(cached_entry, dict) else None

    if not skill_id:
        list_resp = _http_get(f"{base}/skills", headers=headers, timeout=timeout)
        _check_quota_or_budget(list_resp, cfg["api_key"])
        if list_resp.status_code == 200:
            body = list_resp.json() if list_resp.content else {}
            skills_list = body.get("data") if isinstance(body, dict) else body
            if isinstance(skills_list, list):
                for existing in skills_list:
                    if isinstance(existing, dict) and existing.get("name") == payload["name"]:
                        skill_id = existing.get("id")
                        break

    if skill_id:
        resp = _http_patch(
            f"{base}/skills/{skill_id}",
            headers=headers,
            json=payload,
            timeout=timeout,
        )
    else:
        resp = _http_post(
            f"{base}/skills",
            headers=headers,
            json=payload,
            timeout=timeout,
        )
    _check_quota_or_budget(resp, cfg["api_key"])
    if resp.status_code not in (200, 201):
        return None

    res_json = resp.json() if resp.content else {}
    if isinstance(res_json, dict):
        skill_id = res_json.get("id") or (res_json.get("data") or {}).get("id") or skill_id

    cache[cache_key] = {"id": skill_id or payload["name"], "sha256": digest}
    _save_skill_sync_cache(cache)
    return payload["name"]


def resolve_v1_tier_model(tier: str = "fast", has_vision: bool = False, sensitive: bool = False) -> str:
    """Select the configured `/v1` model for a requested reasoning or privacy role."""
    cfg = get_v1_settings()
    preset = PROVIDER_ROLE_DEFAULTS.get(cfg["provider"], {})
    is_private = bool(sensitive or cfg["routing_policy"] == "private_tee")
    is_zdr = cfg["routing_policy"] == "sovereign_zdr"
    clean_tier = (tier or "fast").strip().lower()

    if has_vision or clean_tier in ("vision", "multimodal"):
        if is_private:
            return (
                cfg["vision_model"]
                or preset.get("private_vision")
                or preset.get("vision")
                or cfg["default_model"]
            )
        if is_zdr:
            return cfg["vision_model"] or preset.get("zdr_vision") or preset.get("vision") or cfg["default_model"]
        return cfg["vision_model"] or preset.get("vision") or cfg["default_model"]

    if is_private:
        if clean_tier == "fast":
            return cfg["private_model"] or preset.get("private_fast") or preset.get("private") or cfg["default_model"]
        return cfg["private_model"] or preset.get("private") or cfg["default_model"]

    if is_zdr:
        if clean_tier == "fast":
            return cfg["fast_model"] or preset.get("zdr_fast") or preset.get("zdr_deep") or cfg["default_model"]
        return preset.get("zdr_deep") or cfg["default_model"]

    if clean_tier in ("plan", "deep_plan", "deep_recovery"):
        return cfg["default_model"] or preset.get("deep") or DEEP_CLOUD_MODEL

    if cfg["routing_policy"] == "eco_flash" or clean_tier == "fast":
        return cfg["fast_model"] or preset.get("fast") or cfg["default_model"]

    if clean_tier in ("deep", "pro", "architect", "coding"):
        return cfg["default_model"] or preset.get("deep") or DEEP_CLOUD_MODEL

    return cfg["fast_model"] or preset.get("fast") or cfg["default_model"]


def supports_systemone(base_url: str | None = None) -> bool:
    """Return True when the endpoint exposes Metis `/v1/systemone` decision API."""
    return detect_v1_provider(base_url) in ("greenpt", "inference_coop")


def systemone_decide(
    state: str,
    questions: dict[str, dict[str, Any]],
    *,
    sensitive: bool = False,
    timeout: float = 6.0,
) -> dict[str, Any] | None:
    """Call `/v1/systemone` for calibrated non-prose decisions (Green/Auto routes only)."""
    if sensitive or not state or not questions or not is_v1_enabled(require_coop_extensions=False):
        return None
    cfg = get_v1_settings()
    if cfg["routing_policy"] in ("local_only", "private_tee", "sovereign_zdr"):
        return None
    if not supports_systemone(cfg["base_url"]):
        return None
    try:
        resp = _http_post(
            f"{cfg['base_url']}/systemone",
            headers=_auth_headers(cfg["api_key"]),
            json={"model": "metis", "state": str(state), "questions": questions},
            timeout=timeout,
        )
        _check_quota_or_budget(resp, cfg["api_key"])
        if resp.status_code != 200:
            return None
        return resp.json() if resp.content else None
    except V1QuotaError:
        raise
    except requests.ConnectionError:
        mark_endpoint_unreachable(cfg["base_url"])
        return None
    except Exception:
        return None


def generate_image(
    prompt: str,
    *,
    size: str = "1024x1024",
    model: str | None = None,
    timeout: float = 60.0,
) -> tuple[bytes, str, str]:
    """Generate a general non-portrait image via `POST /v1/images/generations`.

    Returns `(image_bytes, extension, model_used)`. Raises RuntimeError / V1QuotaError on failure.
    """
    clean_prompt = (prompt or "").strip()
    if not clean_prompt:
        raise ValueError("Image prompt is required.")
    reason = v1_unavailable_reason(require_coop_extensions=False)
    if reason:
        raise RuntimeError(f"/v1/images/generations unavailable ({reason})")

    cfg = get_v1_settings()
    preset = PROVIDER_ROLE_DEFAULTS.get(cfg["provider"], {})
    chosen_model = (model or "").strip() or cfg.get("image_model") or preset.get("image") or ""
    if not chosen_model:
        raise RuntimeError(
            f"No image model configured for {cfg['base_url']}. Set `cloud_image_model` in Settings (e.g. 'regolo/qwen-image')."
        )

    endpoint_url = f"{cfg['base_url']}/images/generations"
    try:
        resp = _http_post(
            endpoint_url,
            headers=_auth_headers(cfg["api_key"]),
            json={"model": chosen_model, "prompt": clean_prompt, "n": 1, "size": size},
            timeout=timeout,
        )
    except requests.ConnectionError as exc:
        mark_endpoint_unreachable(cfg["base_url"])
        raise RuntimeError(f"POST {endpoint_url} unreachable: {exc}") from exc

    _check_quota_or_budget(resp, cfg["api_key"])
    if resp.status_code != 200:
        raise RuntimeError(f"POST {endpoint_url} HTTP {resp.status_code} (model={chosen_model}): {resp.text[:300]}")

    body = resp.json() if resp.content else {}
    items = body.get("data") if isinstance(body, dict) else None
    if not isinstance(items, list) or not items or not isinstance(items[0], dict):
        raise RuntimeError(f"POST {endpoint_url} returned empty `data` payload.")

    first = items[0]
    b64_data = str(first.get("b64_json") or "").strip()
    if b64_data:
        raw_bytes = base64.b64decode(b64_data)
    elif first.get("url"):
        dl = _http_get(str(first["url"]), timeout=30.0)
        if dl.status_code != 200 or not dl.content:
            raise RuntimeError(f"Failed to fetch generated image URL (HTTP {dl.status_code}).")
        raw_bytes = dl.content
    else:
        raise RuntimeError(f"POST {endpoint_url} item contained neither `b64_json` nor `url`.")

    ext = ".png" if raw_bytes[:8] == b"\x89PNG\r\n\x1a\n" else (".webp" if raw_bytes[:4] == b"RIFF" else ".jpg")
    return raw_bytes, ext, chosen_model


_INT_TOOL_ARG_KEYS = frozenset({"start_line", "end_line", "timeout"})
_BOOL_TOOL_ARG_KEYS = frozenset({"overwrite", "case_sensitive"})


def _coerce_xml_arg(key: str, val: str) -> Any:
    trimmed = val.strip()
    if key in _INT_TOOL_ARG_KEYS:
        try:
            return int(trimmed)
        except ValueError:
            return val
    if key in _BOOL_TOOL_ARG_KEYS:
        low = trimmed.lower()
        if low == "true":
            return True
        if low == "false":
            return False
    return val


def _extract_xml_tool_calls(raw_content: str) -> tuple[str, list[dict[str, Any]], bool]:
    """Extract GLM `<tool_call>` blocks and strip any truncated unclosed `<tool_call>` tail (zero regex)."""
    text = str(raw_content or "")
    for stop_tok in ("<|observation|>", "<|user|>"):
        s_idx = text.find(stop_tok)
        if s_idx != -1:
            text = text[:s_idx]

    if "<tool_call>" not in text:
        return text.strip(), [], False

    out_parts: list[str] = []
    recovered: list[dict[str, Any]] = []
    truncated = False
    cursor = 0
    open_tag = "<tool_call>"
    close_tag = "</tool_call>"

    while cursor < len(text):
        start = text.find(open_tag, cursor)
        if start == -1:
            out_parts.append(text[cursor:])
            break
        out_parts.append(text[cursor:start])
        inner_start = start + len(open_tag)
        end = text.find(close_tag, inner_start)
        if end == -1:
            truncated = True
            break

        block = text[inner_start:end].strip()
        cursor = end + len(close_tag)

        if block.startswith("{"):
            try:
                obj = json.loads(block)
                if isinstance(obj, dict) and obj.get("name"):
                    args = obj.get("arguments")
                    recovered.append({
                        "id": f"xml_{len(recovered)}",
                        "name": str(obj["name"]).strip(),
                        "args": args if isinstance(args, dict) else {},
                    })
                    continue
            except json.JSONDecodeError:
                pass

        arg_pos = block.find("<arg_key>")
        fn_name = (block[:arg_pos] if arg_pos != -1 else block).strip()
        if fn_name:
            args_dict: dict[str, Any] = {}
            k_cursor = arg_pos if arg_pos != -1 else len(block)
            while k_cursor < len(block):
                ks = block.find("<arg_key>", k_cursor)
                if ks == -1:
                    break
                ke = block.find("</arg_key>", ks + 9)
                if ke == -1:
                    break
                key_name = block[ks + 9 : ke].strip()
                vs = block.find("<arg_value>", ke + 10)
                if vs == -1:
                    break
                ve = block.find("</arg_value>", vs + 11)
                if ve == -1:
                    break
                val_raw = block[vs + 11 : ve]
                if key_name:
                    args_dict[key_name] = _coerce_xml_arg(key_name, val_raw)
                k_cursor = ve + 12
            recovered.append({
                "id": f"xml_{len(recovered)}",
                "name": fn_name,
                "args": args_dict,
            })

    return "".join(out_parts).strip(), recovered, truncated


def _consume_sse_choices(
    resp: requests.Response,
    *,
    cancel_event: threading.Event | None = None,
) -> list[dict[str, Any]]:
    """Assemble OpenAI-style choices from a streaming `text/event-stream` response."""
    content_parts: list[str] = []
    tc_by_index: dict[int, dict[str, Any]] = {}
    finish_reason = ""
    had_reasoning = False
    usage_data: dict[str, Any] = {}

    try:
        resp.encoding = "utf-8"
    except Exception:
        pass

    for raw_line in resp.iter_lines(decode_unicode=False):
        if cancel_event is not None and cancel_event.is_set():
            finish_reason = "cancelled"
            break
        if raw_line is None:
            continue
        line = raw_line.decode("utf-8", errors="replace") if isinstance(raw_line, bytes) else str(raw_line)
        line = line.strip()
        if not line or not line.startswith("data:"):
            continue
        data_str = line[5:].strip()
        if data_str == "[DONE]":
            break
        try:
            chunk = json.loads(data_str)
        except json.JSONDecodeError:
            continue
        if not isinstance(chunk, dict):
            continue
        raw_chunk_usage = chunk.get("usage")
        if isinstance(raw_chunk_usage, dict) and raw_chunk_usage:
            usage_data = dict(raw_chunk_usage)
        choices = chunk.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            continue
        c0 = choices[0]
        if c0.get("finish_reason"):
            finish_reason = str(c0["finish_reason"])
        delta = c0.get("delta") or {}
        if not isinstance(delta, dict):
            continue
        if delta.get("reasoning_content") or delta.get("reasoning"):
            had_reasoning = True
        if delta.get("content"):
            content_parts.append(str(delta["content"]))
        for tc_delta in delta.get("tool_calls") or []:
            if not isinstance(tc_delta, dict):
                continue
            idx = int(tc_delta.get("index") or 0)
            entry = tc_by_index.setdefault(idx, {"id": "", "type": "function", "function": {"name": "", "arguments": []}})
            if tc_delta.get("id"):
                entry["id"] = str(tc_delta["id"])
            fn = tc_delta.get("function") or {}
            if isinstance(fn, dict):
                if fn.get("name"):
                    entry["function"]["name"] = str(fn["name"])
                if fn.get("arguments") is not None:
                    entry["function"]["arguments"].append(str(fn["arguments"]))

    assembled_tcs = [
        {
            "id": tc["id"],
            "type": "function",
            "function": {
                "name": tc["function"]["name"],
                "arguments": "".join(tc["function"]["arguments"]),
            },
        }
        for _, tc in sorted(tc_by_index.items())
    ]
    return [{
        "index": 0,
        "finish_reason": finish_reason,
        "had_reasoning": had_reasoning,
        "usage": usage_data,
        "message": {
            "role": "assistant",
            "content": "".join(content_parts),
            **({"tool_calls": assembled_tcs} if assembled_tcs else {}),
        },
    }]


def _estimate_messages_chars(messages: list[dict[str, Any]]) -> int:
    total = 0
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if isinstance(content, str):
            total += len(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict):
                    txt = part.get("text")
                    if isinstance(txt, str):
                        total += len(txt)
        tcs = msg.get("tool_calls")
        if isinstance(tcs, list) and tcs:
            try:
                total += len(json.dumps(tcs, ensure_ascii=False))
            except Exception:
                total += len(str(tcs))
    return total


def _normalize_step_usage(
    raw_usage: Any,
    messages: list[dict[str, Any]],
    content: str,
    tool_calls: list[dict[str, Any]],
) -> dict[str, int]:
    """Return integer token usage from endpoint metadata or deterministic char/4 fallback."""
    if isinstance(raw_usage, dict) and raw_usage:
        def _as_int(val: Any) -> int:
            try:
                return max(0, int(val))
            except (TypeError, ValueError):
                return 0

        prompt_tokens = _as_int(raw_usage.get("prompt_tokens") or raw_usage.get("input_tokens"))
        completion_tokens = _as_int(raw_usage.get("completion_tokens") or raw_usage.get("output_tokens"))
        total_tokens = _as_int(raw_usage.get("total_tokens"))
        if total_tokens <= 0:
            total_tokens = prompt_tokens + completion_tokens
        if total_tokens > 0:
            return {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
            }

    prompt_chars = _estimate_messages_chars(messages)
    comp_chars = len(content or "")
    if tool_calls:
        try:
            comp_chars += len(json.dumps(tool_calls, ensure_ascii=False))
        except Exception:
            comp_chars += len(str(tool_calls))
    p_est = max(1, (prompt_chars + 3) // 4) if messages else 0
    c_est = (comp_chars + 3) // 4
    return {
        "prompt_tokens": p_est,
        "completion_tokens": c_est,
        "total_tokens": p_est + c_est,
    }


def _discover_base_models(base_url: str, api_key: str) -> dict[str, dict[str, Any]]:
    with _STATE_LOCK:
        cached = _MODEL_INFO_CACHE.get(base_url)
    if cached is not None:
        return cached
    fetched: dict[str, dict[str, Any]] = {}
    try:
        resp = _http_get(f"{base_url}/models", headers=_auth_headers(api_key), timeout=3.0)
        if resp.status_code == 200 and resp.content:
            fetched = _parse_v1_models_payload(resp.json())
    except Exception:
        fetched = {}
    with _STATE_LOCK:
        _MODEL_INFO_CACHE[base_url] = fetched
    return fetched


def chat_completion_step(
    messages: list[dict[str, Any]],
    *,
    model: str | None = None,
    tier: str = "fast",
    temperature: float = 0.5,
    max_tokens: int = 0,
    skill_record: dict[str, Any] | None = None,
    sensitive: bool = False,
    tools: list[dict[str, Any]] | None = None,
    tool_choice: str = "auto",
    reasoning_effort: str | None = None,
    timeout: float = 60.0,
    base_url: str | None = None,
    api_key: str | None = None,
    logit_bias: dict[str, float] | None = None,
    cancel_event: threading.Event | None = None,
    on_response_open: Any = None,
) -> dict[str, Any]:
    """Execute a `/v1/chat/completions` step with SSE streaming, returning content, tool_calls, and token usage."""
    clean_tier = (tier or "fast").strip().lower()
    explicit_base = _normalize_v1_base_url(base_url) if base_url else ""
    empty_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    has_vision = any(
        isinstance(m.get("content"), list)
        and any(isinstance(part, dict) and part.get("type") == "image_url" for part in m["content"])
        for m in messages
        if isinstance(m, dict)
    )

    if not explicit_base and clean_tier != "local":
        if not is_v1_enabled(require_coop_extensions=False):
            return {
                "content": "",
                "tool_calls": [],
                "model": "",
                "truncated_tool_call": False,
                "finish_reason": "",
                "usage": empty_usage,
            }
        cfg = get_v1_settings()
        eff_base = cfg["base_url"]
        eff_key = cfg["api_key"] if api_key is None else api_key
        eff_provider = cfg["provider"]
        chosen_model = (model or "").strip() or resolve_v1_tier_model(
            tier=tier, has_vision=has_vision, sensitive=sensitive
        )
        model_info = get_v1_model_info(chosen_model)
    else:
        cfg = get_v1_settings()
        eff_base = explicit_base or resolve_local_v1_base_url()
        is_local = is_local_endpoint(eff_base)
        if api_key is not None:
            eff_key = api_key
        elif is_local:
            eff_key = os.getenv("LOCAL_SERVER_API_KEY", "").strip()
            if not eff_key and is_local_endpoint(cfg["base_url"]):
                eff_key = cfg["api_key"]
        else:
            eff_key = cfg["api_key"]

        if not is_local and not eff_key:
            return {
                "content": "",
                "tool_calls": [],
                "model": "",
                "truncated_tool_call": False,
                "finish_reason": "",
                "usage": empty_usage,
            }

        eff_provider = detect_v1_provider(eff_base)
        chosen_model = (model or "").strip()
        if (is_local or clean_tier == "local") and not explicit_base:
            from shell.modules import shell_kernel

            if not chosen_model or chosen_model in ("local-llm", "local-model"):
                try:
                    chosen_model = str(shell_kernel.call_capability("llm.loaded_model_name", default="") or "").strip()
                except Exception:
                    chosen_model = ""
                if not chosen_model:
                    chosen_model = os.getenv("LOCAL_MODEL_NAME", "").strip()
            start_llm = shell_kernel.get_capability("llm.start_llm")
            if start_llm is not None and not start_llm(chosen_model or None):
                raise RuntimeError(f"Local LLM server is offline or failed to start (model: {chosen_model or 'default'}).")
        discovered = _discover_base_models(eff_base, eff_key)
        if not chosen_model:
            if is_local or clean_tier == "local":
                chosen_model = next(iter(discovered.keys()), "local-model")
            else:
                chosen_model = resolve_v1_tier_model(
                    tier=tier, has_vision=has_vision, sensitive=sensitive
                ) or next(iter(discovered.keys()), DEEP_CLOUD_MODEL)
        entry = _lookup_cached_model_entry(discovered, chosen_model, eff_provider) or {}
        if is_local or clean_tier == "local":
            model_info = {
                "context_tokens": int(entry.get("context_tokens") or 32768),
                "max_output_tokens": int(entry.get("max_output_tokens") or 8192),
                "output_uncapped": bool(entry.get("output_uncapped")),
                "supports_reasoning_effort": entry.get("supports_reasoning_effort", False),
            }
        else:
            model_info = {
                "context_tokens": int(
                    cfg["context_tokens"]
                    if cfg["context_tokens_explicit"]
                    else (entry.get("context_tokens") or cfg["context_tokens"])
                ),
                "max_output_tokens": int(
                    cfg["max_output_tokens"]
                    if cfg["max_output_tokens_explicit"]
                    else (entry.get("max_output_tokens") or cfg["max_output_tokens"])
                ),
                "output_uncapped": bool(entry.get("output_uncapped") and not cfg["max_output_tokens_explicit"]),
                "supports_reasoning_effort": entry.get("supports_reasoning_effort"),
            }

    cap = model_info["max_output_tokens"]

    deep_tiers = ("plan", "deep_plan", "deep_recovery", "deep", "pro", "architect", "coding")
    is_deep_call = clean_tier in deep_tiers and "flash" not in chosen_model.lower()
    req_max = int(max_tokens or 0)
    if model_info.get("output_uncapped"):
        if req_max > 0:
            eff_max_tokens: int | None = req_max
        elif is_deep_call or tools:
            eff_max_tokens = None
        else:
            eff_max_tokens = 2048
    elif is_deep_call:
        eff_max_tokens = max(cap, req_max) if req_max > cap else cap
    elif tools:
        eff_max_tokens = min(cap, max(16384, req_max))
    else:
        eff_max_tokens = min(cap, max(2048, req_max))

    payload: dict[str, Any] = {
        "model": chosen_model,
        "messages": messages,
        "temperature": temperature,
        "stream": True,
    }
    if eff_max_tokens is not None:
        payload["max_tokens"] = eff_max_tokens
    supports_re = model_info["supports_reasoning_effort"]
    if not has_vision and (
        supports_re is True
        or (
            supports_re is None
            and eff_provider in ("greenpt", "inference_coop", "tinfoil")
            and any(k in chosen_model.lower() for k in ("glm", "deepseek"))
        )
    ):
        payload["reasoning_effort"] = (
            reasoning_effort.strip().lower()
            if reasoning_effort and reasoning_effort.strip()
            else ("medium" if is_deep_call else "low")
        )

    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = tool_choice

    if logit_bias and is_local_endpoint(eff_base):
        payload["logit_bias"] = logit_bias

    if skill_record and supports_coop_extensions(eff_base) and not sensitive and cfg["routing_policy"] != "private_tee":
        try:
            synced_slug = sync_skill(skill_record, timeout=6.0)
            if synced_slug:
                payload["skills"] = synced_slug
        except V1QuotaError:
            raise
        except Exception:
            pass

    endpoint_url = f"{eff_base}/chat/completions"
    body_usage: Any = None
    stream_attempts = len(_STREAM_RETRY_DELAYS) + 1
    for attempt in range(stream_attempts):
        if cancel_event is not None and cancel_event.is_set():
            return {
                "content": "",
                "tool_calls": [],
                "model": chosen_model,
                "had_reasoning": False,
                "truncated_tool_call": False,
                "finish_reason": "cancelled",
                "usage": empty_usage,
            }
        resp = None
        try:
            resp = _http_post(
                endpoint_url,
                headers=_auth_headers(eff_key),
                json=payload,
                stream=True,
                timeout=(30.0, max(60.0, float(timeout))),
            )
            if callable(on_response_open):
                try:
                    on_response_open(resp)
                except Exception:
                    pass
            if cancel_event is not None and cancel_event.is_set():
                try:
                    resp.close()
                except Exception:
                    pass
                return {
                    "content": "",
                    "tool_calls": [],
                    "model": chosen_model,
                    "had_reasoning": False,
                    "truncated_tool_call": False,
                    "finish_reason": "cancelled",
                    "usage": empty_usage,
                }
            _check_quota_or_budget(resp, eff_key)
            if resp.status_code != 200:
                raise RuntimeError(
                    f"POST {endpoint_url} HTTP {resp.status_code} (model={chosen_model}): {resp.text[:400]}"
                )

            raw_enc = getattr(resp, "encoding", None)
            if not raw_enc or str(raw_enc).lower() in ("iso-8859-1", "latin-1", "latin1"):
                try:
                    resp.encoding = "utf-8"
                except Exception:
                    pass

            ctype = str((getattr(resp, "headers", None) or {}).get("Content-Type") or "").lower()
            if ctype.startswith("text/event-stream"):
                choices = _consume_sse_choices(resp, cancel_event=cancel_event)
            else:
                body = resp.json() if resp.content else {}
                choices = body.get("choices") or []
                body_usage = body.get("usage")
            break
        except Exception as exc:
            if resp is not None:
                try:
                    resp.close()
                except Exception:
                    pass
            if cancel_event is not None and cancel_event.is_set():
                return {
                    "content": "",
                    "tool_calls": [],
                    "model": chosen_model,
                    "had_reasoning": False,
                    "truncated_tool_call": False,
                    "finish_reason": "cancelled",
                    "usage": empty_usage,
                }
            if not isinstance(
                exc,
                (
                    requests.exceptions.ChunkedEncodingError,
                    requests.exceptions.ConnectionError,
                    requests.exceptions.Timeout,
                ),
            ):
                raise
            if attempt >= stream_attempts - 1:
                mark_endpoint_unreachable(eff_base)
                raise RuntimeError(
                    f"POST {endpoint_url} failed after {stream_attempts} attempts: "
                    f"{type(exc).__name__}: {exc}"
                ) from exc
            time.sleep(_STREAM_RETRY_DELAYS[attempt])
        finally:
            if callable(on_response_open):
                try:
                    on_response_open(None)
                except Exception:
                    pass

    if not choices:
        return {
            "content": "",
            "tool_calls": [],
            "model": chosen_model,
            "had_reasoning": False,
            "truncated_tool_call": False,
            "finish_reason": "",
            "usage": _normalize_step_usage(body_usage, messages, "", []),
        }

    finish_reason = str(choices[0].get("finish_reason") or "").lower()
    raw_usage = choices[0].get("usage") or body_usage
    msg = choices[0].get("message") or {}
    had_reasoning = bool(
        choices[0].get("had_reasoning") or msg.get("reasoning_content") or msg.get("reasoning")
    )
    raw_content = str(msg.get("content") or "")
    content, xml_tcs, truncated_tool_call = _extract_xml_tool_calls(raw_content)

    parsed_tcs: list[dict[str, Any]] = []
    for raw_tc in msg.get("tool_calls") or []:
        if not isinstance(raw_tc, dict):
            continue
        fn = raw_tc.get("function") or {}
        fn_name = str(fn.get("name") or "").strip()
        if not fn_name:
            continue
        raw_args = fn.get("arguments")
        parse_error = ""
        if isinstance(raw_args, dict):
            parsed_args = raw_args
        elif isinstance(raw_args, str) and raw_args.strip():
            try:
                loaded = json.loads(raw_args)
                if isinstance(loaded, dict):
                    parsed_args = loaded
                else:
                    parsed_args = {}
                    parse_error = f"Expected JSON object arguments, got {type(loaded).__name__}"
            except json.JSONDecodeError as exc:
                parsed_args = {}
                parse_error = str(exc)
        else:
            parsed_args = {}

        if finish_reason == "length" and (
            (fn_name == "edit_file" and "replacement" not in parsed_args)
            or (fn_name == "write_file" and "content" not in parsed_args)
            or (fn_name == "apply_patch" and "patch" not in parsed_args)
            or bool(parse_error)
        ):
            truncated_tool_call = True
            continue

        tc_entry: dict[str, Any] = {
            "id": str(raw_tc.get("id") or ""),
            "name": fn_name,
            "args": parsed_args,
        }
        if parse_error:
            tc_entry["parse_error"] = parse_error
        parsed_tcs.append(tc_entry)

    if not parsed_tcs and xml_tcs:
        parsed_tcs = xml_tcs

    if finish_reason == "length" and not content and not parsed_tcs and not truncated_tool_call:
        if had_reasoning and tools:
            truncated_tool_call = True
        else:
            raise RuntimeError(
                f"Model '{chosen_model}' exhausted max_tokens={eff_max_tokens or 'uncapped'} before producing output (finish_reason=length)."
            )

    return {
        "content": content,
        "tool_calls": parsed_tcs,
        "model": chosen_model,
        "had_reasoning": had_reasoning,
        "truncated_tool_call": truncated_tool_call,
        "finish_reason": finish_reason,
        "usage": _normalize_step_usage(raw_usage, messages, raw_content, parsed_tcs),
    }


def chat_completion(
    messages: list[dict[str, Any]],
    *,
    model: str | None = None,
    tier: str = "fast",
    temperature: float = 0.5,
    max_tokens: int = 2048,
    skill_record: dict[str, Any] | None = None,
    sensitive: bool = False,
    timeout: float = 60.0,
) -> str:
    """Execute a `/v1/chat/completions` call and return the assistant text."""
    res = chat_completion_step(
        messages,
        model=model,
        tier=tier,
        temperature=temperature,
        max_tokens=max_tokens,
        skill_record=skill_record,
        sensitive=sensitive,
        timeout=timeout,
    )
    return str(res.get("content") or "")
