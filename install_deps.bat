@echo off
chcp 65001 >nul
title 安装依赖 - 跨境电商物流轨迹跟踪与异常诊断桌面端
setlocal

set "APP_DIR=%~dp0"
set "PYTHON=D:\Tools\Python312\python.exe"
set "PIP_CACHE=D:\Tools\pip-cache"

if not exist "%PYTHON%" set "PYTHON=python"

if not exist "%PIP_CACHE%" mkdir "%PIP_CACHE%"

echo [1/2] 升级 pip ...
"%PYTHON%" -m pip install --cache-dir "%PIP_CACHE%" -i https://mirrors.cloud.tencent.com/pypi/simple/ --upgrade pip
if errorlevel 1 goto :fail

echo [2/2] 安装项目依赖 ...
"%PYTHON%" -m pip install --cache-dir "%PIP_CACHE%" -i https://mirrors.cloud.tencent.com/pypi/simple/ -r "%APP_DIR%requirements.txt"
if errorlevel 1 goto :fail

echo.
echo 依赖安装完成，运行 run.bat 启动程序。
pause
exit /b 0

:fail
echo.
echo [错误] 依赖安装失败，请检查网络或改用官方源：pip install -r requirements.txt
pause
exit /b 1
