@echo off
rem MacWinShare Fleet: double-click to connect this PC to your Mac.
rem Windows asks for administrator rights once; after that the Mac never needs them again.
cd /d "%~dp0"
if not exist "%~dp0setup-windows.ps1" (
  echo Unzip the whole package first, then run Install-Windows.cmd from the unzipped folder.
  pause
  exit /b 1
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup-windows.ps1"
