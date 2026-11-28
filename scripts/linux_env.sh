#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
PY="${AVE_LINUX_VENV:-$HOME/.venvs/auto-video-editor-linux-py314}/bin/python"
if [[ ! -x "$PY" ]]; then
  printf 'error: 原虚拟环境不存在或不可执行: %s\n' "$PY" >&2
  exit 1
fi
export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$REPO_ROOT${PYTHONPATH:+:$PYTHONPATH}"
cd "$REPO_ROOT"
exec "$PY" "$REPO_ROOT/runtime/linux_env.py" "$@"
