@echo off
rem Registre factures. Commands: setup, check, serve, run, test, regenerate, adduser NAME [admin]
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
    py -3 -m app %*
) else (
    python -m app %*
)
exit /b %errorlevel%
