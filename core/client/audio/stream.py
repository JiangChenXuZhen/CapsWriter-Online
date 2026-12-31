# coding: utf-8
"""
音频流管理模块

提供 AudioStreamManager 类用于管理音频输入流，包括流的创建、
启动、停止和设备检测。
"""

from __future__ import annotations

import asyncio
import sys
import time
import threading
from typing import TYPE_CHECKING, Optional

import numpy as np
import sounddevice as sd

from config_client import ClientConfig as Config
from core.client.events import bus
from core.client.state import console
from . import logger

if TYPE_CHECKING:
    from core.client.state import ClientState
    from ..app import CapsWriterClient



class AudioStreamManager:
    """
    音频流管理器

    负责管理音频输入流的生命周期，包括：
    - 检测和选择音频设备及协商支持的采样率（兼容 48k / 44.1k / 16k / 8k 及蓝牙 HFP）
    - 创建和启动音频流（支持常开模式与蓝牙友好的按需开麦模式）
    - 处理音频数据回调及限频溢出告警
    - 流的加锁重启和关闭
    """

    SAMPLE_RATE = 48000
    PREFERRED_RATES = (48000, 16000, 44100, 24000, 22050, 8000)
    BLOCK_DURATION = 0.05  # 50ms
    REOPEN_DEBOUNCE = 0.25
    REOPEN_BACKOFFS = (0.5, 1.0, 2.0, 4.0, 8.0)
    OVERFLOW_LOG_INTERVAL = 10.0

    def __init__(self, app: CapsWriterClient):
        """
        初始化音频流管理器

        Args:
            app: 客户端 App 实例
        """
        self.app = app
        self._channels = 1
        self.sample_rate: int = self.SAMPLE_RATE
        self._running = False  # 标志流处于活跃打开状态
        self._standby = False  # 按需开麦模式下，设备已探测就绪但空闲时未占用流
        self._closing = False
        self._lock = threading.RLock()
        self._recover_lock = threading.Lock()
        self._recover_scheduled = False
        self._recover_cancel = threading.Event()
        self._recover_thread: Optional[threading.Thread] = None
        self._idle_timer: Optional[threading.Timer] = None
        self._last_overflow_log: float = 0.0
        self._overflow_suppressed: int = 0
        self.level = 0.0       # 最近一块音频的音量（0~1，RMS，已平滑），界面画录音电平用

    @property
    def state(self) -> ClientState:
        """快捷访问状态单例"""
        return self.app.state

    @property
    def standby_ready(self) -> bool:
        """按需开麦模式下设备已就绪（供界面状态快照区分「待机」与「无麦克风」）"""
        return self._standby and self.is_on_demand()

    @staticmethod
    def is_on_demand() -> bool:
        return bool(getattr(Config, 'mic_on_demand', False))

    def _log_callback_status(self, status: sd.CallbackFlags) -> None:
        if not status:
            return
        now = time.monotonic()
        if (now - self._last_overflow_log) < self.OVERFLOW_LOG_INTERVAL:
            self._overflow_suppressed += 1
            return
        suppressed = self._overflow_suppressed
        self._overflow_suppressed = 0
        self._last_overflow_log = now
        suffix = f"（此前合并了 {suppressed} 次同类状态）" if suppressed else ""
        logger.warning(f"音频采集回调状态异常: {status}{suffix}")

    def _audio_callback(
        self,
        indata: np.ndarray,
        frames: int,
        time_info,
        status: sd.CallbackFlags
    ) -> None:
        """
        音频数据回调函数

        当音频流接收到新数据时调用，将数据放入异步队列中。
        """
        if status:
            self._log_callback_status(status)

        # 电平：每块都算（很便宜），录音时界面显示；快速上升、缓慢回落
        rms = float(np.sqrt(np.mean(np.square(indata))))
        self.level = rms if rms > self.level else self.level * 0.8 + rms * 0.2

        # 只在录音状态时处理数据
        if not self.state.recording:
            return

        now = time.time()
        chunk = indata.copy()
        enqueue = getattr(self.state, 'enqueue_audio', None)
        if callable(enqueue):
            enqueue(chunk, now)
            return

        # 兼容精简测试替身
        loop = getattr(self.app, 'loop', None)
        queue_in = getattr(self.state, 'queue_in', None)
        if loop and queue_in and loop.is_running():
            try:
                loop.call_soon_threadsafe(
                    queue_in.put_nowait,
                    {'type': 'data', 'time': now, 'data': chunk},
                )
            except RuntimeError:
                pass

    def _on_stream_finished(self) -> None:
        """
        音频流结束回调（运行在 PortAudio 内部线程）

        严禁在此回调内同步调用 stream.close() / sd._terminate() / dlclose()，
        否则会在 libportaudio 调用栈内触发崩溃或死锁；改为防抖投递至独立恢复线程。
        """
        if not threading.main_thread().is_alive():
            return
        if not self._running or self._closing:
            return
        if self.is_on_demand() and not self.state.recording:
            return

        logger.info("音频流意外结束，已安排后台线程重启音频设备...")
        self._schedule_reopen()

    def _schedule_reopen(self) -> None:
        """防抖合并并异步调度后台恢复线程（线程安全，可在 PortAudio 回调中调用）"""
        with self._recover_lock:
            if self._closing or self._recover_scheduled:
                return
            self._recover_scheduled = True
            self._recover_cancel.clear()
            thread = threading.Thread(
                target=self._recover_worker,
                name='AudioStreamRecover',
                daemon=True,
            )
            self._recover_thread = thread
            thread.start()

    def _recover_worker(self) -> None:
        """在独立线程中执行防抖与指数退避重开，避免无限重试或回调内卸载 PortAudio"""
        try:
            if self._recover_cancel.wait(self.REOPEN_DEBOUNCE):
                return
            for attempt, delay in enumerate(self.REOPEN_BACKOFFS, start=1):
                if self._closing or self._recover_cancel.is_set() or not threading.main_thread().is_alive():
                    return
                stream = self.reopen(reload_portaudio=True)
                if stream is not None:
                    logger.info(f"音频流自动恢复成功（第 {attempt} 次尝试）")
                    return
                if attempt < len(self.REOPEN_BACKOFFS):
                    logger.warning(f"音频流恢复失败（第 {attempt}/{len(self.REOPEN_BACKOFFS)} 次），{delay:.1f}s 后重试")
                    if self._recover_cancel.wait(delay):
                        return
            if not self._closing and not self._recover_cancel.is_set():
                logger.error("音频流多次自动恢复失败，已停止自动重试")
                bus.emit('error', message='麦克风连接中断且自动恢复失败，请检查设备后点「重开音频设备」')
        finally:
            with self._recover_lock:
                self._recover_scheduled = False
                if self._recover_thread is threading.current_thread():
                    self._recover_thread = None

    def _negotiate_sample_rate(self, device: Optional[dict], channels: int) -> int:
        """优先探测设备原生默认采样率，再依次回退到常见兼容采样率（兼容 48k/44.1k/16k/8k）。"""
        candidates = []
        if isinstance(device, dict):
            default_sr = device.get('default_samplerate')
            if default_sr:
                try:
                    sr_int = int(round(float(default_sr)))
                    if sr_int > 0:
                        candidates.append(sr_int)
                except (TypeError, ValueError):
                    pass
        for rate in self.PREFERRED_RATES:
            if rate not in candidates:
                candidates.append(rate)

        check_fn = getattr(sd, 'check_input_settings', None)
        if not callable(check_fn):
            return candidates[0] if candidates else self.SAMPLE_RATE

        for rate in candidates:
            try:
                check_fn(device=None, channels=channels, dtype='float32', samplerate=rate)
                return rate
            except Exception:
                continue
        return candidates[0] if candidates else self.SAMPLE_RATE

    def _probe_device_locked(self) -> Optional[tuple[int, int]]:
        """探测默认输入设备声道与兼容采样率；无设备返回 None。"""
        device = None
        try:
            device = sd.query_devices(kind='input')
            max_ch = int(device.get('max_input_channels', 0) or 0)
            if max_ch <= 0:
                logger.error("默认音频输入设备没有可用输入声道")
                bus.emit('error', message='未找到可用的麦克风输入声道，请检查音频设备设置')
                return None
            self._channels = max(1, min(2, max_ch))
            device_name = device.get('name', '未知设备')
            negotiated = self._negotiate_sample_rate(device, self._channels)
            self.sample_rate = negotiated
            if hasattr(self.state, 'sample_rate'):
                self.state.sample_rate = negotiated
            console.print(
                f'使用默认音频设备：[italic]{device_name}，声道数：{self._channels}，采样率：{negotiated}Hz',
                end='\n\n'
            )
            logger.info(f"找到音频设备: {device_name}, 声道数: {self._channels}, 采样率: {negotiated}Hz")
            return self._channels, negotiated
        except UnicodeDecodeError:
            logger.warning("无法获取音频设备名称（编码问题），使用兼容参数打开默认设备")
            self._channels = max(1, self._channels)
            negotiated = self._negotiate_sample_rate(None, self._channels)
            self.sample_rate = negotiated
            if hasattr(self.state, 'sample_rate'):
                self.state.sample_rate = negotiated
            return self._channels, negotiated
        except sd.PortAudioError:
            logger.error("未找到麦克风设备")
            console.print('[bold red]未找到麦克风设备[/]：请插入麦克风，或在 Windows 设置里启用后，托盘菜单选「重开音频设备」')
            bus.emit('error', message='未找到麦克风设备：请检查麦克风连接，然后点「重开音频设备」')
            return None

    def _cancel_idle_timer_locked(self) -> None:
        timer, self._idle_timer = self._idle_timer, None
        if timer is not None:
            timer.cancel()

    def start(self) -> Optional[sd.InputStream]:
        """
        启动音频流（按需开麦模式下仅探测设备并进入待机，不常驻占用麦克风）

        Returns:
            创建的音频输入流，失败或待机返回 None
        """
        with self._lock:
            self._closing = False
            self._recover_cancel.clear()
            self._cancel_idle_timer_locked()
            if self.is_on_demand():
                probed = self._probe_device_locked()
                self._standby = probed is not None
                if self._standby:
                    logger.info(f"按需开麦模式已启用（蓝牙友好）：设备就绪，空闲时不占用麦克风（采样率 {self.sample_rate}Hz）")
                return None
            self._standby = False
            return self._start_locked()

    def ensure_started_for_recording(self) -> Optional[sd.InputStream]:
        """录音开始前确保输入流已打开（按需开麦模式下即时打开，常开模式下直接复用）"""
        with self._lock:
            self._cancel_idle_timer_locked()
            if self._running and self.state.stream is not None:
                return self.state.stream
            self._closing = False
            self._recover_cancel.clear()
            return self._start_locked()

    def release_after_recording(self) -> None:
        """录音结束后在按需开麦模式下安排空闲关闭，释放蓝牙 HFP 通道"""
        if not self.is_on_demand():
            return
        with self._lock:
            self._cancel_idle_timer_locked()
            if self._closing or not self._running:
                return
            delay = max(0.0, float(getattr(Config, 'mic_idle_close_seconds', 3.0)))
            if delay <= 0.0:
                self._idle_close()
                return
            timer = threading.Timer(delay, self._idle_close)
            timer.daemon = True
            self._idle_timer = timer
            timer.start()

    def _idle_close(self) -> None:
        """空闲宽限期结束后关闭输入流（若期间已开始新录音则跳过）"""
        with self._lock:
            self._idle_timer = None
            if not self.is_on_demand() or self.state.recording or self._closing:
                return
            if self._running or self.state.stream is not None:
                self._stop_locked(mark_closing=False)
                self._standby = True
                logger.debug("按需开麦模式：空闲期满，已关闭麦克风输入流以释放音频设备")

    def _start_locked(self) -> Optional[sd.InputStream]:
        if self._running and self.state.stream is not None:
            logger.debug("音频流已在运行，跳过启动")
            return self.state.stream

        probed = self._probe_device_locked()
        if probed is None:
            return None
        channels, sample_rate = probed
        blocksize = max(1, int(round(self.BLOCK_DURATION * sample_rate)))

        # 创建音频流
        try:
            stream = sd.InputStream(
                samplerate=sample_rate,
                blocksize=blocksize,
                device=None,
                dtype="float32",
                channels=channels,
                callback=self._audio_callback,
                finished_callback=self._on_stream_finished,
            )
            stream.start()

            self.state.stream = stream
            self.sample_rate = sample_rate
            if hasattr(self.state, 'sample_rate'):
                self.state.sample_rate = sample_rate
            self._running = True
            self._standby = False
            logger.debug(
                f"音频流已启动: 采样率={sample_rate}, "
                f"块大小={blocksize}, 声道数={channels}"
            )
            return stream

        except sd.PortAudioError as e:
            logger.error(f"创建音频流失败: {e}", exc_info=True)
            bus.emit('error', message=f'无法打开麦克风：{e}')
            if '-9999' in str(e):
                console.print("""
[bold red]检测到麦克风被占用或权限异常（错误码 -9999）[/bold red]
请尝试以下解决方案：

  1. 设置 > 隐私和安全性 > 麦克风，将「允许桌面应用访问麦克风」打开
  2. 状态栏右下角音量图标 > 右键菜单 > 声音 > 麦克风的属性，关闭「允许应用程序独占控制该设备」
  3. 状态栏右下角音量图标 > 右键菜单 > 声音 > 麦克风的属性，关闭「增强效果」
""")
            return None
        except Exception as e:
            logger.error(f"创建音频流失败: {e}", exc_info=True)
            return None

    def _stop_locked(self, *, mark_closing: bool) -> None:
        self._cancel_idle_timer_locked()
        if mark_closing:
            self._closing = True
            self._standby = False
            self._recover_cancel.set()

        self._running = False  # 先置 False，防止关闭流触发 finished_callback 再调度重开
        stream = self.state.stream
        self.state.stream = None
        if stream is not None:
            try:
                stream.close()
                logger.debug("音频流已停止")
            except Exception as e:
                logger.debug(f"停止音频流时发生错误: {e}")

    def stop(self) -> None:
        """停止音频流并取消挂起的自动恢复"""
        with self._lock:
            self._stop_locked(mark_closing=True)

    def reopen(self, *, reload_portaudio: bool = True) -> Optional[sd.InputStream]:
        """
        重新启动音频流（全程互斥加锁；不调用 dlclose 卸载 PortAudio DLL）

        Returns:
            新创建的音频输入流（按需开麦且未在录音时进入待机并返回 None）
        """
        with self._lock:
            logger.info("正在重启音频流...")
            self._closing = False

            # 先停止旧流，等待 PortAudio 回调线程退出
            self._stop_locked(mark_closing=False)

            # 仅通过 PortAudio 官方生命周期接口刷新设备列表，避免 dlclose 原生 DLL 导致崩溃
            if reload_portaudio:
                try:
                    sd._terminate()
                    sd._initialize()
                except Exception as e:
                    logger.warning(f"刷新 PortAudio 设备列表时发生警告: {e}")

            # 等待设备稳定
            time.sleep(0.1)

            if self.is_on_demand() and not self.state.recording:
                probed = self._probe_device_locked()
                self._standby = probed is not None
                return None

            # 启动新流
            return self._start_locked()
