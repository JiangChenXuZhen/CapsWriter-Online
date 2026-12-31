# coding: utf-8
"""日志页：实时查看运行日志（排查问题用）"""

from __future__ import annotations

import logging
import os
import tkinter as tk
from collections import deque
from tkinter import ttk
from typing import Callable, Deque, Optional, Tuple

from .context import Ctx
from .theme import s

MAX_LINES = 3000

LEVELS = {'信息及以上': logging.INFO, '警告及以上': logging.WARNING, '全部（含调试）': logging.DEBUG}


class LogBuffer(logging.Handler):
    """把日志留在内存里（最近 2000 条），并通知界面追加新行"""

    def __init__(self, capacity: int = 2000):
        super().__init__(level=logging.DEBUG)
        self.records: Deque[Tuple[int, str]] = deque(maxlen=capacity)
        self.listener: Optional[Callable[[int, str], None]] = None
        self.setFormatter(logging.Formatter('%(asctime)s.%(msecs)03d %(levelname)-7s %(message)s', '%H:%M:%S'))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            from ..stt.env import redact
            text = redact(self.format(record))
        except Exception:       # noqa: BLE001 — 日志处理器绝不能抛出
            return
        self.records.append((record.levelno, text))
        listener = self.listener
        if listener is not None:
            try:
                listener(record.levelno, text)
            except Exception:       # noqa: BLE001
                pass


class LogsPage(ttk.Frame):
    def __init__(self, master, ctx: Ctx, buffer: LogBuffer):
        super().__init__(master, padding=s(16))
        self.ctx = ctx
        self._buffer = buffer
        self._min_level = logging.INFO
        self._build()
        self._reload()
        buffer.listener = lambda level, text: ctx.bridge.post(self._append, level, text)

    def _build(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        bar = ttk.Frame(self)
        bar.grid(row=0, column=0, columnspan=2, sticky='ew', pady=(s(0), s(8)))
        ttk.Label(bar, text='显示').pack(side='left')
        self._level = ttk.Combobox(bar, values=list(LEVELS), state='readonly', width=14)
        self._level.set('信息及以上')
        self._level.pack(side='left', padx=s(8))
        self._level.bind('<<ComboboxSelected>>', lambda e: self._on_level())
        ttk.Button(bar, text='复制全部', command=self._copy).pack(side='left')
        ttk.Button(bar, text='清空显示', command=self._clear).pack(side='left', padx=s(8))
        ttk.Button(bar, text='打开日志文件夹', command=self._open_folder).pack(side='right')

        self._text = tk.Text(self, wrap='none', height=10, state='disabled', borderwidth=0, highlightthickness=0,
                             font=('Consolas', 9), background=self.ctx.palette.bg, foreground=self.ctx.palette.text,
                             insertbackground=self.ctx.palette.text)
        sy = ttk.Scrollbar(self, orient='vertical', command=self._text.yview)
        sx = ttk.Scrollbar(self, orient='horizontal', command=self._text.xview)
        self._text.configure(yscrollcommand=sy.set, xscrollcommand=sx.set)
        self._text.grid(row=1, column=0, sticky='nsew')
        sy.grid(row=1, column=1, sticky='ns')
        sx.grid(row=2, column=0, sticky='ew')
        p = self.ctx.palette
        self._text.tag_configure('warn', foreground=p.warn)
        self._text.tag_configure('error', foreground=p.bad)
        self._text.tag_configure('debug', foreground=p.muted)

    def _on_level(self) -> None:
        self._min_level = LEVELS[self._level.get()]
        self._reload()

    def _reload(self) -> None:
        self._text.configure(state='normal')
        self._text.delete('1.0', 'end')
        self._text.configure(state='disabled')
        for level, text in list(self._buffer.records):
            self._append(level, text, scroll=False)
        self._text.see('end')

    def _append(self, level: int, text: str, scroll: bool = True) -> None:
        if level < self._min_level:
            return
        at_bottom = self._text.yview()[1] >= 0.999
        tag = 'error' if level >= logging.ERROR else 'warn' if level >= logging.WARNING else 'debug' if level < logging.INFO else ''
        self._text.configure(state='normal')
        self._text.insert('end', text + '\n', tag)
        lines = int(self._text.index('end-1c').split('.')[0])
        if lines > MAX_LINES:
            self._text.delete('1.0', f'{lines - MAX_LINES}.0')
        self._text.configure(state='disabled')
        if scroll and at_bottom:
            self._text.see('end')

    def _copy(self) -> None:
        self.clipboard_clear()
        self.clipboard_append(self._text.get('1.0', 'end-1c'))

    def _clear(self) -> None:
        self._buffer.records.clear()
        self._reload()

    def _open_folder(self) -> None:
        folder = self.ctx.base_dir / 'logs'
        folder.mkdir(exist_ok=True)
        os.startfile(folder)
