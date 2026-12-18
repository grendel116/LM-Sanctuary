"""Dedicated lightweight Actor SLM sidecar (llama-server :8082) for Oasis BehaviorPackages.

Reads ONLY public chara_card_v3 JSON + theme.json + live 3D perception and keeps a
transient in-RAM conversation ring buffer. Zero access to KDBX vault or session files.
"""

from __future__ import annotations

import atexit
from collections import deque
import json
import os
from pathlib import Path
import subprocess
import threading
import time
from typing import Any

import requests

from shell.paths import LLAMA_BIN_DIR, LLM_MODELS_DIR, SANCTUARY_DEFAULT_PROGRAMS_DIR, SANCTUARY_DIR, SANCTUARY_LOGS_DIR, SANCTUARY_PROGRAMS_DIR, SLM_MODELS_DIR

SERVER_EXE = LLAMA_BIN_DIR / ("llama-server.exe" if os.name == "nt" else "llama-server")


def _win_no_window_kwargs() -> dict[str, Any]:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}

SLM_PORT = int(os.getenv("OASIS_SLM_PORT", "8082"))
SLM_HOST = "127.0.0.1"
SLM_SERVER_URL = f"http://{SLM_HOST}:{SLM_PORT}"
# SLM_MODELS_DIR imported from shell.paths
# LLM_MODELS_DIR imported from shell.paths
MAX_SHARED_SLM_BYTES = 5_000_000_000  # Exclude large 27B chat models from SLM list

CURATED_SLM_MODELS: tuple[dict[str, Any], ...] = (
    {
        "id": "Qwen3-4B-Q4_K_M.gguf",
        "label": "Qwen3 4B Instruct (Q4_K_M · ~2.5 GB · Recommended)",
        "repo": "Qwen/Qwen3-4B-GGUF",
        "filename": "Qwen3-4B-Q4_K_M.gguf",
        "approx_mb": 2500,
    },
    {
        "id": "Qwen3-1.7B-Q4_K_M.gguf",
        "label": "Qwen3 1.7B Instruct (Q4_K_M · ~1.1 GB · Ultra-Fast)",
        "repo": "Qwen/Qwen3-1.7B-GGUF",
        "filename": "Qwen3-1.7B-Q4_K_M.gguf",
        "approx_mb": 1120,
    },
)

DEFAULT_THEME: dict[str, str] = {
    "primary_accent": "#A855F7",
    "program_bubble": "rgba(30, 27, 37, 0.85)",
    "action_color": "#c39de7",
    "primary_btn_text": "#ffffff",
}

DEFAULT_AUTO_SLM_MODEL_ID = os.getenv("OASIS_DEFAULT_SLM_MODEL", "Qwen3-4B-Q4_K_M.gguf")

_SLM_LOCK = threading.RLock()
_SLM_PROC: subprocess.Popen[bytes] | None = None
_ACTIVE_MODEL: str | None = None
_ACTIVE_CPU_ONLY: bool = False
_START_STATE_LOCK = threading.Lock()
_SLM_STARTING: bool = False
_LAST_START_ERROR: str | None = None
_TURNS_LOCK = threading.Lock()
_ACTOR_TURNS: dict[str, deque[dict[str, str]]] = {}
MAX_ACTOR_TURNS = 10
_DOWNLOAD_LOCK = threading.Lock()
_DOWNLOAD_STATE: dict[str, Any] = {
    "downloading": False,
    "model_id": None,
    "bytes_done": 0,
    "bytes_total": 0,
    "error": None,
}
_HTTP = requests.Session()


def _validate_slug(raw_id: str) -> str:
    cleaned = str(raw_id or "").strip()
    if not cleaned or not all(ch.isalnum() or ch in ("_", "-") for ch in cleaned):
        raise ValueError(f"Invalid card identifier: '{raw_id}'")
    return cleaned


def load_public_card_and_theme(card_id: str, user_name: str = "Visitor") -> tuple[dict[str, Any], dict[str, str]]:
    """Loads public chara_card_v3 JSON and theme.json without touching KDBX vault or sessions."""
    slug = _validate_slug(card_id)
    user_dir = Path(SANCTUARY_PROGRAMS_DIR) / slug
    builtin_card_dir = SANCTUARY_DEFAULT_PROGRAMS_DIR / slug
    card_path = user_dir / f"{slug}.json"
    if not card_path.is_file():
        card_path = builtin_card_dir / f"{slug}.json"
    theme_path = user_dir / "theme.json"
    if not theme_path.is_file():
        theme_path = builtin_card_dir / "theme.json"

    card_data: dict[str, Any] = {}
    if card_path.is_file():
        raw = json.loads(card_path.read_text(encoding="utf-8"))
        card_data = dict(raw.get("data") or raw)

    theme = dict(DEFAULT_THEME)
    if theme_path.is_file():
        t_raw = json.loads(theme_path.read_text(encoding="utf-8"))
        for k in ("primary_accent", "program_bubble", "action_color", "primary_btn_text"):
            if isinstance(t_raw.get(k), str) and t_raw[k].strip():
                theme[k] = t_raw[k].strip()

    char_name = str(card_data.get("name") or slug.title()).strip()

    def _sub(text: str) -> str:
        return (
            str(text or "")
            .replace("{{char}}", char_name)
            .replace("{{CHAR}}", char_name)
            .replace("{{user}}", user_name)
            .replace("{{USER}}", user_name)
            .strip()
        )

    card_out = {
        "card_id": slug,
        "name": char_name,
        "description": _sub(card_data.get("description", "")),
        "personality": _sub(card_data.get("personality", "")),
        "scenario": _sub(card_data.get("scenario", "")),
        "first_mes": _sub(card_data.get("first_mes", "")),
        "system_prompt": _sub(card_data.get("system_prompt", "")),
    }
    return card_out, theme


def list_available_slm_models() -> list[dict[str, Any]]:
    SLM_MODELS_DIR.mkdir(parents=True, exist_ok=True)
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for base, check_size in ((SLM_MODELS_DIR, False), (LLM_MODELS_DIR, True)):
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*.gguf")):
            if not p.is_file():
                continue
            sz = p.stat().st_size
            if check_size and sz > MAX_SHARED_SLM_BYTES:
                continue
            if p.name in seen:
                continue
            seen.add(p.name)
            found.append(
                {
                    "name": p.name,
                    "path": str(p),
                    "size_mb": round(sz / (1024 * 1024), 1),
                }
            )
    return found


def _resolve_model_path(model_name: str | None) -> Path:
    models = list_available_slm_models()
    if not models:
        raise FileNotFoundError(
            f"No SLM .gguf models found in {SLM_MODELS_DIR}. Download Qwen3-4B-Q4_K_M.gguf or Qwen3-1.7B-Q4_K_M.gguf first."
        )
    if not model_name:
        preferred = next((m for m in models if "4b" in m["name"].lower()), models[0])
        return Path(preferred["path"])
    for m in models:
        if m["name"] == model_name or m["path"] == model_name:
            return Path(m["path"])
    raise FileNotFoundError(f"SLM model '{model_name}' not found in {SLM_MODELS_DIR}")


def check_slm_health() -> bool:
    try:
        r = _HTTP.get(f"{SLM_SERVER_URL}/health", timeout=0.35)
        return r.status_code == 200
    except requests.RequestException:
        return False


def _resolve_slm_chat_endpoint() -> tuple[str | None, dict[str, str]]:
    if check_slm_health():
        return f"{SLM_SERVER_URL}/v1/chat/completions", {"Content-Type": "application/json"}
    return None, {}


def slm_status_dict() -> dict[str, Any]:
    with _SLM_LOCK:
        proc_alive = _SLM_PROC is not None and _SLM_PROC.poll() is None
        online = check_slm_health() if proc_alive or _ACTIVE_MODEL else check_slm_health()
        with _DOWNLOAD_LOCK:
            dl = dict(_DOWNLOAD_STATE)
        return {
            "ok": True,
            "online": online,
            "starting": _SLM_STARTING and not online,
            "last_error": _LAST_START_ERROR,
            "pid": _SLM_PROC.pid if proc_alive else None,
            "port": SLM_PORT,
            "url": SLM_SERVER_URL,
            "active_model": _ACTIVE_MODEL if online else None,
            "cpu_only": _ACTIVE_CPU_ONLY,
            "llama_server_ready": Path(SERVER_EXE).is_file(),
            "models_dir": str(SLM_MODELS_DIR),
            "available_models": list_available_slm_models(),
            "curated_downloads": list(CURATED_SLM_MODELS),
            "download": dl,
        }


def stop_slm_sidecar() -> dict[str, Any]:
    global _SLM_PROC, _ACTIVE_MODEL
    with _SLM_LOCK:
        if _SLM_PROC is not None and _SLM_PROC.poll() is None:
            _SLM_PROC.terminate()
            try:
                _SLM_PROC.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                _SLM_PROC.kill()
        _SLM_PROC = None
        _ACTIVE_MODEL = None
    return slm_status_dict()


atexit.register(stop_slm_sidecar)


def start_slm_sidecar(
    model_name: str | None = None,
    cpu_only: bool = False,
    ctx_size: int = 2048,
) -> dict[str, Any]:
    global _SLM_PROC, _ACTIVE_MODEL, _ACTIVE_CPU_ONLY
    if not Path(SERVER_EXE).is_file():
        raise FileNotFoundError(f"llama-server executable not found at {SERVER_EXE}")
    model_path = _resolve_model_path(model_name)

    with _SLM_LOCK:
        if (
            _SLM_PROC is not None
            and _SLM_PROC.poll() is None
            and _ACTIVE_MODEL == model_path.name
            and _ACTIVE_CPU_ONLY == bool(cpu_only)
            and check_slm_health()
        ):
            return slm_status_dict()

        stop_slm_sidecar()
        cmd = [
            str(SERVER_EXE),
            "-m",
            str(model_path),
            "--host",
            SLM_HOST,
            "--port",
            str(SLM_PORT),
            "-c",
            str(max(1024, min(4096, int(ctx_size)))),
            "-b",
            "256",
            "-ub",
            "256",
            "-np",
            "1",
            "-ctk",
            "q8_0",
            "-ctv",
            "q8_0",
            "--no-warmup",
            "--reasoning",
            "off",
            "--reasoning-budget",
            "0",
            "-ngl",
            "0" if cpu_only else "99",
        ]
        SLM_MODELS_DIR.mkdir(parents=True, exist_ok=True)
        log_path = SANCTUARY_LOGS_DIR / "oasis_slm_sidecar.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_f = log_path.open("wb")
        try:
            _SLM_PROC = subprocess.Popen(
                cmd,
                stdout=log_f,
                stderr=subprocess.STDOUT,
                **_win_no_window_kwargs(),
            )
        finally:
            log_f.close()

        _ACTIVE_MODEL = model_path.name
        _ACTIVE_CPU_ONLY = bool(cpu_only)

    deadline = time.monotonic() + 35.0
    while time.monotonic() < deadline:
        if _SLM_PROC is None or _SLM_PROC.poll() is not None:
            raise RuntimeError("Actor SLM llama-server exited during startup; check oasis_slm_sidecar.log")
        if check_slm_health():
            return slm_status_dict()
        time.sleep(0.25)
    raise TimeoutError(f"Timed out waiting for Actor SLM sidecar on port {SLM_PORT}")


def start_slm_download(model_id: str, auto_start_when_done: bool = False) -> dict[str, Any]:
    spec = next((m for m in CURATED_SLM_MODELS if m["id"] == model_id), None)
    if not spec:
        raise ValueError(f"Unknown curated SLM model '{model_id}'")

    with _DOWNLOAD_LOCK:
        if _DOWNLOAD_STATE.get("downloading"):
            return dict(_DOWNLOAD_STATE)
        _DOWNLOAD_STATE.update(
            {
                "downloading": True,
                "model_id": spec["id"],
                "bytes_done": 0,
                "bytes_total": 0,
                "error": None,
            }
        )

    def _worker() -> None:
        global _SLM_STARTING, _LAST_START_ERROR
        SLM_MODELS_DIR.mkdir(parents=True, exist_ok=True)
        dest = SLM_MODELS_DIR / spec["filename"]
        part = SLM_MODELS_DIR / f"{spec['filename']}.part"
        url = f"https://huggingface.co/{spec['repo']}/resolve/main/{spec['filename']}"
        downloaded_ok = False
        try:
            existing = part.stat().st_size if part.is_file() else 0
            req_headers = {"Range": f"bytes={existing}-"} if existing > 0 else {}
            with requests.get(url, headers=req_headers, stream=True, timeout=(10.0, 120.0)) as resp:
                resp.raise_for_status()
                is_resume = resp.status_code == 206 and existing > 0
                rem_len = int(resp.headers.get("content-length") or 0)
                total = (existing + rem_len) if is_resume else rem_len
                done = existing if is_resume else 0
                with _DOWNLOAD_LOCK:
                    _DOWNLOAD_STATE["bytes_total"] = total
                    _DOWNLOAD_STATE["bytes_done"] = done
                mode = "ab" if is_resume else "wb"
                with part.open(mode) as fh:
                    for chunk in resp.iter_content(chunk_size=1024 * 512):
                        if not chunk:
                            continue
                        fh.write(chunk)
                        done += len(chunk)
                        with _DOWNLOAD_LOCK:
                            _DOWNLOAD_STATE["bytes_done"] = done
            part.replace(dest)
            downloaded_ok = True
        except Exception as exc:
            with _DOWNLOAD_LOCK:
                _DOWNLOAD_STATE["error"] = str(exc)
        finally:
            with _DOWNLOAD_LOCK:
                _DOWNLOAD_STATE["downloading"] = False

        if downloaded_ok and auto_start_when_done and Path(SERVER_EXE).is_file():
            with _START_STATE_LOCK:
                _SLM_STARTING = True
                _LAST_START_ERROR = None
            try:
                start_slm_sidecar(model_name=spec["filename"])
            except Exception as exc:
                with _START_STATE_LOCK:
                    _LAST_START_ERROR = str(exc)
            finally:
                with _START_STATE_LOCK:
                    _SLM_STARTING = False

    threading.Thread(target=_worker, daemon=True).start()
    return dict(_DOWNLOAD_STATE)


def ensure_slm_sidecar_started_async(
    model_name: str | None = None,
    cpu_only: bool = False,
) -> dict[str, Any]:
    """Starts the Actor SLM sidecar in the background on game startup (downloading default SLM if absent)."""
    global _SLM_STARTING, _LAST_START_ERROR
    if check_slm_health():
        return {**slm_status_dict(), "auto_action": "already_online"}

    action = "boot"
    with _START_STATE_LOCK:
        if _SLM_STARTING:
            action = "starting"
        else:
            with _DOWNLOAD_LOCK:
                if _DOWNLOAD_STATE.get("downloading"):
                    action = "downloading"
            if action == "boot":
                if not Path(SERVER_EXE).is_file():
                    _LAST_START_ERROR = f"llama-server executable not found at {SERVER_EXE}"
                    action = "missing_binary"
                elif not list_available_slm_models():
                    action = "downloading_default"
                else:
                    _SLM_STARTING = True
                    _LAST_START_ERROR = None

    if action == "downloading_default":
        start_slm_download(DEFAULT_AUTO_SLM_MODEL_ID, auto_start_when_done=True)
    elif action == "boot":
        def _boot() -> None:
            global _SLM_STARTING, _LAST_START_ERROR
            try:
                start_slm_sidecar(model_name=model_name, cpu_only=cpu_only)
            except Exception as exc:
                with _START_STATE_LOCK:
                    _LAST_START_ERROR = str(exc)
            finally:
                with _START_STATE_LOCK:
                    _SLM_STARTING = False

        threading.Thread(target=_boot, daemon=True).start()
        action = "starting"

    return {**slm_status_dict(), "auto_action": action}


def clear_actor_turns(actor_id: str | None = None) -> None:
    with _TURNS_LOCK:
        if actor_id:
            _ACTOR_TURNS.pop(actor_id, None)
        else:
            _ACTOR_TURNS.clear()


_TYPOGRAPHY_TRANS = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201b": "'",
        "\u2032": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u201e": '"',
        "\u2033": '"',
        "\u2014": "-",
        "\u2013": "-",
        "\u2212": "-",
        "\u2026": "...",
        "\u00a0": " ",
        "\u2009": " ",
        "\u202f": " ",
    }
)


def _extract_spoken_only(raw: str) -> str:
    """Strips `*...*` roleplay narration spans and normalizes smart punctuation to ASCII."""
    text = str(raw or "").translate(_TYPOGRAPHY_TRANS).strip()
    out: list[str] = []
    in_narration = False
    for ch in text:
        if ch == "*":
            in_narration = not in_narration
            continue
        if not in_narration:
            out.append(ch)
    return " ".join("".join(out).split()).strip()


def _strip_think_prefix(text: str) -> str:
    s = str(text or "").strip()
    close_tag = "</think>"
    idx = s.find(close_tag)
    if idx >= 0:
        s = s[idx + len(close_tag) :].strip()
    return s


def _archive_world_lore_snippet(cell_id: str, principal: str, max_chars: int = 300) -> str:
    if not cell_id:
        return ""
    try:
        from shell.archive.graph import archive_graph
        from shell.archive.routes import _collect_all_entries

        if not archive_graph.entries:
            _collect_all_entries()

        candidates = (f"cell:{cell_id}", f"archive:oasis_form:{cell_id}", f"oasis_form:{cell_id}")
        seen: set[str] = set()
        parts: list[str] = []
        for target in candidates:
            res = archive_graph.neighbors(target, hops=1, principal=principal)
            for node in res.get("nodes") or ():
                nid = str(node.get("id") or "")
                if not nid or nid in seen or nid == target:
                    continue
                seen.add(nid)
                title = str(node.get("title") or nid).strip()
                summary = str(node.get("summary") or "").replace("\n", " ").strip()
                snippet = f"{title}: {summary}" if summary and summary != title else title
                if snippet:
                    parts.append(snippet)
        if not parts:
            return ""
        joined = "[World Lore] " + " | ".join(parts)
        if len(joined) > max_chars:
            joined = joined[: max_chars - 1].rstrip() + "…"
        return joined
    except Exception:
        return ""


def build_slm_messages(
    *,
    card: dict[str, Any] | None,
    inline_persona: str | None,
    actor_name: str | None,
    user_name: str,
    package_id: str,
    goal_directive: str,
    allowed_actions: list[str],
    action_priorities: dict[str, int] | None = None,
    perception: dict[str, Any],
    player_message: str | None,
    history: list[dict[str, str]],
    trigger: str = "periodic",
    world_lore: str = "",
) -> list[dict[str, str]]:
    name = (card or {}).get("name") or actor_name or "NPC"
    sys_parts = [f"You are {name} inside a 3D interactive world."]
    if card:
        if card.get("description"):
            sys_parts.append(f"Character: {card['description']}")
        if card.get("system_prompt"):
            sys_parts.append(f"Style: {card['system_prompt']}")
    elif inline_persona:
        sys_parts.append(f"Persona: {inline_persona}")

    priority_order = sorted(
        (action for action in allowed_actions if action in (action_priorities or {})),
        key=lambda action: (-int(action_priorities[action]), allowed_actions.index(action)),
    )
    priority_note = (
        f"Preference order when multiple actions fit: {json.dumps(priority_order)}. "
        "Treat this as a preference, not a requirement; follow the visitor's request and current situation."
        if priority_order
        else ""
    )
    sys_parts.append(
        f"Active BehaviorPackage ({package_id}): {goal_directive}\n"
        f"Pick one action strictly from {json.dumps(allowed_actions)}. {priority_note}\n"
        f"The speaking user is {user_name}. Stay in character and answer {user_name}'s latest "
        "message directly before discussing anything else. Never copy, paraphrase, or reuse "
        "recent assistant wording. Do not repeat the same greeting or offer across turns. "
        "Use the current situation and nearby objects rather than generic filler. "
        "Use 1-2 short natural spoken sentences; no asterisks or stage directions. "
        'Respond with JSON only: {"action": string, "speech": string}. /no_think'
    )
    messages: list[dict[str, str]] = [{"role": "system", "content": "\n".join(sys_parts)}]
    for turn in history:
        messages.append(turn)

    user_ctx = f"Perception: {json.dumps(perception, separators=(',', ':'))}"
    if world_lore:
        user_ctx += f"\n{world_lore}"
    recent_speech = [
        str(turn.get("content") or "").strip()
        for turn in history
        if turn.get("role") == "assistant"
    ][-3:]
    if recent_speech:
        user_ctx += (
            "\nRecent assistant replies (do not repeat their wording or opening): "
            + json.dumps(recent_speech)
        )
    if player_message:
        user_ctx += (
            f"\n{user_name} says: {player_message}"
            "\nReply directly to Visitor in spoken words inside \"speech\". "
            "If Visitor asks what to do or for ideas, propose 1-2 concrete options "
            "from the \"actions\" list in Perception (by their human-readable label), "
            "or something visible in \"nearby\" — never just repeat Visitor's question."
        )
    elif trigger == "talk_open":
        user_ctx += "\nVisitor just stepped up to speak with you. Greet them warmly in 1-2 short spoken sentences inside \"speech\"."
    else:
        user_ctx += "\nDecide your action and brief remark if natural (or empty speech)."
    messages.append({"role": "user", "content": user_ctx})
    return messages


def _reconcile_action_with_speech(speech: str, action: str, allowed_actions: list[str]) -> str:
    """Promote a neutral 'stay' action when spoken text expresses clear physical intent."""
    if action not in ("stay", "core:act_stay"):
        return action
    low = (speech or "").lower()
    if any(k in low for k in ("cold", "brazier", "warm up", "warm my", "find warmth", "freezing", "chilly")):
        return _match_allowed_action("warm", allowed_actions, action)
    if any(k in low for k in ("let's dance", "let us dance", "join the dance", "join your dance", "i'll dance")):
        return _match_allowed_action("dance", allowed_actions, action)
    if any(k in low for k in ("i'll sit", "find a seat", "take a seat")):
        return _match_allowed_action("sit_near", allowed_actions, action)
    return action


def _match_allowed_action(raw_act: str, allowed_actions: list[str], default_action: str) -> str:
    act = raw_act.strip()
    if act in allowed_actions:
        return act
    norm = act.lower().replace(" ", "_").replace("-", "_")
    for candidate in allowed_actions:
        c_low = candidate.lower()
        tail = c_low.split(":", 1)[-1]
        short = tail[4:] if tail.startswith("act_") else tail
        if norm in (c_low, tail, short):
            return candidate
    return default_action


def _parse_slm_json_response(raw_content: str, allowed_actions: list[str], expect_speech: bool) -> tuple[str, str]:
    cleaned = _strip_think_prefix(raw_content)
    default_action = (
        "core:act_stay"
        if "core:act_stay" in allowed_actions
        else ("stay" if "stay" in allowed_actions else allowed_actions[0])
    )
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end > start:
        try:
            parsed = json.loads(cleaned[start : end + 1])
            if isinstance(parsed, dict):
                act = _match_allowed_action(
                    str(parsed.get("action") or default_action),
                    allowed_actions,
                    default_action,
                )
                spk = _extract_spoken_only(str(parsed.get("speech") or ""))
                act = _reconcile_action_with_speech(spk, act, allowed_actions)
                return act, spk
        except json.JSONDecodeError:
            pass
    if expect_speech:
        spk = _extract_spoken_only(cleaned)
        if spk and not spk.startswith("{"):
            return default_action, spk
    raise ValueError(f"Model did not return valid JSON action/speech: {cleaned[:160]}")


def decide_package_action(payload: dict[str, Any]) -> dict[str, Any]:
    actor_id = str(payload.get("actor_id") or "sebile_01").strip()
    actor_name = str(payload.get("actor_name") or "").strip() or None
    user_name = str(payload.get("user_name") or "Visitor").strip() or "Visitor"
    card_id = str(payload.get("card_id") or "").strip() or None
    inline_persona = str(payload.get("inline_persona") or "").strip() or None
    package_id = str(payload.get("package_id") or "default").strip()
    goal_directive = str(payload.get("goal_directive") or "Respond naturally.").strip()
    raw_allowed = payload.get("allowed_actions") or ["stay"]
    allowed_actions = [str(a).strip() for a in raw_allowed if str(a).strip()] or ["stay"]
    raw_priorities = payload.get("action_priorities")
    action_priorities = (
        {str(action): int(priority) for action, priority in raw_priorities.items()}
        if isinstance(raw_priorities, dict)
        else {}
    )
    perception = payload.get("perception") if isinstance(payload.get("perception"), dict) else {}
    player_message = str(payload.get("player_message") or "").strip() or None
    trigger = str(payload.get("trigger") or "periodic").strip()

    card: dict[str, Any] | None = None
    theme = dict(DEFAULT_THEME)
    if card_id:
        card, theme = load_public_card_and_theme(card_id)

    speaker_name = (card or {}).get("name") or actor_name or actor_id

    chat_url, chat_headers = _resolve_slm_chat_endpoint()
    if not chat_url and _SLM_STARTING and trigger in ("talk_open", "player_chat", "beckon"):
        wait_deadline = time.monotonic() + 12.0
        while _SLM_STARTING and time.monotonic() < wait_deadline:
            time.sleep(0.2)
            chat_url, chat_headers = _resolve_slm_chat_endpoint()
            if chat_url:
                break

    if not chat_url:
        default_action = allowed_actions[0] if "stay" not in allowed_actions else "stay"
        with _DOWNLOAD_LOCK:
            dl_now = dict(_DOWNLOAD_STATE)
        if dl_now.get("downloading"):
            total_b = max(1, int(dl_now.get("bytes_total") or 0))
            pct = int(min(99, (int(dl_now.get("bytes_done") or 0) * 100) // total_b)) if dl_now.get("bytes_total") else 0
            notice = f"Downloading {dl_now.get('model_id')} ({pct}%) — SLM starts automatically when ready."
        elif _SLM_STARTING:
            notice = "Actor SLM sidecar (:8082) is warming up..."
        elif _LAST_START_ERROR:
            notice = f"Actor SLM error: {_LAST_START_ERROR}"
        elif dl_now.get("error"):
            notice = f"SLM download error: {dl_now.get('error')}"
        else:
            notice = "Actor SLM offline — start or download an SLM in Oasis Builder."

        if trigger == "talk_open" and card and card.get("first_mes"):
            spk = _extract_spoken_only(card["first_mes"])
            return {
                "ok": True,
                "source": "card_fallback",
                "speaker": speaker_name,
                "theme": theme,
                "action": default_action,
                "speech": spk,
                "offline_notice": notice,
            }
        if trigger == "player_chat" and player_message:
            lower = player_message.lower()
            chosen = default_action
            intent_keywords = (
                (("couch", "lounge", "chair", "sofa"), "core:act_sit_chair"),
                (("pool", "edge", "ledge"), "core:act_sit_ledge"),
                (("water", "wade", "dip", "swim"), "core:act_wade"),
                (("warm", "fire", "brazier", "cold"), "core:act_warm"),
                (("roam", "walk", "stroll", "around"), "core:act_roam"),
                (("come", "here", "closer"), "core:act_come"),
            )
            for words, cand in intent_keywords:
                if cand in allowed_actions and any(w in lower for w in words):
                    chosen = cand
                    break
            return {
                "ok": True,
                "source": "offline_notice",
                "speaker": speaker_name,
                "theme": theme,
                "action": chosen,
                "speech": "",
                "offline_notice": notice,
            }
        return {
            "ok": True,
            "source": "offline_silent",
            "speaker": speaker_name,
            "theme": theme,
            "action": default_action,
            "speech": "",
            "offline_notice": notice if trigger in ("talk_open", "player_chat") else None,
        }

    with _TURNS_LOCK:
        hist_buf = _ACTOR_TURNS.setdefault(actor_id, deque(maxlen=MAX_ACTOR_TURNS))
        history = list(hist_buf)

    cell_id = str(perception.get("cell_id") or payload.get("cell_id") or "").strip()
    world_lore = _archive_world_lore_snippet(cell_id, f"program:{card_id or actor_id}")

    messages = build_slm_messages(
        card=card,
        inline_persona=inline_persona,
        actor_name=actor_name,
        user_name=user_name,
        package_id=package_id,
        goal_directive=goal_directive,
        allowed_actions=allowed_actions,
        action_priorities=action_priorities,
        perception=perception,
        player_message=player_message,
        history=history,
        trigger=trigger,
        world_lore=world_lore,
    )

    body: dict[str, Any] = {
        "messages": messages,
        "temperature": 0.82,
        "top_p": 0.92,
        "frequency_penalty": 0.35,
        "presence_penalty": 0.25,
        "max_tokens": 180,
        "chat_template_kwargs": {"enable_thinking": False},
        "response_format": {"type": "json_object"},
    }
    resp = _HTTP.post(chat_url, headers=chat_headers, json=body, timeout=22.0)
    if resp.status_code == 400:
        body.pop("response_format", None)
        resp = _HTTP.post(chat_url, headers=chat_headers, json=body, timeout=22.0)
    resp.raise_for_status()
    data = resp.json()
    if isinstance(data.get("error"), dict):
        raise requests.RequestException(str(data["error"].get("message") or "Actor SLM error"))
    raw_content = (
        ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "{}"
    )
    expect_speech = trigger in ("talk_open", "player_chat", "beckon")
    chosen_action, speech = _parse_slm_json_response(raw_content, allowed_actions, expect_speech)

    if player_message or speech:
        with _TURNS_LOCK:
            buf = _ACTOR_TURNS.setdefault(actor_id, deque(maxlen=MAX_ACTOR_TURNS))
            if player_message:
                buf.append({"role": "user", "content": player_message})
            if speech:
                buf.append({"role": "assistant", "content": speech})

    return {
        "ok": True,
        "source": "slm",
        "speaker": speaker_name,
        "theme": theme,
        "action": chosen_action,
        "speech": speech,
    }
