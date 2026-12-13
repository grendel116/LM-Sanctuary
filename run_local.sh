#!/usr/bin/env bash
# LM Sanctuary: Local Linux / macOS Startup & Bootstrap Script

set -e
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO_DIR"

if [ -d "$HOME/.cargo/bin" ]; then
    export PATH="$HOME/.cargo/bin:$PATH"
fi

# 1. Locate Python 3 (prefer 3.12 or 3.11 when available)
PYTHON_CMD=""
for candidate in python3.12 python3.11 python3 python; do
    if command -v "$candidate" >/dev/null 2>&1; then
        PYTHON_CMD="$candidate"
        break
    fi
done

if [ -z "$PYTHON_CMD" ]; then
    echo "Error: Python 3 is not installed. Please install python3 (and python3-venv) using your package manager."
    exit 1
fi

# 2. Check for Node.js (required to build the web frontend bundle into dist/web)
if ! command -v node >/dev/null 2>&1 && [ ! -f "dist/web/index.html" ]; then
    echo ""
    echo "Warning: Node.js is not installed. It is required to build the web UI bundle."
    echo "Install it with:"
    echo "  Ubuntu/Debian: sudo apt update && sudo apt install -y nodejs npm"
    echo "  Fedora:        sudo dnf install -y nodejs npm"
    echo "  Arch:          sudo pacman -S --needed nodejs npm"
    echo ""
fi

# 3. Create Virtual Environment if missing (only use --system-site-packages when matching system python3 version)
if [ ! -f ".venv/bin/python" ]; then
    echo "--- Creating Virtual Environment ($PYTHON_CMD) ---"
    VENV_FLAGS=""
    SYS_PY_VER="$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null || true)"
    CAND_PY_VER="$("$PYTHON_CMD" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null || true)"
    if [ -n "$SYS_PY_VER" ] && [ "$SYS_PY_VER" = "$CAND_PY_VER" ]; then
        VENV_FLAGS="--system-site-packages"
    fi
    "$PYTHON_CMD" -m venv $VENV_FLAGS .venv
fi

# 4. Run Hardware-Aware Environment Setup (instant on subsequent runs)
.venv/bin/python packages/shell/setup_env.py

# 5. Linux Desktop Integration & WebKitGTK Verification
if [ "$(uname)" = "Linux" ] && { [ -n "$DISPLAY" ] || [ -n "$WAYLAND_DISPLAY" ]; }; then
    if ! .venv/bin/python -c "import gi; gi.require_version('WebKit2', '4.1'); from gi.repository import WebKit2" >/dev/null 2>&1; then
        echo ""
        echo "Warning: Native GTK/WebKit2 bindings are missing for the desktop window."
        echo "Install them with:"
        echo "  Ubuntu/Debian: sudo apt update && sudo apt install -y python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-webkit2-4.1"
        echo "  Fedora:        sudo dnf install -y python3-gobject gtk3 webkit2gtk4.1"
        echo "  Arch:          sudo pacman -S --needed python-gobject webkit2gtk-4.1"
        echo ""
    fi

    DESKTOP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
    ICON_PNG="$REPO_DIR/packages/shell/web/assets/img/app_icon.png"
    mkdir -p "$DESKTOP_DIR"
    cat > "$DESKTOP_DIR/lm-sanctuary.desktop" <<DESKTOP
[Desktop Entry]
Name=LM-Sanctuary
Comment=Local LLM, Fediverse, Browser & 3D World
Exec="$REPO_DIR/run_local.sh" %u
Icon=$ICON_PNG
Terminal=false
Type=Application
Categories=Network;WebBrowser;Development;Utility;
MimeType=text/html;text/xml;application/xhtml+xml;x-scheme-handler/http;x-scheme-handler/https;x-scheme-handler/about;x-scheme-handler/unknown;x-scheme-handler/sanctuary;
StartupWMClass=lm-sanctuary
DESKTOP
    update-desktop-database "$DESKTOP_DIR" >/dev/null 2>&1 || true
fi

# 5b. Offer Fast Gecko Artifact Build if native binary is missing on Linux
if [ "$(uname)" = "Linux" ] && { [ -n "$DISPLAY" ] || [ -n "$WAYLAND_DISPLAY" ]; }; then
    HAS_GECKO=$(.venv/bin/python -c "from packages.shell.desktop import find_gecko_binary; print('1' if find_gecko_binary() else '')")
    if [ -z "$HAS_GECKO" ]; then
        if [ "${1:-}" = "--build-gecko" ]; then
            shift
            .venv/bin/python packages/browser/gecko/bootstrap_gecko.py --mode artifact
        elif [ -t 0 ]; then
            echo ""
            echo "Native Sanctuary Browser (Gecko) is not built yet (currently using WebView fallback)."
            read -r -p "Build fast Gecko artifact now (~3 mins)? [y/N] " REPLY
            if [[ "$REPLY" =~ ^[Yy]$ ]]; then
                .venv/bin/python packages/browser/gecko/bootstrap_gecko.py --mode artifact
            fi
        fi
    fi
fi

# 6. Start LM Sanctuary (forwarding any clicked URL argument)
echo "--- Starting LM Sanctuary ---"
if [ -n "$DISPLAY" ] || [ -n "$WAYLAND_DISPLAY" ] || [ "$(uname)" = "Darwin" ]; then
    .venv/bin/python packages/shell/desktop.py "$@"
else
    echo "No GUI display detected. Starting headless server on port 5000..."
    .venv/bin/python packages/shell/app.py
fi
