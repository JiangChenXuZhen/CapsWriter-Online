@echo off
chcp 65001 >nul
rem 控制台模式（不开界面，日志直接打印在这个窗口里，排查问题用）；也可以拖入音视频文件转录
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" start_client.py --no-gui %*
) else (
    python start_client.py --no-gui %*
)
if errorlevel 1 pause
