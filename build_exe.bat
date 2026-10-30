@echo off
chcp 65001 >nul
title 打包 EXE - 跨境电商物流轨迹跟踪与异常诊断桌面端
setlocal

set "APP_DIR=%~dp0"
set "PYTHON=D:\Tools\Python312\python.exe"
if not exist "%PYTHON%" set "PYTHON=python"

cd /d "%APP_DIR%"

echo [1/3] 打包前自检（pytest + 界面冒烟测试）...
"%PYTHON%" -m pytest tests -q -p no:cacheprovider
if errorlevel 1 (
    echo.
    echo [错误] 自检未通过，已中止打包。请先修复测试失败再打包。
    pause
    exit /b 1
)

echo [2/3] 清理旧的打包产物 ...
if exist "%APP_DIR%dist" rmdir /S /Q "%APP_DIR%dist"
if exist "%APP_DIR%build" rmdir /S /Q "%APP_DIR%build"
if exist "%APP_DIR%物流轨迹跟踪与异常诊断.spec" del /Q "%APP_DIR%物流轨迹跟踪与异常诊断.spec"

echo [3/3] 正在打包（首次约需 1-3 分钟，请勿修改源码）...
"%PYTHON%" -m PyInstaller --noconfirm --clean --windowed ^
    --name 物流轨迹跟踪与异常诊断 ^
    --distpath "%APP_DIR%dist" --workpath "%APP_DIR%build" ^
    --collect-submodules app ^
    --hidden-import matplotlib.backends.backend_qtagg ^
    --hidden-import openpyxl ^
    main.py

if errorlevel 1 (
    echo.
    echo [错误] 打包失败，请查看上方日志。
    pause
    exit /b 1
)

echo.
echo 打包完成：%APP_DIR%dist\物流轨迹跟踪与异常诊断\物流轨迹跟踪与异常诊断.exe
pause
