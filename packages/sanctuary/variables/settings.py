import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from dotenv import load_dotenv

from shell.paths import (
    DIST_WEB_DIR,
    ROOT_DIR as _REPO_ROOT,
    LLM_MODELS_DIR as _LLM_MODELS_DIR,
    SANCTUARY_DATA_DIR,
    SLM_MODELS_DIR as _SLM_MODELS_DIR,
    SANCTUARY_DEFAULT_PROGRAMS_DIR,
    SANCTUARY_DIR,
    SANCTUARY_LOGS_DIR,
    SANCTUARY_PROGRAMS_DIR,
    SANCTUARY_PROJECT_SETTINGS_PATH,
    SANCTUARY_USER_MD_PATH,
    SANCTUARY_USER_PROFILES_DIR,
    SANCTUARY_VARIABLES_DIR,
    VAULT_DATA_DIR,
)

# Base directory of the Sanctuary package (packages/sanctuary/) and repository root
BASE_DIR = str(SANCTUARY_DIR)
REPO_ROOT = str(_REPO_ROOT)
WEB_DIR = str(DIST_WEB_DIR)
for _candidate_env in (os.path.join(REPO_ROOT, ".env"), os.path.join(BASE_DIR, ".env")):
    if os.path.exists(_candidate_env):
        load_dotenv(_candidate_env, override=True)

# Tracked config source (banned_words.json); runtime state resolves through shell.paths
VARIABLES_DIR = os.path.dirname(os.path.abspath(__file__))

# Configuration and data file paths
BANNED_WORDS_FILE = os.path.join(VARIABLES_DIR, "banned_words.json")
USER_MD_FILE = str(SANCTUARY_USER_MD_PATH)
USER_PROFILES_DIR = str(SANCTUARY_USER_PROFILES_DIR)
PROJECT_SETTINGS_PATH = str(SANCTUARY_PROJECT_SETTINGS_PATH)

DISABLED_THINKING = {"thinking": {"type": "disabled"}}

# Pull server endpoint configuration from environment with standard local defaults
LOCAL_SERVER_URL = os.getenv("LOCAL_SERVER_URL", "http://localhost:8080")

def get_local_server_headers():
    headers = {"Content-Type": "application/json"}
    api_key = os.getenv("LOCAL_SERVER_API_KEY")
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers

def is_thinking_enabled() -> bool:
    env_val = os.getenv("THINKING_ENABLED")
    if env_val is not None:
        return env_val.lower() in ("true", "1", "yes")
    return False

# Dynamically derive models URL from LOCAL_SERVER_URL
try:
    from urllib.parse import urlparse
    _parsed = urlparse(LOCAL_SERVER_URL)
    if _parsed.path.endswith('/chat/completions'):
        _base_path = _parsed.path.rsplit('/chat/completions', 1)[0]
    else:
        _base_path = '/v1'
    LOCAL_MODELS_URL = f"{_parsed.scheme}://{_parsed.netloc}{_base_path}/models"
except Exception:
    LOCAL_MODELS_URL = "http://localhost:8080/v1/models"

# ComfyUI Image Generation configurations
COMFYUI_SERVER_URL = os.getenv("COMFYUI_SERVER_URL", "http://127.0.0.1:8188")
_env_comfyui_dir = os.getenv("COMFYUI_DIR")
COMFYUI_DIR = _env_comfyui_dir.strip() if (_env_comfyui_dir and _env_comfyui_dir.strip()) else os.path.normpath(os.path.join(REPO_ROOT, "..", "ComfyUI"))
COMFYUI_CHECKPOINT = os.getenv("COMFYUI_CHECKPOINT", "sd_xl_base_1.0.safetensors")
COMFYUI_VAE = os.getenv("COMFYUI_VAE", "sdxl_vae.safetensors")
COMFYUI_IMAGE_WORKFLOW = os.getenv("COMFYUI_IMAGE_WORKFLOW", "ImageWorkflow.json")

# Shared directory paths
PROGRAMS_DIR = str(SANCTUARY_PROGRAMS_DIR)
LOGS_DIR = str(SANCTUARY_LOGS_DIR)

# Centralized Models directory hierarchy (runtime weights in data/sanctuary/models/)
MODELS_DIR = str(SANCTUARY_DATA_DIR / "models")
LLM_MODELS_DIR = str(_LLM_MODELS_DIR)
SLM_MODELS_DIR = str(_SLM_MODELS_DIR)
CHECKPOINTS_DIR = os.path.join(MODELS_DIR, "checkpoints")
LORAS_DIR = os.path.join(MODELS_DIR, "loras")
VAE_DIR = os.path.join(MODELS_DIR, "vae")
WORKFLOWS_DIR = os.path.join(MODELS_DIR, "workflows")

for _dir in (
    SANCTUARY_VARIABLES_DIR,
    SANCTUARY_USER_PROFILES_DIR,
    MODELS_DIR,
    LLM_MODELS_DIR,
    CHECKPOINTS_DIR,
    LORAS_DIR,
    VAE_DIR,
    WORKFLOWS_DIR,
    PROGRAMS_DIR,
    LOGS_DIR,
):
    os.makedirs(_dir, exist_ok=True)


def _archive_has_migrated_lorebook(program_id: str, filename: str) -> bool:
    """Return True when a starter lorebook already exists (or was deleted) in archive.sqlite3 (or legacy codex.sqlite3)."""
    for db_name, entries_tbl, deletions_tbl, prefix in (
        ("archive.sqlite3", "archive_entries", "archive_deletions", "archive"),
        ("codex.sqlite3", "codex_entries", "codex_deletions", "codex"),
    ):
        db_path = VAULT_DATA_DIR / db_name
        if not db_path.is_file():
            continue
        entry_id = f"{prefix}:lorebook:{program_id}:{filename}"
        try:
            with closing(sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True, timeout=2)) as conn:
                if conn.execute(f"SELECT 1 FROM {entries_tbl} WHERE id = ?", (entry_id,)).fetchone() is not None:
                    return True
                if conn.execute(f"SELECT 1 FROM {deletions_tbl} WHERE id = ?", (entry_id,)).fetchone() is not None:
                    return True
        except sqlite3.OperationalError:
            continue
    return False


def _seed_runtime_defaults() -> None:
    """Seed missing starter builder profile and default Sebile card assets into data/ on boot."""
    starter_builder = Path(VARIABLES_DIR) / "user_profiles" / "builder.md"
    target_builder = SANCTUARY_USER_PROFILES_DIR / "builder.md"
    if starter_builder.is_file() and not target_builder.exists():
        shutil.copy2(starter_builder, target_builder)

    src_sebile = SANCTUARY_DEFAULT_PROGRAMS_DIR / "sebile"
    dst_sebile = SANCTUARY_PROGRAMS_DIR / "sebile"
    if src_sebile.is_dir():
        for src_file in src_sebile.rglob("*"):
            if not src_file.is_file():
                continue
            rel_path = src_file.relative_to(src_sebile)
            dest_file = dst_sebile / rel_path
            if rel_path.parts and rel_path.parts[0] == "lorebooks" and src_file.suffix == ".json":
                if _archive_has_migrated_lorebook("sebile", src_file.name):
                    if dest_file.is_file():
                        dest_file.unlink(missing_ok=True)
                        try:
                            if dest_file.parent.is_dir() and not any(dest_file.parent.iterdir()):
                                dest_file.parent.rmdir()
                        except OSError:
                            pass
                    continue
            if not dest_file.exists():
                dest_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, dest_file)


_seed_runtime_defaults()


def get_workflow_path(kind: str) -> str:
    """Returns the ComfyUI workflow for `kind` ("Image" or "Video") from WORKFLOWS_DIR."""
    if str(kind).lower() == "image":
        configured = os.getenv("COMFYUI_IMAGE_WORKFLOW")
        if configured:
            custom_path = os.path.join(WORKFLOWS_DIR, os.path.basename(configured))
            if os.path.exists(custom_path):
                return custom_path
        runtime_default = os.path.join(WORKFLOWS_DIR, "ImageWorkflow.json")
        if os.path.exists(runtime_default):
            return runtime_default
        if os.path.isdir(WORKFLOWS_DIR):
            for fname in sorted(os.listdir(WORKFLOWS_DIR)):
                if fname.lower().endswith(".json"):
                    return os.path.join(WORKFLOWS_DIR, fname)
        raise FileNotFoundError(f"No image workflow JSON found in {WORKFLOWS_DIR}")
    return os.path.join(WORKFLOWS_DIR, f"{kind}Workflow.json")


