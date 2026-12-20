#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
if ! command -v python3 >/dev/null 2>&1; then
  echo '需要 Python 3；安装后重新运行 ./start.sh。' >&2
  exit 1
fi
exec python3 scripts/start_local.py "$@"
