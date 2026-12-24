@echo off
setlocal
call "%~dp0Start-DigiLive-Controller.cmd" --stop
exit /b %errorlevel%
