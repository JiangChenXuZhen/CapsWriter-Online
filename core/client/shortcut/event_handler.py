# coding: utf-8
"""
事件处理器

处理键盘和鼠标事件的逻辑（支持长按模式与确定性单击模式状态机）
"""

import time
from typing import Optional
from . import logger


class ShortcutEventHandler:
    """
    快捷键事件处理器

    处理按键按下和释放的逻辑，包括录音启动、取消、完成等
    """

    def __init__(self, tasks, pool, emulator):
        """
        初始化事件处理器

        Args:
            tasks: 快捷键任务字典
            pool: 线程池
            emulator: 快捷键模拟器
        """
        self.tasks = tasks
        self.pool = pool
        self.emulator = emulator

    def handle_keydown(self, key_name, task, event_time: Optional[float] = None) -> None:
        """处理按键按下事件"""
        now = event_time if event_time is not None else time.time()

        # 长按模式：同时校验全局状态与会话原子抢占，防止多快捷键并发启动多个录音器
        if task.shortcut.hold_mode:
            if not task.is_recording and not task.state.recording:
                task.launch()
            return

        # 单击模式（无竞态确定性状态机）：
        # - 忽略长按产生的重复 keydown
        # - 第 1 次点击按下即开始录音（降低首字延迟）；松开时长 <= threshold 保持录音，> threshold 视为长按误触取消
        # - 第 2 次点击松开时完成录音
        if task.pressed:
            return
        task.pressed = True
        task.released = False
        task._click_down_time = now
        task._click_was_recording = task.is_recording
        task._click_launched = False

        if not task._click_was_recording and not task.state.recording:
            task._click_launched = bool(task.launch())

    def handle_keyup(self, key_name, task, event_time: Optional[float] = None) -> None:
        """处理按键释放事件"""
        now = event_time if event_time is not None else time.time()

        # 单击模式
        if not task.shortcut.hold_mode:
            if not task.pressed:
                return
            task.pressed = False
            task.released = True
            hold_duration = max(0.0, now - getattr(task, '_click_down_time', now))
            was_recording = bool(getattr(task, '_click_was_recording', False))
            launched = bool(getattr(task, '_click_launched', False))
            task._click_was_recording = False
            task._click_launched = False

            if was_recording:
                if task.is_recording:
                    task.finish()
            elif launched:
                if hold_duration > task.threshold:
                    logger.debug(
                        f"[{key_name}] 单击模式按住时间过长 ({hold_duration:.3f}s > {task.threshold:.3f}s)，取消录音"
                    )
                    task.cancel()
            return

        # 长按模式
        if not task.is_recording:
            return

        duration = now - task.recording_start_time
        logger.debug(f"[{key_name}] 松开，持续时间: {duration:.2f}s")

        if duration < task.threshold:
            self._handle_short_press(key_name, task)
        else:
            task.finish()

    def _handle_short_press(self, key_name, task) -> None:
        """处理短按情况"""
        cancel_start = time.perf_counter()
        task.cancel()
        cancel_time = (time.perf_counter() - cancel_start) * 1000
        logger.debug(f"[{key_name}] task.cancel() 耗时: {cancel_time:.2f}ms")

        if task.shortcut.suppress:
            logger.debug(f"[{key_name}] 安排异步补发按键")
            self.pool.submit(self.emulator.emulate_key, key_name)
