#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [[ "${1:-}" == "status" ]]; then
  shift
  exec "$HERE/linux_env.sh" postgres status "$@"
fi
exec "$HERE/linux_env.sh" postgres start "$@"
