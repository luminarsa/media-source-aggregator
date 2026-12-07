#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

export BUN_INSTALL="$ROOT/.render/bun"
export BUN_BIN="$BUN_INSTALL/bin/bun"
export PATH="$BUN_INSTALL/bin:$PATH"

if [[ ! -x "$BUN_BIN" ]]; then
  echo "[render-start] FATAL: Bun was not installed by the build step: $BUN_BIN" >&2
  echo "[render-start] This service must use the repository's Render build command: bash scripts/render_build.sh" >&2
  exit 1
fi

echo "[render-start] Runtime: Python/FastAPI"
echo "[render-start] Secondary runtime: Bun $("$BUN_BIN" --version)"
exec python -m uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-10000}"
