@echo off
setlocal
cd /d "%~dp0"
if not defined CTL_PORT set CTL_PORT=8030
if not defined PYTHON set PYTHON=python
echo controller: http://127.0.0.1:%CTL_PORT%/
echo stage:      http://127.0.0.1:%CTL_PORT%/stage
"%PYTHON%" -m ctl.main --port %CTL_PORT%
