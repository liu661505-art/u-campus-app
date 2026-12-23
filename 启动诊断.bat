@echo off
setlocal enabledelayedexpansion
title U校园自动刷课 - 诊断
cd /d "%~dp0"

set "PY="
for %%P in (python.exe) do (
    for /f "delims=" %%L in ('where %%P 2^>nul') do (
        set "CAND=%%L"
        echo !CAND! | find /i "WindowsApps" >nul
        if errorlevel 1 if not defined PY set "PY=!CAND!"
    )
)
if not defined PY (
    for /f "delims=" %%L in ('where py.exe 2^>nul') do (
        if not defined PY set "PY=%%L -3"
    )
)
if not defined PY (
    echo [错误] 没有找到可用的 Python，请先安装并勾选 Add python.exe to PATH。
    pause
    exit /b 1
)

"%PY%" tools\doctor.py
echo.
pause
endlocal