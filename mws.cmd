@echo off
REM ---------------------------------------------------------------------------
REM MacWinShare convenience wrapper for Windows.
REM
REM   mws status
REM   mws peers
REM   mws send "%USERPROFILE%\Desktop\report.pdf"
REM
REM Prefers .venv\Scripts\python.exe when a virtualenv exists, otherwise falls
REM back to whatever "python" is on PATH. Using this instead of calling python
REM directly avoids the usual Windows trap of a second Python installation that
REM does not have the dependencies.
REM ---------------------------------------------------------------------------
setlocal
set "ROOT=%~dp0"
set "VENV_PY=%ROOT%.venv\Scripts\python.exe"

if exist "%VENV_PY%" goto use_venv
goto use_path

:use_venv
"%VENV_PY%" "%ROOT%run.py" %*
exit /b %ERRORLEVEL%

:use_path
where python >nul 2>nul
if errorlevel 1 goto no_python
python "%ROOT%run.py" %*
exit /b %ERRORLEVEL%

:no_python
echo Python was not found on PATH.
echo.
echo Install Python 3.8 or newer from https://www.python.org/downloads/
echo and make sure "Add python.exe to PATH" is ticked during setup.
exit /b 1
