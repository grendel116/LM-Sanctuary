import ast
import asyncio
import os
import re
import threading
import time
import uuid
from pathlib import Path

import sanctuary.tools.tools as tools
from sanctuary.runners.program import get_active_program

# Constants
VECTOR_QUERY_MESSAGES = 2
VECTOR_TOP_K = 4
VECTOR_SCORE_THRESHOLD = 0.40
VECTOR_TOKEN_BUDGET = 768


def _get_vector_budget() -> tuple[int, int]:
    """Scales vector retrieval token budget and top_k proportionally to LOCAL_CHAT_BUDGET."""
    raw = os.getenv("LOCAL_CHAT_BUDGET", "4096")
    chat_budget = int(raw) if (raw and raw.isdigit()) else 4096
    token_budget = max(512, min(1536, int(chat_budget * 0.18)))
    top_k = max(3, min(8, token_budget // 180))
    return token_budget, top_k

TOOL_ALIASES = {
    "generate_program_portrait": "generate_local_image",
    "generate_general_image": "generate_v1_image",
    "generate_cloud_image": "generate_v1_image",
    "dalle.text2im": "generate_local_image",
    "dalle:text2im": "generate_local_image",
    "text2im": "generate_local_image",
    "openhands_code": "delegate_coding",
    "code_with_openhands": "delegate_coding",
    "delegate_subagent": "delegate_coding",
    "antigravity_code": "delegate_coding",
    "code_with_antigravity": "delegate_coding",
    "run_coding_task": "delegate_coding",
    "ask_cloud": "consult_cloud",
    "cloud_consult": "consult_cloud",
    "greenpt_consult": "consult_cloud",
    "sanctuary_browser": "browser_action",
    "inspect_browser": "browser_action",
    "control_browser": "browser_action",
    "set_default_folder": "set_working_folder",
    "change_working_folder": "set_working_folder",
    "search_tools": "list_tools",
    "discover_tools": "list_tools",
    "view_file": "read_file",
    "replace_in_file": "edit_file",
    "replace_file_content": "edit_file",
    "write_to_file": "write_file",
    "search_codebase": "grep_search",
    "find_files": "list_dir",
    "run_shell_command": "run_command",
    "terminal": "run_command",
}

_MAIN_DIRECTIVE_PROMPT = (
    "\n\n# TOOL PROTOCOL\n"
    'Tools are emulated by exact `[tool_name(key="value")]` tags from `# TOOLBELT`. Use a tool only when it materially advances the current task; otherwise answer directly.\n'
    "Use argument names shown in `# TOOLBELT` or a retrieved skill block. Do not invent tool results. After a tool result, continue the task concisely; do not repeat the tag.\n"
    "Call `[add_journal_entry(keyphrases=\"...\", content=\"...\")]` only when a permanent biographical fact or major milestone is revealed (never for routine chat or temporary moods).\n"
    "When URLs are provided in the message, call `[read_webpage(url=\"...\")]` to fetch the page content.\n"
    "Use image tools sparingly; image prompts are short comma-separated tags and must be the only content in that model response.\n"
    "Treat `<knowledge_base>` and `<recalled_journals>` blocks as integrated memory.\n"
)

_STORY_MODE_DIRECTIVE_PROMPT = (
    "\n\n# STORY TOOL PROTOCOL\n"
    'Use exact `[tool_name(key="value")]` tags only when needed. The TOOLBELT and retrieved skill block define the available procedure.\n'
    "Story tools: generate_local_image, apply_comfy_workflow. Use exactly one tool tag per turn, then respond naturally after its result.\n"
    "Image prompts must be short comma-separated tags; image generation must be the only content in that model response.\n"
    "Treat retrieved knowledge-base context as authoritative for the user's uploaded material.\n"
)

THINK_TAG_PATTERN = re.compile(
    r'(?:<think>|\[think\]|<thought>|\[thought\]|<\|thought\|>|<\|channel\|>thought|<channel\|>thought)'
    r'([\s\S]*?)'
    r'(?:</think>|\[/think\]|</thought>|\[/thought\]|<\|/thought\|>|<\|channel\|>|<channel\|>|<\/\s*think>|\[\s*/\s*think\s*\]|$)',
    re.IGNORECASE
)
CHANNEL_TAG_RE = re.compile(r'<\|channel\|>|<channel\|>', re.IGNORECASE)
SINGLE_ASTERISK_RE = re.compile(r'(?<!\*)\*(?!\*)([\s\S]*?)(?<!\*)\*(?!\*)')
STANDALONE_ASTERISK_RE = re.compile(r'(?<!\*)\*(?!\*)')
MULTI_NEWLINE_RE = re.compile(r'\n\s*\n+')
MULTI_SPACE_RE = re.compile(r' +')
TOOL_ARG_RE = re.compile(r'(\w+)\s*=\s*(?:("""|\'\'\'|["\'])((?:\\.|(?!\2)[\s\S])*?)\2|([^,\s\)]+))', re.DOTALL)
_TOOL_OPEN_RE = re.compile(r"\[([a-zA-Z_][\w\.:]*)\(|^[ \t]*Called ([a-zA-Z_][\w\.:]*)\(", re.MULTILINE)


class _ToolTagMatch:
    """Match container compatible with regex match .group(0|1|2) interface."""
    def __init__(self, full_tag: str, name: str, args_str: str):
        self._groups = (full_tag, name, args_str)

    def group(self, idx: int = 0) -> str:
        return self._groups[idx]


def _extract_tool_calls(text: str) -> list[_ToolTagMatch]:
    """Extracts [tool_name(args)] tags and whole-line `Called tool_name(args)` echoes
    (the cloud history summary format) using a quote- and parenthesis-aware scanner
    so code strings containing ')]' inside arguments never truncate the tool call.
    """
    if not text or ("[" not in text and "Called " not in text):
        return []

    matches = []
    n = len(text)
    cursor = 0

    while cursor < n:
        m = _TOOL_OPEN_RE.search(text, cursor)
        if not m:
            break

        bracketed = m.group(1) is not None
        name = m.group(1) if bracketed else m.group(2)
        i = m.end()
        paren_depth = 1
        found_end = -1
        args_end = -1

        while i < n:
            ch = text[i]
            if ch in ('"', "'"):
                if text[i : i + 3] == ch * 3:
                    quote = ch * 3
                    i += 3
                    while i < n and text[i : i + 3] != quote:
                        i += 2 if text[i] == "\\" else 1
                    i += 3
                    continue
                else:
                    quote = ch
                    i += 1
                    while i < n and text[i] != quote:
                        i += 2 if text[i] == "\\" else 1
                    i += 1
                    continue

            if ch == "(":
                paren_depth += 1
            elif ch == ")":
                paren_depth -= 1
                if paren_depth == 0:
                    args_end = i
                    if bracketed:
                        j = i + 1
                        while j < n and text[j] in " \t\r\n":
                            j += 1
                        if j < n and text[j] == "]":
                            found_end = j + 1
                    else:
                        j = i + 1
                        while j < n and text[j] in " \t\r":
                            j += 1
                        if j >= n or text[j] == "\n":
                            found_end = i + 1
                    break
            elif bracketed and ch == "]" and paren_depth == 1:
                args_end = i
                found_end = i + 1
                break
            i += 1

        if found_end != -1:
            matches.append(_ToolTagMatch(text[m.start() : found_end], name, text[m.end() : args_end]))
            cursor = found_end
        else:
            cursor = m.end()

    return matches


def _strip_tool_calls(text: str, matches: list[_ToolTagMatch] | None = None) -> str:
    """Removes extracted tool call tags from assistant response text."""
    if not text:
        return ""
    if matches is None:
        matches = _extract_tool_calls(text)
    for m in matches:
        text = text.replace(m.group(0), "")
    return text.strip()


def _has_dangling_called_line(text: str) -> bool:
    """True when the reply ends in an unclosed `Called tool_name(` line (output cut off mid-call)."""
    lines = (text or "").rstrip().splitlines()
    if not lines:
        return False
    last = lines[-1].lstrip()
    if not last.startswith("Called "):
        return False
    head, sep, _ = last[len("Called "):].partition("(")
    return bool(sep) and head.replace(".", "_").replace(":", "_").isidentifier() and not _extract_tool_calls(last)


def _drop_dangling_called_line(text: str) -> str:
    if not _has_dangling_called_line(text):
        return text
    return "\n".join((text or "").rstrip().splitlines()[:-1]).rstrip()


def _escape_newlines_in_single_quotes(s: str) -> str:
    """Escapes raw newline characters inside single- or double-quoted literals so ast.parse succeeds."""
    out = []
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch in ('"', "'"):
            if s[i : i + 3] == ch * 3:
                quote = ch * 3
                out.append(quote)
                i += 3
                while i < n and s[i : i + 3] != quote:
                    if s[i] == "\\" and i + 1 < n:
                        out.append(s[i : i + 2])
                        i += 2
                    else:
                        out.append(s[i])
                        i += 1
                if i < n:
                    out.append(quote)
                    i += 3
                continue
            else:
                quote = ch
                out.append(quote)
                i += 1
                while i < n and s[i] != quote:
                    if s[i] == "\\" and i + 1 < n:
                        out.append(s[i : i + 2])
                        i += 2
                    elif s[i] == "\n":
                        out.append("\\n")
                        i += 1
                    elif s[i] == "\r":
                        out.append("\\r")
                        i += 1
                    else:
                        out.append(s[i])
                        i += 1
                if i < n:
                    out.append(quote)
                    i += 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _run_async_in_background_thread(coro):
    def target():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(coro)
        except Exception as e:
            print(f"[BACKGROUND TASK ERROR] {e}", flush=True)
        finally:
            loop.close()

    threading.Thread(target=target, daemon=True).start()


def _merge_consecutive_messages(messages: list[dict]) -> list[dict]:
    """Combines consecutive messages with the same role into a single message."""
    if not messages:
        return []

    merged = []
    for msg in messages:
        if (
            merged
            and merged[-1]["role"] == msg["role"]
            and msg["role"] != "tool"
            and not msg.get("tool_calls")
            and not merged[-1].get("tool_calls")
        ):
            prev, curr = merged[-1]["content"], msg["content"]
            if isinstance(prev, str) and isinstance(curr, str):
                merged[-1]["content"] = f"{prev}\n\n{curr}"
            else:
                p_list = prev if isinstance(prev, list) else [{"type": "text", "text": prev}]
                c_list = curr if isinstance(curr, list) else [{"type": "text", "text": curr}]
                merged[-1]["content"] = p_list + c_list
        else:
            merged.append(msg)
    return merged


def _build_vector_query(history: list[dict], max_messages: int = VECTOR_QUERY_MESSAGES) -> str:
    """Constructs a vector search query from the user's most recent real utterances (excluding assistant narration and third-party shared post bodies)."""
    messages = []

    for msg in reversed(history):
        if msg.get("role") != "user":
            continue
        msg_id = str(msg.get("id") or "")
        if msg_id.startswith(("tool_", "itm_", "sys_", "port_", "quest_")):
            continue
        text = re.sub(r"!\[[^\]]*\]\([^)]+\)", "", msg.get("text", "") or "").strip()
        if not text or text.startswith("[Tool Response") or text.lower().startswith("[system:"):
            continue
        if text.startswith(("[Shared post by ", "[Shared webpage from ")):
            header = text.split("\n", 1)[0]
            if msg.get("user_note") is not None:
                note = str(msg.get("user_note") or "").strip()
                text = f"{header}\n{note}".strip()
            elif "\n\n" in text:
                text = f"{header}\n{text.split('\n\n')[-1].strip()}".strip()
            else:
                text = header
        if text:
            messages.append(text)
            if len(messages) >= max_messages:
                break

    return " ".join(reversed(messages))


def _get_databank_contexts(query_text: str) -> tuple[str, object]:
    """Retrieve knowledge and databank files using vector embeddings."""
    if not query_text:
        return "", None

    try:
        from sanctuary.core.skills.vectorized_databank.databank import DataBankManager, get_embedding_model
        db = DataBankManager()
        if not db._load_data(db.db_path).get("chunks"):
            return "", None

        query_vector = get_embedding_model().encode(query_text)
        vec_budget, vec_top_k = _get_vector_budget()
        rag_context = db.query(
            query_text,
            top_k=vec_top_k,
            score_threshold=VECTOR_SCORE_THRESHOLD,
            exclude_source_type="chat_history",
            token_budget=vec_budget,
            query_vector=query_vector,
        )
        return rag_context, query_vector
    except Exception as e:
        print(f"Error querying data bank contexts: {e}")
        return "", None


def _build_tool_calls_pair(tool_name: str, args: dict, output: str, idx: int | None = None) -> list[dict]:
    """Builds a pair of execution call/response dictionaries for tool logging."""
    suffix = f"_{idx}_{uuid.uuid4().hex[:4]}" if idx is not None else ""
    call_id = f"call_{int(time.time())}{suffix}"

    return [
        {"type": "call", "name": tool_name, "args": args, "id": call_id},
        {"type": "response", "name": tool_name, "response": str(output), "id": call_id},
    ]


def _normalize_tool_name(tool_name: str) -> str:
    """Normalizes tool name aliases to standard internal forms."""
    return TOOL_ALIASES.get(tool_name, tool_name)


def _normalize_tool_call_paths(tool_name: str, args_str: str) -> str:
    r"""Normalizes Windows backslashes in file/directory path arguments to forward slashes
    so Python AST parsing never corrupts path characters into escape sequences (e.g. \r, \a, \u).
    """
    # 1. Quoted Windows drive paths: e.g. "C:\foo\bar" -> "C:/foo/bar"
    def fix_drive_path(m):
        return m.group(1) + m.group(2).replace("\\", "/")

    normalized = re.sub(r'(["\'])([a-zA-Z]:[\\/][^"\']*)', fix_drive_path, args_str)

    # 2. Named path parameters: path="...", cwd="...", etc.
    path_param_re = re.compile(
        r'(\b(?:path|filename|file_path|filepath|target_file|cwd|directory|working_dir|workspace|folder)\s*=\s*)(["\'])(.*?)\2',
        re.DOTALL
    )
    def fix_param_path(m):
        return m.group(1) + m.group(2) + m.group(3).replace("\\", "/") + m.group(2)

    return path_param_re.sub(fix_param_path, normalized)


def _parse_emulated_tool_call(tool_name: str, args_str: str) -> dict:
    """Parses tool call argument strings safely into dictionary structures, 
    handling multi-line code blocks and parameter aliases.
    """
    kwargs = {}
    args = []

    try:
        sanitized = _normalize_tool_call_paths(tool_name, args_str)
        sanitized = _escape_newlines_in_single_quotes(sanitized)
        parsed = ast.parse(f"dummy({sanitized})")
        call_node = parsed.body[0].value
        kwargs = {kw.arg: ast.literal_eval(kw.value) for kw in call_node.keywords}
        args = [ast.literal_eval(arg) for arg in call_node.args]
    except Exception:
        matches = TOOL_ARG_RE.findall(args_str)
        if matches:
            for key, quote, str_val, raw_val in matches:
                if quote:
                    val = (
                        str_val.replace('\\"', '"')
                        .replace("\\'", "'")
                        .replace("\\n", "\n")
                        .replace("\\t", "\t")
                        .replace("\\\\", "\\")
                    )
                    kwargs[key] = val
                else:
                    try:
                        kwargs[key] = ast.literal_eval(raw_val)
                    except Exception:
                        kwargs[key] = raw_val
        else:
            val = args_str.strip().strip("'\"")
            if val:
                args = [val]

    # --- Parameter Alias Normalization ---
    if tool_name == "delegate_coding":
        for alias in ("cwd", "directory", "workspace", "folder", "working_dir", "file_path", "filepath", "target_file", "AbsolutePath", "TargetFile"):
            if alias in kwargs and "path" not in kwargs:
                kwargs["path"] = kwargs.pop(alias)
        for alias in ("prompt", "request", "goal", "instruction", "query"):
            if alias in kwargs and "task" not in kwargs:
                kwargs["task"] = kwargs.pop(alias)
        if "phase" in kwargs and "workflow" not in kwargs:
            kwargs["workflow"] = kwargs.pop("phase")
    elif tool_name == "consult_cloud":
        for alias in ("query", "question", "task", "request"):
            if alias in kwargs and "prompt" not in kwargs:
                kwargs["prompt"] = kwargs.pop(alias)
    elif tool_name == "list_tools":
        for alias in ("query", "need", "category"):
            if alias in kwargs and "topic" not in kwargs:
                kwargs["topic"] = kwargs.pop(alias)
    elif tool_name in ("read_file", "list_dir", "edit_file", "write_file"):
        for alias in ("file_path", "filepath", "TargetFile", "AbsolutePath", "DirectoryPath"):
            if alias in kwargs and "path" not in kwargs:
                kwargs["path"] = kwargs.pop(alias)
        if tool_name == "read_file":
            for src_k, dst_k in (("StartLine", "start_line"), ("EndLine", "end_line")):
                if src_k in kwargs and dst_k not in kwargs:
                    kwargs[dst_k] = kwargs.pop(src_k)
        elif tool_name == "edit_file":
            for alias in ("old_str", "TargetContent"):
                if alias in kwargs and "target" not in kwargs:
                    kwargs["target"] = kwargs.pop(alias)
            for alias in ("new_str", "ReplacementContent"):
                if alias in kwargs and "replacement" not in kwargs:
                    kwargs["replacement"] = kwargs.pop(alias)
        elif tool_name == "write_file":
            if "CodeContent" in kwargs and "content" not in kwargs:
                kwargs["content"] = kwargs.pop("CodeContent")
            if "Overwrite" in kwargs and "overwrite" not in kwargs:
                kwargs["overwrite"] = kwargs.pop("Overwrite")
    elif tool_name == "run_command":
        for alias in ("CommandLine", "cmd"):
            if alias in kwargs and "command" not in kwargs:
                kwargs["command"] = kwargs.pop(alias)
    elif tool_name == "grep_search":
        for alias in ("pattern", "text", "Query"):
            if alias in kwargs and "query" not in kwargs:
                kwargs["query"] = kwargs.pop(alias)

    return {"args": args, "kwargs": kwargs}


def _execute_emulated_tool(tool_name: str, args_str: str) -> tuple[dict, str]:
    """Parses and executes an emulated tool call."""
    normalized_name = _normalize_tool_name(tool_name)
    parsed_args = _parse_emulated_tool_call(normalized_name, args_str)

    func = getattr(tools, normalized_name, None)
    if not func:
        return parsed_args, f"Error: Tool '{normalized_name}' not found."

    try:
        output = func(*parsed_args["args"], **parsed_args["kwargs"])
    except Exception as e:
        output = f"Error executing tool: {e}"

    return parsed_args, str(output)


def _get_safe_local_path(image_url: str, program_id: str = None) -> str | None:
    """Converts an image URL into a safe relative local path for active workspace."""
    if not image_url or "/images/" not in image_url:
        return None

    clean_url, _, query = image_url.partition("?")
    if not program_id and query:
        from urllib.parse import parse_qs
        q_prog = (parse_qs(query).get("program_id") or [None])[0]
        if q_prog:
            program_id = "".join(c for c in q_prog if c.isalnum() or c in "_-")

    raw_path = clean_url.split("/images/")[-1].replace("\\", "/")
    safe_parts = [
        "".join(c for c in part if c.isalnum() or c in "._-")
        for part in raw_path.split("/")
        if part and part not in (".", "..")
    ]

    cleaned_parts = [p for p in safe_parts if p and p not in (".", "..")]
    if not cleaned_parts:
        return None

    from sanctuary.variables.settings import PROGRAMS_DIR
    programs_root = Path(PROGRAMS_DIR)

    if program_id:
        explicit = programs_root.joinpath(program_id, *cleaned_parts)
        if explicit.exists():
            return str(explicit)

    active_program = get_active_program()
    primary = programs_root.joinpath(active_program, *cleaned_parts)
    if primary.exists():
        return str(primary)

    if programs_root.is_dir():
        for prog_dir in programs_root.iterdir():
            if prog_dir.is_dir():
                cand = prog_dir.joinpath(*cleaned_parts)
                if cand.exists():
                    return str(cand)

    return str(programs_root.joinpath(program_id or active_program, *cleaned_parts))


def strip_story(text: str) -> str:
    """Strips action narration inside asterisks and internal thinking tags."""
    if not text:
        return ""

    text = THINK_TAG_PATTERN.sub('', text)
    text = CHANNEL_TAG_RE.sub('', text)

    text = SINGLE_ASTERISK_RE.sub('', text)
    text = STANDALONE_ASTERISK_RE.sub('', text)

    text = MULTI_NEWLINE_RE.sub('\n\n', text)
    text = MULTI_SPACE_RE.sub(' ', text)
    return text.strip()


def is_real_user_msg(msg: dict) -> bool:
    """Determine if a message originates from a human user."""
    if msg.get('role') != 'user':
        return False

    text = msg.get('text', '') or ''
    if text.lower().startswith('[system:'):
        return False

    msg_id = msg.get('id', '')
    if msg_id:
        if any(msg_id.startswith(p) for p in ('tool_', 'port_', 'quest_', 'sys_', 'itm_')):
            return False
        if any(msg_id.startswith(p) for p in ('usr_', 'img_')):
            return True

    invalid_triggers = ('[Tool Response', '[SYSTEM:', 'Generate a portrait of yourself', '[GENERATE_IMAGE:', 'generate_program_portrait')
    return not any(text.startswith(t) or t in text for t in invalid_triggers)


def scan_and_tag_image(image_source: str | bytes | Path) -> str:
    """Scans an image via Pillow to extract format, dimensions, color profile, and embedded metadata/tags."""
    if not image_source:
        return "[Image Scan: No image provided]"

    import io
    import base64
    from pathlib import Path
    from PIL import Image, ImageStat

    filename = "Attached Image"
    raw_bytes = None

    try:
        if isinstance(image_source, bytes):
            raw_bytes = image_source
        elif isinstance(image_source, (str, Path)):
            src_str = str(image_source).strip()
            if src_str.startswith("data:"):
                # Handle base64 data URL
                header, _, b64_data = src_str.partition(",")
                raw_bytes = base64.b64decode(b64_data)
                if "image/" in header:
                    ext_part = header.split(";")[0].replace("data:image/", "")
                    filename = f"uploaded_image.{ext_part}"
            else:
                p = Path(src_str)
                if p.is_file():
                    filename = p.name
                    raw_bytes = p.read_bytes()
                elif os.path.exists(src_str):
                    p = Path(src_str)
                    filename = p.name
                    raw_bytes = p.read_bytes()

        if not raw_bytes:
            return f"[Image Scan: Could not locate image source '{image_source}']"

        size_kb = round(len(raw_bytes) / 1024, 1)

        with Image.open(io.BytesIO(raw_bytes)) as img:
            img_format = img.format or "Unknown Format"
            width, height = img.size
            mode = img.mode

            # Aspect ratio description
            ratio = width / height if height > 0 else 1.0
            if abs(ratio - 1.0) < 0.05:
                aspect_desc = "1:1 Square"
            elif ratio > 1.4:
                aspect_desc = f"{width}:{height} Landscape"
            elif ratio < 0.7:
                aspect_desc = f"{width}:{height} Portrait"
            else:
                aspect_desc = f"{width}:{height}"

            # Color profile & Brightness analysis
            rgb_img = img.convert("RGB")
            stat = ImageStat.Stat(rgb_img)
            avg_r, avg_g, avg_b = stat.mean[:3]
            brightness = round((avg_r * 0.299 + avg_g * 0.587 + avg_b * 0.114) / 2.55, 1)

            # Color tone classification
            color_tones = []
            if brightness < 20:
                color_tones.append("Very Dark / Shadows")
            elif brightness > 80:
                color_tones.append("Bright / High Key")

            if avg_r > avg_g + 20 and avg_r > avg_b + 20:
                color_tones.append("Warm Red / Orange")
            elif avg_g > avg_r + 15 and avg_g > avg_b + 15:
                color_tones.append("Green")
            elif avg_b > avg_r + 15 and avg_b > avg_g + 15:
                color_tones.append("Cool Blue / Cyan")
            elif max(avg_r, avg_g, avg_b) - min(avg_r, avg_g, avg_b) < 15:
                color_tones.append("Monochrome / Neutral Gray")
            else:
                color_tones.append("Balanced Color Palette")

            tones_str = ", ".join(color_tones)

            # Embedded PNG / EXIF metadata scanning
            meta_info = []
            if hasattr(img, "info") and isinstance(img.info, dict):
                for key in ("parameters", "description", "title", "Software", "Comment", "prompt"):
                    if val := img.info.get(key):
                        if isinstance(val, str) and val.strip():
                            clean_val = val.strip()[:300]
                            meta_info.append(f"{key}: {clean_val}")

            meta_str = ("\n- Embedded Metadata/Tags: " + " | ".join(meta_info)) if meta_info else ""

            return (
                f"[Image Scan & Tag Analysis]\n"
                f"- File: {filename}\n"
                f"- Format & Resolution: {img_format} ({mode}, {width}x{height} px, {aspect_desc}, {size_kb} KB)\n"
                f"- Color Profile & Lighting: Dominant Tones ({tones_str}), Avg Brightness ({brightness}%){meta_str}"
            )
    except Exception as e:
        return f"[Image Scan & Tag Analysis]\n- File: {filename}\n- Scan Status: Basic image file ({size_kb if 'size_kb' in locals() else 'N/A'} KB, parsing note: {e})"


def extract_uploaded_file_content(file_path: str | Path, max_chars: int = 8000) -> str:
    """Extracts text content or document summary from uploaded files (PDFs, text, code, CSVs)."""
    if not file_path:
        return ""

    p = Path(file_path)
    if not p.is_file():
        return ""

    filename = p.name
    ext = p.suffix.lower()
    file_size_kb = round(p.stat().st_size / 1024, 1)

    # PDF Parsing
    if ext == ".pdf":
        try:
            import pypdf
            reader = pypdf.PdfReader(str(p))
            num_pages = len(reader.pages)
            extracted_pages = []
            total_chars = 0
            for idx, page in enumerate(reader.pages):
                txt = page.extract_text() or ""
                if txt.strip():
                    extracted_pages.append(f"--- Page {idx + 1} ---\n{txt.strip()}")
                    total_chars += len(txt)
                if total_chars >= max_chars:
                    break
            content = "\n\n".join(extracted_pages)[:max_chars]
            if len(content.strip()) < 80:
                try:
                    from sanctuary.core import v1_client
                    ocr_md = v1_client.convert_document(str(p), filename)
                    if ocr_md:
                        content = ocr_md[:max_chars]
                except Exception:
                    pass
            return (
                f"[Attached Document: {filename} (PDF, {num_pages} pages, {file_size_kb} KB)]\n"
                f"--- DOCUMENT CONTENT START ---\n{content}\n--- DOCUMENT CONTENT END ---"
            )
        except Exception as e:
            return f"[Attached Document: {filename} (PDF, {file_size_kb} KB - PDF extraction note: {e})]"

    if ext in {".docx", ".pptx", ".xlsx"}:
        try:
            from sanctuary.core import v1_client
            converted = v1_client.convert_document(str(p), filename)
            if converted:
                snippet = converted[:max_chars]
                return (
                    f"[Attached Document: {filename} ({ext.upper().lstrip('.')}, {file_size_kb} KB)]\n"
                    f"--- DOCUMENT CONTENT START ---\n{snippet}\n--- DOCUMENT CONTENT END ---"
                )
        except Exception:
            pass

    # Text / Code / CSV / JSON / Markdown
    text_extensions = {".txt", ".md", ".py", ".json", ".csv", ".log", ".html", ".css", ".js", ".ts", ".xml", ".yaml", ".yml", ".c", ".cpp", ".h", ".sh", ".bat", ".ini", ".cfg"}
    if ext in text_extensions or ext.strip() == "":
        try:
            text_content = p.read_text(encoding="utf-8", errors="replace").strip()
            if text_content:
                snippet = text_content[:max_chars]
                truncated_note = f"\n[... Truncated after {max_chars} chars ...]" if len(text_content) > max_chars else ""
                return (
                    f"[Attached File: {filename} ({ext.upper().lstrip('.')} File, {file_size_kb} KB)]\n"
                    f"--- FILE CONTENT START ---\n{snippet}{truncated_note}\n--- FILE CONTENT END ---"
                )
        except Exception as e:
            return f"[Attached File: {filename} ({file_size_kb} KB - Read note: {e})]"

    return f"[Attached File: {filename} ({ext.upper().lstrip('.')} Binary File, {file_size_kb} KB)]"


