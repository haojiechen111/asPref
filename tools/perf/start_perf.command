#!/bin/zsh
# ASPerf - macOS 启动器(Finder 双击运行)
HERE="${0:A:h}"
export PATH="$HOME/Library/Android/sdk/platform-tools:/opt/homebrew/bin:/usr/local/bin:$PATH"
cd "$HERE" || exit 1
if ! command -v python3 >/dev/null 2>&1; then
  echo "[错误] 未找到 python3。请先安装 Xcode Command Line Tools: xcode-select --install"
  read -r "?按回车退出..."
  exit 1
fi
exec python3 server.py --open-browser "$@"