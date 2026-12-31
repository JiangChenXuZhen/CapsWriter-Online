# coding: utf-8
"""
检测别的 CapsWriter 客户端是否也在运行

旧的离线版（start_client.exe）和本程序监听同一个 CapsLock / 鼠标侧键：两个都开着，按一次键两边都会响应，
文字会上屏两遍。这里只做提示，不去动别人的进程。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import List

# 其他 CapsWriter 客户端的可执行文件名（小写）
OTHER_CLIENT_EXES = {'start_client.exe'}


def find_conflicting_clients(own_dir: Path) -> List[str]:
    """返回正在运行、且不在本程序目录里的其他 CapsWriter 客户端的路径"""
    try:
        import psutil
    except ImportError:
        return []
    own = os.path.normcase(str(Path(own_dir).resolve()))
    found: List[str] = []
    for proc in psutil.process_iter(['name', 'exe']):
        try:
            name = (proc.info.get('name') or '').lower()
            exe = proc.info.get('exe') or ''
            if name in OTHER_CLIENT_EXES and exe and os.path.normcase(str(Path(exe).resolve().parent)) != own:
                found.append(exe)
        except (psutil.Error, OSError):
            continue
    return sorted(set(found))
