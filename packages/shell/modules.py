"""Backend module manifest contract, dynamic discovery, and capability registry for Shell Kernel."""

from __future__ import annotations

import importlib
import logging
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from flask import Blueprint, Flask, jsonify

from shell.paths import PACKAGES_DIR

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BackendModuleManifest:
    """Declarative manifest exported as `MODULE` from `packages/<id>/module.py`."""

    id: str
    title: str
    version: str = "2.0.0"
    requires: tuple[str, ...] = ()
    optional_requires: tuple[str, ...] = ()
    blueprints: Callable[[], Sequence[Any]] = tuple
    archive_adapters: Callable[[], Sequence[tuple[str, Any]] | Mapping[str, Any]] = tuple
    capabilities: Mapping[str, Callable[..., Any]] = field(default_factory=dict)
    before_request: Callable[[], Any] | None = None
    on_startup: Callable[[Flask, "ShellKernel"], None] | None = None
    on_vault_unlock: Callable[["ShellKernel", dict[str, Any]], None] | None = None
    on_vault_lock: Callable[["ShellKernel"], None] | None = None
    on_shutdown: Callable[["ShellKernel"], None] | None = None


def validate_manifest(manifest: Any, source_label: str = "") -> BackendModuleManifest:
    if not isinstance(manifest, BackendModuleManifest):
        raise TypeError(f"Invalid backend module manifest{f' ({source_label})' if source_label else ''}: expected BackendModuleManifest")
    mod_id = str(manifest.id or "").strip()
    if not mod_id or mod_id == "shell":
        raise ValueError(f"Invalid backend module id: {manifest.id!r}")
    if not str(manifest.title or "").strip():
        raise ValueError(f"Backend module '{mod_id}' must declare a non-empty title")
    return manifest


def parse_enabled_modules_env(raw: str | None = None) -> list[str] | None:
    """Parse SANCTUARY_MODULES='oasis,browser' into a list of slugs, or None when unset/all."""
    val = os.getenv("SANCTUARY_MODULES", "") if raw is None else raw
    text = str(val or "").strip()
    if not text or text == "*":
        return None
    items = [item.strip().lower() for item in text.split(",") if item.strip()]
    return items or None


def _topo_sort_manifests(manifests: Mapping[str, BackendModuleManifest]) -> list[BackendModuleManifest]:
    ordered: list[BackendModuleManifest] = []
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(mod_id: str) -> None:
        if mod_id in visited:
            return
        if mod_id in visiting:
            raise RuntimeError(f"Circular backend module dependency involving '{mod_id}'")
        visiting.add(mod_id)
        manifest = manifests[mod_id]
        for dep in manifest.requires:
            if dep not in manifests:
                raise RuntimeError(f"Backend module '{mod_id}' requires missing module '{dep}'")
            visit(dep)
        visiting.remove(mod_id)
        visited.add(mod_id)
        ordered.append(manifest)

    for mod_id in sorted(manifests.keys()):
        visit(mod_id)
    return ordered


class ShellKernel:
    """In-process registry for discovered backend modules, capabilities, and lifecycle hooks."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._manifests: dict[str, BackendModuleManifest] = {}
        self._order: list[str] = []
        self._capabilities: dict[str, Callable[..., Any]] = {}
        self._discovered = False

    def reset_for_tests(self) -> None:
        with self._lock:
            self._manifests.clear()
            self._order.clear()
            self._capabilities.clear()
            self._discovered = False

    def register_capability(self, name: str, handler: Callable[..., Any]) -> None:
        key = str(name or "").strip()
        if not key or not callable(handler):
            raise ValueError(f"Invalid capability registration: {name!r}")
        with self._lock:
            self._capabilities[key] = handler

    def get_capability(self, name: str, default: Any = None) -> Any:
        with self._lock:
            return self._capabilities.get(str(name or "").strip(), default)

    def has_capability(self, name: str) -> bool:
        with self._lock:
            return str(name or "").strip() in self._capabilities

    def call_capability(self, name: str, *args: Any, default: Any = None, **kwargs: Any) -> Any:
        fn = self.get_capability(name)
        if fn is None:
            return default
        return fn(*args, **kwargs)

    def register_manifest(self, manifest: BackendModuleManifest) -> BackendModuleManifest:
        validated = validate_manifest(manifest)
        with self._lock:
            self._manifests[validated.id] = validated
            if validated.id not in self._order:
                self._order.append(validated.id)
            for cap_name, handler in (validated.capabilities or {}).items():
                self.register_capability(cap_name, handler)
        return validated

    def get_manifest(self, mod_id: str) -> BackendModuleManifest | None:
        with self._lock:
            return self._manifests.get(str(mod_id or "").strip())

    def list_manifests(self) -> list[BackendModuleManifest]:
        with self._lock:
            return [self._manifests[mid] for mid in self._order if mid in self._manifests]

    def has_module(self, mod_id: str) -> bool:
        with self._lock:
            return str(mod_id or "").strip() in self._manifests

    def discover(
        self,
        packages_dir: Path | str = PACKAGES_DIR,
        enabled_ids: Iterable[str] | None = None,
    ) -> list[BackendModuleManifest]:
        """Discover `packages/<id>/module.py` manifests, resolve dependencies, and register capabilities."""
        root = Path(packages_dir)
        allow = {str(x).strip().lower() for x in enabled_ids if str(x).strip()} if enabled_ids is not None else None

        found: dict[str, BackendModuleManifest] = {}
        if root.is_dir():
            for child in sorted(root.iterdir(), key=lambda p: p.name):
                if not child.is_dir() or child.name == "shell" or child.name.startswith(("_", ".")):
                    continue
                if allow is not None and child.name.lower() not in allow:
                    continue
                if not (child / "module.py").is_file():
                    continue
                mod_name = f"{child.name}.module"
                imported = importlib.import_module(mod_name)
                manifest = getattr(imported, "MODULE", None)
                validated = validate_manifest(manifest, source_label=mod_name)
                found[validated.id] = validated

        ordered = _topo_sort_manifests(found)
        with self._lock:
            self._manifests.clear()
            self._order.clear()
            self._capabilities.clear()
            for manifest in ordered:
                self.register_manifest(manifest)
            self._discovered = True
        return ordered

    def mount_flask(
        self,
        flask_app: Flask,
        *,
        register_adapters: bool = True,
        run_startup: bool = True,
    ) -> list[BackendModuleManifest]:
        """Register discovered module blueprints, archive adapters, and startup hooks onto Flask."""
        from shell.archive.routes import register_adapter_provider

        manifests = self.list_manifests()
        for manifest in manifests:
            for bp in manifest.blueprints() or ():
                if bp is not None and bp.name not in flask_app.blueprints:
                    flask_app.register_blueprint(bp)
            if register_adapters:
                adapters = manifest.archive_adapters() or ()
                items = adapters.items() if isinstance(adapters, Mapping) else adapters
                for name, provider in items:
                    register_adapter_provider(name, provider)

        if run_startup:
            for manifest in manifests:
                if callable(manifest.on_startup):
                    manifest.on_startup(flask_app, self)
        return manifests

    def run_before_request_hooks(self) -> Any:
        for manifest in self.list_manifests():
            if callable(manifest.before_request):
                res = manifest.before_request()
                if res is not None:
                    return res
        return None

    def notify_vault_unlock(self, context: dict[str, Any] | None = None) -> None:
        ctx = dict(context or {})
        for manifest in self.list_manifests():
            if callable(manifest.on_vault_unlock):
                try:
                    manifest.on_vault_unlock(self, ctx)
                except Exception as exc:
                    logger.warning("Module '%s' on_vault_unlock failed: %s", manifest.id, exc)

    def notify_vault_lock(self) -> None:
        for manifest in self.list_manifests():
            if callable(manifest.on_vault_lock):
                try:
                    manifest.on_vault_lock(self)
                except Exception as exc:
                    logger.warning("Module '%s' on_vault_lock failed: %s", manifest.id, exc)

    def list_modules_payload(self) -> dict[str, Any]:
        with self._lock:
            modules = [
                {
                    "id": m.id,
                    "title": m.title,
                    "version": m.version,
                    "requires": list(m.requires),
                    "optional_requires": list(m.optional_requires),
                    "capabilities": sorted(m.capabilities.keys()),
                }
                for m in self.list_manifests()
            ]
            return {
                "modules": modules,
                "capabilities": sorted(self._capabilities.keys()),
            }


shell_kernel = ShellKernel()

shell_modules_bp = Blueprint("shell_modules", __name__, url_prefix="/api/shell")


@shell_modules_bp.get("/modules")
def list_shell_modules():
    return jsonify(shell_kernel.list_modules_payload())


def discover_backend_modules(
    packages_dir: Path | str = PACKAGES_DIR,
    enabled_ids: Iterable[str] | None = None,
) -> list[BackendModuleManifest]:
    return shell_kernel.discover(packages_dir=packages_dir, enabled_ids=enabled_ids)
