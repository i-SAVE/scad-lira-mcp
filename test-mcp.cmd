@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Run "uv sync --locked" in the project folder first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -E -s -X utf8 -m uzel.mcp_probe --propose %*
set "result=%errorlevel%"
pause
exit /b %result%
