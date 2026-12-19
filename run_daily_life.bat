@echo off
setlocal EnableExtensions
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

set "PY_CMD="
if exist "%ROOT%\bin\win-x64\python\python.exe" (
    set "PY_CMD="%ROOT%\bin\win-x64\python\python.exe""
) else (
    py -3 --version >nul 2>&1
    if not errorlevel 1 (
        set "PY_CMD=py -3"
    ) else (
        python --version >nul 2>&1
        if not errorlevel 1 (
            set "PY_CMD=python"
        ) else (
            python3 --version >nul 2>&1
            if not errorlevel 1 (
                set "PY_CMD=python3"
            )
        )
    )
)

if "%PY_CMD%"=="" (
    echo [ERROR] Python 3 tidak ditemukan.
    echo Gunakan installer EverydAI-Setup.exe atau install Python 3.10+ dari python.org.
    pause
    exit /b 1
)

echo ========================================================
echo   EverydAI - Mode: DAILY LIFE (Offline AI Assistant)
echo   Browser akan terbuka otomatis ke http://127.0.0.1:3000
echo ========================================================
%PY_CMD% "%ROOT%\app.py" --profile daily_life --open-browser %*
set "EXIT_CODE=%ERRORLEVEL%"

if not "%EXIT_CODE%"=="0" (
    echo.
    echo [ERROR] EverydAI berhenti dengan kode keluar %EXIT_CODE%.
    pause
)
exit /b %EXIT_CODE%
