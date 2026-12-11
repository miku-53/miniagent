@echo off
chcp 65001 >nul
cd /d "%~dp0"

rem 优先用 PATH 上的 python；没有就退回 py 启动器
where python >nul 2>nul
if %errorlevel%==0 (
    python run.py %*
) else (
    py -3.11 run.py %*
)

rem 双击运行时（没有参数）停一下，免得窗口一闪而过
if "%~1"=="" pause
