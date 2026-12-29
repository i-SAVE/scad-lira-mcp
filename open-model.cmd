@echo off
cd /d "%~dp0"
if "%~1"=="" (
  python run.py panel --pick
) else (
  python run.py panel --model "%~1"
)
if errorlevel 1 pause
