@echo off
setlocal enabledelayedexpansion
title U校园自动刷课
cd /d "%~dp0"

set "LOGDIR=%~dp0日志"
if not exist "%LOGDIR%" mkdir "%LOGDIR%" >nul 2>nul
set "STARTLOG=%LOGDIR%\启动.log"

echo. >> "%STARTLOG%"
echo ================================================== >> "%STARTLOG%"
echo [%DATE% %TIME%] 启动 >> "%STARTLOG%"
echo 工作目录：%CD% >> "%STARTLOG%"

rem ---- 找 Python：优先真实安装，避开 Microsoft Store 的占位程序 ----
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
    echo [错误] 没有找到可用的 Python。
    echo 请到 https://www.python.org/downloads/ 安装 Python 3.9 或更高版本，
    echo 安装第一屏务必勾选 "Add python.exe to PATH"。
    echo 没有找到 Python >> "%STARTLOG%"
    echo.
    pause
    exit /b 1
)
echo Python：%PY% >> "%STARTLOG%"

"%PY%" -c "import sys; print(sys.version)" >> "%STARTLOG%" 2>&1
if errorlevel 1 (
    echo [错误] Python 无法运行：%PY%
    echo Python 无法运行 >> "%STARTLOG%"
    pause
    exit /b 1
)

rem ---- 依赖 ----
"%PY%" -c "import requests, websocket" >nul 2>nul
if errorlevel 1 (
    echo [提示] 首次运行，正在安装依赖 requests / websocket-client……
    echo 缺少 Python 依赖，正在安装 >> "%STARTLOG%"
    "%PY%" -m pip install --disable-pip-version-check -r "%~dp0requirements.txt" >> "%STARTLOG%" 2>&1
    "%PY%" -c "import requests, websocket" >nul 2>nul
    if errorlevel 1 (
        echo.
        echo [错误] 依赖安装失败。请手动执行：
        echo     "%PY%" -m pip install -r requirements.txt
        echo 依赖安装失败 >> "%STARTLOG%"
        pause
        exit /b 1
    )
)

rem ---- 启动界面（输出同时写进 日志\启动.log） ----
echo ---- 启动 gui.py ---- >> "%STARTLOG%"
"%PY%" gui.py >> "%STARTLOG%" 2>&1
set "CODE=%ERRORLEVEL%"
echo 退出代码：%CODE% >> "%STARTLOG%"
if not "%CODE%"=="0" (
    echo.
    echo [错误] 程序异常退出（代码 %CODE%）。
    echo 详细原因已写入：日志\启动.log
    echo 也可以运行： 启动诊断.bat
    pause
)
endlocal