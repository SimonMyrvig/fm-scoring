@echo off
rem Reads your latest Football Manager save and rebuilds the pages. Double-click it after saving in FM.
cd /d "%~dp0"
chcp 65001 >nul
set PYTHONUTF8=1
where python >nul 2>nul && (set "PY=python" & goto :run)
where py >nul 2>nul && (set "PY=py" & goto :run)
echo Python was not found. Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH" on the first screen.
pause
exit /b 1
:run
%PY% score.py --open squad import
if errorlevel 1 goto :failed
echo.
echo Done. The pages are open in your browser.
pause
exit /b 0
:failed
echo.
echo Something went wrong. Read the message above: it says what to fix.
echo If FM was in the middle of saving, wait a few seconds and double-click this again.
pause
exit /b 1
