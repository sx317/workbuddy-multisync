@echo off
setlocal
cd /d "%~dp0"
set "PYEXE="
where python >nul 2>nul && set "PYEXE=python"
if not defined PYEXE where py >nul 2>nul && set "PYEXE=py -3"
if not defined PYEXE if exist "D:\python3.13\python.exe" set "PYEXE=D:\python3.13\python.exe"
if not defined PYEXE (
    echo [ERROR] Python 3.10+ not found. Please install Python from https://www.python.org/downloads/windows/
    echo During installation, check "Add python.exe to PATH" and "tcl/tk and IDLE".
    pause
    exit /b 1
)
%PYEXE% "%~dp0tools\setup_local.py" %*
if errorlevel 1 (
    echo.
    echo [FAILED] Setup failed. Please read the error messages above.
) else (
    echo.
    echo [OK] Setup completed.
)
pause
