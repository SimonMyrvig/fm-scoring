@echo off
rem Keeps watching your Football Manager save: each time you save in FM, the pages are rebuilt. Close the window or press Ctrl+C to stop.
cd /d "%~dp0"
chcp 65001 >nul
set PYTHONUTF8=1
where python >nul 2>nul && (set "PY=python" & goto :run)
where py >nul 2>nul && (set "PY=py" & goto :run)
echo Python was not found. Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH" on the first screen.
pause
exit /b 1
:run
%PY% score.py watch
if errorlevel 1 goto :failed
exit /b 0
:failed
echo.
echo Watching stopped because of a problem. Read the message above: it says what to fix.
pause
exit /b 1
