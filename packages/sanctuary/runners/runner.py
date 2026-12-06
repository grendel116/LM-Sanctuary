import asyncio
import contextvars
import copy
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

# --- DEFINE GLOBALS FIRST BEFORE LOCAL IMPORTS ---
cancelled_sessions = set()
voice_call_sessions = set()

import httpx
from dotenv import load_dotenv

project_root = Path(__file__).resolve().parent.parent
PROGRAMS_DIR = project_root / "core" / "programs"

# Local imports follow below...
import sanctuary.tools.tools as tools
from sanctuary.variables.settings import get_local_server_headers
from sanctuary.adapters.history_adapters import OsHistoryAdapter
from sanctuary.core.mood_inversion import get_directive, is_enabled, new_state, update_state
from sanctuary.runners.program import get_active_program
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
from sanctuary.utils.session_data import read_session_data, write_session_data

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
    from sanctuary.runners.program import get_active_user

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
    "file_editor",
    "grep",
    "glob",
    "terminal",
    "task",
    "task_tracker",
    "invoke_skill",
    "update_plan_step",
    "delegate_coding",
})


_OASIS_EMBODIMENT_CMDS = frozenset({"perceive", "act"})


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
        if _extract_fenced_sanctuary_plan(str(msg.get("text") or "")):
            return True
        for tc in msg.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            raw_name = str(tc.get("name") or "")
            clean_name = raw_name.removeprefix("openhands:").removeprefix("antigravity:")
            if clean_name in _CODING_TOOL_NAMES:
                return True
            if clean_name == "oasis_engine":
                cmd = str((tc.get("args") or {}).get("command") or "").strip().lower()
                if cmd and cmd not in _OASIS_EMBODIMENT_CMDS:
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
    """Return `(edited_files, read_files, oasis_forms)` extracted from OpenHands tool call pairs."""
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
        clean_name = raw_name.removeprefix("openhands:").removeprefix("antigravity:")
        args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
        if clean_name == "file_editor":
            cmd = str(args.get("command") or "").strip().lower()
            p = str(args.get("path") or "").strip()
            if _looks_like_file_path(p):
                if cmd in ("create", "str_replace", "insert"):
                    _add(edited, seen_ed, p)
                elif cmd == "view":
                    _add(read, seen_rd, p)
        elif clean_name == "oasis_engine":
            cmd = str(args.get("command") or "").strip().lower()
            eid = str(args.get("form_or_editor_id") or "").strip()
            glb = str(args.get("glb_path") or "").strip()
            scp = str(args.get("script_path") or "").strip()
            if eid:
                _add(forms, seen_fm, eid)
            if cmd in ("save_form", "revert_form", "override_mesh", "import_forged_glb", "import_cell_glb"):
                if _looks_like_file_path(glb):
                    _add(edited, seen_ed, glb)
            elif cmd in ("inspect", "inspect_glb"):
                if _looks_like_file_path(glb):
                    _add(read, seen_rd, glb)
            if cmd == "run_blender_script" and _looks_like_file_path(scp):
                _add(read, seen_rd, scp)
    return edited, read, forms


def _collect_prior_coding_files(history: list) -> list[str]:
    """Collect up to 12 unique edited/inspected file paths from the last 4 program turns."""
    if not history or len(history) < 2:
        return []
    edited: list[str] = []
    inspected_files: list[str] = []
    seen: set[str] = set()
    inspected = 0
    for msg in reversed(history[:-1]):
        if not isinstance(msg, dict):
            continue
        if msg.get("role") == "user":
            sp = msg.get("shared_post")
            ofm = sp.get("oasisForm") if isinstance(sp, dict) and sp.get("network") == "oasis" else None
            if isinstance(ofm, dict):
                for key in ("winning_file", "staging_file"):
                    p = str(ofm.get(key) or "").strip()
                    if _looks_like_file_path(p) and p not in seen:
                        seen.add(p)
                        edited.append(p)
            continue
        if msg.get("role") != "program":
            continue
        inspected += 1
        ed, rd, _ = _extract_turn_coding_artifacts(msg.get("tool_calls") or [])
        for p in ed:
            if p not in seen:
                seen.add(p)
                edited.append(p)
        for p in rd:
            if p not in seen:
                seen.add(p)
                inspected_files.append(p)
        if inspected >= 4:
            break
    return (edited + inspected_files)[:12]


def _extract_fenced_sanctuary_plan(text: str) -> str:
    """Extract the body of a ```sanctuary-plan fenced block without regex."""
    lower = text.lower()
    marker = "```sanctuary-plan"
    start = lower.find(marker)
    if start == -1:
        return ""
    nl = text.find("\n", start + len(marker))
    if nl == -1:
        return ""
    end = text.find("```", nl + 1)
    if end == -1:
        return ""
    return text[nl + 1 : end].strip()


def _assess_cloud_gear_escalation(
    history: list,
    new_message_text: str,
    shared_post: dict | None = None,
    has_active_research: bool = False,
) -> tuple[str | None, str]:
    """Assess whether the turn should automatically gear up to Cloud (`deep` or `fast`)."""
    from sanctuary.core.transmission import TransmissionController

    utterance = _extract_user_utterance(new_message_text, shared_post=shared_post, history=history)
    ctrl = TransmissionController(
        utterance=utterance,
        is_plan_turn=utterance.lower().startswith("/plan"),
        is_proceed_turn=("proceed with the implementation plan" in utterance.lower() or "[approved_sanctuary_plan]" in utterance.lower()),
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
        try:
            from sanctuary.core import openhands_harness

            openhands_harness.clear_cached_conversations()
        except Exception:
            pass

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

    async def _generate_local_summary(self, text_to_summarize: str, active_model: str, prior_memories: list | None = None) -> str:
        from sanctuary.runners.program import get_active_user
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
        from sanctuary.runners.program import get_active_user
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
        from sanctuary.variables.settings import VARIABLES_DIR

        settings_path = os.path.join(VARIABLES_DIR, "project_settings.json")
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

    async def _voice_handoff_coding_summary(
        self,
        *,
        session_id: str,
        sys_instructions: str,
        memory_block: str,
        user_request: str,
        technical_summary: str,
        target_model: str | None,
        url: str,
        headers: dict,
        temperature: float,
        logit_bias: dict,
    ) -> str:
        """Rewrite a cloud coding summary in the character's first-person voice via the local LLM."""
        from sanctuary.variables.settings import DISABLED_THINKING, is_thinking_enabled

        sys_parts = [p for p in ((sys_instructions or "").strip(), (memory_block or "").strip()) if p]
        sys_prompt = "\n\n".join(sys_parts) or "Respond in first person ('I') in character."
        handoff_prompt = (
            "Rewrite the coding summary below in your authentic first-person character voice (`I`).\n"
            "Rules:\n"
            "- Preserve every concrete technical fact, file path, symbol name, command, test result, and caveat accurately. Never invent work or drop errors/caveats.\n"
            "- Always speak in first person (`I`, `my`), never referring to yourself in the third person—even if an edited file or actor record shares your name (`my actor record` / `my body preset`).\n"
            "- Keep it concise and natural.\n\n"
            f"User request:\n{(user_request or '').strip()[:600]}\n\n"
            f"Technical summary to voice:\n{technical_summary}"
        )
        local_payload: dict[str, Any] = {
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": handoff_prompt},
            ],
            "temperature": temperature,
            "max_tokens": min(1536, max(512, len(technical_summary) // 2 + 256)),
            "stream": False,
        }
        if not is_thinking_enabled() and isinstance(DISABLED_THINKING, dict):
            local_payload.update(DISABLED_THINKING)
        if target_model:
            local_payload["model"] = target_model
        if logit_bias:
            local_payload["logit_bias"] = logit_bias

        try:
            response = await self._post_llm_request(
                url, local_payload, headers, timeout=45.0, session_id=session_id
            )
            if response.status_code == 200:
                raw_text = response.json()["choices"][0]["message"]["content"]
                cleaned = self._sanitize_thinking_tags(raw_text or "")
                if len(cleaned) >= 20:
                    print("[Transmission] Local voice handoff applied.", flush=True)
                    return cleaned
                print("[Transmission] Local voice handoff skipped (empty/short output).", flush=True)
            else:
                print(
                    f"[Transmission] Local voice handoff skipped (HTTP {response.status_code}).",
                    flush=True,
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(
                f"[Transmission] Local voice handoff skipped ({type(exc).__name__}: {exc}).",
                flush=True,
            )
        return technical_summary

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

        sys_instructions = self._get_system_instructions(session_id, speaker_id=speaker_id)
        memory_block = self._get_memory_block(session_id)
        turn_directive = self._get_turn_inversion_directive(session_id, inversion_directive)
        msg_stripped = (new_message_text or "").strip()
        is_plan_turn = msg_stripped.lower().startswith("/plan")
        is_proceed_turn = (
            "proceed with the implementation plan" in msg_stripped.lower()
            or "[approved_sanctuary_plan]" in msg_stripped.lower()
        )
        approved_plan_md = ""
        if is_plan_turn:
            plan_rule = (
                "[PLAN MODE ACTIVE]: The user requested `/plan`. Inspect the repository read-only using "
                "`file_editor` (`view`), `grep`, `glob`, `web_search`, and `read_webpage` first, then present the plan "
                "inside a ```sanctuary-plan fenced block so the user can review and click Proceed. Do NOT modify files or run mutating commands in this turn."
            )
            turn_directive = f"{turn_directive}\n{plan_rule}".strip() if turn_directive else plan_rule

        from sanctuary.core.plan_state import activate_plan, has_active_plan, stage_plan
        from sanctuary.core.program_config import is_story_mode

        active_story_mode = is_story_mode(speaker_id or self.program_id)
        mem_meta = self._get_memory_meta(session_id)
        if is_proceed_turn and not active_story_mode:
            for hist_msg in reversed(self.sessions_history.get(session_id, [])):
                if hist_msg.get("role") == "program":
                    extracted = _extract_fenced_sanctuary_plan(str(hist_msg.get("text") or ""))
                    if extracted:
                        approved_plan_md = extracted
                        break
            if not approved_plan_md:
                approved_plan_md = (mem_meta.get("coding_state") or {}).get("staged_plan_markdown", "")
            if approved_plan_md:
                activate_plan(mem_meta, approved_plan_md)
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

        from sanctuary.core import v1_client
        from sanctuary.core.transmission import TransmissionController

        history_now = self.sessions_history.get(session_id, [])
        utterance = _extract_user_utterance(new_message_text, shared_post=shared_post, history=history_now)
        if isinstance(adapter, OsHistoryAdapter) and utterance and not getattr(adapter, "_skills_retrieved", False):
            try:
                from sanctuary.core.skill_retriever import retrieve_matched_skill_records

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
        url = LOCAL_SERVER_URL
        headers = get_local_server_headers()
        from sanctuary.variables.settings import DISABLED_THINKING
        from sanctuary.core.banned_words import get_logit_bias_dict, replace_banned_words_async

        logit_bias = get_logit_bias_dict(url)
        loop = asyncio.get_running_loop()

        if shift.tool_band in ("assistant", "coding"):
            from sanctuary.core import openhands_harness
            from sanctuary.core.plan_state import (
                format_coding_state_block,
                format_last_coding_turn_block,
                record_last_coding_turn,
            )
            from sanctuary.core.program_config import load_dynamic_runtime_context, replace_placeholders

            # Keep persona_text strictly static-first (identity + slow-changing memory chronicle)
            # so OpenHands' system prompt stays KV-cacheable across turns.
            if shift.tool_band == "coding":
                voice_inst = (
                    self._get_coding_voice_instructions(speaker_id=speaker_id)
                    if hasattr(self, "_get_coding_voice_instructions")
                    else ""
                )
                persona_parts = [voice_inst.strip()] if voice_inst and voice_inst.strip() else []
            else:
                persona_parts = [sys_instructions.strip()] if sys_instructions and sys_instructions.strip() else []
            if memory_block and memory_block.strip():
                persona_parts.append(memory_block.strip())
            persona_text = "\n\n".join(persona_parts)

            # Locate the current user turn so prefetched itm_*/tool_* entries never leak it into prior_turns.
            # For sys_* continuations, keep history up to the synthetic prompt so the real user turn and
            # partial program response + tool outputs remain visible in prior_turns.
            if is_sys_continuation:
                curr_user_idx = max(0, len(history_now) - 1)
            else:
                curr_user_idx = len(history_now)
                for h_idx in range(len(history_now) - 1, -1, -1):
                    hm = history_now[h_idx]
                    if (
                        isinstance(hm, dict)
                        and hm.get("role") == "user"
                        and not _is_hidden_turn_artifact(hm)
                        and not str(hm.get("id") or "").startswith("sys_")
                    ):
                        curr_user_idx = h_idx
                        break

            last_prior_prog_idx = max(
                (
                    idx_p
                    for idx_p, mp in enumerate(history_now[:curr_user_idx])
                    if isinstance(mp, dict)
                    and mp.get("role") == "program"
                    and not _is_hidden_turn_artifact(mp)
                ),
                default=-1,
            )
            prior_turns = []
            for p_idx, m in enumerate(history_now[:curr_user_idx]):
                if (
                    isinstance(m, dict)
                    and m.get("role") in ("user", "program")
                    and not _is_hidden_turn_artifact(m)
                    and not str(m.get("id") or "").startswith(("sys_", "port_", "quest_"))
                ):
                    raw_hist_text = (
                        (m.get("technical_summary") or m.get("text") or "")
                        if (m.get("role") == "program" and shift.tool_band == "coding")
                        else (m.get("text") or "")
                    )
                    clean_m = replace_placeholders(str(raw_hist_text).strip())
                    if m.get("role") == "program" and "[list_" in clean_m:
                        clean_m = "\n".join(
                            ln for ln in clean_m.splitlines() if not ln.lstrip().startswith("[list_")
                        ).strip()
                    if m.get("role") == "program" and m.get("tool_calls"):
                        paired_tc: dict[str, dict] = {}
                        for tc in m["tool_calls"]:
                            if not isinstance(tc, dict):
                                continue
                            t_name = str(tc.get("name") or "")
                            if t_name == "finish":
                                continue
                            cid = str(tc.get("id") or f"tc_{len(paired_tc)}")
                            slot = paired_tc.setdefault(cid, {"name": t_name, "args": {}, "response": ""})
                            if tc.get("type") == "call":
                                slot["name"] = t_name or slot["name"]
                                slot["args"] = tc.get("args") or {}
                            elif tc.get("type") == "response":
                                slot["name"] = t_name or slot["name"]
                                slot["response"] = str(tc.get("response") or "")
                        if p_idx == last_prior_prog_idx:
                            snip_limit = 1200 if len(paired_tc) > 4 else 1800
                        else:
                            snip_limit = 240
                        tc_lines = []
                        for entry in paired_tc.values():
                            if not entry["name"]:
                                continue
                            raw_args = entry.get("args") if isinstance(entry.get("args"), dict) else {}
                            arg_parts = []
                            for k in ("command", "path", "file_path", "form_or_editor_id", "pattern", "query", "url"):
                                v = raw_args.get(k)
                                if v is not None and str(v).strip():
                                    arg_parts.append(f"{k}={str(v).strip()[:80]}")
                                if len(arg_parts) >= 3:
                                    break
                            arg_str = ", ".join(arg_parts)[:140]
                            resp_snip = " ".join(entry["response"].split())[:snip_limit]
                            tc_lines.append(
                                f"[{entry['name']}({arg_str}) => {resp_snip}]" if resp_snip else f"[{entry['name']}({arg_str})]"
                            )
                        if tc_lines:
                            kept_tc = tc_lines[-12:] if p_idx == last_prior_prog_idx else tc_lines[:4]
                            tc_summary = "\n".join(kept_tc)
                            clean_m = f"{clean_m}\n{tc_summary}".strip() if clean_m else tc_summary
                    if clean_m:
                        role_label = "user" if m.get("role") == "user" else "assistant"
                        turn_cap = 8000 if p_idx == last_prior_prog_idx else 2400
                        prior_turns.append(f"{role_label}: {clean_m[:turn_cap]}")
            prior_turns = prior_turns[-4:] if shift.tool_band == "coding" else prior_turns[-10:]

            prefix_blocks: list[str] = []
            if prior_turns:
                prefix_blocks.append("Recent conversation context:\n" + "\n\n".join(prior_turns))
            if shift.tool_band == "coding":
                prior_files = _collect_prior_coding_files(history_now)
                if prior_files:
                    prefix_blocks.append("Previously edited/inspected files: " + ", ".join(prior_files))
                if transmission.prior_coding_turn:
                    lct_blk = format_last_coding_turn_block(mem_meta)
                    if lct_blk:
                        prefix_blocks.append(lct_blk)
                if has_active_plan(mem_meta) or is_proceed_turn:
                    coding_state_blk = format_coding_state_block(mem_meta)
                    if coding_state_blk:
                        prefix_blocks.append(coding_state_blk)
            if rag_context and rag_context.strip() and shift.tool_band != "coding":
                prefix_blocks.append(f"<knowledge_base>\n{rag_context.strip()}\n</knowledge_base>")
            if shift.tool_band == "assistant" and getattr(adapter, "matched_skill_records", None):
                from sanctuary.core.skill_retriever import format_skill_records

                formatted_skills = format_skill_records(adapter.matched_skill_records)
                if formatted_skills:
                    prefix_blocks.append(formatted_skills)
            vis_block = ""
            if (
                has_vision_attachment
                and shift.tool_band == "coding"
                and cloud_cfg.get("api_key")
                and not vault_locked
            ):
                try:
                    vision_summary = await loop.run_in_executor(
                        None,
                        lambda: v1_client.chat_completion_step(
                            [
                                {
                                    "role": "user",
                                    "content": [
                                        {
                                            "type": "text",
                                            "text": (
                                                "Summarize all visible UI elements, exact text/labels, layout alignment, "
                                                "and anomalies in this attached screenshot in <= 120 words for a software engineer."
                                            ),
                                        },
                                        {"type": "image_url", "image_url": {"url": img_data_url}},
                                    ],
                                }
                            ],
                            tier="vision",
                            max_tokens=320,
                        ),
                    )
                    vis_txt = str((vision_summary or {}).get("content") or "").strip()
                    if vis_txt:
                        vis_block = f"[Attached image visual inspection]\n{vis_txt}"
                        prefix_blocks.append(vis_block)
                except Exception as vis_err:
                    print(f"[Transmission] Coding vision summary skipped: {vis_err}", flush=True)
            pre_txt = ""
            if prefetched_results:
                pre_txt = "\n\n".join(
                    f"[Prefetched {t_name} ({t_args.get('url', '')})]\n{t_out[:3000]}"
                    for t_name, t_args, t_out in prefetched_results
                )
                prefix_blocks.append(pre_txt)

            clean_req = replace_placeholders(new_message_text or "").strip()
            if is_sys_continuation and shift.tool_band == "coding":
                clean_req = (
                    "Your previous coding turn stopped before finishing (mid-thought or before issuing your next tool call). "
                    "Review the recent conversation context and tool outputs above, pick up where you left off with the "
                    "required tool calls, complete the user's request, and call `finish` with your complete in-character response."
                )
            tail_blocks: list[str] = []
            if shift.tool_band == "assistant":
                try:
                    prev_ts = next(
                        (
                            m["timestamp"]
                            for m in reversed(history_now[:curr_user_idx])
                            if isinstance(m, dict) and m.get("timestamp")
                        ),
                        None,
                    )
                    dyn_ctx = load_dynamic_runtime_context(prev_ts).strip()
                    if dyn_ctx:
                        tail_blocks.append(dyn_ctx)
                except Exception:
                    pass
            if eff_directive and eff_directive.strip() and not (shift.tool_band == "coding" and is_plan_turn):
                tail_blocks.append(eff_directive.strip())

            oh_parts: list[str] = []
            if prefix_blocks:
                oh_parts.append("\n\n".join(prefix_blocks))
                oh_parts.append("Current request:\n" + clean_req)
            else:
                oh_parts.append(clean_req)
            if tail_blocks:
                oh_parts.append("\n\n".join(tail_blocks))
            oh_instruction = "\n\n".join(p for p in oh_parts if p)

            followup_parts = [p for p in (vis_block, pre_txt, clean_req, "\n\n".join(tail_blocks)) if p]
            oh_followup = "\n\n".join(followup_parts)
            is_rev_turn = bool(transmission.prior_coding_turn and not is_plan_turn and shift.tool_band == "coding")

            oh_max_iters = 50 if shift.tool_band == "coding" else (6 if shift.gear == "local" else 12)

            recent_turn_queries = "\n".join(
                str(m.get("text") or "")[:500]
                for m in history_now[-6:]
                if isinstance(m, dict)
                and m.get("role") in ("user", "program")
                and not _is_hidden_turn_artifact(m)
            ).strip()

            def _on_oh_progress(tc_pairs: list[dict]) -> None:
                adapter.append_assistant_message("", all_tool_calls + tc_pairs, invocation_id, intermediate=True, speaker_id=speaker_id)

            tools.current_speaker_id.set(speaker_id)
            sess_token = tools.current_session_id.set(session_id)
            runner_token = tools.current_runner.set(self)
            budget_token = tools.current_turn_image_budget.set(turn_image_budget)
            plan_token = tools.current_plan_mode.set(is_plan_turn)
            approved_token = tools.current_approved_plan.set(approved_plan_md)
            used_local_oh = shift.gear == "local"
            try:
                final_response_text, oh_tool_calls = await loop.run_in_executor(
                    None,
                    contextvars.copy_context().run,
                    lambda: openhands_harness.run_turn(
                        oh_instruction,
                        session_id=session_id,
                        persona=persona_text,
                        gear=shift.gear,
                        tool_band=shift.tool_band,
                        matched_skills=matched_skill_names,
                        active_story_mode=active_story_mode,
                        is_plan_turn=is_plan_turn,
                        has_active_plan=(has_active_plan(mem_meta) and shift.tool_band == "coding"),
                        temperature=temperature,
                        max_iterations=oh_max_iters,
                        on_progress=_on_oh_progress,
                        task_query=recent_turn_queries or utterance,
                        followup_instruction=oh_followup,
                        is_revision_turn=is_rev_turn,
                    ),
                )
                if (
                    shift.gear != "local"
                    and not vault_locked
                    and not oh_tool_calls
                    and session_id not in cancelled_sessions
                    and isinstance(final_response_text, str)
                    and final_response_text.startswith("Error:")
                    and (
                        v1_client.is_quota_exhausted(cloud_cfg.get("api_key"))
                        or openhands_harness._is_cloud_baton_downshift_error(final_response_text)
                    )
                ):
                    print(
                        f"[Transmission] Cloud gear '{shift.gear}' failed ({final_response_text[:120]}); "
                        f"downshifting baton to local.",
                        flush=True,
                    )
                    used_local_oh = True
                    final_response_text, oh_tool_calls = await loop.run_in_executor(
                        None,
                        contextvars.copy_context().run,
                        lambda: openhands_harness.run_turn(
                            oh_instruction,
                            session_id=session_id,
                            persona=persona_text,
                            gear="local",
                            tool_band=shift.tool_band,
                            matched_skills=matched_skill_names,
                            active_story_mode=active_story_mode,
                            is_plan_turn=is_plan_turn,
                            has_active_plan=(has_active_plan(mem_meta) and shift.tool_band == "coding"),
                            temperature=temperature,
                            max_iterations=oh_max_iters,
                            on_progress=_on_oh_progress,
                            task_query=recent_turn_queries or utterance,
                            followup_instruction=oh_followup,
                            is_revision_turn=is_rev_turn,
                        ),
                    )
            except InterruptedError as cancel_exc:
                raise asyncio.CancelledError("Session cancelled by user request.") from cancel_exc
            finally:
                tools.current_approved_plan.reset(approved_token)
                tools.current_plan_mode.reset(plan_token)
                tools.current_turn_image_budget.reset(budget_token)
                tools.current_runner.reset(runner_token)
                tools.current_session_id.reset(sess_token)

            if session_id in cancelled_sessions:
                raise asyncio.CancelledError("Session cancelled by user request.")

            all_tool_calls.extend(oh_tool_calls)
            final_response_text = self._sanitize_thinking_tags(final_response_text or "")
            if shift.tool_band == "assistant":
                image_tools = {"generate_local_image", "apply_comfy_workflow"}
                if any(tc.get("name") in image_tools for tc in oh_tool_calls if isinstance(tc, dict)):
                    msg_lower = new_message_text.lower()
                    if any(k in msg_lower for k in ("portrait", "draw", "picture", "image", "photo", "selfie")):
                        final_response_text = ""
                elif final_response_text and not final_response_text.startswith("Error:"):
                    group_meta = getattr(self, "sessions_group_meta", {}).get(session_id)
                    final_response_text = clean_group_speaker_response(final_response_text, speaker_id, group_meta)

            raw_technical_summary = final_response_text
            if (
                shift.tool_band == "coding"
                and not used_local_oh
                and not is_plan_turn
                and final_response_text
                and not final_response_text.startswith("Error:")
                and "```sanctuary-plan" not in final_response_text
            ):
                final_response_text = await self._voice_handoff_coding_summary(
                    session_id=session_id,
                    sys_instructions=sys_instructions,
                    memory_block=memory_block,
                    user_request=new_message_text,
                    technical_summary=final_response_text,
                    target_model=target_model,
                    url=url,
                    headers=headers,
                    temperature=temperature,
                    logit_bias=logit_bias,
                )

            if shift.tool_band != "coding" and final_response_text and not final_response_text.startswith("Error:"):
                async def _oh_rw(prompt: str, model: str = None, temperature: float = 0.4, **kwargs) -> str:
                    if not cloud_reason:
                        try:
                            rw = await loop.run_in_executor(
                                None,
                                lambda: v1_client.chat_completion_step([{"role": "user", "content": prompt}], tier="fast"),
                            )
                            return self._sanitize_thinking_tags(rw.get("content", ""))
                        except Exception:
                            return ""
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
            if (
                shift.tool_band == "coding"
                and raw_technical_summary
                and not raw_technical_summary.startswith("Error:")
            ):
                if isinstance(bot_msg, dict) and raw_technical_summary != final_response_text:
                    bot_msg["technical_summary"] = raw_technical_summary[:2400]
                edited_files, read_files, oasis_forms = _extract_turn_coding_artifacts(oh_tool_calls)
                diff_stat = ""
                if edited_files:
                    try:
                        import subprocess

                        proc = subprocess.run(
                            ["git", "diff", "--stat"],
                            capture_output=True,
                            text=True,
                            timeout=2,
                        )
                        if proc.returncode == 0 and proc.stdout.strip():
                            diff_stat = "\n".join(proc.stdout.strip().splitlines()[:12])
                    except Exception:
                        diff_stat = ""
                record_last_coding_turn(
                    mem_meta,
                    technical_summary=raw_technical_summary,
                    edited_files=edited_files,
                    read_files=read_files,
                    oasis_forms=oasis_forms,
                    git_diff_stat=diff_stat,
                )
                saver = getattr(self, "_save_session_to_disk", None)
                if callable(saver):
                    saver(session_id)
            final_response_text = self._ensure_images_are_embedded(final_response_text)
            if isinstance(session_id, str) and session_id.endswith("_voice"):
                final_response_text = strip_story(final_response_text)
            new_fenced_plan = _extract_fenced_sanctuary_plan(final_response_text)
            if new_fenced_plan:
                stage_plan(self._get_memory_meta(session_id), new_fenced_plan)
                self._save_session_to_disk(session_id)
            return final_response_text, all_tool_calls, created_bot_msg_id

        # --- Zero-tool direct completion pass (`tool_band == "none"`) ---
        messages = adapter.get_openai_messages(
            sys_instructions,
            rag_context,
            memory_context=memory_block,
            turn_directive=eff_directive,
            cloud_gear=(shift.gear != "local"),
        )
        ctx_raw = os.getenv("LOCAL_CONTEXT", "8192")
        active_ctx = int(ctx_raw) if (ctx_raw and ctx_raw.isdigit()) else 8192
        max_tokens_limit = max(1536, min(4096, active_ctx // 6))

        from sanctuary.variables.settings import is_thinking_enabled

        payload = {
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens_limit,
            "cache_prompt": True,
        }
        if not is_thinking_enabled() and isinstance(DISABLED_THINKING, dict):
            payload.update(DISABLED_THINKING)
        if target_model:
            payload["model"] = target_model
        if logit_bias:
            payload["logit_bias"] = logit_bias

        bot_response_text = ""
        used_cloud_gear = False
        primary_skill = (
            adapter.matched_skill_records[0]
            if getattr(adapter, "matched_skill_records", None)
            else None
        )

        async def _invoke_cloud_gear(
            cloud_msgs: list[dict],
            cloud_tier: str = "fast",
            timeout_s: float = 60.0,
            reasoning_effort: str | None = None,
        ) -> dict:
            is_sensitive = bool(getattr(adapter, "has_sensitive_context", False))
            return await loop.run_in_executor(
                None,
                lambda: v1_client.chat_completion_step(
                    cloud_msgs,
                    tier=cloud_tier,
                    temperature=temperature,
                    max_tokens=0,
                    skill_record=primary_skill,
                    sensitive=is_sensitive,
                    tools=None,
                    reasoning_effort=reasoning_effort,
                    timeout=timeout_s,
                ),
            )

        async def _invoke_local_gear(local_msgs: list[dict]) -> str:
            local_error_msg = ""
            local_payload = {**payload, "messages": local_msgs}
            text = ""
            try:
                response = await self._post_llm_request(url, local_payload, headers, timeout=120.0, session_id=session_id)
                if response.status_code == 200:
                    text = response.json()["choices"][0]["message"]["content"]
                else:
                    local_error_msg = f"Error: [Gear local · {url}] HTTP {response.status_code}: {response.text[:300]}"
                print(f"[DEBUG STATUS] {response.status_code}", flush=True)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                local_error_msg = f"Error: [Gear local · {url}] Could not connect to local LLM ({type(e).__name__}: {e})."
            return text or local_error_msg or f"Error: [Gear local · {url}] Empty local LLM response."

        if vault_locked and shift.gear != "local":
            bot_response_text = f"Error: [Gear {shift.gear} · {cloud_cfg['base_url']}] {cloud_reason}"
        elif shift.gear == "vision" and img_data_url:
            vision_msgs = [dict(m) for m in messages]
            for m_idx in range(len(vision_msgs) - 1, -1, -1):
                if vision_msgs[m_idx].get("role") == "user":
                    prev_c = vision_msgs[m_idx].get("content", "")
                    text_part = prev_c if isinstance(prev_c, str) else ""
                    vision_msgs[m_idx] = {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": text_part},
                            {"type": "image_url", "image_url": {"url": img_data_url}},
                        ],
                    }
                    break
            try:
                step_res = await _invoke_cloud_gear(vision_msgs, cloud_tier="vision", timeout_s=60.0)
                if step_res.get("truncated_tool_call") and not step_res.get("content"):
                    step_res = await _invoke_cloud_gear(vision_msgs, cloud_tier="vision", timeout_s=60.0, reasoning_effort="low")
                bot_response_text = step_res.get("content", "")
                used_cloud_gear = bool(bot_response_text)
                if not bot_response_text:
                    bot_response_text = (
                        f"Error: [Gear vision · {step_res.get('model') or '?'} @ {cloud_cfg['base_url']}] "
                        f"Empty response (finish_reason={step_res.get('finish_reason') or 'none'})."
                    )
            except Exception as vision_exc:
                bot_response_text = f"Error: [Gear vision · {cloud_cfg['base_url']}] {vision_exc}"
        elif shift.gear in ("fast", "deep", "vision"):
            cloud_tier = "deep_recovery" if shift.reason == "kickdown" else ("fast" if shift.gear == "vision" else shift.gear)
            timeout_s = 90.0 if shift.gear == "deep" else 60.0
            try:
                step_res = await _invoke_cloud_gear(messages, cloud_tier=cloud_tier, timeout_s=timeout_s)
                if step_res.get("truncated_tool_call") and not step_res.get("content"):
                    step_res = await _invoke_cloud_gear(messages, cloud_tier=cloud_tier, timeout_s=timeout_s, reasoning_effort="low")
                bot_response_text = step_res.get("content", "")
                if bot_response_text:
                    used_cloud_gear = True
                    print(
                        f"[Transmission] gear={shift.gear} phase={shift.phase} tier={cloud_tier} "
                        f"reason={shift.reason} load={shift.engine_load}",
                        flush=True,
                    )
                else:
                    bot_response_text = (
                        f"Error: [Gear {shift.gear} ({cloud_tier}) · {step_res.get('model') or '?'} @ {cloud_cfg['base_url']}] "
                        f"Empty response (finish_reason={step_res.get('finish_reason') or 'none'})."
                    )
            except Exception as upscale_exc:
                bot_response_text = f"Error: [Gear {shift.gear} ({cloud_tier}) · {cloud_cfg['base_url']}] {upscale_exc}"
        else:
            bot_response_text = await _invoke_local_gear(messages)

        if (
            shift.gear != "local"
            and not vault_locked
            and not used_cloud_gear
            and session_id not in cancelled_sessions
            and isinstance(bot_response_text, str)
            and bot_response_text.startswith("Error:")
        ):
            from sanctuary.core import openhands_harness as _oh_downshift

            if (
                v1_client.is_quota_exhausted(cloud_cfg.get("api_key"))
                or _oh_downshift._is_cloud_baton_downshift_error(bot_response_text)
            ):
                print(
                    f"[Transmission] Zero-tool Cloud gear '{shift.gear}' failed ({bot_response_text[:120]}); "
                    f"downshifting baton to local.",
                    flush=True,
                )
                local_messages = adapter.get_openai_messages(
                    sys_instructions,
                    rag_context,
                    memory_context=memory_block,
                    turn_directive=eff_directive,
                    cloud_gear=False,
                )
                bot_response_text = await _invoke_local_gear(local_messages)

        bot_response_text = self._sanitize_thinking_tags(bot_response_text)
        group_meta = getattr(self, "sessions_group_meta", {}).get(session_id)
        bot_response_text = clean_group_speaker_response(bot_response_text, speaker_id, group_meta)

        clean_text = bot_response_text.strip()
        if clean_text and not clean_text.startswith("Error:"):
            async def _llm_rewrite_wrapper(prompt: str, model: str = None, temperature: float = 0.4, **kwargs) -> str:
                if used_cloud_gear:
                    try:
                        rw_step = await _invoke_cloud_gear([{"role": "user", "content": prompt}], cloud_tier="fast")
                        return self._sanitize_thinking_tags(rw_step.get("content", ""))
                    except Exception:
                        return ""
                rw_payload = {
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": temperature,
                    "max_tokens": kwargs.get("max_tokens", 128),
                    "cache_prompt": False,
                }
                if isinstance(DISABLED_THINKING, dict):
                    rw_payload.update(DISABLED_THINKING)
                if model:
                    rw_payload["model"] = model
                if logit_bias:
                    rw_payload["logit_bias"] = logit_bias
                res = await self._post_llm_request(url, rw_payload, headers, timeout=15.0, session_id=session_id)
                if res.status_code == 200:
                    raw_rw = res.json()["choices"][0]["message"].get("content", "")
                    return self._sanitize_thinking_tags(raw_rw)
                return ""

            clean_text = await replace_banned_words_async(
                text=clean_text,
                llm_call_func=_llm_rewrite_wrapper,
                target_model=target_model,
            )
            final_response_text = clean_text
        else:
            final_response_text = clean_text

        if session_id in cancelled_sessions:
            raise asyncio.CancelledError("Session cancelled by user request.")

        bot_msg = adapter.append_assistant_message(final_response_text, all_tool_calls, invocation_id, speaker_id=speaker_id)
        if bot_msg and isinstance(bot_msg, dict) and "text" in bot_msg:
            final_response_text = bot_msg["text"]
        created_bot_msg_id = bot_msg.get("id") if isinstance(bot_msg, dict) else None

        final_response_text = self._ensure_images_are_embedded(final_response_text)
        if isinstance(session_id, str) and session_id.endswith("_voice"):
            final_response_text = strip_story(final_response_text)

        new_fenced_plan = _extract_fenced_sanctuary_plan(final_response_text)
        if new_fenced_plan:
            stage_plan(self._get_memory_meta(session_id), new_fenced_plan)
            self._save_session_to_disk(session_id)

        return final_response_text, all_tool_calls, created_bot_msg_id

    @property
    def sessions_dir(self) -> str:
        prog = getattr(self, "program_id", None) or get_active_program()
        prog_dir = os.path.join(project_root, "core", "programs", prog)
        path = os.path.join(prog_dir, "sessions")
        if os.path.isdir(prog_dir) and os.path.isfile(os.path.join(prog_dir, f"{prog}.json")):
            os.makedirs(path, exist_ok=True)
        return path

    def _get_session_path(self, session_id: str, program_id: str = None) -> str:
        safe_id = "".join(c for c in session_id if c.isalnum() or c in "-_")
        group_meta = getattr(self, "sessions_group_meta", {}).get(session_id)
        if group_meta and group_meta.get("host_id"):
            return os.path.join(project_root, "core", "programs", group_meta["host_id"], "sessions", f"{safe_id}.json")

        if safe_id.startswith("group_"):
            programs_dir = os.path.join(project_root, "core", "programs")
            if os.path.isdir(programs_dir):
                active = program_id or getattr(self, "program_id", None) or get_active_program()
                active_file = os.path.join(programs_dir, active, "sessions", f"{safe_id}.json")
                if os.path.exists(active_file):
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

                for prog_name in os.listdir(programs_dir):
                    cand = os.path.join(programs_dir, prog_name, "sessions", f"{safe_id}.json")
                    if os.path.exists(cand):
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
        target_dir = os.path.join(project_root, "core", "programs", prog, "sessions")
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

            from sanctuary.runners.program import get_active_program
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
            if os.path.exists(path):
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
        from sanctuary.runners.program import get_active_program, get_active_user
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

    def _get_coding_voice_instructions(self, speaker_id: str = None) -> str:
        """Builds and caches coding-assistant voice instructions keyed by file mtimes."""
        from sanctuary.core.program_config import compile_coding_voice_instructions
        from sanctuary.runners.program import get_active_program, get_active_user
        from sanctuary.variables.settings import PROGRAMS_DIR, USER_PROFILES_DIR

        target_prog = speaker_id or get_active_program()
        active_user = get_active_user()
        card_path = os.path.join(PROGRAMS_DIR, target_prog, f"{target_prog}.json")
        inv_path = os.path.join(PROGRAMS_DIR, target_prog, "inversion.json")
        user_path = os.path.join(USER_PROFILES_DIR, f"{active_user}.md")
        posts_path = os.path.join(USER_PROFILES_DIR, f"{active_user}_recent_posts.json")
        card_mtime = os.path.getmtime(card_path) if os.path.isfile(card_path) else 0.0
        inv_mtime = os.path.getmtime(inv_path) if os.path.isfile(inv_path) else 0.0
        user_mtime = os.path.getmtime(user_path) if os.path.isfile(user_path) else 0.0
        posts_mtime = os.path.getmtime(posts_path) if os.path.isfile(posts_path) else 0.0
        cache_key = (
            "coding_voice", target_prog, active_user,
            card_mtime, inv_mtime, user_mtime, posts_mtime,
        )
        if not hasattr(self, "_sys_prompt_cache"):
            self._sys_prompt_cache = {}
        cached = self._sys_prompt_cache.get(cache_key)
        if cached is not None:
            return cached
        compiled = compile_coding_voice_instructions(target_prog)
        self._sys_prompt_cache[cache_key] = compiled
        return compiled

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
                    if not os.path.isdir(prog_dir) or not os.path.isfile(os.path.join(prog_dir, f"{prog_folder_name}.json")):
                        return

                    loaded_set = getattr(self, "_loaded_sessions", None)
                    if os.path.exists(target_path) and os.path.getsize(target_path) > 0:
                        if isinstance(loaded_set, set) and session_id not in loaded_set:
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
                    elif os.path.exists(target_path):
                        try:
                            existing = read_session_data(target_path)
                            if isinstance(existing, dict) and existing.get("group_meta"):
                                self.sessions_group_meta[session_id] = existing["group_meta"]
                                data["group_meta"] = existing["group_meta"]
                        except Exception:
                            pass

                    os.makedirs(sessions_dir, exist_ok=True)
                    write_session_data(target_path, data)

                    safe_id = "".join(c for c in session_id if c.isalnum() or c in "-_")
                    if safe_id.startswith("group_") and session_id in self.sessions_group_meta:
                        host_id = self.sessions_group_meta[session_id].get("host_id")
                        guest_ids = self.sessions_group_meta[session_id].get("guest_ids", [])
                        programs_dir = os.path.join(project_root, "core", "programs")
                        for gid in guest_ids:
                            if gid and gid != host_id:
                                stray_path = os.path.join(programs_dir, gid, "sessions", f"{safe_id}.json")
                                if os.path.exists(stray_path):
                                    try:
                                        os.remove(stray_path)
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
                if not os.path.exists(path):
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
                if os.path.exists(disk_path) and os.path.getsize(disk_path) > 0:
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

            if os.path.exists(path):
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
                            os.path.join(project_root, "core", "programs", get_active_program(), rel_path)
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
            try:
                from sanctuary.core import openhands_harness

                openhands_harness.evict_cached_conversation(session_id)
            except Exception:
                pass

        async def reset_session(self, session_id: str):
            with self._lock:
                self.evict_session(session_id)

                path = self._get_session_path(session_id)
                if os.path.exists(path):
                    try:
                        os.remove(path)
                    except Exception as e:
                        print(f"Error deleting OS session file {path}: {e}")

                safe_id = "".join(c for c in session_id if c.isalnum() or c in "-_")
                if safe_id.startswith("group_"):
                    programs_dir = os.path.join(project_root, "core", "programs")
                    if os.path.isdir(programs_dir):
                        for prog in os.listdir(programs_dir):
                            stray = os.path.join(programs_dir, prog, "sessions", f"{safe_id}.json")
                            if os.path.exists(stray):
                                try:
                                    os.remove(stray)
                                except Exception:
                                    pass

        async def delete_message_at(self, session_id: str, msg_id: str, delete_media: bool = True, save: bool = True) -> bool:
            with self._lock:
                self._ensure_session_loaded(session_id)

                history = self.sessions_history.get(session_id, [])
                for i, msg in enumerate(history):
                    if msg.get("id") == msg_id:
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
                        from sanctuary.runners.program import get_active_program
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
                if not os.path.exists(old_path) and not self.sessions_history.get(session_id):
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
                if host_changed and os.path.abspath(old_path) != os.path.abspath(new_path) and os.path.exists(old_path):
                    try:
                        os.remove(old_path)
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
                if os.path.isdir(programs_dir):
                    for prog_folder in os.listdir(programs_dir):
                        prog_dir = os.path.join(programs_dir, prog_folder)
                        if not os.path.isdir(prog_dir):
                            continue

                        sessions_dir = os.path.join(prog_dir, "sessions")
                        if os.path.isdir(sessions_dir):
                            for fname in os.listdir(sessions_dir):
                                if not fname.endswith(".json"):
                                    continue
                                fpath = os.path.join(sessions_dir, fname)
                                if not os.path.isfile(fpath) or os.path.abspath(fpath) in loaded_paths:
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

                                    if modified:
                                        write_session_data(fpath, sdata)
                                except Exception as ex:
                                    print(f"[rename/edit] Failed updating session file {fpath}: {ex}")

                        if id_changed:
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