"""Universal Shell-level Archive backend package."""

from __future__ import annotations

from shell.archive.crdt_sync import is_channel_authorized, sync_channel, validate_channel
from shell.archive.graph import ArchiveGraph, archive_graph
from shell.archive.routes import (
    archive_bp,
    register_adapter_provider,
    register_archive_ws,
    unregister_adapter_provider,
)
from shell.archive.schema import (
    VALID_BLOCK_KINDS,
    VALID_DOMAINS,
    VALID_KINDS,
    InvalidArchiveEntry,
    filter_for_principal,
    is_visible_to,
    parse_mentions,
    validate_entry,
)
from shell.archive.tiler import bake_cell_orthomap, slice_image_to_xyz_tiles, slugify_map_id
from shell.archive.vault_store import (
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
    "ArchiveGraph",
    "InvalidArchiveEntry",
    "VALID_BLOCK_KINDS",
    "VALID_DOMAINS",
    "VALID_KINDS",
    "VaultLockedError",
    "append_crdt_update",
    "bake_cell_orthomap",
    "archive_bp",
    "archive_graph",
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
    "register_archive_ws",
    "require_unlocked",
    "slice_image_to_xyz_tiles",
    "slugify_map_id",
    "sync_channel",
    "unregister_adapter_provider",
    "validate_channel",
    "validate_entry",
]
