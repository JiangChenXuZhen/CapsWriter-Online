# coding: utf-8
"""全部历史：持久保存、搜索、分页、查看原文和打开录音。"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk

from ..clipboard import get_clipboard_lock, safe_copy
from ..history import HistoryStore, validate_audio_path
from . import dialogs as messagebox
from .context import Ctx
from .theme import muted, s

PAGE_SIZE = 100
STATUS = {'ok': '已识别', 'failed': '识别失败', 'empty': '空结果', 'silent': '静音', 'audio': '旧录音',
          'processing': '处理中', 'output_failed': '输出失败'}


class HistoryPage(ttk.Frame):
    def __init__(self, master, ctx: Ctx):
        super().__init__(master, padding=s(16))
        self.ctx = ctx
        self.store = HistoryStore(ctx.base_dir)
        self.offset = 0
        self._query = ''
        self._rows = {}
        self._last_refresh = 0
        self._signature = None
        self._scanning = False
        self._retrying: set[str] = set()
        self._reload_seq = 0
        self._loading_async = False
        self._reload_thread: threading.Thread | None = None
        self._import_thread: threading.Thread | None = None
        self._closed = False
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        bar = ttk.Frame(self)
        bar.grid(row=0, column=0, columnspan=2, sticky='ew', pady=(0, s(10)))
        self._search = ttk.Entry(bar, width=34)
        self._search.pack(side='left')
        self._search.bind('<Return>', lambda e: self.search())
        ttk.Button(bar, text='搜索', command=self.search).pack(side='left', padx=s(8))
        ttk.Button(bar, text='全部记录', command=self.reset).pack(side='left')
        ttk.Button(bar, text='扫描已有记录', command=self.import_legacy).pack(side='right')
        self._tree = ttk.Treeview(self, columns=('time', 'text', 'status', 'audio'), show='headings', selectmode='browse')
        for key, title, width in [('time', '日期与时间', 155), ('text', '识别内容', 460), ('status', '状态', 80), ('audio', '录音', 70)]:
            self._tree.heading(key, text=title, anchor='w')
            self._tree.column(key, width=s(width), stretch=key == 'text')
        self._tree.grid(row=1, column=0, sticky='nsew')
        scroll = ttk.Scrollbar(self, command=self._tree.yview)
        self._tree.configure(yscrollcommand=scroll.set)
        scroll.grid(row=1, column=1, sticky='ns')
        self._tree.bind('<<TreeviewSelect>>', lambda e: self.show_detail())
        self._tree.bind('<Button-3>', self._show_context_menu)
        self._menu = tk.Menu(self, tearoff=0)
        self._menu.add_command(label='复制文字', command=self.copy_selected)
        self._menu.add_command(label='打开录音', command=self.open_audio)
        self._menu.add_command(label='重新识别', command=self.retry_selected)
        p = ctx.palette
        self._detail = tk.Text(self, height=6, wrap='word', state='disabled', background=p.bg,
                               foreground=p.text, insertbackground=p.text, relief='flat', padx=s(8), pady=s(8))
        self._detail.grid(row=2, column=0, columnspan=2, sticky='ew', pady=s(8))
        actions = ttk.Frame(self)
        actions.grid(row=3, column=0, columnspan=2, sticky='ew')
        self._copy_button = ttk.Button(actions, text='复制文字', command=self.copy_selected)
        self._copy_button.pack(side='left')
        self._audio_button = ttk.Button(actions, text='打开录音', command=self.open_audio)
        self._audio_button.pack(side='left', padx=s(8))
        self._retry_button = ttk.Button(actions, text='重新识别', command=self.retry_selected)
        self._retry_button.pack(side='left', padx=(0, s(8)))
        ttk.Button(actions, text='打开历史文件夹', command=lambda: os.startfile(str(ctx.base_dir))).pack(side='left')
        self._next = ttk.Button(actions, text='下一页', command=lambda: self.turn(1))
        self._next.pack(side='right')
        self._prev = ttk.Button(actions, text='上一页', command=lambda: self.turn(-1))
        self._prev.pack(side='right', padx=s(8))
        self._count = ttk.Label(self, foreground=muted())
        self._count.grid(row=4, column=0, columnspan=2, sticky='w', pady=(s(8), 0))
        self.reload()
        self._import_job = self.after(100, self.import_legacy)

    @staticmethod
    def _audio_column_text(audio_raw: str) -> str:
        if not audio_raw:
            return '—'
        if validate_audio_path(audio_raw) is not None:
            return '有'
        try:
            if Path(audio_raw).exists():
                return '格式不支持'
        except OSError:
            pass
        return '文件缺失'

    def search(self):
        self._query = self._search.get().strip()
        self.offset = 0
        self.reload()

    def reset(self):
        self._search.delete(0, 'end')
        self.search()

    def turn(self, step):
        self.offset = max(0, self.offset + step * PAGE_SIZE)
        self.reload()

    def _fetch_page_data(self, query: str, offset: int, limit: int = PAGE_SIZE, timeout: float = 0.5):
        """执行 SQLite 查询与批量音频路径磁盘存在性校验（可在后台线程安全运行）"""
        total, rows = self.store.search(query, offset=offset, limit=limit, timeout=timeout)
        audio_labels = {row['id']: self._audio_column_text(row['audio']) for row in rows}
        return total, rows, audio_labels

    def _apply_page_data(self, seq: int, query: str, offset: int, total: int, rows: list, audio_labels: dict) -> None:
        """在 Tk 主线程将查询结果渲染到列表（通过序号防乱序回写）"""
        if self._closed or seq != self._reload_seq:
            return
        retrying_sig = tuple(sorted(self._retrying))
        audio_sig = tuple((r['id'], audio_labels.get(r['id'], '—')) for r in rows)
        signature = (total, offset, query, retrying_sig, audio_sig, repr(rows))
        if signature == self._signature:
            return
        self._signature = signature
        selected = self._tree.selection()
        self._tree.delete(*self._tree.get_children())
        self._rows = {r['id']: r for r in rows}
        for row in rows:
            status_label = '识别中…' if row['id'] in self._retrying else STATUS.get(row['status'], row['status'])
            self._tree.insert('', 'end', iid=row['id'], values=(
                time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(row['ts'])),
                ' '.join(row['text'].split())[:150], status_label,
                audio_labels.get(row['id'], '—')))
        if selected and selected[0] in self._rows:
            self._tree.selection_set(selected[0])
        self._prev.configure(state='normal' if offset else 'disabled')
        self._next.configure(state='normal' if offset + PAGE_SIZE < total else 'disabled')
        if not self._retrying:
            self._count.configure(text=f'共 {total} 条 · 第 {offset // PAGE_SIZE + 1} 页 · 历史和录音长期保留，分页不会删除记录')
        self.show_detail()

    def reload(self):
        """同步刷新当前页（用于初始化、显式搜索/翻页与测试；同时递增序号使在途旧异步结果自动作废）"""
        self._reload_seq += 1
        seq = self._reload_seq
        query, offset = self._query, self.offset
        try:
            total, rows, audio_labels = self._fetch_page_data(query, offset, PAGE_SIZE, timeout=0.5)
        except sqlite3.Error:
            self._count.configure(text='历史暂时无法读取，稍后会自动重试；原文件保留')
            return
        self._apply_page_data(seq, query, offset, total, rows, audio_labels)

    def reload_async(self) -> bool:
        """在后台线程执行 SQLite 查询与磁盘存在性校验，通过 UiBridge 回到 Tk 主线程渲染（不阻塞 UI）"""
        if self._closed or self._loading_async:
            return False
        self._loading_async = True
        self._reload_seq += 1
        seq = self._reload_seq
        query, offset = self._query, self.offset

        def _work() -> None:
            try:
                total, rows, audio_labels = self._fetch_page_data(query, offset, PAGE_SIZE, timeout=0.5)
                if not self._closed:
                    self.ctx.bridge.post(self._finish_async_reload, seq, query, offset, total, rows, audio_labels, None)
            except sqlite3.Error as e:
                if not self._closed:
                    self.ctx.bridge.post(self._finish_async_reload, seq, query, offset, 0, [], {}, e)
            except Exception:
                if not self._closed:
                    self.ctx.bridge.post(self._finish_async_reload, seq, query, offset, 0, [], {}, None)

        t = threading.Thread(target=_work, name='HistoryReload', daemon=True)
        self._reload_thread = t
        t.start()
        return True

    def _finish_async_reload(self, seq: int, query: str, offset: int, total: int, rows: list,
                             audio_labels: dict, error) -> None:
        self._loading_async = False
        if self._closed or seq != self._reload_seq:
            return
        if error is not None:
            self._count.configure(text='历史暂时无法读取，稍后会自动重试；原文件保留')
            return
        self._apply_page_data(seq, query, offset, total, rows, audio_labels)

    def selected(self):
        sel = self._tree.selection()
        return self._rows.get(sel[0]) if sel else None

    def show_detail(self):
        row = self.selected()
        valid_audio = validate_audio_path(row.get('audio')) if row else None
        retrying = bool(row and row['id'] in self._retrying)
        self._copy_button.configure(state='normal' if row else 'disabled')
        self._audio_button.configure(state='normal' if valid_audio is not None else 'disabled')
        self._retry_button.configure(
            text='识别中…' if retrying else '重新识别',
            state='normal' if (valid_audio is not None and not retrying) else 'disabled',
        )
        text = ''
        if row:
            text = row['text']
            if row['raw_text'] and row['raw_text'] != text:
                text += '\n\n原始识别：' + row['raw_text']
            if row['output_text'] and row['output_text'] != row['text']:
                text += '\n\n最终输出：' + row['output_text']
            if row['audio']:
                text += '\n\n录音：' + row['audio']
        self._detail.configure(state='normal')
        self._detail.delete('1.0', 'end')
        self._detail.insert('1.0', text)
        self._detail.configure(state='disabled')

    def _show_context_menu(self, event):
        iid = self._tree.identify_row(event.y)
        if not iid or iid not in self._rows:
            return
        self._tree.selection_set(iid)
        self.show_detail()
        row = self._rows[iid]
        valid_audio = validate_audio_path(row.get('audio')) is not None
        retrying = iid in self._retrying
        self._menu.entryconfigure(0, state='normal')
        self._menu.entryconfigure(1, state='normal' if valid_audio else 'disabled')
        self._menu.entryconfigure(2, label='识别中…' if retrying else '重新识别',
                                  state='normal' if (valid_audio and not retrying) else 'disabled')
        try:
            self._menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._menu.grab_release()

    def _copy_text_to_clipboard(self, text: str) -> None:
        if not text:
            return
        copied = False
        try:
            with get_clipboard_lock():
                copied = safe_copy(text)
        except Exception:
            copied = False
        if not copied:
            self.clipboard_clear()
            self.clipboard_append(text)

    def copy_selected(self):
        row = self.selected()
        if row:
            self._copy_text_to_clipboard(row['output_text'] or row['text'])

    def open_audio(self):
        row = self.selected()
        if not row or not row.get('audio'):
            return
        audio = validate_audio_path(row['audio'])
        if audio is None:
            self._count.configure(text='无法打开录音：音频文件不存在或不在允许的格式白名单中')
            return
        try:
            os.startfile(str(audio))
        except OSError as e:
            self._count.configure(text=f'无法打开录音：{e}')

    def retry_selected(self, *, force_silent: bool = False) -> bool:
        """一键重新识别当前选中的历史记录"""
        row = self.selected()
        if not row:
            return False
        return self._start_retry(row['id'], row.get('audio'), force_silent=force_silent)

    def _start_retry(self, record_id: str, audio_raw, *, force_silent: bool = False) -> bool:
        if self._closed or not record_id:
            return False
        if record_id in self._retrying:
            return False
        audio = validate_audio_path(audio_raw)
        if audio is None:
            self._count.configure(text='无法重新识别：音频文件不存在或不在允许的格式白名单中')
            return False

        retry_fn = getattr(self.ctx.controller, 'retry_history_record', None)
        if not callable(retry_fn):
            self._count.configure(text='当前模式暂不支持重新识别')
            return False

        self._retrying.add(record_id)
        self._signature = None
        self.reload()
        self._count.configure(text='正在重新识别…')

        def on_done(result) -> None:
            if not self._closed:
                self.ctx.bridge.post(self._on_retry_done, result, audio)

        try:
            retry_fn(record_id, audio, store=self.store, force_silent=force_silent, on_done=on_done)
        except Exception as e:
            self._retrying.discard(record_id)
            self._signature = None
            self.reload()
            self._count.configure(text=f'重新识别启动失败：{e}')
            return False
        return True

    def _on_retry_done(self, result, audio: Path) -> None:
        record_id = getattr(result, 'record_id', '')
        self._retrying.discard(record_id)
        if self._closed:
            return

        status = getattr(result, 'status', 'error')
        message = getattr(result, 'message', '')

        if status == 'needs_confirm_silent':
            self._signature = None
            self.reload()
            prompt = message or '检测到该录音几乎全静音，仍要重新识别吗？'
            if messagebox.askyesno('录音几乎静音', prompt, parent=self):
                self._start_retry(record_id, audio, force_silent=True)
            else:
                self._count.configure(text='已取消重新识别（录音几乎静音）')
            return

        if status == 'ok':
            text = getattr(result, 'text', '')
            if text:
                self._copy_text_to_clipboard(text)
            self._signature = None
            self.reload()
            if record_id in self._rows:
                self._tree.selection_set(record_id)
                self.show_detail()
            self._count.configure(text=message or '已重新识别并复制到剪贴板')
            return

        if status == 'empty':
            self._signature = None
            self.reload()
            self._count.configure(text=message or '云端未识别出文字，已保留原记录')
            return

        self._signature = None
        self.reload()
        self._count.configure(text=f'重新识别失败：{message or "未知错误"}')

    def import_legacy(self):
        if self._scanning or self._closed:
            return
        self._scanning = True
        self._count.configure(text='正在读取已有日记和录音…')
        def work():
            try:
                self.store.import_legacy()
                if not self._closed:
                    self.ctx.bridge.post(self._imported, '')
            except Exception as e:
                if not self._closed:
                    self.ctx.bridge.post(self._imported, str(e))
        t = threading.Thread(target=work, name='HistoryImport', daemon=True)
        self._import_thread = t
        t.start()

    def request_stop_background(self, timeout: float = 1.0) -> None:
        """线程安全地中止旧记录扫描与后台异步刷新并短暂等待收尾（不触碰 Tk 控件）"""
        self._closed = True
        self.store.request_stop()
        for t in (self._import_thread, self._reload_thread):
            if t is not None and t.is_alive() and t is not threading.current_thread():
                t.join(timeout=timeout)

    def stop_background(self, timeout: float = 1.0) -> None:
        """在界面主线程退出时取消挂起的定时器并中止旧记录扫描"""
        self._closed = True
        job = getattr(self, '_import_job', None)
        if job is not None:
            try:
                self.after_cancel(job)
            except tk.TclError:
                pass
            self._import_job = None
        self.request_stop_background(timeout=timeout)

    def _imported(self, error):
        if self._closed:
            return
        self._scanning = False
        self._signature = None
        self.reload()
        if error:
            self._count.configure(text=f'读取旧记录失败，原文件保留：{error}')

    def refresh(self):
        if time.monotonic() - self._last_refresh >= 2 and not self._scanning:
            self._last_refresh = time.monotonic()
            self.reload_async()
