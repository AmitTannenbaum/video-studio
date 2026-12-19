@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Video Studio
if not exist ".venv\Scripts\python.exe" (
  echo  Not installed yet - running install.bat first...
  call install.bat
)
.venv\Scripts\python.exe -m studio
pause
