@echo off
rem ToolRadar launcher - opens the desktop shell (C# WinForms + WebView2).
rem Requires: Python 3.10+ and the .NET 8 Desktop Runtime (SDK for first build).
rem First run builds the shell with dotnet (NuGet restores Microsoft.Web.WebView2).
cd /d "%~dp0"
if exist "apps\shell\bin\Debug\net8.0-windows\ToolRadar.exe" (
  start "" "apps\shell\bin\Debug\net8.0-windows\ToolRadar.exe"
) else (
  python -m toolradar.cli desktop %*
)
if errorlevel 1 (
  echo.
  echo ToolRadar 启动失败。可改用网页界面: python -m toolradar.cli serve
  pause
)
