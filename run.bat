@echo off
chcp 65001 >nul
cd /d "%~dp0"

set "PYEXE=E:\python3.11\python.exe"
if not exist "%PYEXE%" set "PYEXE=python"

"%PYEXE%" run.py %*
if "%~1"=="" pause
