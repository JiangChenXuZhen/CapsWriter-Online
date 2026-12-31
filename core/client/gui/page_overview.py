# coding: utf-8
"""概览页：运行状态、今日用量速览、最近识别记录"""

from __future__ import annotations

import time
import tkinter as tk
from collections import deque
from tkinter import ttk
from typing import Deque, Dict

from config_client import ClientConfig as Config

from ..usage import project_month, tracker
from .context import Ctx
from ..stt.env import provider
from .controller import active_model, compute_status
from .theme import font, muted, s
from .widgets import (Gauge, StatTile, WrapLabel, config_if_changed, fmt_count, fmt_minutes, fmt_money, show_if)

MAX_HISTORY = 200


def mic_level_fraction(rms: float) -> float:
    """麦克风 RMS（0~1）→ 电平条比例：-60 dB 为 0，0 dB 为 1"""
    import math
    if rms <= 0:
        return 0.0
    return max(0.0, min(1.0, (20 * math.log10(rms) + 60) / 60))


BACKEND_LABEL = {'live': 'Live 流式', 'sync': '整段识别'}
SOURCE_LABEL = {'gemini-live': 'Live', 'gemini-sync': '整段', 'aliyun-live': 'Live', 'aliyun-sync': '整段',
                'fake-live': 'Live', 'fake-sync': '整段'}


class OverviewPage(ttk.Frame):
    def __init__(self, master, ctx: Ctx):
        super().__init__(master, padding=s(16))
        self.ctx = ctx
        self._history_text: Dict[str, str] = {}
        self._latencies: Deque[float] = deque(maxlen=10)
        self._build()

    # ------------------------------------------------------------------

    def _build(self) -> None:
        p = self.ctx.palette
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)

        # 状态卡片
        card = ttk.Frame(self, style='Card.TFrame', padding=(s(18), s(14)))
        card.grid(row=0, column=0, sticky='ew')
        card.columnconfigure(1, weight=1)
        self._dot = tk.Canvas(card, width=16, height=16, highlightthickness=0, bd=0, background=p.bg)
        self._dot.grid(row=0, column=0, padx=(s(0), s(10)))
        self._title = ttk.Label(card, text='正在启动…', font=font(self, 16, True))
        self._title.grid(row=0, column=1, sticky='w')
        self._chip = ttk.Label(card, text='', foreground=muted())
        self._chip.grid(row=0, column=2, sticky='e')
        self._detail = WrapLabel(card, margin=s(40), text='', foreground=muted())
        self._detail.grid(row=1, column=0, columnspan=3, sticky='w', pady=(s(6), s(0)))
        self._warn = WrapLabel(card, margin=s(60), text='', foreground=p.warn)     # 与旧版同时运行等提示
        self._level = Gauge(card, p, height=8)
        self._fix = ttk.Button(card, text='去设置 Key', style='Accent.TButton',
                               command=lambda: self.ctx.goto('settings'))
        self._reopen = ttk.Button(card, text='重开音频设备', style='Accent.TButton',
                                  command=lambda: self.ctx.controller.reopen_audio())

        # 速览磁贴
        tiles = ttk.Frame(self)
        tiles.grid(row=1, column=0, sticky='ew', pady=s(12))
        self._tiles = [StatTile(tiles, c) for c in ('今日识别', '本月估算费用', '近 1 分钟请求', '平均延迟')]
        for i, t in enumerate(self._tiles):
            tiles.columnconfigure(i, weight=1, uniform='tile')
            t.grid(row=0, column=i, sticky='nsew', padx=(0 if i == 0 else 6, 0 if i == 3 else 6))

        # 最近识别
        box = ttk.Frame(self)
        box.grid(row=2, column=0, sticky='nsew')
        box.columnconfigure(0, weight=1)
        box.rowconfigure(1, weight=1)
        ttk.Label(box, text='最近识别', font=font(self, 11, True)).grid(row=0, column=0, sticky='w', pady=(s(0), s(6)))
        cols = ('time', 'text', 'dur', 'lat', 'src')
        self._tree = ttk.Treeview(box, columns=cols, show='headings', selectmode='browse', height=8)
        for col, head, width, anchor in (('time', '时间', 76, 'w'), ('text', '识别内容', 420, 'w'),
                                         ('dur', '说话时长', 90, 'center'), ('lat', '松手→上屏', 100, 'center'),
                                         ('src', '通道', 90, 'center')):
            self._tree.heading(col, text=head, anchor=anchor)
            self._tree.column(col, width=s(width), anchor=anchor, stretch=(col == 'text'))
        scroll = ttk.Scrollbar(box, orient='vertical', command=self._tree.yview)
        self._tree.configure(yscrollcommand=scroll.set)
        self._tree.grid(row=1, column=0, sticky='nsew')
        scroll.grid(row=1, column=1, sticky='ns')
        self._tree.bind('<Double-1>', lambda e: self.copy_selected())

        bar = ttk.Frame(self)
        bar.grid(row=3, column=0, sticky='ew', pady=(s(10), s(0)))
        ttk.Button(bar, text='复制所选（双击也行）', command=self.copy_selected).pack(side='left')
        ttk.Button(bar, text='复制最新一条', command=self.copy_latest).pack(side='left', padx=s(8))
        ttk.Button(bar, text='全部历史与录音', command=lambda: self.ctx.goto('history')).pack(side='left')
        self._hint = ttk.Label(bar, text='', foreground=muted())
        self._hint.pack(side='right')

    # ------------------------------------------------------------------
    # 事件
    # ------------------------------------------------------------------

    def add_result(self, text: str, backend: str, fallback: bool, duration: float, latency: float, ts: float) -> None:
        flat = ' '.join(text.split())
        src = SOURCE_LABEL.get(backend, backend or '—') + ('（回退）' if fallback else '')
        iid = self._tree.insert('', 0, values=(time.strftime('%H:%M:%S', time.localtime(ts)),
                                               flat if len(flat) <= 80 else flat[:80] + '…',
                                               f'{duration:.1f} 秒', f'{latency:.2f} 秒', src))
        self._history_text[iid] = text
        self._latencies.append(latency)
        children = self._tree.get_children()
        for old in children[MAX_HISTORY:]:
            self._tree.delete(old)
            self._history_text.pop(old, None)

    def show_error(self, message: str) -> None:
        """识别 / 预热出错时在列表下方红字提示几秒"""
        self._hint.configure(text=message[:120], foreground=self.ctx.palette.bad)
        self.after(8000, lambda: self._hint.configure(text='', foreground=muted()))

    def copy_selected(self) -> None:
        sel = self._tree.selection()
        if sel:
            self._copy(self._history_text.get(sel[0], ''))

    def copy_latest(self) -> None:
        children = self._tree.get_children()
        if children:
            self._copy(self._history_text.get(children[0], ''))

    def clear(self) -> None:
        self._tree.delete(*self._tree.get_children())
        self._history_text.clear()
        self._latencies.clear()

    def _copy(self, text: str) -> None:
        if not text:
            return
        self.clipboard_clear()
        self.clipboard_append(text)
        self._hint.configure(text='已复制到剪贴板', foreground=muted())
        self.after(2000, lambda: self._hint.configure(text=''))

    # ------------------------------------------------------------------
    # 刷新
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        snap = self.ctx.controller.snapshot()
        level, title, detail = compute_status(snap)
        p = self.ctx.palette
        color = {'ok': p.ok, 'warn': p.warn, 'bad': p.bad, 'rec': p.bad}[level]
        conflicts = snap.conflicts
        show_if(self._warn, bool(conflicts), row=3, column=0, columnspan=3, sticky='w', pady=(s(8), s(0)))
        if conflicts:
            config_if_changed(self._warn, text=(
                f'⚠ 检测到旧版离线客户端也在运行（{conflicts[0]}）。它同样监听 CapsLock / 鼠标侧键，'
                f'一次按键两边都会响应、文字会上屏两遍。请先退出其中一个。'))
        if color != getattr(self, '_dot_color', None):
            self._dot_color = color
            self._dot.delete('all')
            self._dot.create_oval(2, 2, 14, 14, fill=color, outline=color)
        config_if_changed(self._title, text=title)
        config_if_changed(self._detail, text=detail)
        label = BACKEND_LABEL.get(snap.backend, snap.backend)
        config_if_changed(self._chip, text=f'{label} · {active_model(snap.backend)}')
        below = dict(row=2, column=0, columnspan=3, sticky='w', pady=(s(10), s(0)))
        show_if(self._fix, level == 'bad' and (not snap.key_ok or snap.auth_failed), **below)
        show_if(self._reopen, level == 'bad' and snap.key_ok and not snap.mic_ok, **below)
        show_if(self._level, snap.recording, **{**below, 'sticky': 'ew'})
        if snap.recording:
            self._level.set(mic_level_fraction(snap.mic_level), 1.0)

        today, month, window = tracker.today(), tracker.this_month(), tracker.window()
        self._tiles[0].set(f'{fmt_count(today.ok)} 次', f'音频 {fmt_minutes(today.audio_seconds)}')
        # 本月「预估」= 已经花掉的 ÷ 已过天数 × 本月天数（按目前日均外推），不是已花金额
        self._tiles[1].set(fmt_money(project_month(month.cost_usd)),
                           f'已花 {fmt_money(month.cost_usd)} · 本月 {fmt_count(month.ok)} 次',
                           caption='本月预估费用')
        if provider() == 'aliyun':
            free = float(Config.aliyun_free_seconds or 0)
            if free > 0:
                hint = f'免费额度剩余约 {fmt_minutes(max(0.0, free - tracker.totals().audio_seconds))}'
            else:
                hint = '阿里云按音频秒数计费'
            self._tiles[2].set(fmt_minutes(month.audio_seconds), hint, caption='本月音频时长')
        else:
            self._tiles[2].set(f'{window.requests} / {Config.quota_rpm}', '整段识别的每分钟请求限额',
                               caption='近 1 分钟请求')
        if self._latencies:
            avg = sum(self._latencies) / len(self._latencies)
            self._tiles[3].set(f'{avg:.2f} 秒', f'最近 {len(self._latencies)} 次松手→上屏')
        else:
            self._tiles[3].set('—', '还没有识别记录')
