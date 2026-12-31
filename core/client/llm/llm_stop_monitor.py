"""
LLM 输出中断监控

监听用户按下中断键（默认 ESC），停止 LLM 流式输出

使用 pynput GlobalHotKeys 替代 keyboard 库
"""
import threading
from typing import Optional
from config_client import ClientConfig as Config
from . import logger


class StopMonitor:
    """LLM 输出中断监控类"""

    def __init__(self):
        # 全局停止事件（ESC 键触发）
        self._stop_event = threading.Event()
        # 兼容保留线程局部存储；跨线程任务请显式传入 stop_event
        self._thread_local = threading.local()
        # 快捷键管理器引用与已注册的键名（退出时仅注销自身，绝不停掉全局单例）
        self._hotkey_manager = None
        self._registered_key: Optional[str] = None
        self._is_running = False

    def should_stop(self, stop_event: Optional[threading.Event] = None) -> bool:
        """
        检查是否应该停止输出

        Args:
            stop_event: 显式传入的当前任务停止事件（跨线程安全，优先级最高）

        Returns:
            True 表示应该停止
        """
        if stop_event is not None and stop_event.is_set():
            return True

        # 兼容未显式传参的同线程调用
        local_stop = getattr(self._thread_local, 'stop_event', None)
        if local_stop and local_stop.is_set():
            return True

        # 检查全局停止标志（ESC 键触发）
        return self._stop_event.is_set()

    def reset(self, stop_event: Optional[threading.Event] = None):
        """重置停止标志（开始新的输出前调用）"""
        self._stop_event.clear()
        if stop_event is not None:
            stop_event.clear()
        local_stop = getattr(self._thread_local, 'stop_event', None)
        if local_stop:
            local_stop.clear()

    def create_stop_callback(self) -> 'threading.Event':
        """
        为新的 LLM 任务创建独立的停止事件

        Returns:
            停止事件对象（请显式传递到跨线程执行的 handler.process 中）
        """
        stop_event = threading.Event()
        self._thread_local.stop_event = stop_event
        return stop_event

    def on_stop_pressed(self):
        """用户按下中断键时的回调"""
        logger.debug("检测到 ESC 键按下，停止 LLM 输出")
        self._stop_event.set()

    @staticmethod
    def _format_hotkey(raw_key: str) -> str:
        """将配置中的按键名转为 pynput 合法格式（单字符不加尖括号，特殊键如 esc -> <esc>）"""
        key = str(raw_key or 'esc').lower().strip()
        if not key:
            return '<esc>'
        if '+' in key or (key.startswith('<') and key.endswith('>')) or len(key) == 1:
            return key
        return f'<{key}>'

    def start(self):
        """启动中断键监控"""
        if self._is_running:
            return

        try:
            from core.client.global_hotkey import get_global_hotkey_manager

            self._hotkey_manager = get_global_hotkey_manager()
            stop_key = self._format_hotkey(Config.llm_stop_key)

            if self._hotkey_manager.register(stop_key, self.on_stop_pressed):
                self._registered_key = stop_key
                self._hotkey_manager.start()
                self._is_running = True
                logger.debug(f"LLM 中断键监控已启动: {stop_key}")
            else:
                logger.warning(f"注册 LLM 中断键失败: {stop_key}")
        except Exception as e:
            logger.warning(f"启动 LLM 中断键监控失败: {e}")

    def stop(self):
        """停止中断键监控（仅注销本监控器注册的热键，不影响其他全局快捷键）"""
        if self._hotkey_manager and self._is_running:
            try:
                if self._registered_key:
                    self._hotkey_manager.unregister(self._registered_key)
                self._registered_key = None
                self._is_running = False
                logger.debug("LLM 中断键监控已停止")
            except Exception as e:
                logger.warning(f"停止 LLM 中断键监控失败: {e}")
