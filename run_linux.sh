#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

PYTHON="${OK_AP_PYTHON:-$SCRIPT_DIR/.venv/bin/python}"
if [[ ! -x "$PYTHON" ]]; then
    echo "Error: Python virtualenv not found at $PYTHON. Run 'uv sync' first." >&2
    exit 1
fi

# Resolve DISPLAY and XAUTHORITY for X11 / XWayland sessions (see docs/INTERFACE_LINUX.md §1.3)
export DISPLAY="${DISPLAY:-:0}"
if [[ -z "${XAUTHORITY:-}" ]]; then
    RUNTIME_DIR="/run/user/$(id -u)"
    LATEST_AUTH="$(ls -t "$RUNTIME_DIR"/.mutter-Xwaylandauth.* 2>/dev/null | head -n 1 || true)"
    if [[ -n "$LATEST_AUTH" && -r "$LATEST_AUTH" ]]; then
        export XAUTHORITY="$LATEST_AUTH"
    elif [[ -r "$HOME/.Xauthority" ]]; then
        export XAUTHORITY="$HOME/.Xauthority"
    fi
fi

export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-xcb}"

# Build optional in-Wine background bridge artifacts when go/gcc are available (see docs/INTERFACE_LINUX.md §1.9)
BRIDGE_DIR="$SCRIPT_DIR/src/platform/wine_bridge"
if [[ ! -f "$BRIDGE_DIR/bin/wine_bridge.exe" || ! -f "$BRIDGE_DIR/bin/libwine_bg_shim.so" ]]; then
    if command -v go >/dev/null 2>&1 && command -v gcc >/dev/null 2>&1 && [[ -x "$BRIDGE_DIR/build.sh" ]]; then
        "$BRIDGE_DIR/build.sh" >/dev/null || echo "Warning: wine_bridge build failed; falling back to uinput/xtest." >&2
    fi
fi

ENTRY="main.py"
if [[ $# -gt 0 ]]; then
    case "$1" in
        --debug)
            ENTRY="main_debug.py"
            shift
            ;;
        --cloud)
            ENTRY="main_cloud.py"
            shift
            ;;
    esac
fi

exec "$PYTHON" "$ENTRY" "$@"
