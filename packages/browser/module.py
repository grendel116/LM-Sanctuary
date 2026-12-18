"""Browser backend module manifest for Shell Kernel discovery."""

from __future__ import annotations

from shell.modules import BackendModuleManifest


def _blueprints():
    from browser.routes.browser_vault import browser_vault_bp

    return (browser_vault_bp,)


def _archive_adapters():
    from shell.archive.adapters import BrowserAdapter

    return (("browser", BrowserAdapter()),)


MODULE = BackendModuleManifest(
    id="browser",
    title="Sanctuary Browser",
    version="2.0.0",
    blueprints=_blueprints,
    archive_adapters=_archive_adapters,
)
