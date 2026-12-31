from __future__ import annotations
"""
Toast 消息管理器模块

提供 ToastMessageManager 单例类，管理所有 Toast 窗口的生命周期。
"""
import logging
import threading
import tkinter as tk
from queue import Empty, Queue
from dataclasses import dataclass
from typing import Any, Literal, Optional, Callable, Union, List, Dict, TYPE_CHECKING
import sys
import os

# 直接运行时，将项目根目录添加到 sys.path
if __name__ == "__main__":
    file_dir = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.dirname(os.path.dirname(file_dir))
    if project_root not in sys.path:
        sys.path.insert(0, project_root)
    from core.ui.toast_text import ToastWindowText
    from core.ui.toast_label import ToastWindowLabel
    from core.ui.toast_constants import (
        QUEUE_POLL_INTERVAL_MS,
        DEFAULT_DURATION_MS,
        DEFAULT_INITIAL_WIDTH,
        TK_SCALING_FACTOR,
    )
    from core.ui.toast_logger import get_toast_logger
else:
    from .toast_text import ToastWindowText
    from .toast_label import ToastWindowLabel
    from .toast_constants import (
        QUEUE_POLL_INTERVAL_MS,
        DEFAULT_DURATION_MS,
        DEFAULT_INITIAL_WIDTH,
        TK_SCALING_FACTOR,
    )
    from .toast_logger import get_toast_logger

# 用于类型注解的前向引用
if TYPE_CHECKING:
    from .toast_base import ToastWindowBase


# 配置日志（智能检测主程序配置）
logger = get_toast_logger(__name__)


# ============================================================
# 数据类
# ============================================================

@dataclass
class ToastMessage:
    """Toast 消息配置数据类

    Attributes:
        text: 消息文本内容
        font_size: 字体大小（像素）
        font_family: 字体名称，空字符串使用系统默认
        bg: 背景颜色（十六进制或颜色名）
        fg: 前景色（文字颜色）
        duration: 显示时长（毫秒）
        initial_width: 初始宽度，0-1 为屏幕比例，>1 为像素值
        initial_height: 初始高度，0 表示自动计算
        streaming: 是否为流式模式
        window_type: 窗口类型 ('text' 或 'label')
        stop_callback: 窗口关闭时的回调函数
        markdown: 是否启用 Markdown 渲染
    """
    text: str
    font_size: int = 14
    font_family: str = ''
    bg: str = '#075077'
    fg: str = 'white'
    duration: int = DEFAULT_DURATION_MS
    initial_width: Union[float, int] = DEFAULT_INITIAL_WIDTH
    initial_height: int = 0
    streaming: bool = False
    window_type: Literal['text', 'label'] = 'text'
    stop_callback: Optional[Callable[[], None]] = None
    markdown: bool = False
    editable: bool = False  # Markdown 渲染后是否允许编辑


# ============================================================
# Toast 消息管理器
# ============================================================

class ToastMessageManager:
    """Toast 消息管理器（单例模式）

    在独立的线程中运行 Tkinter 主循环，管理所有 Toast 窗口的生命周期。

    Features:
        - 单例模式，确保只有一个 Tkinter 主循环
        - 消息队列，支持并发添加消息
        - 活动窗口跟踪，支持流式输出更新
        - UUID 消息标识，精确匹配和操作
    """

    _instance: Optional[ToastMessageManager] = None
    _lock = threading.Lock()
    _external_root: Optional[tk.Tk] = None      # 界面模式下复用界面的 Tk 根窗口（见 use_root）

    @classmethod
    def use_root(cls, root: tk.Tk) -> None:
        """
        让 Toast 复用调用方（图形界面主线程）已有的 Tk 根窗口，不再另起一个线程跑第二个 Tk。

        同一进程里有两个 Tk 解释器分处两个线程时，tkinter 里不带 master 的调用（字体、变量等）会落到
        「默认根窗口」上，从而跨线程操作别的解释器，报「main thread is not in main loop」，Toast 弹不出来。
        必须在界面主线程调用，且早于第一条 Toast。
        """
        with cls._lock:
            cls._instance = None
            cls._external_root = root
        cls()       # 立刻在当前（界面）线程里建好，免得第一条 Toast 从别的线程触发初始化

    @classmethod
    def release_root(cls) -> None:
        """界面销毁前调用：停掉队列轮询，丢掉单例"""
        with cls._lock:
            inst = cls._instance
            if inst is not None:
                inst.is_running = False
                with inst._state_lock:
                    for ev in inst._ready_events.values():
                        ev.set()
                    inst._ready_events.clear()
                    inst._windows_by_id.clear()
            cls._instance = None
            cls._external_root = None

    def __new__(cls) -> ToastMessageManager:
        with cls._lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._initialized = False
            return cls._instance

    def __init__(self) -> None:
        if self._initialized:
            return

        self._initialized = True
        self.message_queue: Queue[Any] = Queue()
        self.is_running = False
        self.active_windows: List = []  # 仅在 Tk 线程读写
        self._state_lock = threading.Lock()
        self._windows_by_id: Dict[str, Any] = {}
        self._ready_events: Dict[str, threading.Event] = {}
        self.root: Optional[tk.Tk] = None

        if ToastMessageManager._external_root is not None:
            # 复用界面的 Tk：本线程就是界面线程，直接用 after 轮询队列
            self.root = ToastMessageManager._external_root
            self.manager_thread = threading.current_thread()
            self.is_running = True
            self.root.after(0, self._process_queue)
            return

        # 在子线程中启动 Tkinter
        self.manager_thread = threading.Thread(
            target=self._run_manager,
            daemon=True,
            name="ToastManagerThread"
        )
        self.manager_thread.start()

    def _run_manager(self) -> None:
        """在子线程中运行 Tkinter 主循环"""
        # 创建隐藏的主窗口
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.tk.call('tk', 'scaling', TK_SCALING_FACTOR)

        # 设置窗口关闭时的行为
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        # 开始处理队列
        self.is_running = True
        self._process_queue()

        # 启动 Tkinter 主循环
        self.root.mainloop()

    def _on_close(self) -> None:
        """关闭所有窗口并退出"""
        self.is_running = False

        for window in self.active_windows[:]:
            try:
                window.window.destroy()
            except tk.TclError:
                pass

        self.active_windows.clear()
        with self._state_lock:
            for ev in self._ready_events.values():
                ev.set()
            self._ready_events.clear()
            self._windows_by_id.clear()

        if self.root:
            self.root.quit()

    def _create_window_on_tk(self, msg: ToastMessage) -> None:
        """在 Tk 线程中创建单个 Toast 窗口并唤醒等待者"""
        msg_id = getattr(msg, '_id', 'unknown')
        toast_window = None
        try:
            WindowClass = ToastWindowLabel if msg.window_type == 'label' else ToastWindowText
            toast_window = WindowClass(
                self.root,
                msg.text,
                msg.font_size,
                msg.font_family,
                msg.bg,
                msg.fg,
                msg.duration,
                msg.initial_width,
                msg.initial_height,
                streaming=msg.streaming,
                stop_callback=msg.stop_callback,
                markdown=msg.markdown,
                editable=msg.editable
            )
            toast_window._msg_id = msg_id
            self.active_windows.append(toast_window)
            with self._state_lock:
                self._windows_by_id[msg_id] = toast_window

            # 仅在顶层 Toplevel 自身销毁时移除，避免子控件（如切换 Markdown）<Destroy> 冒泡误移除
            toast_window.window.bind(
                '<Destroy>',
                lambda event, w=toast_window: self._remove_window(w) if event.widget is w.window else None,
                add='+'
            )
        finally:
            with self._state_lock:
                ev = self._ready_events.get(msg_id)
                if ev is not None:
                    ev.set()

    def _find_window_on_tk(self, msg_id: str):
        for window in self.active_windows:
            if getattr(window, '_msg_id', None) == msg_id:
                return window
        return None

    def _update_window_on_tk(self, msg_id: str, new_text: str) -> None:
        window = self._find_window_on_tk(msg_id)
        if window is None:
            logger.warning(f"未找到消息 ID: {msg_id[:8]}")
            return
        if self._window_exists(window):
            window.update_text(new_text)

    def _finish_window_on_tk(self, msg_id: str) -> None:
        window = self._find_window_on_tk(msg_id)
        if window is None:
            logger.warning(f"未找到消息 ID: {msg_id[:8]}")
            return
        if self._window_exists(window) and window.streaming:
            window.finish()

    def _close_window_on_tk(self, msg_id: str) -> None:
        window = self._find_window_on_tk(msg_id)
        if window is None:
            logger.warning(f"未找到消息 ID: {msg_id[:8]}")
            return
        try:
            window.window.destroy()
        except tk.TclError:
            pass
        self._remove_window(window)

    def _process_queue(self) -> None:
        """在 Tk 线程中串行处理队列中的创建/更新/完成/关闭指令"""
        try:
            batch = []
            for _ in range(64):
                try:
                    batch.append(self.message_queue.get_nowait())
                except Empty:
                    break

            # 合并同一窗口连续的流式 update 指令，减少高频率输出时的 Tk 重绘压力
            coalesced = []
            for item in batch:
                if (
                    isinstance(item, tuple)
                    and item[0] == 'update'
                    and coalesced
                    and isinstance(coalesced[-1], tuple)
                    and coalesced[-1][0] == 'update'
                    and coalesced[-1][1] == item[1]
                ):
                    coalesced[-1] = item
                else:
                    coalesced.append(item)

            for item in coalesced:
                try:
                    if isinstance(item, ToastMessage):
                        self._create_window_on_tk(item)
                    elif isinstance(item, tuple) and item:
                        op = item[0]
                        if op == 'create':
                            self._create_window_on_tk(item[1])
                        elif op == 'update':
                            self._update_window_on_tk(item[1], item[2])
                        elif op == 'finish':
                            self._finish_window_on_tk(item[1])
                        elif op == 'close':
                            self._close_window_on_tk(item[1])
                except Exception as e:
                    logger.warning(f"处理 Toast 指令时出错: {e}")

            # 清理已销毁的窗口
            alive = []
            dead = []
            for w in self.active_windows:
                if self._window_exists(w):
                    alive.append(w)
                else:
                    dead.append(w)
            self.active_windows = alive
            if dead:
                with self._state_lock:
                    for w in dead:
                        mid = getattr(w, '_msg_id', None)
                        if mid is not None:
                            self._windows_by_id.pop(mid, None)
                            ev = self._ready_events.pop(mid, None)
                            if ev is not None:
                                ev.set()

        except Exception as e:
            logger.warning(f"处理队列消息时出错: {e}")

        # 继续处理队列
        if self.is_running and self.root:
            try:
                self.root.after(QUEUE_POLL_INTERVAL_MS, self._process_queue)
            except tk.TclError:
                self.is_running = False

    def _window_exists(self, window) -> bool:
        """检查窗口是否存在（仅在 Tk 线程调用）"""
        try:
            return bool(window.window.winfo_exists())
        except tk.TclError:
            return False

    def _remove_window(self, window) -> None:
        """从活动窗口列表中移除窗口（仅在 Tk 线程调用）"""
        if window in self.active_windows:
            self.active_windows.remove(window)
        mid = getattr(window, '_msg_id', None)
        if mid is not None:
            with self._state_lock:
                self._windows_by_id.pop(mid, None)
                ev = self._ready_events.pop(mid, None)
                if ev is not None:
                    ev.set()

    def add_message(self, msg: ToastMessage) -> Optional[str]:
        """添加 ToastMessage 对象到队列（线程安全）

        Args:
            msg: Toast 消息配置对象

        Returns:
            消息唯一标识符（用于后续更新、完成、关闭操作）
        """
        import uuid
        msg_id = str(uuid.uuid4())
        msg._id = msg_id  # 添加唯一标识符
        with self._state_lock:
            self._ready_events[msg_id] = threading.Event()
        self.message_queue.put(msg)
        return msg_id

    def update_toast(self, msg_id: str, new_text: str) -> None:
        """更新指定 ID 的 Toast 文字（线程安全，统一投递至 Tk 线程执行）

        Args:
            msg_id: 消息唯一标识符
            new_text: 新的完整文本内容
        """
        self.message_queue.put(('update', msg_id, new_text))

    def finish_toast(self, msg_id: str) -> None:
        """完成指定 ID 的 Toast 的流式输出（线程安全，统一投递至 Tk 线程执行）

        Args:
            msg_id: 消息唯一标识符
        """
        self.message_queue.put(('finish', msg_id))

    def close_toast(self, msg_id: str) -> None:
        """关闭指定 ID 的 Toast（线程安全，统一投递至 Tk 线程执行）

        Args:
            msg_id: 消息唯一标识符
        """
        self.message_queue.put(('close', msg_id))

    async def wait_for_window(self, msg_id: str, timeout: float = 1.0) -> Optional[ToastWindowBase]:
        """异步等待指定 ID 的窗口创建完成（使用 threading.Event 同步，不跨线程遍历 Tk 状态）

        Args:
            msg_id: 消息唯一标识符
            timeout: 超时时间（秒）

        Returns:
            窗口对象，如果超时或创建失败则返回 None
        """
        import asyncio

        with self._state_lock:
            existing = self._windows_by_id.get(msg_id)
            if existing is not None:
                return existing
            ev = self._ready_events.get(msg_id)

        if ev is None:
            logger.warning(f"等待窗口失败（未知消息 ID）: {msg_id[:8]}")
            return None

        ready = ev.is_set() or await asyncio.to_thread(ev.wait, timeout)
        with self._state_lock:
            window = self._windows_by_id.get(msg_id)
            if window is None and ready:
                self._ready_events.pop(msg_id, None)
        if window is not None:
            return window

        logger.warning(f"等待窗口超时: {msg_id[:8]}")
        return None
