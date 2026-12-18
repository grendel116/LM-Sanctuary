"""Sebile harness backend module manifest for Shell Kernel discovery."""

from __future__ import annotations

from typing import Any

from shell.modules import BackendModuleManifest


def _list_artifacts() -> list[dict[str, Any]]:
    from sebile.artifacts import list_archive_artifacts

    return list_archive_artifacts()


def _get_artifact(entry_id: str) -> dict[str, Any] | None:
    from sebile.artifacts import get_archive_artifact

    return get_archive_artifact(entry_id)


def _write_artifact_edit(entry: dict[str, Any]) -> None:
    from sebile.artifacts import write_archive_artifact_edit

    write_archive_artifact_edit(entry)


def _delete_artifact(entry_id: str) -> bool:
    from sebile.artifacts import delete_archive_artifact

    return delete_archive_artifact(entry_id)


def _parse_artifact_entry_id(entry_id: str):
    from sebile.artifacts import parse_artifact_entry_id

    return parse_artifact_entry_id(entry_id)


def _promote_artifact(*args, **kwargs):
    from sebile.artifacts import promote_artifact

    return promote_artifact(*args, **kwargs)


def _archive_adapters():
    from shell.archive.adapters import SebileArtifactAdapter

    return (("sebile", SebileArtifactAdapter()),)


MODULE = BackendModuleManifest(
    id="sebile",
    title="Sebile Agent Harness",
    version="2.0.0",
    archive_adapters=_archive_adapters,
    capabilities={
        "sebile.artifacts.list": _list_artifacts,
        "sebile.artifacts.get": _get_artifact,
        "sebile.artifacts.write": _write_artifact_edit,
        "sebile.artifacts.delete": _delete_artifact,
        "sebile.artifacts.parse_entry_id": _parse_artifact_entry_id,
        "sebile.artifacts.promote": _promote_artifact,
    },
)
