import json
import os
import time
import uuid
from pathlib import Path

from sanctuary.utils.utils import (
    _MAIN_DIRECTIVE_PROMPT,
    _STORY_MODE_DIRECTIVE_PROMPT,
    _merge_consecutive_messages,
)


_POST_INST_CACHE: dict[str, tuple[float, str]] = {}


def _extract_retrieval_query(user_msg: dict | None, raw_text: str) -> str:
    """Keep shared card header + user's own note so third-party post bodies don't pollute retrieval."""
    clean = (raw_text or "").strip()
    if not clean.startswith(("[Shared post by ", "[Shared webpage from ")):
        return clean
    header = clean.split("\n", 1)[0]
    if isinstance(user_msg, dict) and user_msg.get("user_note") is not None:
        note = str(user_msg.get("user_note") or "").strip()
        return f"{header}\n{note}".strip()
    if "\n\n" in clean:
        return f"{header}\n{clean.split('\n\n')[-1].strip()}".strip()
    return header


def _preview_tool_args(args: dict) -> dict:
    """Bounded copy of tool args for history display (long strings clipped to 320 chars)."""
    out = {}
    for k, v in (args or {}).items():
        out[k] = f"{v[:320]}..." if isinstance(v, str) and len(v) > 320 else v
    return out


class OsHistoryAdapter:
    def __init__(self, runner_obj, session_id: str, file_path_resolved, image_data, image_mime, query_vector=None):
        self.runner_obj = runner_obj
        self.session_id = session_id
        self.file_path_resolved = file_path_resolved
        self.image_data = image_data
        self.image_mime = image_mime
        self.query_vector = query_vector
        self._cached_post_injection = None
        self.matched_skill_records = []
        self._skills_retrieved = False
        self.has_sensitive_context = False

    def get_latest_image_data_url(self) -> str:
        """Return a `data:image/...;base64,...` URL if the active turn attached an image."""
        import base64
        import mimetypes

        if self.image_data and self.image_mime:
            return f"data:{self.image_mime};base64,{self.image_data}"
        if self.file_path_resolved and os.path.isfile(self.file_path_resolved):
            ext = os.path.splitext(self.file_path_resolved)[1].lower()
            if ext in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
                mime = mimetypes.guess_type(self.file_path_resolved)[0] or "image/png"
                try:
                    with open(self.file_path_resolved, "rb") as f:
                        b64 = base64.b64encode(f.read()).decode("ascii")
                    return f"data:{mime};base64,{b64}"
                except OSError:
                    return ""
        return ""

    def _get_chat_budget(self) -> int:
        chat_budget = os.getenv("LOCAL_CHAT_BUDGET", "4096")
        if chat_budget and chat_budget.isdigit():
            return max(2048, int(chat_budget))
        return 4096

    def _get_max_input_tokens(self, in_tool_loop: bool = False, cloud_gear: bool = False) -> int:
        # Conversational turns stay within LOCAL_CHAT_BUDGET so memory + vectors replace long-context prefill.
        # Active tool-loop iterations expand into the allocated KV context; Cloud Gears unlock 32K.
        if cloud_gear:
            from shell import v1_client

            cfg = v1_client.get_v1_settings()
            return v1_client.get_v1_model_info(cfg["default_model"])["context_tokens"]
        chat_budget = self._get_chat_budget()
        if not in_tool_loop:
            return chat_budget
        ctx_raw = os.getenv("LOCAL_CONTEXT", "8192")
        active_ctx = int(ctx_raw) if (ctx_raw and ctx_raw.isdigit()) else 8192
        return max(chat_budget, min(active_ctx - 2048, int(active_ctx * 0.75)))

    def _get_bridge_turns(self) -> int:
        # Scales the verbatim bridge window (4 to 10 user+program turn pairs) to the active chat budget.
        return max(4, min(10, round(self._get_chat_budget() / 680)))

    CHARS_PER_TOKEN = 3.5

    @staticmethod
    def _content_len(content) -> int:
        if isinstance(content, list):
            return sum(len(item.get("text", "")) if isinstance(item, dict) else len(item) for item in content)
        return len(content or "")

    def estimate_turn_tokens(self) -> int:
        """Estimate active turn + recent dialogue tokens without triggering context-drop logs."""
        history = self.runner_obj.sessions_history.get(self.session_id, [])
        total_chars = 0
        for msg in history[-24:]:
            if msg.get("role") in ("voice-call", "system-memory") or msg.get("compacted"):
                continue
            total_chars += len(str(msg.get("text") or ""))
        return int(total_chars / self.CHARS_PER_TOKEN)

    _POST_INJECTION_OPEN = (
        '<system_turn_context note="Internal background reference only — NOT written or attached by the user. '
        'Answer the user\'s message above using the conversation history and tool outputs.">'
    )
    _POST_INJECTION_CLOSE = "</system_turn_context>"

    @staticmethod
    def _compact_oversized_context_blocks(text: str, max_block_chars: int) -> str:
        """Compact oversized supplemental blocks without touching active implementation plans."""
        if not text or max_block_chars <= 0:
            return text
        for start_tag, end_tag in (
            ("[WORLD INFO]", "[END WORLD INFO]"),
            ("<knowledge_base>", "</knowledge_base>"),
            ("<recalled_journals>", "</recalled_journals>"),
            ("<conversation_memory>", "</conversation_memory>"),
            ("--- DOCUMENT CONTENT START ---", "--- DOCUMENT CONTENT END ---"),
            ("--- FILE CONTENT START ---", "--- FILE CONTENT END ---"),
        ):
            s_idx = text.find(start_tag)
            if s_idx == -1:
                continue
            e_idx = text.find(end_tag, s_idx + len(start_tag))
            if e_idx == -1:
                continue
            inner = text[s_idx + len(start_tag):e_idx]
            if len(inner) > max_block_chars:
                keep = max(240, max_block_chars)
                compacted = "\n" + inner.strip()[:keep].rstrip() + "\n... [context compacted to preserve recent dialogue]\n"
                text = text[:s_idx + len(start_tag)] + compacted + text[e_idx:]
        return text

    @classmethod
    def _fit_post_injection(cls, post_injection: str, max_chars: int) -> str:
        """Fit supplemental per-turn blocks into `max_chars` while keeping active plans and tail directives."""
        clean = (post_injection or "").strip()
        if not clean:
            return ""
        if max_chars <= 0:
            return ""
        if len(clean) <= max_chars:
            return clean
        compacted = cls._compact_oversized_context_blocks(clean, max(240, max_chars // 3))
        if len(compacted) <= max_chars:
            return compacted
        compacted = cls._compact_oversized_context_blocks(compacted, 240)
        if len(compacted) <= max_chars:
            return compacted
        if max_chars <= 320:
            return compacted[-max_chars:].lstrip()
        head_keep = int(max_chars * 0.55)
        tail_keep = max(160, max_chars - head_keep - 48)
        return f"{compacted[:head_keep].rstrip()}\n... [reference context trimmed] ...\n{compacted[-tail_keep:].lstrip()}"

    def _build_tiered_messages(
        self,
        system_content: str,
        raw_messages: list[dict],
        post_injection: str,
        max_input_tokens: int | None = None,
        in_tool_loop: bool = False,
        cloud_gear: bool = False,
        turn_msg_ids: list[str] | None = None,
    ) -> list[dict]:
        """
        Assembles the OpenAI payload in prefix-cache order:
          1. System prompt (static instructions, then the slow-changing memory chronicle).
          2. Chat history, trimmed monotonically from the oldest end in user-turn blocks with a 3-turn floor.
          3. Latest user turn with bounded `<system_turn_context>` appended after reserving the dialogue floor.
        """
        if max_input_tokens is None:
            max_input_tokens = self._get_max_input_tokens(in_tool_loop=in_tool_loop, cloud_gear=cloud_gear)
        char_budget = int(max_input_tokens * self.CHARS_PER_TOKEN)

        chat_turns = [m for m in raw_messages if m.get("role") != "system"]

        latest_user_idx = None
        for i in range(len(chat_turns) - 1, -1, -1):
            if chat_turns[i].get("role") == "user" and not str(chat_turns[i].get("content", "")).startswith("[Tool Response from"):
                latest_user_idx = i
                break
        if latest_user_idx is None:
            for i in range(len(chat_turns) - 1, -1, -1):
                if chat_turns[i].get("role") == "user":
                    latest_user_idx = i
                    break

        lengths = [self._content_len(t.get("content")) for t in chat_turns]
        available = char_budget - len(system_content)
        protected_from = latest_user_idx if latest_user_idx is not None else len(chat_turns)
        user_turn_indices = [
            i for i in range(protected_from)
            if chat_turns[i].get("role") == "user"
            and not str(chat_turns[i].get("content", "")).startswith("[Tool Response from")
        ]
        floor_idx = user_turn_indices[-3] if len(user_turn_indices) >= 3 else 0

        # Budget supplemental `post_injection` BEFORE trimming history so lorebook/RAG blocks
        # never evict the protected recent dialogue floor (`floor_idx..end`).
        if post_injection and post_injection.strip():
            wrapper_overhead = len(self._POST_INJECTION_OPEN) + len(self._POST_INJECTION_CLOSE) + 4
            floor_and_current = sum(lengths[floor_idx:])
            soft_cap = max(800, int(max(0, available) * (0.50 if cloud_gear else 0.38)))
            if floor_idx < protected_from:
                headroom = available - floor_and_current - wrapper_overhead
                post_cap = max(360, min(soft_cap, headroom)) if headroom < len(post_injection) else soft_cap
            else:
                post_cap = max(600, min(soft_cap, available - floor_and_current - wrapper_overhead))
            fitted_post = self._fit_post_injection(post_injection, post_cap)
            if fitted_post:
                wrapped_post = f"{self._POST_INJECTION_OPEN}\n{fitted_post}\n{self._POST_INJECTION_CLOSE}"
                if latest_user_idx is not None:
                    user_turn = chat_turns[latest_user_idx]
                    if isinstance(user_turn.get("content"), str):
                        user_turn["content"] = f"{wrapped_post}\n\n{user_turn['content']}"
                    elif isinstance(user_turn.get("content"), list):
                        user_turn["content"].append({"type": "text", "text": f"\n\n{wrapped_post}"})
                    lengths[latest_user_idx] = self._content_len(user_turn.get("content"))
                else:
                    chat_turns.append({"role": "user", "content": wrapped_post})
                    lengths.append(len(wrapped_post))
                    latest_user_idx = len(chat_turns) - 1
                    protected_from = latest_user_idx
                    if turn_msg_ids is not None:
                        turn_msg_ids.append("")

        meta = self.runner_obj._get_memory_meta(self.session_id) if hasattr(self.runner_obj, "_get_memory_meta") else None
        prev_cut_id = str(meta.get("history_cut_msg_id") or "") if isinstance(meta, dict) else ""
        cut = 0
        if prev_cut_id and turn_msg_ids and len(turn_msg_ids) == len(chat_turns) and prev_cut_id in turn_msg_ids[:floor_idx + 1]:
            cut = turn_msg_ids.index(prev_cut_id)

        # Phase A: trim oldest history up to floor_idx in 2-user-turn steps
        while cut < floor_idx and sum(lengths[cut:]) > available:
            next_candidates = [u for u in user_turn_indices if cut < u <= floor_idx]
            if len(next_candidates) >= 2:
                cut = next_candidates[1]
            else:
                cut = floor_idx

        # Phase B: if an attached document inside `latest_user_idx` itself still pushes floor over budget, compact it
        if sum(lengths[cut:]) > available and latest_user_idx is not None:
            user_turn = chat_turns[latest_user_idx]
            block_cap = max(320, int(max(0, available) * 0.22))
            if isinstance(user_turn.get("content"), str):
                user_turn["content"] = self._compact_oversized_context_blocks(user_turn["content"], block_cap)
            elif isinstance(user_turn.get("content"), list):
                for item in user_turn["content"]:
                    if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
                        item["text"] = self._compact_oversized_context_blocks(item["text"], block_cap)
            lengths[latest_user_idx] = self._content_len(user_turn.get("content"))

        # Phase C: hard safety cap only if raw dialogue turns themselves exceed available
        while cut < protected_from and sum(lengths[cut:]) > available:
            next_candidates = [u for u in user_turn_indices if u > cut]
            if next_candidates:
                cut = next_candidates[0]
            else:
                cut += 1

        # Never ratchet `history_cut_msg_id` past `floor_idx` so temporary large turns never blind future turns
        persist_cut = min(cut, floor_idx)
        if isinstance(meta, dict) and turn_msg_ids and len(turn_msg_ids) == len(chat_turns):
            if 0 < persist_cut < len(turn_msg_ids) and turn_msg_ids[persist_cut]:
                meta["history_cut_msg_id"] = turn_msg_ids[persist_cut]
            elif persist_cut == 0:
                meta.pop("history_cut_msg_id", None)

        if cut:
            print(f"[CONTEXT] Dropped {cut} oldest messages to fit the context budget.", flush=True)

        kept = list(chat_turns[cut:])
        kept_lengths = lengths[cut:]
        user_pos = (latest_user_idx - cut) if latest_user_idx is not None else -1
        # Hard cap: if the current turn's own tool-loop steps still overflow, drop the oldest ones
        # (the task ledger already carries their results), keeping the latest exchange.
        if user_pos >= 0:
            dropped = 0
            while sum(kept_lengths) > available and len(kept) - user_pos - 1 > 2:
                end_del = user_pos + 2
                while end_del < len(kept) and kept[end_del].get("role") == "tool":
                    end_del += 1
                if end_del >= len(kept):
                    break
                dropped += end_del - (user_pos + 1)
                del kept[user_pos + 1:end_del]
                del kept_lengths[user_pos + 1:end_del]
            if dropped:
                print(f"[CONTEXT] Dropped {dropped} old tool-loop messages from the current turn.", flush=True)
                if hasattr(self.runner_obj, "_get_memory_meta"):
                    ledger = ((self.runner_obj._get_memory_meta(self.session_id).get("coding_state") or {}).get("ledger") or [])[-8:]
                    if ledger:
                        note = "[Earlier tool steps in this turn compacted; work ledger so far:\n" + "\n".join(f"- {x}" for x in ledger) + "]"
                        kept.insert(user_pos + 1, {"role": "user", "content": note})
                        kept_lengths.insert(user_pos + 1, len(note))
            if sum(kept_lengths) > available and len(kept) - user_pos - 1 >= 1:
                last = kept[-1]
                if isinstance(last.get("content"), str) and len(last["content"]) > 1500:
                    over = sum(kept_lengths) - available
                    keep_chars = max(1500, len(last["content"]) - over)
                    last["content"] = last["content"][:keep_chars] + "\n... [output truncated to fit context]"

        final_messages = [{"role": "system", "content": system_content.strip()}]
        final_messages.extend(kept)

        return _merge_consecutive_messages(final_messages)

    def get_openai_messages(
        self, sys_inst: str, rag_context: str, memory_context: str = "", turn_directive: str = "", cloud_gear: bool = False, coding_mode: bool = False
    ) -> list[dict]:
        from sanctuary.core.program_config import is_story_mode, replace_placeholders
        from sebile.runner import get_active_program
        from sebile.runner import _get_safe_local_path, prune_orphan_turn_artifacts

        _IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")
        _MEDIA_SKIP_DOC_EXTS = _IMAGE_EXTS + (".mp4", ".webm")

        def _resolve_existing_media_source(raw_url: str | None, sender_id: str | None = None) -> str | None:
            if not raw_url or not isinstance(raw_url, str):
                return None
            if raw_url.startswith("data:"):
                return raw_url
            local_p = _get_safe_local_path(raw_url, program_id=sender_id)
            if local_p and os.path.isfile(local_p):
                return local_p
            if os.path.isfile(raw_url):
                return raw_url
            return None

        def _safe_image_scan(src: str | None) -> str:
            if not src:
                return ""
            is_img = src.startswith("data:image/") or src.lower().endswith(_IMAGE_EXTS)
            if not is_img:
                return ""
            from sanctuary.utils.utils import scan_and_tag_image
            info = scan_and_tag_image(src)
            if not info or info.startswith(("[Image Scan: Could not locate", "[Image Scan: No image", "[Image Scan: Error")):
                return ""
            return info

        history = self.runner_obj.sessions_history.get(self.session_id, [])
        filtered_history = [
            msg for msg in history
            if msg.get("role") not in ("voice-call", "system-memory")
            and not msg.get("compacted")
            and (msg.get("text") or "").strip() not in ("*(Generation cancelled)*", "*(Generation stopped)*", "(Generation cancelled)", "(Generation stopped)")
        ]

        is_gen = self.session_id in getattr(self.runner_obj, "generating_sessions", set())
        prune_orphan_turn_artifacts(filtered_history, is_generating=is_gen)

        if not filtered_history:
            return [{"role": "system", "content": sys_inst}]

        # Anchor the verbatim dialogue window to the 12-turn memory compaction cycle:
        # turns older than (last_summarized_turn - bridge_turns) are already distilled
        # in `epic_chronicle` and `recent_chapters`, so dropping them keeps the prompt compact
        # and shifts the history prefix only when a new 12-turn chapter is summarized.
        meta = self.runner_obj._get_memory_meta(self.session_id)
        last_summarized_turn = meta.get("last_summarized_turn", 0)
        bridge_turns = self._get_bridge_turns()
        if last_summarized_turn > 0:
            hidden_prefixes = ("tool_", "port_", "quest_", "sys_", "itm_")
            dialogue_indices = [
                i for i, m in enumerate(filtered_history)
                if m.get("role") in ("user", "assistant", "program")
                and not m.get("id", "").startswith(hidden_prefixes)
                and not (m.get("text") or "").startswith("[Tool Response from")
                and not (m.get("text") or "").lower().startswith("[system:")
            ]
            start_offset = 1 if (dialogue_indices and filtered_history[dialogue_indices[0]].get("role") == "program") else 0
            total_paired_turns = (len(dialogue_indices) - start_offset) // 2
            if last_summarized_turn <= total_paired_turns:
                cutoff_turn = max(0, last_summarized_turn - bridge_turns)
                if cutoff_turn > 0:
                    cutoff_diag_pos = start_offset + (cutoff_turn * 2)
                    if cutoff_diag_pos < len(dialogue_indices):
                        first_kept_idx = dialogue_indices[cutoff_diag_pos]
                        filtered_history = filtered_history[first_kept_idx:]

        latest_user_idx = -1
        has_new_image = bool((self.image_data and self.image_mime) or self.file_path_resolved)

        for idx in range(len(filtered_history) - 1, -1, -1):
            msg = filtered_history[idx]
            if msg.get("role") == "user":
                if msg.get("id", "").startswith("tool_") or msg.get("text", "").startswith("[Tool Response from"):
                    continue
                latest_user_idx = idx
                break

        group_meta = getattr(self.runner_obj, "sessions_group_meta", {}).get(self.session_id)
        is_group = bool(group_meta and group_meta.get("is_group"))

        raw_messages = []
        turn_msg_ids: list[str] = []
        emitted_itm_call_ids: set[str] = set()
        last_tool_idx = max(
            (i for i, m in enumerate(filtered_history)
             if m.get("id", "").startswith("tool_") or m.get("text", "").startswith("[Tool Response from")),
            default=-1,
        )
        prev_user_idx = -1
        if latest_user_idx > 0:
            for p_idx in range(latest_user_idx - 1, -1, -1):
                pm = filtered_history[p_idx]
                if (
                    pm.get("role") == "user"
                    and not pm.get("id", "").startswith("tool_")
                    and not str(pm.get("text") or "").startswith("[Tool Response from")
                ):
                    prev_user_idx = p_idx
                    break

        in_tool_loop = latest_user_idx >= 0 and last_tool_idx > latest_user_idx
        chat_budget_chars = int(self._get_chat_budget() * self.CHARS_PER_TOKEN)
        recent_prior_tool_cap = max(3200, int(chat_budget_chars * (0.45 if cloud_gear else 0.28)))
        older_prior_tool_cap = max(1400, int(chat_budget_chars * 0.10))
        loop_budget_chars = int(
            self._get_max_input_tokens(in_tool_loop=True, cloud_gear=cloud_gear) * self.CHARS_PER_TOKEN
        )
        loop_tool_cap = max(1800, int(loop_budget_chars * (0.45 if cloud_gear else 0.12)))
        has_read_webpage_in_loop = in_tool_loop and any(
            (m.get("id", "").startswith("tool_") or str(m.get("text") or "").startswith("[Tool Response from read_webpage"))
            and "read_webpage" in str(m.get("text") or "")
            for m in filtered_history[latest_user_idx + 1:]
        )

        pending_cloud_calls: list[str] = []
        for idx, msg in enumerate(filtered_history):
            role = "assistant" if msg["role"] == "program" else "user"
            msg_id = msg.get("id", "")
            content_text = replace_placeholders(msg.get("text") or "")
            if (
                has_read_webpage_in_loop
                and idx == latest_user_idx
                and role == "user"
                and not msg_id.startswith("tool_")
                and content_text.startswith("[Shared webpage from ")
            ):
                header = content_text.split("\n", 1)[0]
                user_note = (msg.get("user_note") or "").strip()
                content_text = f"{header}\n\n{user_note}" if user_note else header

            if is_group and role == "assistant" and msg.get("sender_name"):
                s_name = msg["sender_name"]
                if not content_text.startswith(f"[{s_name}]") and not content_text.startswith(f"{s_name}:"):
                    content_text = f"[{s_name}]: {content_text}"

            # Intermediate (itm_) tool-call turns: local models see [tool(...)] tags;
            # cloud gears emit native OpenAI assistant(tool_calls) + role="tool"(tool_call_id) pairs.
            if msg.get("tool_calls") and msg_id.startswith("itm_"):
                calls = [tc for tc in msg["tool_calls"] if tc.get("type") == "call"]
                for tc in calls:
                    if tc.get("id"):
                        emitted_itm_call_ids.add(str(tc["id"]))
                if cloud_gear:
                    follow_count = 0
                    scan = idx + 1
                    while scan < len(filtered_history):
                        fm = filtered_history[scan]
                        f_id = str(fm.get("id") or "")
                        f_txt = str(fm.get("text") or "")
                        if f_id.startswith("tool_") and not f_id.startswith("tool_ckpt_") and f_txt.startswith("[Tool Response from "):
                            follow_count += 1
                            scan += 1
                        else:
                            break
                    paired_calls = calls[-follow_count:] if follow_count and len(calls) >= follow_count else calls[:follow_count]
                    if paired_calls:
                        oa_tcs = []
                        for c_idx, tc in enumerate(paired_calls):
                            cid = str(tc.get("id") or f"{msg_id}_tc_{c_idx}")
                            pending_cloud_calls.append(cid)
                            oa_tcs.append({
                                "id": cid,
                                "type": "function",
                                "function": {
                                    "name": str(tc.get("name") or "tool"),
                                    "arguments": json.dumps(tc.get("args") or {}, ensure_ascii=False),
                                },
                            })
                        raw_messages.append({"role": "assistant", "content": content_text, "tool_calls": oa_tcs})
                        turn_msg_ids.append(msg_id)
                        continue
                    if not content_text.strip():
                        continue
                else:
                    non_sebile = [
                        tc for tc in calls
                        if not str(tc.get("name") or "").startswith("sebile:")
                    ]
                    for tc in non_sebile:
                        args_list = [
                            f"{k}={json.dumps(v, ensure_ascii=False)}" if isinstance(v, str) else f"{k}={v}"
                            for k, v in _preview_tool_args(tc.get("args") or {}).items()
                        ]
                        content_text += f"\n[{tc.get('name')}({', '.join(args_list)})]"
                    if not content_text.strip():
                        continue
            elif role == "assistant" and not msg_id.startswith("itm_") and msg.get("tool_calls"):
                # Completed Sebile turns attach tool_calls directly to prgm_*/img_* messages.
                # Preserve unemitted tool call+response summaries as <tool_context> without call-tag syntax.
                paired: dict[str, dict] = {}
                for tc in msg["tool_calls"]:
                    if not isinstance(tc, dict):
                        continue
                    cid = str(tc.get("id") or "")
                    if cid and cid in emitted_itm_call_ids:
                        continue
                    t_name = str(tc.get("name") or "")
                    if t_name == "finish":
                        continue
                    if t_name.startswith("sebile:") and t_name[7:] in ("read_file","write_file","apply_patch","file_editor","run_command","search_code","oasis_engine","task_tracker","update_plan_step","spawn_subagent","list_files","grep_search","start_coding","end_coding","exit_coding","add_coding_note","query_coding_notes"):
                        continue
                    slot = paired.setdefault(cid or f"idx_{len(paired)}", {"name": t_name, "args": {}, "response": ""})
                    if tc.get("type") == "call":
                        slot["name"] = t_name or slot["name"]
                        slot["args"] = tc.get("args") or {}
                    elif tc.get("type") == "response":
                        slot["name"] = t_name or slot["name"]
                        slot["response"] = str(tc.get("response") or "")
                is_recent_prior = prev_user_idx >= 0 and prev_user_idx <= idx < latest_user_idx
                snip_cap = 1400 if is_recent_prior else 280
                ctx_cap = recent_prior_tool_cap if is_recent_prior else older_prior_tool_cap
                ctx_lines = []
                total_ctx_chars = 0
                for entry in paired.values():
                    if not entry["name"]:
                        continue
                    compact_args = json.dumps(_preview_tool_args(entry["args"]), ensure_ascii=False)
                    if len(compact_args) > 160:
                        compact_args = compact_args[:157] + "..."
                    resp_snip = " ".join(entry["response"].split())[:snip_cap]
                    line = f"- {entry['name']} {compact_args}" + (f" => {resp_snip}" if resp_snip else "")
                    if total_ctx_chars + len(line) > ctx_cap and ctx_lines:
                        break
                    ctx_lines.append(line)
                    total_ctx_chars += len(line)
                if ctx_lines:
                    ctx_block = "<tool_context>\n" + "\n".join(ctx_lines) + "\n</tool_context>"
                    content_text = f"{content_text}\n\n{ctx_block}".strip() if content_text.strip() else ctx_block

            if cloud_gear and role == "assistant" and msg_id.startswith("itm_") and not content_text.strip():
                continue

            # Keep the immediately preceding turn's tool output (e.g. scraped article) generous for follow-ups;
            # compact older turns more tightly so they do not crowd out dialogue history.
            eff_prior_cap = (
                recent_prior_tool_cap
                if (prev_user_idx >= 0 and prev_user_idx <= idx < latest_user_idx)
                else older_prior_tool_cap
            )
            if (
                idx < latest_user_idx
                and (msg_id.startswith("tool_") or content_text.startswith("[Tool Response from"))
                and len(content_text) > eff_prior_cap
            ):
                head_len = int(eff_prior_cap * 0.65)
                tail_len = int(eff_prior_cap * 0.25)
                content_text = (
                    f"{content_text[:head_len]}\n"
                    f"... [Earlier tool output compacted ({len(content_text)} chars)] ...\n"
                    f"{content_text[-tail_len:]}"
                )

            # Within the current turn only the newest tool result stays in full; earlier ones were already
            # distilled into the task ledger, and keeping them would overflow the window during long jobs.
            if (
                idx > latest_user_idx
                and idx != last_tool_idx
                and (msg_id.startswith("tool_") or content_text.startswith("[Tool Response from"))
                and len(content_text) > loop_tool_cap
            ):
                content_text = f"{content_text[:int(loop_tool_cap * 0.6)]}\n... [Earlier tool output compacted ({len(content_text)} chars); re-read if needed]"

            if cloud_gear and msg_id.startswith("tool_") and pending_cloud_calls and content_text.startswith("[Tool Response from "):
                cid = pending_cloud_calls.pop(0)
                _, sep, body = content_text.partition("]:\n")
                if not sep:
                    _, _, body = content_text.partition("]:")
                raw_messages.append({"role": "tool", "tool_call_id": cid, "content": body.lstrip("\n")})
                turn_msg_ids.append(msg_id)
                continue

            if idx == latest_user_idx:
                msg_media_local = _resolve_existing_media_source(
                    msg.get("image_url"),
                    msg.get("sender_id") if msg.get("role") == "program" else None,
                )
                img_src = (
                    f"data:{self.image_mime};base64,{self.image_data}"
                    if self.image_data and self.image_mime
                    else (
                        self.file_path_resolved
                        if (self.file_path_resolved and os.path.isfile(self.file_path_resolved))
                        else msg_media_local
                    )
                )
                from sanctuary.utils.utils import extract_uploaded_file_content
                scan_info = _safe_image_scan(img_src)
                doc_path = (
                    self.file_path_resolved
                    if (self.file_path_resolved and os.path.isfile(self.file_path_resolved))
                    else (
                        msg_media_local
                        if (msg_media_local and not msg_media_local.startswith("data:") and not msg_media_local.lower().endswith(_MEDIA_SKIP_DOC_EXTS))
                        else None
                    )
                )
                doc_info = extract_uploaded_file_content(doc_path) if doc_path else ""

                extra_parts = [p for p in (doc_info, scan_info) if p]
                if extra_parts:
                    content_text = f"{content_text}\n\n" + "\n\n".join(extra_parts)

                raw_messages.append({"role": role, "content": content_text.strip()})
                turn_msg_ids.append(msg_id)
                continue

            if msg.get("image_url"):
                hist_media_local = _resolve_existing_media_source(
                    msg.get("image_url"),
                    msg.get("sender_id") if msg.get("role") == "program" else None,
                )
                scan_info = _safe_image_scan(hist_media_local)
                if scan_info:
                    content_text = f"{content_text}\n\n{scan_info}".strip()
            if role == "assistant" and "[list_" in content_text:
                content_text = "\n".join(
                    ln for ln in content_text.splitlines() if not ln.lstrip().startswith("[list_")
                ).strip()
            raw_messages.append({"role": role, "content": content_text})
            turn_msg_ids.append(msg_id)

        group_meta = (getattr(self.runner_obj, "sessions_group_meta", None) or {}).get(self.session_id)
        if group_meta and group_meta.get("is_group"):
            active_prog = group_meta.get("host_id") or get_active_program()
        else:
            active_prog = (
                (getattr(self.runner_obj, "sessions_program", None) or {}).get(self.session_id)
                or getattr(self.runner_obj, "program_id", None)
                or get_active_program()
            )
        story_active = is_story_mode(active_prog)

        directive = _STORY_MODE_DIRECTIVE_PROMPT if story_active else _MAIN_DIRECTIVE_PROMPT

        # Static instructions first, then the memory chronicle (refreshed once every 12 turns).
        system_content = f"{sys_inst}{directive}"
        if memory_context:
            system_content = f"{system_content.rstrip()}\n\n{memory_context}"

        # Per-turn blocks ride on the latest user turn so the system prompt and history stay cached.
        # They are computed once per turn so every tool-loop pass shares the same prefix.
        if self._cached_post_injection is None:
            self._cached_post_injection = self._build_post_injection(
                history, filtered_history, latest_user_idx, active_prog, story_active, rag_context, "", coding_mode=coding_mode
            )
        post_injection = self._cached_post_injection
        if not story_active:
            fmt_note = "[FORMAT REMINDER: Narration in *italics* (first person, present tense); dialogue in plain text without quotation marks.]"
            post_injection = f"{post_injection}\n\n{fmt_note}" if post_injection else fmt_note
        if turn_directive:
            post_injection = f"{post_injection}\n\n{turn_directive}" if post_injection else turn_directive

        msgs = self._build_tiered_messages(
            system_content=system_content,
            raw_messages=raw_messages,
            post_injection=post_injection,
            in_tool_loop=in_tool_loop,
            cloud_gear=cloud_gear,
            turn_msg_ids=turn_msg_ids,
        )

        return msgs

    def _build_post_injection(
        self, history, filtered_history, latest_user_idx, active_prog, story_active, rag_context, turn_directive, coding_mode: bool = False
    ) -> str:
        from sanctuary.core.program_config import _load_card_data, replace_placeholders
        from sanctuary.tools.lorebook import get_active_lore

        post_blocks = []

        # 1. Card / mode / session-stable blocks (slowest-changing first)
        speaker_prog = getattr(self, "speaker_id", None) or active_prog
        resp_inst = ""
        try:
            card = _load_card_data(speaker_prog) or {}
            post_inst = str(card.get("post_history_instructions") or "").strip()
            if post_inst:
                post_blocks.append(replace_placeholders(post_inst, program_id=speaker_prog))
            resp_inst = str(card.get("system_prompt") or "").strip()
        except Exception as e:
            print(f"Error loading card post-history/response instructions: {e}", flush=True)

        if story_active:
            post_blocks.append(replace_placeholders(
                "# STORY MODE REMINDER\n"
                "Write a vivid, unhurried story passage that advances the plot. "
                "Do not write {{user}}'s actions, words, or thoughts."
            ))

        for msg in history:
            if msg.get("role") == "system-memory" and msg.get("text", "").strip():
                clean_mem = msg["text"].replace("[System Memory of older conversation turns]:", "").strip()
                post_blocks.append(f"<conversation_memory>\n{clean_mem}\n</conversation_memory>")

        last_user_entry = next(
            (
                m for m in reversed(filtered_history)
                if m.get("role") == "user"
                and not m.get("id", "").startswith("tool_")
                and not m.get("text", "").startswith("[Tool Response from")
            ),
            None,
        )
        last_user_msg = (last_user_entry or {}).get("text", "")
        retrieval_query = _extract_retrieval_query(last_user_entry, last_user_msg)

        if not story_active and hasattr(self.runner_obj, "_get_memory_meta"):
            try:
                from sebile.artifacts import format_coding_state_block, has_active_plan

                meta = self.runner_obj._get_memory_meta(self.session_id)
                whiteboard_open = bool(coding_mode or has_active_plan(meta))
                matched_notes = []
                if whiteboard_open and retrieval_query:
                    try:
                        from sanctuary.tools.journals import match_coding_notes

                        matched_notes = match_coding_notes(
                            retrieval_query,
                            active_prog,
                            query_vector=self.query_vector,
                            limit=3,
                            session_id=self.session_id,
                        )
                        if matched_notes:
                            self.has_sensitive_context = True
                    except Exception:
                        matched_notes = []
                if whiteboard_open:
                    coding_block = format_coding_state_block(meta, recalled_notes=matched_notes)
                    if coding_block:
                        post_blocks.append(coding_block)
            except Exception as ce:
                print(f"[plan_state] Post-injection error: {ce}", flush=True)

        # 2. Turn-retrieved context blocks
        try:
            lore_before, lore_after = get_active_lore(active_prog, filtered_history)
            all_lore = (lore_before or []) + (lore_after or [])
            if all_lore:
                post_blocks.append(f"[WORLD INFO]\n{'\n\n'.join(all_lore)}\n[END WORLD INFO]")
        except Exception as le:
            print(f"[lorebook] Injection error: {le}")

        if retrieval_query:
            try:
                from sanctuary.tools.journals import match_journals
                matched = match_journals(retrieval_query, active_prog, query_vector=self.query_vector)
                if matched:
                    self.has_sensitive_context = True
                    journals_text = "\n".join(f"- {replace_placeholders(e['content'])}" for e in matched)
                    post_blocks.append(f"<recalled_journals>\n{journals_text}\n</recalled_journals>")
            except Exception as je:
                print(f"Error matching journals: {je}")

        if rag_context:
            post_blocks.append(f"<knowledge_base>\n{rag_context}\n</knowledge_base>")

        if retrieval_query:
            try:
                from sebile.skill_retriever import (
                    format_skill_records,
                    retrieve_matched_skill_records,
                )
                if not getattr(self, "_skills_retrieved", False):
                    self.matched_skill_records = retrieve_matched_skill_records(
                        query=retrieval_query,
                        story_active=story_active,
                        threshold=0.50,
                        top_k=2,
                        query_vector=self.query_vector,
                    )
                    self._skills_retrieved = True
                skills = format_skill_records(self.matched_skill_records)
                if skills:
                    post_blocks.append(skills)
            except Exception as se:
                print(f"[skills] Retrieval error: {se}")

        has_web_tool_in_loop = any(
            (m.get("id", "").startswith("tool_") or "[Tool Response from " in str(m.get("text") or ""))
            and any(t in str(m.get("text") or "") for t in ("read_webpage", "web_search", "browser_action"))
            for m in filtered_history[latest_user_idx + 1:]
        )
        if (last_user_msg and ("http://" in last_user_msg or "https://" in last_user_msg)) or has_web_tool_in_loop:
            post_blocks.append(
                "# WEB & RESEARCH GROUNDING DIRECTIVE\n"
                "Ground your answer in concrete facts, commands, structure, and technical specifics from the retrieved webpage(s) or search results. "
                "Do not speculate before tools run or rely on vague card previews."
            )

        # 3. Volatile per-minute / per-iteration blocks (dead last)
        try:
            from sanctuary.core.program_config import load_dynamic_runtime_context
            previous_ts = next(
                (m["timestamp"] for m in reversed(filtered_history[:latest_user_idx]) if m.get("timestamp")),
                None,
            ) if latest_user_idx > 0 else None
            dyn_ctx = load_dynamic_runtime_context(previous_ts).strip()
            if dyn_ctx:
                post_blocks.append(dyn_ctx)
        except Exception as e:
            print(f"[runtime context] Injection error: {e}")

        if resp_inst:
            post_blocks.append(
                f"# RESPONSE INSTRUCTIONS (FOLLOW STRICTLY)\n{replace_placeholders(resp_inst, program_id=speaker_prog)}"
            )

        if turn_directive:
            post_blocks.append(turn_directive)

        return "\n\n".join(post_blocks)

    def append_assistant_message(self, text: str, tool_calls_data: list, invocation_id: str, intermediate: bool = False, speaker_id: str = None):
        from sanctuary.core.mood_inversion import extract_and_strip_mood
        from sebile.runner import get_active_program
        from sanctuary.core.program_config import _load_card_data

        sender_id = speaker_id or getattr(self.runner_obj, "sessions_program", {}).get(self.session_id) or get_active_program()
        speaker_card = _load_card_data(sender_id)
        sender_name = speaker_card.get("name") if speaker_card else sender_id.title()

        group_meta = getattr(self.runner_obj, "sessions_group_meta", {}).get(self.session_id)
        is_host = True
        if group_meta and group_meta.get("is_group"):
            is_host = (sender_id == group_meta.get("host_id"))

        clean_text = text.strip() if text else ""
        is_image_turn = bool(clean_text and clean_text.startswith("![") and clean_text.endswith(")"))

        clean_text, mood_details = extract_and_strip_mood(text, program_id=sender_id)
        if is_image_turn:
            mood_details = None

        if is_host and mood_details:
            self.runner_obj.update_inversion_state_with_mood(self.session_id, mood_details.get("name"))

        winning_mode = self.runner_obj.sessions_inversion_state.get(self.session_id, {}).get("active_inversion", "")
        with self.runner_obj._lock:
            history = self.runner_obj.sessions_history.setdefault(self.session_id, [])

            is_same_intermediate_turn = (
                history
                and history[-1]["role"] == "program"
                and history[-1].get("id", "").startswith("itm_")
                and history[-1].get("sender_id") == sender_id
            )
            if is_same_intermediate_turn:
                history[-1].update({
                    "text": clean_text,
                    "tool_calls": tool_calls_data,
                    "inversion_active": winning_mode if is_host else "",
                    "mood": mood_details,
                    "sender_id": sender_id,
                    "sender_name": sender_name,
                })
                if not intermediate:
                    prefix = "img_" if clean_text and clean_text.strip().startswith("![") and clean_text.strip().endswith(")") else "prgm_"
                    history[-1]["id"] = f"{prefix}{uuid.uuid4().hex}"
                return history[-1]

            prefix = "itm_" if intermediate else "img_" if clean_text and clean_text.strip().startswith("![") and clean_text.strip().endswith(")") else "prgm_"
            bot_msg = {
                "id": f"{prefix}{uuid.uuid4().hex}",
                "role": "program",
                "text": clean_text,
                "tool_calls": tool_calls_data,
                "timestamp": time.time(),
                "inversion_active": winning_mode if is_host else "",
                "mood": mood_details,
                "sender_id": sender_id,
                "sender_name": sender_name,
            }
            return self.runner_obj._upsert_history_message(self.session_id, bot_msg)

    def append_tool_events(self, results: list, invocation_id: str):
        for t_name, _, t_output in results:
            self.runner_obj._upsert_history_message(self.session_id, {
                "id": f"tool_{uuid.uuid4().hex}",
                "role": "user",
                "text": f"[Tool Response from {t_name}]:\n{t_output}",
                "tool_calls": [],
                "timestamp": time.time(),
            })
