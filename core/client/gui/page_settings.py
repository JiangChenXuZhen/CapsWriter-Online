# coding: utf-8
"""设置页：识别服务与 Key、识别选项、快捷键、输出、额度、系统"""

from __future__ import annotations

import os
import tkinter as tk
import webbrowser
from tkinter import simpledialog, ttk
from typing import Dict

from config_client import ClientConfig as Config

from .. import logger
from .. import settings as store
from ..stt.env import key_env_name, provider as active_provider, provider_label
from ..stt.options import LANGUAGE_MAP
from . import autostart, links
from .context import Ctx
from .links import AI_STUDIO_KEY_URL, ALIYUN_KEY_URLS          # 兼容旧引用；新代码用 links.key_page_url()
from .onboarding import OnboardingDialog
from .widgets import LinkLabel, ScrollPage, WrapLabel
from .theme import current, muted, s, set_dark_titlebar
from . import dialogs as messagebox

PROVIDERS = {'aliyun': '阿里云百炼（Fun-ASR / Qwen-Audio，推荐）', 'gemini': 'Google Gemini 3.5 Transcribe'}
ALIYUN_MODELS = ('fun-asr-realtime', 'qwen-audio-4-asr-streaming', 'qwen-audio-3.1-asr-flash-streaming')
REGIONS = {'sg': '新加坡（国际站，dashscope-intl）', 'cn': '北京（国内站，dashscope）'}

LANGUAGE_NAMES = {
    'auto': '自动检测（支持中英夹杂）', 'chinese': '中文（普通话）', 'cantonese': '粤语', 'english': '英语',
    'japanese': '日语', 'korean': '韩语', 'german': '德语', 'french': '法语', 'russian': '俄语',
    'spanish': '西班牙语', 'portuguese': '葡萄牙语', 'arabic': '阿拉伯语', 'hindi': '印地语',
    'thai': '泰语', 'vietnamese': '越南语', 'indonesian': '印尼语',
}
# 界面里能勾选的快捷键：(键名, 类型, 显示名)；更复杂的组合键在 config_client.py 里改
SHORTCUT_PRESETS = (
    ('caps_lock', 'keyboard', 'CapsLock（短按仍是切换大小写，长按说话）'),
    ('x2', 'mouse', '鼠标侧键 X2（前进键）'),
    ('x1', 'mouse', '鼠标侧键 X1（后退键）'),
)
NO_EXTRA = '（不另加）'
EXTRA_KEYS = {NO_EXTRA: None, 'F8': 'f8', 'F9': 'f9', 'F10': 'f10', 'F11': 'f11', 'F12': 'f12',
              '右 Ctrl': 'ctrl_r', '右 Alt': 'alt_gr', 'Scroll Lock': 'scroll_lock', 'Pause': 'pause'}
FIELD_NAMES = {'quota_rpm': '每分钟请求数上限', 'quota_tpm': '每分钟输入 token 上限', 'monthly_budget_usd': '每月预算',
               'aliyun_free_seconds': '免费额度（秒）'}
# 改了这些要重建识别后端、重新预热
BACKEND_KEYS = ('stt_provider', 'stt_backend', 'aliyun_model', 'aliyun_region', 'aliyun_workspace_id')

BACKENDS = {'live': 'Live 流式（边说边传，延迟最低，推荐）', 'sync': '整段识别（松手后整段上传）'}
CAPTIONS = {'off': '不显示', 'status': '显示状态（● 正在听… / 识别中…）',
            'live': '显示状态，并边说边显示实时字幕（仅 Live 模式）'}
THEMES = {
    'auto': 'WinUI 3（Fluent 2）· 跟随系统深浅色（推荐）',
    'winui3-light': 'WinUI 3（Fluent 2）· 浅色',
    'winui3-dark': 'WinUI 3（Fluent 2）· 深色',
    'm3-auto': 'Material 3 Expressive · 跟随系统深浅色',
    'm3-light': 'Material 3 Expressive · 浅色',
    'm3-dark': 'Material 3 Expressive · 深色',
    'native': '经典浅色（Windows 原生控件）',
    'dark': '经典暗色',
    'modern': 'Sun Valley（跟随系统深浅色，但在虚拟机里较慢）',
}
MODES = {'smart': '智能整理（去语气词、规范数字）', 'verbatim': '逐字转写（原样保留）'}
ARCHIVE_FORMATS = {'opus': 'Opus · 高压缩语音（24 kbps，推荐）', 'mp3': 'MP3 · 兼容旧播放器（64 kbps）', 'wav': 'WAV · 不压缩'}


def _reverse(d: Dict[str, str]) -> Dict[str, str]:
    return {v: k for k, v in d.items()}


class SettingsPage(ScrollPage):
    def __init__(self, master, ctx: Ctx):
        super().__init__(master, ctx.palette, s(16))
        self.ctx = ctx
        self._vars: Dict[str, tk.Variable] = {}
        self._combos: Dict[str, tuple] = {}         # 键 → (下拉框, {配置值: 显示名})
        self._sc_vars: Dict[str, tk.BooleanVar] = {}
        self._sc_other: list = []                   # 界面不管的快捷键（组合键、已禁用项），保存时原样保留
        self._prov_widgets: Dict[str, list] = {'aliyun': [], 'gemini': []}     # 只在对应服务商下显示的控件
        self._build()
        self.load_from_config()

    # ------------------------------------------------------------------
    # 布局
    # ------------------------------------------------------------------

    def _section(self, title: str, row: int) -> ttk.Frame:
        box = ttk.LabelFrame(self.body, text=f'  {title}  ', padding=(s(16), s(10), s(16), s(12)))
        box.grid(row=row, column=0, sticky='ew', pady=(s(4), s(12)))
        box.columnconfigure(1, weight=1)
        return box

    def _combo(self, parent, row: int, label: str, key: str, options: Dict[str, str]) -> list:
        lab = ttk.Label(parent, text=label)
        lab.grid(row=row, column=0, sticky='w', pady=s(4))
        box = ttk.Combobox(parent, values=list(options.values()), state='readonly', width=34)
        box.grid(row=row, column=1, columnspan=2, sticky='ew', padx=s(12))
        self._combos[key] = (box, options)
        return [lab, box]

    def _check(self, parent, row: int, label: str, key: str, col: int = 0, span: int = 2) -> None:
        var = tk.BooleanVar()
        self._vars[key] = var
        ttk.Checkbutton(parent, text=label, variable=var).grid(row=row, column=col, columnspan=span, sticky='w', pady=s(3))

    def _entry(self, parent, row: int, label: str, key: str, hint: str = '', width: int = 10,
               values: tuple = ()) -> list:
        """一行文字输入（给了 values 就是可选可填的下拉框）"""
        lab = ttk.Label(parent, text=label)
        lab.grid(row=row, column=0, sticky='w', pady=s(4))
        var = tk.StringVar()
        self._vars[key] = var
        editor = ttk.Frame(parent)
        editor.grid(row=row, column=1, columnspan=2, sticky='ew', padx=s(12), pady=s(3))
        editor.columnconfigure(1, weight=1)
        if values:
            box = ttk.Combobox(editor, textvariable=var, values=list(values), width=width)
        else:
            box = ttk.Entry(editor, textvariable=var, width=width)
        box.grid(row=0, column=0, sticky='w')
        widgets = [lab, editor]
        if hint:
            note = WrapLabel(editor, margin=box.winfo_reqwidth() + s(16), text=hint, foreground=muted())
            note.grid(row=0, column=1, sticky='ew', padx=(s(12), 0))
        return widgets

    def _build(self) -> None:
        self.body.columnconfigure(0, weight=1)

        # 识别服务与 Key
        key = self._section('识别服务与 API Key', 0)
        self._combo(key, 0, '识别服务', 'stt_provider', PROVIDERS)
        self._combos['stt_provider'][0].bind('<<ComboboxSelected>>', lambda e: self._provider_changed())
        self._prov_widgets['aliyun'] += self._entry(
            key, 1, '模型', 'aliyun_model', 'fun-asr-realtime 延迟低（默认）；qwen-audio-4-asr-streaming 更便宜且准确率高（国际站 $0.00005/秒，免费 36000 秒）；也可手填其他模型 ID',
            width=36, values=ALIYUN_MODELS)
        self._prov_widgets['aliyun'] += self._combo(key, 2, '地域', 'aliyun_region', REGIONS)
        self._key_row = ttk.Frame(key)
        self._key_row.grid(row=3, column=0, columnspan=3, sticky='w', pady=(s(6), s(0)))
        self._key_state = ttk.Label(self._key_row, text='')
        self._key_state.pack(side='left')
        self._key_link = LinkLabel(self._key_row, text='', url='')
        self._key_link.pack(side='left', padx=(s(6), 0))
        row = ttk.Frame(key)
        row.grid(row=4, column=0, columnspan=3, sticky='w', pady=(s(6), s(0)))
        ttk.Button(row, text='设置 / 更换 Key…', command=self.change_key).pack(side='left')
        ttk.Button(row, text='测试连接', command=self.test_connection).pack(side='left', padx=s(8))
        self._get_key = ttk.Button(row, text='获取 Key', command=self._open_key_page)
        self._get_key.pack(side='left')
        self._test_result = WrapLabel(key, margin=s(40), text='')
        self._test_result.grid(row=5, column=0, columnspan=3, sticky='w', pady=(s(6), s(0)))
        self._key_note = WrapLabel(key, margin=s(40), foreground=muted(), text='')
        self._key_note.grid(row=6, column=0, columnspan=3, sticky='w', pady=(s(6), s(0)))

        # 识别
        rec = self._section('识别', 1)
        self._combo(rec, 0, '识别通道', 'stt_backend', BACKENDS)
        self._prov_widgets['gemini'] += self._combo(rec, 1, '输出风格', 'transcribe_mode', MODES)
        self._combo(rec, 2, '识别语言', 'language', {k: LANGUAGE_NAMES.get(k, k) for k in LANGUAGE_MAP})
        self._combo(rec, 3, '录音时的屏幕提示', 'caption_mode', CAPTIONS)
        self._check(rec, 4, '启用热词词表（hot.txt 里的词会作为云端识别的提示，并参与本地纠错）', 'hot')
        self._check(rec, 5, '按需开启麦克风（蓝牙耳机友好：空闲不占用麦，避免切换为低音质通话模式）', 'mic_on_demand')
        ttk.Button(rec, text='编辑 hot.txt', command=lambda: self._open('hot.txt')).grid(row=6, column=0, sticky='w', pady=(s(4), s(0)))

        # 快捷键
        sc = self._section('快捷键（按住说话，松开上屏）', 2)
        for i, (key_name, _, label) in enumerate(SHORTCUT_PRESETS):
            var = tk.BooleanVar()
            self._sc_vars[key_name] = var
            ttk.Checkbutton(sc, text=label, variable=var).grid(row=i, column=0, columnspan=3, sticky='w', pady=s(3))
        ttk.Label(sc, text='另加一个键盘键').grid(row=3, column=0, sticky='w', pady=s(4))
        self._sc_extra = ttk.Combobox(sc, values=list(EXTRA_KEYS), state='readonly', width=16)
        self._sc_extra.grid(row=3, column=1, sticky='w', padx=s(12))
        WrapLabel(sc, margin=s(40), foreground=muted(), text=(
            '至少保留一个。保存后立即生效（正在进行的录音会被取消）。'
            '组合键等更复杂的写法在 config_client.py 的 shortcuts 里改，重启生效。')).grid(
            row=4, column=0, columnspan=3, sticky='w', pady=(s(4), s(0)))

        # 输出
        out = self._section('输出与保存', 3)
        self._check(out, 0, '用「写入剪贴板 + 模拟 Ctrl+V」的方式上屏（推荐默认，整段瞬出且自动保护非文本剪贴板；取消则改用模拟打字）', 'paste')
        self._check(out, 1, '长期保存录音（识别历史始终保存，录音不会自动清理）', 'save_audio')
        self._check(out, 2, '启用 LLM 角色润色（需要先配置 LLM/ 里的角色文件和对应 Key）', 'llm_enabled')
        self._check(out, 3, '转成繁体中文输出', 'traditional_convert')
        self._combo(out, 4, '新录音保存格式', 'audio_archive_format', ARCHIVE_FORMATS)
        ttk.Button(out, text='查看全部历史与录音', command=lambda: self.ctx.goto('history')).grid(row=5, column=0, sticky='w', pady=s(4))

        # 额度
        quota = self._section('额度（用于「额度」页的进度条）', 4)
        self._prov_widgets['gemini'] += self._entry(
            quota, 0, '每分钟请求数上限', 'quota_rpm', '整段识别端点；Tier 1 实测为 10，请按 AI Studio 里你的层级填写')
        self._prov_widgets['gemini'] += self._entry(quota, 1, '每分钟输入 token 上限', 'quota_tpm', 'Tier 1 实测为 10000', width=12)
        self._prov_widgets['aliyun'] += self._entry(
            quota, 2, '免费额度（音频秒）', 'aliyun_free_seconds', '百炼控制台看到的免费额度（qwen-audio-4-asr-streaming 通常为 36000 秒）；填 0 不显示进度条', width=12)
        self._entry(quota, 3, '每月预算（美元）', 'monthly_budget_usd', '填 0 表示不设预算；超过 70% 变黄、100% 变红')

        # 系统
        sysbox = self._section('系统', 5)
        self._check(sysbox, 0, '开机自动启动（启动后最小化到托盘）', 'autostart')
        self._check(sysbox, 1, '启动时直接最小化到托盘', 'gui_start_minimized')
        self._check(sysbox, 2, '点窗口右上角 × 时最小化到托盘（关闭后可继续听写；不勾选则直接退出）', 'gui_close_to_tray')
        self._combo(sysbox, 3, '界面风格（保存后立即生效）', 'gui_theme', THEMES)

        bar = ttk.Frame(self.body)
        bar.grid(row=6, column=0, sticky='ew')
        ttk.Button(bar, text='保存并应用', style='Accent.TButton', command=self.apply).pack(side='left')
        ttk.Button(bar, text='还原未保存的修改', command=self.load_from_config).pack(side='left', padx=s(8))
        ttk.Button(bar, text='新手引导…', command=self.open_onboarding).pack(side='left')
        self._status = ttk.Label(bar, text='', foreground=muted())
        self._status.pack(side='left', padx=s(8))
        WrapLabel(self.body, margin=s(40), foreground=muted(), text=(
            '热词、LLM 角色等更细的选项在 hot.txt、LLM/ 目录和 config_client.py 里，用记事本修改后重启生效。'
        )).grid(row=7, column=0, sticky='w', pady=(s(8), s(0)))

    # ------------------------------------------------------------------
    # 载入 / 保存
    # ------------------------------------------------------------------

    def load_from_config(self) -> None:
        cur = store.current()
        for key, var in self._vars.items():
            if key == 'autostart':
                var.set(autostart.is_enabled())
            elif isinstance(var, tk.BooleanVar):
                var.set(bool(cur.get(key)))
            else:
                var.set(str(cur.get(key, '')))
        for key, (box, options) in self._combos.items():
            raw = str(cur.get(key, ''))
            box.set(options.get(raw, raw))
        self._load_shortcuts(cur.get('shortcuts') or [])
        self._provider_changed()
        self._status.configure(text='')

    def _load_shortcuts(self, shortcuts: list) -> None:
        preset_keys = {k for k, _, _ in SHORTCUT_PRESETS}
        extra_keys = {v for v in EXTRA_KEYS.values() if v}
        enabled = {e['key'] for e in shortcuts if e.get('enabled', True)}
        for key_name, var in self._sc_vars.items():
            var.set(key_name in enabled)
        extra = next((e['key'] for e in shortcuts if e.get('enabled', True) and e['key'] in extra_keys), None)
        self._sc_extra.set(next((name for name, k in EXTRA_KEYS.items() if k == extra), NO_EXTRA))
        self._sc_other = [dict(e) for e in shortcuts if e['key'] not in preset_keys | extra_keys]

    def _collect_shortcuts(self) -> list:
        """界面上的勾选 → shortcuts 列表；已有同名项沿用它的 suppress / hold_mode 等细节"""
        existing = {e['key']: e for e in store.current().get('shortcuts', [])}
        out = []
        for key_name, kind, _ in SHORTCUT_PRESETS:
            if self._sc_vars[key_name].get():
                out.append({**{'key': key_name, 'type': kind, 'suppress': True, 'hold_mode': True},
                            **existing.get(key_name, {}), 'enabled': True})
        extra = EXTRA_KEYS.get(self._sc_extra.get())
        if extra:
            out.append({**{'key': extra, 'type': 'keyboard', 'suppress': True, 'hold_mode': True},
                        **existing.get(extra, {}), 'enabled': True})
        return out + [dict(e) for e in self._sc_other]

    def _collect(self) -> Dict[str, object]:
        out: Dict[str, object] = {}
        for key, (box, options) in self._combos.items():
            out[key] = _reverse(options).get(box.get(), box.get())
        for key, var in self._vars.items():
            if key == 'autostart':
                continue
            out[key] = bool(var.get()) if isinstance(var, tk.BooleanVar) else var.get().strip()
        return out

    def apply(self) -> None:
        values = self._collect()
        for key in ('quota_rpm', 'quota_tpm'):
            try:
                values[key] = int(values[key])
            except (TypeError, ValueError):
                return self._fail(f'「{FIELD_NAMES[key]}」需要填整数')
        if not str(values.get('aliyun_model') or '').strip():
            return self._fail('请填写阿里云的模型 ID，例如 fun-asr-realtime')
        for key in ('monthly_budget_usd', 'aliyun_free_seconds'):
            try:
                values[key] = float(values[key] or 0)
            except ValueError:
                return self._fail(f'「{FIELD_NAMES[key]}」需要填数字')
        values['shortcuts'] = self._collect_shortcuts()
        if not any(e.get('enabled', True) for e in values['shortcuts']):
            return self._fail('至少要保留一个快捷键，否则就没法说话了')

        before_backend = tuple(getattr(Config, k, None) for k in BACKEND_KEYS)
        before_theme = Config.gui_theme
        before_shortcuts = [dict(e) for e in Config.shortcuts]
        before_mic_on_demand = bool(getattr(Config, 'mic_on_demand', False))
        try:
            applied = store.save(self.ctx.settings_path, values)
        except OSError as e:
            return self._fail(f'保存失败：{e}')
        rejected = [k for k in values if k not in applied and k != 'autostart']
        if rejected:
            return self._fail('这些项的值不合法，未保存：' + '、'.join(rejected))

        autostart_error = None
        try:
            autostart.set_enabled(bool(self._vars['autostart'].get()))
        except OSError as e:
            logger.warning(f"设置开机自启失败: {e}")
            autostart_error = e

        # 即使开机自启失败，也继续使已落盘的识别通道/主题/快捷键生效，避免配置与运行时脱节
        if tuple(getattr(Config, k, None) for k in BACKEND_KEYS) != before_backend:
            self.ctx.controller.reload_stt()
        if Config.gui_theme != before_theme:
            self.ctx.apply_theme(Config.gui_theme)
        self._provider_changed()
        if list(Config.shortcuts) != before_shortcuts:
            self.ctx.controller.reload_shortcuts()
        if bool(getattr(Config, 'mic_on_demand', False)) != before_mic_on_demand:
            reopen = getattr(self.ctx.controller, 'reopen_audio', None)
            if callable(reopen):
                reopen()

        if autostart_error is not None:
            return self._fail(f'其余设置已保存生效，但设置开机自启失败：{autostart_error}')

        self._status.configure(text='已保存并生效', foreground=self.ctx.palette.ok)
        self.after(3000, lambda: self._status.configure(text='', foreground=muted()))

    def _fail(self, message: str) -> None:
        self._status.configure(text=message, foreground=self.ctx.palette.bad)

    @staticmethod
    def _open(name: str) -> None:
        path = os.path.abspath(name)
        if os.path.exists(path):
            os.startfile(path)

    # ------------------------------------------------------------------
    # Key
    # ------------------------------------------------------------------

    def _selected_provider(self) -> str:
        """界面上当前选中的服务商（可能还没点「保存并应用」）"""
        box, options = self._combos['stt_provider']
        return _reverse(options).get(box.get(), active_provider())

    def _provider_changed(self) -> None:
        """服务商下拉框变了（或刚载入 / 保存完）：显示对应的选项，刷新 Key 状态"""
        chosen = self._selected_provider()
        for prov, widgets in self._prov_widgets.items():
            for w in widgets:
                if prov == chosen:
                    w.grid()
                else:
                    w.grid_remove()
        self._get_key.configure(text='去 AI Studio 获取 Key' if chosen == 'gemini' else '去百炼控制台获取 Key')
        name = key_env_name(chosen)
        self._key_note.configure(text=(
            f'Key 保存在程序目录的 .env 文件里（变量 {name}，只在本机），不会写进日志或设置文件，也不会显示出来。'
            f'.env 里的 Key 优先于系统环境变量。'
            + ('阿里云的 Key 也可以放在系统环境变量 ALIYUN-APIKEY 或 DASHSCOPE_API_KEY 里。' if chosen == 'aliyun' else '')))
        self._refresh_key_state()

    def _selected_region(self) -> str:
        return _reverse(self._combos['aliyun_region'][1]).get(self._combos['aliyun_region'][0].get(), 'sg')

    def _open_key_page(self) -> None:
        webbrowser.open(links.key_page_url(self._selected_provider(), self._selected_region()))

    def _refresh_key_state(self) -> None:
        chosen = self._selected_provider()
        label = provider_label(chosen)
        if store.has_api_key(chosen):
            self._key_state.configure(text=f'✓ 已配置{label} API Key', foreground=self.ctx.palette.ok)
            self._key_link.pack_forget()
        else:
            # 没配 Key 时直接给一条可点击的链接，点一下就到官方「创建 Key」页面，不用自己找地址
            self._key_state.configure(text=f'✗ 还没有配置{label} API Key：', foreground=self.ctx.palette.bad)
            self._key_link.configure(text=f'点这里打开{label}创建 Key ↗',
                                     url=links.key_page_url(chosen, self._selected_region()))
            self._key_link.pack(side='left', padx=(s(6), 0))

    def open_onboarding(self) -> None:
        """新手引导（首次启动没有 Key 时也会自动打开）"""
        OnboardingDialog(self.winfo_toplevel(), self.ctx, on_done=self._after_onboarding)

    def _after_onboarding(self, done: bool) -> None:
        # 向导里可能改了识别服务、写了 Key：重新载入界面上的值，别让页面显示旧的
        self.load_from_config()
        self._provider_changed()
        if done:
            self._status.configure(text='引导完成', foreground=self.ctx.palette.ok)

    def change_key(self) -> None:
        chosen = self._selected_provider()
        dlg = _KeyDialog(self.winfo_toplevel(), provider_label(chosen))
        key = dlg.result
        if not key:
            return
        try:
            store.set_api_key(self.ctx.env_path, key, chosen)
        except (ValueError, OSError) as e:
            messagebox.showerror('保存 Key 失败', str(e), parent=self.winfo_toplevel())
            return
        self._refresh_key_state()
        if chosen != active_provider():
            self._test_result.configure(text='Key 已保存。点「保存并应用」切换到这个识别服务后即可使用', foreground='')
            return
        self.ctx.controller.reload_stt()
        self._test_result.configure(text='Key 已保存，正在重新连接云端…', foreground='')
        self.after(2500, self.test_connection)

    def test_connection(self) -> None:
        chosen = self._selected_provider()
        if not store.has_api_key(chosen):
            self._test_result.configure(text='先设置 API Key', foreground=self.ctx.palette.bad)
            return
        if chosen != active_provider():
            self._test_result.configure(text='先点「保存并应用」切换识别服务，再测试连接', foreground=self.ctx.palette.warn)
            return
        self._test_result.configure(text='正在测试…', foreground='')

        def done(ok: bool, message: str) -> None:
            self.ctx.bridge.post(self._show_test, ok, message)

        self.ctx.controller.test_connection(done)

    def _show_test(self, ok: bool, message: str) -> None:
        p = self.ctx.palette
        if ok:
            self._test_result.configure(text='✓ 连接正常，Key 有效', foreground=p.ok)
        else:
            self._test_result.configure(text=f'✗ {message}', foreground=p.bad)


class _KeyDialog(simpledialog.Dialog):
    """输入 API Key（密文显示）"""

    def __init__(self, parent, label: str = 'Gemini'):
        self.result = None
        self._label = label
        super().__init__(parent, title=f'设置 {label} API Key')

    def buttonbox(self):
        """自带的按钮是原生 tk.Button（英文 OK / Cancel，也不吃主题）；换成 ttk 的，跟着风格走"""
        box = ttk.Frame(self)
        ttk.Button(box, text='确定', width=10, style='Accent.TButton', command=self.ok).pack(side='left', padx=s(5), pady=s(8))
        ttk.Button(box, text='取消', width=10, command=self.cancel).pack(side='left', padx=s(5), pady=s(8))
        self.bind('<Return>', self.ok)
        self.bind('<Escape>', self.cancel)
        box.pack()

    def body(self, master):
        pal = current()     # tk.Toplevel / tk.Frame 不吃 ttk 样式，要自己刷底色，不然外面一圈是系统色
        self.configure(background=pal.bg)
        master.configure(background=pal.bg)
        set_dark_titlebar(self, pal.dark)
        ttk.Label(master, text=f'粘贴你的 {self._label} API Key：').grid(row=0, column=0, sticky='w')
        self._var = tk.StringVar()
        self._entry = ttk.Entry(master, textvariable=self._var, show='•', width=52)
        self._entry.grid(row=1, column=0, pady=s(8))
        self._show = tk.BooleanVar(value=False)
        ttk.Checkbutton(master, text='显示输入内容', variable=self._show,
                        command=lambda: self._entry.configure(show='' if self._show.get() else '•')).grid(row=2, column=0, sticky='w')
        return self._entry

    def apply(self):
        self.result = self._var.get().strip()
