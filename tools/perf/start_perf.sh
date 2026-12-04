#!/usr/bin/env bash
# ASPerf - Linux / macOS 启动器: ./start_perf.sh
set -e
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"

export PATH="$HOME/Android/Sdk/platform-tools:$HOME/Library/Android/sdk/platform-tools:/usr/lib/android-sdk/platform-tools:/opt/android-sdk/platform-tools:/opt/homebrew/bin:/usr/local/bin:$PATH"

PY=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1; then
    if "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' >/dev/null 2>&1; then
      PY="$c"; break
    fi
  fi
done
if [ -z "$PY" ]; then
  echo "[错误] 未找到 Python 3.8+。Ubuntu/Debian: sudo apt install python3; Fedora: sudo dnf install python3"
  exit 1
fi

exec "$PY" server.py --open-browser "$@"