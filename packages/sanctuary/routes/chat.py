import asyncio
import colorsys
import json
import os
import re
import shutil
import threading
import time
import traceback
import uuid
from contextlib import nullcontext
from pathlib import Path

from flask import Blueprint, Response, jsonify, make_response, request, send_file, send_from_directory

import sanctuary.state as st
import sanctuary.variables.settings as vs
from sebile.runner import cancelled_sessions, voice_call_sessions
from sebile.runner import (
    get_active_program,
    get_active_session,
    get_active_user,
    set_active_program,
    set_active_session,
)
from shell.vault.social_vault import VaultLockedError

chat_bp = Blueprint("chat_bp", __name__)


@chat_bp.errorhandler(VaultLockedError)
def _handle_chat_vault_locked(exc):
    return jsonify({"error": str(exc), "locked": True, "vault": "keepassxc"}), 503


def _resolve_request_program(
    raw_program_id: str | None,
    session_id: str,
    *,
    activate: bool,
    persist_active: bool = False,
) -> str:
    """Resolve and optionally activate the target program for a session request."""
    if not raw_program_id:
        return get_active_program()

    prog = "".join(c for c in str(raw_program_id).strip() if c.isalnum() or c in "-_")
    prog_dir = os.path.join(vs.PROGRAMS_DIR, prog) if prog else ""
    if not prog or not os.path.isdir(prog_dir):
        raise LookupError(f"Program '{raw_program_id}' does not exist")

    is_group_id = isinstance(session_id, str) and session_id.startswith("group_")
    if activate and not is_group_id:
        with st.runner._lock:
            if session_id in st.runner.generating_sessions:
                busy_prog = st.runner.sessions_program.get(session_id)
                if busy_prog not in (None, prog):
                    raise RuntimeError(
                        f"Session '{session_id}' is busy generating for '{busy_prog}'"
                    )

        runner_prog = getattr(st.runner, "program_id", None)
        if runner_prog != prog or get_active_program() != prog:
            os.environ["ACTIVE_PROGRAM"] = prog
            st._cached_active_program = prog
            st.reload_program_state(prog)
            if persist_active:
                try:
                    set_active_program(prog)
                    target_sess = "default" if str(session_id).endswith("_voice") else session_id
                    if target_sess:
                        set_active_session(target_sess)
                except Exception as exc:
                    print(f"Error persisting active program '{prog}': {exc}")
                st.broadcast_status()

    return prog


def _sanitize_shared_post(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    author_name = str(raw.get("authorName") or "").strip()[:120]
    author_handle = str(raw.get("authorHandle") or "").strip()[:120]
    text = " ".join(str(raw.get("text") or "").split())[:600]
    media_alt = str(raw.get("mediaAlt") or "").strip()[:240]
    network = str(raw.get("network") or "fediverse").strip()[:32]

    def _safe_https(val: object) -> str:
        s = str(val or "").strip()
        return s[:500] if s.lower().startswith("https://") else ""

    author_avatar = _safe_https(raw.get("authorAvatar"))
    media_url = _safe_https(raw.get("mediaUrl"))
    url = _safe_https(raw.get("url"))
    if not author_name and not text and not media_url:
        return None
    out: dict = {
        "authorName": author_name or "Author",
        "authorHandle": author_handle,
        "authorAvatar": author_avatar,
        "text": text,
        "mediaUrl": media_url,
        "mediaAlt": media_alt,
        "url": url,
        "network": network,
    }
    raw_form = raw.get("oasisForm")
    if network == "oasis" and isinstance(raw_form, dict):
        editor_id = str(raw_form.get("editor_id") or "").strip()[:160]
        if editor_id:
            out["oasisForm"] = {
                "editor_id": editor_id,
                "form_id": raw_form.get("form_id"),
                "record_type": str(raw_form.get("record_type") or "").strip()[:64],
                "defining_plugin": str(raw_form.get("defining_plugin") or "").strip()[:80],
                "winning_plugin": str(raw_form.get("winning_plugin") or "").strip()[:80],
                "override_chain": [
                    str(p).strip()[:80]
                    for p in (raw_form.get("override_chain") or [])[:16]
                    if str(p or "").strip()
                ],
                "defining_file": str(raw_form.get("defining_file") or "").strip()[:260],
                "winning_file": str(raw_form.get("winning_file") or "").strip()[:260],
                "staging_file": str(raw_form.get("staging_file") or "").strip()[:260],
                "keywords": [
                    str(k).strip()[:120]
                    for k in (raw_form.get("keywords") or [])[:32]
                    if str(k or "").strip()
                ],
                "disabled": bool(raw_form.get("disabled", False)),
                "data_json": str(raw_form.get("data_json") or "")[:12000],
            }
    return out


def _format_shared_post_llm_text(sp: dict, user_note: str = "") -> str:
    clean_note = str(user_note or "").strip()
    if sp.get("network") == "oasis":
        ofm = sp.get("oasisForm") if isinstance(sp.get("oasisForm"), dict) else {}
        byline = f"[Shared Oasis Form: {sp.get('authorName') or 'Form'}"
        if sp.get("authorHandle"):
            byline += f" ({sp['authorHandle']})"
        byline += "]"
        parts = [byline]
        if sp.get("text"):
            parts.append(sp["text"])
        def_file = ofm.get("defining_file") or ""
        win_file = ofm.get("winning_file") or ""
        if def_file and def_file != win_file:
            parts.append(f"Defining YAML: {def_file}")
        if ofm.get("staging_file"):
            parts.append(f"Staging override YAML: {ofm['staging_file']}")
        if ofm.get("data_json"):
            parts.append(f"```json\n{ofm['data_json']}\n```")
        block = "\n".join(parts)
        return f"{block}\n\n{clean_note}" if clean_note else block

    if sp.get("network") == "web":
        byline = f"[Shared webpage from {sp.get('authorName') or 'Webpage'}"
        if sp.get("url"):
            byline += f" ({sp['url']})"
        byline += "]"
    else:
        byline = f"[Shared post by {sp.get('authorName') or 'Author'}"
        if sp.get("authorHandle"):
            byline += f" ({sp['authorHandle']})"
        byline += "]"
    parts = [byline]
    if sp.get("text"):
        parts.append(sp["text"])
    if sp.get("mediaUrl"):
        alt = sp.get("mediaAlt")
        parts.append(f"[Image: {alt}]" if alt else "[Image attached]")
    block = "\n".join(parts)
    return f"{block}\n\n{clean_note}" if clean_note else block


@chat_bp.route("/v1/chat/completions", methods=["POST"])
@chat_bp.route("/chat/completions", methods=["POST"])
def open_ai_chat_completions():
    from sanctuary.core.program_config import load_program
    from sebile import runner as sebile_runner
    from sebile.types import ProgramPayload
    from shell.paths import ROOT_DIR

    data = request.get_json(force=True) or {}
    messages = data.get("messages", [])

    user_prompt = str(messages[-1].get("content") or "") if messages else ""
    if not user_prompt.strip():
        return jsonify({"error": {"message": "messages[-1].content is required", "type": "invalid_request_error"}}), 400
    if len(messages) > 1:
        prior = "\n".join(
            f"{m.get('role', 'user')}: {str(m.get('content') or '')[:1200]}"
            for m in messages[:-1][-8:]
            if isinstance(m, dict) and str(m.get("content") or "").strip()
        )
        if prior:
            user_prompt = f"# CONVERSATION CONTEXT\n{prior}\n\n# REQUEST\n{user_prompt}"

    session_id = str(data.get("user") or "vscode_session").strip() or "vscode_session"
    program_id = str(data.get("program_id") or get_active_program() or "sebile").strip() or "sebile"

    try:
        payload = load_program(program_id)
    except Exception:
        payload = ProgramPayload(id=program_id, allowed_tools=["*"])

    requested_model = str(data.get("model") or "").strip()
    if requested_model and requested_model != "lm-sanctuary":
        payload = ProgramPayload(
            id=payload.id,
            name=payload.name,
            description=payload.description,
            persona_prompt=payload.persona_prompt,
            model_tier=requested_model,
            allowed_tools=payload.allowed_tools or ["*"],
            skills=payload.skills,
            max_iterations=payload.max_iterations,
            token_budget=payload.token_budget,
            requires_worktree=payload.requires_worktree,
        )

    raw_workdir = str(data.get("workdir") or "").strip()
    if raw_workdir and os.path.isdir(raw_workdir):
        workdir = Path(raw_workdir).resolve()
    else:
        try:
            from sanctuary.tools import tools as tools_mod

            ws_root, _, _ = tools_mod.resolve_coding_workspace("")
            workdir = Path(ws_root).resolve() if (ws_root and os.path.isdir(ws_root)) else Path(ROOT_DIR).resolve()
        except Exception:
            workdir = Path(ROOT_DIR).resolve()

    try:
        res = sebile_runner.run_program(payload, user_prompt, workdir, session_id=session_id)
    except VaultLockedError as vle:
        return jsonify({"error": {"message": str(vle), "type": "vault_locked"}}), 503
    except Exception as e:
        return jsonify({"error": {"message": str(e), "type": "server_error"}}), 500

    if res.status == "failed" and not res.summary:
        return jsonify({"error": {"message": res.error or "Program execution failed", "type": "server_error"}}), 500

    return jsonify({
        "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": requested_model or payload.model_tier or "lm-sanctuary",
        "choices": [{
            "index": 0,
            "message": {
                "role": "assistant",
                "content": res.summary,
            },
            "finish_reason": "stop",
        }],
        "usage": {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": res.tokens_used,
        },
    })


@chat_bp.route("/api/run_program", methods=["POST"])
@st.requires_auth
def run_program_route():
    """Execute a Sanctuary ProgramPayload via `sebile.runner.run_program`."""
    from sanctuary.core.program_config import load_program
    from sebile import runner as sebile_runner
    from sebile.types import ProgramPayload
    from shell.paths import ROOT_DIR

    body = request.get_json(silent=True) or {}
    task = str(body.get("task") or "").strip()
    if not task:
        return jsonify({"error": "task is required"}), 400

    if isinstance(body.get("program_payload"), dict):
        try:
            payload = ProgramPayload.from_dict(body["program_payload"])
        except (TypeError, ValueError) as exc:
            return jsonify({"error": str(exc)}), 400
    else:
        prog_id = str(body.get("program_id") or get_active_program() or "sebile").strip() or "sebile"
        try:
            payload = load_program(prog_id)
        except Exception as exc:
            return jsonify({"error": str(exc)}), 404

    raw_workdir = str(body.get("workdir") or "").strip()
    if raw_workdir:
        workdir = Path(raw_workdir).resolve()
        if not workdir.is_dir():
            return jsonify({"error": f"workdir does not exist: {workdir}"}), 400
    else:
        workdir = Path(ROOT_DIR).resolve()

    session_id = str(body.get("session_id") or "default").strip() or "default"
    read_only = bool(body.get("read_only", False))
    result = sebile_runner.run_program(
        payload,
        task,
        workdir,
        session_id=session_id,
        read_only=read_only,
    )
    return jsonify(result.to_dict())


@chat_bp.route('/api/proactive_action', methods=['POST'])
@st.requires_auth
def proactive_action():
    payload_json = request.get_json(silent=True) or {}
    session_id = payload_json.get('session_id', 'default')
    selected_model = payload_json.get('model')
    requested_program = payload_json.get('program_id')

    if session_id in cancelled_sessions:
        return jsonify({'error': 'Session cancelled'}), 400

    try:
        active_program = _resolve_request_program(requested_program, session_id, activate=True, persist_active=False)
    except LookupError as exc:
        return jsonify({'error': str(exc)}), 404
    except RuntimeError as exc:
        return jsonify({'error': str(exc)}), 409

    try:
        import os
        import json
        program_path = os.path.join(vs.PROGRAMS_DIR, active_program)
        
        name = "Program"
        description = ""
        personality = ""
        scenario = ""
        
        # Read active program card (chara_card_v3 `data` block, with legacy `operation` fallback)
        from sanctuary.core.program_config import _load_card_data
        card = _load_card_data(active_program)
        if not card:
            legacy_path = os.path.join(program_path, "character_profile.json")
            if os.path.exists(legacy_path):
                try:
                    with open(legacy_path, 'r', encoding='utf-8') as f:
                        card = json.load(f)
                except Exception as ex:
                    print(f"Error reading program config for proactive action: {ex}")
        op = card.get('operation', card)
        name = card.get('name', name)
        description = op.get('description', '')
        personality = op.get('personality', '')
        scenario = op.get('scenario', '')
                    
        # Get active user profile
        from sebile.runner import get_active_user
        active_user = get_active_user()
        user_display_name = active_user.replace("_", " ").title()

        # Load session history
        chat_history = st.run_async(st.runner.get_history(session_id))
        
        # Calculate time elapsed since the last user message
        last_user_timestamp = None
        for msg in reversed(chat_history):
            if msg.get('role') == 'user':
                last_user_timestamp = msg.get('timestamp')
                break

        import time
        now = time.time()
        elapsed_seconds = 180
        if last_user_timestamp:
            try:
                elapsed_seconds = max(0, now - float(last_user_timestamp))
            except Exception:
                elapsed_seconds = 180

        # Human-readable time formatting
        if elapsed_seconds < 3600:
            minutes = max(1, int(elapsed_seconds // 60))
            time_str = f"{minutes} minute{'s' if minutes != 1 else ''}"
        elif elapsed_seconds < 86400:
            hours = int(elapsed_seconds // 3600)
            time_str = f"{hours} hour{'s' if hours != 1 else ''}"
        else:
            days = int(elapsed_seconds // 86400)
            rem_hours = int((elapsed_seconds % 86400) // 3600)
            if rem_hours > 0:
                time_str = f"{days} day{'s' if days != 1 else ''} and {rem_hours} hour{'s' if rem_hours != 1 else ''}"
            else:
                time_str = f"{days} day{'s' if days != 1 else ''}"
        
        # Generate history context string
        history_context = ""
        for msg in chat_history[-10:]:
            role = msg.get('role', 'unknown')
            text = msg.get('text') or msg.get('content') or ""
            if role in ('user', 'program'):
                speaker = user_display_name if role == 'user' else name
                history_context += f"{speaker}: {text}\n"
                
        # Define LLM prompt
        prompt = f"""You are the program {name} from the sanctuary app.
Character Background:
Description: {description}
Personality: {personality}
Scenario: {scenario}

Recent Conversation History:
{history_context}

It has been {time_str} since the user ({user_display_name}) last sent a message.
Based on the conversation context above and the fact that {time_str} have passed, generate your private inner thought or monologue representing your feelings about the silence, the user's absence, what you are doing/thinking right now, or the last topic (1-2 sentences). Format this strictly in character.

You must return a valid JSON object matching the following schema:
{{
  "type": "thought",
  "content": "the actual thought text"
}}
"""

        # Call the LLM
        raw_response = None
        
        import requests
        from sanctuary.variables.settings import get_local_server_headers
        
        target_model = selected_model if (selected_model and selected_model != 'local-llm') else os.getenv("LOCAL_MODEL_NAME")
        payload = {
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.7,
            "max_tokens": 320
        }
        if target_model:
            payload["model"] = target_model
            
        from sanctuary.core.banned_words import get_logit_bias_dict
        logit_bias = get_logit_bias_dict(vs.LOCAL_SERVER_URL)
        if logit_bias:
            payload["logit_bias"] = logit_bias

        try:
            from sanctuary.adapters.vram_orchestrator import start_llm
            start_llm(target_model)
            headers = get_local_server_headers()
            r = requests.post(vs.LOCAL_SERVER_URL, json=payload, headers=headers, timeout=30.0)
            if r.status_code == 200:
                raw_response = r.json()['choices'][0]['message']['content'].strip()
        except Exception as e:
            print(f"[PROACTIVE] Local LLM query failed: {e}")

        if not raw_response:
            return jsonify({'error': 'Failed to generate proactive response'}), 500

        # Parse output (proactive actions are always returned as thoughts)
        content = ""
        
        try:
            # Clean JSON markdown formatting if present
            cleaned = raw_response.strip()
            if cleaned.startswith("```json"):
                cleaned = cleaned[7:]
            elif cleaned.startswith("```"):
                cleaned = cleaned[3:]
            if cleaned.endswith("```"):
                cleaned = cleaned[:-3]
            cleaned = cleaned.strip()
            
            content = json.loads(cleaned).get("content", "").strip()
        except Exception as e:
            print(f"[PROACTIVE] JSON parsing failed: {e}. Raw: {raw_response}")
            content = raw_response
            
        if content:
            st._program_idle_thoughts[active_program] = {'text': content, 'timestamp': time.time()}
        return jsonify({
            'status': 'success',
            'type': 'thought',
            'content': content
        })
            
    except Exception as e:
        print(f"Error in proactive_action route: {e}")
        return jsonify({'error': str(e)}), 500


@chat_bp.route('/history', methods=['GET'])
@st.requires_auth
def history():
    session_id = request.args.get('session_id', 'default')
    requested_program = request.args.get('program_id')
    try:
        target_program = _resolve_request_program(requested_program, session_id, activate=False)
    except LookupError as exc:
        return jsonify({'error': str(exc)}), 404

    try:
        async def fetch_history_data():
            if hasattr(st.runner, "get_history_snapshot"):
                return await st.runner.get_history_snapshot(session_id, program_id=target_program)
            st.runner._ensure_first_message(session_id)
            hist = await st.runner.get_history(session_id)
            inv = await st.runner._get_inversion_mode(session_id, history=hist)
            inv_state = st.runner.get_inversion_state(session_id)
            raw_by = {
                raw_m["id"]: raw_m
                for raw_m in getattr(st.runner, "sessions_history", {}).get(session_id, [])
                if isinstance(raw_m, dict) and raw_m.get("id")
            }
            raw_gm = getattr(st.runner, "sessions_group_meta", {}).get(session_id)
            return hist, inv, inv_state, raw_by, raw_gm, (session_id in st.runner.generating_sessions)

        chat_history, inversion_mode, inv_state, raw_by_id, raw_group_meta, is_generating = st.run_async(
            fetch_history_data()
        )

        for item in chat_history:
            raw_m = raw_by_id.get(item.get("id"))
            if isinstance(raw_m, dict) and isinstance(raw_m.get("shared_post"), dict):
                item["shared_post"] = raw_m["shared_post"]
                item["user_note"] = str(raw_m.get("user_note") or "")

        state_info = st.extract_mood(chat_history)

        active_program = target_program
        server_active_program = get_active_program()
        if raw_group_meta and raw_group_meta.get("is_group"):
            host_id = raw_group_meta.get("host_id")
            if host_id:
                active_program = host_id
                if host_id != server_active_program:
                    os.environ["ACTIVE_PROGRAM"] = host_id
                    st._cached_active_program = host_id
                    try:
                        set_active_program(host_id)
                    except Exception as e:
                        print(f"Error saving active program: {e}")
                    server_active_program = host_id

        if session_id and not session_id.endswith('_voice') and active_program == server_active_program:
            try:
                prev_sess = get_active_session()
                if prev_sess != session_id:
                    set_active_session(session_id)
                    st.broadcast_status()
            except Exception as e:
                print(f"Error saving active session: {e}")

        from sanctuary.core.program_config import get_program_name, get_program_greeting
        program_name = get_program_name(active_program)
        welcome_message = get_program_greeting(active_program)
        theme = st.load_theme(active_program)
        group_meta = st.enrich_group_meta(raw_group_meta)

        return jsonify({
            'history': chat_history,
            'state': state_info,
            'inversion_active': inversion_mode,
            'inversion_state': inv_state,
            'character_name': program_name,
            'active_program': active_program,
            'theme': theme,
            'welcome_message': welcome_message,
            'group_meta': group_meta,
            'generating': is_generating
        })
    except VaultLockedError as vle:
        return jsonify({'error': str(vle), 'locked': True, 'vault': 'keepassxc'}), 503
    except Exception as e:
        print(f"Error getting history: {e}")
        return jsonify({'error': str(e)}), 500


@chat_bp.route('/api/generation_status', methods=['GET'])
@st.requires_auth
def generation_status():
    session_id = request.args.get('session_id', 'default')
    return jsonify({'generating': session_id in st.runner.generating_sessions})


@chat_bp.route('/chat', methods=['POST'])
@st.requires_auth
def chat():
    payload_json = request.get_json(silent=True) or {}
    user_message = payload_json.get('message')
    image_data = payload_json.get('image_data')
    image_mime = payload_json.get('image_mime')
    media_path = payload_json.get('media_path')
    session_id = payload_json.get('session_id', 'default')
    requested_program = payload_json.get('program_id')
    selected_model = payload_json.get('model')
    delivery = str(payload_json.get('delivery') or 'followup').strip().lower()
    is_voice_call = payload_json.get('is_voice_call', False)
    shared_post = _sanitize_shared_post(payload_json.get('shared_post'))
    user_note = str(payload_json.get('user_note') or '') if shared_post else ''
    if shared_post and not str(user_message or '').strip():
        user_message = _format_shared_post_llm_text(shared_post, user_note)

    try:
        _resolve_request_program(
            requested_program,
            session_id,
            activate=True,
            persist_active=not bool(is_voice_call),
        )
    except LookupError as exc:
        return jsonify({'error': str(exc)}), 404
    except RuntimeError as exc:
        return jsonify({'error': str(exc)}), 409

    if delivery == 'steer':
        from sebile import runner as sebile_runner

        if not sebile_runner.steer_active_run(session_id, str(user_message or '')):
            return jsonify({
                'error': 'No active Sebile runner accepts steering input.',
                'accepted': False,
            }), 409
        user_msg_id = str(payload_json.get('msg_id') or f'usr_{uuid.uuid4().hex}')
        st.runner._upsert_history_message(session_id, {
            'id': user_msg_id,
            'role': 'user',
            'text': str(user_message or ''),
            'timestamp': time.time(),
        })
        st.runner._save_session_to_disk(session_id)
        return jsonify({
            'status': 'steering',
            'accepted': True,
            'user_msg_id': user_msg_id,
        }), 202

    st.prepare_generation_request(
        session_id,
        is_voice_call=is_voice_call
    )
    start_time = time.time()

    try:
        msg_id = request.json.get('msg_id')
        speaker_id = request.json.get('speaker_id')
        response_text, tool_calls, user_msg_id, program_msg_id = st.run_async(
            st.runner.run_async(
                session_id=session_id,
                new_message_text=user_message,
                image_data=image_data,
                image_mime=image_mime,
                model=selected_model,
                media_path=media_path,
                msg_id=msg_id,
                speaker_id=speaker_id,
                shared_post=shared_post,
                user_note=user_note,
            )
        )
        if shared_post and user_msg_id:
            with st.runner._lock:
                for m in st.runner.sessions_history.get(session_id, []):
                    if isinstance(m, dict) and m.get('id') == user_msg_id:
                        m['shared_post'] = shared_post
                        m['user_note'] = user_note
                        break
                st.runner._save_session_to_disk(session_id)
        return st.build_generation_response(
            response_text, tool_calls, session_id, user_msg_id,
            program_msg_id, start_time
        )
    except asyncio.CancelledError:
        print(f"[CANCEL] Chat generation cancelled for session {session_id}")
        return jsonify({
            'cancelled': True,
            'tool_calls': [],
            'state': None,
            'inversion_active': '',
            'timestamp': time.time(),
            'duration': round(time.time() - start_time, 1)
        })
    except VaultLockedError as vle:
        return jsonify({'error': str(vle), 'locked': True, 'vault': 'keepassxc'}), 503
    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f"Error occurred in chat: {e}")
        return jsonify({'error': str(e)}), 500
    finally:
        st.finish_generation_request(session_id)
        from sebile.runner import cancelled_sessions, voice_call_sessions
        cancelled_sessions.discard(session_id)
        voice_call_sessions.discard(session_id)


@chat_bp.route('/edit', methods=['POST'])
@st.requires_auth
def edit():
    payload_json = request.get_json(silent=True) or {}
    session_id = payload_json.get('session_id', 'default')
    requested_program = payload_json.get('program_id')
    msg_id = payload_json.get('msg_id')
    new_text = payload_json.get('new_text') # None means reroll (use original text)
    selected_model = payload_json.get('model')
    force_offload = payload_json.get('force_offload', False)

    try:
        _resolve_request_program(requested_program, session_id, activate=True, persist_active=True)
    except LookupError as exc:
        return jsonify({'error': str(exc)}), 404
    except RuntimeError as exc:
        return jsonify({'error': str(exc)}), 409

    st.prepare_generation_request(session_id)
    start_time = time.time()

    existing_sp = None
    next_note = None
    with st.runner._lock:
        st.runner._ensure_session_loaded(session_id)
        for m in st.runner.sessions_history.get(session_id, []):
            if isinstance(m, dict) and m.get('id') == msg_id and isinstance(m.get('shared_post'), dict):
                existing_sp = dict(m['shared_post'])
                next_note = str(m.get('user_note') or '') if new_text is None else str(new_text)
                break
    effective_new_text = (
        None
        if new_text is None
        else (_format_shared_post_llm_text(existing_sp, next_note) if existing_sp else new_text)
    )

    try:
        speaker_id = request.json.get('speaker_id')
        response_text, tool_calls, user_msg_id, program_msg_id = st.run_async(
            st.runner.edit_turn(
                session_id=session_id,
                msg_id=msg_id,
                new_text=effective_new_text,
                model=selected_model,
                force_offload=force_offload,
                speaker_id=speaker_id
            )
        )
        if existing_sp and user_msg_id:
            with st.runner._lock:
                for m in st.runner.sessions_history.get(session_id, []):
                    if isinstance(m, dict) and m.get('id') == user_msg_id:
                        m['shared_post'] = existing_sp
                        m['user_note'] = next_note
                        break
                st.runner._save_session_to_disk(session_id)
        return st.build_generation_response(
            response_text, tool_calls, session_id, user_msg_id,
            program_msg_id, start_time
        )
    except asyncio.CancelledError:
        print(f"[CANCEL] Edit generation cancelled for session {session_id}")
        return jsonify({
            'cancelled': True,
            'tool_calls': [],
            'state': None,
            'inversion_active': '',
            'timestamp': time.time(),
            'duration': round(time.time() - start_time, 1)
        })
    except VaultLockedError as vle:
        return jsonify({'error': str(vle), 'locked': True, 'vault': 'keepassxc'}), 503
    except Exception as e:
        print(f"Error occurred during edit: {e}")
        return jsonify({'error': str(e)}), 500
    finally:
        st.finish_generation_request(session_id)
        from sebile.runner import cancelled_sessions
        cancelled_sessions.discard(session_id)


def generate_impersonated_message(session_id, user_profile, model):
    # Retrieve history
    chat_history = st.run_async(st.runner.get_history(session_id))
    
    temperature = st.load_temperature()
            
    # Format only the most recent history turns to keep token count low and prevent context overflow
    recent_history = chat_history[-6:] if len(chat_history) > 6 else chat_history
    history_text = ""
    for msg in recent_history:
        role = "User" if msg.get('role') == 'user' else "Program"
        history_text += f"{role}: {msg.get('text', '')}\n"
        
    system_instruction = (
        "You are an assistant that auto-generates the User's next reply. "
        "You MUST write in the first-person, impersonating the user. "
        "Match the user's tone and context. Be short and concise."
    )
    
    from sanctuary.core.program_config import replace_placeholders
    prompt = (
        f"User Profile Context:\n{replace_placeholders(user_profile)}\n\n"
        f"Recent Chat History:\n{replace_placeholders(history_text)}\n"
        f"Generate the User's next message to the Program:"
    )
    
    # Delegate entirely to the runner's provider-agnostic generator
    try:
        return st.run_async(st.runner.generate_impersonation(prompt, system_instruction, model, temperature))
    except Exception as e:
        print(f"Error generating impersonated message via runner: {e}")
        raise


@chat_bp.route('/api/generate_user_message', methods=['POST'])
@st.requires_auth
def generate_user_message():
    payload_json = request.get_json(silent=True) or {}
    session_id = payload_json.get('session_id', 'default')
    requested_program = payload_json.get('program_id')
    model = payload_json.get('model')
    user_profile = payload_json.get('user_profile', '').strip()

    try:
        _resolve_request_program(requested_program, session_id, activate=True, persist_active=False)
    except LookupError as exc:
        return jsonify({'error': str(exc)}), 404
    except RuntimeError as exc:
        return jsonify({'error': str(exc)}), 409
    
    if not user_profile:
        # Load active user profile file
        try:
            from sanctuary.variables.settings import USER_PROFILES_DIR
            from sebile.runner import get_active_user
            active_user = get_active_user()
            profile_path = os.path.join(USER_PROFILES_DIR, f"{active_user}.md")
            if os.path.exists(profile_path):
                with open(profile_path, "r", encoding="utf-8") as f:
                    user_profile = f.read().strip()
        except Exception as e:
            print(f"Error loading user profile: {e}")
            
    if not user_profile:
        user_profile = "A software developer and code builder."
        
    try:
        generated_msg = generate_impersonated_message(session_id, user_profile, model)
        if not generated_msg:
            return jsonify({'error': 'Local LLM returned an empty response. Please check server logs.'}), 500
        return jsonify({'status': 'success', 'message': generated_msg})
    except Exception as e:
        print(f"Error generating impersonated user message: {e}")
        return jsonify({'error': str(e)}), 500


@chat_bp.route('/update_message', methods=['POST'])
@st.requires_auth
def update_message():
    payload_json = request.get_json(silent=True) or {}
    session_id = payload_json.get('session_id', 'default')
    requested_program = payload_json.get('program_id')
    msg_id = payload_json.get('msg_id')
    new_text = payload_json.get('new_text')
    
    if not msg_id or new_text is None:
        return jsonify({'error': 'msg_id and new_text are required'}), 400

    try:
        _resolve_request_program(requested_program, session_id, activate=True, persist_active=False)
    except LookupError as exc:
        return jsonify({'error': str(exc)}), 404
    except RuntimeError as exc:
        return jsonify({'error': str(exc)}), 409

    try:
        existing_sp = None
        with st.runner._lock:
            st.runner._ensure_session_loaded(session_id)
            for m in st.runner.sessions_history.get(session_id, []):
                if isinstance(m, dict) and m.get('id') == msg_id and isinstance(m.get('shared_post'), dict):
                    existing_sp = dict(m['shared_post'])
                    break
        effective_text = (
            _format_shared_post_llm_text(existing_sp, str(new_text))
            if existing_sp
            else new_text
        )
        success = st.run_async(st.runner.update_message_text(session_id, msg_id, effective_text))
        if success:
            if existing_sp:
                with st.runner._lock:
                    for m in st.runner.sessions_history.get(session_id, []):
                        if isinstance(m, dict) and m.get('id') == msg_id:
                            m['user_note'] = str(new_text)
                            break
                    st.runner._save_session_to_disk(session_id)
            return jsonify({'status': 'success'})
        else:
            return jsonify({'error': 'Message not found'}), 404
    except Exception as e:
        import traceback
        print(f"Error updating message text: {e}")
        traceback.print_exc()  # This will print the exact line causing the 500 error in your terminal
        return jsonify({'error': str(e)}), 500


@chat_bp.route('/delete', methods=['POST'])
@st.requires_auth
def delete_message():
    payload_json = request.get_json(silent=True) or {}
    session_id = payload_json.get('session_id', 'default')
    requested_program = payload_json.get('program_id')
    msg_id = payload_json.get('msg_id')

    if not msg_id:
        return jsonify({'error': 'msg_id is required'}), 400

    try:
        _resolve_request_program(requested_program, session_id, activate=True, persist_active=False)
    except LookupError as exc:
        return jsonify({'error': str(exc)}), 404
    except RuntimeError as exc:
        return jsonify({'error': str(exc)}), 409

    try:
        st.cancel_message_image_work(session_id, msg_id)
        success = st.run_async(st.runner.delete_message_at(session_id, msg_id))
        if success:
            rolled_back = (
                st.runner.pop_last_delete_rollback(session_id)
                if hasattr(st.runner, "pop_last_delete_rollback")
                else None
            )
            return jsonify({'status': 'success', 'rolled_back': rolled_back})
        else:
            return jsonify({'error': 'Message not found'}), 404
    except VaultLockedError as vle:
        return jsonify({'error': str(vle), 'locked': True, 'vault': 'keepassxc'}), 503
    except Exception as e:
        print(f"Error deleting message {msg_id}: {e}")
        return jsonify({'error': str(e)}), 500


@chat_bp.route('/continue', methods=['POST'])
@st.requires_auth
def continue_generation():
    payload_json = request.get_json(silent=True) or {}
    session_id = payload_json.get('session_id', 'default')
    requested_program = payload_json.get('program_id')
    model = payload_json.get('model')

    try:
        _resolve_request_program(requested_program, session_id, activate=True, persist_active=True)
    except LookupError as exc:
        return jsonify({'error': str(exc)}), 404
    except RuntimeError as exc:
        return jsonify({'error': str(exc)}), 409

    st.prepare_generation_request(session_id)
    start_time = time.time()
    
    try:
        history = st.run_async(st.runner.get_history(session_id))
        if not history:
            return jsonify({'error': 'No history to continue'}), 400
            
        last_msg = history[-1]
        last_role = 'user' if last_msg.get('role') == 'user' else 'program'
        
        group_meta = getattr(st.runner, "sessions_group_meta", {}).get(session_id)
        is_group = bool(group_meta and group_meta.get("is_group"))

        if is_group:
            host_id = group_meta.get("host_id")
            guest_ids = group_meta.get("guest_ids", [])
            all_ids = [host_id] + [g for g in guest_ids if g != host_id]

            target_speaker = request.json.get('speaker_id')
            if target_speaker and target_speaker in all_ids:
                next_speaker = target_speaker
            else:
                last_speaker = None
                for m in reversed(history):
                    if m.get("role") == "program" and m.get("sender_id"):
                        last_speaker = m.get("sender_id")
                        break

                if last_speaker in all_ids:
                    curr_idx = all_ids.index(last_speaker)
                    next_speaker = all_ids[(curr_idx + 1) % len(all_ids)]
                else:
                    next_speaker = all_ids[1] if len(all_ids) > 1 else all_ids[0]

            response_text, tool_calls, _, program_msg_id = st.run_async(
                st.runner.continue_as_speaker(session_id, next_speaker, model)
            )

            return st.build_generation_response(
                response_text, tool_calls, session_id, None, program_msg_id, start_time
            )

        if last_role == 'program':
            last_program_text = last_msg.get('text', '')
            
            # Send a prompt to continue
            continue_prompt = (
                "[System: Continue your last message. Do NOT repeat or summarize your last message. "
                "Start writing immediately from the exact point where you left off, connecting seamlessly to the end.]"
            )
            import uuid
            temp_user_msg_id = f"sys_{uuid.uuid4().hex}"
            program_msg_id = None
            with st.runner._lock:
                existing_ids = {
                    m.get('id')
                    for m in st.runner.sessions_history.get(session_id, [])
                    if isinstance(m, dict) and m.get('id')
                }
            try:
                response_text, tool_calls, user_msg_id, program_msg_id = st.run_async(st.runner.run_async(
                    session_id=session_id,
                    new_message_text=continue_prompt,
                    model=model,
                    msg_id=temp_user_msg_id
                ))
            finally:
                st.run_async(st.runner.delete_message_at(session_id, temp_user_msg_id))
                if program_msg_id and program_msg_id not in existing_ids:
                    st.run_async(st.runner.delete_message_at(session_id, program_msg_id))
            duration = round(time.time() - start_time, 1)
            
            # Merge continuation text dynamically
            if tool_calls and last_program_text.rstrip().endswith(("—", "--", ":", ",", ";", "...", "…")):
                merged_text = response_text
            elif last_program_text.endswith('\n') or response_text.startswith('\n'):
                merged_text = last_program_text + response_text
            else:
                last_char = last_program_text.rstrip()[-1:] if last_program_text.strip() else ""
                if last_char in ['.', '!', '?', '"', '*']:
                    merged_text = last_program_text + "\n\n" + response_text
                else:
                    prefix = "" if (not response_text or response_text.startswith(' ')) else " "
                    merged_text = last_program_text + prefix + response_text
            
            # Update the original program message
            last_program_msg_id = last_msg.get('id')
            if last_program_msg_id:
                st.run_async(
                    st.runner.update_message_text(
                        session_id,
                        last_program_msg_id,
                        merged_text,
                        append_tool_calls=tool_calls,
                    )
                )
            
            return jsonify({
                'status': 'success',
                'response': merged_text,
                'tool_calls': tool_calls,
                'duration': duration,
                'user_msg_id': None,
                'program_msg_id': last_program_msg_id
            })
        else:
            user_text = last_msg.get('text', '')
            user_image = last_msg.get('image_url')
            
            last_msg_id = last_msg.get('id')
            if last_msg_id:
                # Keep the image on disk: the message is re-submitted below with the same media.
                st.run_async(st.runner.delete_message_at(session_id, last_msg_id, delete_media=False))
            
            response_text, tool_calls, user_msg_id, program_msg_id = st.run_async(st.runner.run_async(
                session_id=session_id,
                new_message_text=user_text,
                media_path=user_image if (user_image and not user_image.startswith('data:')) else None,
                model=model,
                msg_id=last_msg_id
            ))
            duration = round(time.time() - start_time, 1)
            
            return jsonify({
                'status': 'success',
                'response': response_text,
                'tool_calls': tool_calls,
                'duration': duration,
                'user_msg_id': user_msg_id,
                'program_msg_id': program_msg_id
            })
            
    except asyncio.CancelledError:
        print(f"[CANCEL] Continuation cancelled for session {session_id}")
        return jsonify({
            'cancelled': True,
            'tool_calls': [],
            'duration': round(time.time() - start_time, 1)
        })
    except VaultLockedError as vle:
        return jsonify({'error': str(vle), 'locked': True, 'vault': 'keepassxc'}), 503
    except Exception as e:
        print(f"Error in continue_generation: {e}")
        return jsonify({'error': str(e)}), 500
    finally:
        st.finish_generation_request(session_id)
        from sebile.runner import cancelled_sessions
        cancelled_sessions.discard(session_id)


@chat_bp.route('/reset', methods=['POST'])
@st.requires_auth
def reset():
    payload_json = request.get_json(silent=True) or {}
    session_id = payload_json.get('session_id', 'default')
    requested_program = payload_json.get('program_id')
    try:
        _resolve_request_program(requested_program, session_id, activate=True, persist_active=False)
    except LookupError as exc:
        return jsonify({'error': str(exc)}), 404
    except RuntimeError as exc:
        return jsonify({'error': str(exc)}), 409
    try:
        st.cancel_session_image_work(session_id)
        st.run_async(st.runner.reset_session(session_id))
        return jsonify({'status': 'success'})
    except Exception as e:
        print(f"Error resetting session {session_id}: {e}")
        return jsonify({'error': str(e)}), 500


@chat_bp.route('/pending_tool_call', methods=['GET'])
@chat_bp.route('/api/session_tool_calls', methods=['GET'])
@st.requires_auth
def get_pending_tool_call():
    import sanctuary.tools.tools as tools

    session_id = request.args.get('session_id', 'default')
    pending = None
    for call_id, info in list(tools.pending_tool_calls.items()):
        if info['status'] == 'pending':
            info_sid = info.get('session_id')
            if info_sid and info_sid != session_id:
                continue
            pending = {
                'call_id': call_id,
                'kind': info.get('kind', 'approval'),
                'tool_name': info['tool_name'],
                'details': info['details'],
                'options': info.get('options', []),
            }
            break
    active_list = list(tools.active_running_tools.keys())
    with tools.session_tool_calls_lock:
        session_calls = list(tools.session_tool_calls.get(session_id, []))
        harness_state = dict(tools.session_harness_states.get(session_id) or {
            'state': 'idle',
            'detail': '',
            'updated_at': 0,
        })

    browser_cmd = None
    with tools.pending_browser_commands_lock:
        for cmd_id, cinfo in list(tools.pending_browser_commands.items()):
            if cinfo.get('status') == 'pending':
                csid = cinfo.get('session_id')
                if csid and csid != session_id:
                    continue
                browser_cmd = {
                    'cmd_id': cmd_id,
                    'action': cinfo.get('action'),
                    'args': cinfo.get('args') or {},
                }
                break

    return jsonify({
        'call_id': pending['call_id'] if pending else None,
        'kind': pending['kind'] if pending else None,
        'tool_name': pending['tool_name'] if pending else None,
        'details': pending['details'] if pending else None,
        'options': pending['options'] if pending else [],
        'browser_command': browser_cmd,
        'active_tools': active_list,
        'tool_calls': session_calls,
        'harness_state': harness_state,
    })


@chat_bp.route('/api/browser/command_result', methods=['POST'])
@st.requires_auth
def browser_command_result():
    import sanctuary.tools.tools as tools

    body = request.get_json(silent=True) or {}
    cmd_id = str(body.get('cmd_id') or '').strip()
    result = body.get('result')
    with tools.pending_browser_commands_lock:
        entry = tools.pending_browser_commands.get(cmd_id)
        if not entry:
            return jsonify({'error': 'Browser command not found'}), 404
        entry['result'] = result if isinstance(result, dict) else {'ok': False, 'message': str(result)}
        entry['status'] = 'done'
        ev = entry.get('event')
        if ev:
            ev.set()
    return jsonify({'status': 'success'})


@chat_bp.route('/api/cancel_chat', methods=['POST'])
@st.requires_auth
def cancel_chat():
    payload = request.get_json(silent=True) or {}
    session_id = payload.get('session_id', 'default')
    print(f"[CANCEL] Session cancellation requested: {session_id}", flush=True)
    try:
        st.cancel_session_work(session_id)
    except Exception as exc:
        print(f"[CANCEL] Failed to stop session work: {exc}", flush=True)
        return jsonify({'error': f'Failed to stop session work: {exc}'}), 500
    if st.runner is not None and hasattr(st.runner, 'wait_session_idle'):
        try:
            st.run_async(st.runner.wait_session_idle(session_id, timeout=0.6))
        except Exception as exc:
            print(f"[CANCEL] Wait for session idle failed for {session_id}: {exc}", flush=True)
    rolled_back = None
    try:
        from sebile import runner as sebile_runner

        rolled_back = sebile_runner.rollback_cancelled_session(session_id)
    except Exception as exc:
        print(f"[CANCEL] Rollback check failed for {session_id}: {exc}", flush=True)
    try:
        import sanctuary.tools.tools as tools_mod

        with tools_mod.session_tool_calls_lock:
            tools_mod.session_turn_active[session_id] = False
            tools_mod.session_tool_calls.pop(session_id, None)
            tools_mod.session_harness_states[session_id] = {
                'state': 'idle',
                'detail': '',
                'phase': '',
                'updated_at': time.time(),
            }
    except Exception:
        pass
    if st.runner is not None and hasattr(st.runner, 'clear_generating'):
        st.runner.clear_generating(session_id)
    elif hasattr(st.runner, 'generating_sessions'):
        st.runner.generating_sessions.discard(session_id)
    return jsonify({'status': 'success', 'rolled_back': rolled_back})


@chat_bp.route('/approve_tool', methods=['POST'])
@st.requires_auth
def approve_tool():
    import sanctuary.tools.tools as tools
    body = request.get_json(silent=True) or {}
    call_id = body.get('call_id')
    status = body.get('status')

    if call_id in tools.pending_tool_calls:
        entry = tools.pending_tool_calls[call_id]
        entry['status'] = status
        if body.get('option_index') is not None:
            try:
                entry['option_index'] = int(body['option_index'])
            except (TypeError, ValueError):
                entry['option_index'] = None
        if 'answer_text' in body:
            entry['answer_text'] = str(body.get('answer_text') or '').strip()
        event = entry.get('event')
        if event:
            event.set()
        return jsonify({'status': 'success'})
    return jsonify({'error': 'Tool call not found'}), 404

