@echo off
setlocal
cd /d "%~dp0.."
powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\run_hda_stack.ps1" %*
endlocal & exit /b %errorlevel%
