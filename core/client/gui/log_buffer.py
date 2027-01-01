# coding: utf-8
"""内存环形日志缓冲器（零 Tk 依赖，供 WebView2 日志页实时消费与全量脱敏）"""

from __future__ import annotations

from collections import deque
import logging
from typing import Callable, Deque, Optional, Tuple


class LogBuffer(logging.Handler):
    """把日志留在内存里（最近 2000 条），全量脱敏后通知界面追加新行"""

    def __init__(self, capacity: int = 2000):
        super().__init__(level=logging.DEBUG)
        self.records: Deque[Tuple[int, str]] = deque(maxlen=capacity)
        self.listener: Optional[Callable[[int, str], None]] = None
        self.setFormatter(logging.Formatter('%(asctime)s.%(msecs)03d %(levelname)-7s %(message)s', '%H:%M:%S'))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            from ..stt.env import redact
            text = redact(self.format(record))
        except Exception:       # noqa: BLE001 — 日志处理器绝不能抛出
            return
        self.records.append((record.levelno, text))
        listener = self.listener
        if listener is not None:
            try:
                listener(record.levelno, text)
            except Exception:       # noqa: BLE001
                pass
