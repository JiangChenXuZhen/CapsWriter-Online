# coding: utf-8
"""
图形界面入口（v1.1.0 起统一转发至 WebView2 桌面界面 core.client.webui）
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional


def run_gui(
    base_dir: Path,
    files: Optional[List[Path]] = None,
    minimized: bool = False,
    instance=None,
) -> int:
    """启动 WebView2 桌面图形界面并阻塞到退出"""
    from ..webui import run_webui
    return run_webui(base_dir, files=files, minimized=minimized, instance=instance)


__all__ = ['run_gui']
