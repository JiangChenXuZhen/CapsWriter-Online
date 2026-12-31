# coding: utf-8
"""开机自启：写 HKCU\\...\\Run，不需要管理员权限"""

from __future__ import annotations

import sys
from pathlib import Path

RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'
VALUE_NAME = 'CapsWriterOnline'


def command() -> str:
    """开机时执行的命令：打包版是 exe 本身，源码运行则是 pythonw 加 start_client.py；都带 --minimized"""
    if getattr(sys, 'frozen', False):
        return f'"{sys.executable}" --minimized'
    pythonw = Path(sys.executable).with_name('pythonw.exe')
    exe = pythonw if pythonw.exists() else Path(sys.executable)
    script = Path(__file__).resolve().parents[3] / 'start_client.py'
    return f'"{exe}" "{script}" --minimized'


def is_enabled() -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return bool(winreg.QueryValueEx(k, VALUE_NAME)[0])
    except OSError:
        return False


def stored_command() -> str:
    """注册表里当前记的开机命令；没有时返回空串"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return str(winreg.QueryValueEx(k, VALUE_NAME)[0])
    except OSError:
        return ''


def refresh() -> bool:
    """
    已启用开机自启、但注册表里记的还是别的路径（比如整个文件夹搬过家）时，改写成当前程序。

    返回是否改写过。没启用时什么都不做，不会把用户关掉的开机自启又打开。
    """
    if not is_enabled():
        return False
    if stored_command() == command():
        return False
    set_enabled(True)
    return True


def set_enabled(enabled: bool) -> None:
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if enabled:
            winreg.SetValueEx(k, VALUE_NAME, 0, winreg.REG_SZ, command())
        else:
            try:
                winreg.DeleteValue(k, VALUE_NAME)
            except FileNotFoundError:
                pass
