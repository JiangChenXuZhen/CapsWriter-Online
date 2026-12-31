# coding: utf-8
"""
快捷键任务模块

管理单个快捷键的录音任务状态
"""

from __future__ import annotations
import asyncio
import threading
import time
from threading import Event
from typing import TYPE_CHECKING, Optional

from . import logger
from core.tools.my_status import Status
 
if TYPE_CHECKING:
    from core.client.shortcut.shortcut_config import Shortcut
    from core.client.state import ClientState
    from core.client.audio.recorder import AudioRecorder
    from core.client.app import CapsWriterClient



class ShortcutTask:
    """
    单个快捷键的录音任务

    跟踪每个快捷键独立的录音状态，防止互相干扰。
    """

    def __init__(self, app: CapsWriterClient, shortcut: Shortcut, recorder_class=None):
        """
        初始化快捷键任务

        Args:
            app: 客户端 App 实例
            shortcut: 快捷键配置
            recorder_class: AudioRecorder 类（可选，用于延迟导入）
        """
        self.app = app
        self.shortcut = shortcut
        self._recorder_class = recorder_class

        # 任务状态
        self._lock = threading.Lock()
        self.task: Optional[asyncio.Future] = None
        self._session_id: int = 0
        self._session_queue: Optional[asyncio.Queue] = None
        self.recording_start_time: float = 0.0
        self.is_recording: bool = False

        # hold_mode / click_mode 状态跟踪
        self.pressed: bool = False
        self.released: bool = True
        self.event: Event = Event()
        self._click_down_time: float = 0.0
        self._click_was_recording: bool = False
        self._click_launched: bool = False

        # 线程池（用于 countdown）
        self.pool = None

        # 录音状态动画
        self._status = Status('开始录音', spinner='point')

    @property
    def state(self) -> ClientState:
        """快捷访问状态单例"""
        return self.app.state

    def _get_recorder(self, queue_in: Optional[asyncio.Queue] = None) -> AudioRecorder:
        """获取 AudioRecorder 实例"""
        if self._recorder_class is None:
            from core.client.audio.recorder import AudioRecorder
            self._recorder_class = AudioRecorder
        if queue_in is not None:
            try:
                return self._recorder_class(self.app, queue_in=queue_in)
            except TypeError:
                return self._recorder_class(self.app)
        return self._recorder_class(self.app)

    def _enqueue_control(self, queue: Optional[asyncio.Queue], payload: dict) -> None:
        loop = getattr(self.app, 'loop', None)
        if loop is None or queue is None or not loop.is_running():
            return
        try:
            loop.call_soon_threadsafe(queue.put_nowait, payload)
        except RuntimeError:
            pass

    def launch(self) -> bool:
        """启动录音任务；若已有其他活跃录音会话则返回 False"""
        start_time = time.time()
        with self._lock:
            if self.is_recording:
                return False
            session = self.state.begin_session(self, start_time)
            if session is None:
                logger.debug(f"[{self.shortcut.key}] 已有其他活跃录音会话，忽略重复触发")
                return False
            session_id, session_queue = session
            self._session_id = session_id
            self._session_queue = session_queue
            self.recording_start_time = start_time
            self.is_recording = True

            logger.info(f"[{self.shortcut.key}] 触发：开始录音 (session={session_id})")

            # 按需开麦模式下，录音开始前确保麦克风输入流已打开（此方法已运行在非钩子线程）
            stream_mgr = getattr(self.app, 'stream', None)
            ensure_stream = getattr(stream_mgr, 'ensure_started_for_recording', None)
            if callable(ensure_stream):
                ensure_stream()

            # 将开始标志放入该会话专属队列
            self._enqueue_control(session_queue, {'type': 'begin', 'time': start_time, 'data': None})

            # 打印动画：正在录音
            self._status.start()

            # 启动识别任务（绑定独立队列，彻底隔离多次按放与短按取消）
            recorder = self._get_recorder(session_queue)
            loop = getattr(self.app, 'loop', None)
            if loop is not None and loop.is_running():
                try:
                    self.task = asyncio.run_coroutine_threadsafe(
                        recorder.record_and_send(),
                        loop,
                    )
                except RuntimeError:
                    self.task = None
            return True

    def cancel(self) -> None:
        """取消录音任务（时间过短或外部中止；对重复取消/未创建 task 幂等安全）"""
        with self._lock:
            if not self.is_recording and self._session_id == 0 and self.task is None:
                return
            session_id = self._session_id
            task = self.task
            self.is_recording = False
            self._session_id = 0
            self._session_queue = None
            self.task = None

        logger.debug(f"[{self.shortcut.key}] 取消录音任务（时间过短）")
        if session_id:
            self.state.end_session(session_id, owner=self)
        self._status.stop()

        if task is not None:
            task.cancel()

        stream_mgr = getattr(self.app, 'stream', None)
        release_stream = getattr(stream_mgr, 'release_after_recording', None)
        if callable(release_stream):
            release_stream()

    def finish(self, *, restore_key: bool = True) -> None:
        """完成录音任务"""
        with self._lock:
            if not self.is_recording and self._session_id == 0:
                return
            session_id = self._session_id
            session_queue = self._session_queue
            self.is_recording = False
            self._session_id = 0
            self._session_queue = None
            self.task = None

        logger.info(f"[{self.shortcut.key}] 释放：完成录音")
        ended_queue = None
        if session_id:
            ended_queue, _ = self.state.end_session(session_id, owner=self)
        self._status.stop()

        target_queue = session_queue or ended_queue
        self._enqueue_control(target_queue, {
            'type': 'finish',
            'time': time.time(),
            'data': None
        })

        # 执行 restore（可恢复按键 + 非阻塞模式）
        # 阻塞模式下按键不会发送到系统，状态不会改变，不需要恢复
        if restore_key and self.shortcut.is_toggle_key() and not self.shortcut.suppress:
            self._restore_key()

        stream_mgr = getattr(self.app, 'stream', None)
        release_stream = getattr(stream_mgr, 'release_after_recording', None)
        if callable(release_stream):
            release_stream()

    def _restore_key(self) -> None:
        """恢复按键状态（防自捕获逻辑由 ShortcutManager 处理）"""
        # 通知管理器执行 restore
        # 防自捕获：管理器会设置 flag 再发送按键
        manager = self._manager_ref()
        if manager:
            logger.debug(f"[{self.shortcut.key}] 自动恢复按键状态 (suppress={self.shortcut.suppress})")
            manager.schedule_restore(self.shortcut.key)
        else:
            logger.warning(f"[{self.shortcut.key}] manager 引用丢失，无法 restore")
