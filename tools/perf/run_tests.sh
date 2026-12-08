#!/usr/bin/env bash
# ASPerf 单测入口:自动挑选可用的 Python(>=3.8),零第三方依赖。
# 用法: bash tools/perf/run_tests.sh [-q]
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

PY=""
for cand in python3 python; do
    if command -v "$cand" >/dev/null 2>&1; then
        if "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' >/dev/null 2>&1; then
            PY="$cand"
            break
        fi
    fi
done

if [ -z "$PY" ]; then
    echo "未找到 Python 3.8+,请先安装后重试。" >&2
    exit 1
fi

VERBOSITY="-v"
if [ "${1:-}" = "-q" ]; then
    VERBOSITY=""
fi

cd "$HERE"
exec "$PY" -m unittest discover -s tests -p 'test_*.py' $VERBOSITY