# coding: utf-8
"""主窗口：标签页、事件订阅、托盘、退出流程"""

from __future__ import annotations

import ctypes
import gc
import logging
import os
import sys
import threading
import time
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import ttk
from typing import Callable, Dict, Iterable, Optional

from config_client import ClientConfig as Config, __version__

from .. import logger
from ..events import bus
from . import theme
from .theme import s
from .bridge import UiBridge
from .caption import CaptionOverlay
from .context import Ctx
from .controller import ClientController, active_model, compute_title
from .page_files import FilesPage
from .page_logs import LogBuffer, LogsPage
from .page_history import HistoryPage
from .page_overview import OverviewPage
from .page_settings import SettingsPage
from .page_usage import UsagePage
from .tray import Tray
from .widgets import config_if_changed, fmt_money, install_scroll_guards
from ..usage import tracker

TABS = (('overview', ' 概览 '), ('history', ' 历史 '), ('usage', ' 额度 '), ('files', ' 文件转录 '), ('settings', ' 设置 '), ('logs', ' 日志 '))
REFRESH_MS = 500
EXIT_WATCHDOG_SECONDS = 10


def thread_stacks() -> str:
    """所有线程此刻的调用栈（排查谁卡住了用）"""
    names = {t.ident: t.name for t in threading.enumerate()}
    return '\n'.join(f"--- 线程 {names.get(tid, tid)}\n{''.join(traceback.format_stack(frame))}"
                     for tid, frame in sys._current_frames().items())


def _force_exit() -> None:
    """退出超时：先把各线程此刻的调用栈写进日志（事后能看出是谁卡住了），再强制结束进程"""
    try:
        logger.error(f"退出超过 {EXIT_WATCHDOG_SECONDS} 秒还没完成，强制结束。各线程调用栈：\n{thread_stacks()}")
        logging.shutdown()
    except Exception:       # noqa: BLE001 — 无论如何都要退出
        pass
    os._exit(0)


class MainWindow:
    def __init__(self, base_dir: Path, controller: Optional[ClientController] = None, *,
                 use_tray: bool = True, dark: Optional[bool] = None, theme_mode: Optional[str] = None):
        theme.enable_dpi_awareness()
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('CapsWriter.Online')   # 任务栏用自己的图标而不是 python 的
        except Exception:       # noqa: BLE001
            pass

        self.base_dir = Path(base_dir)
        self._theme_mode = theme_mode or str(Config.gui_theme).lower()
        self.root = tk.Tk()
        self.root.withdraw()     # 主题及控件完成后再显示，避免初始白色窗口闪一下
        self.palette = theme.apply(self.root, dark, self._theme_mode)
        self.root.title(f'CapsWriter Online {__version__}')
        if self.palette.dark or self.palette.kind in ('m3', 'winui3'):       # WinUI 3 / M3 浅色也要：标题栏染成页面底色
            theme.set_dark_titlebar(self.root, self.palette.dark)
        self._icon_photos: list = []
        self._win_icons: tuple[Optional[int], Optional[int]] = (None, None)
        self._set_icon()
        install_scroll_guards(self.root)
        scale = self.root.winfo_fpixels('1i') / 96.0
        # 默认 940x760（逻辑像素），屏幕放不下时收缩；内容比窗口高的页面（额度 / 设置）自带滚动条
        avail_h = self.root.winfo_screenheight() / scale - 90
        self.root.geometry(f'{int(940 * scale)}x{int(min(760, avail_h) * scale)}')
        self.root.minsize(int(780 * scale), int(min(560, avail_h) * scale))

        self.bridge = UiBridge(self.root)
        # Toast 复用界面的 Tk（两个线程各一个 Tk 会让 Toast 弹不出来）
        from core.ui.toast_manager import ToastMessageManager
        ToastMessageManager.use_root(self.root)
        self.controller = controller or ClientController()
        self.controller.base_dir = self.base_dir
        self.ctx = Ctx(self.root, self.palette, self.bridge, self.controller, self.base_dir,
                       goto=self.goto, quit_app=self.quit, apply_theme=self.apply_theme)
        self._quitting = False
        self._exit_watchdog: Optional[threading.Timer] = None
        self._fade_win = None           # 切换深浅色时盖在窗口上的旧界面截图
        self._fade_photo = None
        self._fade_job = None
        self._theme_checked = 0.0
        self._pages: Dict[str, ttk.Frame] = {}

        # 日志缓冲要在客户端启动前挂上，才能看到启动过程
        self._logbuf = LogBuffer()
        logging.getLogger('client').addHandler(self._logbuf)

        self._build()
        self.caption = CaptionOverlay(self.root, self.palette, self.bridge)
        self._subscribe()

        self.tray: Optional[Tray] = None
        if use_tray:
            self.tray = Tray(self.ctx, self.show, self.quit)
            if not self.tray.start():
                self.tray = None

        self.root.protocol('WM_DELETE_WINDOW', self._on_close)
        self.root.report_callback_exception = self._on_tk_error
        self.root.after(REFRESH_MS, self._tick)

    # ------------------------------------------------------------------
    # 构建
    # ------------------------------------------------------------------

    def _set_icon(self) -> None:
        """设置高清多分辨率窗口图标：iconphoto 供子窗口继承，Win32 WM_SETICON 按窗口 DPI 供任务栏/标题栏使用"""
        icon_ico = self.base_dir / 'assets' / 'icon.ico'
        icon_png = self.base_dir / 'assets' / 'icon.png'
        photos = self._load_icon_photos(icon_ico, icon_png)
        if photos:
            try:
                self.root.iconphoto(True, *photos)
                self._icon_photos = photos
            except tk.TclError:
                pass
        elif icon_ico.is_file():
            try:
                self.root.iconbitmap(default=str(icon_ico))
            except tk.TclError:
                pass
        self._apply_win32_icons()

    def _load_icon_photos(self, icon_ico: Path, icon_png: Path) -> list:
        """从 icon.ico（优先原生各尺寸帧）或 icon.png 构建多分辨率 PhotoImage 列表"""
        target_sizes = (256, 64, 48, 32, 24, 16)
        photos = []
        try:
            from PIL import Image, ImageTk
            if icon_ico.is_file():
                with Image.open(icon_ico) as im:
                    ico = getattr(im, 'ico', None)
                    avail = set(im.info.get('sizes') or [])
                    if ico is not None and avail:
                        for sz in target_sizes:
                            if (sz, sz) in avail:
                                frame = ico.getimage((sz, sz)).convert('RGBA')
                                photos.append(ImageTk.PhotoImage(frame, master=self.root))
            if not photos and icon_png.is_file():
                with Image.open(icon_png) as src:
                    base = src.convert('RGBA')
                    for sz in target_sizes:
                        resized = base if base.size == (sz, sz) else base.resize((sz, sz), Image.Resampling.LANCZOS)
                        photos.append(ImageTk.PhotoImage(resized, master=self.root))
        except Exception as e:      # noqa: BLE001
            logger.debug(f"加载多分辨率 iconphoto 失败，回退默认加载: {e}")
        return photos

    def _apply_win32_icons(self) -> None:
        """通过 64 位安全 LoadImageW + WM_SETICON 为主窗口设置按 DPI 匹配的高清大/小图标"""
        icon_ico = self.base_dir / 'assets' / 'icon.ico'
        if not icon_ico.is_file():
            return
        from .win32_utils import destroy_icon, set_window_icons
        new_big, new_small = set_window_icons(self.root, icon_ico)
        if new_big or new_small:
            old_big, old_small = self._win_icons
            self._win_icons = (new_big, new_small)
            destroy_icon(old_big)
            destroy_icon(old_small)

    def _destroy_win32_icons(self) -> None:
        """释放托管的 Win32 HICON 句柄（幂等）"""
        old_big, old_small = getattr(self, '_win_icons', (None, None))
        self._win_icons = (None, None)
        if old_big or old_small:
            from .win32_utils import destroy_icon
            destroy_icon(old_big)
            destroy_icon(old_small)

    def _build(self) -> None:
        head = ttk.Frame(self.root, padding=(s(18), s(12), s(18), s(0)))
        head.pack(fill='x')
        ttk.Label(head, text='CapsWriter Online', font=theme.font(self.root, 15, True)).pack(side='left')
        self._head_info = ttk.Label(head, text='', foreground=theme.muted())
        self._head_info.pack(side='left', padx=s(12), pady=(s(4), s(0)))
        self._update_head()

        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill='both', expand=True, padx=s(10), pady=s(10))
        factories: Dict[str, Callable[[], ttk.Frame]] = {
            'overview': lambda: OverviewPage(self.notebook, self.ctx),
            'history': lambda: HistoryPage(self.notebook, self.ctx),
            'usage': lambda: UsagePage(self.notebook, self.ctx),
            'files': lambda: FilesPage(self.notebook, self.ctx),
            'settings': lambda: SettingsPage(self.notebook, self.ctx),
            'logs': lambda: LogsPage(self.notebook, self.ctx, self._logbuf),
        }
        for name, title in TABS:
            page = factories[name]()
            self._pages[name] = page
            self.notebook.add(page, text=title)

    def _subscribe(self) -> None:
        post = self.bridge.post
        overview: OverviewPage = self._pages['overview']
        files: FilesPage = self._pages['files']
        self._unsubs = [
            bus.subscribe('result', lambda **kw: post(overview.add_result, kw['text'], kw['backend'], kw['fallback'],
                                                      kw['duration'], kw['latency'], kw['ts'])),
            bus.subscribe('error', lambda message: post(overview.show_error, message)),
            bus.subscribe('notice', lambda message, level='warn': self.caption.on_notice(message, level)),
            bus.subscribe('file', lambda **kw: post(files.on_file_event, **kw)),
            bus.subscribe('recording', self._on_recording),
            bus.subscribe('interim', lambda text: self.caption.on_interim(text)),
            bus.subscribe('result', lambda **kw: self.caption.on_done()),
            bus.subscribe('error', lambda message: self.caption.on_done()),
        ]

    def _on_recording(self, active: bool) -> None:
        """录音开始 / 结束（事件循环线程）：托盘图标变红点、屏幕提示条"""
        if self.tray is not None:
            self.tray.set_recording(active)
        self.caption.on_recording(active)

    # ------------------------------------------------------------------
    # 导航与显示
    # ------------------------------------------------------------------

    def apply_theme(self, mode: str) -> None:
        # 深浅色互换时不做「瞬间变色」：先把旧界面截图盖在窗口上（换主题的过程被它遮住），
        # 换好后再让旧图淡出，看起来就是逐渐变黑 / 逐渐变白，不会一下刺眼。
        snapshot = self._grab_for_transition()
        if snapshot is not None:
            self._show_fade_overlay(snapshot)
        old = self.palette
        self._theme_mode = mode
        self.palette = theme.apply(self.root, mode=mode)
        self.ctx.palette = self.palette
        theme.recolor(self.root, old, self.palette)
        self.caption.apply_palette(self.palette)
        # 只立刻重画当前页；其它页在切过去时由 _tick 刷新，避免换主题时把所有页面都算一遍（高分屏上要几百毫秒）
        current = self.notebook.select()
        for page in self._pages.values():
            if str(page) == str(current) and hasattr(page, 'refresh'):
                page.refresh()
        if snapshot is not None:
            if old.dark != self.palette.dark:
                self._fade_out()
            else:
                self._cancel_fade()      # 深浅没变（例如只换风格），不需要过渡

    THEME_FADE_MS = 220
    THEME_FADE_STEPS = 12

    def _grab_for_transition(self):
        """截当前窗口客户区（只在窗口可见时）；失败返回 None"""
        if self.root.state() == 'withdrawn' or not self.root.winfo_viewable():
            return None
        try:
            from PIL import ImageGrab
            x, y = self.root.winfo_rootx(), self.root.winfo_rooty()
            w, h = self.root.winfo_width(), self.root.winfo_height()
            if w <= 1 or h <= 1:
                return None
            return ImageGrab.grab(bbox=(x, y, x + w, y + h), all_screens=True), (x, y, w, h)
        except Exception as e:      # noqa: BLE001 — 截不到就直接换主题，别影响功能
            logger.debug(f"切换主题时截图失败，直接切换: {e}")
            return None

    def _show_fade_overlay(self, snapshot) -> None:
        """把旧界面截图（不透明）铺在窗口上；换主题时它挡住整个过程"""
        image, (x, y, w, h) = snapshot
        self._cancel_fade()
        try:
            from PIL import ImageTk
            overlay = tk.Toplevel(self.root)
            overlay.overrideredirect(True)
            overlay.attributes('-topmost', True)
            overlay.attributes('-alpha', 1.0)
            overlay.geometry(f'{w}x{h}+{x}+{y}')
            photo = ImageTk.PhotoImage(image, master=overlay)
            label = tk.Label(overlay, image=photo, bd=0, highlightthickness=0)
            label.pack(fill='both', expand=True)
            self._fade_win, self._fade_photo, self._fade_job = overlay, photo, None
            self._make_overlay_passive(overlay)
        except Exception as e:      # noqa: BLE001
            logger.debug(f"主题过渡效果创建失败，直接切换: {e}")
            image.close()
            return

    @staticmethod
    def _make_overlay_passive(overlay: tk.Toplevel) -> None:
        """过渡层不抢焦点、鼠标穿透（64 位安全 HWND）：换主题那零点几秒里点击照常落到下面的界面上"""
        from .win32_utils import add_window_exstyle
        add_window_exstyle(overlay, 0x00000020 | 0x00000080 | 0x08000000)

    def _fade_out(self) -> None:
        """旧界面截图从 1 渐变到 0，露出下面的新主题"""
        if self._fade_win is None:
            return
        steps = self.THEME_FADE_STEPS
        interval = max(1, self.THEME_FADE_MS // steps)

        def step(i: int) -> None:
            if self._fade_win is None:
                return
            try:
                self._fade_win.attributes('-alpha', max(0.0, 1.0 - (i + 1) / steps))
            except tk.TclError:
                return
            if i + 1 >= steps:
                self._cancel_fade()
            else:
                self._fade_job = self.root.after(interval, step, i + 1)

        self._fade_job = self.root.after(interval, step, 0)

    def _cancel_fade(self) -> None:
        job, self._fade_job = getattr(self, '_fade_job', None), None
        if job is not None:
            try:
                self.root.after_cancel(job)
            except tk.TclError:
                pass
        win, self._fade_win = getattr(self, '_fade_win', None), None
        if win is not None:
            try:
                win.destroy()
            except tk.TclError:
                pass
        self._fade_photo = None

    def goto(self, name: str) -> None:
        page = self._pages.get(name)
        if page is not None:
            self.notebook.select(page)
            self.show()

    def show(self) -> None:
        self.root.deiconify()
        self.root.state('normal')
        self.root.lift()
        self.root.attributes('-topmost', True)      # 从托盘唤起时抢到最前，然后立刻放开，避免一直置顶
        self.root.after(200, lambda: self.root.attributes('-topmost', False))
        self.root.focus_force()

    def hide(self) -> None:
        self.root.withdraw()

    def handle_message(self, msg: dict) -> None:
        """第二份实例发来的消息（在界面线程执行）"""
        files: FilesPage = self._pages['files']
        cmd = msg.get('cmd')
        logger.info(f"处理其他实例发来的消息: {cmd}")
        if cmd == 'files':
            self.goto('files')
            files.add_files([Path(p) for p in msg.get('paths', [])])
        elif cmd == 'quit':
            self.quit()
        else:
            self.show()

    def add_files(self, paths: Iterable[Path]) -> None:
        self.goto('files')
        self._pages['files'].add_files(list(paths))

    # ------------------------------------------------------------------
    # 周期刷新
    # ------------------------------------------------------------------

    def _update_head(self) -> None:
        """标题旁的小字：当前识别服务 / 模型 + 版本；在设置里切换服务后会跟着变"""
        config_if_changed(self._head_info, text=f'{active_model(Config.stt_backend)} · {__version__}')

    def _tick(self) -> None:
        if self._quitting:
            return
        try:
            if self._theme_mode in (theme.THEME_AUTO, theme.THEME_M3_AUTO, theme.THEME_MODERN) and time.monotonic() - self._theme_checked >= 5:
                self._theme_checked = time.monotonic()
                if theme.system_prefers_dark() != self.palette.dark:
                    self.apply_theme(self._theme_mode)
            self._update_head()
            current = self.notebook.select()
            for name, page in self._pages.items():
                if str(page) == str(current) and hasattr(page, 'refresh'):
                    page.refresh()
            if self.tray is not None:
                today = tracker.today()
                self.tray.set_tooltip(f'{compute_title(self.controller.snapshot())} · '
                                      f'今日 {today.ok} 次 · {fmt_money(today.cost_usd)}')
        except tk.TclError:
            return
        except Exception as e:      # noqa: BLE001 — 刷新出错不能让整个定时器停掉
            logger.error(f"界面刷新出错: {e}", exc_info=True)
        self.root.after(REFRESH_MS, self._tick)

    # ------------------------------------------------------------------
    # 关闭 / 退出
    # ------------------------------------------------------------------

    def _on_close(self) -> None:
        if Config.gui_close_to_tray and self.tray is not None:
            self.hide()
            if not getattr(self, '_told_tray', False):
                self._told_tray = True
                self.tray.notify('仍在后台运行，可以继续用快捷键听写。右键托盘图标选「退出」才会真正关闭。')
        else:
            self.quit()

    def quit(self) -> None:
        """真正退出：停客户端、停托盘、结束主循环"""
        if self._quitting:
            return
        self._quitting = True
        logger.info("开始退出")
        # 保险：万一哪个线程卡住，到时间强制结束进程。要放在最前面——下面隐藏窗口等任何一步卡住，也还有它兜底
        watchdog = threading.Timer(EXIT_WATCHDOG_SECONDS, _force_exit)
        watchdog.daemon = True
        watchdog.start()
        self._exit_watchdog = watchdog
        self.hide()

        def work() -> None:
            history_page = getattr(self, '_pages', {}).get('history')
            if history_page is not None and hasattr(history_page, 'request_stop_background'):
                history_page.request_stop_background(timeout=1.0)
            self.controller.shutdown()
            if self.tray is not None:
                self.tray.stop()
            self.bridge.post(self.root.quit)

        threading.Thread(target=work, name='Shutdown', daemon=True).start()

    @staticmethod
    def _on_tk_error(exc, val, tb) -> None:
        """Tk 回调里的异常只记日志，不让界面崩掉"""
        logger.error(f"界面回调出错: {val}", exc_info=(exc, val, tb))

    def first_run_check(self) -> None:
        """第一次打开、还没有 Key：带到设置页并打开新手引导（选服务商、点链接去官网创建 Key、粘贴）"""
        from ..settings import has_api_key
        if not has_api_key() and not self._quitting and self.root.state() != 'withdrawn':
            self.goto('settings')
            try:
                self._pages['settings'].open_onboarding()
            except Exception as e:      # noqa: BLE001 — 引导打不开就退回原来的单窗口填 Key
                logger.warning(f"打开新手引导失败，改为直接填写 Key: {e}")
                self._pages['settings'].change_key()

    def _reveal(self) -> None:
        """
        首次显示：先在完全透明的状态下把整个界面排版、绘制完，再一次性显示出来。
        直接 deiconify 的话，窗口先露出一个空壳，内容再一块一块冒出来、版面不断被挤动（看起来像「变形」，深色下还会闪）。
        """
        root = self.root
        try:
            root.attributes('-alpha', 0.0)
            root.deiconify()
            root.update_idletasks()
            root.update()
            # 显示后再按实际显示器 DPI 刷新一次 Win32 图标，防止 deiconify 过程中被 Tk 覆写
            self._apply_win32_icons()
        finally:
            try:
                root.attributes('-alpha', 1.0)
            except tk.TclError:
                pass

    def run(self, *, minimized: bool = False) -> None:
        if minimized and self.tray is not None:
            self.hide()
        else:
            self._reveal()
            self.root.after(900, self.first_run_check)
        self.root.mainloop()
        self.close()

    def close(self) -> None:
        """取消订阅、摘掉日志处理器、销毁窗口（主循环结束后调用）"""
        history_page = self._pages.get('history')
        if history_page is not None and hasattr(history_page, 'stop_background'):
            history_page.stop_background(timeout=1.0)
        watchdog, self._exit_watchdog = getattr(self, '_exit_watchdog', None), None
        if watchdog is not None:
            watchdog.cancel()
        self._cancel_fade()
        for unsub in self._unsubs:
            unsub()
        self._unsubs = []
        self.caption.destroy()
        from core.ui.toast_manager import ToastMessageManager
        ToastMessageManager.release_root()
        logging.getLogger('client').removeHandler(self._logbuf)
        self.bridge.close()
        try:
            self.root.destroy()
        except tk.TclError:
            pass
        self._destroy_win32_icons()
        self._icon_photos = []
        # 立刻在 UI 主线程回收带循环引用的 Tk 封装对象，防止后续后台线程触发 GC 时引发 Tcl_AsyncDelete 崩溃
        gc.collect()
