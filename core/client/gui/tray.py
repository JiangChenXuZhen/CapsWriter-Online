# coding: utf-8
"""界面模式的系统托盘：左键 / 双击显示主窗口，右键菜单"""

from __future__ import annotations

import threading
from typing import Callable

from .. import logger
from .context import Ctx

TITLE = 'CapsWriter Online'


class Tray:
    def __init__(self, ctx: Ctx, show_window: Callable[[], None], quit_app: Callable[[], None]):
        self.ctx = ctx
        self._show = show_window
        self._quit = quit_app
        self._lock = threading.Lock()
        self.icon = None
        self.running = False

    def _app_call(self, method: str) -> Callable[[], None]:
        """托盘菜单项 → 异步派发给客户端，绝不在 pystray TrayIcon 线程内同步阻塞"""
        def run() -> None:
            if method == '_restart_audio':
                self.ctx.controller.reopen_audio()
                return
            app = self.ctx.controller.app
            if app is None:
                return

            def _worker() -> None:
                try:
                    getattr(app.tray, method)()
                except Exception as e:      # noqa: BLE001
                    logger.warning(f"托盘菜单 {method} 出错: {e}")

            threading.Thread(target=_worker, name=f'TrayAction-{method}', daemon=True).start()
        return run

    def start(self) -> bool:
        """启动托盘；pystray 不可用时返回 False（调用方据此决定是否允许隐藏窗口）"""
        try:
            import pystray
            from pystray import MenuItem as item
            from core.ui.tray import _create_icon
        except Exception as e:      # noqa: BLE001
            logger.warning(f"托盘不可用: {e}")
            return False

        post = self.ctx.bridge.post
        menu = pystray.Menu(
            item('显示主窗口', lambda icon, i: post(self._show), default=True),
            pystray.Menu.SEPARATOR,
            item('复制上次识别结果', lambda icon, i: self._app_call('_copy_last_result')()),
            item('打开今天的日记', lambda icon, i: self._app_call('_open_diary')()),
            item('编辑热词', lambda icon, i: self._app_call('_add_hotword')()),
            item('清除 LLM 对话记忆', lambda icon, i: self._app_call('_clear_memory')()),
            item('重开音频设备', lambda icon, i: self._app_call('_restart_audio')()),
            pystray.Menu.SEPARATOR,
            item('退出', lambda icon, i: post(self._quit)),
        )
        icon_path = str(self.ctx.base_dir / 'assets' / 'icon.ico')
        self._idle_image = _create_icon(icon_path)
        self._rec_image = self._with_red_dot(self._idle_image)
        icon = pystray.Icon('capswriter_online', self._idle_image, TITLE, menu)
        with self._lock:
            self.icon = icon
            self.running = True
        threading.Thread(target=icon.run, name='TrayIcon', daemon=True).start()
        return True

    @staticmethod
    def _with_red_dot(image):
        """在托盘图标右下角加一个红点，表示正在录音"""
        from PIL import ImageDraw
        img = image.copy().convert('RGBA')
        w, h = img.size
        r = max(4, w // 4)
        ImageDraw.Draw(img).ellipse([w - 2 * r - 1, h - 2 * r - 1, w - 2, h - 2], fill=(235, 40, 40, 255),
                                    outline=(255, 255, 255, 255), width=max(1, w // 32))
        return img

    def set_recording(self, active: bool) -> None:
        with self._lock:
            icon = self.icon
            if icon is None:
                return
            try:
                icon.icon = self._rec_image if active else self._idle_image
            except Exception:       # noqa: BLE001 — 换图标失败不影响听写
                pass

    def set_tooltip(self, text: str) -> None:
        with self._lock:
            icon = self.icon
            if icon is None:
                return
            try:
                icon.title = f'{TITLE} · {text}'[:120]      # 托盘提示最长 127 个字符
            except Exception:       # noqa: BLE001
                pass

    def notify(self, message: str) -> None:
        with self._lock:
            icon = self.icon
            if icon is None:
                return
            try:
                icon.notify(message, TITLE)
            except Exception:       # noqa: BLE001 — 气泡通知失败无所谓
                pass

    def stop(self) -> None:
        with self._lock:
            self.running = False
            icon, self.icon = self.icon, None
        if icon is not None:
            try:
                icon.stop()
            except Exception:       # noqa: BLE001
                pass
