# coding: utf-8
"""使用当前主题的消息框与文件选择框，避免深色页面弹出白色窗口。"""

from __future__ import annotations

import fnmatch
import os
import tkinter as tk
from pathlib import Path
from tkinter import simpledialog, ttk

from .theme import current, s, set_dark_titlebar


class ThemedDialog(simpledialog.Dialog):
    def body(self, master):
        palette = current()
        self.configure(background=palette.bg)
        master.configure(background=palette.bg)
        set_dark_titlebar(self, palette.dark)


class MessageDialog(ThemedDialog):
    def __init__(self, parent, title, message, *, question=False):
        self.message = message
        self.question = question
        self.result = False
        super().__init__(parent, title)

    def body(self, master):
        super().body(master)
        ttk.Label(master, text=self.message, wraplength=s(480), justify='left').pack(padx=s(16), pady=s(14))

    def buttonbox(self):
        box = ttk.Frame(self)
        box.pack(pady=s(10))
        ttk.Button(box, text='是' if self.question else '确定', style='Accent.TButton', command=self.ok).pack(side='left', padx=s(6))
        if self.question:
            ttk.Button(box, text='否', command=self.cancel).pack(side='left', padx=s(6))
        self.bind('<Return>', self.ok)
        self.bind('<Escape>', self.cancel)

    def apply(self):
        self.result = True


def showerror(title, message, *, parent):
    return MessageDialog(parent, title, message).result


def askyesno(title, message, *, parent):
    return bool(MessageDialog(parent, title, message, question=True).result)


class FileDialog(ThemedDialog):
    def __init__(self, parent, title, filetypes, initialdir=None):
        self.filetypes = list(filetypes)
        self.directory = Path(initialdir or Path.home()).resolve()
        self.result = ()
        self.paths = {}
        super().__init__(parent, title)

    def body(self, master):
        super().body(master)
        self._body = master
        self.minsize(min(s(620), self.winfo_screenwidth() - 40), min(s(420), self.winfo_screenheight() - 80))
        master.columnconfigure(1, weight=1)
        master.rowconfigure(1, weight=1)
        ttk.Button(master, text='上一级', command=self.up).grid(row=0, column=0, padx=s(6), pady=s(6))
        self.location = ttk.Entry(master, width=72)
        self.location.grid(row=0, column=1, columnspan=2, sticky='ew', padx=s(6))
        self.location.bind('<Return>', lambda e: (self.navigate(), 'break')[1])
        self.tree = ttk.Treeview(master, columns=('name', 'kind'), show='headings', selectmode='extended', height=16)
        self.tree.heading('name', text='名称（双击进入文件夹；Ctrl / Shift 多选文件）')
        self.tree.heading('kind', text='类型')
        self.tree.column('name', width=s(560))
        self.tree.column('kind', width=s(90), stretch=False)
        self.tree.grid(row=1, column=0, columnspan=2, sticky='nsew', padx=(s(6), 0))
        scroll = ttk.Scrollbar(master, command=self.tree.yview)
        scroll.grid(row=1, column=2, sticky='ns')
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.bind('<Double-1>', self.activate)
        self.tree.bind('<Return>', self.activate)
        self.filter = ttk.Combobox(master, state='readonly', values=[kind for kind, _ in self.filetypes], width=44)
        self.filter.current(0)
        self.filter.grid(row=2, column=0, columnspan=2, sticky='w', padx=s(6), pady=s(6))
        self.filter.bind('<<ComboboxSelected>>', lambda e: self.load())
        self.error = ttk.Label(master, text='', foreground=current().bad)
        self.error.grid(row=3, column=0, columnspan=3, sticky='w', padx=s(6))
        self.load()
        return self.location

    def buttonbox(self):
        box = ttk.Frame(self)
        self._body.pack_forget()
        box.pack(side='bottom', pady=s(10))
        self._body.pack(fill='both', expand=True, padx=s(5), pady=s(5))
        ttk.Button(box, text='打开', style='Accent.TButton', command=self.ok).pack(side='left', padx=s(6))
        ttk.Button(box, text='取消', command=self.cancel).pack(side='left', padx=s(6))
        self.bind('<Escape>', self.cancel)

    def load(self):
        try:
            entries = sorted(self.directory.iterdir(), key=lambda p: (not p.is_dir(), p.name.casefold()))
        except OSError as e:
            self.error.configure(text=f'无法读取此目录：{e}')
            return False
        self.location.delete(0, 'end')
        self.location.insert(0, str(self.directory))
        self.tree.delete(*self.tree.get_children())
        self.paths.clear()
        patterns = self.filetypes[max(0, self.filter.current())][1].split()
        for path in entries:
            if path.is_dir() or any(pattern in ('*', '*.*') or fnmatch.fnmatch(path.name.lower(), pattern.lower()) for pattern in patterns):
                iid = self.tree.insert('', 'end', values=(path.name, '文件夹' if path.is_dir() else path.suffix))
                self.paths[iid] = path
        self.error.configure(text='')
        return True

    def typed_path(self):
        value = os.path.expandvars(self.location.get().strip().strip('"'))
        path = Path(value).expanduser() if value else self.directory
        return path if path.is_absolute() else self.directory / path

    def enter_directory(self, path):
        previous = self.directory
        self.directory = path.resolve()
        if not self.load():
            self.directory = previous

    def navigate(self):
        path = self.typed_path()
        if path.is_dir():
            self.enter_directory(path)
        elif path.is_file():
            self.ok()
        else:
            self.error.configure(text='目录或文件不存在')

    def up(self):
        self.enter_directory(self.directory.parent)

    def activate(self, event=None):
        if event is not None and getattr(event, 'num', None) == 1:
            iid = self.tree.identify_row(event.y)
            if iid:
                self.tree.selection_set(iid)
        chosen = self.tree.selection()
        if not chosen:
            return
        path = self.paths[chosen[0]]
        if path.is_dir():
            self.enter_directory(path)
        else:
            self.ok()

    def validate(self):
        typed = self.typed_path()
        if typed.is_dir() and typed.resolve() != self.directory:
            self.enter_directory(typed)
            return False
        paths = [typed] if typed.is_file() else [self.paths[i] for i in self.tree.selection() if self.paths[i].is_file()]
        if not paths:
            self.error.configure(text='请选择一个或多个文件')
            return False
        self._selected = tuple(str(p.resolve()) for p in paths)
        return True

    def apply(self):
        self.result = self._selected


def askopenfilenames(*, parent, title='选择文件', filetypes=(('所有文件', '*.*'),), initialdir=None):
    return FileDialog(parent, title, filetypes, initialdir).result or ()
