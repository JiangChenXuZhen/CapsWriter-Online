# coding: utf-8
"""
跨线程调用界面

Tk 控件只能在创建它的线程里操作。识别在别的线程里跑、托盘回调也在别的线程，
它们要改界面时统一 post() 一个函数进来，由界面线程每 40ms 取出执行。
"""

from __future__ import annotations

import queue
import tkinter as tk
from typing import Any, Callable

from .. import logger

POLL_MS = 40
MAX_PER_TICK = 100


class UiBridge:
    def __init__(self, root: tk.Misc):
        self._root = root
        self._queue: queue.Queue = queue.Queue()
        self._closed = False
        root.after(POLL_MS, self._poll)

    def post(self, fn: Callable[..., Any], *args, **kwargs) -> None:
        """任意线程可调用；fn 会在界面线程执行"""
        if not self._closed:
            self._queue.put((fn, args, kwargs))

    def close(self) -> None:
        self._closed = True

    def _poll(self) -> None:
        for _ in range(MAX_PER_TICK):
            try:
                fn, args, kwargs = self._queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn(*args, **kwargs)
            except Exception as e:      # noqa: BLE001 — 单个回调出错不能停掉整个界面
                logger.error(f"界面回调出错: {e}", exc_info=True)
        if not self._closed:
            try:
                self._root.after(POLL_MS, self._poll)
            except tk.TclError:
                pass        # 窗口已销毁
