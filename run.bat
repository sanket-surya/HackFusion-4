@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"
title Sutra AI - HackFusion 4.0

echo ========================================================
echo   Sutra AI - Starting Local Server
echo ========================================================

set "DOCKER_BIN=%LOCALAPPDATA%\Programs\DockerDesktop\resources\bin"
if exist "%DOCKER_BIN%\docker.exe" (
    set "PATH=%PATH%;%DOCKER_BIN%"
)
if exist "C:\Program Files\Docker\Docker\resources\bin\docker.exe" (
    set "PATH=%PATH%;C:\Program Files\Docker\Docker\resources\bin"
)

where docker >nul 2>&1
if %ERRORLEVEL%==0 (
    docker info >nul 2>&1
    if !ERRORLEVEL!==0 (
        echo [INFO] Starting Sutra AI via Docker Compose...
        docker compose up -d
        if !ERRORLEVEL! neq 0 (
            echo [ERROR] docker compose up failed.
            pause
            exit /b 1
        )
        echo [INFO] Waiting for http://127.0.0.1:8000/api/health ...
        powershell -NoProfile -Command "$ok=$false; for($i=0;$i -lt 30;$i++){ try { $r=Invoke-WebRequest -Uri 'http://127.0.0.1:8000/api/health' -UseBasicParsing -TimeoutSec 2; if($r.StatusCode -eq 200){ $ok=$true; break } } catch { Start-Sleep -Seconds 1 } }; if(-not $ok){ exit 1 }"
        if !ERRORLEVEL!==0 (
            echo [OK] Sutra AI is live!
            echo   Login  : http://127.0.0.1:8000/login
            echo   Officer: http://127.0.0.1:8000/officer
            echo   Health : http://127.0.0.1:8000/api/health
            echo   Docs   : http://127.0.0.1:8000/docs
            start "" "http://127.0.0.1:8000/login"
            echo.
            echo [TIP] Stop later with: docker compose down
            pause
            exit /b 0
        ) else (
            echo [WARN] Health check timed out. Check logs with: docker compose logs app --tail 40
            pause
            exit /b 1
        )
    ) else (
        echo [WARN] Docker Desktop is not running yet. Falling back to local Python...
    )
) else (
    echo [INFO] Docker CLI not found. Falling back to local Python...
)

if exist ".venv\Scripts\python.exe" (
    echo [INFO] Starting FastAPI directly on http://127.0.0.1:8000 ...
    start "" "http://127.0.0.1:8000/login"
    ".venv\Scripts\python.exe" -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --workers 1
) else (
    echo [ERROR] Neither running Docker Desktop nor .venv\Scripts\python.exe was found.
    pause
    exit /b 1
)
