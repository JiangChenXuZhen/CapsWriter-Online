# coding: utf-8
"""
进程内事件总线

识别流水线（事件循环线程）把「状态变化」发布出来，界面等订阅者按需消费。
回调在发布者所在的线程里同步执行，所以订阅者必须自己做线程切换（界面用 UiBridge.post）；
回调抛出的异常只记日志，不会影响识别流水线。

事件一览：
    recording   active: bool                         开始 / 结束录音
    interim     text: str                            Live 边说边出的临时识别文本（会被后续文本整体替换）
    result      text, raw_text, backend, fallback,   一条识别结果已上屏
                duration, latency, ts
    error       message: str                         识别 / 预热出错（已是可展示的中文）
    status      ready: bool, error: str              云端预热 / Key 验证结果
    usage                                            用量统计有更新
    file        file: str, stage: str, done: int,    文件转录进度；stage ∈ queued/extract/chunks/done/failed
                total: int, message: str, outputs: list
"""

from __future__ import annotations

import threading
from collections import defaultdict
from typing import Callable, Dict, List

from . import logger


class EventBus:
    """极简发布 / 订阅"""

    def __init__(self) -> None:
        self._subs: Dict[str, List[Callable]] = defaultdict(list)
        self._lock = threading.Lock()

    def subscribe(self, name: str, callback: Callable[..., None]) -> Callable[[], None]:
        """订阅事件，返回取消订阅的函数"""
        with self._lock:
            self._subs[name].append(callback)

        def unsubscribe() -> None:
            with self._lock:
                if callback in self._subs[name]:
                    self._subs[name].remove(callback)

        return unsubscribe

    def emit(self, name: str, **data) -> None:
        with self._lock:
            callbacks = list(self._subs.get(name, ()))
        for cb in callbacks:
            try:
                cb(**data)
            except Exception as e:      # noqa: BLE001 — 订阅者的问题不能拖垮识别流水线
                logger.debug(f"事件 {name} 的订阅者出错: {e}")


bus = EventBus()
