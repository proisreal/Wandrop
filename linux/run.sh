#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if ! command -v python3 >/dev/null 2>&1; then
  echo "[FaceDrop] python3 not found. Install with: sudo pacman -S python"
  exit 1
fi

exec python3 facedrop_hypr.py "$@"
