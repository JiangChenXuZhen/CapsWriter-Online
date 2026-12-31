# coding: utf-8
"""
音频录制模块

提供 AudioRecorder 类用于管理录音会话，包括开始录音、
把音频交给云端识别会话、结束录音等功能。
"""

from __future__ import annotations

import asyncio
import uuid
from typing import TYPE_CHECKING, Optional

import numpy as np

from config_client import ClientConfig as Config
from core.client.state import console
from core.client.audio.file_manager import AudioFileManager
from core.client.stt import DictationSession, SttError
from core.client.stt.errors import SttSilentAudioError
from core.client.stt.audio_utils import StreamingResampler, float_to_pcm16
from core.protocol import RecognitionMessage
from core.client import telemetry
from core.client.events import bus
from . import logger

if TYPE_CHECKING:
    from core.client.state import ClientState
    from core.client.app import CapsWriterClient

SOURCE_RATE = 48000     # AudioStreamManager 的采样率
# 整段录音的峰值低于它就当作数字静音（真实麦克风的底噪也在 0.001 以上，被静音 / 被隐私设置拦截时是 0.00001 量级）
SILENCE_PEAK = 0.0002
SILENCE_MIN_SECONDS = 0.5


class AudioRecorder:
    """
    音频录制器

    管理一次完整的录音会话，包括：
    - 从音频流接收数据
    - 可选地保存到本地文件
    - 降采样后交给云端识别会话（Live 边说边传，Sync 松手后整段上传）
    - 松手后把「结果的 Future」按顺序放进 queue_out，由 ResultProcessor 依次输出
    """

    def __init__(self, app: CapsWriterClient, *, queue_in: Optional[asyncio.Queue] = None,
                 sample_rate: Optional[int] = None):
        """
        初始化录制器

        Args:
            app: 客户端 App 实例
            queue_in: 该录音会话专属的输入队列（未提供时回退到 state.queue_in 以兼容旧测试）
            sample_rate: 实际采集采样率（未提供时优先读取 stream/state 的协商采样率，否则回退 48000）
        """
        self.app = app
        self._queue_in: asyncio.Queue = queue_in if queue_in is not None else app.state.queue_in
        stream_rate = getattr(getattr(app, 'stream', None), 'sample_rate', None)
        state_rate = getattr(app.state, 'sample_rate', None)
        self._sample_rate: int = int(sample_rate or stream_rate or state_rate or SOURCE_RATE)
        self.task_id: Optional[str] = None
        self._file_manager: Optional[AudioFileManager] = None
        self._start_time: float = 0.0
        self._duration: float = 0.0
        self._cache: list = []
        self._session: Optional[DictationSession] = None
        self._resampler = StreamingResampler(self._sample_rate, 16000)
        self._start_error: Optional[SttError] = None
        self._completed = False
        self._peak = 0.0

    @property
    def state(self) -> ClientState:
        """快捷访问状态单例"""
        return self.app.state

    # ------------------------------------------------------------------
    # 数据处理
    # ------------------------------------------------------------------

    def _consume(self, data: np.ndarray) -> None:
        """保存一段（真实采样率）音频到文件，并重采样后喂给识别会话"""
        self._duration += len(data) / self._sample_rate
        if data.size:
            self._peak = max(self._peak, float(np.abs(data).max()))
        if Config.save_audio and self._file_manager:
            self._file_manager.write(data)
        if self._session is not None:
            self._session.feed(float_to_pcm16(self._resampler.process(data)))

    def _open_session(self) -> None:
        """开始识别会话；失败（如缺 Key）时提示用户，但继续录音以便保留音频"""
        # 「实时字幕」模式：Live 的临时识别文本通过事件总线交给界面显示
        on_interim = (lambda text: bus.emit('interim', text=text)) if str(Config.caption_mode).lower() == 'live' else None
        try:
            self._session = self.app.stt.new_dictation(self.task_id, self._start_time, on_interim=on_interim)
        except SttError as e:
            self._start_error = e
            self._session = None
            logger.error(f"无法开始云端识别: {e.user_message} {e.detail}")
            self.app.stt.notify_error(e)

    def _complete(self) -> None:
        """结束录音：收尾音频文件，登记结果 Future，后台等待识别"""
        if self._completed:
            return
        self._completed = True

        if Config.save_audio and self._file_manager:
            self._file_manager.finish()
            logger.debug("完成音频文件写入")

        console.print(f'任务标识：{self.task_id}')
        console.print(f'    录音时长：{self._duration:.2f}s')
        logger.info(f"录音任务完成，任务ID: {self.task_id}, 时长: {self._duration:.2f}s")

        # 按松手顺序登记，保证多次快速按放时输出顺序不乱
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self.state.queue_out.put_nowait(future)
        silent = self._duration >= SILENCE_MIN_SECONDS and self._peak < SILENCE_PEAK
        asyncio.ensure_future(self._finalize(self._session, future, self._start_error, silent))

    async def _finalize(self, session: Optional[DictationSession], future: asyncio.Future,
                        start_error: Optional[SttError], silent: bool = False) -> None:
        """等云端结果；失败时保留录音并提示"""
        task_id, time_start = self.task_id, self._start_time
        message: Optional[RecognitionMessage] = None
        label = '[识别失败]'
        try:
            if session is None or session.duration <= 0:
                if session is not None:
                    session.abort()
                if start_error is None:
                    console.print('    没有录到声音，已跳过\n')
            elif silent:
                # 数字静音里不可能有人声，不浪费一次云端请求，直接提示用户检查麦克风
                session.abort()
                label = '[静音]'
                logger.warning(f"录音是数字静音（峰值 {self._peak:.6f}），已跳过识别")
                self.app.stt.notify_error(SttSilentAudioError())
            else:
                message = await session.finish()
        except SttError as e:
            logger.error(f"云端识别失败: {e.user_message} {e.detail}", exc_info=True)
            self.app.stt.notify_error(e)
        except Exception as e:
            logger.error(f"云端识别异常: {e}", exc_info=True)
            self.app.stt.notify_error(e)

        try:
            if message is None:
                await asyncio.to_thread(self._keep_failed_audio, task_id, time_start, label)
        except Exception as e:
            logger.error(f'失败录音的历史写入出错，磁盘上的录音仍保留: {e}', exc_info=True)
            bus.emit('error', message='历史写入失败，请检查磁盘空间；已录下的文件仍保留。')
        finally:
            # 保存失败也必须结束这个 Future，否则它会堵住后续所有听写结果。
            if not future.done():
                future.set_result(message)

    def _keep_failed_audio(self, task_id: str, time_start: float, label: str = '[识别失败]') -> None:
        """识别失败：录音保留，并在文件名里标明，方便以后重试"""
        file_path = self.state.pop_audio_file(task_id)
        kept = None
        if file_path:
            fm = AudioFileManager()
            fm.file_path = file_path
            kept = fm.rename(label, time_start)
            console.print(f'    录音已保留：[cyan]{kept or file_path}[/]，可拖到客户端重新转录\n')
        self.app.diary.write(label, time_start, kept or file_path, task_id=task_id,
                             status='silent' if label == '[静音]' else 'failed', duration=self._duration)

    # ------------------------------------------------------------------
    # 主循环
    # ------------------------------------------------------------------

    async def record_and_send(self) -> None:
        """
        录音并交给云端识别

        从队列中读取音频数据，保存到文件（如果启用），
        降采样后喂给识别会话；松手后异步等待结果。
        """
        try:
            # 生成唯一任务 ID
            self.task_id = str(uuid.uuid1())
            logger.debug(f"创建录音任务，任务ID: {self.task_id}")

            self._start_time = 0.0
            self._duration = 0.0
            self._cache = []
            self._completed = False
            self._peak = 0.0
            limit_hit = False

            # 音频文件管理（传入真实采样率，保证 WAV/Opus 时长与播放速度一致）
            file_path = None
            if Config.save_audio:
                self._file_manager = AudioFileManager(sample_rate=self._sample_rate)

            # 从本会话专属队列读取数据（隔离其他并发/后继会话）
            while task := await self._queue_in.get():
                self._queue_in.task_done()

                if task['type'] == 'begin':
                    self._start_time = task['time']
                    telemetry.mark(self.task_id, 'press', task['time'])
                    logger.debug(f"录音开始，时间戳: {self._start_time}")
                    # 按下就开始建立云端会话，建连与阈值等待并行
                    self._open_session()

                elif task['type'] == 'data':
                    if self._start_time <= 0.0:
                        continue
                    telemetry.mark(self.task_id, 'first_audio', task['time'], overwrite=False)
                    # 已到录音上限：丢弃后续数据，等松手
                    if limit_hit:
                        continue

                    # 在阈值之前积攒音频数据
                    if task['time'] - self._start_time < Config.threshold:
                        self._cache.append(task['data'])
                        continue

                    # 创建音频文件
                    if Config.save_audio and self._file_manager and file_path is None:
                        file_path, _ = self._file_manager.create(
                            task['data'].shape[1],
                            self._start_time
                        )
                        self.state.register_audio_file(self.task_id, file_path)
                        logger.debug(f"创建音频文件: {file_path}")

                    # 阈值内积攒的数据 + 当前块
                    data = np.concatenate(self._cache + [task['data']])
                    self._cache.clear()
                    self._consume(data)

                    # 单次录音上限（Live 单会话最长 10 分钟）
                    if self._duration >= Config.max_record_seconds:
                        limit_hit = True
                        msg = f'已达到单次录音上限 {Config.max_record_seconds}s，自动结束识别'
                        console.print(f'    [bold yellow]{msg}[/]')
                        logger.warning(msg)
                        self._complete()

                elif task['type'] == 'finish':
                    telemetry.mark(self.task_id, 'release', task['time'])
                    if limit_hit:
                        break

                    # 如果有缓存的数据未发送，先处理缓存
                    if self._cache:
                        if Config.save_audio and self._file_manager and file_path is None:
                            file_path, _ = self._file_manager.create(
                                self._cache[0].shape[1],
                                self._start_time
                            )
                            self.state.register_audio_file(self.task_id, file_path)
                        data = np.concatenate(self._cache)
                        self._cache.clear()
                        self._consume(data)

                    self._complete()
                    break

        except asyncio.CancelledError:
            # 录音被取消（短按时间过短 / 单击模式超时取消）：只排空本会话专属队列，绝不影响新会话。
            drained = 0
            while True:
                try:
                    self._queue_in.get_nowait()
                    self._queue_in.task_done()
                    drained += 1
                except asyncio.QueueEmpty:
                    break
            telemetry.discard(self.task_id)
            if self._session is not None:
                self._session.abort()       # 放弃云端会话（Live 立即断开）
            if self._file_manager is not None and self._file_manager.file_handle is not None:
                self._file_manager.finish()
            if self._duration > 0 and not self._completed:
                await asyncio.to_thread(self._keep_failed_audio, self.task_id, self._start_time, '[已取消]')
            logger.debug(
                f"录音任务被取消，已排空队列残留 {drained} 条，任务ID: {self.task_id}"
            )
            raise

        except Exception as e:
            logger.error(f"录音任务错误: {e}", exc_info=True)
            if self._session is not None and not self._completed:
                self._session.abort()
            if self._file_manager is not None and self._file_manager.file_handle is not None:
                self._file_manager.finish()
            if self._duration > 0 and not self._completed:
                await asyncio.to_thread(self._keep_failed_audio, self.task_id, self._start_time, '[录音中断]')

    def get_file_manager(self) -> Optional[AudioFileManager]:
        """获取当前的文件管理器"""
        return self._file_manager
