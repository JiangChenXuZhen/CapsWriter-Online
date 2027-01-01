# coding: utf-8
"""自绘控件：用量仪表条、柱状图、数字磁贴"""

from __future__ import annotations

import tkinter as tk
import tkinter.font as tkfont
import webbrowser
from tkinter import ttk
from typing import List, Sequence, Tuple

from .theme import current, font, muted, Palette, s


def config_if_changed(widget, **kw) -> None:
    """只在值真的变了时才 configure：界面每 0.5 秒刷新一次，重复设置同样的文字也会让 Tk 重画，白白占 CPU"""
    last = widget.__dict__.setdefault('_cfg_cache', {})
    changed = {k: v for k, v in kw.items() if last.get(k) != v}
    if changed:
        last.update(changed)
        widget.configure(**changed)


def show_if(widget, show: bool, **grid_options) -> None:
    """按条件显示 / 隐藏一个 grid 里的控件；状态没变就什么都不做"""
    mapped = widget.winfo_manager() == 'grid'
    if show and not mapped:
        widget.grid(**grid_options)
    elif not show and mapped:
        widget.grid_remove()


# 行首不宜出现的标点：断行时把它们留在上一行
_NO_LINE_START = set('，。、；：！？）】」』》〉”’,.;:!?)]}%')


def _tokens(text: str):
    """断行单位：每个汉字 / 全角字符单独成块，英文单词、数字连在一起，空格单独成块"""
    buf = ''
    for ch in text:
        if ch == ' ':
            if buf:
                yield buf
                buf = ''
            yield ' '
        elif ord(ch) < 0x2E80 and not ch.isspace():     # 拉丁字母、数字、半角符号：连成词
            buf += ch
        else:
            if buf:
                yield buf
                buf = ''
            yield ch
    if buf:
        yield buf


def wrap_text(text: str, measure, width: int) -> str:
    """按像素宽度给文字插入换行；Tk 自带的 wraplength 只在空格处断行，整段中文会撑破窗口"""
    out = []
    for para in text.split('\n'):
        line = ''
        for tok in _tokens(para):
            if line and measure(line + tok) > width and not (tok in _NO_LINE_START or tok == ' '):
                out.append(line.rstrip())
                line = '' if tok == ' ' else tok
            else:
                line += tok
        out.append(line.rstrip())
    return '\n'.join(out)


class WrapLabel(ttk.Label):
    """随父容器宽度自动换行的标签（margin 为两侧留白，像素）；中文可以在任意字之间断行"""

    def __init__(self, master, margin: int = 0, **kw):
        kw.setdefault('justify', 'left')
        self._raw = kw.get('text', '')
        self._margin = margin
        self._width = 0
        super().__init__(master, **kw)
        self._bind_id = master.bind('<Configure>', self._on_resize, add='+')
        self.bind('<Destroy>', self._on_destroy, add='+')

    def _font(self) -> tkfont.Font:
        style = ttk.Style(self)
        name = str(style.lookup('TLabel', 'font') or style.lookup('.', 'font') or 'TkDefaultFont')
        try:
            return tkfont.nametofont(name)
        except tk.TclError:
            return tkfont.nametofont('TkDefaultFont')

    def _rewrap(self) -> None:
        if self._width <= 1:
            super().configure(text=self._raw)
            return
        width = max(s(160), self._width - self._margin)
        super().configure(text=wrap_text(self._raw, self._font().measure, width))

    @property
    def wrapped_text(self) -> str:
        """返回按当前宽度自动换行后的视觉文本"""
        return str(super().cget('text'))

    def cget(self, key: str):
        if key == 'text':
            return self._raw
        return super().cget(key)

    __getitem__ = cget

    def __setitem__(self, key: str, value) -> None:
        self.configure(**{key: value})

    def configure(self, cnf=None, **kw):
        if isinstance(cnf, dict) and 'text' in cnf:
            cnf = dict(cnf)
            self._raw = cnf.pop('text')
            self._rewrap()
        if 'text' in kw:
            self._raw = kw.pop('text')
            self._rewrap()
        return super().configure(cnf, **kw) if (cnf or kw) else None

    config = configure

    def _on_resize(self, event) -> None:
        if abs(event.width - self._width) > 2:
            self._width = event.width
            self._rewrap()

    def _on_destroy(self, event) -> None:
        """自己被销毁时解掉父容器上的绑定，否则父容器之后再 resize 会调到已经销毁的控件"""
        if event.widget is not self:
            return
        try:
            self.master.unbind('<Configure>', self._bind_id)
        except tk.TclError:
            pass


class LinkLabel(ttk.Label):
    """
    可点击的文字链接：下划线 + 手型光标，点击用系统浏览器打开 url；给了 command 就只执行 command。

    新手引导里「去哪里创建 Key」这类指引都用它，点一下直接到官方控制台，不用自己抄地址。
    """

    def __init__(self, master, text: str = '', url: str = '', *, command=None, opener=None, **kw):
        self._url = url
        self._command = command
        self._opener = opener or webbrowser.open
        base = tkfont.nametofont(str(ttk.Style(master).lookup('TLabel', 'font') or 'TkDefaultFont'))
        self._link_font = base.copy()
        self._link_font.configure(underline=True)
        kw.setdefault('foreground', current().accent)
        kw.setdefault('cursor', 'hand2')
        kw.setdefault('takefocus', True)
        kw.setdefault('font', self._link_font)
        super().__init__(master, text=text, **kw)
        self.bind('<Button-1>', self._on_click)
        self.bind('<Return>', self._on_click)
        self.bind('<space>', self._on_click)
        self.bind('<Enter>', self._on_enter, add='+')
        self.bind('<Leave>', self._on_leave, add='+')

    def configure(self, cnf=None, **kw):
        # url / command 不是 Tk 选项，改它们只更新 Python 侧的状态；其它选项照常交给 ttk.Label
        if 'url' in kw:
            self._url = kw.pop('url')
        if 'command' in kw:
            self._command = kw.pop('command')
        if 'opener' in kw:
            self._opener = kw.pop('opener')
        return super().configure(cnf, **kw) if (cnf or kw) else None

    config = configure

    def invoke(self) -> None:
        """执行点击：优先 command，其次打开 url（测试直接调它，不用真的点鼠标）"""
        if self._command is not None:
            self._command()
        elif self._url:
            self._opener(self._url)

    def _on_click(self, _event=None):
        self.invoke()
        return 'break'

    def _on_enter(self, _event=None):
        try:
            self.configure(foreground=current().text)
        except tk.TclError:
            pass

    def _on_leave(self, _event=None):
        try:
            self.configure(foreground=current().accent)
        except tk.TclError:
            pass


def _widget_path(widget) -> str:
    """安全获取控件 Tcl 路径（兼容 Python 控件对象与原始 Tcl 字符串名）"""
    if widget is None:
        return ''
    if isinstance(widget, str):
        return widget
    try:
        return str(widget)
    except Exception:  # noqa: BLE001
        return ''


def _is_combobox_popdown(widget) -> bool:
    """判断事件目标是否属于 TCombobox 展开的下拉列表（popdown Listbox）"""
    path = _widget_path(widget)
    if '.popdown' in path:
        return True
    if isinstance(widget, tk.Listbox):
        return True
    return False


def _resolve_widget(root: tk.Misc, widget):
    """把 Tcl 路径或控件对象解析为最近的 Python 控件实例（处理 Tk 内部匿名子控件不抛异常）"""
    if isinstance(widget, tk.Misc):
        return widget
    path = _widget_path(widget)
    if not path or not path.startswith('.'):
        return None
    cur = path
    while cur:
        try:
            return root.nametowidget(cur)
        except (KeyError, tk.TclError):
            dot = cur.rfind('.')
            if dot <= 0:
                return None
            cur = cur[:dot]
    return None


def _find_scroll_page(root: tk.Misc, event, *, prefer_widget: bool = False) -> 'ScrollPage | None':
    """按指针位置或事件源向上查找当前可见的外层 ScrollPage"""
    target = None
    ev_w = getattr(event, 'widget', None)
    if prefer_widget and ev_w is not None:
        if _is_combobox_popdown(ev_w):
            return None
        target = _resolve_widget(root, ev_w)
    if target is None:
        x_root = getattr(event, 'x_root', None)
        y_root = getattr(event, 'y_root', None)
        if isinstance(x_root, int) and isinstance(y_root, int):
            try:
                hit = root.winfo_containing(x_root, y_root)
                if hit is not None:
                    if _is_combobox_popdown(hit):
                        return None
                    target = _resolve_widget(root, hit)
            except (KeyError, tk.TclError):
                target = None
    if target is None:
        if _is_combobox_popdown(ev_w):
            return None
        target = _resolve_widget(root, ev_w)
    try:
        withdrawn = root.winfo_toplevel().state() == 'withdrawn'
    except tk.TclError:
        withdrawn = False
    cur = target
    while cur is not None:
        if isinstance(cur, ScrollPage):
            try:
                if cur.winfo_ismapped() or (withdrawn and bool(cur.winfo_manager())):
                    return cur
            except tk.TclError:
                return None
        cur = getattr(cur, 'master', None)
    return None


def install_scroll_guards(root: tk.Misc) -> None:
    """
    全局安装滚轮防护（幂等）：
    1. 拦截 TCombobox 默认滚轮切换行为：未展开时滚轮不改值，改为转发给外层 ScrollPage 滚动页面；
       展开后的 popdown Listbox 保持自身正常滚轮滚动，不带动背景页面。
    2. 统一在根窗口按指针归属分发滚轮至当前可见 ScrollPage，替代易互踩的全局 unbind_all('<MouseWheel>')。
    """
    top = root.winfo_toplevel()
    if getattr(top, '_scroll_guards_installed', False):
        return
    top._scroll_guards_installed = True

    def _on_combobox_wheel(event):
        if _is_combobox_popdown(getattr(event, 'widget', None)):
            return None
        page = _find_scroll_page(top, event, prefer_widget=True)
        if page is not None:
            page.scroll_wheel(event)
        return 'break'

    def _on_global_wheel(event):
        if _is_combobox_popdown(getattr(event, 'widget', None)):
            return None
        page = _find_scroll_page(top, event)
        if page is not None:
            page.scroll_wheel(event)
        return None

    top.bind_class('TCombobox', '<MouseWheel>', _on_combobox_wheel)
    top.bind_all('<MouseWheel>', _on_global_wheel, add='+')


class ScrollPage(ttk.Frame):
    """可滚动的页面：窗口矮于内容时出现滚动条，按指针归属精确分发滚轮。内容放进 .body"""

    def __init__(self, master, palette: Palette, padding: int = 16):
        super().__init__(master)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self._canvas = tk.Canvas(self, highlightthickness=0, bd=0, background=palette.bg, yscrollincrement=s(12))
        self._vsb = ttk.Scrollbar(self, orient='vertical', command=self._canvas.yview)
        self.body = ttk.Frame(self._canvas, padding=(padding, padding, padding, padding + s(4)))
        self._win = self._canvas.create_window((0, 0), window=self.body, anchor='nw')
        self._canvas.configure(yscrollcommand=self._on_scroll)
        # 上下留微小安全槽，避免滚屏时卡片圆角边框紧贴标签页边缘产生半截裁切感
        self._canvas.grid(row=0, column=0, sticky='nsew', pady=(s(4), s(4)))
        self._vsb.grid(row=0, column=1, sticky='ns', pady=(s(4), s(4)))
        self.body.bind('<Configure>', lambda e: self._update_scrollregion())
        self._canvas.bind('<Configure>', lambda e: self._canvas.itemconfigure(self._win, width=e.width))
        install_scroll_guards(self)

    def _update_scrollregion(self) -> None:
        bbox = self._canvas.bbox('all')
        if bbox:
            self._canvas.configure(scrollregion=(bbox[0], bbox[1], bbox[2], bbox[3] + s(4)))

    def _on_scroll(self, first, last) -> None:
        self._vsb.set(first, last)
        if float(first) <= 0.0 and float(last) >= 1.0:
            self._vsb.grid_remove()
        else:
            self._vsb.grid()

    def can_scroll(self) -> bool:
        try:
            first, last = self._canvas.yview()
            return self._vsb.winfo_ismapped() or not (first <= 0.0 and last >= 1.0)
        except tk.TclError:
            return False

    def scroll_wheel(self, event) -> bool:
        """响应滚轮事件；返回是否实际触发了滚动"""
        if not self.can_scroll():
            return False
        delta = int(getattr(event, 'delta', 0) or 0)
        if delta == 0:
            return False
        steps = int(-delta / 120) * 3
        if steps == 0:
            steps = -1 if delta > 0 else 1
        self._canvas.yview_scroll(steps, 'units')
        return True

    _wheel = scroll_wheel


class Gauge(tk.Canvas):
    """水平仪表条：按占用比例变色（<70% 绿，<100% 橙，≥100% 红）"""

    def __init__(self, master, palette: Palette, height: int = 12):
        height = s(height)
        super().__init__(master, height=height, highlightthickness=0, bd=0, background=palette.bg)
        self._p = palette
        self._fraction = 0.0
        self._color = palette.ok
        self.bind('<Configure>', lambda e: self._draw())

    def set(self, value: float, limit: float) -> None:
        key = (round(value, 4), limit, self._p)        # 换主题后同样的数值也要按新风格重画
        if key == getattr(self, '_key', None):
            return
        self._key = key
        if limit <= 0:
            self._fraction, self._color = 0.0, self._p.track
        else:
            self._fraction = max(0.0, value / limit)
            self._color = self._p.ok if self._fraction < 0.7 else (self._p.warn if self._fraction < 1.0 else self._p.bad)
        self._draw()

    def _draw(self) -> None:
        self.delete('all')
        w, h = self.winfo_width(), int(self['height'])
        if w <= 1:
            return
        fill = max(h, min(w, w * min(self._fraction, 1.0))) if self._fraction > 0 else 0
        if self._p.kind != 'm3':
            self._pill(0, w, h, self._p.track)
        elif fill < w:
            # M3 Expressive 的线性进度条：已用部分和底轨之间留一道缝，底轨末端有个小圆点标出终点
            start = fill + s(4) if fill else 0
            if w - start >= h:
                self._pill(start, w, h, self._p.track)
            dot = h / 4
            self.create_oval(w - h / 2 - dot, h / 2 - dot, w - h / 2 + dot, h / 2 + dot,
                             fill=self._color, outline=self._color)
        if fill:
            self._pill(0, fill, h, self._color)

    def _pill(self, x0: float, x1: float, h: float, color: str) -> None:
        r = h / 2
        self.create_oval(x0, 0, x0 + h, h, fill=color, outline=color)
        self.create_oval(x1 - h, 0, x1, h, fill=color, outline=color)
        self.create_rectangle(x0 + r, 0, x1 - r, h, fill=color, outline=color)


class BarChart(tk.Canvas):
    """近 N 天音频时长的堆叠柱状图：同步（蓝）+ Live（绿）"""

    def __init__(self, master, palette: Palette, height: int = 170):
        height = s(height)
        super().__init__(master, height=height, highlightthickness=0, bd=0, background=palette.bg)
        self._p = palette
        self._rows: List[Tuple[str, float, float]] = []
        self._font = font(self, 9)
        self.bind('<Configure>', lambda e: self._draw())

    def set(self, rows: Sequence[Tuple[str, float, float]]) -> None:
        """rows: [(标签, 同步分钟, Live 分钟)]"""
        rows = list(rows)
        if rows == self._rows:
            return
        self._rows = rows
        self._draw()

    @staticmethod
    def _nice_max(v: float) -> float:
        for step in (1, 2, 5, 10, 20, 50, 100, 200, 500, 1000):
            if v <= step:
                return float(step)
        return float(v)

    def _draw(self) -> None:
        self.delete('all')
        w, h = self.winfo_width(), int(self['height'])
        if w <= 1 or not self._rows:
            return
        p = self._p
        left, right, top, bottom = s(40), s(10), s(18), s(26)
        plot_w, plot_h = w - left - right, h - top - bottom
        peak = self._nice_max(max((a + b for _, a, b in self._rows), default=0.0) or 1.0)

        for frac in (0, 0.5, 1):
            y = top + plot_h * (1 - frac)
            self.create_line(left, y, w - right, y, fill=p.track)
            self.create_text(left - s(6), y, text=f'{peak * frac:g}', anchor='e', fill=p.muted, font=self._font)

        n = len(self._rows)
        slot = plot_w / n
        bar_w = max(float(s(4)), min(float(s(28)), slot * 0.6))
        for i, (label, sync_m, live_m) in enumerate(self._rows):
            cx = left + slot * (i + 0.5)
            y = top + plot_h
            for value, color in ((sync_m, p.accent), (live_m, p.accent2)):
                if value <= 0:
                    continue
                bh = max(2.0, plot_h * value / peak)
                self.create_rectangle(cx - bar_w / 2, y - bh, cx + bar_w / 2, y, fill=color, outline=color)
                y -= bh
            total = sync_m + live_m
            if total > 0:
                self.create_text(cx, y - s(9), text=f'{total:.1f}', fill=p.muted, font=self._font)
            if n <= 8 or i % 2 == (n - 1) % 2:
                self.create_text(cx, h - bottom + s(13), text=label, fill=p.muted, font=self._font)


class StatTile(ttk.Frame):
    """一格数字：小标题 + 大数字 + 一行说明"""

    def __init__(self, master, caption: str):
        super().__init__(master, style='Card.TFrame', padding=(s(14), s(10)))
        self._caption = ttk.Label(self, text=caption, foreground=muted())
        self._value = ttk.Label(self, text='—', font=font(self, 18, True))
        self._hint = ttk.Label(self, text='', foreground=muted())
        self._caption.pack(anchor='w')
        self._value.pack(anchor='w', pady=(s(2), 0))
        self._hint.pack(anchor='w')

    def set(self, value: str, hint: str = '', caption: str = '') -> None:
        if caption:
            config_if_changed(self._caption, text=caption)
        config_if_changed(self._value, text=value)
        config_if_changed(self._hint, text=hint)


def fmt_minutes(seconds: float) -> str:
    if seconds < 60:
        return f'{seconds:.0f} 秒'
    return f'{seconds / 60:.1f} 分钟'


def fmt_money(usd: float) -> str:
    return f'${usd:.3f}' if usd < 1 else f'${usd:.2f}'


def fmt_count(n: float) -> str:
    return f'{int(n):,}'
