@echo off
setlocal EnableExtensions
title DevRoom Release Publisher

rem ==========================================================================
rem  DevRoom Release Publisher - launcher
rem  Double-click this file, or run it from a terminal:  run.bat
rem  It finds publish_release.py (here, or one folder up in the project
rem  root), makes sure Python + PySide6 are available, and opens the GUI.
rem ==========================================================================

pushd "%~dp0" >nul

rem --- 1. Locate the entry script ------------------------------------------
set "ENTRY="
if exist "%~dp0publish_release.py" set "ENTRY=%~dp0publish_release.py"
if not defined ENTRY if exist "%~dp0..\publish_release.py" (
    for %%I in ("%~dp0..\publish_release.py") do set "ENTRY=%%~fI"
)
if not defined ENTRY (
    echo [ERROR] publish_release.py was not found here or in the parent folder.
    echo         Run this file from the DevRoom project or from a V^<version^> folder.
    echo.
    pause
    popd >nul
    exit /b 1
)

for %%I in ("%ENTRY%") do set "PROJECT_ROOT=%%~dpI"
cd /d "%PROJECT_ROOT%"

rem --- 2. Locate a real Python 3 (skip the Microsoft Store stub) -----------
set "PYTHON_EXE="
where py >nul 2>&1
if not errorlevel 1 (
    for /f "delims=" %%P in ('py -3 -c "import sys; print(sys.executable)" 2^>nul') do (
        if not defined PYTHON_EXE set "PYTHON_EXE=%%P"
    )
)
if not defined PYTHON_EXE (
    for /f "delims=" %%P in ('where python 2^>nul') do (
        if not defined PYTHON_EXE (
            echo "%%P" | findstr /i "WindowsApps" >nul
            if errorlevel 1 set "PYTHON_EXE=%%P"
        )
    )
)
if not defined PYTHON_EXE (
    for %%D in (
        "%LocalAppData%\Programs\Python\Python314\python.exe"
        "%LocalAppData%\Programs\Python\Python313\python.exe"
        "%LocalAppData%\Programs\Python\Python312\python.exe"
        "%LocalAppData%\Programs\Python\Python311\python.exe"
        "%ProgramFiles%\Python313\python.exe"
        "%ProgramFiles%\Python312\python.exe"
    ) do (
        if not defined PYTHON_EXE if exist "%%~D" set "PYTHON_EXE=%%~D"
    )
)

if not defined PYTHON_EXE (
    echo [ERROR] Python 3 was not found on this computer.
    echo         Install it from https://www.python.org/downloads/ ^(tick "Add python.exe to PATH"^)
    echo         and then run this file again.
    echo.
    pause
    popd >nul
    exit /b 1
)

echo [OK] Python: "%PYTHON_EXE%"

rem --- 3. Make sure the GUI dependencies are installed ---------------------
"%PYTHON_EXE%" -c "import PySide6, requests" >nul 2>&1
if errorlevel 1 (
    echo [INFO] Installing PySide6 and requests, please wait...
    "%PYTHON_EXE%" -m pip install --upgrade PySide6 requests
    "%PYTHON_EXE%" -c "import PySide6, requests" >nul 2>&1
    if errorlevel 1 (
        echo.
        echo [ERROR] PySide6 / requests could not be installed.
        echo         Try manually:  "%PYTHON_EXE%" -m pip install PySide6 requests
        echo.
        pause
        popd >nul
        exit /b 1
    )
)

rem --- 4. Launch the Release Publisher --------------------------------------
echo [INFO] Starting DevRoom Release Publisher...
"%PYTHON_EXE%" "%ENTRY%" %*
set "EXIT_CODE=%errorlevel%"

if not "%EXIT_CODE%"=="0" (
    echo.
    echo [ERROR] The publisher exited with code %EXIT_CODE%.
    pause
)

popd >nul
exit /b %EXIT_CODE%
