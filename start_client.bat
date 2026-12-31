@echo off
rem 打开图形界面（无黑窗口）。把音视频文件拖到本文件上，会在界面里转录成字幕
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" start_client.py %*
) else (
    start "" pythonw start_client.py %*
)
