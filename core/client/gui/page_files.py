# coding: utf-8
"""文件转录页：添加音视频 / 字幕文件，云端转录并生成 .srt / .txt / .json"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from tkinter import ttk
from . import dialogs as filedialog
from typing import Dict, Iterable, List

from .context import Ctx
from .widgets import WrapLabel
from .theme import muted, s

MEDIA_TYPES = [
    ('音视频与字幕文本', '*.mp3 *.wav *.m4a *.aac *.flac *.ogg *.opus *.wma *.mp4 *.mkv *.mov *.avi *.webm *.flv *.ts '
                       '*.txt *.json *.srt *.vtt'),
    ('所有文件', '*.*'),
]
STAGE_TEXT = {'queued': '等待中', 'extract': '提取音频…', 'chunks': '云端转录中', 'done': '完成', 'failed': '失败'}


class FilesPage(ttk.Frame):
    def __init__(self, master, ctx: Ctx):
        super().__init__(master, padding=s(16))
        self.ctx = ctx
        self._rows: Dict[str, str] = {}         # 路径 → Treeview iid
        self._outputs: Dict[str, List[str]] = {}
        self._build()

    def _build(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)
        ttk.Label(self, text='把音视频转成字幕和文字', font=('Microsoft YaHei UI', 14, 'bold')).grid(row=0, column=0, sticky='w')
        WrapLabel(self, margin=s(64), foreground=muted(), text=(
            '支持常见音视频格式（需要已安装 FFmpeg）。结果与源文件放在同一目录：.srt 字幕、.txt 文本、.json 原始时间戳。'
            '也可以直接把文件拖到 CapsWriter-Online.exe 图标上，或选已有的 .txt / .srt 重新对齐时间轴。'
        )).grid(row=1, column=0, sticky='w', pady=(s(4), s(10)))

        cols = ('file', 'status', 'progress', 'result')
        self._tree = ttk.Treeview(self, columns=cols, show='headings', selectmode='browse')
        for col, head, width, stretch in (('file', '文件（双击打开所在文件夹）', 330, True), ('status', '状态', 110, False),
                                          ('progress', '进度', 80, False), ('result', '结果 / 失败原因', 260, True)):
            self._tree.heading(col, text=head, anchor='w')
            self._tree.column(col, width=s(width), anchor='w', stretch=stretch)
        scroll = ttk.Scrollbar(self, orient='vertical', command=self._tree.yview)
        self._tree.configure(yscrollcommand=scroll.set)
        self._tree.grid(row=2, column=0, sticky='nsew')
        scroll.grid(row=2, column=1, sticky='ns')
        self._tree.bind('<Double-1>', lambda e: self.open_result_folder())

        bar = ttk.Frame(self)
        bar.grid(row=3, column=0, sticky='ew', pady=(s(10), s(0)))
        ttk.Button(bar, text='添加文件并转录…', style='Accent.TButton', command=self.choose_files).pack(side='left')
        ttk.Button(bar, text='打开结果所在文件夹', command=self.open_result_folder).pack(side='left', padx=s(8))
        ttk.Button(bar, text='清除已结束', command=self.clear_finished).pack(side='right')
        WrapLabel(self, margin=s(64), foreground=muted(), text=(
            '提示：长音频会按约 20 分钟分块上传。Tier 1 的整段识别每分钟只有 1 万输入 token，块多时会遇到 429，'
            '程序会按云端提示自动等待后重试，所以长文件耗时偏长是正常的。'
        )).grid(row=4, column=0, sticky='w', pady=(s(8), s(0)))

    # ------------------------------------------------------------------

    def choose_files(self) -> None:
        paths = filedialog.askopenfilenames(parent=self.winfo_toplevel(), title='选择要转录的文件', filetypes=MEDIA_TYPES)
        if paths:
            self.add_files([Path(p) for p in paths])

    def add_files(self, files: Iterable[Path], start: bool = True) -> None:
        files = [Path(f) for f in files if Path(f).exists()]
        for f in files:
            key = str(f)
            if key in self._rows and self._tree.exists(self._rows[key]):
                self._tree.item(self._rows[key], values=(f.name, STAGE_TEXT['queued'], '', ''))
            else:
                self._rows[key] = self._tree.insert('', 'end', values=(f.name, STAGE_TEXT['queued'], '', ''))
            self._outputs.pop(key, None)
        if files and start:
            if not self.ctx.controller.submit_files(files):
                for f in files:
                    self._set(str(f), '失败', '', '客户端尚未启动，请稍后再试')

    def on_file_event(self, file: str, stage: str, done: int = 0, total: int = 0, message: str = '',
                      outputs: List[str] | None = None) -> None:
        if file not in self._rows or not self._tree.exists(self._rows[file]):
            self._rows[file] = self._tree.insert('', 'end', values=(Path(file).name, '', '', ''))
        if stage == 'chunks':
            self._set(file, STAGE_TEXT['chunks'], f'{done}/{total} 块' if total else '', None)
        elif stage == 'done':
            self._outputs[file] = list(outputs or [])
            names = '、'.join(Path(o).suffix.lstrip('.') for o in self._outputs[file]) or '无输出'
            self._set(file, STAGE_TEXT['done'], '', f'已生成：{names}')
        elif stage == 'failed':
            self._set(file, STAGE_TEXT['failed'], '', message)
        else:
            self._set(file, STAGE_TEXT.get(stage, stage), '', '')

    def _set(self, file: str, status: str, progress: str, result) -> None:
        iid = self._rows[file]
        cur = self._tree.item(iid, 'values')
        self._tree.item(iid, values=(Path(file).name, status, progress, cur[3] if result is None else result))

    def open_result_folder(self) -> None:
        sel = self._tree.selection()
        if not sel:
            return
        file = next((path for path, iid in self._rows.items() if iid == sel[0]), None)
        if file is None:
            return
        outs = self._outputs.get(file)
        target = outs[0] if outs else file
        if os.path.exists(target):
            subprocess.Popen(['explorer', '/select,', os.path.normpath(target)])

    def clear_finished(self) -> None:
        for key, iid in list(self._rows.items()):
            if self._tree.exists(iid) and self._tree.item(iid, 'values')[1] in ('完成', '失败'):
                self._tree.delete(iid)
                self._rows.pop(key, None)
                self._outputs.pop(key, None)
