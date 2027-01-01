# coding: utf-8
"""
WebView2 桌面界面（路线 C：pywebview EdgeChromium + Fluent 2 / Material 3 Expressive 前端）

复用全部既有听写核心（ClientController / events.bus / HistoryStore / history_retry /
UsageTracker / settings / autostart / win32_utils），零重写听写流水线。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import List, Optional

from .api import WebApi
from .host import WebWindow, resolve_dist_dir, run_webui

__all__ = ['WebApi', 'WebWindow', 'resolve_dist_dir', 'run_webui']
