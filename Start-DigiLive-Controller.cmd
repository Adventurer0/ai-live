@echo off
setlocal
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
if /i "%~1"=="--check" goto check
set "appmode=-Desktop"
if /i "%~1"=="--browser" set "appmode=-Browser"
if /i "%~1"=="--stop" set "appmode=-StopDesktop"
if /i "%~1"=="--tray" set "appmode=-HideDesktop"
if /i "%~1"=="--shortcuts" set "appmode=-Shortcuts"
powershell.exe -NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -File "%~dp0Start-DigiLive-Controller.ps1" %appmode%
if errorlevel 1 (
    pause
    exit /b 1
)
exit /b 0

:check
powershell.exe -NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -File "%~dp0Start-DigiLive-Controller.ps1" -CheckOnly
exit /b %errorlevel%
