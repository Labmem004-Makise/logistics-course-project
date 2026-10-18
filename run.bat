@echo off
chcp 65001 >nul
title 跨境电商物流轨迹跟踪与异常诊断桌面端
setlocal

rem ---------------------------------------------------------------
rem 一键启动脚本
rem 优先使用 D:\Tools\Python312\python.exe，找不到时回退到系统 python
rem ---------------------------------------------------------------
set "APP_DIR=%~dp0"
set "APP_NAME=跨境电商物流轨迹跟踪与异常诊断桌面端"
set "PYTHON=D:\Tools\Python312\python.exe"

if not exist "%PYTHON%" (
    set "PYTHON=python"
    where python >nul 2>nul
    if errorlevel 1 (
        echo [错误] 未找到 Python 解释器。
        echo 请先执行 install_deps.bat 或安装 Python 3.10+ 并勾选 "Add to PATH"。
        pause
        exit /b 1
    )
)

cd /d "%APP_DIR%"
echo 正在启动：%APP_NAME%
"%PYTHON%" "%APP_DIR%main.py" %*
if errorlevel 1 (
    echo.
    echo [提示] 程序异常退出，请检查上方错误信息。
)
endlocal
