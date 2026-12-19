#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

PYTHON="${OK_AP_PYTHON:-$SCRIPT_DIR/.venv/bin/python}"
if [[ ! -x "$PYTHON" ]]; then
    echo "Error: Python virtualenv not found at $PYTHON. Run 'uv sync' first." >&2
    exit 1
fi

export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-offscreen}"
export OK_AP_LINUX_INPUT="${OK_AP_LINUX_INPUT:-xtest}"
export DISPLAY="${DISPLAY:-:99}"

TEMP_KEY=""
if [[ -z "${OK_AP_SECRET_KEY_PATH:-}" ]]; then
    TEMP_KEY="$(mktemp -u /tmp/ok-ap-test-secret.XXXXXX.key)"
    export OK_AP_SECRET_KEY_PATH="$TEMP_KEY"
    cleanup() {
        if [[ -n "$TEMP_KEY" && -f "$TEMP_KEY" ]]; then
            rm -f "$TEMP_KEY"
        fi
    }
    trap cleanup EXIT
fi

if [[ $# -gt 0 ]]; then
    "$PYTHON" -m unittest "$@"
else
    "$PYTHON" -m unittest discover -s "$SCRIPT_DIR/tests"
fi
