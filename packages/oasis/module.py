"""Oasis 3D Engine & Builder backend module manifest for Shell Kernel discovery."""

from __future__ import annotations

import json
import struct
from typing import Any

from shell.modules import BackendModuleManifest

_OPAK_CACHE: tuple[str, int, dict[str, Any]] | None = None


def _blueprints():
    from oasis.routes.oasis import oasis_bp

    return (oasis_bp,)


def _default_oasis_catalog() -> dict[str, Any]:
    global _OPAK_CACHE
    from oasis.routes.oasis import OPAK_PATH, _read_opak_payload

    if OPAK_PATH.is_file():
        st = OPAK_PATH.stat()
        key = (str(OPAK_PATH), st.st_mtime_ns)
        if _OPAK_CACHE is not None and _OPAK_CACHE[0] == key[0] and _OPAK_CACHE[1] == key[1]:
            return _OPAK_CACHE[2]
        raw = OPAK_PATH.read_bytes()
        if len(raw) >= 44 and raw[:4] == b"OPAK":
            body_len = struct.unpack_from("<I", raw, 40)[0]
            parsed = json.loads(raw[44 : 44 + body_len].decode("utf-8"))
            catalog = {
                "records": [r for r in (parsed.get("records") or ()) if not r.get("deleted")],
                "scripts": parsed.get("scripts") or [],
            }
            _OPAK_CACHE = (key[0], key[1], catalog)
            return catalog
    payload = _read_opak_payload()
    return {
        "records": [r for r in (payload.get("records") or ()) if not r.get("deleted")],
        "scripts": payload.get("scripts") or [],
    }


def _staging_override_relpath(editor_id: str, record_type: str) -> str:
    from oasis.routes.oasis import staging_override_relpath

    return staging_override_relpath(editor_id, record_type)


def _build_ck_catalog(cell_id: str | None = None) -> dict[str, Any]:
    from oasis.routes.oasis import build_ck_catalog

    return build_ck_catalog(cell_id=cell_id)


def _resolve_engine_binary(*args, **kwargs):
    from oasis.routes.oasis import resolve_engine_binary

    return resolve_engine_binary(*args, **kwargs)


def _compile_world(*args, **kwargs):
    from oasis.routes.oasis import compile_world

    return compile_world(*args, **kwargs)


def _archive_adapters():
    from shell.archive.adapters import OasisAdapter

    return (("oasis", OasisAdapter()),)


MODULE = BackendModuleManifest(
    id="oasis",
    title="Oasis 3D Engine & Builder",
    version="2.0.0",
    blueprints=_blueprints,
    archive_adapters=_archive_adapters,
    capabilities={
        "oasis.default_catalog": _default_oasis_catalog,
        "oasis.staging_override_relpath": _staging_override_relpath,
        "oasis.build_ck_catalog": _build_ck_catalog,
        "oasis.resolve_engine_binary": _resolve_engine_binary,
        "oasis.compile_world": _compile_world,
    },
)
