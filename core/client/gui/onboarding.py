# coding: utf-8
"""
新手引导：三步把软件配到能用

  1. 选识别服务（阿里云百炼 / Google Gemini）和地域
  2. 点链接到官方控制台创建 API Key，粘贴到这里保存
  3. 告诉用户怎么说话（按住 CapsLock 或鼠标侧键 X2）

第一次启动发现没有 Key 时自动打开；也可以在「设置」页点「新手引导…」随时重看。
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from config_client import ClientConfig as Config

from .. import logger
from .. import settings as store
from ..stt.env import provider as active_provider
from . import links
from .context import Ctx
from .theme import current, font, muted, s, set_dark_titlebar
from .widgets import LinkLabel, WrapLabel

PROVIDERS = {'aliyun': '阿里云百炼（国内可用，推荐）', 'gemini': 'Google Gemini（需要能访问 Google）'}
REGIONS = {'cn': '北京（国内站）', 'sg': '新加坡（国际站）'}
STEP_TITLES = {1: '选择识别服务', 2: '获取并填写 API Key', 3: '开始使用'}


def _label(provider: str) -> str:
    return '阿里云百炼' if provider != 'gemini' else 'Google Gemini'


class OnboardingDialog(tk.Toplevel):
    """三步向导；所有文字都尽量写给第一次用的人看"""

    def __init__(self, parent, ctx: Ctx, *, on_done=None):
        super().__init__(parent)
        self.ctx = ctx
        self.on_done = on_done
        self.result = False
        self._step = 1
        self._provider = tk.StringVar(value=active_provider())
        self._region = tk.StringVar(value='cn' if str(Config.aliyun_region).lower() == 'cn' else 'sg')
        self._key = tk.StringVar()

        self.withdraw()
        self.title('新手引导 · CapsWriter Online')
        self.configure(background=current().bg)
        self.resizable(False, False)
        self.transient(parent)
        self.protocol('WM_DELETE_WINDOW', self._skip)

        self._build()
        self._render()
        self.update_idletasks()
        self._center(parent)
        self.deiconify()
        try:
            self.grab_set()
        except tk.TclError:
            pass
        self.focus_set()

    # ------------------------------------------------------------------

    def _build(self) -> None:
        p = current()
        root = ttk.Frame(self, padding=(s(22), s(18)))
        root.pack(fill='both', expand=True)
        root.columnconfigure(0, weight=1)

        self._step_label = ttk.Label(root, text='', foreground=muted())
        self._step_label.grid(row=0, column=0, sticky='w')
        self._title = ttk.Label(root, text='', font=font(self, 15, True))
        self._title.grid(row=1, column=0, sticky='w', pady=(s(2), s(10)))

        self._body = ttk.Frame(root)
        self._body.grid(row=2, column=0, sticky='nsew')
        self._body.columnconfigure(0, weight=1)

        bar = ttk.Frame(root)
        bar.grid(row=3, column=0, sticky='ew', pady=(s(16), s(0)))
        self._skip_btn = ttk.Button(bar, text='以后再说', command=self._skip)
        self._skip_btn.pack(side='left')
        self._next_btn = ttk.Button(bar, text='下一步', style='Accent.TButton', command=self._next)
        self._next_btn.pack(side='right')
        self._back_btn = ttk.Button(bar, text='上一步', command=self._back)
        self._back_btn.pack(side='right', padx=(0, s(8)))

        self.bind('<Escape>', lambda e: self._skip())
        self.configure(background=p.bg)
        set_dark_titlebar(self, p.dark)

    def _center(self, parent) -> None:
        w, h = self.winfo_reqwidth(), self.winfo_reqheight()
        try:
            x = parent.winfo_rootx() + max(0, (parent.winfo_width() - w) // 2)
            y = parent.winfo_rooty() + max(0, (parent.winfo_height() - h) // 3)
        except tk.TclError:
            return
        self.geometry(f'+{x}+{y}')

    def _clear_body(self) -> None:
        for child in self._body.winfo_children():
            child.destroy()

    # ------------------------------------------------------------------
    # 三个步骤
    # ------------------------------------------------------------------

    def _render(self) -> None:
        self._clear_body()
        self._step_label.configure(text=f'第 {self._step} 步 / 共 3 步')
        self._title.configure(text=STEP_TITLES[self._step])
        (self._step_one, self._step_two, self._step_three)[self._step - 1]()
        self._back_btn.configure(state='normal' if self._step > 1 else 'disabled')
        self._next_btn.configure(text='完成' if self._step == 3 else '下一步')
        self._next_btn.configure(state='normal' if self._can_continue() else 'disabled')

    def _can_continue(self) -> bool:
        # 第 2 步必须先把 Key 保存好；不想现在填就走左下角「以后再说」
        if self._step == 2:
            return store.has_api_key(self._provider.get())
        return True

    def _step_one(self) -> None:
        box = self._body
        WrapLabel(box, margin=s(30), text=(
            'CapsWriter 把你说的话上传到云端识别，本机不跑模型。两家都有免费额度，'
            '按音频时长计费（大约每分钟不到一分钱美元）。选一家即可，之后可以随时换。')).grid(
            row=0, column=0, sticky='w', pady=(0, s(12)))

        for i, (prov, text) in enumerate(PROVIDERS.items(), start=1):
            ttk.Radiobutton(box, text=text, value=prov, variable=self._provider,
                            command=self._provider_changed).grid(row=i, column=0, sticky='w', pady=s(3))

        self._region_row = ttk.Frame(box)
        self._region_row.grid(row=3, column=0, sticky='w', pady=(s(8), 0))
        ttk.Label(self._region_row, text='阿里云地域').pack(side='left')
        self._region_box = ttk.Combobox(self._region_row, state='readonly', width=18,
                                        values=[REGIONS[k] for k in REGIONS])
        self._region_box.pack(side='left', padx=s(10))
        self._region_box.set(REGIONS[self._region.get()])
        self._region_box.bind('<<ComboboxSelected>>', self._region_changed)

        self._privacy = WrapLabel(box, margin=s(30), foreground=muted(), text='')
        self._privacy.grid(row=4, column=0, sticky='w', pady=(s(14), 0))
        self._provider_changed()

    def _step_two(self) -> None:
        box = self._body
        prov = self._provider.get()
        name = _label(prov)
        WrapLabel(box, margin=s(30), text=(
            f'在 {name} 的官网登录后创建一个 API Key（一串以 sk- 开头的字符），复制下来粘贴到下面。'
            '如果已经有 Key，也可以直接粘贴。')).grid(row=0, column=0, sticky='w', pady=(0, s(10)))

        row = ttk.Frame(box)
        row.grid(row=1, column=0, sticky='w', pady=(0, s(8)))
        ttk.Label(row, text=f'打开 {name}：').pack(side='left')
        self._open_link = LinkLabel(row, text='创建 API Key（在浏览器中打开）↗',
                                    url=links.key_page_url(prov, self._region.get()))
        self._open_link.pack(side='left')

        entry_row = ttk.Frame(box)
        entry_row.grid(row=2, column=0, sticky='ew', pady=(s(4), 0))
        entry_row.columnconfigure(0, weight=1)
        self._key_entry = ttk.Entry(entry_row, textvariable=self._key, show='•')
        self._key_entry.grid(row=0, column=0, sticky='ew')
        ttk.Button(entry_row, text='保存', style='Accent.TButton', command=self._save_key).grid(
            row=0, column=1, padx=(s(8), 0))

        self._status = WrapLabel(box, margin=s(30), text='')
        self._status.grid(row=3, column=0, sticky='w', pady=(s(8), 0))
        WrapLabel(box, margin=s(30), foreground=muted(), text=(
            'Key 只保存在本机的 .env 文件里，不会写进日志、设置文件，也不会显示出来。')).grid(
            row=4, column=0, sticky='w', pady=(s(10), 0))
        self._key_entry.focus_set()
        self.bind('<Return>', lambda e: self._save_key())

    def _step_three(self) -> None:
        box = self._body
        prov = self._provider.get()
        has_key = store.has_api_key(prov)
        p = current()
        WrapLabel(box, margin=s(30), text=('✓ API Key 已配置。' if has_key else '还没有配置 Key，可以之后再补。'),
                  foreground=p.ok if has_key else p.warn).grid(row=0, column=0, sticky='w', pady=(0, s(10)))

        WrapLabel(box, margin=s(30), text=(
            '用法：按住 CapsLock（大写锁定键）或鼠标侧键 X2 说话，说完松开，文字会自动出现在光标处。'
            'CapsLock 短按仍然切换大小写，只有按住说话才会录音。')).grid(row=1, column=0, sticky='w')

        tips = ttk.Frame(box)
        tips.grid(row=2, column=0, sticky='w', pady=(s(12), 0))
        LinkLabel(tips, text='打开设置页（改快捷键、热词、界面风格）',
                  command=lambda: self.ctx.goto('settings')).pack(side='left')
        WrapLabel(box, margin=s(30), foreground=muted(), text=(
            '识别记录和录音保存在程序目录里；关窗口会最小化到托盘，右键托盘图标可以退出。')).grid(
            row=3, column=0, sticky='w', pady=(s(10), 0))

    # ------------------------------------------------------------------
    # 交互
    # ------------------------------------------------------------------

    def _provider_changed(self) -> None:
        prov = self._provider.get()
        if hasattr(self, '_region_row'):
            if prov == 'aliyun':
                self._region_row.grid()
            else:
                self._region_row.grid_remove()
        self._privacy.configure(text=(
            '隐私：你说的每一句话都会上传到所选的云端服务。阿里云的数据使用以阿里云服务条款为准；'
            'Google 免费层的数据可能被用于改进产品，听写个人内容建议在 AI Studio 绑定计费。'
            '两家都没有「按 Key 查询剩余额度」的接口，程序里的额度是本地记账。'))

    def _region_changed(self, _event=None) -> None:
        text = self._region_box.get()
        self._region.set('cn' if text == REGIONS['cn'] else 'sg')

    def _next(self) -> None:
        if self._step == 1:
            self._apply_provider()
        if self._step < 3:
            self._step += 1
            self._render()
        else:
            self._finish()

    def _back(self) -> None:
        if self._step > 1:
            self._step -= 1
            self._render()

    def _apply_provider(self) -> None:
        """第 1 步的选择立即保存，后面填的 Key 才对得上服务商"""
        values = {'stt_provider': self._provider.get()}
        if self._provider.get() == 'aliyun':
            values['aliyun_region'] = self._region.get()
        try:
            store.save(self.ctx.settings_path, values)
        except OSError as e:
            logger.warning(f'新手引导保存识别服务失败: {e}')
        try:
            self.ctx.controller.reload_stt()
        except Exception as e:      # noqa: BLE001 — 客户端没起来时也能先把引导走完
            logger.debug(f'新手引导重载识别失败: {e}')

    def _save_key(self) -> None:
        key = self._key.get().strip()
        p = current()
        if not key:
            self._status.configure(text='请先粘贴 API Key', foreground=p.bad)
            return
        prov = self._provider.get()
        try:
            store.set_api_key(self.ctx.env_path, key, prov)
        except (ValueError, OSError) as e:
            self._status.configure(text=f'保存失败：{e}', foreground=p.bad)
            return
        self._status.configure(text='✓ 已保存（只写在本机 .env 里）', foreground=p.ok)
        self._next_btn.configure(state='normal')
        if prov == active_provider():
            try:
                self.ctx.controller.reload_stt()
            except Exception as e:      # noqa: BLE001
                logger.debug(f'新手引导重载识别失败: {e}')
        self._key.set('')

    def _finish(self) -> None:
        self.result = True
        self._close(True)

    def _skip(self) -> None:
        self.result = False
        self._close(False)

    def _close(self, done: bool) -> None:
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()
        if self.on_done is not None:
            self.on_done(done)
