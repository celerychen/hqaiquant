@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"
title HQAIQuant Backend

set "PY=%USERPROFILE%\miniconda3\envs\tdx2026\python.exe"
set "PORT=8888"
set "LOG=%~dp0backend.log"

echo ================================================
echo   HQAIQuant  backend on port %PORT%
echo ================================================
echo.

if not exist "%PY%" (
    echo [ERROR] Python not found:
    echo   %PY%
    echo.
    echo Create the environment first:
    echo   conda create -n tdx2026 python=3.13 -y
    echo   conda activate tdx2026
    echo   pip install -r requirements.txt
    echo.
    pause
    exit /b 1
)

echo Stopping old service on port %PORT% ...
for /f "tokens=5" %%a in ('netstat -ano ^| findstr ":%PORT% " ^| findstr LISTENING') do (
    taskkill /F /PID %%a >nul 2>&1
)

echo Starting backend ...
start "HQAIQuant Backend" /MIN cmd /c ""%PY%" -m uvicorn backend.api.main:app --host 0.0.0.0 --port %PORT% --reload > "%LOG%" 2>&1"

echo Waiting for service ...
set /a cnt=0
:wait
set /a cnt+=1
if !cnt! GTR 30 goto timeout
timeout /t 1 /nobreak >nul
netstat -ano | findstr ":%PORT% " | findstr LISTENING >nul
if errorlevel 1 goto wait

echo.
echo [OK] Backend is running.
echo      Page     : http://localhost:%PORT%
echo      API docs : http://localhost:%PORT%/docs
echo      Log      : %LOG%
echo.
echo The service runs in a minimized window. Close that window to stop it.
echo.
start "" http://localhost:%PORT%
echo This window closes in 5 seconds...
timeout /t 5 /nobreak >nul
exit /b 0

:timeout
echo.
echo [ERROR] Startup timeout. Check log: %LOG%
if exist "%LOG%" type "%LOG%"
pause
exit /b 1
