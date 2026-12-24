@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion

echo ====================================================================
echo   DevRoom - Smart Pre-Flight Check, Auto-Repair ^& Launcher
echo ====================================================================
echo.

set "PROJECT_ROOT=%~dp0"
cd /d "%PROJECT_ROOT%"

:: 1. Locate valid 64-bit Python (skipping WindowsApps stub)
set "PYTHON_EXE="
where python >nul 2>&1
if %errorlevel%==0 (
    for /f "delims=" %%P in ('where python') do (
        if not defined PYTHON_EXE (
            echo "%%P" | findstr /i "WindowsApps" >nul
            if errorlevel 1 (
                set "PYTHON_EXE=%%P"
            )
        )
    )
)

if not defined PYTHON_EXE (
    for %%D in (
        "%LocalAppData%\Programs\Python\Python313\python.exe"
        "%LocalAppData%\Programs\Python\Python312\python.exe"
        "%LocalAppData%\Programs\Python\Python311\python.exe"
        "C:\Program Files\Python313\python.exe"
        "C:\Program Files\Python312\python.exe"
    ) do (
        if not defined PYTHON_EXE (
            if exist %%~D set "PYTHON_EXE=%%~D"
        )
    )
)

if not defined PYTHON_EXE (
    echo [INFO] Python was not found. Installing Python 3.13 via winget...
    where winget >nul 2>&1
    if %errorlevel%==0 (
        winget install -e --id Python.Python.3.13 --silent --accept-package-agreements --accept-source-agreements
        set "PATH=%LocalAppData%\Programs\Python\Python313;%LocalAppData%\Programs\Python\Python313\Scripts;%PATH%"
        if exist "%LocalAppData%\Programs\Python\Python313\python.exe" (
            set "PYTHON_EXE=%LocalAppData%\Programs\Python\Python313\python.exe"
        )
    )
)

if not defined PYTHON_EXE (
    set "PY_URL=https://www.python.org/ftp/python/3.13.14/python-3.13.14-amd64.exe"
    set "PY_INSTALLER=%TEMP%\python-3.13.14-amd64.exe"
    echo [INFO] Downloading Python 3.13 installer...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "try { Invoke-WebRequest -Uri '%PY_URL%' -OutFile '%PY_INSTALLER%' -UseBasicParsing } catch { Write-Host $_.Exception.Message }"
    if exist "%PY_INSTALLER%" (
        echo [INFO] Installing Python silently...
        "%PY_INSTALLER%" /quiet InstallAllUsers=0 PrependPath=1 Include_test=0 Include_pip=1 Shortcuts=0
        del /f /q "%PY_INSTALLER%" >nul 2>&1
        set "PATH=%LocalAppData%\Programs\Python\Python313;%LocalAppData%\Programs\Python\Python313\Scripts;%PATH%"
        if exist "%LocalAppData%\Programs\Python\Python313\python.exe" (
            set "PYTHON_EXE=%LocalAppData%\Programs\Python\Python313\python.exe"
        )
    )
)

if not defined PYTHON_EXE (
    echo [ERROR] Python could not be found or installed.
    echo Please install Python 3.10+ manually and run this script again.
    pause
    cmd /k
)

echo [OK] Python executable: "%PYTHON_EXE%"
"%PYTHON_EXE%" --version

:: 2. Ensure core directories exist
if not exist "%AppData%\DevRoom\models" mkdir "%AppData%\DevRoom\models" >nul 2>&1
if not exist "%AppData%\DevRoom\logs" mkdir "%AppData%\DevRoom\logs" >nul 2>&1

:: 3. Check PySide6 / QtCore DLL loading; repair VC++ Redistributable & PySide6 if broken
echo.
echo [INFO] Checking Qt / PySide6 runtime integrity...
"%PYTHON_EXE%" -c "from PySide6.QtCore import Qt; from PySide6.QtWidgets import QApplication" >nul 2>&1
if %errorlevel% neq 0 (
    echo [WARN] PySide6 failed to import ^(often caused by missing VC++ Redistributable or incomplete PySide6 install^).
    echo [INFO] Checking / installing Microsoft Visual C++ Redistributable ^(x64^)...
    where winget >nul 2>&1
    if %errorlevel%==0 (
        winget install -e --id Microsoft.VCRedist.2015+.x64 --silent --accept-package-agreements --accept-source-agreements
    )
    set "VCREDIST_URL=https://aka.ms/vs/17/release/vc_redist.x64.exe"
    set "VCREDIST_EXE=%TEMP%\vc_redist.x64.exe"
    "%PYTHON_EXE%" -c "import ctypes; ctypes.WinDLL('vcruntime140_1.dll')" >nul 2>&1
    if %errorlevel% neq 0 (
        echo [INFO] Downloading and installing VC++ 2015-2022 Redistributable ^(x64^)...
        powershell -NoProfile -ExecutionPolicy Bypass -Command "try { Invoke-WebRequest -Uri '%VCREDIST_URL%' -OutFile '%VCREDIST_EXE%' -UseBasicParsing } catch { Write-Host $_.Exception.Message }"
        if exist "%VCREDIST_EXE%" (
            "%VCREDIST_EXE%" /install /passive /norestart
            del /f /q "%VCREDIST_EXE%" >nul 2>&1
        )
    )

    echo [INFO] Reinstalling PySide6 cleanly...
    "%PYTHON_EXE%" -m pip uninstall -y PySide6 PySide6-Essentials PySide6-Addons shiboken6 >nul 2>&1
    "%PYTHON_EXE%" -m pip install --no-cache-dir --upgrade PySide6

    echo [INFO] Re-verifying PySide6 import...
    "%PYTHON_EXE%" -c "from PySide6.QtCore import Qt; from PySide6.QtWidgets import QApplication"
    if %errorlevel% neq 0 (
        echo [ERROR] PySide6 still fails to load after repair attempt.
        pause
        cmd /k
    )
)
echo [OK] PySide6 is healthy.

:: 4. Ensure key project packages from requirements.txt are available without breaking existing ones
if exist "%PROJECT_ROOT%requirements.txt" (
    "%PYTHON_EXE%" -c "import requests, numpy, pygments, pydantic, psutil, pytest" >nul 2>&1
    if %errorlevel% neq 0 (
        echo [INFO] Installing missing packages from requirements.txt...
        "%PYTHON_EXE%" -m pip install --upgrade -r "%PROJECT_ROOT%requirements.txt"
    )
)

:: 5. Launch DevRoom
echo.
echo ====================================================================
echo   [LAUNCH] Starting DevRoom...
echo ====================================================================
echo.
"%PYTHON_EXE%" "%PROJECT_ROOT%main.py"
set "APP_EXIT=%errorlevel%"

echo.
echo [INFO] DevRoom exited with code %APP_EXIT%.
pause
cmd /k
