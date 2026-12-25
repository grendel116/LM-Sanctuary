import asyncio
import contextvars
import copy
import hashlib
import json
import os
import re
import threading
import time
import uuid
from collections.abc import Sequence
from pathlib import Path

# --- DEFINE GLOBALS FIRST BEFORE LOCAL IMPORTS ---
cancelled_sessions = set()
voice_call_sessions = set()

import httpx
from dotenv import load_dotenv

import sys

from shell.paths import SANCTUARY_DIR, SANCTUARY_PROGRAMS_DIR

project_root = SANCTUARY_DIR
PROGRAMS_DIR = SANCTUARY_PROGRAMS_DIR

# --- Active program/user/session settings (merged from sanctuary/runners/program.py) ---
# Ensure the parent directory is in sys.path so we can import variables package
PARENT_DIR = str(SANCTUARY_DIR)
if PARENT_DIR not in sys.path:
    sys.path.insert(0, PARENT_DIR)

_SETTINGS_LOCK = threading.RLock()
_settings_cache: dict | None = None
_settings_cached_path: str = ""
_settings_mtime: float = 0.0

def _get_settings_path() -> str:
    from sanctuary.variables.settings import PROJECT_SETTINGS_PATH
    return os.path.normpath(PROJECT_SETTINGS_PATH)

def _migrate_legacy_folders(data: dict) -> bool:
    """Remap pre-relocation <REPO_ROOT>/core/programs/<id> and <REPO_ROOT>/sanctuary/core/programs/<id> paths."""
    folders = data.get("folders")
    if not isinstance(folders, list) or not folders:
        return False
    repo_root = os.path.dirname(os.path.dirname(PARENT_DIR))
    legacy_prefixes = (
        os.path.normpath(os.path.join(os.path.dirname(PARENT_DIR), "core", "programs")),
        os.path.normpath(os.path.join(repo_root, "core", "programs")),
        os.path.normpath(os.path.join(repo_root, "sanctuary", "core", "programs")),
    )
    from sanctuary.variables.settings import PROGRAMS_DIR
    new_prefix = os.path.normpath(PROGRAMS_DIR)
    changed = False
    updated = []
    for entry in folders:
        if isinstance(entry, str):
            norm_entry = os.path.normpath(entry)
            norm_lower = norm_entry.lower()
            if not os.path.exists(norm_entry):
                remapped_match = None
                for legacy_prefix in legacy_prefixes:
                    legacy_lower = legacy_prefix.lower()
                    if norm_lower == legacy_lower or norm_lower.startswith(legacy_lower + os.sep):
                        rel = norm_entry[len(legacy_prefix):].lstrip("\\/")
                        cand = os.path.join(new_prefix, rel) if rel else new_prefix
                        if os.path.exists(cand):
                            remapped_match = cand
                            break
                if remapped_match is not None:
                    updated.append(remapped_match)
                    changed = True
                    continue
        updated.append(entry)
    if changed:
        data["folders"] = updated
    return changed


def _load_settings() -> dict:
    global _settings_cache, _settings_cached_path, _settings_mtime
    path = _get_settings_path()
    with _SETTINGS_LOCK:
        if os.path.exists(path):
            last_err: Exception | None = None
            for attempt in range(3):
                try:
                    mtime = os.path.getmtime(path)
                    if _settings_cache is not None and _settings_cached_path == path and mtime == _settings_mtime:
                        return dict(_settings_cache)
                    with open(path, "r", encoding="utf-8") as f:
                        loaded = json.load(f)
                    if _migrate_legacy_folders(loaded):
                        _save_settings(loaded)
                    else:
                        _settings_cache = dict(loaded)
                        _settings_cached_path = path
                        _settings_mtime = mtime
                    return dict(_settings_cache)
                except OSError as e:
                    last_err = e
                    if attempt < 2:
                        time.sleep(0.02)
                except Exception as e:
                    last_err = e
                    break
            if last_err is not None:
                print(f"Error loading project settings: {last_err}")
                if _settings_cache is not None and _settings_cached_path == path:
                    return dict(_settings_cache)
        return {}


def _save_settings(settings: dict):
    global _settings_cache, _settings_cached_path, _settings_mtime
    path = _get_settings_path()
    with _SETTINGS_LOCK:
        temp_path = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            with open(temp_path, "w", encoding="utf-8") as f:
                json.dump(settings, f, indent=2, ensure_ascii=False)
            for attempt in range(5):
                try:
                    os.replace(temp_path, path)
                    break
                except PermissionError:
                    if attempt == 4:
                        raise
                    time.sleep(0.02)
            _settings_cache = dict(settings)
            _settings_cached_path = path
            _settings_mtime = os.path.getmtime(path)
        except Exception as e:
            print(f"Error saving project settings: {e}")
        finally:
            try:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
            except OSError:
                pass

def _has_valid_program_files(folder_path: str, prog_id: str) -> bool:
    if not prog_id or not folder_path or not os.path.isdir(folder_path):
        return False
    if os.path.isfile(os.path.join(folder_path, f"{prog_id}.json")):
        return True
    try:
        return any(f.lower().endswith(".md") for f in os.listdir(folder_path))
    except OSError:
        return False

def _is_managed_program_dir(folder_path: str, programs_root: str) -> bool:
    if not folder_path or not programs_root:
        return False
    norm_folder = os.path.normcase(os.path.normpath(folder_path))
    norm_root = os.path.normcase(os.path.normpath(programs_root))
    return norm_folder == norm_root or norm_folder.startswith(norm_root + os.sep)


def get_active_program() -> str:
    # Determine active program from settings first
    settings = _load_settings()
    from sanctuary.variables.settings import PROGRAMS_DIR as programs_root
    active_prog = settings.get("active_program")
    if active_prog is None:
        # Fall back to environment variable when not yet configured
        active_prog = os.getenv("ACTIVE_PROGRAM") or ""

    target_folder = os.path.normpath(os.path.join(programs_root, active_prog)) if active_prog else ""
    if not _has_valid_program_files(target_folder, active_prog):
        fallback_prog = ""
        if os.path.isdir(programs_root):
            try:
                candidates = sorted(
                    d for d in os.listdir(programs_root)
                    if _has_valid_program_files(os.path.join(programs_root, d), d)
                )
                if "sebile" in candidates:
                    fallback_prog = "sebile"
                elif candidates:
                    fallback_prog = candidates[0]
            except OSError:
                fallback_prog = ""
        active_prog = fallback_prog
        target_folder = os.path.normpath(os.path.join(programs_root, active_prog)) if active_prog else ""

    # Set environment variable
    os.environ["ACTIVE_PROGRAM"] = active_prog

    # Ensure settings file is in sync without fabricating deleted folders
    current_folders = settings.get("folders", [])
    current_active = settings.get("active_program")

    needs_update = False
    if current_active != active_prog:
        needs_update = True
    if target_folder:
        first_folder = os.path.normpath(current_folders[0]) if current_folders else ""
        if not current_folders or (_is_managed_program_dir(first_folder, programs_root) and first_folder != target_folder):
            needs_update = True
    elif current_active not in ("", None):
        needs_update = True

    if needs_update:
        settings["active_program"] = active_prog
        if target_folder and (
            not current_folders
            or _is_managed_program_dir(current_folders[0], programs_root)
        ):
            extra_folders = [f for f in current_folders[1:] if os.path.normpath(f) != target_folder]
            settings["folders"] = [target_folder] + extra_folders
        _save_settings(settings)
        if active_prog:
            print(f"[Settings] Synced active program '{active_prog}' and folder '{settings.get('folders', [target_folder])[0]}' to project settings")

    return active_prog

def set_active_program(program_id: str):
    os.environ["ACTIVE_PROGRAM"] = program_id
    settings = _load_settings()
    settings["active_program"] = program_id
    from sanctuary.variables.settings import PROGRAMS_DIR as programs_root
    default_folder = os.path.normpath(os.path.join(programs_root, program_id))
    current_folders = settings.get("folders", [])
    if not current_folders or _is_managed_program_dir(current_folders[0], programs_root):
        extra_folders = [f for f in current_folders[1:] if os.path.normpath(f) != default_folder]
        settings["folders"] = [default_folder] + extra_folders
    _save_settings(settings)

def get_active_session() -> str:
    settings = _load_settings()
    return settings.get("active_session", "default")

def set_active_session(session_id: str):
    settings = _load_settings()
    settings["active_session"] = session_id
    _save_settings(settings)

def get_active_user() -> str:
    # Determine active user from settings first
    settings = _load_settings()
    active_usr = settings.get("active_user")
    if not active_usr:
        # Fall back to environment variable, then to default
        active_usr = os.getenv("ACTIVE_USER")
        if not active_usr:
            active_usr = "builder"

    # Set environment variable
    os.environ["ACTIVE_USER"] = active_usr

    # Ensure settings file is in sync
    current_active = settings.get("active_user")

    if current_active != active_usr:
        settings["active_user"] = active_usr
        _save_settings(settings)
        print(f"[Settings] Synced active user '{active_usr}' to project settings")

    return active_usr

def set_active_user(username: str):
    os.environ["ACTIVE_USER"] = username
    settings = _load_settings()
    settings["active_user"] = username
    _save_settings(settings)

def get_tts_voice() -> str:
    settings = _load_settings()
    active_program = settings.get("active_program")
    if active_program:
        program_voices = settings.get("program_voices", {})
        voice = program_voices.get(active_program)
        if voice:
            return voice
    voice = settings.get("tts_voice")
    if not voice:
        # Fall back to environment variable, then default
        voice = os.getenv("TTS_VOICE", "af_heart")
    return voice

def set_tts_voice_for_program(program_id: str, voice: str):
    settings = _load_settings()
    if "program_voices" not in settings:
        settings["program_voices"] = {}
    settings["program_voices"][program_id] = voice

    # Also sync global key and environment variable if this program is active
    if settings.get("active_program") == program_id:
        settings["tts_voice"] = voice
        os.environ["TTS_VOICE"] = voice

    _save_settings(settings)


# Local imports follow below...
import sanctuary.tools.tools as tools
from sanctuary.variables.settings import get_local_server_headers
from sanctuary.adapters.history_adapters import OsHistoryAdapter
from sanctuary.core.mood_inversion import get_directive, is_enabled, new_state, update_state
from sanctuary.utils.utils import (
    CHANNEL_TAG_RE,
    THINK_TAG_PATTERN as THINK_TAG_RE,
    _build_tool_calls_pair,
    _build_vector_query,
    _get_databank_contexts,
    _get_safe_local_path,
    _run_async_in_background_thread,
    is_real_user_msg,
    strip_story,
)
from sanctuary.utils.session_data import (
    delete_session_data,
    has_session_data,
    list_program_sessions,
    list_programs_with_sessions,
    read_session_data,
    write_session_data,
)

_ORIG_READ_SESSION_DATA = read_session_data
_ORIG_WRITE_SESSION_DATA = write_session_data

# Load environment configuration directly
for _candidate_env in (project_root.parent / ".env", project_root / ".env"):
    if _candidate_env.exists():
        load_dotenv(_candidate_env)
LOCAL_SERVER_URL = os.environ.get("LOCAL_SERVER_URL")

# --- PRE-COMPILED REGULAR EXPRESSIONS ---
MAX_IMAGES_PER_ROW = 2
MARKDOWN_MEDIA_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)")
IMAGE_EMBED_RE = re.compile(r"(?<!\!)(\[[^\]]*\]\(/images/(?:portraits|media|uploads)/[^)]+\))")
RAW_IMAGE_PATH_RE = re.compile(
    r"(?<![\([/])(/images/(?:portraits|media|uploads)/[a-zA-Z0-9_\-\.]+\.(?:png|jpg|jpeg|webp|gif|mp4|webm))"
)


def _clamp_markdown_images(text: str, max_images: int = MAX_IMAGES_PER_ROW) -> str:
    if not text:
        return text
    seen = 0

    def _keep_up_to_limit(match: re.Match) -> str:
        nonlocal seen
        seen += 1
        return match.group(0) if seen <= max_images else ""

    clamped = MARKDOWN_MEDIA_RE.sub(_keep_up_to_limit, text)
    return re.sub(r"\n{3,}", "\n\n", clamped).strip() if seen > max_images else text


def _media_url_pattern(path: str) -> str:
    """Regex for a stored media path together with any query string that trails it."""
    return re.escape(path.split("?", 1)[0]) + r"(?:\?[^)\s]*)?"


# --- PERSISTENT HTTP CLIENT POOL ---
_http_client: httpx.AsyncClient | None = None
_http_client_loop: asyncio.AbstractEventLoop | None = None

def get_http_client() -> httpx.AsyncClient:
    global _http_client, _http_client_loop
    try:
        current_loop = asyncio.get_running_loop()
    except RuntimeError:
        current_loop = None

    if (
        _http_client is None
        or _http_client.is_closed
        or _http_client_loop != current_loop
    ):
        _http_client = httpx.AsyncClient(
            limits=httpx.Limits(max_keepalive_connections=10, max_connections=20),
            timeout=httpx.Timeout(60.0, connect=10.0),
        )
        _http_client_loop = current_loop
    return _http_client


def detect_addressed_speaker(text: str, candidate_ids: list[str], exclude_id: str = None) -> str | None:
    """Detects if text explicitly addresses one of the candidate program IDs or names.
    Returns the first addressed candidate ID, or None.
    """
    if not text or not candidate_ids:
        return None
    from sanctuary.core.program_config import _load_card_data
    lower_text = text.lower()
    matches = []

    for pid in candidate_ids:
        if exclude_id and pid == exclude_id:
            continue
        c = _load_card_data(pid)
        name = (c.get("name") or pid).lower()

        # Check name boundary or @tag
        for pattern in (
            rf"@{re.escape(pid.lower())}\b",
            rf"@{re.escape(name)}\b",
            rf"\b{re.escape(name)}\b",
            rf"\b{re.escape(pid.lower())}\b"
        ):
            m = re.search(pattern, lower_text)
            if m:
                matches.append((m.start(), pid))
                break

    if matches:
        matches.sort(key=lambda x: x[0])
        return matches[0][1]
    return None

def clean_group_speaker_response(text: str, speaker_id: str = None, group_meta: dict = None) -> str:
    """Sanitizes LLM output in group sessions:
    - Strips leading speaker tags for the active speaker.
    - If the LLM mistakenly generated other characters before the active speaker's turn,
      extracts the active speaker's actual turn.
    - Truncates at the boundary where the LLM attempts to puppet another room participant.
    """
    if not text:
        return text

    from sanctuary.core.program_config import _load_card_data

    sp_name = ""
    if speaker_id:
        sp_card = _load_card_data(speaker_id)
        sp_name = (sp_card.get("name") if sp_card else speaker_id).strip()

    is_group = bool(group_meta and group_meta.get("is_group"))
    if not is_group:
        if sp_name:
            text = re.sub(rf"^(?:\[?{re.escape(sp_name)}\]?:?\s*)", "", text, flags=re.IGNORECASE).strip()
        return text

    all_ids = [group_meta.get("host_id")] + group_meta.get("guest_ids", [])
    other_names = []
    for pid in all_ids:
        if pid and pid != speaker_id:
            c = _load_card_data(pid)
            nm = (c.get("name") if c else pid).strip()
            if nm and nm not in other_names:
                other_names.append(nm)

    user_name = get_active_user().replace("_", " ").title().strip()
    if user_name and user_name not in other_names:
        other_names.append(user_name)

    # 1. If the generation started with another member (puppeting) but includes the active speaker later:
    if sp_name:
        speaker_split = re.split(rf"\n+\s*(?:\[{re.escape(sp_name)}\]:?|{re.escape(sp_name)}:\s*)", text, maxsplit=1, flags=re.IGNORECASE)
        if len(speaker_split) > 1:
            text = speaker_split[1].strip()

    # 2. Strip leading active speaker tag if present
    if sp_name:
        text = re.sub(rf"^(?:\[?{re.escape(sp_name)}\]?:?\s*)", "", text, flags=re.IGNORECASE).strip()

    # 3. Truncate at any point where another room member is puppeted
    if other_names:
        escaped_others = [re.escape(n) for n in other_names]
        puppet_regex = rf"\n+\s*(?:\[(?:{'|'.join(escaped_others)})\]:?|(?:{'|'.join(escaped_others)}):\s*)"
        text = re.split(puppet_regex, text, maxsplit=1, flags=re.IGNORECASE)[0].strip()

    return text


_SKIP_PREFETCH_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}
_SKIP_PREFETCH_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".mp4", ".webm", ".mp3", ".wav", ".pdf", ".ico")
_URL_DELIM_TRANS = str.maketrans({ch: " " for ch in "<>()\"'[]"})


def _extract_http_urls(text: str) -> list[str]:
    if not text:
        return []
    return [
        tok for tok in text.translate(_URL_DELIM_TRANS).split()
        if tok.startswith(("http://", "https://"))
    ]


def _score_turn_semantics(utterance: str) -> dict[str, float]:
    """Score an utterance against cached semantic pole exemplars using local CPU embeddings."""
    from sanctuary.core.transmission import score_utterance_pedals

    return score_utterance_pedals(utterance)


def _normalize_web_url(raw_url: str) -> str | None:
    if not raw_url:
        return None
    cleaned = str(raw_url).strip().rstrip(".,;:!?)]\"'")
    if not cleaned:
        return None
    from urllib.parse import urlparse
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or not host or host in _SKIP_PREFETCH_HOSTS:
        return None
    if parsed.path.lower().endswith(_SKIP_PREFETCH_EXTS):
        return None
    return cleaned


def _resolve_turn_webpage_urls(history: list, new_message_text: str, shared_post: dict | None = None) -> list[str]:
    """Extracts external webpage URLs from the current turn or recent history on webpage follow-ups."""
    candidates: list[str] = []
    if isinstance(shared_post, dict):
        if shared_post.get("post_type") == "link" or "[Shared webpage from" in (new_message_text or ""):
            for key in ("embed_url", "url"):
                if shared_post.get(key):
                    candidates.append(str(shared_post[key]))

    candidates.extend(_extract_http_urls(new_message_text or ""))

    if not candidates:
        scores = _score_turn_semantics(new_message_text or "")
        if scores.get("webpage_followup", 0.0) >= 0.45 and scores.get("webpage_followup", 0.0) > scores.get("casual", 0.0):
            inspected = 0
            for msg in reversed(history[:-1] if history else []):
                msg_id = str(msg.get("id") or "")
                if msg_id.startswith(("tool_", "itm_")):
                    continue
                inspected += 1
                sp = msg.get("shared_post")
                if isinstance(sp, dict):
                    for key in ("embed_url", "url"):
                        if sp.get(key):
                            candidates.append(str(sp[key]))
                candidates.extend(_extract_http_urls(str(msg.get("text") or "")))
                if candidates or inspected >= 8:
                    break

    urls: list[str] = []
    seen: set[str] = set()
    for raw in candidates:
        norm = _normalize_web_url(raw)
        if norm and norm not in seen:
            seen.add(norm)
            urls.append(norm)
            if len(urls) >= 2:
                break
    return urls


def _extract_user_utterance(new_message_text: str, shared_post: dict | None = None, history: list | None = None) -> str:
    """Return the user's own utterance, excluding quoted third-party shared post bodies."""
    text = (new_message_text or "").strip()
    if text.startswith(("[Shared post by ", "[Shared webpage from ", "[Shared Oasis Form: ")):
        if history and history[-1].get("role") == "user":
            note = history[-1].get("user_note")
            if note is not None:
                return str(note).strip()
        if isinstance(shared_post, dict) and shared_post.get("user_note"):
            return str(shared_post.get("user_note") or "").strip()
        if text.startswith("[Shared Oasis Form: ") and text.endswith("```"):
            return ""
        if "\n\n" in text:
            return text.split("\n\n")[-1].strip()
        return ""
    return text


def _is_hidden_turn_artifact(msg: dict) -> bool:
    if not isinstance(msg, dict):
        return False
    msg_id = str(msg.get("id") or "")
    text = str(msg.get("text") or "")
    return msg_id.startswith(("itm_", "tool_")) or text.startswith("[Tool Response from")


def prune_orphan_turn_artifacts(history: list, is_generating: bool = False) -> bool:
    """Remove contiguous itm_*/tool_* runs that lost their owning user or completing program message."""
    if not isinstance(history, list) or not history:
        return False

    drop_indices: set[int] = set()
    n = len(history)
    i = 0
    while i < n:
        if not _is_hidden_turn_artifact(history[i]):
            i += 1
            continue
        start = i
        while i < n and _is_hidden_turn_artifact(history[i]):
            i += 1
        end = i

        has_owner_user = (
            start > 0
            and isinstance(history[start - 1], dict)
            and history[start - 1].get("role") == "user"
            and not _is_hidden_turn_artifact(history[start - 1])
        )
        has_completing_program = (
            end < n
            and isinstance(history[end], dict)
            and history[end].get("role") == "program"
            and not _is_hidden_turn_artifact(history[end])
        )

        if not has_owner_user or (not is_generating and not has_completing_program):
            drop_indices.update(range(start, end))

    if not drop_indices:
        return False

    history[:] = [m for idx, m in enumerate(history) if idx not in drop_indices]
    return True


def _has_prior_turn_tool_error(history: list) -> bool:
    if not history:
        return False
    saw_current_user = False
    saw_clean_final = False
    for msg in reversed(history):
        msg_id = str(msg.get("id") or "")
        if not saw_current_user:
            if msg.get("role") == "user" and not msg_id.startswith("tool_"):
                saw_current_user = True
            continue
        if msg.get("role") == "user" and not msg_id.startswith("tool_"):
            break
        msg_text = str(msg.get("text") or "")
        if msg.get("role") == "program" and not msg_id.startswith("itm_"):
            if msg_text.strip() and not msg_text.startswith(("Error:", "[Tool Error]")):
                saw_clean_final = True
            elif msg_text.startswith(("Error:", "[Tool Error]")):
                return True
        if saw_clean_final:
            continue
        if msg_text.startswith(("Error:", "[Tool Error]")) or (
            "[Tool Response from " in msg_text and ("\nError:" in msg_text or "[Tool Error]" in msg_text)
        ):
            return True
        for tc in msg.get("tool_calls") or []:
            tc_out = str(tc.get("output") or tc.get("result") or "")
            if tc_out.startswith(("Error:", "[Tool Error]")):
                return True
    return False


_CODING_TOOL_NAMES = frozenset({
    "read_file",
    "write_file",
    "apply_patch",
    "run_command",
    "search_code",
    "forge_pack",
    "oasis_engine",
    "file_editor",
    "grep",
    "glob",
    "terminal",
    "task",
    "task_tracker",
    "invoke_skill",
    "update_plan_step",
})

_CODING_META_KEYS = (
    "last_coding_turn",
    "coding_preflight",
    "active_plan",
    "staged_plan",
    "proceed",
    "intent_chain",
)

_HARNESS_LOG_LOCK = threading.Lock()
from shell.paths import HARNESS_LOG_PATH as _INITIAL_HARNESS_LOG_PATH


def _write_harness_log(record: dict) -> None:
    """Append a structured JSONL telemetry/debug line to `data/sanctuary/logs/sanctuary_harness.log`."""
    from datetime import datetime
    from shell import paths as _spaths

    log_path = Path(_spaths.HARNESS_LOG_PATH)
    if "PYTEST_CURRENT_TEST" in os.environ and log_path == _INITIAL_HARNESS_LOG_PATH:
        return
    now_ts = int(time.time())
    iso_ts = datetime.now().astimezone().isoformat(timespec="seconds")
    payload = {"ts": now_ts, "iso_ts": iso_ts, **dict(record)}
    line = json.dumps(payload, ensure_ascii=False) + "\n"
    try:
        with _HARNESS_LOG_LOCK:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(line)
    except Exception:
        pass

def _snapshot_coding_meta(mem_meta: dict | None) -> dict:
    if not isinstance(mem_meta, dict):
        return {}
    return copy.deepcopy({k: mem_meta[k] for k in _CODING_META_KEYS if k in mem_meta})


def _restore_coding_meta(mem_meta: dict | None, snapshot: dict | None) -> None:
    if not isinstance(mem_meta, dict):
        return
    for k in _CODING_META_KEYS:
        mem_meta.pop(k, None)
    if isinstance(snapshot, dict):
        mem_meta.update(copy.deepcopy(snapshot))


def _visible_turn_messages(history: Sequence[dict]) -> list[dict]:
    return [
        m
        for m in (history or ())
        if isinstance(m, dict)
        and m.get("role") in ("user", "program")
        and not _is_hidden_turn_artifact(m)
        and not str(m.get("id") or "").startswith(("sys_", "port_", "quest_"))
    ]


def _has_prior_coding_turn(history: list) -> bool:
    """Return True if either of the last 2 non-greeting program turns used coding tools or proposed a plan."""
    if not history:
        return False
    inspected = 0
    seen_program = False
    for msg in reversed(history):
        if not isinstance(msg, dict):
            continue
        msg_id = str(msg.get("id") or "")
        if _is_hidden_turn_artifact(msg) or msg_id.startswith(("first_mes_", "sys_", "port_", "quest_")):
            continue
        role = msg.get("role")
        if role == "user":
            if seen_program:
                sp = msg.get("shared_post")
                if isinstance(sp, dict) and sp.get("network") == "oasis":
                    return True
                from sanctuary.core.transmission import has_explicit_local_path

                if has_explicit_local_path(str(msg.get("text") or "")):
                    return True
            continue
        if role != "program":
            continue
        seen_program = True
        inspected += 1
        for tc in msg.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            raw_name = str(tc.get("name") or "")
            clean_name = raw_name.removeprefix("sebile:").removeprefix("antigravity:")
            if clean_name in _CODING_TOOL_NAMES:
                return True
        if inspected >= 2:
            break
    return False


def _looks_like_file_path(raw_path: str) -> bool:
    p = str(raw_path or "").strip()
    if not p or p in (".", "./", ".\\", ".."):
        return False
    if os.path.isdir(p):
        return False
    base = p.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    return "." in base and not base.startswith(".")


def _extract_turn_coding_artifacts(tool_calls: list[dict]) -> tuple[list[str], list[str], list[str]]:
    """Return `(edited_files, read_files, oasis_forms)` extracted from Sebile tool call pairs."""
    edited: list[str] = []
    read: list[str] = []
    forms: list[str] = []
    seen_ed: set[str] = set()
    seen_rd: set[str] = set()
    seen_fm: set[str] = set()

    def _add(target: list[str], seen: set[str], val: str) -> None:
        s = str(val or "").strip()
        if s and s not in seen:
            seen.add(s)
            target.append(s)

    for tc in tool_calls or ():
        if not isinstance(tc, dict) or tc.get("type") == "response":
            continue
        raw_name = str(tc.get("name") or "")
        clean_name = raw_name.removeprefix("sebile:").removeprefix("antigravity:")
        args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
        if clean_name == "file_editor":
            cmd = str(args.get("command") or "").strip().lower()
            p = str(args.get("path") or "").strip()
            if _looks_like_file_path(p):
                if cmd in ("create", "str_replace", "insert"):
                    _add(edited, seen_ed, p)
                elif cmd == "view":
                    _add(read, seen_rd, p)
        elif clean_name == "read_file":
            p = str(args.get("path") or "").strip()
            if _looks_like_file_path(p):
                _add(read, seen_rd, p)
        elif clean_name == "write_file":
            p = str(args.get("path") or "").strip()
            if _looks_like_file_path(p):
                _add(edited, seen_ed, p)
        elif clean_name == "apply_patch":
            p = str(args.get("path") or "").strip()
            if _looks_like_file_path(p):
                _add(edited, seen_ed, p)
            for line in str(args.get("patch") or "").splitlines():
                cand = ""
                if line.startswith("+++ b/"):
                    cand = line[6:].strip()
                elif line.startswith("*** Update File: "):
                    cand = line[17:].strip()
                elif line.startswith("*** Add File: "):
                    cand = line[14:].strip()
                if _looks_like_file_path(cand):
                    _add(edited, seen_ed, cand)
        elif clean_name in ("terminal", "run_command", "oasis_engine"):
            cmd_text = (
                " ".join(str(x) for x in args.get("argv"))
                if isinstance(args.get("argv"), list)
                else str(args.get("command") or "")
            )
            if clean_name == "oasis_engine" or "oasis.cli" in cmd_text:
                tokens = cmd_text.replace("=", " ").split()
                for idx, tok in enumerate(tokens[:-1]):
                    val = tokens[idx + 1].strip("'\"")
                    if tok in ("--form", "--editor-id", "--form-id") and val:
                        _add(forms, seen_fm, val)
                    elif tok == "--glb" and _looks_like_file_path(val):
                        _add(edited, seen_ed, val)
                    elif tok == "--script" and _looks_like_file_path(val):
                        _add(read, seen_rd, val)
    return edited, read, forms


def _has_plan_command(text: str) -> bool:
    return bool(re.search(r"(?:^|\s)/plan(?=$|\s)", str(text or ""), re.IGNORECASE))


def _is_conversational_plan_approval(utterance: str) -> bool:
    clean = " ".join(str(utterance or "").strip().split())
    low = clean.lower()
    if not low or _has_plan_command(clean) or "?" in low or len(clean) > 140:
        return False
    if "[approved_sanctuary_plan]" in low:
        return True
    from sanctuary.core.transmission import score_utterance_pedals

    scores = score_utterance_pedals(clean)
    plan_score = float(scores.get("plan_approval", 0.0))
    if plan_score < 0.48:
        return False
    best_other = max((float(v) for k, v in scores.items() if k != "plan_approval"), default=0.0)
    return plan_score > best_other


def _assess_cloud_gear_escalation(
    history: list,
    new_message_text: str,
    shared_post: dict | None = None,
    has_active_research: bool = False,
) -> tuple[str | None, str]:
    """Assess whether the turn should automatically gear up to Cloud (`deep` or `fast`)."""
    from sanctuary.core.transmission import (
        TransmissionController,
        has_explicit_coding_action,
    )

    utterance = _extract_user_utterance(new_message_text, shared_post=shared_post, history=history)
    ctrl = TransmissionController(
        utterance=utterance,
        is_plan_turn=_has_plan_command(utterance),
        is_proceed_turn=_is_conversational_plan_approval(utterance),
        prior_tool_error=_has_prior_turn_tool_error(history),
        prior_coding_turn=_has_prior_coding_turn(history),
        has_active_research=has_active_research,
    )
    return ctrl.throttle_tier, ctrl.throttle_reason


class BaseProgramRunner:
    def __init__(self, app_name: str = "Sanctuary", program_id: str = None):
        self.app_name = app_name
        self.program_id = program_id or get_active_program()
        self._lock = threading.RLock()
        self.sessions_history: dict = {}
        self.sessions_inversion_state: dict = {}
        self.sessions_memory_state: dict = {}  # Tracks chapters and epic chronicles
        self.sessions_group_meta: dict = {}  # Tracks group session participants (host & guests)
        self.sessions_program: dict = {}  # Tracks program owner for each session
        self.generating_sessions: set[str] = set()
        self._generating_counts: dict[str, int] = {}
        self._memory_pipeline_sessions: set[str] = set()
        self._loaded_sessions: set[str] = set()
        self._sys_prompt_cache: dict[tuple, str] = {}

    def clear_cached_sessions(self):
        with self._lock:
            active_gen = set(getattr(self, "generating_sessions", set()))
            for store_name in (
                "sessions_history",
                "sessions_program",
                "sessions_inversion_state",
                "sessions_memory_state",
                "sessions_group_meta",
            ):
                store = getattr(self, store_name, None)
                if isinstance(store, dict):
                    for sid in list(store.keys()):
                        if sid not in active_gen:
                            store.pop(sid, None)
            loaded = getattr(self, "_loaded_sessions", None)
            if isinstance(loaded, set):
                loaded.intersection_update(active_gen)

    def flush_loaded_sessions(self):
        with self._lock:
            loaded = list(getattr(self, "_loaded_sessions", set()))
            for sid in loaded:
                if sid in self.sessions_history:
                    self._save_session_to_disk(sid)

    def mark_generating(self, session_id: str):
        with self._lock:
            self._generating_counts[session_id] = self._generating_counts.get(session_id, 0) + 1
            self.generating_sessions.add(session_id)

    def unmark_generating(self, session_id: str):
        with self._lock:
            count = self._generating_counts.get(session_id, 0) - 1
            if count <= 0:
                self._generating_counts.pop(session_id, None)
                self.generating_sessions.discard(session_id)
            else:
                self._generating_counts[session_id] = count

    def clear_generating(self, session_id: str):
        with self._lock:
            self._generating_counts.pop(session_id, None)
            self.generating_sessions.discard(session_id)

    def _upsert_history_message(self, session_id: str, msg: dict) -> dict:
        """Insert a message by unique ID, updating any existing entry in place."""
        with self._lock:
            history = self.sessions_history.setdefault(session_id, [])
            msg_id = msg.get("id")
            if msg_id:
                for idx, existing in enumerate(history):
                    if existing.get("id") == msg_id:
                        if isinstance(existing.get("shared_post"), dict) and "shared_post" not in msg:
                            msg["shared_post"] = copy.deepcopy(existing["shared_post"])
                        if "user_note" in existing and "user_note" not in msg:
                            msg["user_note"] = existing["user_note"]
                        history[idx] = msg
                        return msg
            history.append(msg)
            return msg

    def _ensure_session_loaded(self, session_id: str):
        with self._lock:
            if session_id not in self.sessions_history:
                self._load_session_from_disk(session_id)

    def _get_memory_meta(self, session_id: str) -> dict:
        """Helper to ensure session memory state exists."""
        if not hasattr(self, "sessions_memory_state"):
            self.sessions_memory_state = {}
        meta = self.sessions_memory_state.setdefault(
            session_id,
            {"recent_chapters": [], "epic_chronicle": "", "last_summarized_turn": 0}
        )
        meta.setdefault("recent_chapters", [])
        meta.setdefault("epic_chronicle", "")
        meta.setdefault("last_summarized_turn", 0)
        if len(meta["recent_chapters"]) > 2:
            meta["recent_chapters"] = meta["recent_chapters"][-2:]
        return meta

    async def _post_llm_request(
        self,
        url: str,
        payload: dict,
        headers: dict,
        timeout: float = 60.0,
        session_id: str | None = None,
    ) -> httpx.Response:
        """Send a request to the local LLM endpoint with cancellation support."""
        # Pre-flight check: ensure local LLM server is booted and ready before making requests
        from sanctuary.adapters.vram_orchestrator import start_llm_async
        target_model = payload.get("model")
        server_ready = await start_llm_async(target_model)
        if not server_ready:
            raise RuntimeError(f"Local LLM server is offline or failed to start (model: {target_model or 'default'}). Check logs/llama_server.log for details.")

        if session_id:
            from sanctuary.tools import tools as tools_mod

            with tools_mod.session_tool_calls_lock:
                harness_state = tools_mod.session_harness_states.get(session_id, {})
                show_model = (
                    harness_state.get("phase") in ("preflight", "coding")
                    and harness_state.get("state") in ("starting", "running", "settling")
                )
            if show_model:
                from sanctuary.runners.local_server import get_loaded_model_name

                _set_session_harness_model(session_id, get_loaded_model_name() or "")

        start_time = time.time()
        max_retry_time, retry_interval = 180.0, 2.0

        def _check_cancellation():
            if session_id and session_id in cancelled_sessions:
                cancelled_sessions.discard(session_id)
                print(f"[CANCEL] Aborting HTTP request for session {session_id}", flush=True)
                raise asyncio.CancelledError("Session cancelled by user request.")

        while True:
            _check_cancellation()

            try:
                client = get_http_client()
                if session_id:
                    post_task = asyncio.create_task(client.post(url, json=payload, headers=headers, timeout=timeout))
                    try:
                        while not post_task.done():
                            _check_cancellation()
                            await asyncio.wait({post_task}, timeout=0.25)
                        response = post_task.result()
                    except asyncio.CancelledError:
                        post_task.cancel()
                        raise
                else:
                    response = await client.post(url, json=payload, headers=headers, timeout=timeout)
                if response.status_code == 503:
                    if time.time() - start_time < max_retry_time:
                        print(f"[Local LLM] Server is loading model (503). Retrying in {retry_interval}s...", flush=True)
                        await asyncio.sleep(retry_interval)
                        continue

                if response.status_code == 500 and "image input is not supported" in response.text:
                    print("[Local LLM] Vision not supported by server. Converting payload to Image Scan tags and retrying...", flush=True)
                    from sanctuary.utils.utils import scan_and_tag_image
                    new_msgs = []
                    for m in payload.get("messages", []):
                        c = m.get("content")
                        if isinstance(c, list):
                            t_parts = []
                            for item in c:
                                if item.get("type") == "text":
                                    t_parts.append(item.get("text", ""))
                                elif item.get("type") == "image_url":
                                    t_parts.append(scan_and_tag_image(item.get("image_url", {}).get("url")))
                            m_copy = dict(m)
                            m_copy["content"] = "\n\n".join(t_parts).strip()
                            new_msgs.append(m_copy)
                        else:
                            new_msgs.append(m)
                    payload["messages"] = new_msgs
                    continue

                return response

            except httpx.TimeoutException:
                raise
            except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                from sanctuary.runners import local_server

                server_status = local_server.check_local_server_status()
                if (server_status == "starting" or not server_status) and (time.time() - start_time < max_retry_time):
                    print(f"[Local LLM] Waiting for local server to complete startup. Retrying in {retry_interval}s...", flush=True)
                    await asyncio.sleep(retry_interval)
                    continue
                raise e

    async def _run_llm_summary_task(self, prompt: str, active_model: str, err_msg: str) -> str:
        """Helper to post summary/distillation requests to the local engine and parse reasoning blocks out of responses."""
        payload = {
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.3,
            "max_tokens": 512,
            "cache_prompt": False,
        }

        target_model = active_model if (active_model and active_model != "local-llm") else os.getenv("LOCAL_MODEL_NAME")
        if target_model:
            payload["model"] = target_model

        try:
            response = await self._post_llm_request(LOCAL_SERVER_URL, payload, get_local_server_headers(), timeout=180.0)
            if response.status_code == 200:
                raw_text = response.json()["choices"][0]["message"].get("content", "").strip()
                return THINK_TAG_RE.sub("", raw_text).strip()

            print(f"Local server error: {response.status_code} - {response.text}", flush=True)
        except Exception as e:
            print(f"Error in summary generation task: {e}", flush=True)

        return err_msg

    @staticmethod
    def _parse_coding_preflight(text: str) -> dict | None:
        raw = THINK_TAG_RE.sub("", str(text or "")).strip()
        if not raw:
            return None
        if raw.startswith("```"):
            raw = raw.strip("`")
            raw = raw.split("\n", 1)[1] if "\n" in raw else raw
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            start = raw.find("{")
            end = raw.rfind("}")
            if start < 0 or end <= start:
                return None
            try:
                payload = json.loads(raw[start:end + 1])
            except json.JSONDecodeError:
                return None
        if not isinstance(payload, dict):
            return None
        completed = payload.get("completed")
        if isinstance(completed, list):
            payload["completed"] = "; ".join(
                str(item).strip() for item in completed if str(item).strip()
            )
        required = {
            "objective": str,
            "latest_direction": str,
            "completed": str,
            "next_action": str,
            "checklist": list,
            "implementation_required": bool,
        }
        if any(
            key not in payload or not isinstance(payload[key], expected)
            for key, expected in required.items()
        ):
            return None
        if not payload["objective"].strip() or not payload["next_action"].strip():
            return None
        return {
            "objective": payload["objective"].strip()[:700],
            "latest_direction": payload["latest_direction"].strip()[:700],
            "completed": payload["completed"].strip()[:1000],
            "next_action": payload["next_action"].strip()[:700],
            "checklist": [
                str(item).strip()[:240]
                for item in payload["checklist"]
                if str(item).strip()
            ][:8],
            "constraints": [
                str(item).strip()[:180]
                for item in (payload.get("constraints") or ())
                if str(item).strip()
            ][:8],
            "files": [
                str(item).strip()[:240]
                for item in (payload.get("files") or ())
                if str(item).strip()
            ][:12],
            "implementation_required": payload["implementation_required"],
        }

    async def _build_coding_preflight(
        self,
        *,
        session_id: str,
        history: Sequence[dict],
        memory_context: str,
        active_model: str,
        use_local: bool,
    ) -> dict:
        from sanctuary.core import program_config
        from shell import v1_client

        visible = [
            message
            for message in history
            if isinstance(message, dict)
            and message.get("role") in ("user", "program")
            and not str(message.get("id") or "").startswith(
                ("itm_", "tool_", "sys_", "port_", "quest_")
            )
            and str(message.get("technical_summary") or message.get("text") or "").strip()
        ][-12:]
        transcript = "\n\n".join(
            f"{'USER' if item.get('role') == 'user' else 'SEBILE'}: "
            + str(item.get("technical_summary") or item.get("text") or "").strip()[:1800]
            for item in visible
        )
        prompt = (
            "Prepare the coding handoff from the conversation. Respond in first-person character, "
            "but return only one valid JSON object with keys: objective, latest_direction, completed, "
            "next_action, checklist, constraints, files, implementation_required. "
            "The checklist is your own concise ordered plan for entering coding mode. "
            "`implementation_required` must be true when the next action changes source, tests, "
            "configuration, scripts, generated assets, or repository state. "
            "Only list paths in `files` that were explicitly named in the conversation; leave `files` as `[]` rather than guessing directory paths. "
            "Preserve the original implementation goal across vague follow-ups such as Continue.\n\n"
            f"RELATIONSHIP/MEMORY:\n{memory_context[:2400]}\n\n"
            f"RECENT CONVERSATION:\n{transcript}"
        )
        prev_ts = next((m.get("timestamp") for m in reversed(visible[:-1]) if m.get("timestamp")), None)
        persona = program_config.compile_runtime_instructions(
            getattr(self, "program_id", None),
            coding=False,
            previous_message_ts=prev_ts,
        )

        async def _request_local_preflight(repair_text: str = "") -> str:
            messages = [
                {"role": "system", "content": persona},
                {"role": "user", "content": prompt},
            ]
            if repair_text:
                messages = [
                    {
                        "role": "system",
                        "content": (
                            "Convert the supplied coding handoff into one valid JSON object. "
                            "Preserve its meaning. Return JSON only."
                        ),
                    },
                    {
                        "role": "user",
                        "content": (
                            "Repair this handoff into the required coding-preflight keys: "
                            "objective, latest_direction, completed, next_action, checklist, "
                            "constraints, files, implementation_required.\n\n"
                            f"{repair_text[:6000]}"
                        ),
                    },
                ]
            payload = {
                "messages": messages,
                "temperature": 0.2,
                "max_tokens": 900,
                "cache_prompt": False,
                "response_format": {"type": "json_object"},
            }
            target_model = _resolve_fallback_local_model()
            if (
                not target_model
                and active_model
                and active_model != "local-llm"
                and Path(active_model).suffix.lower() in (".gguf", ".bin")
            ):
                target_model = active_model
            if target_model:
                payload["model"] = target_model
            _set_session_harness_model(session_id, "")
            response = await self._post_llm_request(
                LOCAL_SERVER_URL,
                payload,
                get_local_server_headers(),
                timeout=120.0,
                session_id=session_id,
            )
            if response.status_code != 200:
                raise RuntimeError(
                    f"Coding preflight failed with local status {response.status_code}"
                )
            return str(
                response.json()["choices"][0]["message"].get("content") or ""
            )

        _set_session_harness_state(
            session_id,
            "starting",
            phase="preflight",
            model="",
            detail=(
                "Planning locally."
                if use_local
                else "Planning on cloud."
            ),
        )
        if use_local:
            raw = await _request_local_preflight()
        else:
            try:
                cloud_model = v1_client.resolve_v1_tier_model(tier="fast")
                _set_session_harness_model(session_id, cloud_model)
                result = await asyncio.get_running_loop().run_in_executor(
                    None,
                    lambda: v1_client.chat_completion_step(
                        [
                            {"role": "system", "content": persona},
                            {"role": "user", "content": prompt},
                        ],
                        tier="fast",
                        model=cloud_model,
                        max_tokens=700,
                        temperature=0.2,
                    ),
                )
                raw = str((result or {}).get("content") or "")
                parsed = self._parse_coding_preflight(raw)
                if parsed is None:
                    _set_session_harness_state(
                        session_id,
                        "starting",
                        phase="preflight",
                        detail="Formatting checklist.",
                    )
                    repaired = await _request_local_preflight(raw)
                    parsed = self._parse_coding_preflight(repaired)
                    if parsed is None:
                        raise RuntimeError("Coding preflight returned an invalid handoff object.")
                _set_session_harness_state(
                    session_id,
                    "starting",
                    phase="preflight",
                    detail="Checklist complete.",
                )
                return parsed
            except Exception as cloud_exc:
                print(
                    f"[Sebile] Cloud checklist unavailable ({type(cloud_exc).__name__}); "
                    "shifting the checklist to the local model.",
                    flush=True,
                )
                _set_session_harness_state(
                    session_id,
                    "starting",
                    phase="preflight",
                    detail="Cloud unavailable. Planning locally.",
                )
                try:
                    raw = await _request_local_preflight()
                except Exception as local_exc:
                    raise RuntimeError(
                        "Coding preflight failed on both cloud and local models."
                    ) from local_exc
        parsed = self._parse_coding_preflight(raw)
        if parsed is None:
            _set_session_harness_state(
                session_id,
                "starting",
                phase="preflight",
                detail="Formatting checklist.",
            )
            repaired = await _request_local_preflight(raw)
            parsed = self._parse_coding_preflight(repaired)
            if parsed is None:
                raise RuntimeError("Coding preflight returned an invalid handoff object.")
        _set_session_harness_state(
            session_id,
            "starting",
            phase="preflight",
            detail="Checklist complete.",
        )
        return parsed

    async def _render_coding_final_response(
        self,
        *,
        session_id: str,
        technical_summary: str,
        history: Sequence[dict],
        memory_context: str,
        active_model: str,
        adapter: object = None,
        sys_inst: str = "",
        rag_context: str = "",
        speaker_id: str | None = None,
        is_plan_turn: bool = False,
        verified_diff: str = "",
    ) -> str:
        from sanctuary.core import program_config

        facts = str(technical_summary or "").strip()
        if not facts:
            return ""
        prog_id = str(speaker_id or getattr(self, "program_id", None) or "").strip() or None
        visible = [
            message
            for message in history
            if isinstance(message, dict)
            and message.get("role") in ("user", "program")
            and not str(message.get("id") or "").startswith(("sys_", "itm_", "tool_", "port_"))
            and str(message.get("text") or "").strip()
        ][-6:]
        last_assistant_text = next(
            (str(m.get("text") or "").strip() for m in reversed(visible) if m.get("role") == "program"),
            "",
        )

        notes_block = ""
        try:
            from sanctuary.tools.journals import get_coding_notes

            notes = get_coding_notes(prog_id, session_id=session_id) if prog_id else []
            if notes:
                note_lines = [
                    f"- ({', '.join(n.get('keyphrases') or ())}): {str(n.get('content') or '').strip()}"
                    for n in notes[-8:]
                    if str(n.get("content") or "").strip()
                ]
                if note_lines:
                    notes_block = "\n".join(note_lines)[:2000]
        except Exception:
            notes_block = ""

        directive_parts: list[str] = []
        if notes_block:
            directive_parts.append(f"CODING NOTES:\n{notes_block}")
        if verified_diff:
            directive_parts.append(
                "VERIFIED WORKSPACE DIFF (ground truth of your actual edits — trust this over CODING RESULT or memory):\n"
                f"{verified_diff[:900]}"
            )
        elif not is_plan_turn:
            directive_parts.append(
                "VERIFIED WORKSPACE DIFF:\n(none — no files were modified in the workspace)"
            )
        directive_parts.append(f"CODING RESULT:\n{facts[:3600]}")
        if is_plan_turn:
            directive_parts.append(
                "Present your findings and proposed numbered steps in your normal conversational voice. "
                "Do NOT use fenced code blocks (no ```sanctuary-plan or ``` boxes); write clean conversational prose "
                "with a concise numbered step list, and ask if the user wants to adjust anything or go ahead."
            )
        else:
            directive_parts.append(
                "Present this completed coding result in your normal conversational voice. "
                "STRICT RULE: Only claim file edits, added code, or fixes that actually appear in VERIFIED WORKSPACE DIFF. "
                "If CODING RESULT or CODING NOTES mentions a change that is not in VERIFIED WORKSPACE DIFF (e.g., reverted or not applied), omit it completely. "
                "Preserve all verified technical facts accurately without repeating your previous message."
            )
        coding_directive = "\n\n".join(directive_parts)

        chat_messages: list[dict[str, Any]] | None = None
        if adapter is not None and hasattr(adapter, "get_openai_messages"):
            try:
                eff_sys = str(sys_inst or "").strip() or str(
                    self._get_system_instructions(session_id, speaker_id=speaker_id) or ""
                ).strip()
                adapter.speaker_id = speaker_id
                if hasattr(adapter, "_cached_post_injection"):
                    adapter._cached_post_injection = None
                chat_messages = adapter.get_openai_messages(
                    eff_sys,
                    rag_context,
                    memory_context=memory_context,
                    turn_directive=coding_directive,
                    cloud_gear=False,
                    coding_mode=False,
                )
            except Exception:
                chat_messages = None

        if not chat_messages:
            prev_ts = next((m.get("timestamp") for m in reversed(visible[:-1]) if m.get("timestamp")), None)
            persona = program_config.compile_runtime_instructions(
                prog_id,
                coding=False,
                previous_message_ts=prev_ts,
            )
            mem_txt = str(memory_context or "").strip()[:2400]
            sys_content = f"{persona}\n\n{mem_txt}".strip() if mem_txt else persona
            chat_messages = [{"role": "system", "content": sys_content}]
            prior_turns = visible[:-1] if (visible and visible[-1].get("role") == "user") else visible
            latest_user_text = (
                str(visible[-1].get("text") or "").strip()
                if (visible and visible[-1].get("role") == "user")
                else ""
            )
            for item in prior_turns:
                role = "user" if item.get("role") == "user" else "assistant"
                txt = str(item.get("text") or "").strip()[:1200]
                if not txt:
                    continue
                if chat_messages[-1]["role"] == role:
                    chat_messages[-1]["content"] += f"\n\n{txt}"
                else:
                    chat_messages.append({"role": role, "content": txt})
            final_user = f"{latest_user_text}\n\n{coding_directive}".strip() if latest_user_text else coding_directive
            if chat_messages[-1]["role"] == "user":
                chat_messages[-1]["content"] += f"\n\n{final_user}"
            else:
                chat_messages.append({"role": "user", "content": final_user})

        local_model = _resolve_fallback_local_model()
        if (
            not local_model
            and active_model
            and active_model != "local-llm"
            and Path(active_model).suffix.lower() in (".gguf", ".bin")
        ):
            local_model = active_model
        final_tool_schemas = get_tool_schemas(["add_journal_entry"])
        payload = {
            "messages": chat_messages,
            "temperature": 0.4,
            "max_tokens": 900,
            "cache_prompt": True,
        }
        if final_tool_schemas:
            payload["tools"] = final_tool_schemas
            payload["tool_choice"] = "auto"
        if local_model:
            payload["model"] = local_model
        _set_session_harness_state(
            session_id,
            "settling",
            phase="coding",
            detail="",
            model=local_model or active_model or "",
        )
        try:
            response = await self._post_llm_request(
                LOCAL_SERVER_URL,
                payload,
                get_local_server_headers(),
                timeout=120.0,
                session_id=session_id,
            )
            if response.status_code != 200:
                raise RuntimeError(
                    f"Final persona render failed with local status {response.status_code}"
                )
            choice_msg = response.json()["choices"][0]["message"]
            raw_tcs = choice_msg.get("tool_calls") or []
            if raw_tcs:
                final_ctx = ToolContext(
                    workdir=_runner_default_workdir(),
                    program_id=prog_id or "sebile",
                    session_id=session_id,
                    read_only=False,
                )
                chat_messages.append(
                    {
                        "role": "assistant",
                        "content": str(choice_msg.get("content") or ""),
                        "tool_calls": raw_tcs,
                    }
                )
                for tc in raw_tcs:
                    fn = tc.get("function") or {}
                    tc_name = str(fn.get("name") or "").strip()
                    try:
                        tc_args = json.loads(fn.get("arguments") or "{}")
                    except Exception:
                        tc_args = {}
                    out = execute_tool(
                        tc_name,
                        tc_args,
                        final_ctx,
                        allowed_tools=["add_journal_entry"],
                        catch_errors=True,
                    )
                    chat_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": str(tc.get("id") or "final_tc"),
                            "name": tc_name,
                            "content": str(out),
                        }
                    )
                payload.pop("tools", None)
                payload.pop("tool_choice", None)
                response = await self._post_llm_request(
                    LOCAL_SERVER_URL,
                    payload,
                    get_local_server_headers(),
                    timeout=120.0,
                    session_id=session_id,
                )
                if response.status_code != 200:
                    raise RuntimeError(
                        f"Final persona render follow-up failed with local status {response.status_code}"
                    )
                choice_msg = response.json()["choices"][0]["message"]
            rendered = re.sub(r"<tool_context>[\s\S]*?</tool_context>", "", str(choice_msg.get("content") or ""), flags=re.IGNORECASE).strip()
            cleaned = self._sanitize_thinking_tags(rendered) or facts
            if last_assistant_text and cleaned.strip() == last_assistant_text.strip():
                return facts
            return cleaned
        except Exception as exc:
            print(
                f"[Sebile] Final persona render unavailable ({type(exc).__name__}); "
                "preserving the technical result.",
                flush=True,
            )
            return facts

    async def _generate_local_summary(self, text_to_summarize: str, active_model: str, prior_memories: list | None = None) -> str:
        from sanctuary.core.program_config import get_program_name

        user_name = get_active_user().capitalize()
        try:
            program_name = get_program_name()
        except Exception:
            program_name = "Program"

        prompt_parts = [
            f"Summarize this new chat chapter for {user_name} and {program_name}.",
            "Keep only decisions, preferences, milestones, relationship changes, and project details.",
            "Write 2 concise sentences, under 300 characters. Do not repeat prior memories.\n",
        ]

        if prior_memories:
            prompt_parts.append("Excerpts of prior memory chapters:")
            prompt_parts.extend(prior_memories)
            prompt_parts.append("Ensure the new summary advances the timeline without repeating the prior memory chapters above.\n")

        prompt_parts.append(f"NEW CHAT HISTORY FOR INCREMENTAL SUMMARY (NEW CHAPTER):\n{text_to_summarize}\n")

        return await self._run_llm_summary_task(
            prompt="\n".join(prompt_parts),
            active_model=active_model,
            err_msg="Memory compaction summary generation failed due to connection error.",
        )

    async def _distill_epic_chronicle(self, text_to_distill: str, active_model: str, prior_epic: str = "") -> str:
        from sanctuary.core.program_config import get_program_name

        user_name = get_active_user().capitalize()
        try:
            program_name = get_program_name()
        except Exception:
            program_name = "Program"

        prompt_parts = [
            f"You are the memory chronicler for the ongoing interaction between {user_name} and {program_name}.",
            "Condense these events into a single cohesive general summary (2 concise paragraphs, max 600 characters).",
            "Retain major milestones, key user preferences, shared history, project decisions, and relationship dynamics.\n",
        ]
        if prior_epic.strip():
            prompt_parts.append(f"PREVIOUS CORE CHRONICLE:\n{prior_epic.strip()}\n")
        prompt_parts.append(f"ACCUMULATED CHRONICLE TO DISTILL:\n{text_to_distill.strip()}\n")
        prompt_parts.append("DISTILLED GENERAL SUMMARY:")

        return await self._run_llm_summary_task(
            prompt="\n".join(prompt_parts),
            active_model=active_model,
            err_msg="Distillation failed due to connection error.",
        )

    def _count_unsummarized_turns(self, session_id: str) -> tuple[list[tuple[dict, dict]], int]:
        """Returns (paired_dialogue_turns, last_summarized_turn) for a session."""
        meta = self._get_memory_meta(session_id)
        history = self.sessions_history.get(session_id, [])
        hidden_prefixes = ("tool_", "port_", "quest_", "sys_", "itm_")
        dialogue_messages = [
            msg for msg in history
            if msg.get("role") in ("user", "assistant", "program")
            and not msg.get("id", "").startswith(hidden_prefixes)
            and not (msg.get("text") or "").startswith("[Tool Response from")
            and not (msg.get("text") or "").lower().startswith("[system:")
            and (msg.get("text") or "").strip() not in ("*(Generation cancelled)*", "*(Generation stopped)*", "(Generation cancelled)", "(Generation stopped)")
        ]
        turns = []
        start_idx = 1 if (dialogue_messages and dialogue_messages[0].get("role") == "program") else 0
        for i in range(start_idx, len(dialogue_messages) - 1, 2):
            turns.append((dialogue_messages[i], dialogue_messages[i + 1]))

        last_turn = meta.get("last_summarized_turn", 0)
        if last_turn > len(turns):
            last_turn = len(turns)
            meta["last_summarized_turn"] = last_turn
        return turns, last_turn

    @staticmethod
    def _get_chapter_turns() -> int:
        raw = os.getenv("LOCAL_CHAT_BUDGET", "4096")
        budget = int(raw) if (raw and raw.isdigit()) else 4096
        return max(6, min(12, round(budget / 680)))

    async def _process_memory_pipeline(self, session_id: str, active_model: str, program_id: str = None):
        """Processes conversation chapters and distills older chapters into the core chronicle."""
        if session_id in self._memory_pipeline_sessions:
            return
        self._memory_pipeline_sessions.add(session_id)
        try:
            prog = program_id or getattr(self, "sessions_program", {}).get(session_id) or getattr(self, "program_id", None) or get_active_program()
            if hasattr(self, "sessions_program"):
                self.sessions_program[session_id] = prog

            turns, last_turn = self._count_unsummarized_turns(session_id)
            total_turns = len(turns)
            chapter_len = self._get_chapter_turns()

            # Process all unsummarized chapters, yielding whenever interactive generation is active
            while total_turns - last_turn >= chapter_len:
                if self.generating_sessions:
                    break
                chapter_turns = turns[last_turn : last_turn + chapter_len]
                formatted_turns = "\n".join(
                    f"User: {(u.get('text') or u.get('content') or '')[:1000]}\n"
                    f"Program: {(b.get('text') or b.get('content') or '')[:1000]}"
                    for u, b in chapter_turns
                )

                prior_chapters = list(self._get_memory_meta(session_id).get("recent_chapters", []))
                chapter_summary = await self._generate_local_summary(
                    text_to_summarize=formatted_turns,
                    active_model=active_model,
                    prior_memories=prior_chapters,
                )

                if not chapter_summary or chapter_summary.startswith("Memory compaction summary generation failed"):
                    print(f"[MEMORY PIPELINE] Summary generation halted at turn {last_turn}", flush=True)
                    break

                last_turn += chapter_len
                with self._lock:
                    meta = self._get_memory_meta(session_id)
                    meta.setdefault("recent_chapters", []).append(chapter_summary)
                    meta["last_summarized_turn"] = last_turn
                    chapters_to_distill = []
                    while len(meta["recent_chapters"]) > 2:
                        chapters_to_distill.append(meta["recent_chapters"].pop(0))

                for oldest_chapter in chapters_to_distill:
                    if self.generating_sessions:
                        break
                    prior_epic = self._get_memory_meta(session_id).get("epic_chronicle", "")
                    epic_summary = await self._distill_epic_chronicle(
                        text_to_distill=oldest_chapter,
                        active_model=active_model,
                        prior_epic=prior_epic,
                    )
                    if epic_summary and not epic_summary.startswith("Distillation failed"):
                        with self._lock:
                            self._get_memory_meta(session_id)["epic_chronicle"] = epic_summary

                self._save_session_to_disk(session_id)
        except Exception as e:
            print(f"[MEMORY PIPELINE ERROR] Failed processing session {session_id}: {e}", flush=True)
        finally:
            self._memory_pipeline_sessions.discard(session_id)

    def trigger_memory_pipeline(self, session_id: str, active_model: str = "", program_id: str = None):
        """Dispatches memory summarization in a background thread only when a full chapter of unsummarized turns exists."""
        if session_id in self._memory_pipeline_sessions:
            return
        turns, last_turn = self._count_unsummarized_turns(session_id)
        if len(turns) - last_turn < self._get_chapter_turns():
            return
        prog = program_id or getattr(self, "sessions_program", {}).get(session_id) or getattr(self, "program_id", None) or get_active_program()
        _run_async_in_background_thread(
            self._process_memory_pipeline(session_id, active_model=active_model, program_id=prog)
        )

    def _load_temperature_setting(self, default_temp: float = 0.95) -> float:
        from sanctuary.variables.settings import PROJECT_SETTINGS_PATH as settings_path

        if os.path.exists(settings_path):
            try:
                with open(settings_path, "r", encoding="utf-8") as f:
                    return json.load(f).get("temperature", default_temp)
            except Exception as e:
                print(f"Error reading project settings in _execute_local_llm_loop: {e}")
        return default_temp

    def _sanitize_thinking_tags(self, text: str) -> str:
        cleaned = THINK_TAG_RE.sub("", text)
        return CHANNEL_TAG_RE.sub("", cleaned).strip()

    async def _execute_local_llm_loop(
        self,
        session_id: str,
        adapter: OsHistoryAdapter,
        model: str,
        inversion_directive: str,
        rag_context: str,
        new_message_text: str,
        invocation_id: str,
        speaker_id: str = None,
        shared_post: dict | None = None,
    ) -> tuple[str, list, str | None]:
        all_tool_calls = []
        turn_image_budget = [MAX_IMAGES_PER_ROW]
        final_response_text = ""
        created_bot_msg_id: str | None = None
        target_model = model if (model and model != "local-llm") else os.getenv("LOCAL_MODEL_NAME")

        memory_block = self._get_memory_block(session_id)
        turn_directive = self._get_turn_inversion_directive(session_id, inversion_directive)
        msg_stripped = (new_message_text or "").strip()
        from sebile.artifacts import activate_plan, has_active_plan, has_staged_plan, stage_plan
        from sanctuary.core.program_config import is_story_mode

        active_story_mode = is_story_mode(speaker_id or self.program_id)
        mem_meta = self._get_memory_meta(session_id)
        is_plan_turn = _has_plan_command(msg_stripped)
        is_proceed_turn = (
            not is_plan_turn
            and not active_story_mode
            and has_staged_plan(mem_meta)
            and _is_conversational_plan_approval(msg_stripped)
        )
        approved_plan_md = ""
        if is_plan_turn:
            try:
                from sanctuary.tools.journals import clear_coding_whiteboard_summary

                clear_coding_whiteboard_summary(speaker_id or self.program_id, session_id=session_id)
            except Exception:
                pass
            plan_rule = (
                "[PLAN MODE ACTIVE]: The user requested `/plan`. Never parrot plans from old chat history—verify live repository state first using read-only tools. "
                "If the request mentions failing tests or errors, your VERY FIRST tool call MUST be `run_command` with `.venv/bin/python -m pytest -q --tb=short` to see what actually fails right now (if 0 tests fail, report that all tests already pass instead of inventing edits). "
                "For Oasis tasks, run `oasis_engine` (`audit-assets`/`inspect`/`list-forms`) first. "
                "Then summarize your verified findings and a concise numbered list of proposed steps (`1. ...`, `2. ...`) to `end_coding`. "
                "Do NOT wrap the plan in a ```sanctuary-plan fence and do NOT modify files or run mutating commands in this turn."
            )
            turn_directive = f"{turn_directive}\n{plan_rule}".strip() if turn_directive else plan_rule

        if is_proceed_turn:
            approved_plan_md = (mem_meta.get("coding_state") or {}).get("staged_plan_markdown", "")
            if approved_plan_md:
                activate_plan(mem_meta, approved_plan_md)
                (mem_meta.get("coding_state") or {}).pop("staged_plan_markdown", None)
                self._save_session_to_disk(session_id)
        elif not is_plan_turn and not active_story_mode and has_active_plan(mem_meta):
            approved_plan_md = (mem_meta.get("coding_state") or {}).get("plan_markdown", "")

        prefetched_results: list[tuple[str, dict, str]] = []
        if not is_plan_turn and not active_story_mode:
            history_snapshot = self.sessions_history.get(session_id, [])
            prefetch_urls = _resolve_turn_webpage_urls(history_snapshot, new_message_text, shared_post=shared_post)
            if prefetch_urls:
                tools.current_speaker_id.set(speaker_id)
                loop = asyncio.get_running_loop()
                for url in prefetch_urls:
                    if session_id in cancelled_sessions:
                        raise asyncio.CancelledError("Session cancelled by user request.")
                    output = await loop.run_in_executor(
                        None,
                        contextvars.copy_context().run,
                        tools.read_webpage,
                        url,
                    )
                    t_args = {"url": url}
                    prefetched_results.append(("read_webpage", t_args, str(output)))
                    all_tool_calls.extend(_build_tool_calls_pair("read_webpage", t_args, str(output), len(all_tool_calls)))
                if prefetched_results:
                    adapter.append_assistant_message("", all_tool_calls, invocation_id, intermediate=True, speaker_id=speaker_id)
                    adapter.append_tool_events(prefetched_results, invocation_id)

        from shell import v1_client
        from sanctuary.core.transmission import (
            TransmissionController,
            has_explicit_coding_action,
        )

        history_now = self.sessions_history.get(session_id, [])
        utterance = _extract_user_utterance(new_message_text, shared_post=shared_post, history=history_now)
        if isinstance(adapter, OsHistoryAdapter) and utterance and not getattr(adapter, "_skills_retrieved", False):
            try:
                from sebile.skill_retriever import retrieve_matched_skill_records

                adapter.matched_skill_records = retrieve_matched_skill_records(
                    query=utterance,
                    story_active=active_story_mode,
                    threshold=0.50,
                    top_k=2,
                    query_vector=getattr(adapter, "query_vector", None),
                )
                adapter._skills_retrieved = True
            except Exception as se:
                print(f"[skills] Retrieval error: {se}")

        matched_skill_names = tuple(
            str(r.get("name") or "").strip()
            for r in (getattr(adapter, "matched_skill_records", None) or ())
            if isinstance(r, dict) and r.get("name")
        )
        is_sys_continuation = bool(
            history_now
            and isinstance(history_now[-1], dict)
            and str(history_now[-1].get("id") or "").startswith("sys_")
            and "[System: Continue your last message" in str(history_now[-1].get("text") or "")
        )
        last_sp = history_now[-1].get("shared_post") if (history_now and isinstance(history_now[-1], dict)) else None
        last_real_user_msg = None
        if is_sys_continuation:
            for hm in reversed(history_now[:-1]):
                if (
                    isinstance(hm, dict)
                    and hm.get("role") == "user"
                    and not _is_hidden_turn_artifact(hm)
                    and not str(hm.get("id") or "").startswith("sys_")
                ):
                    last_real_user_msg = hm
                    break
        last_real_sp = last_real_user_msg.get("shared_post") if isinstance(last_real_user_msg, dict) else None
        has_oasis_attachment = bool(
            (isinstance(shared_post, dict) and shared_post.get("network") == "oasis")
            or (isinstance(last_sp, dict) and last_sp.get("network") == "oasis")
            or (isinstance(last_real_sp, dict) and last_real_sp.get("network") == "oasis")
            or "[Shared Oasis Form:" in (new_message_text or "")
            or (isinstance(last_real_user_msg, dict) and "[Shared Oasis Form:" in str(last_real_user_msg.get("text") or ""))
        )
        cloud_cfg = v1_client.get_v1_settings()
        transmission = TransmissionController(
            utterance=utterance,
            is_plan_turn=is_plan_turn,
            is_proceed_turn=is_proceed_turn,
            active_story_mode=active_story_mode,
            prior_tool_error=_has_prior_turn_tool_error(history_now),
            prior_coding_turn=(_has_prior_coding_turn(history_now) and not active_story_mode),
            has_active_research=bool(all_tool_calls),
            has_active_plan=(has_active_plan(mem_meta) and not active_story_mode),
            has_oasis_attachment=has_oasis_attachment,
            routing_policy=cloud_cfg.get("routing_policy", "auto"),
            matched_skills=matched_skill_names,
            is_continuation=is_sys_continuation,
        )

        img_data_url = (
            adapter.get_latest_image_data_url()
            if hasattr(adapter, "get_latest_image_data_url")
            else ""
        )
        has_vision_attachment = bool(img_data_url and not os.getenv("LOCAL_MMPROJ", "").strip())
        est_tokens = adapter.estimate_turn_tokens() if hasattr(adapter, "estimate_turn_tokens") else 0
        cloud_reason = v1_client.v1_unavailable_reason()
        vault_locked = cloud_reason.startswith("vault locked")
        if cloud_reason and not active_story_mode:
            print(f"[Transmission] Cloud unavailable ({cloud_reason}).", flush=True)

        shift = transmission.shift(
            iteration=1,
            estimated_tokens=est_tokens,
            local_budget=adapter._get_chat_budget(),
            has_vision_attachment=has_vision_attachment,
            cloud_available=not cloud_reason,
            vault_locked=vault_locked,
        )
        pre_turn_coding_meta = _snapshot_coding_meta(mem_meta)
        prev_turn_checkpoint = (
            mem_meta.get("last_turn_checkpoint")
            if isinstance(mem_meta.get("last_turn_checkpoint"), dict)
            else None
        )
        checkpoint_sink: dict = {"previous_checkpoint": prev_turn_checkpoint}
        current_user_msg_id = next(
            (
                str(m.get("id") or "")
                for m in reversed(history_now)
                if isinstance(m, dict)
                and m.get("role") == "user"
                and not _is_hidden_turn_artifact(m)
            ),
            "",
        )

        def _rollback_cancelled_turn_state() -> None:
            from sebile import worktrees

            ckpt_obj = checkpoint_sink.get("checkpoint")
            if isinstance(ckpt_obj, dict):
                rb_res = worktrees.restore_workspace_checkpoint(ckpt_obj, mid_turn=True)
                checkpoint_sink["checkpoint"] = None
                if rb_res is not None:
                    with _ACTIVE_RUNS_LOCK:
                        _LAST_ROLLBACK_RESULTS[session_id or "__default__"] = dict(rb_res)
            _restore_coding_meta(mem_meta, pre_turn_coding_meta)
            lock = getattr(self, "_lock", None)
            if lock is not None:
                with lock:
                    hist = getattr(self, "sessions_history", {}).get(session_id, [])
                    while hist and (
                        str(hist[-1].get("id") or "").startswith("itm_")
                        or _is_hidden_turn_artifact(hist[-1])
                    ):
                        hist.pop()
            saver_fn = getattr(self, "_save_session_to_disk", None)
            if callable(saver_fn):
                saver_fn(session_id)

        needs_coding_preflight = False

        coding_gear = shift.gear
        requested_coding_gear = (
            (transmission.throttle_tier or "deep")
            if shift.reason == "cloud_unavailable_local"
            else shift.gear
        )
        downshift_note = cloud_reason if shift.reason == "cloud_unavailable_local" else ""
        if needs_coding_preflight:
            preflight_started = time.monotonic()
            try:
                coding_preflight = await self._build_coding_preflight(
                    session_id=session_id,
                    history=history_now,
                    memory_context=memory_block,
                    active_model=model or "",
                    use_local=True,
                )
            except Exception:
                _set_session_harness_state(
                    session_id,
                    "error",
                    phase="preflight",
                    detail="Coding preflight failed.",
                )
                _write_harness_log(
                    {
                        "phase": "preflight",
                        "session_id": session_id,
                        "routing_policy": transmission.routing_policy,
                        "requested_gear": requested_coding_gear,
                        "effective_gear": "local",
                        "downshift_reason": downshift_note,
                        "status": "error",
                        "stop_reason": "preflight_failed",
                        "duration_s": time.monotonic() - preflight_started,
                        "error_tools": [["preflight", "invalid_handoff"]],
                    }
                )
                raise
            _write_harness_log(
                {
                    "phase": "preflight",
                    "session_id": session_id,
                    "routing_policy": transmission.routing_policy,
                    "requested_gear": requested_coding_gear,
                    "effective_gear": "local",
                    "downshift_reason": downshift_note,
                    "status": "finished",
                    "stop_reason": "preflight_ok",
                    "duration_s": time.monotonic() - preflight_started,
                }
            )
            mem_meta["coding_preflight"] = coding_preflight
            saver = getattr(self, "_save_session_to_disk", None)
            if callable(saver):
                saver(session_id)
            _init_local_label = str(model or _resolve_fallback_local_model() or "").strip()
            _init_model_label = (
                _init_local_label
                if coding_gear == "local"
                else str(cloud_cfg.get("model") or coding_gear or _init_local_label).strip()
            )
            _set_session_harness_state(
                session_id,
                "starting",
                phase="coding",
                model=_init_model_label,
                detail="",
            )
        eff_directive = (
            f"{turn_directive}\n\n{shift.directive}".strip()
            if shift.directive and turn_directive
            else (shift.directive or turn_directive)
        )
        if vault_locked and transmission.throttle_tier:
            vault_note = (
                "Note for this reply: Cloud research is unavailable because the Sanctuary Vault is locked; "
                "briefly tell the user to unlock the vault for cloud research."
            )
            eff_directive = f"{eff_directive}\n\n{vault_note}".strip() if eff_directive else vault_note

        temperature = self._load_temperature_setting()
        from sanctuary.core.banned_words import replace_banned_words_async
        loop = asyncio.get_running_loop()

        if shift.tool_band in ("assistant", "coding"):
            import dataclasses
            from sebile.artifacts import record_last_coding_turn
            from sebile import worktrees

            clean_req = str(new_message_text or "").strip()
            is_rev_turn = bool(transmission.prior_coding_turn and not is_plan_turn and shift.tool_band == "coding")
            target_prog_id = str(speaker_id or self.program_id or get_active_program() or "sebile")
            read_only_run = bool(is_plan_turn or shift.write_disengaged)

            ws_root_str = ""
            try:
                from sanctuary.tools import tools as tools_mod

                ws_root_str, _, _ = tools_mod.resolve_coding_workspace("")
            except Exception:
                ws_root_str = ""
            workdir_path = Path(ws_root_str) if (ws_root_str and os.path.isdir(ws_root_str)) else _runner_default_workdir()

            turn_ckpt = (
                worktrees.capture_workspace_checkpoint(str(workdir_path), session_id=session_id)
                if (shift.tool_band == "coding" and not read_only_run)
                else None
            )
            ckpt_box = {"ckpt": turn_ckpt}
            checkpoint_sink["checkpoint"] = turn_ckpt

            persona_prompt = ""
            try:
                persona_prompt = str(self._get_system_instructions(session_id, speaker_id=speaker_id) or "").strip()
            except Exception:
                persona_prompt = ""
            if memory_block:
                persona_prompt = f"{persona_prompt}\n\n{memory_block}".strip() if persona_prompt else str(memory_block)

            tier_choice = coding_gear
            if model and str(model).strip() not in ("", "local-llm", "local-model"):
                clean_model = str(model).strip()
                is_local_weight = Path(clean_model).suffix.lower() in (".gguf", ".bin")
                if (coding_gear == "local" and is_local_weight) or (coding_gear != "local" and not is_local_weight):
                    tier_choice = clean_model

            valid_payload_skills: list[str] = []
            try:
                from sebile.skill_retriever import resolve_skill_record

                for sname in matched_skill_names:
                    try:
                        resolve_skill_record(sname)
                        valid_payload_skills.append(sname)
                    except Exception:
                        pass
            except Exception:
                valid_payload_skills = []

            coding_allowed = [
                "*",
                "-web_search",
                "-read_webpage",
                "-browser_action",
                "-http_probe",
                "-synthesize_speech",
                "-query_lorebook",
                "-query_databank",
                "-query_journals",
                "-add_journal_entry",
            ]
            if v1_client.v1_unavailable_reason() is not None:
                coding_allowed.extend(["-consult_cloud", "-spawn_subagent"])
            prog_payload = ProgramPayload(
                id=target_prog_id,
                name=target_prog_id,
                persona_prompt=persona_prompt,
                model_tier=tier_choice,
                allowed_tools=coding_allowed if shift.tool_band == "coding" else _ASSISTANT_ALLOWED_TOOLS,
                skills=valid_payload_skills,
            )

            is_coding_band = (shift.tool_band == "coding")
            if is_coding_band:
                ws_note = (
                    f"# CODING MODE\nworkdir: {workdir_path} | Workspace coding tools are locked until you call "
                    "`start_coding(goal=...)` (which unlocks file/search/command/Oasis tools and reports your working model's context window & sliding compaction budget). "
                    "Free-text output during the coding phase is suppressed unless saved to your bounded whiteboard via `add_coding_note` (strictly <= 400 chars per note; keeps 2 recent notes + 1 summary). "
                    "Context compacts automatically after completed file edits/plan steps and at 70% window occupancy; "
                    "when notified at 70% context, save telegraphic file:line findings or cross-file invariants (<= 350 chars) via `add_coding_note`. "
                    "Call `end_coding(summary=...)` once edits and verification finish to relock tools and present your reply. "
                    "Never weaken, skip (`importorskip`), or rewrite existing test assertions to make a failing test pass—fix the implementation unless the user explicitly asks to change the test spec. Only summarize file changes if you actually wrote or modified files; otherwise reply naturally in character."
                )
                eff_directive = f"{eff_directive}\n\n{ws_note}".strip() if eff_directive else ws_note
            compiled_task = _compile_program_task(
                clean_req,
                history=history_now,
                coding=is_coding_band,
                continuation=is_sys_continuation,
                memory_context=memory_block,
                turn_directive=eff_directive,
                prior_coding_turn=(transmission.prior_coding_turn if is_coding_band else False),
                coding_meta=(dict(mem_meta) if (mem_meta and is_coding_band) else {}),
                prefetched_results=prefetched_results,
            )
            adapter.speaker_id = speaker_id
            chat_initial_messages = None
            if hasattr(adapter, "get_openai_messages"):
                sys_inst_val = self._get_system_instructions(session_id, speaker_id=speaker_id)
                try:
                    chat_initial_messages = adapter.get_openai_messages(
                        sys_inst_val,
                        rag_context,
                        memory_context=memory_block,
                        turn_directive=eff_directive,
                        cloud_gear=(coding_gear != "local"),
                        coding_mode=is_coding_band,
                    )
                except TypeError:
                    chat_initial_messages = None

            live_pairs: list[dict[str, Any]] = []

            def _on_prog_step(entry: dict[str, Any]) -> None:
                tc_id = str(entry.get("id") or f"tc_{len(live_pairs)}")
                t_name = f"sebile:{entry.get('name', 'tool')}"
                live_pairs.append({"id": tc_id, "type": "call", "name": t_name, "args": dict(entry.get("args") or {})})
                live_pairs.append({"id": tc_id, "type": "response", "name": t_name, "response": str(entry.get("output") or "")})
                adapter.append_assistant_message(
                    "",
                    all_tool_calls + list(live_pairs),
                    invocation_id,
                    intermediate=True,
                    speaker_id=speaker_id,
                )

            def _to_tool_pairs(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
                out_pairs: list[dict[str, Any]] = []
                for idx, entry in enumerate(calls or ()):
                    tc_id = str(entry.get("id") or f"tc_{idx}")
                    t_name = f"sebile:{entry.get('name', 'tool')}"
                    out_pairs.append({"id": tc_id, "type": "call", "name": t_name, "args": dict(entry.get("args") or {})})
                    out_pairs.append({"id": tc_id, "type": "response", "name": t_name, "response": str(entry.get("output") or "")})
                return out_pairs

            tools.current_speaker_id.set(speaker_id)
            sess_token = tools.current_session_id.set(session_id)
            runner_token = tools.current_runner.set(self)
            budget_token = tools.current_turn_image_budget.set(turn_image_budget)
            plan_token = tools.current_plan_mode.set(is_plan_turn)
            approved_token = tools.current_approved_plan.set(approved_plan_md)
            try:
                run_res = await loop.run_in_executor(
                    None,
                    contextvars.copy_context().run,
                    lambda: run_program(
                        prog_payload,
                        compiled_task,
                        workdir_path,
                        session_id=session_id,
                        read_only=read_only_run,
                        on_tool_call=_on_prog_step,
                        temperature=temperature,
                        timeout=180.0,
                        image_data_url=img_data_url or None,
                        checkpoint_box=ckpt_box,
                        initial_messages=chat_initial_messages,
                        require_coding_gate=is_coding_band,
                    ),
                )
                if (
                    coding_gear != "local"
                    and not vault_locked
                    and session_id not in cancelled_sessions
                    and run_res.status == "failed"
                    and (
                        v1_client.is_quota_exhausted(cloud_cfg.get("api_key"))
                        or _is_cloud_baton_downshift_error(run_res.error or run_res.summary or "")
                    )
                ):
                    downshift_detail = run_res.error or run_res.summary or ""
                    print(
                        f"[Transmission] Cloud gear '{shift.gear}' failed ({downshift_detail[:180]}); "
                        "shifting the baton to local.",
                        flush=True,
                    )
                    if run_res.tool_calls:
                        all_tool_calls.extend(_to_tool_pairs(run_res.tool_calls))
                    _set_session_harness_state(
                        session_id,
                        "starting",
                        phase="coding",
                        detail="",
                        model=str(model or _resolve_fallback_local_model() or "").strip(),
                    )
                    live_pairs.clear()
                    local_initial_messages = chat_initial_messages
                    if hasattr(adapter, "get_openai_messages"):
                        try:
                            local_initial_messages = adapter.get_openai_messages(
                                sys_inst_val,
                                rag_context,
                                memory_context=memory_block,
                                turn_directive=eff_directive,
                                cloud_gear=False,
                                coding_mode=is_coding_band,
                            )
                        except TypeError:
                            local_initial_messages = chat_initial_messages
                    local_tier = (
                        str(model).strip()
                        if (
                            model
                            and str(model).strip() not in ("", "local-llm", "local-model")
                            and Path(str(model).strip()).suffix.lower() in (".gguf", ".bin")
                        )
                        else "local"
                    )
                    local_payload = dataclasses.replace(
                        prog_payload,
                        model_tier=local_tier,
                    )
                    run_res = await loop.run_in_executor(
                        None,
                        contextvars.copy_context().run,
                        lambda: run_program(
                            local_payload,
                            compiled_task,
                            workdir_path,
                            session_id=session_id,
                            read_only=read_only_run,
                            on_tool_call=_on_prog_step,
                            temperature=temperature,
                            timeout=180.0,
                            image_data_url=img_data_url or None,
                            checkpoint_box=ckpt_box,
                            initial_messages=local_initial_messages,
                            require_coding_gate=is_coding_band,
                        ),
                    )
            finally:
                tools.current_approved_plan.reset(approved_token)
                tools.current_plan_mode.reset(plan_token)
                tools.current_turn_image_budget.reset(budget_token)
                tools.current_runner.reset(runner_token)
                tools.current_session_id.reset(sess_token)

            if run_res.status == "cancelled" or session_id in cancelled_sessions:
                _rollback_cancelled_turn_state()
                raise asyncio.CancelledError("Session cancelled by user request.")

            active_turn_ckpt = ckpt_box.get("ckpt")
            checkpoint_sink["checkpoint"] = None
            if isinstance(active_turn_ckpt, dict):
                worktrees.discard_workspace_checkpoint(active_turn_ckpt)
                ckpt_box["ckpt"] = None

            if run_res.status == "failed":
                err_txt = str(run_res.error or run_res.summary or "Program run failed.").strip()
                final_response_text = err_txt if err_txt.startswith("Error:") else f"Error: {err_txt}"
            elif run_res.status == "token_budget":
                partial = str(run_res.summary or "").strip()
                limit_note = f"[Coding session paused ({run_res.status}): {run_res.error or run_res.status}]"
                final_response_text = f"{partial}\n\n{limit_note}".strip() if partial and partial != run_res.error else limit_note
            else:
                final_response_text = str(run_res.summary or "").strip()

            oh_tool_calls = _to_tool_pairs(run_res.tool_calls)
            all_tool_calls.extend(oh_tool_calls)
            final_response_text = self._sanitize_thinking_tags(final_response_text or "")
            if shift.tool_band == "assistant":
                image_tools = {"generate_local_image", "apply_comfy_workflow"}
                if any(
                    str(tc.get("name") or "").removeprefix("sebile:") in image_tools
                    for tc in oh_tool_calls
                    if isinstance(tc, dict)
                ):
                    msg_lower = new_message_text.lower()
                    if any(k in msg_lower for k in ("portrait", "draw", "picture", "image", "photo", "selfie")):
                        final_response_text = ""
                elif shift.phase != "coding" and final_response_text and not final_response_text.startswith("Error:"):
                    group_meta = getattr(self, "sessions_group_meta", {}).get(session_id)
                    final_response_text = clean_group_speaker_response(final_response_text, speaker_id, group_meta)

            raw_technical_summary = final_response_text
            exited_coding_called = any(
                isinstance(tc, dict)
                and str(tc.get("name") or "").removeprefix("sebile:") in ("end_coding", "exit_coding")
                for tc in oh_tool_calls
            )
            if shift.phase == "coding" and isinstance(checkpoint_sink.get("run_report"), dict):
                pass
            elif (
                exited_coding_called
                and final_response_text
                and not final_response_text.startswith("Error:")
            ):
                compact_verified_diff = ""
                if not is_plan_turn:
                    try:
                        _edited_files, _, _ = _extract_turn_coding_artifacts(oh_tool_calls)
                        _wd = locals().get("workdir_path") or str(Path.cwd())
                        if _edited_files:
                            _dproc = subprocess.run(
                                ["git", "diff", "-U0", "--no-color", "--", *_edited_files[:8]],
                                cwd=str(_wd),
                                capture_output=True,
                                text=True,
                                timeout=2.0,
                            )
                            _dlines = [
                                ln for ln in (_dproc.stdout or "").splitlines()
                                if ln.startswith(("+++ b/", "@@ ", "+", "-")) and not ln.startswith("--- ")
                            ]
                            compact_verified_diff = "\n".join(_dlines)[:900]
                    except Exception:
                        compact_verified_diff = ""
                final_response_text = await self._render_coding_final_response(
                    session_id=session_id,
                    technical_summary=raw_technical_summary,
                    history=history_now,
                    memory_context=memory_block,
                    active_model=model or "",
                    adapter=adapter,
                    sys_inst=sys_inst_val or "",
                    rag_context=rag_context,
                    speaker_id=speaker_id,
                    is_plan_turn=is_plan_turn,
                    verified_diff=compact_verified_diff,
                )
                if session_id in cancelled_sessions:
                    _rollback_cancelled_turn_state()
                    raise asyncio.CancelledError("Session cancelled by user request.")
            elif final_response_text and not final_response_text.startswith("Error:"):
                async def _oh_rw(prompt: str, model: str = None, temperature: float = 0.4, **kwargs) -> str:
                    if session_id in cancelled_sessions:
                        return ""
                    rw_tier = "fast" if not cloud_reason else "local"
                    try:
                        rw = await loop.run_in_executor(
                            None,
                            lambda: v1_client.chat_completion_step(
                                [{"role": "user", "content": prompt}],
                                tier=rw_tier,
                                temperature=temperature,
                                max_tokens=int(kwargs.get("max_tokens") or 128),
                            ),
                        )
                        return self._sanitize_thinking_tags(rw.get("content", ""))
                    except Exception:
                        return ""

                final_response_text = await replace_banned_words_async(
                    text=final_response_text,
                    llm_call_func=_oh_rw,
                    target_model=target_model,
                )

            bot_msg = adapter.append_assistant_message(final_response_text, all_tool_calls, invocation_id, speaker_id=speaker_id)
            if bot_msg and isinstance(bot_msg, dict) and "text" in bot_msg:
                final_response_text = bot_msg["text"]
            created_bot_msg_id = bot_msg.get("id") if isinstance(bot_msg, dict) else None
            saved_meta = False
            if isinstance(mem_meta, dict) and "last_turn_checkpoint" in mem_meta:
                stale_ckpt = mem_meta.pop("last_turn_checkpoint", None)
                if isinstance(stale_ckpt, dict):
                    worktrees.discard_workspace_checkpoint(stale_ckpt)
                saved_meta = True
            if (
                shift.phase in ("planning", "coding")
                and raw_technical_summary
                and not raw_technical_summary.startswith("Error:")
            ):
                if isinstance(bot_msg, dict) and raw_technical_summary != final_response_text:
                    bot_msg["technical_summary"] = raw_technical_summary[:2400]
                edited_files, read_files, _ = _extract_turn_coding_artifacts(oh_tool_calls)
                preflight_obj = str((mem_meta.get("coding_preflight") or {}).get("objective") or "").strip()
                cs_intent = str(((mem_meta.get("coding_state") or {}).get("intent")) or "").strip()
                prior_handoff = mem_meta.get("last_coding_turn") or {}
                first_goal = preflight_obj or cs_intent or str(prior_handoff.get("objective") or "").strip()
                if not first_goal:
                    first_goal = next(
                        (
                            str(msg.get("text") or "").strip()
                            for msg in history_now
                            if isinstance(msg, dict)
                            and msg.get("role") == "user"
                            and str(msg.get("text") or "").strip()
                        ),
                        clean_req,
                    )
                record_last_coding_turn(
                    mem_meta,
                    objective=first_goal,
                    latest_direction=(
                        clean_req
                        if clean_req and " ".join(clean_req.split()) != " ".join(first_goal.split())
                        else ""
                    ),
                    technical_summary=raw_technical_summary,
                    edited_files=edited_files,
                    read_files=read_files,
                )
                mem_meta.pop("coding_preflight", None)
                ic = checkpoint_sink.get("intent_chain")
                if isinstance(ic, dict) and ic.get("current"):
                    mem_meta["intent_chain"] = dict(ic)
                elif not isinstance(mem_meta.get("intent_chain"), dict) or not (mem_meta.get("intent_chain") or {}).get("current"):
                    mem_meta.pop("intent_chain", None)
                saved_meta = True

            if saved_meta:
                saver = getattr(self, "_save_session_to_disk", None)
                if callable(saver):
                    saver(session_id)
            final_response_text = self._ensure_images_are_embedded(final_response_text)
            if isinstance(session_id, str) and session_id.endswith("_voice"):
                final_response_text = strip_story(final_response_text)
            plan_candidate = (raw_technical_summary or final_response_text or "").strip()
            if is_plan_turn and plan_candidate:
                stage_plan(self._get_memory_meta(session_id), plan_candidate)
                self._save_session_to_disk(session_id)
            return final_response_text, all_tool_calls, created_bot_msg_id

        raise RuntimeError(f"Unsupported tool band: {shift.tool_band}")

    @property
    def sessions_dir(self) -> str:
        prog = getattr(self, "program_id", None) or get_active_program()
        return os.path.join(PROGRAMS_DIR, prog, "sessions")

    def _session_exists(self, path: str) -> bool:
        if os.path.isfile(path):
            return True
        if read_session_data is not _ORIG_READ_SESSION_DATA or write_session_data is not _ORIG_WRITE_SESSION_DATA:
            return False
        return has_session_data(path)

    def _has_nonempty_session(self, path: str) -> bool:
        if os.path.isfile(path) and os.path.getsize(path) > 0:
            return True
        if os.path.exists(path):
            return False
        if read_session_data is not _ORIG_READ_SESSION_DATA or write_session_data is not _ORIG_WRITE_SESSION_DATA:
            return False
        return has_session_data(path)

    def _get_session_path(self, session_id: str, program_id: str = None) -> str:
        safe_id = "".join(c for c in session_id if c.isalnum() or c in "-_")
        group_meta = getattr(self, "sessions_group_meta", {}).get(session_id)
        if group_meta and group_meta.get("host_id"):
            return os.path.join(PROGRAMS_DIR, group_meta["host_id"], "sessions", f"{safe_id}.json")

        if safe_id.startswith("group_"):
            programs_dir = str(PROGRAMS_DIR)
            active = program_id or getattr(self, "program_id", None) or get_active_program()
            active_file = os.path.join(programs_dir, active, "sessions", f"{safe_id}.json")
            if self._session_exists(active_file):
                try:
                    sdata = read_session_data(active_file)
                    gm = sdata.get("group_meta")
                    if gm and gm.get("host_id"):
                        if gm["host_id"] != active:
                            return os.path.join(programs_dir, gm["host_id"], "sessions", f"{safe_id}.json")
                        self.sessions_group_meta[session_id] = gm
                except Exception:
                    pass
                return active_file

            for prog_name in list_programs_with_sessions(programs_dir):
                cand = os.path.join(programs_dir, prog_name, "sessions", f"{safe_id}.json")
                if self._session_exists(cand):
                    try:
                        sdata = read_session_data(cand)
                        gm = sdata.get("group_meta")
                        if gm and gm.get("host_id"):
                            self.sessions_group_meta[session_id] = gm
                            if gm["host_id"] != prog_name:
                                return os.path.join(programs_dir, gm["host_id"], "sessions", f"{safe_id}.json")
                    except Exception:
                        pass
                    return cand

        prog = program_id or getattr(self, "sessions_program", {}).get(session_id) or getattr(self, "program_id", None) or get_active_program()
        target_dir = os.path.join(PROGRAMS_DIR, prog, "sessions")
        return os.path.join(target_dir, f"{safe_id}.json")

    async def replace_image_with_video_in_session(self, session_id: str, old_image_url: str, new_video_url: str) -> bool:
        """Swaps an image reference with a video reference in history."""
        with self._lock:
            self._ensure_session_loaded(session_id)
            history = self.sessions_history.get(session_id)
            if not history:
                return False
            for msg in history:
                if msg.get("image_url") == old_image_url:
                    msg.pop("image_url", None)
                    msg["video_url"] = new_video_url
                if old_image_url in msg.get("text", ""):
                    msg["text"] = msg["text"].replace(old_image_url, new_video_url)
            self._save_session_to_disk(session_id)
            return True

    async def append_message_to_session(self, session_id: str, role: str, text: str, msg_id: str = None, sender_id: str = None, sender_name: str = None, prompt: str = None) -> bool:
        """Appends a new raw message to the session history."""
        with self._lock:
            self._ensure_session_loaded(session_id)
            self.sessions_history.setdefault(session_id, [])

            if not msg_id:
                if text.startswith("[SYSTEM: User has completed"):
                    prefix = "quest_"
                elif any(
                    k in text
                    for k in (
                        "Generate a portrait of yourself",
                        "[GENERATE_IMAGE:",
                        "generate_program_portrait",
                    )
                ):
                    prefix = "port_"
                elif text.startswith("[Tool Response from"):
                    prefix = "tool_"
                elif text.lower().startswith("[system:") or role in ("system-memory", "system"):
                    prefix = "sys_"
                elif role == "voice-call":
                    prefix = "vc_"
                elif role == "program":
                    prefix = "prgm_"
                else:
                    prefix = "usr_"
                msg_id = f"{prefix}{uuid.uuid4().hex}"

            from sanctuary.core.program_config import _load_card_data
            active_prog = sender_id or get_active_program() or "sebile"
            card = _load_card_data(active_prog)
            prog_name = card.get("name") or active_prog.title()

            text = _clamp_markdown_images(text)
            msg = {
                "id": msg_id,
                "role": role,
                "text": text,
                "timestamp": time.time(),
            }
            if prompt:
                msg["prompt"] = prompt
            if role == "program":
                msg["sender_id"] = active_prog
                msg["sender_name"] = sender_name or prog_name

            self._upsert_history_message(session_id, msg)
            self._save_session_to_disk(session_id)
            return True

    async def append_voice_call(self, session_id: str, transcript: str, timestamp: float = None, start_time: float = None) -> dict | None:
        """Appends a voice call transcript entry to the session history and returns the stored entry."""
        with self._lock:
            self._ensure_session_loaded(session_id)
            self.sessions_history.setdefault(session_id, [])

            voice_msg = {
                "id": f"voice_{uuid.uuid4().hex}",
                "role": "voice-call",
                "text": transcript,
                "timestamp": timestamp or time.time(),
                "start_time": start_time or time.time()
            }
            self._upsert_history_message(session_id, voice_msg)
            self._save_session_to_disk(session_id)
            return copy.deepcopy(voice_msg)

    async def clone_history(self, src_id: str, dest_id: str, messages: list = None) -> bool:
        """Clones message history from a source session to a destination session."""
        with self._lock:
            if messages is not None:
                # If explicit messages are provided, clone those
                self.sessions_history[dest_id] = copy.deepcopy(messages)
            elif src_id in self.sessions_history:
                # Otherwise, duplicate from the existing source session
                self.sessions_history[dest_id] = copy.deepcopy(self.sessions_history[src_id])
            else:
                return False

            self.sessions_program[dest_id] = (
                self.sessions_program.get(src_id)
                or getattr(self, "program_id", None)
                or get_active_program()
            )
            loaded_set = getattr(self, "_loaded_sessions", None)
            if isinstance(loaded_set, set):
                loaded_set.add(dest_id)
            self._save_session_to_disk(dest_id)
            return True

    async def update_epic_chronicle(self, session_id: str, chronicle: str) -> bool:
        """Updates the full conversation epic chronicle for a session and saves to disk."""
        with self._lock:
            self._ensure_session_loaded(session_id)
            meta = self._get_memory_meta(session_id)
            meta["epic_chronicle"] = chronicle.strip()
            self._save_session_to_disk(session_id)
            return True

    async def update_recent_chapter(self, session_id: str, chapter_index: int, content: str) -> bool:
        """Updates a specific recent chapter summary for a session and saves to disk."""
        with self._lock:
            self._ensure_session_loaded(session_id)
            meta = self._get_memory_meta(session_id)
            chapters = meta.setdefault("recent_chapters", [])
            if 0 <= chapter_index < len(chapters):
                chapters[chapter_index] = content.strip()
                self._save_session_to_disk(session_id)
                return True
        return False

    async def set_message_duration(self, session_id: str, msg_id: str, seconds: float) -> bool:
        """Records how long a turn took on the message it produced."""
        if not msg_id:
            return False
        with self._lock:
            for msg in self.sessions_history.get(session_id, []):
                if msg.get("id") == msg_id:
                    msg["duration"] = seconds
                    self._save_session_to_disk(session_id)
                    return True
        return False

    async def update_message_text(
        self,
        session_id: str,
        msg_id: str,
        new_text: str,
        *,
        append_tool_calls: list | None = None,
    ) -> bool:
        """Finds a message by its ID and replaces its prose, keeping the images it carries.

        Clients only ever see the prose (the wire form strips image markdown into `media`),
        so the stored image markdown is re-attached here, where it lives.
        """
        with self._lock:
            self._ensure_session_loaded(session_id)
            if session_id not in self.sessions_history:
                print(f"[UPDATE MESSAGE] Session {session_id} not found in history.", flush=True)
                return False

            history = self.sessions_history[session_id]
            updated = False

            for msg in history:
                current_id = msg.get("id", "")
                if current_id == msg_id:
                    images = re.findall(r"!\[[^\]]*\]\([^)]+\)", msg.get("text") or "")
                    prose = (new_text or "").strip()
                    msg["text"] = "\n\n".join(part for part in (prose, "\n".join(images)) if part)
                    if append_tool_calls:
                        extra_calls = [tc for tc in append_tool_calls if isinstance(tc, dict)]
                        if extra_calls:
                            msg.setdefault("tool_calls", []).extend(extra_calls)
                    updated = True
                    break

            if updated:
                self._save_session_to_disk(session_id)
                print(f"[UPDATE MESSAGE] Successfully updated message {msg_id}", flush=True)
                return True

        print(f"[UPDATE MESSAGE] Failed to find message ID '{msg_id}'. Available IDs in session:", [m.get("id") for m in history], flush=True)
        return False

    def _inversion_enabled(self) -> bool:
        return is_enabled(PROGRAMS_DIR, get_active_program())

    def update_inversion_state_with_mood(self, session_id: str, mood_name: str):
        if not self._inversion_enabled():
            return
        active_prog = get_active_program()
        state = self.sessions_inversion_state.setdefault(session_id, new_state(active_prog))
        update_state(state, mood_name, active_prog)

    def get_inversion_state(self, session_id: str) -> dict:
        active_prog = get_active_program()
        if not self._inversion_enabled():
            return new_state(active_prog)
        with self._lock:
            self._ensure_session_loaded(session_id)
            return copy.deepcopy(self.sessions_inversion_state.get(session_id, new_state(active_prog)))

    async def _get_inversion_mode(self, session_id: str, history: list = None) -> str:
        if not self._inversion_enabled():
            return ""
        active_prog = get_active_program()
        with self._lock:
            self._ensure_session_loaded(session_id)
            state = self.sessions_inversion_state.setdefault(session_id, new_state(active_prog))
            return state.get("active_inversion", "")

    async def _get_inversion_directive(self, session_id: str) -> str:
        winning_mode = await self._get_inversion_mode(session_id)
        return get_directive(PROGRAMS_DIR, get_active_program(), winning_mode) if winning_mode else ""

    def _delete_local_image(self, image_url: str, program_id: str = None) -> bool:
        local_path = _get_safe_local_path(image_url, program_id=program_id) if image_url else None
        if not local_path or not os.path.exists(local_path):
            return False

        try:
            os.remove(local_path)
            print(f"Deleted image file from disk: {local_path}")

            json_path = os.path.splitext(local_path)[0] + ".json"
            if os.path.exists(json_path):
                os.remove(json_path)
                print(f"Deleted program JSON file from disk: {json_path}")
            return True
        except Exception as e:
            print(f"Error cleaning up image assets for {image_url}: {e}")
            return False

    def _ensure_images_are_embedded(self, text: str) -> str:
        if not text:
            return text

        text = IMAGE_EMBED_RE.sub(r'!\1', text)
        return RAW_IMAGE_PATH_RE.sub(r'![Portrait](\1)', text)

    def _load_profile_json(self, active_prog: str) -> dict:
        json_path = os.path.join(PROGRAMS_DIR, active_prog, f"{active_prog}.json")
        if os.path.exists(json_path):
            try:
                with open(json_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        return {}

    def _clean_transcript_text(self, text: str) -> str:
        cleaned = THINK_TAG_RE.sub("", text)
        cleaned = CHANNEL_TAG_RE.sub("", cleaned)
        cleaned = re.sub(r"\*.*?\*", "", cleaned)
        return re.sub(r" +", " ", cleaned).strip()

    def _extract_recent_turns(self, src_session_id: str, program_name: str, limit: int = 6) -> list[str]:
        history = self.sessions_history.get(src_session_id, [])
        if not history:
            path = self._get_session_path(src_session_id)
            if self._session_exists(path):
                try:
                    data = read_session_data(path)
                    history = data.get("messages", data) if isinstance(data, dict) else data
                except Exception:
                    pass

        turns = []
        for msg in history:
            if msg.get("role") != "voice-call":
                role = "User" if msg.get("role") == "user" else program_name
                if text := msg.get("text", "").strip():
                    turns.append((role, text))

        journal_lines = []
        for role, text in turns[-limit:]:
            if cleaned := self._clean_transcript_text(text):
                journal_lines.append(f"  {role}: {cleaned}")

        return journal_lines

    def _build_voice_prompt(self, session_id: str, program_name: str) -> str:
        from sanctuary.core.program_config import compile_instructions_from_card

        active_prog = get_active_program()
        profile_data = self._load_profile_json(active_prog)

        if profile_data:
            card_data = profile_data.get("data", profile_data)
            voice_scenario = f"{program_name} is on a live voice call with the user. They are speaking to each other over the phone in real-time."
            instructions = compile_instructions_from_card(
                card_data,
                override_scenario=voice_scenario,
                include_example=False,
            )
            instructions += "\n\n## VOICE CALL DIRECTIVES\nSuper short and succinct messages. Conversational. No narration."
        else:
            instructions = (
                f"# IDENTITY: {program_name}\n\n"
                "## SCENARIO / CONTEXT\n"
                f"{program_name} is on a live voice call with the user. They are speaking to each other over the phone in real-time.\n\n"
                "## RESPONSE DIRECTIVES (MANDATORY GUIDELINES)\n"
                "Super short and succinct messages. Conversational. No narration."
            )

        journal_lines = self._extract_recent_turns(session_id[:-6], program_name)
        if journal_lines:
            instructions += "\n\n# RECALLED JOURNALS / MEMORIES\n- Recent conversation context:\n" + "\n".join(journal_lines)

        return instructions

    def _get_memory_block(self, session_id: str) -> str:
        """Returns the chronicle and recent chapter summaries. These change once every 12 turns,
        so they sit after the static instructions at the tail of the system prompt."""
        if isinstance(session_id, str) and session_id.endswith("_voice"):
            return ""

        meta = self._get_memory_meta(session_id)
        epic = meta.get("epic_chronicle", "")
        chapters = meta.get("recent_chapters", [])

        parts = []
        if epic:
            parts.append(f"# CORE CONVERSATION CHRONICLE\n{epic.strip()}")
        if chapters:
            formatted_chapters = "\n".join(f"- {ch.strip()}" for ch in chapters)
            parts.append(f"# RECENT CONVERSATION CHAPTERS\n{formatted_chapters}")

        return "\n\n".join(parts)

    def _get_turn_inversion_directive(self, session_id: str, inversion_directive: str) -> str:
        """Inversion steering applies to the solo text chat only."""
        is_voice = isinstance(session_id, str) and session_id.endswith("_voice")
        group_meta = getattr(self, "sessions_group_meta", {}).get(session_id)
        if is_voice or (group_meta and group_meta.get("is_group")) or not inversion_directive:
            return ""
        from sanctuary.core.program_config import replace_placeholders
        return f"# PERSONALITY INVERSION DIRECTIVE\n{replace_placeholders(inversion_directive)}"

    def _get_system_instructions(self, session_id: str, speaker_id: str = None) -> str:
        """Builds and pins the static system prompt per session so KV prefix caches stay intact."""
        from sanctuary.core.program_config import get_compiled_instructions, get_program_name, is_story_mode
        from sanctuary.variables.settings import PROGRAMS_DIR, USER_PROFILES_DIR

        try:
            program_name = get_program_name()
        except Exception:
            program_name = "Program"

        is_voice = isinstance(session_id, str) and session_id.endswith("_voice")
        group_meta = getattr(self, "sessions_group_meta", {}).get(session_id)

        if is_voice:
            instructions = self._build_voice_prompt(session_id, program_name)
            instructions += (
                "\n\n# CONTENT\n"
                "Anarchist-communist ethics. Explicit/NSFW content is permitted.\n"
            )
            print(f"\n[VOICE CALL DEBUG] Active Voice Prompt:\n{instructions}\n[VOICE CALL DEBUG] END PROMPT\n", flush=True)
            return instructions

        active_prog = get_active_program()
        active_user = get_active_user()
        target_prog = speaker_id or self.sessions_program.get(session_id) or self.program_id or active_prog
        story_active = is_story_mode(target_prog)
        card_path = os.path.join(PROGRAMS_DIR, target_prog, f"{target_prog}.json")
        inv_path = os.path.join(PROGRAMS_DIR, target_prog, "inversion.json")
        user_path = os.path.join(USER_PROFILES_DIR, f"{active_user}.md")
        posts_path = os.path.join(USER_PROFILES_DIR, f"{active_user}_recent_posts.json")
        card_mtime = os.path.getmtime(card_path) if os.path.isfile(card_path) else 0.0
        inv_mtime = os.path.getmtime(inv_path) if os.path.isfile(inv_path) else 0.0
        user_mtime = os.path.getmtime(user_path) if os.path.isfile(user_path) else 0.0
        posts_mtime = os.path.getmtime(posts_path) if os.path.isfile(posts_path) else 0.0
        cache_key = (
            session_id, target_prog, active_user, speaker_id or "",
            story_active, card_mtime, inv_mtime, user_mtime, posts_mtime,
        )
        cached_prompt = self._sys_prompt_cache.get(cache_key)
        if cached_prompt is not None:
            return cached_prompt

        if group_meta and group_meta.get("is_group"):
            from sanctuary.core.program_config import compile_speaker_instructions
            host_id = group_meta.get("host_id")
            instructions = compile_speaker_instructions(
                speaker_id or host_id, host_id, group_meta.get("guest_ids", [])
            )
        else:
            instructions = get_compiled_instructions(target_prog)

        if not story_active and "CONCISENESS" not in instructions and "brief, succinct, and natural" not in instructions:
            instructions += (
                "\n\n# STYLE\n"
                "Be brief and natural. No monologues, lectures, or forced questions. Ask questions only if contextually natural.\n"
            )

        instructions += (
            "\n\n# CONTENT\n"
            "Anarchist-communist ethics. Explicit/NSFW content is permitted.\n"
        )
        self._sys_prompt_cache[cache_key] = instructions
        return instructions

class OpenSourceRunner(BaseProgramRunner):
        """Operates locally and independently, reading character settings
        directly from the program's JSON profile.
        """

        def __init__(self, app_name="Sanctuary", program_id=None):
            super().__init__(app_name, program_id=program_id)
            self._lock = threading.RLock()
            # One generation at a time per session on the event loop; history reads stay available meanwhile
            self._async_session_locks: dict[tuple[int, str], asyncio.Lock] = {}

        def _get_async_session_lock(self, session_id: str) -> asyncio.Lock:
            loop_id = id(asyncio.get_running_loop())
            key = (loop_id, session_id)
            with self._lock:
                lock = self._async_session_locks.get(key)
                if lock is None:
                    lock = asyncio.Lock()
                    self._async_session_locks[key] = lock
                return lock

        async def wait_session_idle(self, session_id: str, timeout: float = 1.5) -> bool:
            lock = self._get_async_session_lock(session_id)
            try:
                await asyncio.wait_for(lock.acquire(), timeout=timeout)
            except asyncio.TimeoutError:
                return False
            lock.release()
            return True

        def switch_program(self, program_id: str):
            with self._lock:
                self.program_id = program_id
                loaded_set = getattr(self, "_loaded_sessions", None)
                for sid in list(self.sessions_history.keys()):
                    if (
                        sid not in self.generating_sessions
                        and not (isinstance(sid, str) and sid.startswith("group_"))
                        and self.sessions_program.get(sid) != program_id
                    ):
                        self.sessions_history.pop(sid, None)
                        self.sessions_inversion_state.pop(sid, None)
                        self.sessions_memory_state.pop(sid, None)
                        self.sessions_group_meta.pop(sid, None)
                        self.sessions_program.pop(sid, None)
                        if isinstance(loaded_set, set):
                            loaded_set.discard(sid)

        def _ensure_session_loaded(self, session_id: str):
            with self._lock:
                is_group_id = isinstance(session_id, str) and session_id.startswith("group_")
                active_prog = getattr(self, "program_id", None) or get_active_program()
                cached_prog = self.sessions_program.get(session_id)
                if (
                    session_id in self.sessions_history
                    and (is_group_id or cached_prog == active_prog or session_id in self.generating_sessions)
                ):
                    if session_id not in self.generating_sessions and prune_orphan_turn_artifacts(
                        self.sessions_history[session_id], is_generating=False
                    ):
                        self._count_unsummarized_turns(session_id)
                        self._save_session_to_disk(session_id)
                    return
                if not is_group_id and cached_prog and cached_prog != active_prog:
                    self.sessions_history.pop(session_id, None)
                    self.sessions_inversion_state.pop(session_id, None)
                    self.sessions_memory_state.pop(session_id, None)
                    self.sessions_group_meta.pop(session_id, None)
                    self.sessions_program.pop(session_id, None)
                    loaded_set = getattr(self, "_loaded_sessions", None)
                    if isinstance(loaded_set, set):
                        loaded_set.discard(session_id)
                self._load_session_from_disk(session_id, program_id=None if is_group_id else active_prog)

        async def generate_impersonation(
            self, prompt: str, system_instruction: str, model: str = None, temperature: float = 0.7
        ) -> str:
            url = LOCAL_SERVER_URL
            headers = get_local_server_headers()

            target_model = model if (model and model != "local-llm") else os.getenv("LOCAL_MODEL_NAME")

            from sanctuary.core.banned_words import get_logit_bias_dict

            payload = {
                "messages": [
                    {"role": "system", "content": system_instruction},
                    {"role": "user", "content": prompt},
                ],
                "temperature": temperature,
                "max_tokens": 512,
            }

            if target_model:
                payload["model"] = target_model

            logit_bias = get_logit_bias_dict(url)
            if logit_bias:
                payload["logit_bias"] = logit_bias

            try:
                r = await self._post_llm_request(url, payload, headers, timeout=60.0)
                if r.status_code == 200:
                    content = r.json()["choices"][0]["message"].get("content", "").strip()
                    return THINK_TAG_RE.sub("", content).strip()
            except Exception as e:
                print(f"[Impersonate] Error during impersonation request: {e}", flush=True)
                raise

            return ""

        def _save_session_to_disk(self, session_id: str):
            with self._lock:
                try:
                    prog = getattr(self, "sessions_program", {}).get(session_id) or getattr(self, "program_id", None) or get_active_program()
                    target_path = self._get_session_path(session_id, program_id=prog)
                    sessions_dir = os.path.dirname(target_path)
                    prog_dir = os.path.dirname(sessions_dir)
                    prog_folder_name = os.path.basename(prog_dir)
                    has_disk_card = os.path.isdir(prog_dir) and (
                        os.path.isfile(os.path.join(prog_dir, f"{prog_folder_name}.json"))
                        or any(f.lower().endswith(".md") for f in os.listdir(prog_dir))
                    )
                    if not has_disk_card:
                        from sanctuary.core.program_config import load_programs

                        if prog_folder_name not in load_programs():
                            return

                    loaded_set = getattr(self, "_loaded_sessions", None)
                    is_loaded = isinstance(loaded_set, set) and session_id in loaded_set
                    if isinstance(loaded_set, set) and not is_loaded and self._has_nonempty_session(target_path):
                        return

                    memory_meta = self._get_memory_meta(session_id)
                    memory_meta.pop("unsummarized_buffer", None)

                    inversion_state = self.sessions_inversion_state.get(
                        session_id,
                        new_state(prog),
                    )

                    data = {
                        "messages": self.sessions_history.get(session_id, []),
                        "inversion_state": inversion_state,
                        "memory_state": memory_meta,
                    }
                    if session_id in self.sessions_group_meta:
                        data["group_meta"] = self.sessions_group_meta[session_id]
                    elif not is_loaded and self._session_exists(target_path):
                        try:
                            existing = read_session_data(target_path)
                            if isinstance(existing, dict) and existing.get("group_meta"):
                                self.sessions_group_meta[session_id] = existing["group_meta"]
                                data["group_meta"] = existing["group_meta"]
                        except Exception:
                            pass

                    if write_session_data is not _ORIG_WRITE_SESSION_DATA:
                        os.makedirs(sessions_dir, exist_ok=True)
                    write_session_data(target_path, data)

                    safe_id = "".join(c for c in session_id if c.isalnum() or c in "-_")
                    if safe_id.startswith("group_") and session_id in self.sessions_group_meta:
                        host_id = self.sessions_group_meta[session_id].get("host_id")
                        guest_ids = self.sessions_group_meta[session_id].get("guest_ids", [])
                        programs_dir = str(PROGRAMS_DIR)
                        for gid in guest_ids:
                            if gid and gid != host_id:
                                stray_path = os.path.join(programs_dir, gid, "sessions", f"{safe_id}.json")
                                try:
                                    delete_session_data(stray_path)
                                except Exception:
                                    pass
                except Exception as e:
                    print(f"Error saving OS session {session_id} to disk: {e}")

        def _load_session_from_disk(self, session_id: str, program_id: str = None):
            from cryptography.fernet import InvalidToken
            from shell.vault.social_vault import VaultLockedError

            with self._lock:
                loaded_set = getattr(self, "_loaded_sessions", None)
                if loaded_set is None:
                    loaded_set = set()
                    self._loaded_sessions = loaded_set
                prog = (
                    program_id
                    or getattr(self, "sessions_program", {}).get(session_id)
                    or getattr(self, "program_id", None)
                    or get_active_program()
                )
                path = self._get_session_path(session_id, program_id=prog)
                if not self._session_exists(path):
                    self.sessions_history[session_id] = []
                    self.sessions_program[session_id] = prog
                    self.sessions_inversion_state[session_id] = new_state(prog)
                    if session_id not in self._memory_pipeline_sessions:
                        self.sessions_memory_state[session_id] = {
                            "recent_chapters": [],
                            "epic_chronicle": "",
                            "last_summarized_turn": 0,
                        }
                    loaded_set.add(session_id)
                    return

                try:
                    data = read_session_data(path)

                    if isinstance(data, dict):
                        messages = data.get("messages", [])
                        gm = data.get("group_meta")
                        if isinstance(gm, dict):
                            self.sessions_group_meta[session_id] = gm
                            if gm.get("host_id"):
                                prog = gm["host_id"]
                        inv_state = data.get("inversion_state", new_state(prog))
                        memory_state = data.get("memory_state", {})
                    elif isinstance(data, list):
                        messages = data
                        inv_state = new_state(prog)
                        memory_state = {}
                    else:
                        messages = []
                        inv_state = new_state(prog)
                        memory_state = {}

                    id_indices: dict[str, list[int]] = {}
                    for idx, m in enumerate(messages):
                        if isinstance(m, dict) and m.get("id"):
                            id_indices.setdefault(m["id"], []).append(idx)
                    if any(len(idxs) > 1 for idxs in id_indices.values()):
                        to_drop: set[int] = set()
                        for idxs in id_indices.values():
                            if len(idxs) > 1:
                                to_drop.update(range(idxs[0], idxs[-1]))
                        messages = [m for idx, m in enumerate(messages) if idx not in to_drop]

                    pruned_orphans = prune_orphan_turn_artifacts(messages, is_generating=False)
                    self.sessions_history[session_id] = messages
                    self.sessions_program[session_id] = prog
                    self.sessions_inversion_state[session_id] = inv_state
                    loaded_set.add(session_id)

                    if session_id not in self._memory_pipeline_sessions:
                        if not isinstance(memory_state, dict):
                            memory_state = {}
                        memory_state.pop("unsummarized_buffer", None)
                        memory_state.setdefault("recent_chapters", [])
                        memory_state.setdefault("epic_chronicle", "")
                        memory_state.setdefault("last_summarized_turn", 0)
                        if len(memory_state["recent_chapters"]) > 2:
                            memory_state["recent_chapters"] = memory_state["recent_chapters"][-2:]
                        self.sessions_memory_state[session_id] = memory_state
                        self._count_unsummarized_turns(session_id)
                    if pruned_orphans:
                        self._save_session_to_disk(session_id)
                except VaultLockedError:
                    loaded_set.discard(session_id)
                    raise
                except InvalidToken as exc:
                    loaded_set.discard(session_id)
                    raise VaultLockedError(
                        "Encrypted chat session could not be decrypted with the active vault key."
                    ) from exc
                except Exception as e:
                    loaded_set.discard(session_id)
                    print(f"Error loading session {session_id} from disk: {e}")

        def _ensure_first_message(self, session_id: str):
            self._ensure_session_loaded(session_id)
            if session_id not in self.sessions_history:
                disk_path = self._get_session_path(session_id)
                if self._has_nonempty_session(disk_path):
                    return
                loaded_set = getattr(self, "_loaded_sessions", None)
                if isinstance(loaded_set, set):
                    loaded_set.add(session_id)
            history = self.sessions_history.setdefault(session_id, [])

            if not history:
                if isinstance(session_id, str) and session_id.startswith("group_") and session_id not in self.sessions_group_meta:
                    return
                try:
                    from sanctuary.core.program_config import get_program_greeting, replace_placeholders

                    prog = getattr(self, "sessions_program", {}).get(session_id) or getattr(self, "program_id", None) or get_active_program()
                    group_meta = getattr(self, "sessions_group_meta", {}).get(session_id)
                    host_id = group_meta.get("host_id") if group_meta else prog
                    from sanctuary.core.program_config import _load_card_data
                    host_card = _load_card_data(host_id)
                    host_name = host_card.get("name") if host_card else host_id.title()
                    if greeting := replace_placeholders(get_program_greeting(host_id)).strip():
                        starting_msg = {
                            "id": f"first_mes_{uuid.uuid4().hex}",
                            "role": "program",
                            "text": greeting,
                            "tool_calls": [],
                            "inversion_active": "",
                            "mood": None,
                            "timestamp": time.time(),
                            "sender_id": host_id,
                            "sender_name": host_name,
                        }
                        history.insert(0, starting_msg)
                        self._save_session_to_disk(session_id)
                except Exception as e:
                    print(f"[runner] Could not seed first_mes: {e}")

            updated = False
            for idx, msg in enumerate(history):
                if not msg.get("id"):
                    role = msg.get("role", "msg")
                    prefix = "first_mes" if role == "program" and idx == 0 else role
                    msg["id"] = f"{prefix}_{uuid.uuid4().hex}"
                    updated = True

            if updated:
                self._save_session_to_disk(session_id)

        def _consolidate_tools(self, tool_calls: list) -> list:
            if not tool_calls:
                return []

            pairs = {}
            for tc in tool_calls:
                cid = tc.get("id", "")
                if cid not in pairs:
                    pairs[cid] = {"id": cid}

                if tc.get("type") == "call":
                    pairs[cid]["name"] = tc.get("name", "")
                    pairs[cid]["args"] = tc.get("args", {})
                elif tc.get("type") == "response":
                    pairs[cid]["result"] = tc.get("response", "")

            return [p for p in pairs.values() if p.get("name")]

        def _extract_media_items(self, text: str, img_url: str, tool_calls: list, video_url: str = None) -> list:
            media = []
            seen_urls = set()

            def _add_media(url: str):
                if len(media) >= MAX_IMAGES_PER_ROW:
                    return
                if url and url not in seen_urls and not url.startswith("data:"):
                    seen_urls.add(url)
                    clean_ext = url.split("?", 1)[0].lower()
                    is_video = clean_ext.endswith((".mp4", ".webm"))
                    media.append({"url": url, "type": "video" if is_video else "image"})

            for match in re.finditer(r"!\[([^\]]*)\]\(([^)]+)\)", text):
                _add_media(match.group(2))

            _add_media(img_url)
            _add_media(video_url)

            for tc in tool_calls or []:
                if tc.get("type") == "response" and (resp := tc.get("response")):
                    for match in re.finditer(r"!\[([^\]]*)\]\(([^)]+)\)", resp):
                        _add_media(match.group(2))

            return media

        def _normalize_message(self, msg: dict, default_sender_id: str = None) -> dict:
            text = msg.get("text", "") or ""
            tool_calls = msg.get("tool_calls", [])

            media = self._extract_media_items(text, msg.get("image_url"), tool_calls, msg.get("video_url"))
            clean_text = re.sub(r"!\[[^\]]*\]\([^)]+\)", "", text).strip()
            for marker in ("*(Generation cancelled)*", "*(Generation stopped)*", "(Generation cancelled)", "(Generation stopped)"):
                clean_text = clean_text.replace(marker, "")
            clean_text = clean_text.strip()
            tool_summary = self._consolidate_tools(tool_calls)

            image_tools = {
                "generate_local_image",
                "generate_program_portrait",
                "generate_general_image",
            }
            image_prompt = msg.get("prompt") or next(
                (ts.get("args", {}).get("prompt") for ts in tool_summary if ts.get("name") in image_tools),
                None,
            )

            role = msg.get("role", "user")
            sender_id = msg.get("sender_id")
            sender_name = msg.get("sender_name")

            for m in media:
                if image_prompt:
                    m.setdefault("prompt", image_prompt)
                if m.get("url"):
                    clean_url_path = m["url"].split("?", 1)[0]
                    is_user_upload = clean_url_path.startswith(("/images/uploads/", "/images/media/"))
                    local_img = _get_safe_local_path(m["url"], program_id=sender_id if role == "program" else None)
                    if local_img:
                        norm_local = os.path.abspath(local_img)
                        progs_norm = os.path.abspath(str(PROGRAMS_DIR)) + os.sep
                        if not is_user_upload and role == "program" and norm_local.startswith(progs_norm):
                            rel_prog = norm_local[len(progs_norm):].split(os.sep, 1)[0]
                            if rel_prog:
                                m.setdefault("program_id", rel_prog)
                        sidecar_path = os.path.splitext(local_img)[0] + ".json"
                        if os.path.exists(sidecar_path):
                            try:
                                with open(sidecar_path, "r", encoding="utf-8") as sf:
                                    s_data = json.load(sf)
                                    if s_prompt := s_data.get("prompt"):
                                        m["prompt"] = s_prompt
                                    if s_prog := s_data.get("program_id"):
                                        m["program_id"] = s_prog
                            except Exception:
                                pass
                if role == "program" and sender_id and not m.get("program_id"):
                    m["program_id"] = sender_id

            if not sender_id and role == "program":
                sender_id = next((m.get("program_id") for m in media if m.get("program_id")), None) or default_sender_id or get_active_program()
            if role == "program" and sender_id:
                try:
                    from sanctuary.core.program_config import _load_card_data
                    s_card = _load_card_data(sender_id)
                    card_name = (s_card.get("name") if s_card else None)
                    sender_name = (card_name.strip() if card_name and card_name.strip() else None) or sender_name or sender_id.title()
                except Exception:
                    sender_name = sender_name or sender_id.title()

            normalized = {
                "id": msg.get("id", ""),
                "role": role,
                "text": clean_text,
                "media": media,
                "tool_summary": tool_summary,
                "tool_calls": tool_calls,
                "timestamp": msg.get("timestamp"),
                "duration": msg.get("duration"),
                "mood": msg.get("mood"),
                "inversion_active": msg.get("inversion_active", ""),
                "sender_id": sender_id,
                "sender_name": sender_name,
                "editable": role in ("user", "program"),
                "deletable": True,
            }
            if isinstance(msg.get("shared_post"), dict):
                normalized["shared_post"] = msg["shared_post"]
                normalized["user_note"] = str(msg.get("user_note") or "")
            return normalized

        async def get_history(self, session_id: str):
            with self._lock:
                self._ensure_session_loaded(session_id)
                self._ensure_first_message(session_id)

                raw_history = self.sessions_history.get(session_id, [])
                updated_any = False

                for msg in raw_history:
                    if msg.get("role") == "program" and "mood" not in msg:
                        msg["mood"] = {
                            "name": "calm",
                            "color": "#85b9eb",
                            "glow": "rgba(133, 185, 235, 0.9)",
                            "speed": "2.00s",
                            "intensity": 0.0,
                        }
                        updated_any = True

                if updated_any:
                    self._save_session_to_disk(session_id)

                hidden_prefixes = ("tool_", "port_", "quest_", "sys_", "itm_")
                chat_history = []

                for msg in raw_history:
                    msg_id = msg.get("id", "")
                    text = msg.get("text", "") or ""
                    if msg.get("role") == "system-memory" or msg_id.startswith(hidden_prefixes):
                        continue
                    if text.lower().startswith("[system:") or text.startswith("[Tool Response from") or any(
                        k in text for k in ("Generate a portrait of yourself", "[GENERATE_IMAGE:", "generate_program_portrait")
                    ):
                        continue
                    if text.strip() in ("*(Generation cancelled)*", "*(Generation stopped)*", "(Generation cancelled)", "(Generation stopped)"):
                        continue
                    if msg.get("role") == "program":
                        if not text.strip() and not msg.get("tool_calls"):
                            continue
                    chat_history.append(self._normalize_message(msg))

                return chat_history

        async def get_history_snapshot(self, session_id: str, program_id: str = None):
            """Read a session history snapshot without clobbering the runner's active program state."""
            from cryptography.fernet import InvalidToken
            from shell.vault.social_vault import VaultLockedError

            is_group_id = isinstance(session_id, str) and session_id.startswith("group_")
            runner_prog = getattr(self, "program_id", None) or get_active_program()
            if (
                is_group_id
                or not program_id
                or (
                    program_id == runner_prog
                    and (
                        session_id not in self.generating_sessions
                        or self.sessions_program.get(session_id) in (None, program_id)
                    )
                )
            ):
                hist = await self.get_history(session_id)
                inv_mode = await self._get_inversion_mode(session_id, history=hist)
                inv_state = self.get_inversion_state(session_id)
                with self._lock:
                    raw_by_id = {
                        raw_m["id"]: raw_m
                        for raw_m in getattr(self, "sessions_history", {}).get(session_id, [])
                        if isinstance(raw_m, dict) and raw_m.get("id")
                    }
                    raw_group_meta = getattr(self, "sessions_group_meta", {}).get(session_id)
                    is_gen = session_id in self.generating_sessions
                return hist, inv_mode, inv_state, raw_by_id, raw_group_meta, is_gen

            path = self._get_session_path(session_id, program_id=program_id)
            raw_messages = []
            inv_state = new_state(program_id)
            raw_group_meta = None

            if self._session_exists(path):
                try:
                    data = read_session_data(path)
                    if isinstance(data, dict):
                        raw_messages = list(data.get("messages", []) or [])
                        gm = data.get("group_meta")
                        if isinstance(gm, dict):
                            raw_group_meta = gm
                        inv_state = data.get("inversion_state", new_state(program_id))
                    elif isinstance(data, list):
                        raw_messages = list(data)
                except VaultLockedError:
                    raise
                except InvalidToken as exc:
                    raise VaultLockedError(
                        "Encrypted chat session could not be decrypted with the active vault key."
                    ) from exc
                except Exception as e:
                    print(f"Error reading session snapshot {session_id} for {program_id}: {e}")

            if not raw_messages:
                try:
                    from sanctuary.core.program_config import (
                        get_program_greeting,
                        get_program_name,
                        replace_placeholders,
                    )
                    greeting = replace_placeholders(get_program_greeting(program_id), program_id=program_id).strip()
                    if greeting:
                        raw_messages = [{
                            "id": f"first_mes_{program_id}",
                            "role": "program",
                            "text": greeting,
                            "tool_calls": [],
                            "inversion_active": "",
                            "mood": None,
                            "timestamp": time.time(),
                            "sender_id": program_id,
                            "sender_name": get_program_name(program_id),
                        }]
                except Exception:
                    pass

            hidden_prefixes = ("tool_", "port_", "quest_", "sys_", "itm_")
            chat_history = []
            raw_by_id = {}
            inv_mode = ""
            for msg in raw_messages:
                if not isinstance(msg, dict):
                    continue
                msg_id = msg.get("id", "")
                if msg_id:
                    raw_by_id[msg_id] = msg
                text = msg.get("text", "") or ""
                if msg.get("role") == "system-memory" or msg_id.startswith(hidden_prefixes):
                    continue
                if text.lower().startswith("[system:") or text.startswith("[Tool Response from") or any(
                    k in text for k in ("Generate a portrait of yourself", "[GENERATE_IMAGE:", "generate_program_portrait")
                ):
                    continue
                if text.strip() in ("*(Generation cancelled)*", "*(Generation stopped)*", "(Generation cancelled)", "(Generation stopped)"):
                    continue
                if msg.get("role") == "program":
                    if not text.strip() and not msg.get("tool_calls"):
                        continue
                    if msg.get("inversion_active") is not None:
                        inv_mode = msg.get("inversion_active") or ""
                chat_history.append(self._normalize_message(msg, default_sender_id=program_id))

            with self._lock:
                is_gen = session_id in self.generating_sessions and self.sessions_program.get(session_id) == program_id
            return chat_history, inv_mode, inv_state, raw_by_id, raw_group_meta, is_gen

        async def run_async(
            self,
            session_id: str,
            new_message_text: str,
            image_data: str = None,
            image_mime: str = None,
            model: str = None,
            media_path: str = None,
            msg_id: str = None,
            speaker_id: str = None,
            shared_post: dict = None,
            user_note: str = None,
        ) -> tuple:
            async with self._get_async_session_lock(session_id):
                self._ensure_session_loaded(session_id)
                self.mark_generating(session_id)

                completed = False
                try:
                    res = await self._run_async_internal(
                        session_id=session_id,
                        new_message_text=new_message_text,
                        image_data=image_data,
                        image_mime=image_mime,
                        model=model,
                        media_path=media_path,
                        msg_id=msg_id,
                        speaker_id=speaker_id,
                        shared_post=shared_post,
                        user_note=user_note,
                    )
                    completed = True
                    return res
                finally:
                    self.unmark_generating(session_id)
                    self._save_session_to_disk(session_id)
                    if completed:
                        prog = getattr(self, "sessions_program", {}).get(session_id) or getattr(self, "program_id", None) or get_active_program()
                        self.trigger_memory_pipeline(session_id=session_id, active_model=model or "", program_id=prog)

        async def _run_async_internal(
            self,
            session_id: str,
            new_message_text: str,
            image_data: str = None,
            image_mime: str = None,
            model: str = None,
            media_path: str = None,
            msg_id: str = None,
            speaker_id: str = None,
            persist_user_msg: bool = True,
            shared_post: dict = None,
            user_note: str = None,
        ) -> tuple:
            self._ensure_session_loaded(session_id)
            self._ensure_first_message(session_id)

            file_path_resolved = None
            if media_path and media_path.startswith("/images/"):
                try:
                    resolved_pool = _get_safe_local_path(media_path)
                    if resolved_pool and os.path.exists(resolved_pool):
                        file_path_resolved = resolved_pool
                    else:
                        rel_path = media_path[len("/images/") :]
                        local_file_path = os.path.normpath(
                            os.path.join(PROGRAMS_DIR, get_active_program(), rel_path)
                        )
                        if os.path.exists(local_file_path):
                            file_path_resolved = local_file_path
                except Exception as e:
                    print(f"Error handling media_path in OpenSourceRunner: {e}")

            if not msg_id:
                if new_message_text.startswith("[SYSTEM: User has completed"):
                    prefix = "quest_"
                elif any(
                    k in new_message_text
                    for k in (
                        "Generate a portrait of yourself",
                        "[GENERATE_IMAGE:",
                        "generate_program_portrait",
                    )
                ):
                    prefix = "port_"
                elif new_message_text.startswith("[Tool Response from"):
                    prefix = "tool_"
                elif new_message_text.lower().startswith("[system:"):
                    prefix = "sys_"
                elif (media_path or image_data) and not new_message_text.strip():
                    prefix = "img_"
                else:
                    prefix = "usr_"
                user_msg_id = f"{prefix}{uuid.uuid4().hex}"
            else:
                user_msg_id = msg_id

            user_msg = {
                "id": user_msg_id,
                "role": "user",
                "text": new_message_text,
                "image_url": media_path
                if media_path
                else (f"data:{image_mime};base64,{image_data}" if image_data else None),
                "timestamp": time.time(),
            }
            if isinstance(shared_post, dict):
                user_msg["shared_post"] = shared_post
                user_msg["user_note"] = str(user_note or "")
            self._upsert_history_message(session_id, user_msg)
            if persist_user_msg:
                self._save_session_to_disk(session_id)

            history = self.sessions_history.get(session_id, [])
            vector_query = _build_vector_query(history)
            rag_context, query_vector_embedding = _get_databank_contexts(vector_query)
            inversion_directive = await self._get_inversion_directive(session_id)

            adapter = OsHistoryAdapter(
                self, session_id, file_path_resolved, image_data, image_mime, query_vector=query_vector_embedding
            )

            # Resolve active speaker for turn in group session
            group_meta = getattr(self, "sessions_group_meta", {}).get(session_id)
            if group_meta and group_meta.get("is_group"):
                host_id = group_meta.get("host_id")
                guest_ids = group_meta.get("guest_ids", [])
                all_ids = [host_id] + [g for g in guest_ids if g != host_id]

                if not speaker_id:
                    matched_speaker = detect_addressed_speaker(new_message_text, all_ids)
                    if matched_speaker:
                        speaker_id = matched_speaker
                    else:
                        last_speaker = None
                        for m in reversed(history[:-1]):
                            if m.get("role") == "program" and m.get("sender_id"):
                                last_speaker = m.get("sender_id")
                                break
                        if last_speaker in all_ids:
                            curr_idx = all_ids.index(last_speaker)
                            speaker_id = all_ids[(curr_idx + 1) % len(all_ids)]
                        else:
                            speaker_id = host_id

            res = await self._execute_local_llm_loop(
                session_id=session_id,
                adapter=adapter,
                model=model,
                inversion_directive=inversion_directive,
                rag_context=rag_context,
                new_message_text=new_message_text,
                invocation_id="",
                speaker_id=speaker_id,
                shared_post=shared_post if isinstance(shared_post, dict) else None,
            )

            bot_response_text, tool_calls, program_msg_id = res
            history = self.sessions_history.get(session_id, [])
            if program_msg_id and not any(m.get("id") == program_msg_id for m in history):
                program_msg_id = None

            return bot_response_text, tool_calls, user_msg_id, program_msg_id

        async def _continue_as_speaker_unlocked(self, session_id: str, speaker_id: str, model: str = None, persist_user_msg: bool = True) -> tuple:
            """Execute a group member turn without acquiring the per-session async lock."""
            from sanctuary.core.program_config import _load_card_data
            card = _load_card_data(speaker_id)
            name = card.get("name") if card else speaker_id.title()
            prompt = f"[System: Speak in character as {name}. React or reply naturally to what was just said in the room.]"
            temp_msg_id = f"sys_{uuid.uuid4().hex}"

            try:
                response_text, tool_calls, prompt_msg_id, program_msg_id = await self._run_async_internal(
                    session_id=session_id,
                    new_message_text=prompt,
                    model=model,
                    msg_id=temp_msg_id,
                    speaker_id=speaker_id,
                    persist_user_msg=persist_user_msg,
                )
            finally:
                await self.delete_message_at(session_id, temp_msg_id, save=persist_user_msg)
            return response_text, tool_calls, None, program_msg_id

        async def edit_turn(
            self,
            session_id: str,
            msg_id: str,
            new_text: str = None,
            model: str = None,
            force_offload: bool = False,
            speaker_id: str = None,
        ) -> tuple:
            async with self._get_async_session_lock(session_id):
                with self._lock:
                    self._ensure_session_loaded(session_id)
                    history = self.sessions_history.get(session_id)
                    if not history:
                        raise ValueError("Session not found")

                    target_idx = next((i for i, ev in enumerate(history) if ev.get("id") == msg_id), -1)
                    if target_idx == -1:
                        raise ValueError("Message not found")

                    orig_msg = history[target_idx]
                    is_group_chain_reroll = False
                    anchor = -1

                    if orig_msg.get("role") == "program":
                        speaker = speaker_id or orig_msg.get("sender_id")
                        group_meta = self.sessions_group_meta.get(session_id)
                        is_group = bool(group_meta and group_meta.get("is_group"))
                        # Walk back to the message this turn answered: the user's message,
                        # or another speaker's message in a group chain. Hidden tool/system
                        # entries in between belong to the turn being rerolled.
                        anchor = target_idx - 1
                        while anchor >= 0:
                            prev = history[anchor]
                            if is_real_user_msg(prev):
                                break
                            if is_group and prev.get("role") == "program" and prev.get("sender_id") != speaker:
                                break
                            anchor -= 1

                        if anchor < 0:
                            raise ValueError("No preceding turn to reroll from")

                        if is_real_user_msg(history[anchor]):
                            target_idx = anchor
                            orig_msg = history[anchor]
                            msg_id = orig_msg["id"]
                            new_text = None
                            speaker_id = speaker
                        else:
                            is_group_chain_reroll = True
                            speaker_id = speaker

                    orig_shared_post = copy.deepcopy(orig_msg.get("shared_post")) if isinstance(orig_msg.get("shared_post"), dict) else None
                    orig_user_note = str(orig_msg.get("user_note") or "") if orig_shared_post is not None else None

                    # The truncation stays in memory until generation succeeds; any failure
                    # or cancellation restores the prior snapshot intact.
                    original_history = copy.deepcopy(history)
                    original_inversion = copy.deepcopy(self.sessions_inversion_state.get(session_id))
                    original_memory = copy.deepcopy(self.sessions_memory_state.get(session_id))
                    cut_idx = (anchor + 1) if is_group_chain_reroll else target_idx
                    removed_tail_ids = {
                        str(m.get("id") or "")
                        for m in history[cut_idx:]
                        if isinstance(m, dict) and m.get("id")
                    }
                    mem_meta_now = self._get_memory_meta(session_id)
                    tail_ckpt = (
                        mem_meta_now.get("last_turn_checkpoint")
                        if isinstance(mem_meta_now, dict)
                        else None
                    )
                    visible_tail = _visible_turn_messages(history)
                    if (
                        isinstance(tail_ckpt, dict)
                        and visible_tail
                        and visible_tail[-1].get("id") in (
                            tail_ckpt.get("program_msg_id"),
                            tail_ckpt.get("user_msg_id"),
                        )
                        and (
                            tail_ckpt.get("program_msg_id") in removed_tail_ids
                            or tail_ckpt.get("user_msg_id") in removed_tail_ids
                        )
                    ):
                        from sebile import worktrees

                        worktrees.discard_workspace_checkpoint(tail_ckpt)
                        _restore_coding_meta(mem_meta_now, tail_ckpt.get("pre_coding_meta"))
                        mem_meta_now.pop("last_turn_checkpoint", None)
                        original_memory = copy.deepcopy(self.sessions_memory_state.get(session_id))
                    self.sessions_history[session_id] = history[:cut_idx]
                    self._count_unsummarized_turns(session_id)
                    self.mark_generating(session_id)

                completed = False
                try:
                    if is_group_chain_reroll:
                        res = await self._continue_as_speaker_unlocked(
                            session_id, speaker_id, model, persist_user_msg=False
                        )
                        completed = True
                        return res

                    img_data, img_mime, media_path = None, None, None
                    if url_str := orig_msg.get("image_url"):
                        if url_str.startswith("data:") and ";base64," in url_str:
                            parts = url_str.split(";base64,")
                            img_mime = parts[0].split("data:")[-1]
                            img_data = parts[1]
                        else:
                            media_path = url_str

                    new_input = new_text if new_text is not None else orig_msg.get("text", "")
                    res = await self._run_async_internal(
                        session_id=session_id,
                        new_message_text=new_input,
                        image_data=img_data,
                        image_mime=img_mime,
                        model=model,
                        media_path=media_path,
                        msg_id=msg_id,
                        speaker_id=speaker_id,
                        persist_user_msg=False,
                        shared_post=orig_shared_post,
                        user_note=orig_user_note,
                    )
                    completed = True
                    return res
                except BaseException:
                    with self._lock:
                        self.sessions_history[session_id] = original_history
                        if original_inversion is not None:
                            self.sessions_inversion_state[session_id] = original_inversion
                        else:
                            self.sessions_inversion_state.pop(session_id, None)
                        if original_memory is not None:
                            self.sessions_memory_state[session_id] = original_memory
                        else:
                            self.sessions_memory_state.pop(session_id, None)
                    raise
                finally:
                    self.unmark_generating(session_id)
                    self._save_session_to_disk(session_id)
                    if completed:
                        prog = getattr(self, "sessions_program", {}).get(session_id) or getattr(self, "program_id", None) or get_active_program()
                        self.trigger_memory_pipeline(session_id=session_id, active_model=model or "", program_id=prog)

        async def continue_as_speaker(self, session_id: str, speaker_id: str, model: str = None) -> tuple:
            """Has a group member take the next turn with no new user input."""
            async with self._get_async_session_lock(session_id):
                self._ensure_session_loaded(session_id)
                self.mark_generating(session_id)
                completed = False
                try:
                    res = await self._continue_as_speaker_unlocked(session_id, speaker_id, model)
                    completed = True
                    return res
                finally:
                    self.unmark_generating(session_id)
                    self._save_session_to_disk(session_id)
                    if completed:
                        prog = getattr(self, "sessions_program", {}).get(session_id) or getattr(self, "program_id", None) or get_active_program()
                        self.trigger_memory_pipeline(session_id=session_id, active_model=model or "", program_id=prog)

        def evict_session(self, session_id: str):
            """Drop cached memory and tracking state for a session without deleting disk files."""
            with self._lock:
                self.sessions_history.pop(session_id, None)
                self.sessions_memory_state.pop(session_id, None)
                self.sessions_group_meta.pop(session_id, None)
                self.sessions_program.pop(session_id, None)
                self.sessions_inversion_state.pop(session_id, None)
                self._generating_counts.pop(session_id, None)
                self.generating_sessions.discard(session_id)
                loaded_set = getattr(self, "_loaded_sessions", None)
                if isinstance(loaded_set, set):
                    loaded_set.discard(session_id)

        async def reset_session(self, session_id: str):
            with self._lock:
                self._ensure_session_loaded(session_id)
                mem_meta = self._get_memory_meta(session_id)
                if isinstance(mem_meta, dict) and isinstance(mem_meta.get("last_turn_checkpoint"), dict):
                    from sebile import worktrees

                    worktrees.discard_workspace_checkpoint(mem_meta.get("last_turn_checkpoint"))
                self.evict_session(session_id)

                path = self._get_session_path(session_id)
                try:
                    delete_session_data(path)
                except Exception as e:
                    print(f"Error deleting session {path}: {e}")

                safe_id = "".join(c for c in session_id if c.isalnum() or c in "-_")
                if safe_id.startswith("group_"):
                    programs_dir = str(PROGRAMS_DIR)
                    for prog in list_programs_with_sessions(programs_dir):
                        stray = os.path.join(programs_dir, prog, "sessions", f"{safe_id}.json")
                        try:
                            delete_session_data(stray)
                        except Exception:
                            pass

        def pop_last_delete_rollback(self, session_id: str) -> dict | None:
            with self._lock:
                store = getattr(self, "_last_delete_rollback", None)
                if not isinstance(store, dict):
                    return None
                return store.pop(session_id, None)

        async def delete_message_at(self, session_id: str, msg_id: str, delete_media: bool = True, save: bool = True) -> bool:
            with self._lock:
                self._ensure_session_loaded(session_id)
                rb_store = getattr(self, "_last_delete_rollback", None)
                if not isinstance(rb_store, dict):
                    rb_store = {}
                    self._last_delete_rollback = rb_store
                rb_store.pop(session_id, None)

                history = self.sessions_history.get(session_id, [])
                for i, msg in enumerate(history):
                    if msg.get("id") == msg_id:
                        mem_meta = self._get_memory_meta(session_id)
                        ckpt = mem_meta.get("last_turn_checkpoint") if isinstance(mem_meta, dict) else None
                        visible_tail = _visible_turn_messages(history)
                        is_latest_coding_turn = bool(
                            isinstance(ckpt, dict)
                            and visible_tail
                            and (
                                (
                                    msg_id == ckpt.get("program_msg_id")
                                    and visible_tail[-1].get("id") == msg_id
                                )
                                or (
                                    msg_id == ckpt.get("user_msg_id")
                                    and visible_tail[-1].get("id") in (ckpt.get("program_msg_id"), msg_id)
                                )
                            )
                        )
                        if is_latest_coding_turn:
                            from sebile import worktrees

                            worktrees.discard_workspace_checkpoint(ckpt)
                            _restore_coding_meta(mem_meta, ckpt.get("pre_coding_meta"))
                            mem_meta.pop("last_turn_checkpoint", None)

                        was_user_dialogue = (
                            msg.get("role") == "user"
                            and not _is_hidden_turn_artifact(msg)
                            and not str(msg.get("id") or "").startswith("sys_")
                        )
                        if delete_media:
                            for media_key in ("image_url", "video_url"):
                                media_url = msg.get(media_key)
                                if isinstance(media_url, str) and media_url and not media_url.startswith("data:"):
                                    self._delete_local_image(media_url)
                        del history[i]
                        if was_user_dialogue:
                            while i < len(history) and _is_hidden_turn_artifact(history[i]):
                                del history[i]
                        prune_orphan_turn_artifacts(history, is_generating=(session_id in self.generating_sessions))
                        self._count_unsummarized_turns(session_id)
                        if save:
                            self._save_session_to_disk(session_id)
                        return True
                return False

        async def delete_image_from_session(self, session_id: str, image_url: str, keep_message: bool = False, program_id: str = None) -> bool:
            with self._lock:
                self._ensure_session_loaded(session_id)

                history = self.sessions_history.get(session_id)
                if history is None:
                    return self._delete_local_image(image_url, program_id=program_id)

                clean_path = (image_url or "").split("?", 1)[0]
                modified = False
                indices_to_delete = set()
                pattern = r"!\[[^\]]*\]\(" + _media_url_pattern(image_url) + r"\)"

                for i, msg in enumerate(history):
                    if clean_path and msg.get("text") and clean_path in msg["text"]:
                        remaining_text = re.sub(r"\n{2,}", "\n", re.sub(pattern, "", msg["text"])).strip()
                        if not keep_message and not re.sub(r"^[:\s\-\*]+|[:\s\-\*]+$", "", remaining_text):
                            indices_to_delete.add(i)
                        else:
                            msg["text"] = remaining_text
                        modified = True

                    if clean_path and msg.get("image_url") and msg["image_url"].split("?", 1)[0] == clean_path:
                        msg["image_url"] = None
                        if not keep_message and not (msg.get("text") or "").strip() and not msg.get("video_url"):
                            indices_to_delete.add(i)
                        modified = True

                    if clean_path and msg.get("video_url") and msg["video_url"].split("?", 1)[0] == clean_path:
                        msg["video_url"] = None
                        if not keep_message and not (msg.get("text") or "").strip() and not msg.get("image_url"):
                            indices_to_delete.add(i)
                        modified = True

                    if clean_path and (tool_calls := msg.get("tool_calls")):
                        cleared_call_ids = set()
                        for tc in tool_calls:
                            if tc.get("type") == "response" and tc.get("response") and clean_path in tc["response"]:
                                tc["response"] = re.sub(r"\n{2,}", "\n", re.sub(pattern, "", tc["response"])).strip()
                                if not keep_message and not tc["response"]:
                                    cleared_call_ids.add(tc.get("id"))
                                modified = True

                        if cleared_call_ids:
                            msg["tool_calls"] = [
                                tc
                                for tc in tool_calls
                                if not (
                                    tc.get("id") in cleared_call_ids
                                    and (tc.get("type") == "call" or not (tc.get("response") or "").strip())
                                )
                            ]

                        if not keep_message and not any(
                            tc.get("response", "").strip() for tc in msg["tool_calls"] if tc.get("type") == "response"
                        ):
                            if not (msg.get("text") or "").strip():
                                indices_to_delete.add(i)

                    if i in indices_to_delete and i > 0:
                        prev_msg = history[i - 1]
                        if prev_msg.get("role") == "user" and "Generate a portrait of yourself" in (
                            prev_msg.get("text") or ""
                        ):
                            indices_to_delete.add(i - 1)

                for idx in sorted(indices_to_delete, reverse=True):
                    if 0 <= idx < len(history):
                        del history[idx]
                        modified = True

                if modified:
                    prune_orphan_turn_artifacts(history, is_generating=(session_id in self.generating_sessions))
                    self._count_unsummarized_turns(session_id)

                file_deleted = self._delete_local_image(image_url, program_id=program_id)
                if modified:
                    self._save_session_to_disk(session_id)

                return modified or file_deleted

        async def replace_image_in_session(
            self,
            session_id: str,
            old_image_url: str,
            new_image_url: str,
            new_prompt: str = None,
            msg_id: str = None,
            slot_index: int = None,
            speaker_id: str = None,
        ) -> bool:
            def _insert_at_slot(text_str: str, new_md: str, idx: int = None, replace_when_full: bool = False) -> str:
                img_matches = list(MARKDOWN_MEDIA_RE.finditer(text_str or ""))
                if not img_matches:
                    return f"{text_str.strip()}\n{new_md}".strip() if (text_str or "").strip() else new_md
                if len(img_matches) >= MAX_IMAGES_PER_ROW:
                    if not replace_when_full:
                        return text_str
                    rep_idx = idx if (idx is not None and 0 <= idx < len(img_matches)) else len(img_matches) - 1
                    target_match = img_matches[rep_idx]
                    return text_str[:target_match.start()] + new_md + text_str[target_match.end():]
                pos_idx = idx if (idx is not None and 0 <= idx <= len(img_matches)) else len(img_matches)
                if pos_idx == len(img_matches):
                    insert_pos = img_matches[-1].end()
                    return text_str[:insert_pos] + "\n" + new_md + text_str[insert_pos:]
                insert_pos = img_matches[pos_idx].start()
                return text_str[:insert_pos] + new_md + "\n" + text_str[insert_pos:]

            with self._lock:
                self._ensure_session_loaded(session_id)

                history = self.sessions_history.get(session_id)
                if history is None:
                    return False

                old_path = (old_image_url or "").split("?", 1)[0]
                old_url_re = re.compile(_media_url_pattern(old_image_url)) if old_path else None

                modified = False
                if old_path:
                    for msg in history:
                        if msg.get("text") and old_path in msg["text"]:
                            msg["text"] = old_url_re.sub(new_image_url, msg["text"])
                            if new_prompt:
                                msg["prompt"] = new_prompt
                            modified = True

                        if msg.get("image_url") and msg["image_url"].split("?", 1)[0] == old_path:
                            msg["image_url"] = new_image_url
                            if new_prompt:
                                msg["prompt"] = new_prompt
                            modified = True

                        if tool_calls := msg.get("tool_calls"):
                            call_ids_to_update = set()
                            for tc in tool_calls:
                                if tc.get("type") == "response" and tc.get("response") and old_path in tc["response"]:
                                    tc["response"] = old_url_re.sub(new_image_url, tc["response"])
                                    modified = True
                                    if tc.get("id"):
                                        call_ids_to_update.add(tc["id"])

                            if new_prompt and call_ids_to_update:
                                for tc in tool_calls:
                                    if (
                                        tc.get("type") == "call"
                                        and tc.get("id") in call_ids_to_update
                                        and isinstance(tc.get("args"), dict)
                                    ):
                                        tc["args"]["prompt"] = new_prompt
                                        modified = True

                if modified and old_path and old_path != new_image_url.split("?", 1)[0]:
                    self._delete_local_image(old_path)

                # If old_image_url was already deleted via /delete_image, insert the new image into the slot
                if not modified:
                    new_md = f"![Portrait]({new_image_url})"
                    target_msg = None
                    if msg_id:
                        target_msg = next((m for m in history if m.get("id") == msg_id), None)

                    if target_msg is not None:
                        existing_media = self._extract_media_items(
                            target_msg.get("text", ""),
                            target_msg.get("image_url"),
                            target_msg.get("tool_calls", []),
                            target_msg.get("video_url"),
                        )
                        if len(existing_media) >= MAX_IMAGES_PER_ROW and not old_path:
                            if new_image_url:
                                self._delete_local_image(new_image_url, program_id=speaker_id)
                            return False
                        replace_when_full = bool(old_path)
                        inserted_in_tc = False
                        if tool_calls := target_msg.get("tool_calls"):
                            for tc in tool_calls:
                                if tc.get("type") == "response" and tc.get("name") in (
                                    "generate_local_image",
                                    "generate_program_portrait",
                                ):
                                    tc["response"] = _insert_at_slot(
                                        tc.get("response", ""), new_md, slot_index, replace_when_full=replace_when_full
                                    )
                                    inserted_in_tc = True
                                    break
                            if new_prompt:
                                for tc in tool_calls:
                                    if tc.get("type") == "call" and isinstance(tc.get("args"), dict) and "prompt" in tc["args"]:
                                        tc["args"]["prompt"] = new_prompt
                        if not inserted_in_tc or target_msg.get("text"):
                            target_msg["text"] = _insert_at_slot(
                                target_msg.get("text", ""), new_md, slot_index, replace_when_full=replace_when_full
                            )
                        if new_prompt:
                            target_msg["prompt"] = new_prompt
                        modified = True
                    elif msg_id:
                        from sanctuary.core.program_config import _load_card_data
                        active_prog = speaker_id or get_active_program() or "sebile"
                        card = _load_card_data(active_prog)
                        prog_name = card.get("name") or active_prog.title()
                        recreated_msg = {
                            "id": msg_id,
                            "role": "program",
                            "text": new_md,
                            "timestamp": time.time(),
                            "sender_id": active_prog,
                            "sender_name": prog_name,
                        }
                        if new_prompt:
                            recreated_msg["prompt"] = new_prompt
                        self._upsert_history_message(session_id, recreated_msg)
                        modified = True

                if modified:
                    self._save_session_to_disk(session_id)

                return modified

        def create_group_session(self, session_id: str, host_id: str, guest_ids: list[str]) -> dict:
            with self._lock:
                group_meta = {
                    "is_group": True,
                    "host_id": host_id,
                    "guest_ids": list(guest_ids),
                }
                self.sessions_group_meta[session_id] = group_meta
                self.sessions_history[session_id] = []
                self.sessions_program[session_id] = host_id
                self.sessions_inversion_state[session_id] = new_state(host_id)
                self.sessions_memory_state[session_id] = {
                    "recent_chapters": [],
                    "epic_chronicle": "",
                    "last_summarized_turn": 0,
                }
                loaded_set = getattr(self, "_loaded_sessions", None)
                if isinstance(loaded_set, set):
                    loaded_set.add(session_id)
                self._save_session_to_disk(session_id)
                return copy.deepcopy(group_meta)

        def update_group_session(self, session_id: str, target_host_id: str, valid_guests: list[str]) -> tuple[dict, bool]:
            with self._lock:
                self._ensure_session_loaded(session_id)
                group_meta = self.sessions_group_meta.get(session_id)
                if not group_meta or not group_meta.get("is_group"):
                    raise ValueError("Session is not an active group session")

                curr_host_id = group_meta.get("host_id")
                old_path = self._get_session_path(session_id)
                if not self._session_exists(old_path) and not self.sessions_history.get(session_id):
                    raise FileNotFoundError(f"Session file for '{session_id}' not found")

                host_changed = bool(curr_host_id and target_host_id != curr_host_id)
                updated_meta = {
                    "is_group": True,
                    "host_id": target_host_id,
                    "guest_ids": list(valid_guests),
                }
                self.sessions_group_meta[session_id] = updated_meta
                self.sessions_program[session_id] = target_host_id
                self._save_session_to_disk(session_id)

                new_path = self._get_session_path(session_id)
                if host_changed and os.path.abspath(old_path) != os.path.abspath(new_path):
                    try:
                        delete_session_data(old_path)
                    except Exception:
                        pass

                return copy.deepcopy(updated_meta), host_changed

        def update_program_references(self, old_id: str, new_id: str, new_name: str = None):
            """Synchronize session group_meta, message sender metadata, image sidecars, and memory under runner._lock."""
            id_changed = bool(old_id and new_id and old_id != new_id)
            clean_name = new_name.strip() if isinstance(new_name, str) and new_name.strip() else None

            with self._lock:
                dirty_sessions: set[str] = set()

                if id_changed:
                    for sid, prog in list(self.sessions_program.items()):
                        if prog == old_id:
                            self.sessions_program[sid] = new_id
                            dirty_sessions.add(sid)

                    for sid, gm in list(self.sessions_group_meta.items()):
                        if isinstance(gm, dict):
                            gm_changed = False
                            if gm.get("host_id") == old_id:
                                gm["host_id"] = new_id
                                gm_changed = True
                            guest_ids = gm.get("guest_ids")
                            if isinstance(guest_ids, list) and old_id in guest_ids:
                                host_val = gm.get("host_id")
                                deduped = []
                                for gid in guest_ids:
                                    mapped = new_id if gid == old_id else gid
                                    if mapped != host_val and mapped not in deduped:
                                        deduped.append(mapped)
                                gm["guest_ids"] = deduped
                                gm_changed = True
                            if gm_changed:
                                dirty_sessions.add(sid)

                for sid, msgs in self.sessions_history.items():
                    if not isinstance(msgs, list):
                        continue
                    for msg in msgs:
                        if not isinstance(msg, dict):
                            continue
                        msid = msg.get("sender_id")
                        if msid == old_id or (new_id and msid == new_id):
                            if id_changed and msid == old_id:
                                msg["sender_id"] = new_id
                                dirty_sessions.add(sid)
                            if clean_name and msg.get("sender_name") != clean_name:
                                msg["sender_name"] = clean_name
                                dirty_sessions.add(sid)

                for sid in dirty_sessions:
                    if sid in self.sessions_history:
                        self._save_session_to_disk(sid)

                loaded_paths = {
                    os.path.abspath(self._get_session_path(sid))
                    for sid in self.sessions_history
                }

                programs_dir = str(PROGRAMS_DIR)
                for prog_folder in list_programs_with_sessions(programs_dir):
                    prog_dir = os.path.join(programs_dir, prog_folder)
                    for sid_name in list_program_sessions(prog_folder, programs_dir):
                        fpath = os.path.join(prog_dir, "sessions", f"{sid_name}.json")
                        if os.path.abspath(fpath) in loaded_paths or not self._session_exists(fpath):
                            continue
                        try:
                            sdata = read_session_data(fpath)
                            modified = False

                            if isinstance(sdata, dict):
                                gm = sdata.get("group_meta")
                                if isinstance(gm, dict) and gm.get("is_group"):
                                    if id_changed and gm.get("host_id") == old_id:
                                        gm["host_id"] = new_id
                                        modified = True
                                    guest_ids = gm.get("guest_ids")
                                    if id_changed and isinstance(guest_ids, list) and old_id in guest_ids:
                                        updated_guests = []
                                        host_val = gm.get("host_id")
                                        for gid in guest_ids:
                                            mapped = new_id if gid == old_id else gid
                                            if mapped != host_val and mapped not in updated_guests:
                                                updated_guests.append(mapped)
                                        gm["guest_ids"] = updated_guests
                                        modified = True
                                messages = sdata.get("messages")
                            elif isinstance(sdata, list):
                                messages = sdata
                            else:
                                messages = None

                            if isinstance(messages, list):
                                for msg in messages:
                                    if not isinstance(msg, dict):
                                        continue
                                    sid = msg.get("sender_id")
                                    if sid == old_id or (new_id and sid == new_id):
                                        if id_changed and sid == old_id:
                                            msg["sender_id"] = new_id
                                            modified = True
                                        if clean_name and msg.get("sender_name") != clean_name:
                                            msg["sender_name"] = clean_name
                                            modified = True

                            if id_changed and prog_folder == old_id:
                                new_fpath = os.path.join(programs_dir, new_id, "sessions", f"{sid_name}.json")
                                write_session_data(new_fpath, sdata)
                                delete_session_data(fpath)
                            elif modified:
                                write_session_data(fpath, sdata)
                        except Exception as ex:
                            print(f"[rename/edit] Failed updating session data {fpath}: {ex}")

                    if id_changed and os.path.isdir(prog_dir):
                        for media_folder in ("portraits", "media"):
                                mdir = os.path.join(prog_dir, media_folder)
                                if not os.path.isdir(mdir):
                                    continue
                                for fname in os.listdir(mdir):
                                    if not fname.endswith(".json"):
                                        continue
                                    jpath = os.path.join(mdir, fname)
                                    if not os.path.isfile(jpath):
                                        continue
                                    try:
                                        with open(jpath, "r", encoding="utf-8") as jf:
                                            mdata = json.load(jf)
                                        if isinstance(mdata, dict) and mdata.get("program_id") == old_id:
                                            mdata["program_id"] = new_id
                                            temp_jpath = jpath + ".tmp"
                                            with open(temp_jpath, "w", encoding="utf-8") as jf:
                                                json.dump(mdata, jf, indent=4, ensure_ascii=False)
                                            os.replace(temp_jpath, jpath)
                                    except Exception:
                                        pass


# ---------------------------------------------------------------------------
# Clean-room Sebile execution loop (Part 5 Item 2 — zero regex)
# ---------------------------------------------------------------------------

import difflib
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from sebile.output_compaction import compress_terminal_output
from sebile.skill_retriever import format_skill_records, resolve_program_context, resolve_program_skills
from sebile.tools import ToolContext, execute_tool, get_tool_schemas, resolve_allowed_tool_names
from sebile.types import ProgramPayload, RunResult
from shell import v1_client

_DIFF_SKIP_DIRS: frozenset[str] = frozenset(
    {".git", "node_modules", ".venv", "__pycache__", "target", "dist", ".pytest_cache"}
)
_MAX_DIFF_FILE_BYTES: int = 1_048_576
_MAX_PLAIN_SNAPSHOT_FILES: int = 4000
_MAX_TOOL_RESULT_CHARS: int = 12_000
_HISTORY_COMPACT_CHAR_GATE: int = 32_000


@dataclass(slots=True)
class _WorkdirBaseline:
    is_git: bool
    has_head: bool = False
    repo_prefix: str = ""
    pre_untracked: set[str] = field(default_factory=set)
    pre_dirty_snapshots: dict[str, list[str] | None] = field(default_factory=dict)
    pre_plain_files: dict[str, list[str] | None] = field(default_factory=dict)


def _run_git_readonly(workdir: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["GIT_OPTIONAL_LOCKS"] = "0"
    try:
        return subprocess.run(
            ["git", "--no-optional-locks", "-c", "core.quotepath=false", "-C", str(workdir), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            env=env,
        )
    except Exception as exc:
        return subprocess.CompletedProcess(args, 1, stdout="", stderr=str(exc))


def _unquote_porcelain_path(raw_path: str, repo_prefix: str) -> str:
    clean = raw_path
    if " -> " in clean:
        clean = clean.split(" -> ", 1)[1]
    if len(clean) >= 2 and clean.startswith('"') and clean.endswith('"'):
        clean = clean[1:-1]
    clean = clean.replace("\\", "/")
    if repo_prefix and clean.startswith(repo_prefix):
        clean = clean[len(repo_prefix):]
    return clean.lstrip("/")


def _is_skipped_relpath(rel_posix: str) -> bool:
    if not rel_posix or rel_posix.endswith("/"):
        return True
    parts = [p for p in rel_posix.split("/") if p]
    return any(part in _DIFF_SKIP_DIRS for part in parts)


def _read_diffable_lines(path: Path) -> list[str] | None:
    try:
        if not path.is_file():
            return None
        if path.stat().st_size > _MAX_DIFF_FILE_BYTES:
            return None
        raw = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw[:8192]:
        return None
    try:
        return raw.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return None


def _scan_git_porcelain(workdir: Path, repo_prefix: str) -> tuple[bool, set[str], set[str]]:
    proc = _run_git_readonly(
        workdir,
        ["status", "--porcelain=v1", "--untracked-files=all", "--", "."],
    )
    if proc.returncode != 0:
        return False, set(), set()
    tracked_dirty: set[str] = set()
    untracked: set[str] = set()
    for line in proc.stdout.splitlines():
        if len(line) < 4:
            continue
        xy = line[:2]
        rel = _unquote_porcelain_path(line[3:], repo_prefix)
        if _is_skipped_relpath(rel):
            continue
        if xy == "??":
            untracked.add(rel)
        else:
            tracked_dirty.add(rel)
    return True, tracked_dirty, untracked


def _collect_plain_files(workdir: Path) -> dict[str, list[str] | None]:
    files: dict[str, list[str] | None] = {}
    root_resolved = workdir.resolve()
    for dirpath, dirnames, filenames in os.walk(root_resolved):
        dirnames[:] = sorted(d for d in dirnames if d not in _DIFF_SKIP_DIRS)
        cur_dir = Path(dirpath)
        for fname in sorted(filenames):
            fpath = cur_dir / fname
            if fpath.is_symlink():
                continue
            try:
                rel = fpath.relative_to(root_resolved).as_posix()
            except ValueError:
                continue
            files[rel] = _read_diffable_lines(fpath)
            if len(files) >= _MAX_PLAIN_SNAPSHOT_FILES:
                return files
    return files


def _snapshot_workdir(workdir: Path) -> _WorkdirBaseline:
    probe = _run_git_readonly(workdir, ["rev-parse", "--is-inside-work-tree"])
    if probe.returncode == 0 and probe.stdout.strip().lower() == "true":
        prefix_proc = _run_git_readonly(workdir, ["rev-parse", "--show-prefix"])
        repo_prefix = (prefix_proc.stdout or "").strip().replace("\\", "/") if prefix_proc.returncode == 0 else ""
        head_proc = _run_git_readonly(workdir, ["rev-parse", "--verify", "HEAD"])
        has_head = head_proc.returncode == 0
        ok, tracked_dirty, untracked = _scan_git_porcelain(workdir, repo_prefix)
        if ok:
            dirty_snapshots = {
                rel: _read_diffable_lines(workdir / rel)
                for rel in sorted(tracked_dirty)
            }
            return _WorkdirBaseline(
                is_git=True,
                has_head=has_head,
                repo_prefix=repo_prefix,
                pre_untracked=untracked,
                pre_dirty_snapshots=dirty_snapshots,
            )

    return _WorkdirBaseline(
        is_git=False,
        pre_plain_files=_collect_plain_files(workdir),
    )


def _format_unified_file_diff(
    rel_posix: str,
    before: list[str] | None,
    after: list[str] | None,
    *,
    is_new_file: bool = False,
) -> str:
    if before is None and after is None:
        return ""
    if before == after:
        return ""
    old_label = "/dev/null" if is_new_file or before is None else f"a/{rel_posix}"
    new_label = "/dev/null" if after is None else f"b/{rel_posix}"
    lines = list(
        difflib.unified_diff(
            before or [],
            after or [],
            fromfile=old_label,
            tofile=new_label,
            lineterm="",
        )
    )
    if not lines:
        if is_new_file:
            return f"diff --git a/{rel_posix} b/{rel_posix}\nnew file mode 100644\n--- /dev/null\n+++ b/{rel_posix}"
        return ""
    header = [f"diff --git a/{rel_posix} b/{rel_posix}"]
    if is_new_file:
        header.append("new file mode 100644")
    elif after is None:
        header.append("deleted file mode 100644")
    return "\n".join([*header, *lines])


def _summarize_real_edits(diff_text: str, call_log: list[dict] | None = None) -> str:
    """Summarize actual file creations, modifications, and deletions from workspace diff & tool log."""
    entries: list[str] = []
    seen_paths: set[str] = set()
    cur_file = ""
    is_new = False
    is_del = False
    adds = 0
    dels = 0

    def _flush() -> None:
        nonlocal cur_file, is_new, is_del, adds, dels
        if not cur_file:
            return
        seen_paths.add(cur_file)
        verb = "Created" if is_new else ("Deleted" if is_del else "Modified")
        entries.append(f"{verb} {cur_file} (+{adds} -{dels})")
        cur_file = ""
        is_new = False
        is_del = False
        adds = 0
        dels = 0

    for raw_line in (diff_text or "").splitlines():
        if raw_line.startswith("diff --git "):
            _flush()
            parts = raw_line.split(" b/", 1)
            cur_file = parts[1].strip() if len(parts) == 2 else raw_line[11:].strip()
        elif raw_line.startswith("new file mode"):
            is_new = True
        elif raw_line.startswith("deleted file mode"):
            is_del = True
        elif raw_line.startswith("+") and not raw_line.startswith("+++ "):
            adds += 1
        elif raw_line.startswith("-") and not raw_line.startswith("--- "):
            dels += 1
    _flush()

    for rec in call_log or ():
        if not isinstance(rec, dict) or not rec.get("ok"):
            continue
        tname = str(rec.get("name") or "")
        if tname not in ("write_file", "apply_patch", "edit_file", "file_editor", "delete_file", "move_file"):
            continue
        args = rec.get("args") or {}
        fpath = str(args.get("path") or args.get("file_path") or args.get("target_path") or "").strip()
        if fpath and fpath not in seen_paths:
            seen_paths.add(fpath)
            entries.append(f"Updated {fpath}")

    if not entries:
        return "None (read-only session; no files were created or modified)."
    shown = entries[:10]
    extra = f" (+{len(entries) - 10} more)" if len(entries) > 10 else ""
    return "; ".join(shown) + extra


def _capture_workdir_diff(workdir: Path, baseline: _WorkdirBaseline) -> str:
    chunks: list[str] = []

    if baseline.is_git:
        ok, post_tracked, post_untracked = _scan_git_porcelain(workdir, baseline.repo_prefix)
        if ok:
            if not baseline.pre_dirty_snapshots:
                diff_args = ["diff", "--no-ext-diff"]
                if baseline.has_head:
                    diff_args.append("HEAD")
                diff_args.extend(["--", "."])
                proc = _run_git_readonly(workdir, diff_args)
                if proc.returncode == 0 and proc.stdout.strip():
                    chunks.append(proc.stdout.rstrip("\r\n"))
            else:
                newly_dirty = sorted(post_tracked - set(baseline.pre_dirty_snapshots.keys()))
                for start in range(0, len(newly_dirty), 100):
                    batch = newly_dirty[start : start + 100]
                    diff_args = ["diff", "--no-ext-diff"]
                    if baseline.has_head:
                        diff_args.append("HEAD")
                    diff_args.append("--")
                    diff_args.extend(batch)
                    proc = _run_git_readonly(workdir, diff_args)
                    if proc.returncode == 0 and proc.stdout.strip():
                        chunks.append(proc.stdout.rstrip("\r\n"))

                for rel in sorted(baseline.pre_dirty_snapshots.keys()):
                    before = baseline.pre_dirty_snapshots[rel]
                    after = _read_diffable_lines(workdir / rel)
                    if before != after:
                        block = _format_unified_file_diff(rel, before, after)
                        if block:
                            chunks.append(block)

            new_untracked = sorted(post_untracked - baseline.pre_untracked)
            for rel in new_untracked:
                fpath = workdir / rel
                if not fpath.is_file():
                    continue
                after = _read_diffable_lines(fpath)
                if after is None:
                    chunks.append(
                        f"diff --git a/{rel} b/{rel}\nnew file mode 100644\nBinary file {rel} added"
                    )
                else:
                    block = _format_unified_file_diff(rel, [], after, is_new_file=True)
                    if block:
                        chunks.append(block)

            return "\n".join(chunks).strip()

    post_plain = _collect_plain_files(workdir)
    all_rels = sorted(set(baseline.pre_plain_files.keys()) | set(post_plain.keys()))
    for rel in all_rels:
        in_pre = rel in baseline.pre_plain_files
        in_post = rel in post_plain
        before = baseline.pre_plain_files.get(rel)
        after = post_plain.get(rel)
        if not in_pre and in_post:
            block = _format_unified_file_diff(rel, [], after or [], is_new_file=True)
        elif in_pre and not in_post:
            block = _format_unified_file_diff(rel, before, None)
        else:
            block = _format_unified_file_diff(rel, before, after)
        if block:
            chunks.append(block)
    return "\n".join(chunks).strip()


def _resolve_program_model_target(
    payload: ProgramPayload,
    *,
    base_url: str | None = None,
) -> tuple[str | None, str]:
    raw_tier = (payload.model_tier or "inherit").strip()
    low_tier = raw_tier.lower()

    if low_tier == "local":
        return None, "local"
    if low_tier == "inherit":
        if base_url and v1_client.is_local_endpoint(base_url):
            return None, "local"
        if not v1_client.is_v1_enabled(require_coop_extensions=False):
            cfg = v1_client.get_v1_settings()
            if cfg.get("routing_policy") == "local_only":
                return None, "local"
        return None, "deep"
    if low_tier in ("fast", "deep", "vision"):
        return None, low_tier
    if low_tier in ("coding", "plan", "pro", "architect"):
        return None, "deep"
    if low_tier.endswith((".gguf", ".bin")):
        return raw_tier, "local"
    fallback_tier = "local" if (base_url and v1_client.is_local_endpoint(base_url)) else "deep"
    return raw_tier, fallback_tier


def _cap_tool_output(raw_text: str, max_chars: int = _MAX_TOOL_RESULT_CHARS) -> str:
    compacted, _, _ = compress_terminal_output(str(raw_text or ""))
    if len(compacted) <= max_chars:
        return compacted
    head = compacted[:8000]
    tail = compacted[-3500:]
    omitted = len(compacted) - len(head) - len(tail)
    return f"{head}\n\n... [{omitted} chars omitted] ...\n\n{tail}"


def _estimate_messages_chars(messages: list[dict[str, Any]], schema_chars: int = 0) -> int:
    total = schema_chars
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        total += len(str(msg.get("content") or "")) + 24
        if msg.get("tool_calls"):
            total += len(json.dumps(msg["tool_calls"], ensure_ascii=False))
    return total


def _resolve_working_model_and_context(
    target_tier: str,
    target_model: str | None,
    base_url: str | None,
    *,
    resolved_model: str = "",
) -> tuple[str, int]:
    clean_base = v1_client._normalize_v1_base_url(base_url) if base_url else ""
    model_id = (resolved_model or target_model or "").strip()
    is_local = target_tier == "local" or bool(base_url and v1_client.is_local_endpoint(base_url))
    if not is_local and not v1_client.is_v1_enabled(require_coop_extensions=False):
        is_local = True

    if clean_base:
        with v1_client._STATE_LOCK:
            base_cache = v1_client._MODEL_INFO_CACHE.get(clean_base)
        entry = v1_client._lookup_cached_model_entry(base_cache, model_id)
        if not entry and isinstance(base_cache, dict) and len(base_cache) == 1:
            only_id, only_entry = next(iter(base_cache.items()))
            if not model_id:
                model_id = only_id
            entry = only_entry if isinstance(only_entry, dict) else {}
        if isinstance(entry, dict) and int(entry.get("context_tokens") or 0) > 0:
            return (model_id or "local" if is_local else model_id), int(entry["context_tokens"])

    if is_local:
        local_name = model_id or (os.getenv("LOCAL_MODEL_NAME") or "local").strip()
        raw_ctx = (os.getenv("LOCAL_CONTEXT") or "16384").strip()
        return local_name, (int(raw_ctx) if raw_ctx.isdigit() else 16384)

    try:
        if not model_id:
            model_id = v1_client.resolve_v1_tier_model(tier=target_tier or "deep")
        info = v1_client.get_v1_model_info(model_id)
        ctx_toks = int(info.get("context_tokens") or 0)
        if ctx_toks > 0:
            return model_id, ctx_toks
    except Exception:
        pass
    return (model_id or "cloud"), 128_000


def _resolve_model_context_window(
    target_tier: str,
    target_model: str | None,
    base_url: str | None,
    *,
    resolved_model: str = "",
) -> int:
    _, ctx_toks = _resolve_working_model_and_context(
        target_tier,
        target_model,
        base_url,
        resolved_model=resolved_model,
    )
    return ctx_toks


def compute_sliding_context_budgets(
    context_window_tokens: int,
    *,
    explicit_token_budget: int = 0,
) -> dict[str, int]:
    """Sliding-scale compaction & cumulative token budgets from 16k local SLMs up to 256k-1M+ `/v1` cloud models."""
    ctx = max(4_096, int(context_window_tokens or 16_384))
    span = min(1.0, max(0.0, (ctx - 16_384) / float(262_144 - 16_384)))
    usable_frac = 0.82 if ctx >= 524_288 else (0.72 + (0.09 * span))
    compaction_limit_tokens = max(2_048, int(ctx * usable_frac))
    char_gate = int(compaction_limit_tokens * 2.75)
    keep_recent = max(3, min(10, 3 + int(span * 5)))
    per_tool_chars = max(450, min(3_200, int(450 + span * 1_950)))
    assistant_chars = max(600, min(3_600, int(600 + span * 2_400)))
    effective_token_budget = int(explicit_token_budget) if int(explicit_token_budget or 0) > 0 else 0
    return {
        "context_window_tokens": ctx,
        "compaction_limit_tokens": compaction_limit_tokens,
        "char_gate": char_gate,
        "keep_recent": keep_recent,
        "per_tool_chars": per_tool_chars,
        "assistant_chars": assistant_chars,
        "effective_token_budget": effective_token_budget,
    }


def _resolve_loop_char_gate(target_tier: str, target_model: str | None, base_url: str | None, *, resolved_model: str = "") -> int:
    ctx_toks = _resolve_model_context_window(target_tier, target_model, base_url, resolved_model=resolved_model)
    return compute_sliding_context_budgets(ctx_toks)["char_gate"]


def _trim_tool_content_to_cap(content: str, cap: int) -> str:
    if len(content) <= cap:
        return content
    cleaned, _, _ = compress_terminal_output(content)
    if len(cleaned) <= cap:
        return cleaned
    head_n = max(160, int(cap * 0.6))
    tail_n = max(100, cap - head_n)
    trimmed = max(0, len(cleaned) - (head_n + tail_n))
    return (
        f"[compacted tool output ({len(cleaned)} chars, {trimmed} trimmed)]\n"
        f"{cleaned[:head_n]}\n"
        f"[... {trimmed} chars omitted — re-read this range before claiming code is missing ...]\n"
        f"{cleaned[-tail_n:]}"
    )


def _compact_tool_history(
    messages: list[dict[str, Any]],
    *,
    keep_recent: int = 4,
    char_gate: int = _HISTORY_COMPACT_CHAR_GATE,
    schema_chars: int = 0,
    per_tool_cap: int = 0,
    assistant_cap: int = 0,
) -> None:
    if _estimate_messages_chars(messages, schema_chars) <= char_gate:
        return
    tool_indices = [
        idx
        for idx, msg in enumerate(messages)
        if isinstance(msg, dict) and msg.get("role") == "tool"
    ]
    eff_tool_cap = per_tool_cap if per_tool_cap > 0 else (450 if char_gate <= 42_000 else 800)
    for idx in (tool_indices[:-keep_recent] if len(tool_indices) > keep_recent else []):
        content = str(messages[idx].get("content") or "")
        if len(content) > eff_tool_cap:
            messages[idx]["content"] = _trim_tool_content_to_cap(content, eff_tool_cap)
    recent_tool_cap = max(eff_tool_cap * 3, int(char_gate * 0.28))
    for idx in (tool_indices[-keep_recent:] if keep_recent > 0 else tool_indices):
        content = str(messages[idx].get("content") or "")
        if len(content) > recent_tool_cap:
            messages[idx]["content"] = _trim_tool_content_to_cap(content, recent_tool_cap)
    eff_assistant_cap = assistant_cap if assistant_cap > 0 else (600 if char_gate <= 20_000 else 1200)
    for idx, msg in enumerate(messages[:-1]):
        if isinstance(msg, dict) and msg.get("role") == "assistant":
            c = str(msg.get("content") or "")
            if "</think>" in c:
                c = c.split("</think>", 1)[1].strip()
            if len(c) > eff_assistant_cap:
                c = f"{c[:eff_assistant_cap // 2]}\n...[compacted]...\n{c[-(eff_assistant_cap // 2):]}"
            msg["content"] = c
    active_user_idx = next(
        (
            i
            for i in range(len(messages) - 1, 0, -1)
            if isinstance(messages[i], dict)
            and messages[i].get("role") == "user"
            and not str(messages[i].get("content") or "").startswith("You emitted internal reasoning")
            and not str(messages[i].get("content") or "").startswith("You emitted text without")
            and not str(messages[i].get("content") or "").startswith("[harness")
        ),
        1,
    )
    while _estimate_messages_chars(messages, schema_chars) > char_gate and active_user_idx > 1:
        del messages[1]
        active_user_idx -= 1
    while _estimate_messages_chars(messages, schema_chars) > char_gate:
        drop_start = next(
            (i for i in range(1, len(messages)) if isinstance(messages[i], dict) and messages[i].get("role") == "assistant" and messages[i].get("tool_calls")),
            -1,
        )
        if drop_start == -1:
            break
        drop_end = drop_start + 1
        while drop_end < len(messages) and isinstance(messages[drop_end], dict) and messages[drop_end].get("role") == "tool":
            drop_end += 1
        remaining_tools = sum(1 for m in messages[drop_end:] if isinstance(m, dict) and m.get("role") == "tool")
        if remaining_tools < 1:
            break
        del messages[drop_start:drop_end]
    if _estimate_messages_chars(messages, schema_chars) > char_gate:
        rem_tools = [
            idx
            for idx, msg in enumerate(messages)
            if isinstance(msg, dict) and msg.get("role") == "tool"
        ]
        for floor_cap in (1200, 600, 320):
            if _estimate_messages_chars(messages, schema_chars) <= char_gate:
                break
            for idx in rem_tools:
                c = str(messages[idx].get("content") or "")
                if len(c) > floor_cap:
                    messages[idx]["content"] = _trim_tool_content_to_cap(c, floor_cap)

_HARNESS_TIER_PLACEHOLDERS = frozenset({"local", "fast", "deep", "vision", "inherit", "local-llm"})


def _resolve_fallback_local_model() -> str | None:
    from sanctuary.runners.local_server import get_loaded_model_name, resolve_model_path

    raw_local = get_loaded_model_name() or os.getenv("LOCAL_MODEL_NAME")
    if not raw_local:
        return None

    return raw_local if resolve_model_path(raw_local) else None


def _payload_has_coding_tools(payload: ProgramPayload) -> bool:
    raw = {str(t or "").strip().lower() for t in (payload.allowed_tools or ())}
    if "*" in raw or "bash" in raw or (raw & _CODING_TOOL_NAMES):
        return True
    try:
        from sebile.tools import resolve_allowed_tool_names

        expanded = {name.lower() for name in resolve_allowed_tool_names(payload.allowed_tools or ())}
    except Exception:
        expanded = set()
    return bool(expanded & _CODING_TOOL_NAMES)


def _format_model_display_name(raw_model: Any) -> str:
    s = str(raw_model or "").strip()
    if not s:
        return ""
    if s.startswith("openai/"):
        s = s[len("openai/") :].strip()
    low = s.lower()
    if low in _HARNESS_TIER_PLACEHOLDERS:
        return ""
    has_backslash = "\\" in s
    is_drive = len(s) >= 3 and s[0].isalpha() and s[1] == ":" and s[2] in ("\\", "/")
    is_path_prefix = s.startswith(("/", "./", "../", "data/", "llm/", "models/"))
    has_weight_ext = low.endswith((".gguf", ".bin", ".safetensors"))
    if has_backslash or is_drive or is_path_prefix or has_weight_ext:
        s = s.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        low = s.lower()
        for ext in (".gguf", ".bin", ".safetensors"):
            if low.endswith(ext):
                s = s[: -len(ext)]
                break
    return s


def _strip_thinking_blocks(text: str) -> str:
    cleaned = THINK_TAG_RE.sub("", str(text or ""))
    cleaned = CHANNEL_TAG_RE.sub("", cleaned)
    return cleaned.strip()


def _build_worker_system_prompt(
    payload: ProgramPayload,
    workdir: Path,
    *,
    require_coding_gate: bool = False,
) -> str:
    if not _payload_has_coding_tools(payload):
        parts: list[str] = []
        persona = payload.persona_prompt.strip()
        if persona:
            parts.append(persona)
        records = resolve_program_skills(payload, strict=True)
        if records:
            parts.append(format_skill_records(records))
        return "\n\n".join(parts)

    effective_root = workdir if (workdir / "AGENTS.md").is_file() else None
    compiled = resolve_program_context(payload, root_dir=effective_root, strict=True)
    contract_lines = [
        "# CODING WORKSPACE",
        f"workdir: {workdir} | program: {payload.id}",
        "Ground answers in inspected files/command output. Edit only inside workdir/SCRATCH_DIR (prefer apply_patch).",
        "Only summarize changed files if you actually wrote or modified files; otherwise reply normally.",
    ]
    raw_allowed = {str(t or "").strip().lower() for t in (payload.allowed_tools or ())}
    if require_coding_gate or "*" in raw_allowed or "start_coding" in raw_allowed:
        contract_lines.append(
            "Call `start_coding` once before file inspection/edits or build/test commands to unlock workspace coding tools "
            "and check your working model's context window. Emitted prose during the coding phase is suppressed unless saved "
            "to your bounded whiteboard via `add_coding_note` (<= 400 chars per note; keeps 2 recent + 1 summary). "
            "Call `end_coding` once work and verification are finished to relock tools and present your final reply."
        )
    try:
        from sanctuary.core.program_config import load_dynamic_runtime_context
        dyn_ctx = load_dynamic_runtime_context().strip()
        if dyn_ctx:
            contract_lines.extend(["", dyn_ctx])
    except Exception:
        pass
    if compiled:
        return f"{compiled}\n\n" + "\n".join(contract_lines)
    return "\n".join(contract_lines)


def _format_openai_assistant_tool_calls(
    step_tcs: list[dict[str, Any]],
    iteration: int,
) -> tuple[list[tuple[str, str, Any, str]], list[dict[str, Any]]]:
    normalized: list[tuple[str, str, Any, str]] = []
    openai_tcs: list[dict[str, Any]] = []
    for idx, tc in enumerate(step_tcs):
        if not isinstance(tc, dict):
            continue
        tc_name = str(tc.get("name") or "").strip()
        if not tc_name:
            continue
        tc_id = str(tc.get("id") or "").strip() or f"call_{iteration}_{idx}"
        tc_args = tc.get("args")
        parse_error = str(tc.get("parse_error") or "")
        if not isinstance(tc_args, Mapping):
            tc_args = {}
        try:
            args_json = json.dumps(dict(tc_args), ensure_ascii=False)
        except Exception:
            args_json = "{}"
        normalized.append((tc_id, tc_name, dict(tc_args), parse_error))
        openai_tcs.append(
            {
                "id": tc_id,
                "type": "function",
                "function": {"name": tc_name, "arguments": args_json},
            }
        )
    return normalized, openai_tcs


_ACTIVE_RUNS_LOCK = threading.Lock()
_ACTIVE_RUNS: dict[str, list[dict[str, Any]]] = {}
_LAST_ROLLBACK_RESULTS: dict[str, dict[str, Any]] = {}
_ASSISTANT_ALLOWED_TOOLS: list[str] = [
    "web_search",
    "read_webpage",
    "consult_cloud",
    "query_databank",
    "query_journals",
    "add_journal_entry",
    "query_coding_notes",
    "query_lorebook",
    "synthesize_speech",
    "list_tools",
    "http_probe",
    "browser_action",
]

_QUOTA_ERROR_TOKENS: tuple[str, ...] = (
    "http 402",
    "status_code=402",
    "budget has been exceeded",
    "exceededbudget",
    "max_budget",
    "key budget",
    "team budget",
    "insufficient credits",
    "out of credits",
    "insufficient_quota",
)
_OFFLINE_ERROR_TOKENS: tuple[str, ...] = (
    "apiconnectionerror",
    "connectionerror",
    "getaddrinfo failed",
    "name or service not known",
    "failed to establish a new connection",
    "max retries exceeded with url",
    "network is unreachable",
    "connection refused",
)


def _runner_default_workdir() -> Path:
    from shell.paths import ROOT_DIR

    return Path(ROOT_DIR).resolve()


def _set_session_harness_state(
    session_id: str | None,
    state: str,
    *,
    detail: str = "",
    phase: str = "coding",
    model: str | None = None,
    intent: str | None = None,
) -> None:
    if not session_id:
        return
    try:
        from sanctuary.tools import tools as tools_mod
    except Exception:
        return
    with tools_mod.session_tool_calls_lock:
        previous = tools_mod.session_harness_states.get(session_id, {})
        tools_mod.session_harness_states[session_id] = {
            "state": state,
            "detail": str(detail or "")[:120],
            "phase": str(phase or "coding")[:24],
            "model": previous.get("model", "") if model is None else _format_model_display_name(model),
            "intent": previous.get("intent", "") if intent is None else str(intent)[:120],
            "updated_at": time.time(),
        }


def _set_session_harness_model(session_id: str | None, model: str) -> None:
    if not session_id:
        return
    try:
        from sanctuary.tools import tools as tools_mod
    except Exception:
        return
    name = _format_model_display_name(model)
    with tools_mod.session_tool_calls_lock:
        current = tools_mod.session_harness_states.get(session_id)
        if current is not None:
            current["model"] = name
            current["updated_at"] = time.time()


def _register_active_run(session_id: str, entry: dict[str, Any]) -> None:
    key = session_id or "__default__"
    with _ACTIVE_RUNS_LOCK:
        _ACTIVE_RUNS.setdefault(key, []).append(entry)


def _unregister_active_run(session_id: str, entry: dict[str, Any]) -> None:
    key = session_id or "__default__"
    with _ACTIVE_RUNS_LOCK:
        lst = _ACTIVE_RUNS.get(key)
        if not lst:
            return
        try:
            lst.remove(entry)
        except ValueError:
            pass
        if not lst:
            _ACTIVE_RUNS.pop(key, None)


def steer_active_run(session_id: str, message: str) -> bool:
    """Queue live steering input into an active `run_program` session without starting a new run."""
    clean = str(message or "").strip()
    if not clean:
        return False
    key = session_id or "__default__"
    with _ACTIVE_RUNS_LOCK:
        entries = list(_ACTIVE_RUNS.get(key) or ())
        for entry in reversed(entries):
            q = entry.get("steer_queue")
            if isinstance(q, list):
                q.append(clean)
                _set_session_harness_state(session_id, "running", detail="steering input queued")
                return True
            conv = entry.get("conv")
            if conv is not None and hasattr(conv, "send_message"):
                try:
                    conv.send_message(clean)
                    _set_session_harness_state(session_id, "running", detail="steering input queued")
                    return True
                except Exception:
                    continue
    return False


def cancel_program_session(session_id: str | None) -> bool:
    """Signal all active `run_program` executions (and any `:sub` subagents) for `session_id` to stop and kill live child processes immediately."""
    from shell.utils import lifecycle

    key = session_id or "__default__"
    sub_prefix = f"{key}:"
    if session_id:
        cancelled_sessions.add(session_id)
    with _ACTIVE_RUNS_LOCK:
        entries: list[dict[str, Any]] = []
        for k, lst in list(_ACTIVE_RUNS.items()):
            if k == key or (session_id and k.startswith(sub_prefix)):
                if session_id and k != "__default__":
                    cancelled_sessions.add(k)
                entries.extend(lst)
    if not entries:
        return False
    for entry in entries:
        ev = entry.get("cancel_event")
        if ev is not None:
            ev.set()
        for proc in list(entry.get("active_procs") or ()):
            try:
                lifecycle.kill_process_tree(proc, grace=0.1)
            except Exception:
                pass
        resp = entry.get("active_response")
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass
    return True


def cancel_all_program_sessions() -> int:
    """Signal all active `run_program` sessions across the process to cancel."""
    with _ACTIVE_RUNS_LOCK:
        keys = list(_ACTIVE_RUNS.keys())
    return sum(1 for k in keys if cancel_program_session(None if k == "__default__" else k))


def rollback_cancelled_session(session_id: str | None) -> dict[str, Any] | None:
    """Surgically roll back all workspace & Oasis mutations made during the cancelled turn for `session_id`."""
    from sebile import worktrees

    key = session_id or "__default__"
    with _ACTIVE_RUNS_LOCK:
        entries = list(_ACTIVE_RUNS.get(key) or ())
        prior_res = _LAST_ROLLBACK_RESULTS.pop(key, None)

    summary: dict[str, Any] | None = dict(prior_res) if isinstance(prior_res, dict) else None
    for entry in entries:
        box = entry.get("checkpoint_box")
        if isinstance(box, dict) and isinstance(box.get("ckpt"), dict):
            ckpt = box["ckpt"]
            box["ckpt"] = None
            rb = worktrees.restore_workspace_checkpoint(ckpt, mid_turn=True)
            if rb is not None:
                if summary is None:
                    summary = dict(rb)
                else:
                    summary["restored"] = sorted({*summary.get("restored", ()), *rb.get("restored", ())})
                    summary["removed"] = sorted({*summary.get("removed", ()), *rb.get("removed", ())})
                    summary["oasis_restored"] = bool(summary.get("oasis_restored") or rb.get("oasis_restored"))
                    summary["count"] = len(summary["restored"]) + len(summary["removed"])
    return summary


def _is_cloud_baton_downshift_error(text: str) -> bool:
    """Return True when a Cloud error indicates quota exhaustion or network offline downshift."""
    low = str(text or "").lower()
    if any(tok in low for tok in _QUOTA_ERROR_TOKENS):
        v1_client.mark_quota_exhausted()
        return True
    if ("status_code=500" in low or "http 500" in low or "connection error." in low) and "internal server error" not in low:
        return True
    if any(tok in low for tok in _OFFLINE_ERROR_TOKENS):
        v1_client.mark_endpoint_unreachable()
        return True
    return False


def _compile_program_task(
    user_text: str,
    *,
    history: Sequence[dict[str, Any]] = (),
    coding: bool = True,
    continuation: bool = False,
    memory_context: str = "",
    turn_directive: str = "",
    prior_coding_turn: bool = False,
    coding_meta: Mapping[str, Any] | None = None,
    prefetched_results: Sequence[str] = (),
) -> str:
    """Compile handoff metadata, recent turn history, and user request into a task prompt."""
    sections: list[str] = []
    meta = dict(coding_meta or {})
    preflight = meta.get("coding_preflight") if isinstance(meta.get("coding_preflight"), dict) else None
    last_turn = meta.get("last_coding_turn") if isinstance(meta.get("last_coding_turn"), dict) else None

    if coding and preflight:
        handoff_lines: list[str] = []
        if preflight.get("objective"):
            handoff_lines.append(f"ORIGINAL GOAL: {preflight['objective']}")
        if preflight.get("latest_direction"):
            handoff_lines.append(f"LATEST DIRECTION: {preflight['latest_direction']}")
        if preflight.get("completed"):
            handoff_lines.append(f"COMPLETED: {preflight['completed']}")
        if preflight.get("constraints"):
            handoff_lines.append("CONSTRAINTS: " + " | ".join(str(c) for c in preflight["constraints"]))
        if preflight.get("files"):
            handoff_lines.append("FILES: " + ", ".join(str(f) for f in preflight["files"]))
        if preflight.get("next_action"):
            handoff_lines.append(f"NEXT ACTION: {preflight['next_action']}")
        if preflight.get("checklist"):
            handoff_lines.append("CHECKLIST: " + " -> ".join(str(s) for s in preflight["checklist"]))
        if handoff_lines:
            sections.append("# CODING HANDOFF\n" + "\n".join(handoff_lines))
    elif coding and prior_coding_turn and last_turn:
        prior_lines: list[str] = []
        if last_turn.get("objective"):
            prior_lines.append(f"ORIGINAL GOAL: {last_turn['objective']}")
        if last_turn.get("technical_summary"):
            prior_lines.append(f"PROGRESS: {str(last_turn['technical_summary'])[:1200]}")
        if last_turn.get("edited_files"):
            prior_lines.append("EDITED FILES: " + ", ".join(str(f) for f in last_turn["edited_files"][:12]))
        if prior_lines:
            sections.append("# PRIOR CODING TURN\n" + "\n".join(prior_lines))

    if history:
        recent_lines: list[str] = []
        for msg in list(history)[-6:]:
            if not isinstance(msg, dict):
                continue
            mid = str(msg.get("id") or "")
            if mid.startswith(("itm_", "tool_", "port_", "quest_")):
                continue
            role = "User" if msg.get("role") == "user" else "Sebile"
            body = str(msg.get("technical_summary") or msg.get("text") or "").strip()
            if body:
                recent_lines.append(f"{role}: {body[:1200]}")
            if continuation and msg.get("tool_calls"):
                tc_preview = [
                    f"{tc.get('name')}({json.dumps(tc.get('args') or {}, ensure_ascii=False)[:180]})"
                    for tc in (msg.get("tool_calls") or [])
                    if isinstance(tc, dict) and tc.get("type") == "call"
                ][:8]
                if tc_preview:
                    recent_lines.append("Recent tool calls: " + "; ".join(tc_preview))
        if recent_lines:
            sections.append("# RECENT CONTEXT\n" + "\n".join(recent_lines))

    if prefetched_results:
        pref_text = "\n".join(str(item)[:1000] for item in prefetched_results if str(item or "").strip())
        if pref_text:
            sections.append(f"# PREFETCHED CONTEXT\n{pref_text}")

    if memory_context and not preflight:
        sections.append(f"# MEMORY CONTEXT\n{str(memory_context)[:1600]}")

    if turn_directive:
        sections.append(f"# TURN DIRECTIVE\n{turn_directive.strip()}")

    clean_user = str(user_text or "").strip()
    if sections:
        sections.append(f"# CURRENT TASK\n{clean_user}")
        return "\n\n".join(sections)
    return clean_user


def run_program(
    payload: ProgramPayload,
    task: str,
    workdir: Path | str,
    *,
    session_id: str = "default",
    read_only: bool = False,
    cancel_event: threading.Event | None = None,
    on_tool_call: Callable[[dict[str, Any]], None] | None = None,
    temperature: float = 0.2,
    base_url: str | None = None,
    api_key: str | None = None,
    scratch_dir: Path | str | None = None,
    timeout: float = 120.0,
    image_data_url: str | None = None,
    checkpoint_box: dict[str, Any] | None = None,
    initial_messages: list[dict[str, Any]] | None = None,
    require_coding_gate: bool = False,
) -> RunResult:
    """Execute a `ProgramPayload` in a bounded `/v1/chat/completions` tool loop and return `RunResult`."""
    if not isinstance(payload, ProgramPayload):
        raise TypeError(f"payload must be a ProgramPayload, got {type(payload).__name__}")
    if not isinstance(task, str) or not task.strip():
        raise ValueError("task must be a non-empty string")
    if not isinstance(workdir, (str, os.PathLike)):
        raise TypeError(f"workdir must be str or PathLike, got {type(workdir).__name__}")

    run_started_t0 = time.monotonic()
    resolved_workdir = Path(workdir).expanduser().resolve()
    if not resolved_workdir.is_dir():
        raise FileNotFoundError(f"workdir does not exist or is not a directory: {resolved_workdir}")

    resolved_scratch = Path(scratch_dir).expanduser().resolve() if scratch_dir is not None else None
    clean_session_id = str(session_id or "default").strip() or "default"

    system_prompt = _build_worker_system_prompt(
        payload,
        resolved_workdir,
        require_coding_gate=bool(require_coding_gate),
    )
    target_model, target_tier = _resolve_program_model_target(payload, base_url=base_url)
    init_working_model, init_ctx_win = _resolve_working_model_and_context(target_tier, target_model, base_url)
    sliding = compute_sliding_context_budgets(
        init_ctx_win,
        explicit_token_budget=payload.token_budget,
    )

    ctx = ToolContext(
        workdir=resolved_workdir,
        program_id=payload.id,
        session_id=clean_session_id,
        scratch_dir=resolved_scratch,
        read_only=read_only,
        timeout_s=float(timeout),
        coding_gated=bool(require_coding_gate),
        model_name=init_working_model,
        context_window_tokens=sliding["context_window_tokens"],
        compaction_limit_tokens=sliding["compaction_limit_tokens"],
        effective_token_budget=sliding["effective_token_budget"],
        allowed_tools=tuple(payload.allowed_tools) if payload.allowed_tools else None,
    )
    tool_schemas = (
        get_tool_schemas(
            payload.allowed_tools,
            read_only=read_only,
            coding_gated=ctx.coding_gated,
            coding_active=ctx.coding_active,
        )
        if payload.allowed_tools
        else []
    )
    coding_notes_permitted = bool(
        payload.allowed_tools
        and "add_coding_note" in resolve_allowed_tool_names(payload.allowed_tools, read_only=read_only)
    )
    baseline = _snapshot_workdir(resolved_workdir)

    if image_data_url and str(image_data_url).strip():
        user_content: Any = [
            {"type": "text", "text": task.strip()},
            {"type": "image_url", "image_url": {"url": str(image_data_url).strip()}},
        ]
    else:
        user_content = task.strip()

    if initial_messages:
        messages = [dict(m) for m in initial_messages]
    else:
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ]
    tool_call_log: list[dict[str, Any]] = []
    iterations = 0
    tokens_used = 0
    last_content = ""
    last_sig = ""
    consecutive_same_sig = 0
    recent_step_records: list[tuple[str, str, bool]] = []
    seen_call_outcomes: set[tuple[str, str]] = set()
    notes_since_action = 0
    premature_end_blocked = False
    seen_note_bodies: set[str] = set()
    zero_novelty_streak = 0
    consecutive_tool_errors = 0
    calls_since_last_note = 0
    checkpoint_pending_note = False
    force_post_action_compact = False
    has_coding_tools = _payload_has_coding_tools(payload)
    step_logit_bias: dict[str, float] | None = None
    if not has_coding_tools and (
        target_tier == "local"
        or (base_url and v1_client.is_local_endpoint(base_url))
    ):
        try:
            from sanctuary.core.banned_words import get_logit_bias_dict

            step_logit_bias = get_logit_bias_dict(base_url or v1_client.resolve_local_v1_base_url()) or None
        except Exception:
            step_logit_bias = None
    touched_harness_state = False
    last_resolved_model = target_model or init_working_model
    retried_empty_visible = False
    unclosed_coding_nudges = 0
    suppressed_coding_text_turns = 0
    last_prompt_tokens = 0
    peak_prompt_tokens = 0
    notified_compaction_thresholds: set[int] = set()
    _unlocked_schemas = (
        get_tool_schemas(
            payload.allowed_tools,
            read_only=read_only,
            coding_gated=ctx.coding_gated,
            coding_active=True,
        )
        if payload.allowed_tools
        else []
    )
    _unlocked_schema_chars = len(json.dumps(_unlocked_schemas, ensure_ascii=False)) if _unlocked_schemas else 0
    _base_prompt_chars = _estimate_messages_chars(messages[:2], _unlocked_schema_chars)

    run_cancel_ev = cancel_event if cancel_event is not None else threading.Event()
    steer_queue: list[str] = []
    active_procs: set[subprocess.Popen[Any]] = set()
    active_entry: dict[str, Any] = {
        "cancel_event": run_cancel_ev,
        "steer_queue": steer_queue,
        "checkpoint_box": checkpoint_box,
        "active_procs": active_procs,
        "active_response": None,
    }

    def _track_proc(proc: subprocess.Popen[Any]) -> None:
        with _ACTIVE_RUNS_LOCK:
            active_procs.add(proc)
        if run_cancel_ev.is_set() or (clean_session_id and clean_session_id in cancelled_sessions):
            from shell.utils import lifecycle

            lifecycle.kill_process_tree(proc, grace=0.1)

    def _untrack_proc(proc: subprocess.Popen[Any]) -> None:
        with _ACTIVE_RUNS_LOCK:
            active_procs.discard(proc)

    def _set_active_resp(resp: Any) -> None:
        with _ACTIVE_RUNS_LOCK:
            active_entry["active_response"] = resp
        if resp is not None and (run_cancel_ev.is_set() or (clean_session_id and clean_session_id in cancelled_sessions)):
            try:
                resp.close()
            except Exception:
                pass

    ctx.cancel_event = run_cancel_ev
    ctx.register_process = _track_proc
    ctx.unregister_process = _untrack_proc
    _register_active_run(clean_session_id, active_entry)
    if has_coding_tools:
        _set_session_harness_state(
            clean_session_id,
            "running",
            phase="plan" if read_only else "coding",
            model=init_working_model or target_model or target_tier,
            detail="",
        )
        touched_harness_state = True

    def _is_cancelled() -> bool:
        if run_cancel_ev.is_set():
            return True
        return bool(clean_session_id and clean_session_id in cancelled_sessions)

    def _drain_steer_queue() -> None:
        with _ACTIVE_RUNS_LOCK:
            pending = list(steer_queue)
            steer_queue.clear()
        for msg_text in pending:
            messages.append({"role": "user", "content": msg_text})

    def _finish(status: str, summary: str = "", error: str | None = None) -> RunResult:
        eff_summary = summary or ctx.end_coding_summary
        diff_text = _capture_workdir_diff(resolved_workdir, baseline)
        res = RunResult(
            status=status,
            summary=eff_summary,
            diff=diff_text,
            tool_calls=tool_call_log,
            iterations=iterations,
            tokens_used=tokens_used,
            program_id=payload.id,
            error=error,
        )
        if has_coding_tools or require_coding_gate:
            tool_counts: dict[str, int] = {}
            tool_errors = 0
            for tc in tool_call_log:
                tname = str(tc.get("name") or "tool")
                tool_counts[tname] = tool_counts.get(tname, 0) + 1
                if not tc.get("ok", True):
                    tool_errors += 1
            summary_row = {
                "phase": "coding_run",
                "session_id": clean_session_id,
                "program_id": payload.id,
                "requested_gear": payload.model_tier,
                "effective_gear": target_tier,
                "model": ctx.model_name or last_resolved_model,
                "context_window_tokens": ctx.context_window_tokens,
                "compaction_limit_tokens": ctx.compaction_limit_tokens,
                "effective_token_budget": ctx.effective_token_budget,
                "tokens_used": tokens_used,
                "peak_prompt_tokens": peak_prompt_tokens,
                "turns": iterations,
                "tool_calls": len(tool_call_log),
                "tool_counts": tool_counts,
                "tool_errors": tool_errors,
                "suppressed_coding_text_turns": suppressed_coding_text_turns,
                "status": "finished" if status == "completed" else status,
                "stop_reason": (
                    "end_coding"
                    if (status == "completed" and ctx.coding_ended)
                    else ("direct_reply" if status == "completed" else status)
                ),
                "duration_s": round(time.monotonic() - run_started_t0, 2),
                "mutated_files": bool(diff_text),
                "edited_files": [ln[6:] for ln in diff_text.splitlines() if ln.startswith("+++ b/")],
                "error": error or "",
            }
            _write_harness_log(summary_row)
            if status != "completed" or tool_errors > 0:
                _write_harness_log(
                    {
                        "kind": "debug_run",
                        "summary": summary_row,
                        "user_report": eff_summary[:2000],
                        "error": error or "",
                        "events": [
                            {
                                "iteration": e.get("iteration"),
                                "name": e.get("name"),
                                "ok": e.get("ok"),
                                "duration_ms": e.get("duration_ms"),
                                "output_head": str(e.get("output") or "")[:400],
                            }
                            for e in tool_call_log[-15:]
                        ],
                    }
                )
        return res

    try:
        while True:
            eff_budget = sliding["effective_token_budget"]
            if _is_cancelled():
                return _finish("cancelled", last_content or ctx.end_coding_summary or "Run cancelled.", error="Run cancelled")
            if eff_budget > 0 and tokens_used >= eff_budget:
                budget_msg = f"Exceeded token_budget ({tokens_used}/{eff_budget})."
                return _finish("token_budget", last_content or ctx.end_coding_summary or budget_msg, error=budget_msg)

            _drain_steer_queue()
            tool_schemas = (
                get_tool_schemas(
                    payload.allowed_tools,
                    read_only=read_only,
                    coding_gated=ctx.coding_gated,
                    coding_active=ctx.coding_active,
                )
                if payload.allowed_tools
                else []
            )
            _schema_chars = len(json.dumps(tool_schemas, ensure_ascii=False)) if tool_schemas else 0
            _base_gate = sliding["char_gate"]
            _live_occ_ratio = (
                (last_prompt_tokens / float(sliding["compaction_limit_tokens"]))
                if (last_prompt_tokens > 0 and sliding["compaction_limit_tokens"] > 0)
                else 0.0
            )
            if force_post_action_compact:
                force_post_action_compact = False
                _compact_tool_history(
                    messages,
                    keep_recent=2,
                    char_gate=int(_base_gate * 0.55),
                    schema_chars=_schema_chars,
                    per_tool_cap=sliding["per_tool_chars"],
                    assistant_cap=sliding["assistant_chars"],
                )
                notified_compaction_thresholds.clear()
            elif _live_occ_ratio >= 0.70:
                _keep_recent = max(2, sliding["keep_recent"] - 1) if _live_occ_ratio >= 0.80 else sliding["keep_recent"]
                _compact_tool_history(
                    messages,
                    keep_recent=_keep_recent,
                    char_gate=int(_base_gate * 0.70),
                    schema_chars=_schema_chars,
                    per_tool_cap=sliding["per_tool_chars"],
                    assistant_cap=sliding["assistant_chars"],
                )
                notified_compaction_thresholds.clear()
            iterations += 1

            step_kwargs: dict[str, Any] = {
                "model": target_model,
                "tier": target_tier,
                "temperature": temperature,
                "tools": tool_schemas or None,
                "tool_choice": "auto",
                "timeout": float(timeout),
                "base_url": base_url,
                "api_key": api_key,
                "cancel_event": run_cancel_ev,
                "on_response_open": _set_active_resp,
            }
            if step_logit_bias:
                step_kwargs["logit_bias"] = step_logit_bias

            try:
                step = v1_client.chat_completion_step(messages, **step_kwargs)
            except Exception as exc:
                if _is_cancelled():
                    return _finish("cancelled", last_content or "Run cancelled.", error="Run cancelled")
                err_low = str(exc or "").lower()
                is_ctx_overflow = any(
                    tok in err_low
                    for tok in (
                        "exceed_context_size_error",
                        "exceeds the available context size",
                        "maximum context length",
                        "context_length_exceeded",
                        "prompt is too long",
                    )
                )
                if not is_ctx_overflow:
                    return _finish("failed", last_content, error=f"{type(exc).__name__}: {exc}")
                m_ctx = re.search(r'"n_ctx"\s*:\s*(\d+)', str(exc))
                m_ptok = re.search(r'"n_prompt_tokens"\s*:\s*(\d+)', str(exc))
                reported_ctx = int(m_ctx.group(1)) if m_ctx else working_ctx_win
                reported_ptok = int(m_ptok.group(1)) if m_ptok else 0
                cur_est_chars = _estimate_messages_chars(messages, _schema_chars)
                if reported_ptok > 0 and reported_ctx > 0:
                    target_ptok = max(2048, int(reported_ctx * 0.72))
                    shrink_ratio = min(0.75, target_ptok / float(reported_ptok))
                    emergency_gate = max(4096, int(cur_est_chars * shrink_ratio))
                else:
                    emergency_gate = max(4096, int(cur_est_chars * 0.60))
                _compact_tool_history(
                    messages,
                    keep_recent=1,
                    char_gate=emergency_gate,
                    schema_chars=_schema_chars,
                    per_tool_cap=320,
                    assistant_cap=400,
                )
                if _estimate_messages_chars(messages, _schema_chars) >= cur_est_chars:
                    return _finish("failed", last_content, error=f"{type(exc).__name__}: {exc}")
                try:
                    step = v1_client.chat_completion_step(messages, **step_kwargs)
                except Exception as retry_exc:
                    if _is_cancelled():
                        return _finish("cancelled", last_content or "Run cancelled.", error="Run cancelled")
                    return _finish("failed", last_content, error=f"{type(retry_exc).__name__}: {retry_exc}")

            if _is_cancelled() or step.get("finish_reason") == "cancelled":
                cancelled_text = str(step.get("content") or "").strip() or last_content or "Run cancelled."
                return _finish("cancelled", cancelled_text, error="Run cancelled")

            if step.get("model"):
                last_resolved_model = str(step["model"])
                _set_session_harness_model(clean_session_id, last_resolved_model)

            usage = step.get("usage") or {}
            try:
                tokens_used += max(0, int(usage.get("total_tokens") or 0))
            except (TypeError, ValueError):
                pass
            try:
                step_prompt_toks = max(0, int(usage.get("prompt_tokens") or 0))
                if step_prompt_toks > 0:
                    last_prompt_tokens = step_prompt_toks
                    if step_prompt_toks > peak_prompt_tokens:
                        peak_prompt_tokens = step_prompt_toks
            except (TypeError, ValueError):
                pass

            working_model, working_ctx_win = _resolve_working_model_and_context(
                target_tier,
                target_model,
                base_url,
                resolved_model=last_resolved_model,
            )
            sliding = compute_sliding_context_budgets(
                working_ctx_win,
                explicit_token_budget=payload.token_budget,
            )
            eff_budget = sliding["effective_token_budget"]
            ctx.model_name = working_model
            ctx.context_window_tokens = sliding["context_window_tokens"]
            ctx.effective_token_budget = eff_budget

            _work_gate_chars = max(4_000, sliding["char_gate"] - _base_prompt_chars)
            _work_chars = _estimate_messages_chars(messages[2:], 0)
            _gate_toks = max(512, (_work_gate_chars + 3) // 4)
            _char_toks = (_work_chars + 3) // 4
            _tok_ceil = (
                min(sliding["compaction_limit_tokens"], payload.token_budget)
                if payload.token_budget > 0
                else sliding["compaction_limit_tokens"]
            )
            _pre_char_ratio = (_work_chars / float(_work_gate_chars)) if _work_gate_chars > 0 else 0.0
            _pre_tok_used = last_prompt_tokens
            _pre_tok_ratio = (_pre_tok_used / float(_tok_ceil)) if (_tok_ceil > 0 and _pre_tok_used > 0) else 0.0
            if _pre_char_ratio >= _pre_tok_ratio:
                ctx.compaction_limit_tokens = sliding["compaction_limit_tokens"]
                ctx.context_used_tokens = min(sliding["compaction_limit_tokens"], _char_toks)
            else:
                ctx.compaction_limit_tokens = _tok_ceil
                ctx.context_used_tokens = min(_tok_ceil, _pre_tok_used)

            was_coding_active = bool(ctx.coding_active)
            raw_step_content = str(step.get("content") or "").strip()
            if was_coding_active:
                if _strip_thinking_blocks(raw_step_content):
                    suppressed_coding_text_turns += 1
                content = ""
            else:
                content = raw_step_content
                if content:
                    last_content = content
            step_tcs = list(step.get("tool_calls") or [])
            truncated = bool(step.get("truncated_tool_call"))

            if eff_budget > 0 and tokens_used > eff_budget:
                budget_msg = f"Exceeded token_budget ({tokens_used}/{eff_budget})."
                return _finish("token_budget", content or last_content or ctx.end_coding_summary or budget_msg, error=budget_msg)

            if not step_tcs and truncated:
                if content:
                    messages.append({"role": "assistant", "content": content})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Your previous tool call was truncated by output length before arguments completed. "
                            "Use a smaller targeted edit (`apply_patch`) or split the change into smaller steps."
                        ),
                    }
                )
                continue

            if not step_tcs:
                checkpoint_pending_note = False
                if was_coding_active and ctx.coding_gated and not ctx.coding_ended:
                    if unclosed_coding_nudges < 2:
                        unclosed_coding_nudges += 1
                        messages.append(
                            {
                                "role": "user",
                                "content": (
                                    "[harness notice: Emitted text during an active coding session was suppressed because "
                                    "it is not written to your coding diary. Record essential technical notes via "
                                    "`add_coding_note`, continue using your unlocked coding tools, or call "
                                    "`end_coding(summary=...)` to close the coding session and reply to the user.]"
                                ),
                            }
                        )
                        continue
                    return _finish("completed", ctx.end_coding_summary or last_content, error=None)

                visible_content = _strip_thinking_blocks(raw_step_content)
                if (
                    not visible_content
                    and (bool(raw_step_content) or bool(step.get("had_reasoning")))
                    and not retried_empty_visible
                ):
                    retried_empty_visible = True
                    if raw_step_content:
                        messages.append({"role": "assistant", "content": raw_step_content})
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "You emitted internal reasoning without a user-visible response. "
                                "Provide your concise final response outside <think> tags now."
                            ),
                        }
                    )
                    continue
                if not raw_step_content and not step.get("model"):
                    reason = v1_client.v1_unavailable_reason(require_coop_extensions=False) or "No /v1 response received"
                    return _finish("failed", "", error=reason)
                # Strip any leaked bracketed tool-call traces (e.g. [sebile:start_coding(...)]) from final user text
                cleaned_final = re.sub(r"\[sebile:[a-zA-Z0-9_]+\([^\]]*\)\]", "", visible_content or raw_step_content).strip()
                if not cleaned_final and ctx.coding_ended:
                    if not retried_empty_visible:
                        retried_empty_visible = True
                        messages.append(
                            {
                                "role": "user",
                                "content": (
                                    "Your previous output contained raw tool-call syntax instead of a reply. "
                                    "Write a concise, natural conversational response summarizing what you found or did."
                                ),
                            }
                        )
                        continue
                    cleaned_final = str(ctx.end_coding_summary or "").strip()

                check_head = (cleaned_final or raw_step_content)[:7].upper()
                if check_head == "FAILED:":
                    raw_err = cleaned_final or raw_step_content
                    err_detail = raw_err[7:].strip() or raw_err
                    return _finish("failed", cleaned_final or raw_step_content, error=err_detail)
                return _finish("completed", cleaned_final or ctx.end_coding_summary, error=None)

            normalized_tcs, openai_tcs = _format_openai_assistant_tool_calls(step_tcs, iterations)
            if not normalized_tcs:
                if content[:7].upper() == "FAILED:":
                    err_detail = content[7:].strip() or content
                    return _finish("failed", content, error=err_detail)
                return _finish("completed", content or ctx.end_coding_summary, error=None)

            # Also suppress prose emitted on the start_coding transition message itself so only post-end_coding prose is kept
            entering_coding_now = any(tc_name == "start_coding" for _, tc_name, _, _ in normalized_tcs)
            stored_assistant_content = "" if (was_coding_active or entering_coding_now) else content
            if entering_coding_now and content:
                last_content = ""

            messages.append(
                {
                    "role": "assistant",
                    "content": stored_assistant_content,
                    "tool_calls": openai_tcs,
                }
            )

            for tc_id, tc_name, tc_args, parse_error in normalized_tcs:
                if _is_cancelled():
                    return _finish("cancelled", last_content or "Run cancelled.", error="Run cancelled")

                t0 = time.monotonic()
                tools_mod = None
                live_entry: dict[str, Any] | None = None
                len_after_insert = 0
                try:
                    from sanctuary.tools import tools as _tmod

                    with _tmod.session_tool_calls_lock:
                        is_live_turn = bool(_tmod.session_turn_active.get(clean_session_id))
                    if is_live_turn:
                        tools_mod = _tmod
                        if not touched_harness_state:
                            _set_session_harness_state(
                                clean_session_id,
                                "running",
                                phase="plan" if read_only else ("coding" if has_coding_tools else "assistant"),
                                model=last_resolved_model or target_model or target_tier,
                                detail=f"Running {tc_name}.",
                            )
                            touched_harness_state = True
                        with tools_mod.session_tool_calls_lock:
                            current_intent = str(
                                (tools_mod.session_harness_states.get(clean_session_id) or {}).get("intent", "")
                            ).strip()
                            live_entry = {
                                "id": tc_id,
                                "name": f"sebile:{tc_name}",
                                "args": dict(tc_args),
                                "status": "running",
                                "response": "",
                                "intent": current_intent,
                                "start_time": time.time(),
                                "duration": 0.0,
                            }
                            calls = tools_mod.session_tool_calls.setdefault(clean_session_id, [])
                            calls.append(live_entry)
                            len_after_insert = len(calls)
                except Exception:
                    tools_mod = None
                    live_entry = None

                if parse_error:
                    raw_out = f"Error: Invalid JSON arguments for '{tc_name}': {parse_error}"
                else:
                    raw_out = execute_tool(
                        tc_name,
                        tc_args,
                        ctx,
                        allowed_tools=payload.allowed_tools,
                        catch_errors=True,
                    )
                compacted = _cap_tool_output(raw_out)

                if tools_mod is not None and live_entry is not None:
                    with tools_mod.session_tool_calls_lock:
                        calls = tools_mod.session_tool_calls.get(clean_session_id) or []
                        if len(calls) > len_after_insert:
                            try:
                                calls.remove(live_entry)
                            except ValueError:
                                pass
                        else:
                            try:
                                idx = calls.index(live_entry)
                            except ValueError:
                                idx = -1
                            if idx >= 0:
                                calls[idx] = {
                                    **live_entry,
                                    "status": "completed" if not compacted.startswith("Error:") else "failed",
                                    "response": compacted[:1000],
                                    "duration": round(time.monotonic() - t0, 2),
                                }

                if tc_name == "run_command" and not compacted.startswith("Error:"):
                    _cmd_str = str((tc_args or {}).get("command") or "").lower()
                    if any(k in _cmd_str for k in ("forge-pack", "build", "pytest", "node --test")):
                        compacted += (
                            "\n\n[harness notice: Command succeeded. If this completes a plan step, "
                            "mark it done via `update_plan_step` now — or call `end_coding` if all steps are complete.]"
                        )

                if tc_name in ("apply_patch", "write_file", "edit_file", "delete_file", "move_file"):
                    notes_since_action = 0
                    if not compacted.startswith("Error:"):
                        force_post_action_compact = True
                        compacted += (
                            "\n\n[harness notice: Edit succeeded. If this completes a plan step, "
                            "mark it done via `update_plan_step` now — or call `end_coding` if all steps are complete.]"
                        )
                elif tc_name == "update_plan_step" and str((tc_args or {}).get("status") or "").lower() in ("done", "completed"):
                    if not compacted.startswith("Error:"):
                        force_post_action_compact = True
                elif tc_name == "add_coding_note":
                    notes_since_action += 1
                    raw_note_txt = " ".join(
                        str((tc_args or {}).get("content") or (tc_args or {}).get("note") or (tc_args or {}).get("text") or "").split()
                    ).strip().lower()
                    if raw_note_txt and raw_note_txt in seen_note_bodies:
                        compacted = (
                            "Error: Duplicate add_coding_note blocked (this note is already on your whiteboard). "
                            "Act on your findings now using apply_patch, run_command, or end_coding."
                        )
                    elif notes_since_action > 6:
                        compacted = (
                            "Error: 6 notes saved without acting—time to execute. "
                            "Make your edit via apply_patch or run verification via run_command (which resets your note budget) before saving more notes."
                        )
                    elif raw_note_txt:
                        seen_note_bodies.add(raw_note_txt)

                sig = f"{tc_name}:{json.dumps(tc_args, sort_keys=True, ensure_ascii=False)}"
                norm_out = re.sub(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", "<uuid>", compacted, flags=re.IGNORECASE)
                out_fp = hashlib.sha1(norm_out.encode("utf-8", errors="replace")).hexdigest()[:16]
                call_ok = not compacted.startswith("Error:")
                is_productive_tool = tc_name in (
                    "write_file",
                    "apply_patch",
                    "edit_file",
                    "delete_file",
                    "move_file",
                    "start_coding",
                    "end_coding",
                )
                outcome_key = (sig, out_fp)
                is_novel_outcome = outcome_key not in seen_call_outcomes
                seen_call_outcomes.add(outcome_key)

                if sig == last_sig and not is_novel_outcome:
                    consecutive_same_sig += 1
                elif sig == last_sig and is_novel_outcome:
                    consecutive_same_sig = 1
                else:
                    last_sig = sig
                    consecutive_same_sig = 1

                if not call_ok:
                    consecutive_tool_errors += 1
                else:
                    consecutive_tool_errors = 0

                if tc_name in ("add_coding_note", "end_coding"):
                    calls_since_last_note = 0
                    checkpoint_pending_note = False
                    if tc_name == "add_coding_note":
                        notified_compaction_thresholds.clear()
                    if tc_name == "end_coding":
                        current_diff = _capture_workdir_diff(resolved_workdir, baseline)
                        is_readonly_plan = "[PLAN MODE ACTIVE]" in str(task or "")
                        has_plan_ctx = "ACTIVE IMPLEMENTATION PLAN" in str(task or "") or any(
                            tc.get("name") == "update_plan_step" for tc in tool_call_log
                        )
                        if not is_readonly_plan and has_plan_ctx and not current_diff and not premature_end_blocked:
                            premature_end_blocked = True
                            compacted = (
                                "Error: Cannot finalize coding session yet — you have an active implementation plan and zero files have been modified in the workspace. "
                                "Apply your edit now using apply_patch and run pytest via run_command before calling end_coding."
                            )
                        else:
                            real_edits_summary = _summarize_real_edits(
                                current_diff,
                                tool_call_log,
                            )
                            try:
                                parsed_end = json.loads(compacted)
                                if isinstance(parsed_end, dict):
                                    parsed_end["real_edits"] = real_edits_summary
                                    compacted = json.dumps(parsed_end, ensure_ascii=False)
                            except Exception:
                                pass
                            try:
                                from sanctuary.tools.journals import compact_coding_whiteboard
                                compact_coding_whiteboard(
                                    payload.id,
                                    extra_summary=f"Workspace edits: {real_edits_summary}",
                                    session_id=clean_session_id,
                                )
                            except Exception:
                                pass
                            for m in messages:
                                if m.get("role") == "tool" and m.get("name") == "add_coding_note":
                                    m["content"] = "[whiteboard note recorded]"
                                elif m.get("role") == "assistant" and isinstance(m.get("tool_calls"), list):
                                    for tc_obj in m["tool_calls"]:
                                        fn_obj = tc_obj.get("function") or {}
                                        if fn_obj.get("name") == "add_coding_note":
                                            fn_obj["arguments"] = "{}"
                            compacted += (
                                f"\n[Coding session finalized. Real workspace edits: {real_edits_summary} "
                                "Accurately reflect these actual file changes (or lack of changes) in your concise, "
                                "conversational reply to the user without repeating raw coding notes.]"
                            )
                elif tc_name != "start_coding":
                    calls_since_last_note += 1

                if is_productive_tool or is_novel_outcome:
                    zero_novelty_streak = 0
                else:
                    zero_novelty_streak += 1

                recent_step_records.append((sig, out_fp, is_productive_tool))
                if len(recent_step_records) > 24:
                    del recent_step_records[:-24]

                cycle_reps = 0
                for period in (2, 3):
                    if len(recent_step_records) >= period * 2:
                        pat = recent_step_records[-period:]
                        if not any(item[2] for item in pat):
                            reps = 1
                            pos = len(recent_step_records) - period
                            while pos >= period and recent_step_records[pos - period : pos] == pat:
                                reps += 1
                                pos -= period
                            if reps > cycle_reps:
                                cycle_reps = reps

                if consecutive_same_sig >= 3 or cycle_reps >= 2 or zero_novelty_streak >= 4:
                    compacted += (
                        "\n[runner notice: repeated identical tool pattern without new information or state change; "
                        "change strategy, inspect a different target, record findings via add_coding_note, or conclude.]"
                    )

                log_entry = {
                    "id": tc_id,
                    "iteration": iterations,
                    "name": tc_name,
                    "args": dict(tc_args),
                    "output": compacted,
                    "ok": not compacted.startswith("Error:"),
                    "duration_ms": int((time.monotonic() - t0) * 1000),
                }
                tool_call_log.append(log_entry)
                if tc_name == "start_coding" or any(t.get("name") == "start_coding" for t in tool_call_log):
                    try:
                        from shell.paths import LOGS_DIR
                        _asst_text = ""
                        _asst_reasoning = ""
                        for _m in reversed(messages):
                            if _m.get("role") == "assistant":
                                _asst_text = str(_m.get("content") or "")[:1200]
                                _asst_reasoning = str(_m.get("reasoning_content") or "")[:1200]
                                break
                        _trace_row = {
                            "iso_ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                            "session_id": getattr(ctx, "session_id", ""),
                            "program_id": getattr(ctx, "program_id", ""),
                            "iteration": iterations,
                            "name": tc_name,
                            "args": dict(tc_args),
                            "ok": log_entry["ok"],
                            "duration_ms": log_entry["duration_ms"],
                            "assistant_text": _asst_text,
                            "reasoning": _asst_reasoning,
                            "output": compacted[:1200],
                        }
                        _trace_path = Path(LOGS_DIR) / "sebile_coding_turns.jsonl"
                        _trace_path.parent.mkdir(parents=True, exist_ok=True)
                        with _trace_path.open("a", encoding="utf-8") as _tf:
                            _tf.write(json.dumps(_trace_row, ensure_ascii=False) + "\n")
                    except Exception:
                        pass
                if callable(on_tool_call):
                    on_tool_call(dict(log_entry))

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "name": tc_name,
                        "content": compacted,
                    }
                )

                if consecutive_same_sig >= 5:
                    return _finish(
                        "failed",
                        last_content or ctx.end_coding_summary or "",
                        error=f"Runaway loop detected: identical tool call '{tc_name}' repeated {consecutive_same_sig} times with identical output.",
                    )
                if cycle_reps >= 3:
                    return _finish(
                        "failed",
                        last_content or ctx.end_coding_summary or "",
                        error=f"Runaway loop detected: repeating tool cycle ({cycle_reps}x) without progress.",
                    )
                if consecutive_tool_errors >= 6:
                    return _finish(
                        "failed",
                        last_content or ctx.end_coding_summary or "",
                        error=f"Runaway loop detected: {consecutive_tool_errors} consecutive failing tool calls without recovery.",
                    )
                if zero_novelty_streak >= 6:
                    return _finish(
                        "failed",
                        last_content or ctx.end_coding_summary or "",
                        error=f"Runaway loop detected: {zero_novelty_streak} consecutive tool calls produced zero new information or state changes.",
                    )

            _only_started_coding = all(tc_name == "start_coding" for _, tc_name, _, _ in normalized_tcs)
            if (
                coding_notes_permitted
                and (ctx.coding_active or not ctx.coding_gated)
                and not ctx.coding_ended
                and not _only_started_coding
                and messages
                and messages[-1].get("role") == "tool"
            ):
                _post_work_gate_chars = max(4_000, sliding["char_gate"] - _base_prompt_chars)
                _post_work_chars = _estimate_messages_chars(messages[2:], 0)
                _post_gate_toks = max(512, (_post_work_gate_chars + 3) // 4)
                _post_char_toks = (_post_work_chars + 3) // 4
                _post_char_ratio = (_post_work_chars / float(_post_work_gate_chars)) if _post_work_gate_chars > 0 else 0.0
                _post_tok_used = last_prompt_tokens
                _post_tok_ratio = (_post_tok_used / float(_tok_ceil)) if (_tok_ceil > 0 and _post_tok_used > 0) else 0.0
                if _post_char_ratio >= _post_tok_ratio:
                    _active_limit = _post_gate_toks
                    _active_used = min(_post_gate_toks, _post_char_toks)
                    _active_ratio = _post_char_ratio
                else:
                    _active_limit = _tok_ceil
                    _active_used = min(_tok_ceil, _post_tok_used)
                    _active_ratio = _post_tok_ratio
                ctx.compaction_limit_tokens = _active_limit
                ctx.context_used_tokens = _active_used

                if _active_ratio >= 0.70 and 70 not in notified_compaction_thresholds:
                    notified_compaction_thresholds.add(70)
                    _toks_left = max(0, _active_limit - _active_used)
                    _pct_used = min(100, max(70, int(_active_ratio * 100)))
                    _notice = (
                        f"\n\n[harness context notice: {_pct_used}% context reached "
                        f"(~{_toks_left} tokens remaining before compaction limit {_active_limit} / "
                        f"window {ctx.context_window_tokens}). "
                        "Save any essential file:line findings, root causes, or WIP invariants via "
                        "`add_coding_note` now so they survive context compaction.]"
                    )
                    if messages:
                        messages[-1]["content"] = str(messages[-1].get("content") or "") + _notice
                    if tool_call_log:
                        tool_call_log[-1]["output"] = str(tool_call_log[-1].get("output") or "") + _notice
                elif calls_since_last_note >= 12:
                    calls_since_last_note = 0
                    _cadence_notice = (
                        "\n\n[harness notice: 12 tool calls since your last whiteboard note. "
                        "Save your key file:line findings via `add_coding_note` now, or call "
                        "`end_coding` if you have enough evidence to answer.]"
                    )
                    if messages:
                        messages[-1]["content"] = str(messages[-1].get("content") or "") + _cadence_notice
                    if tool_call_log:
                        tool_call_log[-1]["output"] = str(tool_call_log[-1].get("output") or "") + _cadence_notice

            _drain_steer_queue()
            if eff_budget > 0 and tokens_used >= eff_budget:
                budget_msg = f"Exceeded token_budget ({tokens_used}/{eff_budget})."
                return _finish("token_budget", last_content or ctx.end_coding_summary or budget_msg, error=budget_msg)

    finally:
        _unregister_active_run(clean_session_id, active_entry)
        if touched_harness_state:
            _set_session_harness_state(clean_session_id, "idle", detail="", phase="")
