"""Content-addressed media pool keyed by SHA-256 with explicit visibility boundaries."""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any

from shell.paths import SANCTUARY_DATA_DIR
from shell.vault import social_vault

MEDIA_POOL_ROOT = SANCTUARY_DATA_DIR / "media"
VALID_SCOPES = ("private", "shared")
_MEDIA_NAME_RE = re.compile(r"^([a-f0-9]{64})(\.[a-z0-9]{1,8})?$", re.IGNORECASE)
_EXT_RE = re.compile(r"^\.[a-z0-9]{1,8}$", re.IGNORECASE)


def _clean_ext(ext: str) -> str:
    raw = str(ext or "").strip().lower()
    if raw and not raw.startswith("."):
        raw = f".{raw}"
    return raw if _EXT_RE.match(raw) else ""


def require_private_media_unlocked() -> None:
    """Fail closed with VaultLockedError when KeePassXC vault escrow is active and locked."""
    social_vault._fernet()


def store_media_bytes(data: bytes, ext: str = "", *, scope: str = "private") -> dict[str, Any]:
    """Store raw bytes under `<MEDIA_POOL_ROOT>/<scope>/<sha256[:2]>/<sha256><ext>` (deduplicated)."""
    if scope not in VALID_SCOPES:
        raise ValueError(f"Unsupported media pool scope: {scope!r}")
    if not isinstance(data, (bytes, bytearray)) or len(data) == 0:
        raise ValueError("Media payload must be non-empty bytes")

    clean_ext = _clean_ext(ext)
    digest = hashlib.sha256(data).hexdigest()
    filename = f"{digest}{clean_ext}"
    bucket_dir = Path(MEDIA_POOL_ROOT) / scope / digest[:2]
    bucket_dir.mkdir(parents=True, exist_ok=True)
    dest = bucket_dir / filename
    if not dest.is_file():
        tmp = bucket_dir / f".{filename}.{os.getpid()}.tmp"
        tmp.write_bytes(bytes(data))
        os.replace(tmp, dest)

    return {
        "hash": digest,
        "ext": clean_ext,
        "scope": scope,
        "file_path": f"/images/media/{filename}",
        "uri": f"sanctuary://media/{filename}",
        "local_path": str(dest),
    }


def resolve_media_pool_path(filename_or_hash: str) -> tuple[str | None, str | None]:
    """Resolve `<sha256>[.<ext>]` in `private` then `shared` pool, returning `(abs_path, scope)`."""
    clean = str(filename_or_hash or "").strip()
    m = _MEDIA_NAME_RE.match(clean)
    if not m:
        return None, None
    digest = m.group(1).lower()
    ext = (m.group(2) or "").lower()
    root = Path(MEDIA_POOL_ROOT)

    for scope in VALID_SCOPES:
        bucket = root / scope / digest[:2]
        if not bucket.is_dir():
            continue
        if ext:
            cand = bucket / f"{digest}{ext}"
            if cand.is_file():
                return str(cand), scope
        else:
            for cand in sorted(bucket.glob(f"{digest}*")):
                if cand.is_file():
                    return str(cand), scope
    return None, None
