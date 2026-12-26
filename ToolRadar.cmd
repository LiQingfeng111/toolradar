@echo off
rem ToolRadar launcher - opens the desktop shell (WinForms + WebView2).
rem First run: installs nothing; the Edge WebView2 runtime is already on
rem Windows 10/11. Python 3.10+ is required.
cd /d "%~dp0"
python -m toolradar.cli desktop %*
if errorlevel 1 (
  echo.
  echo ToolRadar ???????????????
  pause
)
