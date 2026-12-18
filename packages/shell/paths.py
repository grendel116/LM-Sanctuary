"""Central repository, package, data, and distribution path definitions."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

PACKAGES_DIR = Path(__file__).resolve().parents[1]
ROOT_DIR = PACKAGES_DIR.parent

SHELL_DIR = PACKAGES_DIR / "shell"
SEBILE_DIR = PACKAGES_DIR / "sebile"
SANCTUARY_DIR = PACKAGES_DIR / "sanctuary"
BROWSER_DIR = PACKAGES_DIR / "browser"
FEDIVERSE_DIR = PACKAGES_DIR / "fediverse"
MESSAGES_DIR = PACKAGES_DIR / "messages"
OASIS_DIR = PACKAGES_DIR / "oasis"
OASIS_PLUGINS_DIR = OASIS_DIR / "plugins"
SANCTUARY_DEFAULT_PROGRAMS_DIR = SANCTUARY_DIR / "assets" / "programs"

DATA_DIR = ROOT_DIR / "data"
VAULT_DATA_DIR = DATA_DIR / "vault"
VAULT_AUTH_HINT_PATH = VAULT_DATA_DIR / "auth_hint.json"
SANCTUARY_DATA_DIR = DATA_DIR / "sanctuary"
SEBILE_DATA_DIR = DATA_DIR / "sebile"
SEBILE_STATE_DIR = SEBILE_DATA_DIR / "state"
LLAMA_BIN_DIR = SEBILE_DATA_DIR / "llama-bin"
LLM_MODELS_DIR = SEBILE_DATA_DIR / "models" / "llm"
BROWSER_DATA_DIR = DATA_DIR / "browser"
FEDIVERSE_DATA_DIR = DATA_DIR / "fediverse"
MESSAGES_DATA_DIR = DATA_DIR / "messages"
OASIS_DATA_DIR = DATA_DIR / "oasis"
OASIS_USER_PLUGINS_DIR = OASIS_DATA_DIR / "plugins"
SLM_MODELS_DIR = OASIS_DATA_DIR / "models" / "slm"
SANCTUARY_PROGRAMS_DIR = SANCTUARY_DATA_DIR / "programs"
FEDIVERSE_VARIABLES_DIR = FEDIVERSE_DATA_DIR
FEDIVERSE_FEDIDB_CACHE_PATH = FEDIVERSE_DATA_DIR / "fedidb_instances.json"
FEDIVERSE_COMMONS_OVERRIDES_PATH = FEDIVERSE_DATA_DIR / "commons_overrides.json"
COMFY_DATA_DIR = SANCTUARY_DATA_DIR / "comfy"

# Built-in Programs and skills: one tracked copy read by Sanctuary and external agent tools.
AGENTS_DIR = ROOT_DIR / ".agents"
BUILTIN_PROGRAMS_DIR = AGENTS_DIR / "agents"
SKILLS_DIR = AGENTS_DIR / "skills"

# Disposable junk zone; purge_tmp() empties the subdirs below (keeping .gitkeep).
TMP_DIR = DATA_DIR / "tmp"
SCRATCH_DIR = TMP_DIR / "scratch"
ARTIFACTS_DIR = TMP_DIR / "artifacts"
WORKTREES_DIR = TMP_DIR / "worktrees"
LOGS_DIR = TMP_DIR / "logs"
SANCTUARY_LOGS_DIR = LOGS_DIR
HARNESS_LOG_PATH = LOGS_DIR / "sanctuary_harness.log"
SPEECH_CACHE_DIR = TMP_DIR / "speech_cache"
DESKTOP_BRIDGE_PORT_PATH = TMP_DIR / "desktop_url_bridge.port"

# Mutable runtime config, user profiles, and speech weights live in DATA_DIR (`packages/` stays pure source).
SANCTUARY_VARIABLES_DIR = SANCTUARY_DATA_DIR / "variables"
SANCTUARY_PROJECT_SETTINGS_PATH = SANCTUARY_VARIABLES_DIR / "project_settings.json"
SANCTUARY_USER_PROFILES_DIR = SANCTUARY_VARIABLES_DIR / "user_profiles"
SANCTUARY_USER_MD_PATH = SANCTUARY_VARIABLES_DIR / "user.md"
BANNED_TOKENS_CACHE_PATH = SANCTUARY_VARIABLES_DIR / ".banned_tokens_cache.json"
SPEECH_MODEL_DIR = SANCTUARY_DATA_DIR / "models" / "speech"

DIST_DIR = ROOT_DIR / "dist"
DIST_WEB_DIR = DIST_DIR / "web"
DIST_BROWSER_DIR = DIST_DIR / "browser"


def ensure_packages_path() -> None:
    """Ensure only PACKAGES_DIR is on sys.path so package namespaces remain canonical."""
    packages_str = str(PACKAGES_DIR)
    for forbidden in (str(SHELL_DIR), str(SEBILE_DIR), str(SANCTUARY_DIR), str(BROWSER_DIR), str(FEDIVERSE_DIR), str(MESSAGES_DIR), str(OASIS_DIR)):
        while forbidden in sys.path:
            sys.path.remove(forbidden)
    if packages_str not in sys.path:
        sys.path.insert(0, packages_str)
    repo_str = str(ROOT_DIR)
    if repo_str not in sys.path:
        sys.path.append(repo_str)


def _clear_readonly(func, path, _exc) -> None:
    # Windows: git objects and checked-out files can be read-only; clear the bit and retry once.
    Path(path).chmod(0o700)
    func(path)


def purge_tmp() -> None:
    """Empty disposable subdirs under TMP_DIR (keeping .gitkeep), then prune git worktree metadata.

    Callers: scripts/clean_workspace.py --purge-tmp. Raises on any delete or git failure.
    """
    for root in (SCRATCH_DIR, ARTIFACTS_DIR, WORKTREES_DIR, LOGS_DIR, SPEECH_CACHE_DIR):
        root.mkdir(parents=True, exist_ok=True)
        for entry in root.iterdir():
            if entry.name == ".gitkeep":
                continue
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry, onexc=_clear_readonly)
            else:
                entry.unlink()
    if DESKTOP_BRIDGE_PORT_PATH.exists():
        DESKTOP_BRIDGE_PORT_PATH.unlink()
    subprocess.run(["git", "worktree", "prune"], cwd=ROOT_DIR, check=True)
