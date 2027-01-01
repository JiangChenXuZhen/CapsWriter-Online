# coding: utf-8
"""
客户端 UI 门面模块

在导入此模块时，自动将客户端 logger 注入通用 UI 模块，并重新导出 Toast 与托盘组件。
"""

from .. import logger
import core.ui

core.ui.set_ui_logger(logger)

from core.client.ui.tips import TipsDisplay
from core.ui import (
    toast,
    toast_stream,
    ToastMessage,
    ToastMessageManager,
    enable_min_to_tray,
    stop_tray,
)

__all__ = [
    'logger',
    'TipsDisplay',
    'toast',
    'toast_stream',
    'ToastMessage',
    'ToastMessageManager',
    'enable_min_to_tray',
    'stop_tray',
]
