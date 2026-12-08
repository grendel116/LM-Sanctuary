"""Lifecycle & MCP readiness bridge for Oasis 3D modeling services."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from oasis import forge3d
from shell.paths import OASIS_DATA_DIR
from shell.utils import lifecycle

_LOCK = threading.RLock()
_MANAGED_PROCS: dict[str, subprocess.Popen[Any]] = {}

_SERVICE_SPECS: dict[str, dict[str, str]] = {
    "blender_mcp": {"env": "BLENDER_MCP_URL", "default_url": "http://127.0.0.1:9191/", "subdir": "blender_mcp"},
    "newera_3d": {"env": "NEWERA_MCP_URL", "default_url": "http://127.0.0.1:7878/mcp", "subdir": "3d-new-era-ai"},
    "terrain_studio": {"env": "TERRAIN_STUDIO_URL", "default_url": "http://127.0.0.1:5179", "subdir": "terrain-studio"},
    "trellis": {"env": "TRELLIS_SERVER_URL", "default_url": "http://127.0.0.1:8090", "subdir": "blender-tools"},
}


def get_tools_dir() -> Path:
    override = os.getenv("OASIS_MODELING_TOOLS_DIR", "").strip()
    return Path(override) if override else (OASIS_DATA_DIR / "tools")


def _service_url(name: str) -> str:
    spec = _SERVICE_SPECS[name]
    return os.getenv(spec["env"], "").strip() or spec["default_url"]


def _parse_host_port(url: str) -> tuple[str, int]:
    parsed = urlparse(url)
    host = parsed.hostname or "127.0.0.1"
    if parsed.port is not None:
        return host, int(parsed.port)
    return host, 443 if parsed.scheme == "https" else 80


def _tcp_reachable(host: str, port: int, timeout_s: float = 0.15) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout_s):
            return True
    except OSError:
        return False


def _detect_newera_exe() -> Path | None:
    env_exe = os.getenv("NEWERA_3D_EXE", "").strip()
    if env_exe and Path(env_exe).is_file():
        return Path(env_exe)
    for cmd in ("3d-new-era-ai", "new-era-3d"):
        found = shutil.which(cmd)
        if found and Path(found).is_file():
            return Path(found)
    tools_sub = get_tools_dir() / "3d-new-era-ai"
    if tools_sub.is_dir():
        for exe in sorted(tools_sub.glob("*.exe")):
            return exe
    local_app = Path(os.getenv("LOCALAPPDATA", ""))
    for pat in ("3D New Era AI/*.exe", "Programs/3D New Era AI/*.exe"):
        if local_app.is_dir():
            matches = sorted(local_app.glob(pat))
            if matches:
                return matches[0]
    return None


def _is_installed(name: str) -> bool:
    if name == "newera_3d":
        return _detect_newera_exe() is not None
    return (get_tools_dir() / _SERVICE_SPECS[name]["subdir"]).is_dir()


def _managed_pid(name: str) -> int | None:
    proc = _MANAGED_PROCS.get(name)
    if proc is not None and proc.poll() is None:
        return proc.pid
    _MANAGED_PROCS.pop(name, None)
    return None


def _wait_for_tcp(host: str, port: int, timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if _tcp_reachable(host, port, timeout_s=0.2):
            return True
        time.sleep(0.1)
    return False


def probe_modeling_services(timeout_s: float = 0.15) -> dict[str, Any]:
    """Return fast non-blocking readiness for all Oasis 3D modeling services."""
    dcc_exe = forge3d.detect_dcc_executable()
    services: dict[str, dict[str, Any]] = {}
    for name in _SERVICE_SPECS:
        url = _service_url(name)
        host, port = _parse_host_port(url)
        services[name] = {
            "url": url,
            "reachable": _tcp_reachable(host, port, timeout_s=timeout_s),
            "installed": _is_installed(name),
            "managed_pid": _managed_pid(name),
        }
    return {
        "ok": True,
        "dcc_ready": bool(dcc_exe),
        "dcc_exe_path": str(dcc_exe) if dcc_exe else None,
        "tools_dir": str(get_tools_dir()),
        "services": services,
    }


def get_active_mcp_servers(timeout_s: float = 0.15) -> dict[str, dict[str, Any]]:
    """Return OpenHands mcp_config entries for currently reachable 3D HTTP MCP servers."""
    active: dict[str, dict[str, Any]] = {}
    for name in ("blender_mcp", "newera_3d"):
        url = _service_url(name)
        host, port = _parse_host_port(url)
        if _tcp_reachable(host, port, timeout_s=timeout_s):
            active[name] = {"url": url}
    return active


def _spawn_managed(name: str, cmd: list[str], cwd: Path | None = None) -> int:
    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "cwd": str(cwd) if cwd else None,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = lifecycle.track(subprocess.Popen(cmd, **popen_kwargs))
    _MANAGED_PROCS[name] = proc
    return proc.pid


def start_service(name: str, *, with_blender: bool = False, headless: bool = False) -> dict[str, Any]:
    """Start a modeling sidecar service cleanly and track its process."""
    if name not in _SERVICE_SPECS:
        raise ValueError(f"Unknown modeling service '{name}'")

    with _LOCK:
        existing_pid = _managed_pid(name)
        url = _service_url(name)
        host, port = _parse_host_port(url)
        tools_dir = get_tools_dir()
        service_dir = tools_dir / _SERVICE_SPECS[name]["subdir"]

        if existing_pid is not None or _tcp_reachable(host, port, timeout_s=0.15):
            extra = (
                forge3d.launch_dcc_with_mcp(background=headless)
                if (
                    name == "blender_mcp"
                    and with_blender
                    and not _tcp_reachable("127.0.0.1", 9876, timeout_s=0.2)
                )
                else None
            )
            if name == "blender_mcp" and with_blender and not _wait_for_tcp("127.0.0.1", 9876, 20.0):
                raise RuntimeError("Blender MCP addon did not become reachable on 127.0.0.1:9876")
            return {"ok": True, "service": name, "url": url, "pid": existing_pid, "already_running": True, "dcc": extra}

        if name == "blender_mcp":
            mcp_dir = service_dir / "mcp"
            if not mcp_dir.is_dir():
                raise FileNotFoundError(
                    f"blender_mcp not found at '{service_dir}'. Run packages/oasis/blender/setup_modeling_stack.ps1 first."
                )
            uv_exe = shutil.which("uv")
            if uv_exe:
                cmd = [uv_exe, "--directory", str(mcp_dir), "run", "blender-mcp", "--transport", "http", "--port", str(port)]
            else:
                venv_py = mcp_dir / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
                py_exe = str(venv_py) if venv_py.is_file() else sys.executable
                cmd = [py_exe, "-m", "blmcp", "--transport", "http", "--port", str(port)]
            pid = _spawn_managed(name, cmd, cwd=mcp_dir)
            if not _wait_for_tcp(host, port, 20.0):
                raise RuntimeError(f"blender_mcp did not become reachable at {host}:{port}")
            extra = (
                forge3d.launch_dcc_with_mcp(background=headless)
                if with_blender and not _tcp_reachable("127.0.0.1", 9876, timeout_s=0.2)
                else None
            )
            if with_blender and not _wait_for_tcp("127.0.0.1", 9876, 20.0):
                raise RuntimeError("Blender MCP addon did not become reachable on 127.0.0.1:9876")
            return {"ok": True, "service": name, "url": url, "pid": pid, "dcc": extra}

        if name == "terrain_studio":
            if not service_dir.is_dir():
                raise FileNotFoundError(
                    f"Terrain Studio not found at '{service_dir}'. Run packages/oasis/blender/setup_modeling_stack.ps1 first."
                )
            npm_cmd = shutil.which("npm.cmd" if os.name == "nt" else "npm")
            if not npm_cmd:
                raise FileNotFoundError("npm executable not found on PATH for Terrain Studio.")
            cmd = [npm_cmd, "run", "dev", "--", "--host", host, "--port", str(port)]
            pid = _spawn_managed(name, cmd, cwd=service_dir)
            return {"ok": True, "service": name, "url": url, "pid": pid}

        if name == "newera_3d":
            exe = _detect_newera_exe()
            if not exe:
                raise FileNotFoundError(
                    "3D New Era AI executable not found. Install from https://github.com/leandrodaf/3d-new-era-ai/releases "
                    f"into '{service_dir}' or set NEWERA_3D_EXE."
                )
            pid = _spawn_managed(name, [str(exe)], cwd=exe.parent)
            return {"ok": True, "service": name, "url": url, "pid": pid}

        # name == "trellis"
        if not service_dir.is_dir():
            raise FileNotFoundError(
                f"snowzurfer/blender-tools not found at '{service_dir}'. Run setup_modeling_stack.ps1 -WithTrellis."
            )
        from sanctuary.adapters import vram_orchestrator

        vram_orchestrator.start_3d()
        venv_py = service_dir / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        py_exe = str(venv_py) if venv_py.is_file() else sys.executable
        server_script = next((p for p in (service_dir / "server.py", service_dir / "trellis_server.py") if p.is_file()), None)
        if not server_script:
            raise FileNotFoundError(f"No TRELLIS server entrypoint found in '{service_dir}'.")
        pid = _spawn_managed(name, [py_exe, str(server_script), "--port", str(port)], cwd=service_dir)
        return {"ok": True, "service": name, "url": url, "pid": pid}


def stop_service(name: str) -> dict[str, Any]:
    if name not in _SERVICE_SPECS:
        raise ValueError(f"Unknown modeling service '{name}'")
    with _LOCK:
        proc = _MANAGED_PROCS.pop(name, None)
        if proc is None or proc.poll() is not None:
            return {"ok": True, "service": name, "stopped": False}
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        return {"ok": True, "service": name, "stopped": True}


def stop_trellis_server() -> bool:
    """Stop managed TRELLIS server if running (called by VRAM orchestrator)."""
    res = stop_service("trellis")
    return bool(res.get("stopped"))
