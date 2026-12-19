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
