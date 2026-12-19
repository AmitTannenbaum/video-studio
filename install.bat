@echo off
chcp 65001 >nul
setlocal
set "WAIT=pause"
if /i "%~1"=="/quiet" set "WAIT=type nul"
cd /d "%~dp0"
title Video Studio - install

echo.
echo  === Video Studio: one-time install ===
echo  Everything is installed inside this folder. Nothing is sent anywhere.
echo.

rem -- uv brings its own Python, so nothing else has to be installed first
where uv >nul 2>nul
if errorlevel 1 (
  if exist "%USERPROFILE%\.local\bin\uv.exe" (
    set "PATH=%USERPROFILE%\.local\bin;%PATH%"
  ) else (
    echo  [1/4] Installing uv ^(Python manager^)...
    powershell -NoProfile -ExecutionPolicy ByPass -Command "irm https://astral.sh/uv/install.ps1 | iex"
    set "PATH=%USERPROFILE%\.local\bin;%PATH%"
  )
)
where uv >nul 2>nul
if errorlevel 1 (
  echo  Could not install uv. Check the internet connection and run install.bat again.
  %WAIT% & exit /b 1
)

echo  [2/4] Creating Python 3.12 environment...
if not exist ".venv\Scripts\python.exe" (
  uv venv --python 3.12 .venv
  if errorlevel 1 ( echo  Failed to create the environment. & %WAIT% & exit /b 1 )
)

echo  [3/4] Installing libraries...
uv pip install --python .venv\Scripts\python.exe -r requirements.txt onnxruntime-directml
if errorlevel 1 ( echo  Library install failed. & %WAIT% & exit /b 1 )
uv pip install --python .venv\Scripts\python.exe --no-deps "faster-whisper>=1.1"
if errorlevel 1 ( echo  Library install failed. & %WAIT% & exit /b 1 )

echo  [4/4] Downloading face models ^(about 1.1 GB, once^)...
.venv\Scripts\python.exe -m studio.setup_models
if errorlevel 1 ( echo  Model download failed. Run install.bat again to resume. & %WAIT% & exit /b 1 )

echo.
echo  Done. Double-click run.bat to open the studio.
echo.
%WAIT%
