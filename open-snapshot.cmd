@echo off
cd /d "%~dp0"
python -I run.py panel --scad
if errorlevel 1 pause
