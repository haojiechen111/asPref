@echo off
rem ASPerf - Windows 启动器(双击运行)
setlocal
chcp 65001 >nul
cd /d "%~dp0"

set "PATH=%LOCALAPPDATA%\Android\Sdk\platform-tools;%PATH%"

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo [错误] 未找到 Python 3。请安装 Python 3.8+ 并勾选 "Add to PATH"。
  echo        下载: https://www.python.org/downloads/windows/
  pause
  exit /b 1
)

%PY% server.py --open-browser %*
if errorlevel 1 pause
endlocal