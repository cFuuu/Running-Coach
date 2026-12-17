@echo off
rem Start the Running Coach dashboard and sync Garmin data in the background.
rem The dashboard comes up immediately; refresh the page once the sync finishes.
rem Use scripts\dashboard instead when you do not want a sync at startup.
rem Keep this file ASCII-only: cmd.exe parses it in the console codepage (cp950),
rem and UTF-8 Chinese breaks line parsing.
rem
rem Usage (from the project root):
rem     scripts\dashboard_sync                  start + background sync (LAN-reachable, port 7340)
rem     scripts\dashboard_sync --host 127.0.0.1 --no-browser
rem All args go to scripts\dashboard (i.e. api.app), not to the sync.
rem
rem The sync resolves its own range from the database (last sync + 3 days
rem overlap) and skips the confirmation prompt (--yes). Its messages print in
rem this same console, mixed with the server log. If it fails (expired token,
rem rate limit, no network) only that message is shown; the dashboard keeps
rem running. Avoid pressing the dashboard sync button while it is still running.
rem An expired token is never refreshed with the password here: run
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

echo [i] Garmin sync started in the background; refresh the dashboard when it says [OK].
start "garmin-sync" /b "%RC_PYTHON%" -m src.main.python.services.garmin_sync_runner --db-path "%RC_DB_PATH%" --yes

call "%~dp0dashboard.cmd" %*
exit /b %errorlevel%
