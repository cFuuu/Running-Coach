@echo off
rem Export the offline dashboard (HTML) to a folder, e.g. an iCloud Drive folder.
rem Keep this file ASCII-only: cmd.exe parses it in the console codepage (cp950).
rem
rem Usage (from the project root):
rem     scripts\export_offline                         default folder
rem     scripts\export_offline D:\some\folder          custom folder
rem     scripts\export_offline --detail-months 12      default folder, 12 months of detail
rem     scripts\export_offline D:\some\folder --detail-months 12
rem     scripts\export_offline --deploy                also deploy to the Cloudflare Worker
rem If the first argument does not start with "-", it is the destination folder;
rem --deploy is handled here; everything else is passed through to
rem build_dashboard_offline.py.
rem
rem --deploy copies the newest output\offline\dashboard_offline_*.html to
rem RC_CF_PUBLISH_DIR\index.html and runs "cf deploy ." there. The folder must
rem already be set up with "cf init ." and protected by Cloudflare Access
rem (see the publish-html-cloudflare steps). Do not combine with --out.
rem After deploying it opens https://<worker>.<subdomain>.workers.dev/ without
rem signing in and fails unless it is redirected to the Cloudflare Access login.
rem
rem Required for --deploy (account-level, shared by all projects; not in .env):
rem     CF_WORKERS_SUBDOMAIN  workers.dev subdomain of the Cloudflare account
rem                           (set once with: setx CF_WORKERS_SUBDOMAIN <subdomain>)
rem
rem Overridable env vars:
rem     RC_PYTHON             python.exe of the uv venv (create it with: uv sync)
rem                           (default <project root>\.venv\Scripts\python.exe)
rem     RC_DB_PATH            SQLite database (default output\running_coach.db)
rem     RC_OFFLINE_EXPORT_DIR default destination folder
rem                           (default %USERPROFILE%\iCloudDrive\HTML-decode)
rem     RC_CF_PUBLISH_DIR     Cloudflare publish folder for --deploy
rem                           (default publish\rc-dash)
rem     RC_CF_WORKER_NAME     Worker name used for the Access check
rem                           (default the publish folder name)

setlocal
cd /d "%~dp0.."

if not defined RC_PYTHON set "RC_PYTHON=%CD%\.venv\Scripts\python.exe"
if not defined RC_DB_PATH set "RC_DB_PATH=output\running_coach.db"
if not defined RC_OFFLINE_EXPORT_DIR set "RC_OFFLINE_EXPORT_DIR=%USERPROFILE%\iCloudDrive\HTML-decode"
if not defined RC_CF_PUBLISH_DIR set "RC_CF_PUBLISH_DIR=publish\rc-dash"

if not exist "%RC_PYTHON%" (
    echo [error] python of the uv venv not found: %RC_PYTHON%
    echo         Run "uv sync" in the project root, or set RC_PYTHON to its python.exe.
    exit /b 1
)

set "DEST=%RC_OFFLINE_EXPORT_DIR%"
set "FIRST=%~1"
if not defined FIRST goto args
if "%FIRST:~0,1%"=="-" goto args
set "DEST=%~1"
shift

:args
set "EXTRA="
set "DEPLOY="
:loop
if "%~1"=="" goto run
if /i "%~1"=="--deploy" (
    set "DEPLOY=1"
) else (
    set "EXTRA=%EXTRA% %1"
)
shift
goto loop

:run
if defined DEPLOY if not exist "%RC_CF_PUBLISH_DIR%\cloudflare.config.ts" (
    echo [error] Cloudflare publish folder not set up: %RC_CF_PUBLISH_DIR%
    echo         Run "cf init ." in it first, or set RC_CF_PUBLISH_DIR.
    exit /b 1
)
if defined DEPLOY if not defined CF_WORKERS_SUBDOMAIN (
    echo [error] CF_WORKERS_SUBDOMAIN is not set.
    echo         Run: setx CF_WORKERS_SUBDOMAIN ^<subdomain^>
    echo         then open a new terminal and run this again.
    exit /b 1
)
if defined DEPLOY if not defined RC_CF_WORKER_NAME (
    for %%I in ("%RC_CF_PUBLISH_DIR%") do set "RC_CF_WORKER_NAME=%%~nxI"
)
if not exist "%DEST%" mkdir "%DEST%"
"%RC_PYTHON%" scripts\build_dashboard_offline.py --db-path "%RC_DB_PATH%" --copy-to "%DEST%" --dated%EXTRA%
if errorlevel 1 exit /b %errorlevel%
if not defined DEPLOY exit /b 0

set "LATEST="
for /f "delims=" %%F in ('dir /b /o-d "output\offline\dashboard_offline_*.html" 2^>nul') do (
    if not defined LATEST set "LATEST=%%F"
)
if not defined LATEST (
    echo [error] no output\offline\dashboard_offline_*.html to deploy
    exit /b 1
)
copy /y "output\offline\%LATEST%" "%RC_CF_PUBLISH_DIR%\index.html" >nul || exit /b 1
echo Deploying %LATEST% from %RC_CF_PUBLISH_DIR% ...
pushd "%RC_CF_PUBLISH_DIR%"
call cf deploy .
set "RC_DEPLOY_ERR=%errorlevel%"
popd
if not "%RC_DEPLOY_ERR%"=="0" exit /b %RC_DEPLOY_ERR%

rem Without signing in, the Worker must redirect to the Access login page;
rem otherwise the health data is public.
set "RC_CF_URL=https://%RC_CF_WORKER_NAME%.%CF_WORKERS_SUBDOMAIN%.workers.dev/"
curl -s -o nul -w "%%{redirect_url}" "%RC_CF_URL%" | findstr /i /c:".cloudflareaccess.com/cdn-cgi/access/login/" >nul
if errorlevel 1 (
    echo [error] %RC_CF_URL% is NOT behind Cloudflare Access.
    echo         Re-enable Access on the Worker now; the page may be public.
    exit /b 1
)
echo Access check OK: %RC_CF_URL% redirects to the Access login.
exit /b 0
