"""Thin Flask kernel entrypoint serving dist/web/ and dynamically discovered module Blueprints."""

import ipaddress
import json
import os
import sys
from pathlib import Path
from typing import Iterable
from urllib.parse import urlparse

PACKAGES_DIR = str(Path(__file__).resolve().parents[1])
if PACKAGES_DIR not in sys.path:
    sys.path.insert(0, PACKAGES_DIR)

from shell.paths import DIST_WEB_DIR, SHELL_DIR, ensure_packages_path

ensure_packages_path()

os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "8")
os.environ.setdefault("OMP_NUM_THREADS", "4")
os.environ.setdefault("MKL_NUM_THREADS", "4")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

from flask import Flask, jsonify, make_response, request, send_file, send_from_directory

from shell.archive.routes import archive_bp, register_archive_ws
from shell.modules import parse_enabled_modules_env, shell_kernel, shell_modules_bp
from shell.routes.auth import auth_bp, write_auth_hint
from shell.routes.keepassxc import keepassxc_bp
from shell.vault import social_vault

_TAILSCALE_CGNAT = ipaddress.ip_network("100.64.0.0/10")


def is_allowed_cors_origin(origin: str) -> bool:
    """Allow Capacitor origins, loopback, .local/.ts.net, RFC1918, Tailscale CGNAT, and explicit env allowlist."""
    if not origin:
        return False
    origin = origin.strip()
    if origin in ("capacitor://localhost", "ionic://localhost"):
        return True

    extra = [item.strip() for item in os.getenv("SANCTUARY_ALLOWED_ORIGINS", "").split(",") if item.strip()]
    if origin in extra:
        return True

    try:
        parsed = urlparse(origin)
    except Exception:
        return False

    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False

    host = parsed.hostname.lower().rstrip(".")
    if host == "localhost" or host.endswith(".local") or host.endswith(".ts.net"):
        return True

    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False

    return bool(ip.is_loopback or ip.is_private or (ip.version == 4 and ip in _TAILSCALE_CGNAT))


def _allows_cleartext_request() -> bool:
    try:
        address = ipaddress.ip_address(request.remote_addr or "")
    except ValueError:
        return False
    if address.is_loopback:
        return True
    if address.version == 6 and address.ipv4_mapped:
        address = address.ipv4_mapped
    return bool(address.version == 4 and address in _TAILSCALE_CGNAT)


def _web_dir() -> Path:
    st_mod = shell_kernel.call_capability("shell.state_module")
    if st_mod is not None and getattr(st_mod, "web_dir", None):
        return Path(st_mod.web_dir)
    return DIST_WEB_DIR


def _resolve_web_file(rel_path: str) -> Path:
    dist_candidate = _web_dir() / rel_path
    if dist_candidate.is_file():
        return dist_candidate
    return SHELL_DIR / "web" / rel_path


def _apply_optional_auth(fn):
    def wrapped(*args, **kwargs):
        auth_dec = shell_kernel.get_capability("shell.requires_auth")
        if callable(auth_dec):
            return auth_dec(fn)(*args, **kwargs)
        return fn(*args, **kwargs)

    wrapped.__name__ = fn.__name__
    return wrapped


def create_shell_app(
    *,
    enabled_modules: Iterable[str] | None = None,
    run_startup: bool = True,
) -> Flask:
    """Create a Flask app with core Shell blueprints and discovered backend modules."""
    flask_app = Flask(__name__, static_folder=None)

    flask_app.register_blueprint(shell_modules_bp)
    flask_app.register_blueprint(auth_bp)
    flask_app.register_blueprint(keepassxc_bp)
    flask_app.register_blueprint(archive_bp)
    register_archive_ws(flask_app)

    shell_kernel.register_capability("shell.update_auth_hint", write_auth_hint)

    selected = enabled_modules if enabled_modules is not None else parse_enabled_modules_env()
    shell_kernel.discover(enabled_ids=selected)
    shell_kernel.mount_flask(flask_app, register_adapters=True, run_startup=run_startup)

    @flask_app.before_request
    def before_request_guard():
        if not request.is_secure and not _allows_cleartext_request():
            return jsonify({
                "error": "HTTPS is required for network access; HTTP is allowed only on localhost or over Tailscale."
            }), 426
        if request.method == "OPTIONS":
            if is_allowed_cors_origin(request.headers.get("Origin", "")):
                return make_response("", 204)
            return None
        return shell_kernel.run_before_request_hooks()

    @flask_app.after_request
    def apply_response_headers(response):
        no_cache_prefixes = (
            "/static/",
            "/assets/",
            "/app/",
            "/components/",
            "/queries/",
            "/state/",
            "/core/",
            "/adapters/",
            "/constants/",
            "/storage/",
        )
        if request.path.startswith(no_cache_prefixes) or request.path in ("/", "/index.html", "/sw.js", "/manifest.json"):
            response.headers["Cache-Control"] = "no-cache, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        origin = request.headers.get("Origin", "")
        is_sensitive_vault = request.path.startswith(("/api/social/accounts", "/api/keepassxc"))
        cors_allowed = (
            social_vault.is_trusted_vault_cors_origin(origin, request.host or "", request.scheme or "http")
            if is_sensitive_vault
            else is_allowed_cors_origin(origin)
        )
        if origin and cors_allowed:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Access-Control-Allow-Credentials"] = "true"
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
            response.headers["Access-Control-Allow-Headers"] = (
                "Authorization, Content-Type, Accept, Cache-Control, X-Requested-With"
            )
            vary = response.headers.get("Vary")
            response.headers["Vary"] = "Origin" if not vary else (vary if "Origin" in vary else f"{vary}, Origin")
        return response

    @flask_app.route("/")
    @flask_app.route("/index.html")
    @_apply_optional_auth
    def index():
        target = _resolve_web_file("index.html")
        res = make_response(send_from_directory(target.parent, target.name))
        res.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        return res

    @flask_app.route("/manifest.json")
    def serve_manifest():
        program_name = shell_kernel.call_capability("shell.active_program_name", default="Sanctuary") or "Sanctuary"
        manifest_file = _resolve_web_file("manifest.json")
        try:
            with open(manifest_file, "r", encoding="utf-8") as f:
                manifest_data = json.load(f)
            manifest_data["name"] = f"{program_name} Sanctuary" if program_name != "Sanctuary" else "Sanctuary"
            manifest_data["short_name"] = program_name
            manifest_data["description"] = f"Enter the Sanctuary and converse with {program_name}"
            return jsonify(manifest_data)
        except Exception:
            return send_file(manifest_file, mimetype="application/json")

    @flask_app.route("/sw.js")
    def serve_service_worker():
        sw_path = _web_dir() / "sw.js"
        if sw_path.is_file():
            res = make_response(send_file(sw_path, mimetype="application/javascript"))
            res.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            return res
        return "Service worker not built yet", 404

    @flask_app.route("/favicon.ico")
    def favicon():
        res = make_response(send_file(_resolve_web_file("assets/img/app_icon.ico"), mimetype="image/x-icon"))
        res.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        return res

    @flask_app.route("/app_icon.png")
    def app_icon():
        res = make_response(send_file(_resolve_web_file("assets/img/app_icon.png")))
        res.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        return res

    @flask_app.route("/assets/<path:filename>")
    def serve_web_assets(filename):
        target = _resolve_web_file(f"assets/{filename}")
        return send_from_directory(target.parent, target.name)

    @flask_app.route("/static/<path:filename>")
    def serve_legacy_static(filename):
        norm = filename.replace("\\", "/").lstrip("/")
        wdir = _web_dir()
        if norm.startswith("js/"):
            return send_from_directory(wdir / "assets" / "vendor", norm[3:])
        return send_from_directory(wdir / "assets", norm)

    return flask_app


app = create_shell_app()


def __getattr__(name: str):
    st_mod = shell_kernel.call_capability("shell.state_module")
    if st_mod is not None and hasattr(st_mod, name):
        return getattr(st_mod, name)
    raise AttributeError(f"module 'shell.app' has no attribute {name!r}")


if __name__ == "__main__":
    from shell.utils import lifecycle
    lifecycle.install()

    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", "5000"))

    ssl_context = None
    use_https = os.getenv("USE_HTTPS", "false").lower() == "true"
    ssl_cert = os.getenv("SSL_CERT")
    ssl_key = os.getenv("SSL_KEY")

    if ssl_cert and ssl_key and os.path.exists(ssl_cert) and os.path.exists(ssl_key):
        ssl_context = (ssl_cert, ssl_key)
        print(f"[*] Starting server with SSL certificate: {ssl_cert}")
    elif use_https:
        try:
            import OpenSSL  # noqa: F401
            ssl_context = "adhoc"
            print("[*] Starting server with ad-hoc SSL certificate")
        except ImportError:
            print("[!] pyOpenSSL is not installed. To run with ad-hoc SSL, please run: pip install pyopenssl")
            print("[!] Falling back to HTTP...")

    app.run(
        host=host,
        port=port,
        debug=True,
        ssl_context=ssl_context,
        use_reloader=True,
        reloader_type="stat",
        exclude_patterns=[
            "*.venv*",
            "*\\.venv\\*",
            "*\\site-packages\\*",
            "*AppData*",
            "*site-packages*",
            "*__pycache__*",
            "*.env",
            "active_program.txt",
            "*.txt",
            "*.db",
            "*.db-wal",
            "*.db-shm",
            "*.enc",
            "*.json",
            "*tests*",
            "*\\tests\\*",
            "*__tests__*",
            "*\\__tests__\\*",
        ],
    )
