# coding: utf-8
"""
WebView2 桌面宿主（pywebview + EdgeChromium）

职责：
1. 直接加载本地 ui-web/dist/index.html（无本地 HTTP 监听端口暴露），支持源码与 PyInstaller _MEIPASS 路径。
2. 挂载 Win11 高清 HiDPI 图标、DWM 暗色标题栏与 Mica 背景，关闭后完整释放托管 HICON。
3. 订阅 events.bus 并安全节流推送至前端；支持最小化到托盘并降低后台刷新频率。
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
from pathlib import Path
import sys
import threading
import time
import traceback
from typing import Any, Dict, Iterable, List, Optional

from config_client import ClientConfig as Config, __version__

from .. import logger
from ..events import bus
from ..gui import autostart, theme
from ..gui.caption import CaptionOverlay
from ..gui.controller import ClientController, compute_title
from ..gui.icon_theme import ensure_theme_icon, render_tray_images, resolve_icon_scheme_name
from ..gui.log_buffer import LogBuffer
from ..gui.win32_utils import (
    DWMSBT_MAINWINDOW,
    apply_hwnd_dark_titlebar,
    destroy_icon,
    get_windows_accent_color,
    set_hwnd_icons,
)
from ..usage import tracker
from .api import WebApi, build_theme_tokens

EXIT_WATCHDOG_SECONDS = 10


def thread_stacks() -> str:
    """把当前所有活着的线程调用栈拼成一段文字，供退出卡死时写进日志排查"""
    names = {t.ident: t.name for t in threading.enumerate()}
    parts = []
    for tid, frame in sys._current_frames().items():
        head = f'--- 线程 {names.get(tid, "?")} ({tid}) ---\n'
        parts.append(head + ''.join(traceback.format_stack(frame)))
    return '\n'.join(parts)


def _force_exit() -> None:
    try:
        logger.error(f"退出超过 {EXIT_WATCHDOG_SECONDS} 秒还没完成，强制结束。各线程调用栈：\n{thread_stacks()}")
        logging.shutdown()
    except Exception:  # noqa: BLE001 — 日志本身出错也绝不能阻断强制退出
        pass
    finally:
        os._exit(0)

MEDIA_FILE_TYPES = (
    '音视频与字幕文本 (*.mp3;*.wav;*.m4a;*.aac;*.flac;*.ogg;*.opus;*.wma;'
    '*.mp4;*.mkv;*.mov;*.avi;*.webm;*.flv;*.ts;*.txt;*.json;*.srt;*.vtt)',
    '所有文件 (*.*)',
)


def resolve_dist_dir(base_dir: Path) -> Path:
    """解析前端静态产物目录 ui-web/dist（兼容源码运行与 PyInstaller _MEIPASS）"""
    candidates: List[Path] = []
    meipass = getattr(sys, '_MEIPASS', None)
    if meipass:
        candidates.append(Path(meipass) / 'ui-web' / 'dist')
    base = Path(base_dir).resolve()
    candidates.append(base / 'ui-web' / 'dist')
    candidates.append(Path(__file__).resolve().parents[3] / 'ui-web' / 'dist')
    for path in candidates:
        if (path / 'index.html').is_file():
            return path
    return candidates[0]


def _hex_to_colorref(color: str) -> int:
    if not isinstance(color, str) or len(color) != 7 or not color.startswith('#'):
        return 0xFFFFFFFF
    return int(color[5:7], 16) << 16 | int(color[3:5], 16) << 8 | int(color[1:3], 16)


class _WebTray:
    """WebView2 模式的轻量系统托盘（不依赖 Tk UiBridge）"""

    TITLE = 'CapsWriter Online'

    def __init__(
        self,
        base_dir: Path,
        controller: ClientController,
        on_show,
        on_quit,
        *,
        icon_scheme: str = 'winui3',
    ) -> None:
        self._base_dir = Path(base_dir)
        self._controller = controller
        self._on_show = on_show
        self._on_quit = on_quit
        self._lock = threading.Lock()
        self.icon = None
        self.running = False
        self._recording = False
        self._icon_scheme = icon_scheme
        self._idle_image = None
        self._rec_image = None

    def _app_call(self, method: str):
        def run(*_args) -> None:
            if method == '_restart_audio':
                self._controller.reopen_audio()
                return
            app = self._controller.app
            if app is None:
                return

            def _worker() -> None:
                try:
                    getattr(app.tray, method)()
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"托盘菜单 {method} 出错: {e}")

            threading.Thread(target=_worker, name=f'WebTray-{method}', daemon=True).start()
        return run

    def start(self) -> bool:
        try:
            import pystray
            from pystray import MenuItem as item
            from PIL import ImageDraw
            from core.ui.tray import _create_icon
        except Exception as e:  # noqa: BLE001
            logger.warning(f"WebView2 托盘不可用: {e}")
            return False

        try:
            idle, rec = render_tray_images(self._icon_scheme, size=64)
        except Exception:  # noqa: BLE001
            icon_path = str(self._base_dir / 'assets' / 'icon.ico')
            idle = _create_icon(icon_path)
            rec = idle.copy().convert('RGBA')
            w, h = rec.size
            r = max(4, w // 4)
            ImageDraw.Draw(rec).ellipse(
                [w - 2 * r - 1, h - 2 * r - 1, w - 2, h - 2],
                fill=(235, 40, 40, 255),
                outline=(255, 255, 255, 255),
                width=max(1, w // 32),
            )
        self._idle_image, self._rec_image = idle, rec

        menu = pystray.Menu(
            item('显示主窗口', lambda _ic, _it: self._on_show(), default=True),
            pystray.Menu.SEPARATOR,
            item('复制上次识别结果', self._app_call('_copy_last_result')),
            item('打开今天的日记', self._app_call('_open_diary')),
            item('编辑热词', self._app_call('_add_hotword')),
            item('清除 LLM 对话记忆', self._app_call('_clear_memory')),
            item('重开音频设备', self._app_call('_restart_audio')),
            pystray.Menu.SEPARATOR,
            item('退出', lambda _ic, _it: self._on_quit()),
        )
        icon = pystray.Icon('capswriter_online_web', idle, self.TITLE, menu)
        with self._lock:
            self.icon = icon
            self.running = True
        threading.Thread(target=icon.run, name='WebTrayIcon', daemon=True).start()
        return True

    def update_theme_icon(self, scheme_name: str) -> None:
        """热切主题时实时更新系统托盘空闲/录音图标色系"""
        try:
            idle, rec = render_tray_images(scheme_name, size=64)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"生成托盘主题图标失败: {e}")
            return
        with self._lock:
            self._icon_scheme = scheme_name
            self._idle_image, self._rec_image = idle, rec
            icon = self.icon
            if icon is None:
                return
            try:
                icon.icon = self._rec_image if self._recording else self._idle_image
            except Exception:  # noqa: BLE001
                pass

    def set_recording(self, active: bool) -> None:
        with self._lock:
            self._recording = bool(active)
            icon = self.icon
            if icon is None:
                return
            try:
                icon.icon = self._rec_image if self._recording else self._idle_image
            except Exception:  # noqa: BLE001
                pass

    def set_tooltip(self, text: str) -> None:
        with self._lock:
            icon = self.icon
            if icon is None:
                return
            try:
                icon.title = f'{self.TITLE} · {text}'[:120]
            except Exception:  # noqa: BLE001
                pass

    def notify(self, message: str) -> None:
        with self._lock:
            icon = self.icon
            if icon is None:
                return
            try:
                icon.notify(message, self.TITLE)
            except Exception:  # noqa: BLE001
                pass

    def stop(self) -> None:
        with self._lock:
            self.running = False
            icon, self.icon = self.icon, None
        if icon is not None:
            try:
                icon.stop()
            except Exception:  # noqa: BLE001
                pass


class WebWindow:
    """pywebview EdgeChromium 桌面主窗口宿主"""

    def __init__(
        self,
        base_dir: Path,
        controller: Optional[ClientController] = None,
        *,
        use_tray: bool = True,
    ) -> None:
        self.base_dir = Path(base_dir).resolve()
        self.controller = controller or ClientController()
        self.controller.base_dir = self.base_dir
        self._use_tray = use_tray

        self._logbuf = LogBuffer()
        logging.getLogger('client').addHandler(self._logbuf)

        self._window = None
        self._hwnd: Optional[int] = None
        self._win_icons: tuple[Optional[int], Optional[int]] = (None, None)
        self._icon_scheme: Optional[str] = None
        self._maximized = False
        self._hidden = False
        self._quitting = False
        self._told_tray = False
        self._stop_event = threading.Event()
        self._unsubs: List = []
        self._tray: Optional[_WebTray] = None
        self._exit_watchdog: Optional[threading.Timer] = None
        self.caption = CaptionOverlay(theme.resolve_palette())
        self._last_level_push = 0.0
        self._last_sys_theme: tuple[bool, Optional[str]] = (
            theme.system_prefers_dark(),
            get_windows_accent_color(),
        )

        self.api = WebApi(
            self.base_dir,
            self.controller,
            log_buffer=self._logbuf,
            host_hooks={
                'pick_media_files': self._pick_media_files,
                'on_theme_changed': self.sync_native_chrome,
                'win_minimize': self._win_minimize,
                'win_toggle_maximize': self._win_toggle_maximize,
                'win_close': self._win_close,
                'quit_app': self.quit,
            },
        )
        self._logbuf.listener = self._on_log_line

    # ------------------------------------------------------------------
    # Win32 原生窗口融合（图标 / DWM 暗色标题栏 / Mica）
    # ------------------------------------------------------------------

    def _resolve_hwnd(self) -> Optional[int]:
        if self._hwnd:
            return self._hwnd
        win = self._window
        if win is None:
            return None
        try:
            native = getattr(win, 'native', None)
            if native is not None and hasattr(native, 'Handle'):
                val = int(native.Handle.ToInt64())
                if val:
                    self._hwnd = val
                    return val
        except Exception:  # noqa: BLE001
            pass
        if sys.platform == 'win32':
            try:
                user32 = ctypes.windll.user32
                hwnd = int(user32.FindWindowW(None, f'CapsWriter Online {__version__}') or 0)
                if hwnd:
                    self._hwnd = hwnd
                    return hwnd
            except Exception:  # noqa: BLE001
                pass
        return None

    def _configure_webview_settings(self) -> None:
        """在 WebView2 宿主侧原生禁用缩放控件（取代前端非被动 wheel 监听，恢复合成器丝滑滚动）"""
        win = self._window
        if win is None or sys.platform != 'win32':
            return
        try:
            native = getattr(win, 'native', None)
            wv = getattr(native, 'webview', None)
            if wv is None:
                return

            def _apply() -> None:
                core = getattr(wv, 'CoreWebView2', None)
                settings = getattr(core, 'Settings', None) if core is not None else None
                if settings is None:
                    return
                try:
                    settings.IsZoomControlEnabled = False
                except Exception:  # noqa: BLE001
                    pass
                try:
                    settings.IsPinchZoomEnabled = False
                except Exception:  # noqa: BLE001
                    pass

            if hasattr(wv, 'InvokeRequired') and wv.InvokeRequired:
                from System import Action
                wv.Invoke(Action(_apply))
            else:
                _apply()
        except Exception as e:  # noqa: BLE001
            logger.debug(f"配置 WebView2 缩放策略跳过: {e}")

    def sync_native_chrome(self, theme_info: Optional[Dict[str, Any]] = None) -> None:
        """同步 Win11 标题栏暗色模式、标题栏底色、Mica 背景、原生悬浮条配色与主题联动图标"""
        info = theme_info or build_theme_tokens()
        pal = theme.resolve_palette(
            info.get('mode'),
            system_dark=info.get('system_dark'),
            accent_hex=info.get('system_accent') or None,
        )
        theme.set_current(pal)
        if self.caption is not None:
            self.caption.apply_palette(pal)
        self._apply_icons(info)
        hwnd = self._resolve_hwnd()
        if not hwnd:
            return
        tokens = info.get('tokens') or {}
        apply_hwnd_dark_titlebar(
            hwnd,
            dark=bool(info.get('dark', False)),
            caption_color=_hex_to_colorref(tokens.get('bg', '')),
            text_color=_hex_to_colorref(tokens.get('text', '')),
            backdrop=DWMSBT_MAINWINDOW if info.get('design') == 'fluent' else None,
        )

    def _apply_icons(self, theme_info: Optional[Dict[str, Any]] = None, *, force: bool = False) -> None:
        """按当前主题生成/缓存对应色系的高清多帧图标，并同步刷新任务栏、标题栏与托盘图标"""
        info = theme_info or build_theme_tokens()
        scheme = resolve_icon_scheme_name(info.get('mode'), info.get('design'))
        if not force and scheme == self._icon_scheme and (self._win_icons[0] or self._win_icons[1]):
            return

        ico: Optional[Path] = None
        try:
            ico = ensure_theme_icon(scheme)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"生成主题图标失败，回退静态 icon.ico: {e}")
            fallback = self.base_dir / 'assets' / 'icon.ico'
            if fallback.is_file():
                ico = fallback

        if self._tray is not None:
            self._tray.update_theme_icon(scheme)

        hwnd = self._resolve_hwnd()
        if not hwnd or ico is None or not ico.is_file():
            self._icon_scheme = scheme
            return
        new_big, new_small = set_hwnd_icons(hwnd, ico)
        if new_big or new_small:
            old_big, old_small = self._win_icons
            self._win_icons = (new_big, new_small)
            destroy_icon(old_big)
            destroy_icon(old_small)
            self._icon_scheme = scheme

    def _destroy_icons(self) -> None:
        old_big, old_small = self._win_icons
        self._win_icons = (None, None)
        destroy_icon(old_big)
        destroy_icon(old_small)

    # ------------------------------------------------------------------
    # Python -> JS 推送与事件订阅
    # ------------------------------------------------------------------

    def emit_js(self, event_name: str, payload: Any) -> None:
        win = self._window
        if win is None or self._quitting or self._hidden:
            return
        try:
            script = (
                f'window.__cwDispatch && window.__cwDispatch('
                f'{json.dumps(event_name)}, {json.dumps(payload, ensure_ascii=False)})'
            )
            win.evaluate_js(script)
        except Exception:  # noqa: BLE001 — 窗口关闭瞬间 evaluate_js 可能报错，安全忽略
            pass

    def _on_log_line(self, levelno: int, text: str) -> None:
        self.emit_js('log', {'levelno': int(levelno), 'level': logging.getLevelName(levelno), 'text': text})

    def _subscribe(self) -> None:
        def _on_result(**kw) -> None:
            item = self.api._record_result(kw)
            if self.caption is not None:
                self.caption.on_done()
            self.emit_js('result', item)
            self.emit_js('overview', self.api.get_overview())

        def _on_error(message: str = '') -> None:
            safe = self.api._record_error(message)
            if self.caption is not None:
                self.caption.on_done()
            self.emit_js('error', {'message': safe})
            self.emit_js('overview', self.api.get_overview())

        def _on_notice(message: str = '', level: str = 'warn') -> None:
            item = self.api._record_notice(message, level)
            if self.caption is not None:
                self.caption.on_notice(item['message'], item['level'])
            self.emit_js('notice', item)

        def _on_file(**kw) -> None:
            job = self.api._record_file_event(
                file=kw.get('file', ''),
                stage=kw.get('stage', 'queued'),
                done=kw.get('done', 0),
                total=kw.get('total', 0),
                message=kw.get('message', ''),
                outputs=kw.get('outputs'),
            )
            self.emit_js('file', job)

        def _on_recording(active: bool = False) -> None:
            if self._tray is not None:
                self._tray.set_recording(bool(active))
            if self.caption is not None:
                self.caption.on_recording(bool(active))
            self.emit_js('recording', {'active': bool(active)})

        def _on_interim(text: str = '') -> None:
            if self.caption is not None:
                self.caption.on_interim(str(text or ''))
            self.emit_js('interim', {'text': str(text or '')})

        def _on_usage() -> None:
            self.emit_js('usage', self.api.get_usage())

        self._unsubs = [
            bus.subscribe('result', _on_result),
            bus.subscribe('error', _on_error),
            bus.subscribe('notice', _on_notice),
            bus.subscribe('file', _on_file),
            bus.subscribe('recording', _on_recording),
            bus.subscribe('interim', _on_interim),
            bus.subscribe('usage', _on_usage),
        ]

    def _poll_loop(self) -> None:
        """节流状态轮询：窗口可见时 500ms 推一次概览/音量，隐藏到托盘后降频到 3s 省电降内存"""
        last_theme_check = 0.0
        while not self._stop_event.is_set():
            interval = 3.0 if self._hidden else 0.5
            if self._stop_event.wait(interval):
                break
            if self._quitting:
                break
            try:
                snap = self.controller.snapshot()
                if self._tray is not None:
                    today = tracker.today()
                    self._tray.set_tooltip(
                        f'{compute_title(snap)} · 今日 {today.ok} 次 · ${today.cost_usd:.3f}'
                    )
                if not self._hidden:
                    now = time.monotonic()
                    if now - self._last_level_push >= 0.45:
                        self._last_level_push = now
                        self.emit_js('overview', self.api.get_overview())
                    if now - last_theme_check >= 5.0:
                        last_theme_check = now
                        cur_sys = (theme.system_prefers_dark(), get_windows_accent_color())
                        if cur_sys != self._last_sys_theme:
                            self._last_sys_theme = cur_sys
                            tokens = build_theme_tokens()
                            self.sync_native_chrome(tokens)
                            self.emit_js('theme', tokens)
            except Exception as e:  # noqa: BLE001
                logger.debug(f"WebWindow 后台轮询异常: {e}")

    # ------------------------------------------------------------------
    # 宿主钩子与生命周期
    # ------------------------------------------------------------------

    def _pick_media_files(self) -> List[str]:
        import webview
        if self._window is None:
            return []
        dialog_type = getattr(getattr(webview, 'FileDialog', None), 'OPEN', None)
        if dialog_type is None:
            dialog_type = getattr(webview, 'OPEN_DIALOG', 10)
        res = self._window.create_file_dialog(
            dialog_type,
            allow_multiple=True,
            file_types=MEDIA_FILE_TYPES,
        )
        return list(res) if res else []

    def _win_minimize(self) -> None:
        if self._window is not None:
            self._window.minimize()

    def _win_toggle_maximize(self) -> None:
        if self._window is None:
            return
        if self._maximized:
            self._window.restore()
            self._maximized = False
        else:
            self._window.maximize()
            self._maximized = True

    def _win_close(self) -> None:
        if Config.gui_close_to_tray and self._tray is not None:
            self.hide()
        else:
            self.quit()

    def show(self) -> None:
        self._hidden = False
        if self._window is not None:
            try:
                self._window.show()
                self._window.restore()
            except Exception:  # noqa: BLE001
                pass
        self.emit_js('overview', self.api.get_overview())

    def hide(self) -> None:
        self._hidden = True
        if self._window is not None:
            try:
                self._window.hide()
            except Exception:  # noqa: BLE001
                pass
        if not self._told_tray and self._tray is not None:
            self._told_tray = True
            self._tray.notify('仍在后台运行，可继续用快捷键听写。右键托盘图标选「退出」才会真正关闭。')

    def handle_message(self, msg: dict) -> None:
        cmd = msg.get('cmd')
        logger.info(f"WebView2 收到其他实例消息: {cmd}")
        if cmd == 'files':
            paths = [str(p) for p in msg.get('paths', [])]
            self.api.start_file_transcribe(paths)
            self.show()
            self.emit_js('navigate', {'page': 'files'})
        elif cmd == 'quit':
            self.quit()
        else:
            self.show()

    def _on_closing(self) -> bool:
        if self._quitting:
            return True
        if Config.gui_close_to_tray and self._tray is not None:
            self.hide()
            return False
        self._quitting = True
        return True

    def quit(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        self._stop_event.set()
        logger.info("开始退出")
        watchdog = threading.Timer(EXIT_WATCHDOG_SECONDS, _force_exit)
        watchdog.daemon = True
        watchdog.start()
        self._exit_watchdog = watchdog
        self.hide()

        def _shutdown() -> None:
            self.controller.shutdown()
            if self._tray is not None:
                self._tray.stop()
            win = self._window
            if win is not None:
                try:
                    win.destroy()
                except Exception:  # noqa: BLE001
                    pass

        threading.Thread(target=_shutdown, name='WebShutdown', daemon=True).start()

    def run(self, *, files: Optional[Iterable[Path]] = None, minimized: bool = False) -> None:
        import webview

        theme.enable_dpi_awareness()
        if sys.platform == 'win32':
            try:
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('CapsWriter.Online')
            except Exception:  # noqa: BLE001
                pass

        dist_dir = resolve_dist_dir(self.base_dir)
        index_html = dist_dir / 'index.html'
        if not index_html.is_file():
            raise FileNotFoundError(
                f'未找到 WebView2 前端构建产物：{index_html}。请先在 src\\ui-web 下运行 npm run build。'
            )

        tokens = build_theme_tokens()
        initial_scheme = resolve_icon_scheme_name(tokens.get('mode'), tokens.get('design'))
        self._hidden = bool(minimized)
        self._window = webview.create_window(
            title=f'CapsWriter Online {__version__}',
            url=str(index_html),
            js_api=self.api,
            width=1080,
            height=760,
            min_size=(840, 580),
            background_color=tokens['tokens']['bg'],
            hidden=self._hidden,
            text_select=True,
        )
        self._window.events.closing += self._on_closing
        self._window.events.loaded += self._configure_webview_settings

        if self._use_tray:
            tray = _WebTray(
                self.base_dir,
                self.controller,
                self.show,
                self.quit,
                icon_scheme=initial_scheme,
            )
            if tray.start():
                self._tray = tray

        self._subscribe()
        initial_files = [str(Path(f)) for f in (files or []) if Path(f).is_file()]

        def _on_started() -> None:
            # 稍等原生窗口句柄就绪，套用主题高清图标、暗色标题栏、Mica 背景与禁用 WebView2 缩放
            time.sleep(0.15)
            self._apply_icons(tokens, force=True)
            self.sync_native_chrome(tokens)
            self._configure_webview_settings()
            self.controller.start()
            if initial_files:
                self.api.start_file_transcribe(initial_files)
                self.emit_js('navigate', {'page': 'files'})
            threading.Thread(target=self._poll_loop, name='WebPoll', daemon=True).start()

        try:
            webview.start(_on_started, gui='edgechromium', debug=False)
        finally:
            self._cleanup()

    def _cleanup(self) -> None:
        watchdog, self._exit_watchdog = self._exit_watchdog, None
        if watchdog is not None:
            watchdog.cancel()
        self._stop_event.set()
        self._quitting = True
        for unsub in self._unsubs:
            try:
                unsub()
            except Exception:  # noqa: BLE001
                pass
        self._unsubs = []
        if self.caption is not None:
            self.caption.destroy()
        try:
            from core.ui.toast_manager import ToastMessageManager
            ToastMessageManager.release_root()
        except Exception:  # noqa: BLE001
            pass
        self._logbuf.listener = None
        logging.getLogger('client').removeHandler(self._logbuf)
        self.controller.shutdown()
        if self._tray is not None:
            self._tray.stop()
        self._destroy_icons()


def run_webui(
    base_dir: Path,
    files: Optional[List[Path]] = None,
    minimized: bool = False,
    instance=None,
) -> int:
    """启动 WebView2 图形界面并阻塞到退出"""
    from core.single_instance import SingleInstance, files_message

    files = files or []
    if instance is None:
        instance = SingleInstance()
        if not instance.acquire():
            SingleInstance.notify_existing(files_message(files))
            return 2

    Config.enable_tray = False
    try:
        if autostart.refresh():
            logger.info("开机自启命令已更新为当前程序路径")
    except Exception as e:  # noqa: BLE001
        logger.debug(f"检查开机自启命令失败: {e}")

    window = WebWindow(base_dir)
    instance.listen(window.handle_message)
    logger.info("WebView2 界面已启动")
    window.run(files=files, minimized=minimized or (Config.gui_start_minimized and not files))
    return 0
