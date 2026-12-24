@echo off
rem DevRoom Release Publisher - opens the one-click release window.
rem Usage: double-click, or from a terminal:  run_publisher.bat
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
    py -3 publish_release.py %*
) else (
    python publish_release.py %*
)
if errorlevel 1 pause
