# coding: utf-8
"""
快捷键管理器（重构版）

统一管理多个快捷键，处理键盘和鼠标事件，支持：
1. 多快捷键并发处理
2. 防止不同按键互相干扰
3. restore 功能的防自捕获逻辑
4. hold_mode 和 click_mode 支持
"""
from __future__ import annotations
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Dict, List, Optional

from pynput import keyboard, mouse

from . import logger
from core.client.shortcut.key_mapper import *
from core.client.shortcut.key_mapper import KeyMapper, RESTORABLE_KEY_OBJECTS
from core.client.shortcut.emulator import ShortcutEmulator
from core.client.shortcut.event_handler import ShortcutEventHandler
from core.client.shortcut.task import ShortcutTask

if TYPE_CHECKING:
    from core.client.shortcut.shortcut_config import Shortcut
    from core.client.state import ClientState
    from core.client.app import CapsWriterClient



class ShortcutManager:
    """
    快捷键管理器

    统一管理多个快捷键，使用 pynput 监听键盘和鼠标事件。
    Win32 低级钩子回调（win32_event_filter）仅做极速判断与事件抑制，
    所有录音启动/取消/完成及 UI 通知均投递至单线程 FIFO 分发池异步执行，
    防止超时触发 Windows LowLevelHooksTimeout 被静默摘钩。
    """

    RESTORE_FLAG_TTL_SECONDS = 2.0

    def __init__(self, app: CapsWriterClient, shortcuts: List[Shortcut]):
        """
        初始化快捷键管理器

        Args:
            app: 客户端 App 实例
            shortcuts: 快捷键配置列表
        """
        self.app = app
        self.shortcuts = shortcuts

        # 监听器
        self.keyboard_listener: Optional[keyboard.Listener] = None
        self.mouse_listener: Optional[mouse.Listener] = None

        # 快捷键任务映射（key -> ShortcutTask）
        self.tasks: Dict[str, ShortcutTask] = {}

        # 通用后台线程池（按键补发、延迟恢复等）
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix='ShortcutWorker')
        # 严格 FIFO 顺序的事件分发线程池（把业务从 Win32 LL 钩子线程卸载出去，且保持按下/松开顺序）
        self._dispatch_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='ShortcutDispatch')

        # 按键模拟器
        self._emulator = ShortcutEmulator()

        # 按键恢复状态追踪（带锁 + 引用计数时间戳 + TTL 过期，防竞态或永久卡死）
        self._restore_lock = threading.Lock()
        self._restoring_counts: Dict[str, List[float]] = {}
        self._keyboard_controller = keyboard.Controller()

        # 事件处理器
        self._event_handler = ShortcutEventHandler(self.tasks, self._pool, self._emulator)

        # 初始化快捷键任务
        self._init_tasks()

    @property
    def state(self) -> ClientState:
        """快捷访问状态单例"""
        return self.app.state

    def _init_tasks(self) -> None:
        """初始化所有快捷键任务"""
        from config_client import ClientConfig as Config

        for shortcut in self.shortcuts:
            if not shortcut.enabled:
                continue

            task = ShortcutTask(self.app, shortcut)
            task._manager_ref = lambda: self  # 引用，用于回调
            task.pool = self._pool
            task.threshold = shortcut.get_threshold(Config.threshold)
            self.tasks[shortcut.key] = task

    def _dispatch(self, fn, *args, **kwargs) -> None:
        """将钩子事件安全卸载至 FIFO 工作线程，避免阻塞 Win32 低级钩子。"""
        def _safe_run() -> None:
            try:
                fn(*args, **kwargs)
            except Exception as e:      # noqa: BLE001
                logger.error(f"快捷键事件异步分发执行出错: {e}", exc_info=True)

        try:
            self._dispatch_pool.submit(_safe_run)
        except RuntimeError:
            # 退出阶段线程池已关闭，直接忽略
            pass

    def trigger_remote_start(self, *, source: str = 'remote') -> None:
        """线程安全地通过 FIFO 分发池触发远程开始录音（供 UDP 等外部控制器调用）"""
        def _do_start() -> None:
            if not self.tasks:
                logger.debug(f"{source} 控制：无可用快捷键任务，忽略 START 命令")
                return
            first_task = next(iter(self.tasks.values()))
            if first_task.launch():
                logger.info(f"{source} 控制：开始录音")
            else:
                logger.debug(f"{source} 控制：忽略 START 命令（已在录音中）")

        self._dispatch(_do_start)

    def trigger_remote_stop(self, *, source: str = 'remote') -> None:
        """线程安全地通过 FIFO 分发池触发远程停止录音，强制 restore_key=False 不翻转 CapsLock"""
        def _do_stop() -> None:
            stopped = False
            for task in self.tasks.values():
                if task.is_recording:
                    task.finish(restore_key=False)
                    stopped = True
                    break
            if stopped:
                logger.info(f"{source} 控制：停止录音")
            else:
                logger.debug(f"{source} 控制：忽略 STOP 命令（未在录音）")

        self._dispatch(_do_stop)

    # ========== 监听器创建 ==========

    def create_keyboard_filter(self):
        """创建键盘事件过滤器（非阻塞：极速判断后卸载至后台 FIFO 线程）"""
        def win32_event_filter(msg, data):
            # 只处理 KEYDOWN 和 KEYUP 消息
            if msg not in KEYBOARD_MESSAGES:
                return True

            key_name = KeyMapper.vk_to_name(data.vkCode)

            # 防自捕获检查
            if self._check_emulating(key_name, msg):
                return True
            if self._check_restoring(key_name, msg):
                return True

            # 查找匹配的快捷键
            task = self.tasks.get(key_name)
            if task is None:
                return True

            event_time = time.time()
            # 立即卸载业务处理，不在低级钩子回调内执行任何重操作或跨线程 IPC
            if msg in KEY_DOWN_MESSAGES:
                self._dispatch(self._event_handler.handle_keydown, key_name, task, event_time)
            elif msg in KEY_UP_MESSAGES:
                self._dispatch(self._event_handler.handle_keyup, key_name, task, event_time)

            # 阻塞事件（必须在钩子回调内同步调用）
            if task.shortcut.suppress and self.keyboard_listener:
                self.keyboard_listener.suppress_event()

            return True

        return win32_event_filter

    def create_mouse_filter(self):
        """创建鼠标事件过滤器（显式校验 XBUTTON1/XBUTTON2，非阻塞卸载）"""
        def win32_event_filter(msg, data):
            # 只处理 XBUTTON 消息
            if msg not in MOUSE_MESSAGES:
                return True

            # 显式校验 XBUTTON1 / XBUTTON2，绝不把未知扩展键盲目归类为 x2
            xbutton = (data.mouseData >> 16) & 0xFFFF
            if xbutton == XBUTTON1:
                button_name = 'x1'
            elif xbutton == XBUTTON2:
                button_name = 'x2'
            else:
                return True

            # 防自捕获检查
            if self._check_emulating(button_name, msg, is_mouse=True):
                return True

            # 查找匹配的快捷键
            task = self.tasks.get(button_name)
            if task is None:
                return True

            event_time = time.time()
            if msg == WM_XBUTTONDOWN:
                self._dispatch(self._event_handler.handle_keydown, button_name, task, event_time)
            elif msg == WM_XBUTTONUP:
                self._dispatch(self._handle_mouse_keyup, button_name, task, event_time)

            # 阻塞事件
            if task.shortcut.suppress and self.mouse_listener:
                self.mouse_listener.suppress_event()

            return True

        return win32_event_filter

    def _handle_mouse_keyup(self, button_name: str, task, event_time: Optional[float] = None) -> None:
        """处理鼠标按键释放事件"""
        now = event_time if event_time is not None else time.time()

        # 单击模式复用统一事件处理器状态机
        if not task.shortcut.hold_mode:
            self._event_handler.handle_keyup(button_name, task, now)
            return

        # 长按模式
        if not task.is_recording:
            return

        duration = now - task.recording_start_time
        logger.debug(f"[{button_name}] 松开按键，持续时间: {duration:.3f}s")

        if duration < task.threshold:
            task.cancel()
            if task.shortcut.suppress:
                logger.debug(f"[{button_name}] 安排异步补发鼠标按键")
                self._pool.submit(self._emulator.emulate_mouse_click, button_name)
        else:
            task.finish()

    # ========== 按键恢复管理 ==========

    def _prune_restoring_locked(self, key: str, now: float) -> List[float]:
        stamps = self._restoring_counts.get(key)
        if not stamps:
            return []
        cutoff = now - self.RESTORE_FLAG_TTL_SECONDS
        fresh = [t for t in stamps if t >= cutoff]
        if fresh:
            self._restoring_counts[key] = fresh
        else:
            self._restoring_counts.pop(key, None)
        return fresh

    def schedule_restore(self, key: str) -> bool:
        """
        安排切换键恢复（完整支持 caps_lock / num_lock / scroll_lock，线程安全引用计数）。

        Args:
            key: 要恢复的按键

        Returns:
            是否成功安排恢复
        """
        key_obj = RESTORABLE_KEY_OBJECTS.get(key) or KeyMapper.name_to_key(key)
        if key_obj is None:
            logger.warning(f"[{key}] 无法识别的可恢复按键，跳过恢复")
            return False

        now = time.monotonic()
        with self._restore_lock:
            stamps = self._prune_restoring_locked(key, now)
            stamps.append(now)
            self._restoring_counts[key] = stamps

        def do_restore():
            time.sleep(0.05)  # 延迟 50ms
            try:
                self._keyboard_controller.press(key_obj)
                self._keyboard_controller.release(key_obj)
                logger.debug(f"[{key}] 切换键状态已恢复")
            except Exception as e:
                self.clear_restoring_flag(key)
                logger.warning(f"[{key}] 恢复切换键状态失败: {e}")

        try:
            self._pool.submit(do_restore)
            return True
        except RuntimeError:
            self.clear_restoring_flag(key)
            return False

    def is_restoring(self, key: str) -> bool:
        """检查是否正在恢复指定按键（线程安全，带 TTL 清理）"""
        now = time.monotonic()
        with self._restore_lock:
            return bool(self._prune_restoring_locked(key, now))

    def clear_restoring_flag(self, key: str) -> None:
        """消费一次恢复标志（引用计数减 1）"""
        now = time.monotonic()
        with self._restore_lock:
            stamps = self._prune_restoring_locked(key, now)
            if stamps:
                stamps.pop(0)
                if not stamps:
                    self._restoring_counts.pop(key, None)

    # ========== 防自捕获检查 ==========

    def _check_emulating(self, key_name: str, msg: int, is_mouse: bool = False) -> bool:
        """检查是否正在模拟按键"""
        if not self._emulator.is_emulating(key_name):
            return False

        # 松开时消费一次计数
        if is_mouse:
            if msg == WM_XBUTTONUP:
                self._emulator.clear_emulating_flag(key_name)
        else:
            if msg in (WM_KEYUP, WM_SYSKEYUP):
                self._emulator.clear_emulating_flag(key_name)

        return True  # 放行

    def _check_restoring(self, key_name: str, msg: int) -> bool:
        """检查是否正在恢复按键"""
        if not self.is_restoring(key_name):
            return False

        if msg in (WM_KEYUP, WM_SYSKEYUP):
            self.clear_restoring_flag(key_name)

        return True  # 放行

    # ========== 公共接口 ==========

    def start(self) -> None:
        """启动所有监听器"""
        has_keyboard = any(s.type == 'keyboard' for s in self.shortcuts if s.enabled)
        has_mouse = any(s.type == 'mouse' for s in self.shortcuts if s.enabled)

        if has_keyboard:
            if self.keyboard_listener and self.keyboard_listener.is_alive():
                logger.debug("键盘监听器已在运行，跳过启动")
            else:
                self.keyboard_listener = keyboard.Listener(
                    win32_event_filter=self.create_keyboard_filter()
                )
                self.keyboard_listener.start()
                logger.info("键盘监听器已启动")

        if has_mouse:
            if self.mouse_listener and self.mouse_listener.is_alive():
                logger.debug("鼠标监听器已在运行，跳过启动")
            else:
                self.mouse_listener = mouse.Listener(
                    win32_event_filter=self.create_mouse_filter()
                )
                self.mouse_listener.start()
                logger.info("鼠标监听器已启动")

        # 打印所有启用的快捷键
        for shortcut in self.shortcuts:
            if shortcut.enabled:
                mode = "长按" if shortcut.hold_mode else "单击"
                toggle = "可恢复" if shortcut.is_toggle_key() else "普通键"
                logger.info(f"  [{shortcut.key}] {mode}模式, 阻塞:{shortcut.suppress}, {toggle}")

    def stop(self) -> None:
        """停止所有监听器和清理资源"""
        if self.keyboard_listener:
            try:
                self.keyboard_listener.stop()
                logger.debug("键盘监听器已停止")
            except Exception:
                pass
            finally:
                self.keyboard_listener = None
                
        if self.mouse_listener:
            try:
                self.mouse_listener.stop()
                logger.debug("鼠标监听器已停止")
            except Exception:
                pass
            finally:
                self.mouse_listener = None

        # 取消所有任务
        for task in self.tasks.values():
            if task.is_recording:
                task.cancel()

        # 关闭线程池
        self._dispatch_pool.shutdown(wait=False)
        self._pool.shutdown(wait=False)
        logger.debug("快捷键管理器线程池已关闭")
