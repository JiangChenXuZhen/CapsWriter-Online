# coding: utf-8
"""
云端识别管理器

负责：
  - 按配置创建后端（aliyun / gemini 的 sync / live，或 fake）
  - 构造每次识别的 SttOptions（语言、词表、模式）
  - 启动时预热连接并验证 Key；闲置期间定时预热，避免 TLS 冷启动拖慢首句
  - 创建 DictationSession
"""

from __future__ import annotations

import asyncio
import random
import time
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Optional

from config_client import ClientConfig as Config

from . import logger
from .base import SttBackend
from ..events import bus
from .env import provider, redact
from .errors import SttAuthError, SttError
from .options import MODE_VERBATIM, SttOptions, resolve_language
from .session import DictationSession
from .vocab import load_vocabulary

if TYPE_CHECKING:
    from core.client.app import CapsWriterClient


# 预热失败后的初始重试间隔、指数退避上限及抖动比例
RETRY_INTERVAL = 20.0
RETRY_MAX_INTERVAL = 300.0
RETRY_JITTER_RATIO = 0.15
# 连续相同预热失败日志的合并静默窗口（秒）
WARN_SUPPRESS_SECONDS = 300.0
# 阿里云的空闲 WebSocket 连接大约 2~3 分钟会被服务端断开，所以预热要比 keepalive_interval 勤快
ALIYUN_KEEPALIVE = 30.0


class SttManager:
    """云端识别后端的统一入口"""

    def __init__(self, app: Optional[CapsWriterClient] = None,
                 sync_backend: Optional[SttBackend] = None,
                 live_backend: Optional[SttBackend] = None):
        self.app = app
        self.sync_backend: Optional[SttBackend] = sync_backend
        self.live_backend: Optional[SttBackend] = live_backend
        self._keepalive_task: Optional[asyncio.Task] = None
        self._keepalive_wake: Optional[asyncio.Event] = None
        self._vocab_task: Optional[asyncio.Future] = None
        self.ready = False          # 预热 / Key 验证是否通过
        self.last_error = ''
        self.auth_failed = False    # 最近一次预热是被云端以「Key 无效」拒绝的
        self._fail_streak = 0       # 连续预热失败次数（用于指数退避）
        self._last_warn_error = ''
        self._last_warn_at = 0.0
        self._suppressed_warns = 0

        if sync_backend is None:
            self._build_backends()

    # ------------------------------------------------------------------
    # 后端
    # ------------------------------------------------------------------

    def _build_backends(self) -> None:
        mode = str(Config.stt_backend).lower()
        if mode == 'fake':
            from .fake import FakeBackend
            fake = FakeBackend()
            self.sync_backend = fake
            self.live_backend = fake if fake.live else None
            return

        if provider() == 'aliyun':
            from .aliyun import AliyunBackend
            backend = AliyunBackend()
            self.sync_backend = backend
            self.live_backend = backend if mode == 'live' else None
            if mode not in ('live', 'sync'):
                logger.warning(f"未知的 stt_backend={Config.stt_backend!r}，改用 'sync'")
            return

        from .gemini_sync import GeminiSyncBackend
        self.sync_backend = GeminiSyncBackend()
        if mode == 'live':
            from .gemini_live import GeminiLiveBackend
            self.live_backend = GeminiLiveBackend()
        elif mode != 'sync':
            logger.warning(f"未知的 stt_backend={Config.stt_backend!r}，改用 'sync'")

    def reload_backends(self) -> None:
        """
        重建识别后端并重新预热（须在客户端事件循环线程调用）

        用于界面里切换识别通道、更换 API Key 之后：旧后端交给事件循环收尾，已经开始的会话不受影响。
        """
        old = {id(b): b for b in (self.sync_backend, self.live_backend) if b}.values()
        self.sync_backend = self.live_backend = None
        self.ready = False
        self.auth_failed = False
        self._fail_streak = 0
        self._last_warn_error = ''
        self._last_warn_at = 0.0
        self._suppressed_warns = 0
        self._build_backends()
        for backend in old:
            asyncio.ensure_future(backend.aclose())
        if self._keepalive_wake is not None:
            self._keepalive_wake.set()
        asyncio.ensure_future(self.warmup())

    # ------------------------------------------------------------------
    # 选项
    # ------------------------------------------------------------------

    def build_options(self, *, for_subtitle: bool = False) -> SttOptions:
        """
        构造一次识别的选项

        Args:
            for_subtitle: 文件转录出字幕：强制 verbatim + 词级时间戳，且不能带自定义词表
        """
        language_codes = resolve_language(Config.language)
        prov = provider()
        # Gemini 的自定义词表与词级时间戳互斥，出字幕时只靠客户端热词替换；阿里云两者可同时用
        want_vocab = Config.hot and (not for_subtitle or prov == 'aliyun')
        vocabulary = load_vocabulary(self._hot_file(), Config.vocab_max_terms) if want_vocab else []
        if for_subtitle:
            return SttOptions(language_codes=language_codes, vocabulary=vocabulary,
                              mode=MODE_VERBATIM, word_timestamps=True, provider=prov)
        return SttOptions(language_codes=language_codes, vocabulary=vocabulary,
                          mode=str(Config.transcribe_mode).lower(), provider=prov)

    @property
    def audio_format(self) -> str:
        """整段识别 / 文件转录时音频的编码方式：阿里云吃 WAV（再剥成裸 PCM），Gemini 默认 FLAC"""
        return 'wav' if provider() == 'aliyun' else Config.sync_audio_format

    def _hot_file(self) -> Path:
        if self.app is not None and hasattr(self.app, 'hotword'):
            return Path(self.app.hotword.files['hot'])
        return Path('hot.txt')

    # ------------------------------------------------------------------
    # 会话
    # ------------------------------------------------------------------

    def new_dictation(self, task_id: str, time_start: float,
                      on_interim: Optional[Callable[[str], None]] = None) -> DictationSession:
        """为一次按住说话创建会话；Key 缺失会立刻抛 SttAuthError"""
        from .env import get_api_key
        if str(Config.stt_backend).lower() != 'fake':
            get_api_key()
        return DictationSession(
            task_id=task_id,
            time_start=time_start,
            opts=self.build_options(),
            sync_backend=self.sync_backend,
            live_backend=self.live_backend,
            audio_format=self.audio_format,
            on_interim=on_interim,
        )

    # ------------------------------------------------------------------
    # 预热 / 保活
    # ------------------------------------------------------------------

    def _log_warmup_failure(self, err_text: str, *, unexpected: bool = False) -> None:
        """对连续相同的预热失败做降频，避免断网期间制造数千条重复 WARNING。"""
        now = time.monotonic()
        same_error = err_text == self._last_warn_error
        if same_error and (now - self._last_warn_at) < WARN_SUPPRESS_SECONDS:
            self._suppressed_warns += 1
            logger.debug(f"云端预热仍失败（第 {self._fail_streak} 次，已合并）: {err_text}")
            return

        suffix = f"（此前合并了 {self._suppressed_warns} 次相同告警）" if self._suppressed_warns else ""
        self._suppressed_warns = 0
        self._last_warn_error = err_text
        self._last_warn_at = now
        if unexpected:
            logger.warning(f"云端预热异常: {err_text}{suffix}", exc_info=True)
        else:
            logger.warning(f"云端预热失败: {err_text}{suffix}")

    def _next_retry_delay(self) -> float:
        """带抖动的指数退避延迟：20s → 40s → 80s → 160s → 300s（上限）"""
        step = max(0, self._fail_streak - 1)
        base = min(RETRY_MAX_INTERVAL, RETRY_INTERVAL * (2 ** step))
        jitter = random.uniform(1.0 - RETRY_JITTER_RATIO, 1.0 + RETRY_JITTER_RATIO)
        return base * jitter

    async def warmup(self) -> bool:
        """预热连接并验证 Key，失败时记录原因但不抛出"""
        try:
            # Live SDK 的导入与 Client 创建是同步阻塞的（约 3s），放到线程里做
            prepare = getattr(self.live_backend, 'prepare', None)
            if prepare is not None:
                await asyncio.get_running_loop().run_in_executor(None, prepare)
            await self.sync_backend.warmup()
            if self._suppressed_warns:
                logger.info(f"云端连接已恢复（此前合并了 {self._suppressed_warns} 次相同预热告警）")
            self.ready = True
            self.last_error = ''
            self.auth_failed = False
            self._fail_streak = 0
            self._last_warn_error = ''
            self._last_warn_at = 0.0
            self._suppressed_warns = 0
            logger.debug("云端连接预热完成")
            bus.emit('status', ready=True, error='')
            self._schedule_vocab_sync()
            return True
        except SttError as e:
            self.ready = False
            self.auth_failed = isinstance(e, SttAuthError)
            self._fail_streak += 1
            raw_error = f'{e.user_message}（{e.detail}）' if e.detail else e.user_message
            self.last_error = redact(raw_error)
            self._log_warmup_failure(self.last_error, unexpected=False)
            bus.emit('status', ready=False, error=self.last_error)
            if isinstance(e, SttAuthError):
                self._notify(redact(e.user_message))
            return False
        except Exception as e:
            self.ready = False
            self._fail_streak += 1
            self.last_error = redact(str(e))
            self._log_warmup_failure(self.last_error, unexpected=True)
            bus.emit('status', ready=False, error=self.last_error)
            return False

    def _schedule_vocab_sync(self) -> None:
        """阿里云：在后台把 hot.txt 同步成云端热词表（不挡「就绪」；失败只记日志，内容没变时几乎是空操作）"""
        sync = getattr(self.sync_backend, 'sync_vocabulary', None)
        if sync is None or not Config.hot:
            return
        if self._vocab_task is not None and not self._vocab_task.done():
            return
        terms = load_vocabulary(self._hot_file(), Config.vocab_max_terms)
        self._vocab_task = asyncio.ensure_future(sync(terms))

    def start_keepalive(self) -> None:
        """在当前事件循环里启动预热 + 定时保活（须在循环内调用）"""
        if self._keepalive_task is not None:
            return
        self._keepalive_task = asyncio.ensure_future(self._keepalive_loop())

    async def _keepalive_loop(self) -> None:
        self._keepalive_wake = asyncio.Event()
        await self.warmup()
        while True:
            interval = self._keepalive_seconds()        # 每轮重新取：界面里切换服务商后立即生效
            if interval <= 0:
                return
            if self.auth_failed:
                # 鉴权失败（无效 Key）不再继续高频轰炸云端，等待 reload_backends() 唤醒
                logger.info("检测到云端鉴权失败，已暂停自动保活重试，等待更新 API Key / 切换服务")
                self._keepalive_wake.clear()
                await self._keepalive_wake.wait()
            elif self.ready:
                await asyncio.sleep(interval)
            else:
                # 断网/超时采用带抖动的指数退避，网络恢复后马上回到正常保活间隔
                await asyncio.sleep(self._next_retry_delay())
            await self.warmup()

    @staticmethod
    def _keepalive_seconds() -> float:
        if provider() == 'aliyun' and str(Config.stt_backend).lower() != 'fake':
            return ALIYUN_KEEPALIVE
        return float(Config.keepalive_interval or 0)

    async def aclose(self, timeout: float = 2.0) -> None:
        """在事件循环内异步取消保活/热词任务并关闭全部云端连接"""
        wake = self._keepalive_wake
        if wake is not None:
            wake.set()
        tasks = []
        for attr in ('_keepalive_task', '_vocab_task'):
            t = getattr(self, attr, None)
            setattr(self, attr, None)
            if t is not None and not t.done():
                t.cancel()
                tasks.append(t)
        if tasks:
            try:
                await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=0.5)
            except asyncio.TimeoutError:
                pass
        backends = list({id(b): b for b in (self.sync_backend, self.live_backend) if b}.values())
        if backends:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*(b.aclose() for b in backends), return_exceptions=True),
                    timeout=timeout,
                )
            except asyncio.TimeoutError:
                logger.warning("关闭云端识别连接超时")

    def stop(self) -> None:
        """退出时释放连接（可在任意线程调用）"""
        loop = getattr(self.app, 'loop', None)
        if loop is None or not loop.is_running():
            task, self._keepalive_task = self._keepalive_task, None
            if task is not None and not task.done():
                task.cancel()
            return
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        if running_loop is loop:
            asyncio.ensure_future(self.aclose())
        else:
            fut = asyncio.run_coroutine_threadsafe(self.aclose(), loop)
            try:
                fut.result(timeout=2.5)
            except Exception:
                pass

    # ------------------------------------------------------------------

    @staticmethod
    def _notify(message: str) -> None:
        """
        用户提示统一走底部提示条（和「正在听… / 识别中…」同一个位置），不再弹屏幕中间的 Toast。

        完整说明仍然写控制台 / 日志；提示条上只放一行短的（见 SttError.short）。
        """
        try:
            from core.client.state import console
            console.print(f'[bold]{message}[/]')
        except Exception:
            pass
        bus.emit('notice', message=message, level='warn')

    def notify_error(self, err: BaseException) -> None:
        """把识别错误展示给用户：概览页状态卡用完整说明，底部提示条用一行短提示"""
        if isinstance(err, SttError):
            msg = err.user_message
            if err.detail and err.detail != err.user_message:
                msg = f'{msg}：{err.detail}'
            short = getattr(err, 'short', '') or '识别失败'
        else:
            msg = f'识别出错：{err}'
            short = '识别失败'
        bus.emit('error', message=redact(msg))
        self._notify(redact(short))
