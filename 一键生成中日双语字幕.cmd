@echo off
chcp 65001 >nul
setlocal
title JpAi - Batch Bilingual Subtitles
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PY=C:\Users\14579\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "%~dp0src\jpai_batch.py" --format bilingual %*
set "RC=%ERRORLEVEL%"
echo.
pause
exit /b %RC%
