@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set REDIS_HOME=D:\NoSQL\redis
set PY=.venv\Scripts\python.exe

echo ============================================================
echo   Redis Chatroom - one click start
echo ============================================================

if not exist "%PY%" (
    echo [!] venv not found. Run first:
    echo     python -m venv .venv
    echo     .venv\Scripts\pip install -r requirements.txt
    pause
    exit /b 1
)

rem ---- 1) make sure Redis is up ----
"%REDIS_HOME%\redis-cli.exe" ping >nul 2>&1
if errorlevel 1 (
    echo [*] Redis not running, starting %REDIS_HOME%\redis-server.exe ...
    start "redis" /min "%REDIS_HOME%\redis-server.exe" "%REDIS_HOME%\redis.windows.conf"
    timeout /t 2 >nul
    "%REDIS_HOME%\redis-cli.exe" ping >nul 2>&1
    if errorlevel 1 (
        echo [!] Redis failed to start. Check %REDIS_HOME%
        pause
        exit /b 1
    )
) else (
    echo [*] Redis already running on 6379
)

rem ---- 2) start Flask ----
echo [*] starting Flask on http://127.0.0.1:5000
start "" http://127.0.0.1:5000
"%PY%" app.py

endlocal
