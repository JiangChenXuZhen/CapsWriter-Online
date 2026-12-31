# coding: utf-8
"""
客户端状态管理模块

提供 ClientState 类用于管理客户端的全局状态。
使用 dataclass 提供类型安全和清晰的状态定义。
"""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Optional, Dict, Any, Tuple

if TYPE_CHECKING:
    import sounddevice as sd
    from .app import CapsWriterClient

from rich.console import Console
from rich.theme import Theme

from . import logger
from .events import bus


# 配置 Rich console
_theme = Theme({
    'markdown.code': 'cyan',
    'markdown.item.number': 'yellow'
})
console = Console(highlight=False, soft_wrap=True, theme=_theme)


@dataclass
class ClientState:
    """
    客户端运行状态

    管理客户端运行过程中的所有共享状态，包括事件循环、消息队列、
    音频流和录音状态等。

    Attributes:
        loop: asyncio 事件循环
        queue_in: 音频数据输入队列
        queue_out: 识别结果队列。元素是 asyncio.Future[RecognitionMessage | None]，
            按松手顺序入队，ResultProcessor 依次等待并输出，保证快速连按时输出顺序不乱
        stream: 音频输入流
        recording: 是否正在录音
        recording_start_time: 录音开始时间戳
        audio_files: 任务ID到音频文件路径的映射
        last_recognition_text: 最近一次识别的最终文本（热词替换后），供"添加纠错记录"使用
    """

    queue_in: asyncio.Queue = field(default_factory=asyncio.Queue)
    queue_out: asyncio.Queue = field(default_factory=asyncio.Queue)
    stream: Optional[sd.InputStream] = None
    sample_rate: int = 48000
    app: Optional[CapsWriterClient] = None

    recording: bool = False
    recording_start_time: float = 0.0
    audio_files: Dict[str, Path] = field(default_factory=dict)

    # 单活录音会话协调状态（避免多快捷键 / 快速连按 / UDP 争抢同一 queue_in）
    _recording_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _session_seq: int = field(default=0, init=False, repr=False)
    _active_session_id: int = field(default=0, init=False, repr=False)
    _active_owner: Optional[object] = field(default=None, init=False, repr=False)
    _active_queue: Optional[asyncio.Queue] = field(default=None, init=False, repr=False)

    # 最近一次识别结果（用于手动添加纠错记录）
    last_recognition_text: Optional[str] = None
    
    # 最近一次输出内容（如果是 LLM 润色，则是润色结果；否则是原始识别结果）
    last_output_text: Optional[str] = None
    

    
    def reset(self) -> None:
        """
        重置状态
        
        清理所有状态，关闭音频流。用于重新初始化或退出时清理。
        """
        logger.debug("正在重置客户端状态...")

        # 关闭音频流
        if self.stream is not None:
            try:
                self.stream.close()
                logger.debug("音频流已关闭")
            except Exception:
                pass
            self.stream = None
        
        # 重置其他状态
        with self._recording_lock:
            self.recording = False
            self.recording_start_time = 0.0
            self._active_session_id = 0
            self._active_owner = None
            self._active_queue = None
        self.audio_files.clear()
        
        logger.debug("客户端状态重置完成")

    def begin_session(self, owner: object, start_time: float) -> Optional[Tuple[int, asyncio.Queue]]:
        """
        原子抢占单活录音会话，并为该次录音分配独立的 asyncio.Queue。

        若当前已有其他快捷键或 UDP 持有活跃会话，则返回 None（拒绝并发开启）。
        """
        with self._recording_lock:
            if self.recording:
                return None
            self._session_seq += 1
            session_id = self._session_seq
            session_queue: asyncio.Queue = asyncio.Queue()
            self._active_session_id = session_id
            self._active_owner = owner
            self._active_queue = session_queue
            self.recording = True
            self.recording_start_time = start_time
        logger.debug(f"录音会话已建立: session_id={session_id}, start_time={start_time:.2f}")
        bus.emit('recording', active=True)
        return session_id, session_queue

    def end_session(
        self,
        session_id: int,
        *,
        owner: Optional[object] = None,
    ) -> Tuple[Optional[asyncio.Queue], float]:
        """
        释放指定的活跃录音会话；若 session_id 或 owner 不匹配则不改动当前会话。
        """
        with self._recording_lock:
            if not self.recording or self._active_session_id != session_id:
                return None, 0.0
            if owner is not None and self._active_owner is not owner:
                return None, 0.0
            duration = (time.time() - self.recording_start_time) if self.recording_start_time > 0 else 0.0
            queue = self._active_queue
            self.recording = False
            self.recording_start_time = 0.0
            self._active_session_id = 0
            self._active_owner = None
            self._active_queue = None
        logger.debug(f"录音会话已结束: session_id={session_id}, duration={duration:.2f}s")
        bus.emit('recording', active=False)
        return queue, duration

    def enqueue_audio(self, data: Any, timestamp: float) -> bool:
        """
        将实时音频块安全投递到当前活跃会话的独立队列（线程安全，供 PortAudio 回调调用）。
        """
        with self._recording_lock:
            if not self.recording:
                return False
            target_queue = self._active_queue if self._active_queue is not None else self.queue_in

        loop = getattr(self.app, 'loop', None)
        if loop is None or target_queue is None or not loop.is_running():
            return False
        try:
            loop.call_soon_threadsafe(
                target_queue.put_nowait,
                {'type': 'data', 'time': timestamp, 'data': data},
            )
            return True
        except RuntimeError:
            return False
    
    def start_recording(self, start_time: float) -> None:
        """
        开始录音
        
        Args:
            start_time: 录音开始的时间戳
        """
        with self._recording_lock:
            self.recording = True
            self.recording_start_time = start_time
        logger.debug(f"录音状态已更新: recording=True, start_time={start_time:.2f}")
        bus.emit('recording', active=True)
    
    def stop_recording(self) -> float:
        """
        停止录音
        
        Returns:
            录音持续时间（秒）
        """
        with self._recording_lock:
            duration = 0.0
            if self.recording_start_time > 0:
                duration = time.time() - self.recording_start_time
            self.recording = False
            self.recording_start_time = 0.0
            self._active_session_id = 0
            self._active_owner = None
            self._active_queue = None
        logger.debug(f"录音状态已更新: recording=False, duration={duration:.2f}s")
        bus.emit('recording', active=False)
        return duration
    
    def register_audio_file(self, task_id: str, file_path: Path) -> None:
        """
        注册音频文件
        
        Args:
            task_id: 任务ID
            file_path: 音频文件路径
        """
        self.audio_files[task_id] = file_path
        logger.debug(f"注册音频文件: task_id={task_id}, path={file_path}")
    
    def pop_audio_file(self, task_id: str) -> Optional[Path]:
        """
        获取并移除音频文件路径
        
        Args:
            task_id: 任务ID
            
        Returns:
            音频文件路径，如果不存在则返回 None
        """
        file_path = self.audio_files.pop(task_id, None)
        if file_path:
            logger.debug(f"获取音频文件: task_id={task_id}, path={file_path}")
        return file_path

    def set_output_text(self, text: str) -> None:
        """
        设置最近一次输出文本
        
        Args:
            text: 输出文本内容
        """
        self.last_output_text = text



