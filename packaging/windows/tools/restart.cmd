@echo off
title MacWinShare - restart
echo Stopping...
"%~dp0mws.exe" stop
echo Starting...
start "" "%~dp0MacWinShare.exe" start --quiet
echo.
echo MacWinShare restarted in the background.
timeout /t 3 >nul
