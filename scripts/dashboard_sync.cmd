@echo off
rem Sync Garmin data first, then start the Running Coach dashboard.
rem Use scripts\dashboard instead when you want the dashboard up immediately.
rem Keep this file ASCII-only: cmd.exe parses it in the console codepage (cp950),
rem and UTF-8 Chinese breaks line parsing.
rem
rem Usage (from the project root):
rem     scripts\dashboard_sync                  sync, then start (LAN-reachable, port 8000)
rem     scripts\dashboard_sync --host 127.0.0.1 --no-browser
rem All args go to scripts\dashboard (i.e. api.app), not to the sync.
rem
rem The sync resolves its own range from the database (last sync + 3 days
rem overlap) and skips the confirmation prompt (--yes). If it fails (expired
rem token, rate limit, no network), a warning is shown and the dashboard still
rem starts. An expired token is never refreshed with the password here: run
rem   .venv\Scripts\python.exe -m src.main.python.services.garmin_auth login
rem yourself.
rem
rem Overridable env vars (same as scripts\dashboard):
rem     RC_PYTHON   python.exe of the uv venv (default <project root>\.venv\Scripts\python.exe)
rem     RC_DB_PATH  SQLite database (default output\running_coach.db)

setlocal
cd /d "%~dp0.."

if not defined RC_PYTHON set "RC_PYTHON=%CD%\.venv\Scripts\python.exe"
if not defined RC_DB_PATH set "RC_DB_PATH=output\running_coach.db"

if not exist "%RC_PYTHON%" (
    echo [error] python of the uv venv not found: %RC_PYTHON%
    echo         Run "uv sync" in the project root, or set RC_PYTHON to its python.exe.
    exit /b 1
)

echo [i] Syncing Garmin data before starting the dashboard...
"%RC_PYTHON%" -m src.main.python.services.garmin_sync_runner --db-path "%RC_DB_PATH%" --yes
if errorlevel 1 (
    echo [warn] Garmin sync failed, see the message above. Starting the dashboard anyway.
)

call "%~dp0dashboard.cmd" %*
exit /b %errorlevel%
