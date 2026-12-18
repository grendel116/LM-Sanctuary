"""Fediverse backend module manifest for Shell Kernel discovery."""

from __future__ import annotations

from shell.modules import BackendModuleManifest


def _blueprints():
    from fediverse.routes.fediverse_commons import fediverse_commons_bp
    from fediverse.routes.social_accounts import social_accounts_bp
    from fediverse.routes.social_bridge import social_bridge_bp
    from fediverse.routes.social_drafts import social_drafts_bp
    from fediverse.routes.social_linked_posts import social_linked_posts_bp

    return (
        fediverse_commons_bp,
        social_bridge_bp,
        social_accounts_bp,
        social_drafts_bp,
        social_linked_posts_bp,
    )


def _archive_adapters():
    from shell.archive.adapters import FediverseAdapter

    return (("fediverse", FediverseAdapter()),)


MODULE = BackendModuleManifest(
    id="fediverse",
    title="Fediverse & Matrix",
    version="2.0.0",
    blueprints=_blueprints,
    archive_adapters=_archive_adapters,
)
