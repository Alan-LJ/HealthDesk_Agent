@echo off
setlocal
cd /d "%~dp0.."
if not exist ".venv\Scripts\pythonw.exe" (
  echo [HealthDesk] Virtual environment not found.
  echo Run: powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1
  pause
  exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" -B -m healthdesk_agent.desktop_usage_ui
