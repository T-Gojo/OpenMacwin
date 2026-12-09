@echo off
title MacWinShare - status
"%~dp0mws.exe" status
echo.
echo ---------------------------------------------------------------
echo Machines visible on this network:
echo.
"%~dp0mws.exe" peers
echo.
pause
