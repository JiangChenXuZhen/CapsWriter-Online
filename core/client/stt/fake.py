# coding: utf-8
"""
FakeBackend：返回固定文本，用于离线测试整条流水线（录音 → 后处理 → 输出）

在 config_client.py 里把 stt_backend 设为 'fake'，或在测试里直接实例化。
"""

from __future__ import annotations

import asyncio
import time
from typing import Callable, List, Optional

from .base import SttResult
from .errors import SttError
from .options import SttOptions
from .parse import WordInfo


class FakeLiveSession:
    """假的流式会话：吃掉音频，松手后返回固定文本"""

    def __init__(self, backend: 'FakeBackend', opts: SttOptions):
        self.backend = backend
        self.opts = opts
        # 会话开启时就固定文本与延迟，之后改 backend 不影响已开的会话（模拟「按下时建立会话」）
        self.text = backend.text
        self.delay = backend.live_delay if backend.live_delay is not None else backend.delay
        self.on_interim: Optional[Callable[[str], None]] = None
        self.pushed = 0
        self.aborted = False

    def push(self, pcm16: bytes) -> None:
        self.pushed += len(pcm16)

    async def finish(self) -> SttResult:
        t = time.time()
        await asyncio.sleep(self.delay)
        if self.backend.live_error is not None:
            raise self.backend.live_error
        now = time.time()
        return SttResult(text=self.text, words=list(self.backend.words),
                         time_submit=t, time_first_byte=now, time_complete=now, backend='fake-live')

    def abort(self) -> None:
        self.aborted = True


class FakeBackend:
    """返回固定文本的后端"""

    name = 'fake'

    def __init__(self, text: str = '这是一段假的识别结果，Hello World。', *, delay: float = 0.05,
                 words: Optional[List[WordInfo]] = None,
                 error: Optional[SttError] = None, live_error: Optional[SttError] = None,
                 live: bool = True, live_delay: Optional[float] = None):
        self.text = text
        self.delay = delay
        self.live_delay = live_delay    # 流式 finish() 的耗时；None 则与 delay 相同
        self.words = words or []
        self.error = error              # transcribe() 抛出的异常
        self.live_error = live_error    # 流式 finish() 抛出的异常
        self.live = live
        self.calls: list = []           # 记录 transcribe 调用，供测试断言

    async def transcribe(self, audio: bytes, mime: str, opts: SttOptions, *,
                         max_rate_limit_wait: float = 5.0, timeout: Optional[float] = None,
                         audio_seconds: float = 0.0) -> SttResult:
        self.calls.append((len(audio), mime, opts))
        t = time.time()
        await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        now = time.time()
        return SttResult(text=self.text, words=list(self.words),
                         time_submit=t, time_first_byte=now, time_complete=now, backend='fake-sync')

    def open_live(self, opts: SttOptions):
        return FakeLiveSession(self, opts) if self.live else None

    async def warmup(self) -> None:
        return None

    async def aclose(self) -> None:
        return None
