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
rem
rem Overridable env vars:
rem     RC_PYTHON             python.exe of the uv venv (create it with: uv sync)
rem                           (default <project root>\.venv\Scripts\python.exe)
rem     RC_DB_PATH            SQLite database (default output\running_coach.db)
rem     RC_OFFLINE_EXPORT_DIR default destination folder
rem                           (default %USERPROFILE%\iCloudDrive\HTML-decode)
rem     RC_CF_PUBLISH_DIR     Cloudflare publish folder for --deploy
rem                           (default publish\rc-dash)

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
exit /b %RC_DEPLOY_ERR%
