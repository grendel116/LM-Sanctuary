"""
setup_env.py — Hardware-aware environment bootstrapper and dependency installer for LM-Sanctuary.

Uses only Python standard library modules at startup so it can execute inside a brand-new
virtual environment before any third-party packages are installed.
"""

import hashlib
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

PACKAGES_DIR = Path(__file__).resolve().parents[1]
if str(PACKAGES_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGES_DIR))

from shell.paths import (
    COMFY_DATA_DIR,
    DIST_WEB_DIR,
    OASIS_DATA_DIR,
    OASIS_DIR,
    ROOT_DIR,
    SANCTUARY_DATA_DIR,
    SANCTUARY_DIR,
)

BASE_DIR = SANCTUARY_DIR
REQUIREMENTS_FILE = ROOT_DIR / "requirements.txt"
ENV_FILE = ROOT_DIR / ".env"
ENV_EXAMPLE_FILE = ROOT_DIR / ".env.example"
STAMP_FILE = Path(sys.prefix) / ".sanctuary_install_stamp"
CUSTOM_NODES_DIR = COMFY_DATA_DIR / "custom_nodes"

# ComfyUI custom node packs for workflows that use FaceDetailer (Impact Pack) and Ultralytics detectors
CUSTOM_NODE_PACKS = {
    "ComfyUI-Impact-Pack": "429d0159ad429e64d2b3916e6e7be9c22d025c3c",
    "ComfyUI-Impact-Subpack": "50c7b71a6a224734cc9b21963c6d1926816a97f1",
}

REQUIRED_IMPORT_SPECS = (
    "flask",
    "dotenv",
    "sentence_transformers",
    "kokoro_onnx",
    "soundfile",
    "bs4",
    "requests",
    "httpx",
    "primp",
    "PIL",
    "numpy",
    "OpenSSL",
    "cryptography",
    "psutil",
    "markdownify",
    "pypdf",
    "docx",
    "openpyxl",
    "ddgs",
    "musicbrainzngs",
    "webview",
    "faster_whisper",
    "torch",
    "torchvision",
    "torchaudio",
    "transformers",
    "diffusers",
    "safetensors",
    "accelerate",
    "einops",
    "torchsde",
    "scipy",
    "kornia",
    "aiohttp",
    "yaml",
    "tqdm",
    "ultralytics",
    "segment_anything",
    "skimage",
    "cv2",
    "piexif",
    "dill",
    "matplotlib",
)


ROCM_WIN_RELEASE = "rocm-rel-7.2.1"
ROCM_WIN_BASE_URL = f"https://repo.radeon.com/rocm/windows/{ROCM_WIN_RELEASE}"
ROCM_WIN_PY312_WHEELS = (
    f"{ROCM_WIN_BASE_URL}/rocm_sdk_core-7.2.1-py3-none-win_amd64.whl",
    f"{ROCM_WIN_BASE_URL}/rocm_sdk_devel-7.2.1-py3-none-win_amd64.whl",
    f"{ROCM_WIN_BASE_URL}/rocm_sdk_libraries_custom-7.2.1-py3-none-win_amd64.whl",
    f"{ROCM_WIN_BASE_URL}/rocm-7.2.1.tar.gz",
    f"{ROCM_WIN_BASE_URL}/torch-2.9.1%2Brocm7.2.1-cp312-cp312-win_amd64.whl",
    f"{ROCM_WIN_BASE_URL}/torchvision-0.24.1%2Brocm7.2.1-cp312-cp312-win_amd64.whl",
    f"{ROCM_WIN_BASE_URL}/torchaudio-2.9.1%2Brocm7.2.1-cp312-cp312-win_amd64.whl",
)


def _detect_windows_gpu_names() -> str:
    if os.name != "nt":
        return ""
    try:
        return subprocess.check_output(
            'powershell -NoProfile -Command "Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name"',
            shell=True,
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=5.0,
        ).lower()
    except Exception:
        return ""


def _supports_windows_amd_rocm(gpu_names: str) -> bool:
    """Checks whether Windows has an RDNA3/RDNA4 Radeon GPU and HIP driver DLLs for native ROCm wheels."""
    if os.name != "nt" or sys.version_info[:2] != (3, 12):
        return False
    sys32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    has_hip_driver = (sys32 / "amdhip64_7.dll").exists() or (sys32 / "amdhip64_6.dll").exists()
    if not has_hip_driver:
        return False
    rdna3_plus_markers = (
        "rx 7900", "rx 7800", "rx 7700", "rx 7600",
        "rx 9070", "rx 9060",
        "radeon pro w7", "radeon ai pro", "780m", "880m", "890m", "8060s", "8050s",
    )
    return any(marker in gpu_names for marker in rdna3_plus_markers)


def detect_gpu_vendor() -> str:
    """Detects GPU backend target ('nvidia', 'amd-rocm', 'amd', 'intel', 'apple', or 'cpu')."""
    if sys.platform == "darwin":
        return "apple"

    if os.name == "nt":
        out = _detect_windows_gpu_names()
        if "nvidia" in out:
            return "nvidia"
        if "amd" in out or "radeon" in out:
            return "amd-rocm" if _supports_windows_amd_rocm(out) else "amd"
        if "intel" in out or "arc" in out:
            return "intel"

    try:
        subprocess.check_output(["nvidia-smi"], stderr=subprocess.DEVNULL, timeout=3.0)
        return "nvidia"
    except Exception:
        pass

    if sys.platform.startswith("linux"):
        try:
            for vendor_file in Path("/sys/class/drm").glob("card*/device/vendor"):
                if vendor_file.read_text(encoding="utf-8").strip().lower() == "0x1002":
                    return "amd-rocm"
        except Exception:
            pass

    return "cpu"


def ensure_directories_and_env() -> None:
    """Creates required runtime directories and seeds .env from .env.example if missing."""
    from shell.paths import LLM_MODELS_DIR, SANCTUARY_LOGS_DIR, SLM_MODELS_DIR

    required_dirs = [
        LLM_MODELS_DIR,
        SLM_MODELS_DIR,
        SANCTUARY_DATA_DIR / "models" / "checkpoints",
        SANCTUARY_DATA_DIR / "models" / "loras",
        SANCTUARY_DATA_DIR / "models" / "vae",
        SANCTUARY_DATA_DIR / "models" / "ultralytics" / "bbox",
        SANCTUARY_LOGS_DIR,
        SANCTUARY_DATA_DIR / "certs",
    ]
    for d in required_dirs:
        d.mkdir(parents=True, exist_ok=True)

    if not ENV_FILE.exists() and ENV_EXAMPLE_FILE.exists():
        shutil.copy(ENV_EXAMPLE_FILE, ENV_FILE)
        print("[Setup] Created default .env configuration from .env.example")


def compute_req_digest() -> str:
    """Computes a short SHA-256 digest of requirements.txt."""
    req_bytes = REQUIREMENTS_FILE.read_bytes() if REQUIREMENTS_FILE.exists() else b""
    return hashlib.sha256(req_bytes).hexdigest()[:16]


def compute_stamp(gpu_vendor: str) -> str:
    """Computes a fingerprint of requirements.txt, Python version, and GPU vendor."""
    digest = compute_req_digest()
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}"
    return f"py={py_ver}|gpu={gpu_vendor}|req={digest}"


def core_imports_healthy() -> bool:
    """Fast metadata check (<2ms) that critical runtime packages are installed."""
    return all(importlib.util.find_spec(mod) is not None for mod in REQUIRED_IMPORT_SPECS)


def is_stamp_valid() -> bool:
    """Checks if the existing install stamp matches current Python version and requirements.txt."""
    if not STAMP_FILE.exists():
        return False
    try:
        stamp = STAMP_FILE.read_text(encoding="utf-8").strip()
        py_ver = f"py={sys.version_info.major}.{sys.version_info.minor}"
        req_part = f"req={compute_req_digest()}"
        return py_ver in stamp and req_part in stamp and core_imports_healthy()
    except Exception:
        return False


def install_dependencies(force: bool = False) -> None:
    """Installs hardware-matched PyTorch and requirements.txt when needed."""
    if not force and is_stamp_valid():
        print("[Setup] Dependencies verified and up to date.")
        return

    gpu_vendor = detect_gpu_vendor()
    expected_stamp = compute_stamp(gpu_vendor)
    if not force and core_imports_healthy():
        try:
            STAMP_FILE.write_text(expected_stamp, encoding="utf-8")
        except Exception:
            pass
        print("[Setup] Dependencies verified and up to date.")
        return

    print(f"[Setup] Configuring Python {sys.version_info.major}.{sys.version_info.minor} environment for GPU: {gpu_vendor.upper()}...")
    subprocess.check_call([sys.executable, "-m", "pip", "install", "--upgrade", "pip"])

    base_req_lines = [
        line for line in REQUIREMENTS_FILE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
        and line.strip() not in ("torch", "torchvision", "torchaudio")
        and not line.strip().startswith(("torch==", "torchvision==", "torchaudio==", "torch-directml"))
    ]

    if gpu_vendor == "nvidia":
        print("[Setup] Installing CUDA-accelerated PyTorch for NVIDIA GPU...")
        try:
            subprocess.check_call([
                sys.executable, "-m", "pip", "install",
                "torch", "torchvision", "torchaudio",
                "--index-url", "https://download.pytorch.org/whl/cu124",
            ])
        except subprocess.CalledProcessError:
            print("[Setup] Note: cu124 wheel unavailable for this Python version; installing default PyTorch...")
            subprocess.check_call([sys.executable, "-m", "pip", "install", "torch", "torchvision", "torchaudio"])
        subprocess.check_call([sys.executable, "-m", "pip", "install", *base_req_lines])
    elif sys.platform.startswith("linux") and gpu_vendor == "amd-rocm":
        print("[Setup] Installing ROCm-accelerated PyTorch for Linux AMD Radeon GPU...")
        rocm_idx = f"{'https'}://{'download'}.{'pytorch'}.org/whl/rocm6.4"
        try:
            subprocess.check_call([
                sys.executable, "-m", "pip", "install",
                "torch", "torchvision", "torchaudio",
                "--index-url", rocm_idx,
            ])
        except subprocess.CalledProcessError:
            print("[Setup] Note: ROCm wheel unavailable for this Python version; installing default PyTorch...")
            subprocess.check_call([sys.executable, "-m", "pip", "install", "torch", "torchvision", "torchaudio"])
        subprocess.check_call([sys.executable, "-m", "pip", "install", *base_req_lines])
    elif os.name == "nt" and gpu_vendor == "amd-rocm":
        print("[Setup] Installing native ROCm-accelerated PyTorch for Windows AMD Radeon GPU...")
        subprocess.check_call([
            sys.executable, "-m", "pip", "install", "--no-cache-dir",
            *ROCM_WIN_PY312_WHEELS,
        ])
        subprocess.check_call([sys.executable, "-m", "pip", "install", *base_req_lines])
    elif os.name == "nt" and gpu_vendor in ("amd", "intel"):
        print(f"[Setup] Installing DirectML-accelerated PyTorch for Windows {gpu_vendor.upper()} GPU...")
        if sys.version_info[:2] <= (3, 12):
            subprocess.check_call([
                sys.executable, "-m", "pip", "install",
                "torch==2.4.1", "torchvision==0.19.1", "torchaudio==2.4.1", "torch-directml",
                *base_req_lines,
            ])
        else:
            print("[Setup] Note: torch-directml requires Python <= 3.12; installing standard PyTorch packages...")
            subprocess.check_call([sys.executable, "-m", "pip", "install", "torch", "torchvision", "torchaudio", *base_req_lines])
    else:
        subprocess.check_call([sys.executable, "-m", "pip", "install", "torch", "torchvision", "torchaudio", *base_req_lines])

    try:
        STAMP_FILE.write_text(expected_stamp, encoding="utf-8")
    except Exception:
        pass
    print("[Setup] Python dependencies installed successfully.")


def ensure_ssl_certificates() -> None:
    """Generates self-signed SSL certificates in data/sanctuary/certs/ if USE_HTTPS=true and certs are missing."""
    cert_path = SANCTUARY_DATA_DIR / "certs" / "cert.pem"
    key_path = SANCTUARY_DATA_DIR / "certs" / "key.pem"
    if cert_path.exists() and key_path.exists():
        return

    try:
        import datetime
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subject = issuer = x509.Name([
            x509.NameAttribute(NameOID.COMMON_NAME, "LM-Sanctuary Local"),
        ])
        now = datetime.datetime.now(datetime.timezone.utc)
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now)
            .not_valid_after(now + datetime.timedelta(days=3650))
            .sign(key, hashes.SHA256())
        )
        cert_path.parent.mkdir(parents=True, exist_ok=True)
        key_path.write_bytes(
            key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.TraditionalOpenSSL,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        print("[Setup] Generated local self-signed HTTPS certificate in certs/cert.pem")
    except Exception as e:
        print(f"[Setup] Note: Could not pre-generate SSL cert ({e})")


def ensure_llama_server_binary() -> None:
    """Ensures the prebuilt llama-server binary matching the host GPU is downloaded and detects a GPU."""
    try:
        from sanctuary.runners import local_server
        gpu_type = local_server.detect_gpu_type()
        gpu_type_file = os.path.join(local_server.LLAMA_BIN_DIR, "installed_gpu_type.txt")
        installed_type = ""
        if os.path.exists(gpu_type_file):
            try:
                with open(gpu_type_file, "r", encoding="utf-8") as f:
                    installed_type = f.read().strip()
            except Exception:
                pass

        if (
            os.path.exists(local_server.SERVER_EXE)
            and installed_type == gpu_type
            and local_server.has_gpu_devices()
        ):
            return

        print(f"[Setup] Downloading prebuilt llama-server binary for your GPU ({gpu_type})...")
        local_server.stop_local_server()
        if local_server.download_llama_server():
            with open(gpu_type_file, "w", encoding="utf-8") as f:
                f.write(gpu_type)
    except Exception as e:
        print(f"[Setup] Note: llama-server will be downloaded on first model load ({e})")


def ensure_custom_nodes() -> None:
    """Downloads the ComfyUI custom node packs used by ImageWorkflow.json at pinned commits."""
    import io
    import urllib.request
    import zipfile

    for name, sha in CUSTOM_NODE_PACKS.items():
        target = CUSTOM_NODES_DIR / name
        marker = target / ".sanctuary_commit"
        if marker.exists() and marker.read_text(encoding="utf-8").strip() == sha:
            continue

        print(f"[Setup] Installing custom node pack {name} ({sha[:7]})...")
        url = f"https://github.com/ltdrdata/{name}/archive/{sha}.zip"
        with urllib.request.urlopen(url, timeout=60) as resp:
            archive = zipfile.ZipFile(io.BytesIO(resp.read()))

        if target.exists():
            shutil.rmtree(target)
        CUSTOM_NODES_DIR.mkdir(parents=True, exist_ok=True)
        archive.extractall(CUSTOM_NODES_DIR)
        (CUSTOM_NODES_DIR / f"{name}-{sha}").rename(target)
        marker.write_text(sha, encoding="utf-8")


def ensure_detector_models() -> None:
    """Downloads the face detector model used by ImageWorkflow.json's FaceDetailer."""
    import urllib.request

    target = SANCTUARY_DATA_DIR / "models" / "ultralytics" / "bbox" / "face_yolov8m.pt"
    if target.exists():
        return
    print("[Setup] Downloading face detector model (face_yolov8m.pt)...")
    partial = target.with_suffix(".part")
    urllib.request.urlretrieve("https://huggingface.co/Bingsu/adetailer/resolve/main/face_yolov8m.pt", partial)
    partial.rename(target)


def _web_sources_newer_than(stamp: float) -> bool:
    """True if any frontend source (packages/*/web/**, vite config, package files) changed after `stamp`."""
    roots = [ROOT_DIR / "vite.config.js", ROOT_DIR / "package.json", ROOT_DIR / "package-lock.json"]
    if any(p.is_file() and p.stat().st_mtime > stamp for p in roots):
        return True
    for web_dir in (ROOT_DIR / "packages").glob("*/web"):
        for dirpath, dirnames, filenames in os.walk(web_dir):
            dirnames[:] = [d for d in dirnames if d != "node_modules"]
            if any(os.path.getmtime(os.path.join(dirpath, f)) > stamp for f in filenames):
                return True
    return False


def ensure_web_bundle() -> None:
    """Builds dist/web/ with Vite when Node.js is available and the bundle is missing or older than its sources."""
    index = DIST_WEB_DIR / "index.html"
    if index.is_file() and not _web_sources_newer_than(index.stat().st_mtime):
        return
    node_exe = shutil.which("node")
    if not node_exe:
        return
    if not (ROOT_DIR / "node_modules" / "vite").exists():
        npm_cmd = shutil.which("npm.cmd") or shutil.which("npm")
        if npm_cmd:
            subprocess.check_call([npm_cmd, "install"], cwd=str(ROOT_DIR))
    if (ROOT_DIR / "node_modules" / "vite").exists():
        subprocess.check_call([node_exe, str(ROOT_DIR / "scripts" / "buildWeb.js")], cwd=str(ROOT_DIR))


def _find_cargo_executable() -> str | None:
    found = shutil.which("cargo")
    if found:
        return found
    cargo_name = "cargo.exe" if os.name == "nt" else "cargo"
    candidate = Path.home() / ".cargo" / "bin" / cargo_name
    return str(candidate) if candidate.is_file() else None


def _prepare_linux_alsa_shim(env: dict[str, str]) -> None:
    """Create a temporary pkg-config + libasound.so shim when only runtime libasound.so.2 is present."""
    if not sys.platform.startswith("linux"):
        return
    multiarch_dir = Path("/usr/lib/x86_64-linux-gnu")
    lib_so2 = multiarch_dir / "libasound.so.2"
    has_dev_lib = (multiarch_dir / "libasound.so").exists()
    has_pkg_config = shutil.which("pkg-config") is not None
    if has_pkg_config and has_dev_lib:
        return
    if not lib_so2.is_file():
        return

    shim_dir = OASIS_DATA_DIR / "tools" / "alsa_shim"
    shim_dir.mkdir(parents=True, exist_ok=True)
    if not has_dev_lib:
        link_path = shim_dir / "libasound.so"
        if not link_path.exists() and not link_path.is_symlink():
            link_path.symlink_to(lib_so2)
        existing_lib = env.get("LIBRARY_PATH", "")
        env["LIBRARY_PATH"] = f"{shim_dir}{os.pathsep}{existing_lib}" if existing_lib else str(shim_dir)
    if not has_pkg_config:
        pkg_cfg = shim_dir / "pkg-config"
        pkg_cfg.write_text(
            "#!/usr/bin/env python3\n"
            "import sys\n"
            "args = sys.argv[1:]\n"
            "if '--version' in args:\n"
            "    print('0.29.2')\n"
            "    raise SystemExit(0)\n"
            "if 'alsa' in args:\n"
            "    if '--modversion' in args:\n"
            "        print('1.2.15')\n"
            "    elif '--libs' in args:\n"
            f"        print('-L{shim_dir} -lasound')\n"
            "    raise SystemExit(0)\n"
            "raise SystemExit(1)\n",
            encoding="utf-8",
        )
        pkg_cfg.chmod(0o755)
        existing_path = env.get("PATH", "")
        env["PATH"] = f"{shim_dir}{os.pathsep}{existing_path}" if existing_path else str(shim_dir)


def ensure_oasis_engine_binaries(force: bool = False) -> None:
    """Builds release Oasis Rust binaries (`forge-pack`, `oasis-game`, etc.) when missing and Cargo is installed."""
    engine_dir = OASIS_DIR / "engine"
    if not (engine_dir / "Cargo.toml").is_file():
        return
    release_dir = engine_dir / "target" / "release"
    suffix = ".exe" if os.name == "nt" else ""
    required = (release_dir / f"forge-pack{suffix}", release_dir / f"oasis-game{suffix}")
    if not force and all(p.is_file() for p in required):
        return
    cargo_exe = _find_cargo_executable()
    if not cargo_exe:
        print("[Setup] Note: Rust/Cargo not found; skipping Oasis engine build (install via https://rustup.rs).")
        return
    env = os.environ.copy()
    cargo_bin_dir = str(Path(cargo_exe).parent)
    env["PATH"] = f"{cargo_bin_dir}{os.pathsep}{env.get('PATH', '')}".strip(os.pathsep)
    _prepare_linux_alsa_shim(env)
    print("[Setup] Building Oasis engine binaries (cargo build --release --workspace)...")
    subprocess.check_call([cargo_exe, "build", "--release", "--workspace"], cwd=str(engine_dir), env=env)
    OASIS_DATA_DIR.mkdir(parents=True, exist_ok=True)


def main() -> int:
    force = "--force" in sys.argv or "--update" in sys.argv
    ensure_directories_and_env()
    install_dependencies(force=force)
    ensure_custom_nodes()
    ensure_detector_models()
    ensure_ssl_certificates()
    ensure_llama_server_binary()
    ensure_web_bundle()
    ensure_oasis_engine_binaries(force=force)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
