#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# This remains a Python Render service. Bun is a secondary runtime used only
# by the vendored JavaScript movies-x8rr worker.
export BUN_INSTALL="$ROOT/.render/bun"
export BUN_BIN="$BUN_INSTALL/bin/bun"
export PATH="$BUN_INSTALL/bin:$PATH"

echo "[render-build] Python service root: $ROOT"
echo "[render-build] Installing Python dependencies..."
python -m pip install --upgrade pip
python -m pip install -r requirements.txt

echo "[render-build] Installing Playwright Chromium headless shell..."
python -m playwright install chromium --only-shell

if [[ ! -x "$BUN_BIN" ]]; then
  echo "[render-build] Installing Bun into $BUN_INSTALL ..."
  mkdir -p "$BUN_INSTALL"
  curl -fsSL https://bun.sh/install | bash
fi

if [[ ! -x "$BUN_BIN" ]]; then
  echo "[render-build] ERROR: Bun installer finished but $BUN_BIN is missing or not executable." >&2
  echo "[render-build] HOME=$HOME PATH=$PATH" >&2
  exit 1
fi

echo "[render-build] Bun version: $("$BUN_BIN" --version)"
echo "[render-build] Installing vendored movies-x8rr dependencies..."
cd "$ROOT/vendor/movies-x8rr"
"$BUN_BIN" install --frozen-lockfile

if [[ ! -f node_modules/@p-stream/providers/src/index.ts ]]; then
  echo "[render-build] ERROR: expected @p-stream/providers package files are missing." >&2
  exit 1
fi

echo "[render-build] Build complete. Python + Bun worker are ready."
