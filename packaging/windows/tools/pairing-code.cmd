@echo off
title MacWinShare - pairing code
REM Shows this PC's pairing code so it can be typed into the Mac or phone.
"%~dp0mws.exe" pair
echo.
pause
