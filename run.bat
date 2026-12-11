@echo off
chcp 65001 >nul
cd /d "%~dp0"

rem Prefer the python on PATH; fall back to the py launcher.
set "PYEXE=python"
where python >nul 2>nul
if errorlevel 1 set "PYEXE=py -3.11"

%PYEXE% run.py %*
if "%~1"=="" pause