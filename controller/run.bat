@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"
if not defined CTL_PORT set CTL_PORT=8030

rem ---- locate a working Python (the one on PATH is often a Store stub) ----
if defined PYTHON (
    "%PYTHON%" -c "import sys" >nul 2>&1 && goto :run
)
set "PYTHON="

rem 1) bundled portable python next to this script
if exist "%~dp0python\python.exe" set "PYTHON=%~dp0python\python.exe"
if defined PYTHON goto :check

rem 2) py launcher
where py >nul 2>&1 && set "PYTHON=py"
if defined PYTHON goto :check

rem 3) python on PATH, skipping the WindowsApps stub
for /f "delims=" %%P in ('where python 2^>nul') do (
    echo %%P | findstr /i "WindowsApps" >nul
    if errorlevel 1 (
        set "PYTHON=%%P"
        goto :check
    )
)

rem 4) common install locations
for %%D in (
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python310\python.exe"
    "C:\Python313\python.exe"
    "C:\Python312\python.exe"
    "C:\Python311\python.exe"
    "C:\Python310\python.exe"
    "%USERPROFILE%\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"
) do (
    if exist %%D (
        set "PYTHON=%%~D"
        goto :check
    )
)

:check
if not defined PYTHON goto :nopython
"%PYTHON%" -c "import sys" >nul 2>&1 || goto :nopython

:run
echo.
echo   controller: http://127.0.0.1:%CTL_PORT%/
echo   stage:      http://127.0.0.1:%CTL_PORT%/stage
echo.
echo   Python: %PYTHON%
echo   Close this window to stop the server.
echo.
"%PYTHON%" -m ctl.main --port %CTL_PORT%
echo.
echo   [server stopped] exit code %errorlevel%
pause
goto :end

:nopython
echo.
echo   [ERROR] No usable Python found.
echo.
echo   The "python" command on this machine is a Microsoft Store stub
echo   and cannot run programs. Fix it with any ONE of these:
echo.
echo     1) Install Python 3.10+ from https://www.python.org/downloads/
echo        Tick "Add python.exe to PATH" during setup.
echo.
echo     2) Unzip a portable Python into this folder so that
echo        controller\python\python.exe exists.
echo.
echo     3) Point to it manually, then run this file again:
echo        set PYTHON=C:\path\to\python.exe
echo.
pause
goto :end

:end
endlocal
