# coding: utf-8
"""
Gemini 3.5 Transcribe Live 端点（WebSocket，经 google-genai SDK）

阶段 0 实测结论：
  - 按住说话用「手动活动检测」：关闭 automatic_activity_detection，按下 activity_start，
    松手 activity_end。整句只出一条定稿，中间停顿不会被服务端 VAD 提前切开；
    松手到定稿约 0.5s。（audio_stream_end 搭配服务端 VAD 时，停顿会拆成多条定稿）
  - 事件：interim_input_transcription（临时，会被覆盖）→ input_transcription（定稿）→ generation_complete
  - 建连约 1.1~1.3s；按下时就开始建连，建连期间的音频先缓存，连上后补发
  - 单会话最长 10 分钟
"""

from __future__ import annotations

import asyncio
import time
from contextlib import AsyncExitStack
from typing import Callable, List, Optional

from config_client import ClientConfig as Config

from . import logger
from .base import SttResult
from .env import get_api_key, redact
from .errors import (
    SttAuthError, SttBadRequestError, SttError, SttNetworkError, SttTimeoutError, from_http_status,
    looks_like_auth_error,
)
from .options import MODE_SMART, SttOptions
from ..usage import KIND_LIVE, tracker

# 每块约 100ms：16000 * 2 字节 * 0.1
CHUNK_BYTES = 3200
CONNECT_TIMEOUT = 6.0          # 建连正常 1~3s；超过 6s 多半网络有问题，放弃并回退整段识别
FINAL_TIMEOUT = 5.0         # 松手后等定稿的上限（实测正常约 0.5s，超过 5s 视为异常，回退整段识别）
QUIET_AFTER_FINAL = 1.0     # 已收到定稿、但迟迟没有 generation_complete 时，静默多久就采纳


def _map_exception(e: BaseException) -> SttError:
    """SDK / websockets 异常 → SttError"""
    if isinstance(e, SttError):
        return e
    if isinstance(e, (asyncio.TimeoutError, TimeoutError)):
        return SttTimeoutError(redact(str(e)))
    try:
        from google.genai import errors as genai_errors
        if isinstance(e, genai_errors.APIError):
            code = getattr(e, 'code', None)
            if isinstance(code, int) and 100 <= code < 600:
                return from_http_status(code, redact(str(e))[:300])
    except ImportError:
        pass
    name = type(e).__name__
    text = redact(f'{name}: {e}')
    if looks_like_auth_error(text):
        return SttAuthError(text[:300])
    # websockets 的握手 / 关闭异常
    if 'InvalidStatus' in name:
        status = getattr(getattr(e, 'response', None), 'status_code', None)
        if status:
            return from_http_status(int(status), text[:300])
    if 'ConnectionClosed' in name:
        rcvd = getattr(e, 'rcvd', None)
        code = getattr(rcvd, 'code', None)
        if code == 1008:
            return SttAuthError(text[:300], user_message='云端拒绝了 Live 连接（1008），请检查 API Key 或额度')
        return SttNetworkError(text[:300])
    if isinstance(e, (OSError, ConnectionError)):
        return SttNetworkError(text[:300])
    return SttError(text[:300])


class GeminiLiveSession:
    """一次按住说话对应的 Live 会话"""

    def __init__(self, backend: 'GeminiLiveBackend', opts: SttOptions):
        self._backend = backend
        self._opts = opts
        self.on_interim: Optional[Callable[[str], None]] = None

        self._queue: asyncio.Queue = asyncio.Queue()
        self._finals: List[str] = []
        self._last_interim = ''
        self._t_release = 0.0
        self._t_first_byte = 0.0
        self._t_complete = 0.0
        self._t_last_final = 0.0
        self._t_start = time.time()         # 以下几个时刻仅用于排查「Live 偶尔很慢」
        self._t_connected = 0.0
        self._t_sent = 0.0
        self._error: Optional[BaseException] = None
        self._sent_bytes = 0                # 实际发给云端的音频字节数，用于用量统计
        self._closed = False
        self._ready = asyncio.Event()       # 定稿到手（或出错 / 被取消）；关闭 WebSocket 在其后台进行

        # 按下时立刻建连；音频先进队列，连上后补发
        self._task = asyncio.ensure_future(self._run())

    # ------------------------------------------------------------------
    # 外部接口
    # ------------------------------------------------------------------

    def push(self, pcm16: bytes) -> None:
        if self._closed:
            return
        self._queue.put_nowait(pcm16)

    async def finish(self) -> SttResult:
        if self._closed:
            raise SttError('流式会话已关闭')
        self._t_release = time.time()
        self._queue.put_nowait(None)
        try:
            # 只等「定稿到手」，不等 WebSocket 关闭握手（实测会多花 1 秒以上），关闭放到后台
            await asyncio.wait_for(self._ready.wait(), timeout=CONNECT_TIMEOUT + FINAL_TIMEOUT + 10)
        except asyncio.TimeoutError:
            self.abort()
            raise SttTimeoutError('等待流式定稿超时')
        except asyncio.CancelledError:
            self.abort()
            raise
        self._closed = True

        if self._error is not None:
            raise _map_exception(self._error)

        text = ''.join(self._finals).strip()
        if not text:
            raise SttError('流式识别没有返回定稿文本')
        return SttResult(text=text, time_submit=self._t_release,
                         time_first_byte=self._t_first_byte or self._t_complete,
                         time_complete=self._t_complete or time.time(),
                         backend=self._backend.name)

    def abort(self) -> None:
        self._closed = True
        if not self._task.done():
            self._task.cancel()

    # ------------------------------------------------------------------
    # 会话主循环
    # ------------------------------------------------------------------

    async def _run(self) -> None:
        from google.genai import types

        try:
            async with AsyncExitStack() as stack:
                client = self._backend.get_client()
                config = self._backend.build_config(self._opts)
                session = await asyncio.wait_for(
                    stack.enter_async_context(client.aio.live.connect(model=self._backend.model, config=config)),
                    timeout=CONNECT_TIMEOUT,
                )
                self._t_connected = time.time()
                logger.debug(f"Live 会话已建立，建连 {self._t_connected - self._t_start:.2f}s")

                await session.send_realtime_input(activity_start=types.ActivityStart())
                recv_task = asyncio.ensure_future(self._receive(session))
                try:
                    await self._send_loop(session, types)
                    await session.send_realtime_input(activity_end=types.ActivityEnd())
                    self._t_sent = time.time()
                    await self._wait_final(recv_task)
                    self._ready.set()       # 定稿到手：finish() 立刻返回，下面退出 async with 时才关闭连接
                finally:
                    recv_task.cancel()
        except asyncio.CancelledError:
            raise
        except BaseException as e:      # noqa: BLE001 — 统一记录，交给 finish() 映射
            if not self._ready.is_set():
                self._error = e
            logger.debug(
                f"Live 会话出错: {redact(type(e).__name__ + ': ' + str(e))}（建连 "
                f"{(self._t_connected or time.time()) - self._t_start:.2f}s，"
                f"松手后发完 {(self._t_sent - self._t_release) if self._t_sent and self._t_release else -1:.2f}s）")
        finally:
            self._ready.set()
            self._record_usage()

    def _record_usage(self) -> None:
        """会话结束（成功 / 失败 / 被放弃）时记一次用量；没连上就没发出音频，不记"""
        if not self._t_connected:
            return
        ok = bool(self._finals) and self._error is None
        tracker.record(KIND_LIVE, audio_seconds=self._sent_bytes / 32000.0, ok=ok,
                       error='' if ok else redact(str(self._error or ''))[:200])

    async def _wait_final(self, recv_task: asyncio.Task) -> None:
        """
        松手后等定稿：
          - 正常：收到 generation_complete，接收任务返回
          - 已收到定稿但没等到 generation_complete：静默判定锚定 max(_t_last_final, _t_sent)，
            防止句中停顿早先收到过片段时松手瞬间被立刻截断后半句
          - 接收任务出错：抛出
          - 超过 FINAL_TIMEOUT 仍没有定稿：抛 SttTimeoutError
        """
        deadline = time.time() + FINAL_TIMEOUT
        while True:
            if recv_task.done():
                recv_task.result()
                return
            now = time.time()
            quiet_anchor = max(self._t_last_final, self._t_sent)
            if self._finals and now - quiet_anchor >= QUIET_AFTER_FINAL:
                self._t_complete = self._t_complete or now
                logger.debug("没等到 generation_complete，按已收到的定稿采纳")
                return
            if now >= deadline:
                raise SttTimeoutError('松手后等待定稿超时')
            await asyncio.wait({recv_task}, timeout=0.1)

    async def _send_loop(self, session, types) -> None:
        """把队列里的 PCM 按 ~100ms 一块发出去，遇到 None（松手）结束"""
        buf = bytearray()
        while True:
            chunk = await self._queue.get()
            if chunk is None:
                break
            buf += chunk
            while len(buf) >= CHUNK_BYTES:
                await session.send_realtime_input(
                    audio=types.Blob(data=bytes(buf[:CHUNK_BYTES]), mime_type='audio/pcm;rate=16000'))
                self._sent_bytes += CHUNK_BYTES
                del buf[:CHUNK_BYTES]
        if buf:
            await session.send_realtime_input(
                audio=types.Blob(data=bytes(buf), mime_type='audio/pcm;rate=16000'))
            self._sent_bytes += len(buf)

    async def _receive(self, session) -> None:
        """收事件：临时文本回调、定稿累积、generation_complete 置位"""
        empty_rounds = 0
        while True:
            got = False
            async for msg in session.receive():
                got = True
                sc = getattr(msg, 'server_content', None)
                if sc is None:
                    continue
                now = time.time()

                interim = getattr(sc, 'interim_input_transcription', None)
                if interim is not None and getattr(interim, 'text', None):
                    self._last_interim = interim.text
                    if self._t_release and not self._t_first_byte:
                        self._t_first_byte = now
                    if self.on_interim is not None:
                        try:
                            self.on_interim(interim.text)
                        except Exception:
                            pass

                final = getattr(sc, 'input_transcription', None)
                if final is not None and getattr(final, 'text', None):
                    self._finals.append(final.text)
                    self._t_last_final = now
                    if self._t_release and not self._t_first_byte:
                        self._t_first_byte = now

                if getattr(sc, 'generation_complete', None) or getattr(sc, 'turn_complete', None):
                    if self._t_release:
                        self._t_complete = now
                        return

            # receive() 空转（服务端关闭了连接）：连续几轮没有任何消息就判定为断线
            empty_rounds = 0 if got else empty_rounds + 1
            if empty_rounds >= 3:
                raise SttNetworkError('Live 连接被服务端关闭')
            await asyncio.sleep(0.05)


class GeminiLiveBackend:
    """流式识别后端（只提供 open_live，不提供整段识别）"""

    name = 'gemini-live'

    def __init__(self, model: Optional[str] = None):
        self.model = model or Config.gemini_model_live
        self._client = None

    def prepare(self) -> None:
        """
        提前导入 SDK 并创建 Client（实测首次约 3 秒，且是同步阻塞的）。
        应在后台线程调用，免得第一次按键时卡住事件循环。
        """
        self.get_client()

    def get_client(self):
        if self._client is None:
            from google import genai
            self._client = genai.Client(api_key=get_api_key())
        return self._client

    def build_config(self, opts: SttOptions):
        from google.genai import types
        kwargs = {}
        if opts.language_codes:
            kwargs['language_codes'] = list(opts.language_codes)
        else:
            kwargs['language_codes'] = []
        if opts.vocabulary:
            kwargs['custom_vocabulary'] = list(opts.vocabulary)
        kwargs['mode'] = 'SMART' if opts.mode == MODE_SMART else 'VERBATIM'
        return types.LiveConnectConfig(
            response_modalities=['TEXT'],
            input_audio_transcription=types.AudioTranscriptionConfig(**kwargs),
            # 按住说话：关掉服务端 VAD，用 activity_start / activity_end 标定边界
            realtime_input_config=types.RealtimeInputConfig(
                automatic_activity_detection=types.AutomaticActivityDetection(disabled=True)),
        )

    def open_live(self, opts: SttOptions) -> GeminiLiveSession:
        opts.validate(live=True)
        get_api_key()
        return GeminiLiveSession(self, opts)

    async def transcribe(self, audio: bytes, mime: str, opts: SttOptions) -> SttResult:
        raise SttBadRequestError('Live 后端不提供整段识别')

    async def warmup(self) -> None:
        return None

    async def aclose(self) -> None:
        self._client = None
