#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT_DIR="$DIR/bin"
mkdir -p "$OUT_DIR"

GO_BIN="${GO_BIN:-$(command -v go || true)}"
if [[ -z "$GO_BIN" ]]; then
  echo "ERROR: go not found in PATH" >&2
  exit 1
fi

GCC_BIN="${GCC_BIN:-$(command -v gcc || true)}"
if [[ -z "$GCC_BIN" ]]; then
  echo "ERROR: gcc not found in PATH" >&2
  exit 1
fi

(
  cd "$DIR"
  GOOS=windows GOARCH=amd64 CGO_ENABLED=0 "$GO_BIN" build -ldflags="-s -w" -o "$OUT_DIR/wine_bridge.exe" ./cmd/bridge
)

"$GCC_BIN" -shared -fPIC -O2 -Wall -Wextra -o "$OUT_DIR/libwine_bg_shim.so" "$DIR/wine_bg_shim.c" -ldl
chmod 755 "$OUT_DIR/wine_bridge.exe" "$OUT_DIR/libwine_bg_shim.so"
ls -lh "$OUT_DIR/wine_bridge.exe" "$OUT_DIR/libwine_bg_shim.so"
