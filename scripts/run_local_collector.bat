@echo off
cd /d "%~dp0.."

if not exist ".venv\Scripts\python.exe" (
  echo [HealthDesk] Virtual environment not found.
  echo Run: powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1
  pause
  exit /b 1
)

".venv\Scripts\python.exe" scripts\run_local_collector.py
if errorlevel 1 pause

