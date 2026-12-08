"""Central repository, package, data, and distribution path definitions."""

from __future__ import annotations

import sys
from pathlib import Path

PACKAGES_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = PACKAGES_DIR.parent

SHELL_DIR = PACKAGES_DIR / "shell"
SANCTUARY_DIR = PACKAGES_DIR / "sanctuary"
BROWSER_DIR = PACKAGES_DIR / "browser"
FEDIVERSE_DIR = PACKAGES_DIR / "fediverse"
FEDIVERSE_VARIABLES_DIR = FEDIVERSE_DIR / "variables"
OASIS_DIR = PACKAGES_DIR / "oasis"

DATA_DIR = REPO_ROOT / "data"
VAULT_DATA_DIR = DATA_DIR / "vault"
SANCTUARY_DATA_DIR = DATA_DIR / "sanctuary"
BROWSER_DATA_DIR = DATA_DIR / "browser"
OASIS_DATA_DIR = DATA_DIR / "oasis"

DIST_DIR = REPO_ROOT / "dist"
DIST_WEB_DIR = DIST_DIR / "web"
DIST_BROWSER_DIR = DIST_DIR / "browser"


def ensure_packages_path() -> None:
    """Ensure only PACKAGES_DIR is on sys.path so package namespaces remain canonical."""
    packages_str = str(PACKAGES_DIR)
    for forbidden in (str(SHELL_DIR), str(SANCTUARY_DIR), str(BROWSER_DIR), str(FEDIVERSE_DIR), str(OASIS_DIR)):
        while forbidden in sys.path:
            sys.path.remove(forbidden)
    if packages_str not in sys.path:
        sys.path.insert(0, packages_str)
    repo_str = str(REPO_ROOT)
    if repo_str not in sys.path:
        sys.path.append(repo_str)
