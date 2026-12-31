# coding: utf-8
"""
按键模拟器

负责异步模拟键盘和鼠标按键输入（线程安全引用计数 + TTL 防卡死，未映射按键绝不污染标记）。
"""

import threading
import time
from typing import Dict, List

from pynput import keyboard, mouse
from . import logger
from core.client.shortcut.key_mapper import KeyMapper


class ShortcutEmulator:
    """
    快捷键模拟器

    使用常驻的 controller 对象，避免重复创建开销；
    以带锁的时间戳队列（引用计数 + 超时自动过期）区分自注入按键事件，防止快速连按竞态或标志永久卡死。
    """

    FLAG_TTL_SECONDS = 2.0

    def __init__(self):
        """初始化模拟器"""
        self._keyboard_controller = keyboard.Controller()
        self._mouse_controller = mouse.Controller()
        self._lock = threading.Lock()
        self._emulating_counts: Dict[str, List[float]] = {}

    def _prune_locked(self, key_name: str, now: float) -> List[float]:
        stamps = self._emulating_counts.get(key_name)
        if not stamps:
            return []
        cutoff = now - self.FLAG_TTL_SECONDS
        fresh = [t for t in stamps if t >= cutoff]
        if fresh:
            self._emulating_counts[key_name] = fresh
        else:
            self._emulating_counts.pop(key_name, None)
        return fresh

    def _mark_emulating(self, key_name: str) -> None:
        now = time.monotonic()
        with self._lock:
            stamps = self._prune_locked(key_name, now)
            stamps.append(now)
            self._emulating_counts[key_name] = stamps

    def is_emulating(self, key_name: str) -> bool:
        """检查是否正在模拟指定按键（线程安全，自动清理超时残留）"""
        now = time.monotonic()
        with self._lock:
            return bool(self._prune_locked(key_name, now))

    def clear_emulating_flag(self, key_name: str) -> None:
        """消费一次模拟标志（引用计数减 1）"""
        now = time.monotonic()
        with self._lock:
            stamps = self._prune_locked(key_name, now)
            if stamps:
                stamps.pop(0)
                if not stamps:
                    self._emulating_counts.pop(key_name, None)

    def emulate_key(self, key_name: str) -> bool:
        """
        异步模拟键盘按键

        Args:
            key_name: 按键名称（如 'caps_lock', 'f12', 'numpad0'）

        Returns:
            是否成功执行补发
        """
        # 先解析按键对象，未映射按键绝不写入 _emulating_counts，避免永久屏蔽该键
        key_obj = KeyMapper.name_to_key(key_name)
        if key_obj is None:
            logger.warning(f"[{key_name}] 无法识别的按键，跳过补发")
            return False

        self._mark_emulating(key_name)
        try:
            self._keyboard_controller.press(key_obj)
            self._keyboard_controller.release(key_obj)
            logger.debug(f"[{key_name}] 补发按键成功")
            return True
        except Exception as e:
            self.clear_emulating_flag(key_name)
            logger.warning(f"[{key_name}] 补发按键失败: {e}")
            return False

    def emulate_mouse_click(self, button_name: str) -> bool:
        """
        异步模拟鼠标按键

        Args:
            button_name: 鼠标按键名称（'x1' 或 'x2'）

        Returns:
            是否成功执行补发
        """
        button_map = {
            'x1': mouse.Button.x1,
            'x2': mouse.Button.x2,
        }
        button = button_map.get(button_name)
        if button is None:
            logger.warning(f"[{button_name}] 无法识别的鼠标按键，跳过补发")
            return False

        self._mark_emulating(button_name)
        try:
            self._mouse_controller.press(button)
            self._mouse_controller.release(button)
            logger.debug(f"[{button_name}] 补发鼠标按键成功")
            return True
        except Exception as e:
            self.clear_emulating_flag(button_name)
            logger.warning(f"[{button_name}] 补发鼠标按键失败: {e}")
            return False
