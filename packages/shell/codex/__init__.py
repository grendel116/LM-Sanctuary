"""Universal Shell-level Codex backend package."""

from __future__ import annotations

from shell.codex.crdt_sync import is_channel_authorized, sync_channel, validate_channel
from shell.codex.graph import CodexGraph, codex_graph
from shell.codex.routes import (
    codex_bp,
    register_adapter_provider,
    register_codex_ws,
    unregister_adapter_provider,
)
from shell.codex.schema import (
    VALID_BLOCK_KINDS,
    VALID_DOMAINS,
    VALID_KINDS,
    InvalidCodexEntry,
    filter_for_principal,
    is_visible_to,
    parse_mentions,
    validate_entry,
)
from shell.codex.tiler import bake_cell_orthomap, slice_image_to_xyz_tiles, slugify_map_id
from shell.codex.vault_store import (
    VaultLockedError,
    append_crdt_update,
    delete_entry,
    get_entry,
    is_deleted,
    list_crdt_updates,
    list_deletions,
    list_entries,
    put_entry,
    require_unlocked,
)

__all__ = [
    "CodexGraph",
    "InvalidCodexEntry",
    "VALID_BLOCK_KINDS",
    "VALID_DOMAINS",
    "VALID_KINDS",
    "VaultLockedError",
    "append_crdt_update",
    "bake_cell_orthomap",
    "codex_bp",
    "codex_graph",
    "delete_entry",
    "filter_for_principal",
    "get_entry",
    "is_channel_authorized",
    "is_deleted",
    "is_visible_to",
    "list_crdt_updates",
    "list_deletions",
    "list_entries",
    "parse_mentions",
    "put_entry",
    "register_adapter_provider",
    "register_codex_ws",
    "require_unlocked",
    "slice_image_to_xyz_tiles",
    "slugify_map_id",
    "sync_channel",
    "unregister_adapter_provider",
    "validate_channel",
    "validate_entry",
]
