@echo off
chcp 65001 >nul
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0我要下载视频.ps1"
set "PIPELINE_EXIT=%ERRORLEVEL%"
echo.
if not "%PIPELINE_EXIT%"=="0" echo 任务未完成，退出码：%PIPELINE_EXIT%
pause
exit /b %PIPELINE_EXIT%
