# coding: utf-8
"""
一次按住说话的完整识别会话

职责：
  - 累积 16kHz/int16 PCM（Live 失败回退 Sync 时要用，也用来算时长）
  - Live 模式下实时把音频推给流式会话
  - 松手后取结果；Live 出错时自动回退 Sync 一次
  - 把 SttResult 包装成下游吃的 RecognitionMessage
"""

from __future__ import annotations

import asyncio
import time
from typing import Callable, Optional

from core.protocol import RecognitionMessage

from . import logger
from .audio_utils import encode_audio
from .base import LiveSession, SttBackend, SttResult
from .errors import SttConfigError, SttError
from .options import SttOptions

BYTES_PER_SECOND = 16000 * 2

# 松手后 Live 超过这么久还没出定稿（实测正常约 0.5s；网络差时建连可能要好几秒），
# 就并发再发一个整段识别，谁先成功用谁，把最坏延迟压在「2s + 一次整段识别」之内
HEDGE_DELAY = 2.0


def result_to_message(result: SttResult, *, task_id: str, time_start: float, duration: float,
                      fallback: bool = False) -> RecognitionMessage:
    """SttResult → RecognitionMessage（麦克风听写：不带词级 tokens）"""
    return RecognitionMessage(
        task_id=task_id,
        is_final=True,
        duration=duration,
        time_start=time_start,
        time_submit=result.time_submit,
        time_complete=result.time_complete,
        text=result.text,
        time_first_byte=result.time_first_byte,
        backend=result.backend,
        fallback=fallback,
    )


class DictationSession:
    """一次按住说话 = 一个 DictationSession"""

    def __init__(self, *, task_id: str, time_start: float, opts: SttOptions,
                 sync_backend: SttBackend, live_backend: Optional[SttBackend] = None,
                 audio_format: str = 'flac',
                 on_interim: Optional[Callable[[str], None]] = None):
        self.task_id = task_id
        self.time_start = time_start
        self.opts = opts
        self.audio_format = audio_format
        self._sync = sync_backend
        self._pcm = bytearray()
        self._live: Optional[LiveSession] = None
        self._live_failed = False
        self._done = False

        if live_backend is not None:
            try:
                opts.validate(live=True)
                self._live = live_backend.open_live(opts)
            except SttConfigError:
                raise
            except Exception as e:
                logger.warning(f"开启流式会话失败，本次改用整段识别: {e}")
                self._live = None
            if self._live is not None:
                self._live.on_interim = on_interim

    @property
    def duration(self) -> float:
        """已累积音频时长（秒）"""
        return len(self._pcm) / BYTES_PER_SECOND

    @property
    def is_live(self) -> bool:
        return self._live is not None and not self._live_failed

    def feed(self, pcm16: bytes) -> None:
        """喂一块 16kHz/单声道/int16 PCM"""
        if self._done or not pcm16:
            return
        self._pcm += pcm16
        if self._live is not None and not self._live_failed:
            try:
                self._live.push(pcm16)
            except Exception as e:
                logger.warning(f"推送音频到流式会话失败: {e}")
                self._live_failed = True

    def abort(self) -> None:
        """放弃本次会话（短按取消）"""
        self._done = True
        if self._live is not None:
            try:
                self._live.abort()
            except Exception as e:
                logger.debug(f"放弃流式会话时出错: {e}")

    async def finish(self) -> RecognitionMessage:
        """松手：返回最终识别结果；失败抛 SttError"""
        self._done = True
        duration = self.duration

        if self._live is None or self._live_failed:
            return await self._finish_sync(duration, fallback=self._live_failed)

        live_task = asyncio.ensure_future(self._live.finish())
        try:
            done, _ = await asyncio.wait({live_task}, timeout=HEDGE_DELAY)
            if live_task in done:
                try:
                    return self._live_message(live_task.result(), duration)
                except SttConfigError:
                    raise
                except SttError as e:
                    logger.warning(f"流式识别失败，回退整段识别: {e.user_message}（{e.detail}）")
                except Exception as e:
                    logger.warning(f"流式识别异常，回退整段识别: {e}", exc_info=True)
                self._abort_live()
                return await self._finish_sync(duration, fallback=True)

            logger.warning(f"流式识别 {HEDGE_DELAY:.0f}s 内没有定稿，并发发起整段识别，谁先成功用谁")
            return await self._race(live_task, duration)
        finally:
            if not live_task.done():
                live_task.cancel()

    def _live_message(self, result: SttResult, duration: float) -> RecognitionMessage:
        return result_to_message(result, task_id=self.task_id, time_start=self.time_start, duration=duration)

    def _abort_live(self) -> None:
        if self._live is not None:
            try:
                self._live.abort()
            except Exception as e:
                logger.debug(f"放弃流式会话时出错: {e}")

    async def _race(self, live_task: asyncio.Future, duration: float) -> RecognitionMessage:
        """Live 与整段识别赛跑：先成功者胜；都失败则抛整段识别的异常"""
        sync_task = asyncio.ensure_future(self._finish_sync(duration, fallback=True))
        pending = {live_task, sync_task}
        errors: dict = {}
        live_won = False
        try:
            while pending:
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    try:
                        if task is live_task:
                            msg = self._live_message(task.result(), duration)
                        else:
                            msg = task.result()
                    except SttConfigError:
                        raise
                    except Exception as e:      # noqa: BLE001
                        errors[task is live_task] = e
                        continue
                    live_won = task is live_task
                    logger.info(f"赛跑结果：{'流式' if live_won else '整段'}识别先完成")
                    return msg
            raise errors.get(False) or errors.get(True) or SttError('识别失败')
        finally:
            for t in (live_task, sync_task):
                if not t.done():
                    t.cancel()
            if not live_won:
                self._abort_live()      # Live 赢了就让它正常收尾（后台关闭连接），否则立刻放弃

    async def _finish_sync(self, duration: float, *, fallback: bool) -> RecognitionMessage:
        self.opts.validate(live=False)
        t0 = time.time()
        audio, mime = encode_audio(bytes(self._pcm), self.audio_format)
        logger.debug(f"整段识别：音频 {len(audio) / 1024:.0f}KB，编码 {time.time() - t0:.3f}s")
        result = await self._sync.transcribe(audio, mime, self.opts, audio_seconds=duration)
        return result_to_message(result, task_id=self.task_id, time_start=self.time_start,
                                 duration=duration, fallback=fallback)
