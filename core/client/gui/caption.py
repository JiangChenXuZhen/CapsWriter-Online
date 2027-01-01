# coding: utf-8
"""
录音时的屏幕提示（悬浮小条）

按住说话期间在屏幕下方显示「● 正在听…」，松手后显示「识别中…」，结果上屏后消失；
「实时字幕」模式下，Live 返回的临时识别文本会边说边显示在这里。

窗口不抢焦点、鼠标可穿透：识别结果还要打到用户原来的输入框里，提示条绝不能把焦点拿走。
短按（不足触发阈值，通常是正常敲了一下 CapsLock）不会闪一下：按下超过阈值才显示。
"""

from __future__ import annotations

import ctypes
import tkinter as tk
from typing import Optional

from config_client import ClientConfig as Config

from .. import logger
from .bridge import UiBridge
from .theme import Palette, _blend, font, s
from .win32_utils import add_window_exstyle, set_rounded_window_region

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020      # 鼠标穿透
WS_EX_TOOLWINDOW = 0x00000080       # 不出现在任务栏 / Alt+Tab
WS_EX_NOACTIVATE = 0x08000000       # 点击或显示都不激活（不抢焦点）

MODE_OFF, MODE_STATUS, MODE_LIVE = 'off', 'status', 'live'
SHOW_DELAY_MS = 350                 # 略大于触发阈值（Config.threshold 默认 0.3s）
PROCESSING_TIMEOUT_MS = 10000       # 松手后最多显示这么久「识别中…」，防止结果丢了条子一直挂着
HIDE_DELAY_MS = 250
PRECREATE_MS = 1500
NOTICE_MS = 2800                    # 一行提示（静音 / 云端忙 / 网络失败）停留时间
NOTICE_COLORS = {'warn': '#f59e0b', 'error': '#ef4444'}      # 兼容引用；运行时优先取当前主题的 warn / bad


def _caption_colors(pal: Palette) -> dict:
    """根据当前主题（深浅色、WinUI 3 / M3 及动态强调色）派生悬浮条柔和且高可读的配色"""
    if pal.dark:
        bg = pal.field if pal.kind in ('winui3', 'm3') else _blend(pal.bg, '#ffffff', 0.08)
        border = _blend(bg, pal.accent, 0.55)
    else:
        bg = pal.field if pal.kind in ('winui3', 'm3') else '#ffffff'
        border = _blend(bg, pal.accent, 0.45)
    return {
        'bg': bg,
        'fg': pal.text,
        'border': border,
        'accent': pal.accent,
        'muted': pal.muted,
        'warn': pal.warn,
        'error': pal.bad,
    }


class CaptionOverlay:
    def __init__(self, root: tk.Tk, palette: Palette, bridge: UiBridge):
        self.root = root
        self.palette = palette
        self.bridge = bridge
        self._win: Optional[tk.Toplevel] = None
        self._frame: Optional[tk.Frame] = None
        self._stripe: Optional[tk.Frame] = None
        self._label: Optional[tk.Label] = None
        self._recording = False
        self._processing = False
        self._interim = ''
        self._notice = ''
        self._notice_level = 'warn'
        self._show_job: Optional[str] = None
        self._timeout_job: Optional[str] = None
        self._hide_job: Optional[str] = None
        self._notice_job: Optional[str] = None
        # 第一次创建这个窗口要花 0.5 秒左右，提前在启动后的空闲时间建好（隐藏着），第一次按键就不会慢半拍
        self._precreate_job: Optional[str] = root.after(PRECREATE_MS, self._precreate)

    def _precreate(self) -> None:
        self._precreate_job = None
        if self.mode != MODE_OFF:
            try:
                self._ensure_window()
            except tk.TclError:
                pass        # 窗口已销毁（启动后马上退出）

    # ---- 事件入口（任意线程）----

    def on_recording(self, active: bool) -> None:
        self.bridge.post(self._recording_changed, active)

    def on_interim(self, text: str) -> None:
        self.bridge.post(self._interim_changed, text)

    def on_done(self) -> None:
        """结果已上屏 / 识别失败：提示条可以收起了"""
        self.bridge.post(self._finish)

    def on_notice(self, text: str, level: str = 'warn') -> None:
        """一行短提示（静音 / 云端忙 / 网络失败）：显示在「正在听…」同一个位置，不弹屏幕中间的窗口"""
        self.bridge.post(self._show_notice, text, level)

    # ---- 界面线程 ----

    @property
    def mode(self) -> str:
        return str(getattr(Config, 'caption_mode', MODE_STATUS)).lower()

    def _recording_changed(self, active: bool) -> None:
        if self.mode == MODE_OFF:
            return
        self._cancel('_hide_job')
        if active:
            self._recording = True
            self._processing = False
            self._interim = ''
            self._notice = ''               # 开始说话就收起上一次的错误提示
            self._cancel('_notice_job')
            self._cancel('_timeout_job')
            self._cancel('_show_job')
            self._show_job = self.root.after(SHOW_DELAY_MS, self._show_if_still_recording)
        else:
            self._recording = False
            self._cancel('_show_job')
            if self._win is not None and self._win.winfo_viewable():
                self._processing = True
                self._render()
                self._timeout_job = self.root.after(PROCESSING_TIMEOUT_MS, self._hide)
            # 还没显示出来就松手了（短按）：什么也不用做

    def _show_notice(self, text: str, level: str = 'warn') -> None:
        if not text:
            return
        self._cancel('_hide_job')
        self._cancel('_timeout_job')
        self._cancel('_notice_job')
        self._notice = text
        self._notice_level = level if level in NOTICE_COLORS else 'warn'
        self._ensure_window()
        self._render()
        self._place()
        self._win.deiconify()
        self._win.lift()
        self._notice_job = self.root.after(NOTICE_MS, self._notice_expired)

    def _notice_expired(self) -> None:
        self._notice_job = None
        self._notice = ''
        if not (self._recording or self._processing):
            self._hide()

    def _show_if_still_recording(self) -> None:
        self._show_job = None
        if self._recording:
            self._ensure_window()
            self._render()
            self._place()
            self._win.deiconify()
            self._win.lift()

    def _interim_changed(self, text: str) -> None:
        if self.mode != MODE_LIVE or not (self._recording or self._processing):
            return
        self._interim = text
        if self._win is not None and self._win.winfo_viewable():
            self._render()          # 里面对可见窗口会重新定位并重设圆角区域

    def _finish(self) -> None:
        self._cancel('_timeout_job')
        if self._win is not None and self._win.winfo_viewable():
            self._cancel('_hide_job')
            self._hide_job = self.root.after(HIDE_DELAY_MS, self._hide)
        self._processing = False

    def _hide(self) -> None:
        self._cancel('_timeout_job')
        self._cancel('_hide_job')
        self._cancel('_notice_job')
        self._processing = False
        self._notice = ''
        if self._win is not None:
            self._win.withdraw()

    def _cancel(self, attr: str) -> None:
        job = getattr(self, attr)
        if job is not None:
            try:
                self.root.after_cancel(job)
            except tk.TclError:
                pass
            setattr(self, attr, None)

    # ---- 窗口 ----

    def apply_palette(self, palette: Palette) -> None:
        """热切主题时实时同步悬浮条配色（底色、边框、强调色指示条与文字色）"""
        self.palette = palette
        if self._win is None:
            return
        c = _caption_colors(palette)
        try:
            self._win.configure(background=c['border'])
            if self._frame is not None:
                self._frame.configure(background=c['bg'])
            if self._label is not None:
                self._label.configure(background=c['bg'])
            self._render()
        except tk.TclError:
            pass

    def _ensure_window(self) -> None:
        if self._win is not None:
            return
        c = _caption_colors(self.palette)
        win = tk.Toplevel(self.root)
        win.withdraw()
        win.overrideredirect(True)
        win.attributes('-topmost', True)
        win.attributes('-alpha', 0.95)
        win.configure(background=c['border'])
        # 外层 1px 主题强调色描边 + 左侧柔和强调色细条 + 内层高对比正文区
        frame = tk.Frame(win, background=c['bg'], bd=0, highlightthickness=0)
        frame.pack(fill='both', expand=True, padx=max(1, s(1)), pady=max(1, s(1)))
        stripe = tk.Frame(frame, background=c['accent'], width=max(3, s(4)), bd=0, highlightthickness=0)
        stripe.pack(side='left', fill='y')
        self._label = tk.Label(frame, text='', background=c['bg'], foreground=c['fg'], font=font(win, 14),
                               justify='left', padx=s(16), pady=s(10), wraplength=int(self.root.winfo_screenwidth() * 0.6))
        self._label.pack(side='left')
        self._frame = frame
        self._stripe = stripe
        self._win = win
        win.update_idletasks()
        self._make_click_through(win)

    @staticmethod
    def _make_click_through(win: tk.Toplevel) -> None:
        """加上 NOACTIVATE / TOOLWINDOW / TRANSPARENT：不抢焦点、不进任务栏、鼠标穿透（64 位安全 HWND）"""
        if not add_window_exstyle(win, WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT):
            logger.debug("设置提示条窗口扩展样式跳过或失败")

    def _text(self) -> str:
        if self._processing:
            return self._interim + ' …' if self._interim else '识别中…'
        if self._notice:
            return self._notice
        if self.mode == MODE_LIVE and self._interim:
            return '● ' + self._interim
        return '● 正在听…'

    def _render(self) -> None:
        if self._label is None:
            return
        c = _caption_colors(self.palette)
        notice = bool(self._notice) and not self._processing
        if notice:
            fg = c['error'] if self._notice_level == 'error' else c['warn']
            stripe_color = fg
        elif self._processing:
            fg = c['fg']
            stripe_color = c['muted']
        else:
            fg = c['fg']
            stripe_color = c['accent']
        self._label.configure(text=self._text(), background=c['bg'], foreground=fg)
        if self._stripe is not None:
            self._stripe.configure(background=stripe_color)
        # 文字变了窗口宽度也会变（「正在听…」→「识别中…」、实时字幕越来越长）；
        # 圆角是给窗口设的裁剪区域，不跟着重算的话右边两个角会被切掉变成直角。
        if self._win is not None and self._win.winfo_viewable():
            self._place()

    def _place(self) -> None:
        win = self._win
        win.update_idletasks()
        w, h = win.winfo_reqwidth(), win.winfo_reqheight()
        x = (self.root.winfo_screenwidth() - w) // 2
        y = self.root.winfo_screenheight() - h - s(120)
        win.geometry(f'+{x}+{y}')
        self._round_corners(win, w, h)

    @staticmethod
    def _round_corners(win: tk.Toplevel, w: int, h: int) -> None:
        """把窗口裁成圆角（64 位安全 HRGN，SetWindowRgn 失败时自动 DeleteObject 防止句柄泄漏）"""
        set_rounded_window_region(win, w, h, s(16))

    def destroy(self) -> None:
        for attr in ('_precreate_job', '_show_job', '_timeout_job', '_hide_job', '_notice_job'):
            self._cancel(attr)
        if self._win is not None:
            try:
                self._win.destroy()
            except tk.TclError:
                pass
            self._win = None
