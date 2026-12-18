"""Sanctuary AI Assistant backend module manifest for Shell Kernel discovery."""

from __future__ import annotations

import os
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from flask import request

from shell.modules import BackendModuleManifest


def _blueprints():
    from sanctuary.routes.chat import chat_bp
    from sanctuary.routes.health import health_bp
    from sanctuary.routes.knowledge import knowledge_bp
    from sanctuary.routes.media import media_bp
    from sanctuary.routes.programs import programs_bp
    from sanctuary.routes.system import system_bp
    from sanctuary.routes.voice import voice_bp

    return (health_bp, chat_bp, media_bp, voice_bp, knowledge_bp, programs_bp, system_bp)


def _archive_adapters():
    from sanctuary.archive_adapter import SanctuaryAdapter

    return (("sanctuary", SanctuaryAdapter()),)


def _get_sanctuary_adapter_cls():
    from sanctuary.archive_adapter import SanctuaryAdapter

    return SanctuaryAdapter


def _sync_program_card(prog_id: str) -> None:
    from sanctuary.archive_adapter import sync_program_card_to_archive

    sync_program_card_to_archive(prog_id)


def _rename_program_archive(old_id: str, new_id: str, new_name: str | None = None) -> None:
    from sanctuary.archive_adapter import rename_program_archive_data

    rename_program_archive_data(old_id, new_id, new_name)


def _get_embedding_model():
    from sanctuary.skills.vectorized_databank.databank import get_embedding_model

    return get_embedding_model()


def _stale_encrypted_files() -> list[str]:
    import sanctuary.variables.settings as vs
    from sanctuary.utils.session_data import find_undecryptable_files

    return find_undecryptable_files(vs.PROGRAMS_DIR)


def _clear_runner_session_cache() -> None:
    import sanctuary.state as st

    if getattr(st, "runner", None) is not None and hasattr(st.runner, "clear_cached_sessions"):
        st.runner.clear_cached_sessions()


def _flush_runner_sessions() -> None:
    import sanctuary.state as st

    if getattr(st, "runner", None) is not None and hasattr(st.runner, "flush_loaded_sessions"):
        st.runner.flush_loaded_sessions()


def _migrate_encrypted_program_files() -> None:
    import sanctuary.variables.settings as vs
    from sanctuary.utils.session_data import migrate_session_files

    migrate_session_files(vs.PROGRAMS_DIR)


def _recover_donor_encrypted_files(
    bridge,
    password: str,
    previous_password: str = "",
    extra_paths: list[Path] | None = None,
) -> int:
    import sanctuary.variables.settings as vs
    from sanctuary.utils.session_data import find_undecryptable_files, reencrypt_with_donor_keys

    if not find_undecryptable_files(vs.PROGRAMS_DIR):
        return 0
    active_resolved = bridge.vault_path().expanduser().resolve()
    candidates: list[Path] = []
    for cand in [bridge.data_dir / "sanctuary.kdbx", *(extra_paths or [])]:
        if not cand:
            continue
        try:
            resolved = Path(cand).expanduser().resolve()
        except OSError:
            continue
        if resolved != active_resolved and resolved.is_file() and resolved not in candidates:
            candidates.append(resolved)

    pw_candidates = [pw for pw in (previous_password, password) if pw]
    donor_keys: list[bytes] = []
    seen_keys: set[bytes] = set()
    for donor in candidates:
        for pw in pw_candidates:
            try:
                secret = bridge.extract_master_key_from_file(donor, pw)
            except Exception:
                continue
            if secret:
                kb = secret.encode("ascii")
                if kb not in seen_keys:
                    seen_keys.add(kb)
                    donor_keys.append(kb)
                break
    if donor_keys:
        return reencrypt_with_donor_keys(vs.PROGRAMS_DIR, donor_keys)
    return 0


def _sync_system_api_keys(*, migrate: bool = False, clear: bool = False) -> None:
    from sanctuary.routes import system as system_routes

    if clear:
        system_routes.clear_vault_api_keys_from_env()
        return
    if migrate:
        system_routes.migrate_plaintext_api_keys_to_vault()
    system_routes.sync_vault_api_keys_to_env()


def _mark_greenpt_key(present: bool, secret: str) -> None:
    from sanctuary.routes import system as system_routes

    system_routes.mark_greenpt_key_in_vault(bool(present), str(secret or ""))


def _default_local_server_url() -> str:
    from sanctuary.variables.settings import LOCAL_SERVER_URL

    return str(LOCAL_SERVER_URL or "").strip()


def _loaded_model_name() -> str:
    from sanctuary.runners import local_server

    return (local_server.get_loaded_model_name() or "").strip()


def _start_llm(model_name: str | None = None) -> bool:
    from sanctuary.adapters.vram_orchestrator import start_llm

    return bool(start_llm(model_name))


def _llm_translate(*args, **kwargs):
    from sanctuary.utils.llm_translate import translate_with_local_llm

    return translate_with_local_llm(*args, **kwargs)


def _llm_semantic_score(*args, **kwargs):
    from sanctuary.utils.semantic_scorer import score_items_for_concepts

    return score_items_for_concepts(*args, **kwargs)


def _active_program_name() -> str:
    from sanctuary.core.program_config import get_program_name

    return get_program_name()


def _requires_auth(fn):
    import sanctuary.state as st

    return st.requires_auth(fn)


def _state_module():
    import sanctuary.state as st

    return st


def _check_program_change():
    skip_prefixes = (
        "/api/health",
        "/api/mobile/health",
        "/api/shell/",
        "/api/session_tool_calls",
        "/pending_tool_call",
        "/api/generation_status",
        "/api/events/",
        "/api/oasis/",
        "/api/social/",
        "/api/browser/",
        "/api/archive/",
        "/api/keepassxc/",
        "/assets/",
        "/app/",
        "/core/",
        "/adapters/",
        "/components/",
        "/queries/",
        "/state/",
        "/storage/",
        "/constants/",
        "/static/",
    )
    if request.path in ("/favicon.ico", "/app_icon.png", "/manifest.json", "/sw.js") or request.path.startswith(skip_prefixes):
        return None
    import sanctuary.state as st
    from sebile.runner import get_active_program, get_active_user

    with (st.runner._lock if st.runner is not None else nullcontext()):
        current_program = get_active_program()
        current_user = get_active_user()

        program_changed = current_program != st._cached_active_program
        user_changed = current_user != st._cached_active_user

        if program_changed or user_changed:
            if program_changed:
                st._cached_active_program = current_program
                os.environ["ACTIVE_PROGRAM"] = current_program
                try:
                    program_path = st.get_program_dir(current_program)
                    if os.path.isdir(program_path):
                        os.makedirs(os.path.join(program_path, "portraits"), exist_ok=True)
                except Exception as ex:
                    print(f"Error preparing portraits directory for active program: {ex}")
            if user_changed:
                st._cached_active_user = current_user

            try:
                st.reload_program_state(current_program)
                print(f">>> Dynamic check loaded new program consciousness (Program: '{current_program}', User Profile: '{current_user}')")
            except Exception as e:
                print(f"Error dynamically reloading program/user: {e}")
    return None


def _on_startup(_app, _kernel) -> None:
    import sanctuary.state as st
    import sanctuary.variables.settings as vs
    from sanctuary.utils.session_data import migrate_session_files

    migrated_sessions, session_migration_errors = migrate_session_files(vs.PROGRAMS_DIR)
    if migrated_sessions:
        print(f"[security] Encrypted {migrated_sessions} existing session file(s) at rest.")
    for migration_error in session_migration_errors:
        print(f"[security] Could not encrypt an existing session file: {migration_error}")

    st.start_background_services()


MODULE = BackendModuleManifest(
    id="sanctuary",
    title="Sanctuary AI Assistant",
    version="2.0.0",
    requires=("sebile",),
    blueprints=_blueprints,
    archive_adapters=_archive_adapters,
    before_request=_check_program_change,
    on_startup=_on_startup,
    capabilities={
        "archive.embedding_model": _get_embedding_model,
        "sanctuary.adapter_cls": _get_sanctuary_adapter_cls,
        "sanctuary.sync_program_card": _sync_program_card,
        "sanctuary.rename_program_archive": _rename_program_archive,
        "vault.stale_encrypted_files": _stale_encrypted_files,
        "vault.clear_session_cache": _clear_runner_session_cache,
        "vault.flush_sessions": _flush_runner_sessions,
        "vault.migrate_encrypted_files": _migrate_encrypted_program_files,
        "vault.recover_donor_files": _recover_donor_encrypted_files,
        "vault.sync_api_keys": _sync_system_api_keys,
        "vault.mark_greenpt_key": _mark_greenpt_key,
        "llm.default_local_server_url": _default_local_server_url,
        "llm.loaded_model_name": _loaded_model_name,
        "llm.start_llm": _start_llm,
        "llm.translate": _llm_translate,
        "llm.semantic_score": _llm_semantic_score,
        "shell.active_program_name": _active_program_name,
        "shell.requires_auth": _requires_auth,
        "shell.state_module": _state_module,
    },
)
