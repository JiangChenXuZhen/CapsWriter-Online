# coding: utf-8
"""额度页：限额占用（Gemini：每分钟请求 / token；阿里云：免费额度剩余）、用量统计、近 14 天音频时长、预算"""

from __future__ import annotations

import time
import webbrowser
from tkinter import ttk
from . import dialogs as messagebox

from config_client import ClientConfig as Config

from ..stt.env import provider
from ..usage import aliyun_price_per_second, describe_limit, month_progress, project_month, tracker
from .context import Ctx
from .theme import muted, s
from .widgets import (BarChart, Gauge, ScrollPage, WrapLabel, config_if_changed, fmt_count, fmt_minutes, fmt_money)

AI_STUDIO_URL = 'https://aistudio.google.com/usage'
ALIYUN_CONSOLE_URLS = {'sg': 'https://modelstudio.console.alibabacloud.com/', 'cn': 'https://bailian.console.aliyun.com/'}


class UsagePage(ScrollPage):
    def __init__(self, master, ctx: Ctx):
        super().__init__(master, ctx.palette, s(16))
        self.ctx = ctx
        self._build()

    def _build(self) -> None:
        p = self.ctx.palette
        self.body.columnconfigure(0, weight=1)

        # 1. 每分钟限额
        box = ttk.LabelFrame(self.body, text='  速率限制（整段识别端点，近 60 秒）  ', padding=(s(16), s(10)))
        self._rate_box = box
        box.grid(row=0, column=0, sticky='ew')
        box.columnconfigure(1, weight=1)
        self._rpm_label = ttk.Label(box, text='请求数')
        self._rpm_label.grid(row=0, column=0, sticky='w', pady=s(4))
        self._rpm_gauge = Gauge(box, p)
        self._rpm_gauge.grid(row=0, column=1, sticky='ew', padx=s(14))
        self._rpm_value = ttk.Label(box, text='', width=18, anchor='e')
        self._rpm_value.grid(row=0, column=2, sticky='e')

        ttk.Label(box, text='输入 token').grid(row=1, column=0, sticky='w', pady=s(4))
        self._tpm_gauge = Gauge(box, p)
        self._tpm_gauge.grid(row=1, column=1, sticky='ew', padx=s(14))
        self._tpm_value = ttk.Label(box, text='', width=18, anchor='e')
        self._tpm_value.grid(row=1, column=2, sticky='e')

        self._state = WrapLabel(box, margin=s(40), text='')
        self._state.grid(row=2, column=0, columnspan=3, sticky='w', pady=(s(6), s(0)))
        self._live_note = ttk.Label(box, text='', foreground=muted())
        self._live_note.grid(row=3, column=0, columnspan=3, sticky='w', pady=(s(2), s(0)))
        self._limit_note = WrapLabel(box, margin=s(40), text='', foreground=muted())
        self._limit_note.grid(row=4, column=0, columnspan=3, sticky='w', pady=(s(2), s(0)))

        # 1b. 阿里云：免费额度与限流
        self._ali = ttk.LabelFrame(self.body, text='  免费额度与限流（阿里云百炼）  ', padding=(s(16), s(10)))
        self._ali.grid(row=0, column=0, sticky='ew')
        self._ali.columnconfigure(1, weight=1)
        self._free_label = ttk.Label(self._ali, text='免费额度')
        self._free_label.grid(row=0, column=0, sticky='w', pady=s(4))
        self._free_gauge = Gauge(self._ali, p)
        self._free_gauge.grid(row=0, column=1, sticky='ew', padx=s(14))
        self._free_value = ttk.Label(self._ali, text='', width=24, anchor='e')
        self._free_value.grid(row=0, column=2, sticky='e')
        self._ali_state = WrapLabel(self._ali, margin=s(40), text='')
        self._ali_state.grid(row=1, column=0, columnspan=3, sticky='w', pady=(s(6), s(0)))
        self._ali_note = WrapLabel(self._ali, margin=s(40), foreground=muted(), text=(
            '阿里云实时识别按「音频秒数」计费，没有 Gemini 那样的每分钟请求数 / token 限额；'
            '同时能开多少路连接取决于你账号的并发配额。'))
        self._ali_note.grid(row=2, column=0, columnspan=3, sticky='w', pady=(s(2), s(0)))

        # 2. 用量统计
        stats = ttk.LabelFrame(self.body, text='  用量统计（本程序发出的请求）  ', padding=(s(12), s(8)))
        stats.grid(row=1, column=0, sticky='ew', pady=(s(12), s(0)))
        stats.columnconfigure(0, weight=1)
        cols = ('period', 'count', 'audio', 'tokens', 'fail', 'cost')
        self._tree = ttk.Treeview(stats, columns=cols, show='headings', height=3, selectmode='none')
        for col, head, width, anchor in (('period', '', 70, 'w'), ('count', '识别次数', 90, 'e'),
                                         ('audio', '音频时长', 100, 'e'), ('tokens', '输入 token', 110, 'e'),
                                         ('fail', '失败 / 限流', 100, 'e'), ('cost', '估算费用', 100, 'e')):
            self._tree.heading(col, text=head, anchor=anchor)
            self._tree.column(col, width=s(width), anchor=anchor, stretch=True)
        self._tree.grid(row=0, column=0, sticky='ew')
        self._rows = [self._tree.insert('', 'end', values=(name, '', '', '', '', '')) for name in ('今日', '本月', '累计')]
        self._projection = ttk.Label(stats, text='', foreground=muted())
        self._projection.grid(row=1, column=0, sticky='w', pady=(s(4), 0))

        self._budget_row = ttk.Frame(stats)
        self._budget_row.grid(row=2, column=0, sticky='ew', pady=(s(10), s(0)))
        self._budget_row.columnconfigure(1, weight=1)
        self._budget_label = ttk.Label(self._budget_row, text='本月预算')
        self._budget_label.grid(row=0, column=0, sticky='w')
        self._budget_gauge = Gauge(self._budget_row, p)
        self._budget_gauge.grid(row=0, column=1, sticky='ew', padx=s(14))
        self._budget_value = ttk.Label(self._budget_row, text='', width=22, anchor='e')
        self._budget_value.grid(row=0, column=2, sticky='e')

        # 3. 近 14 天
        chart = ttk.LabelFrame(self.body, text='  近 14 天音频时长（分钟）  ', padding=(s(12), s(8)))
        chart.grid(row=2, column=0, sticky='ew', pady=(s(12), s(0)))
        chart.columnconfigure(0, weight=1)
        self._chart = BarChart(chart, p, height=140)
        self._chart.grid(row=0, column=0, sticky='ew')
        legend = ttk.Frame(chart)
        legend.grid(row=1, column=0, sticky='e')
        for color, text in ((p.accent, '整段识别'), (p.accent2, 'Live 流式')):
            dot = ttk.Label(legend, text='■', foreground=color)
            dot.pack(side='left')
            ttk.Label(legend, text=f' {text}   ').pack(side='left')

        # 4. 说明与操作
        self._note = WrapLabel(self.body, margin=s(40), text='', foreground=muted())
        self._note.grid(row=3, column=0, sticky='w', pady=(s(12), s(6)))
        bar = ttk.Frame(self.body)
        bar.grid(row=4, column=0, sticky='ew')
        self._official = ttk.Button(bar, text='', style='Accent.TButton', command=self._open_official)
        self._official.pack(side='left')
        ttk.Button(bar, text='修改限额 / 预算', command=lambda: self.ctx.goto('settings')).pack(side='left', padx=s(8))
        ttk.Button(bar, text='清空统计', command=self._clear).pack(side='right')

    def _clear(self) -> None:
        who = '阿里云' if provider() == 'aliyun' else 'Google'
        if messagebox.askyesno('清空统计', f'归档旧记录并重新统计当前识别服务的用量？\n旧记录压缩保留，不影响 {who} 的真实用量与账单。',
                               parent=self.winfo_toplevel()):
            try:
                tracker.clear()
            except OSError as e:
                messagebox.showerror('归档失败，统计记录保留', str(e), parent=self.winfo_toplevel())
                return
            self.refresh()

    # ------------------------------------------------------------------

    def _open_official(self) -> None:
        if provider() == 'aliyun':
            webbrowser.open(ALIYUN_CONSOLE_URLS['cn' if str(Config.aliyun_region).lower() == 'cn' else 'sg'])
        else:
            webbrowser.open(AI_STUDIO_URL)

    def _refresh_provider_view(self, aliyun: bool) -> None:
        """两个服务商的额度框、表头、说明、按钮各不相同，切换服务商或阿里云单价后更新"""
        price_key = aliyun_price_per_second() if aliyun else None
        if (aliyun, price_key) == getattr(self, '_aliyun_view', None):
            return
        self._aliyun_view = (aliyun, price_key)
        if aliyun:
            self._rate_box.grid_remove()
            self._ali.grid()
            self._tree.configure(displaycolumns=('period', 'count', 'audio', 'fail', 'cost'))
            self._note.configure(text=(
                '阿里云没有提供「按 Key 查询剩余额度」的接口，以上是本程序自己的记账；费用按当前模型或「设置」里的单价估算'
                f'（约 ${price_key * 60:.4f} / 音频分钟，以阿里云账单为准）。'
                '免费额度请先在百炼控制台查看，再填进「设置 → 额度」，这里就能显示剩余多少。'))
            self._official.configure(text='在百炼控制台查看官方用量与账单')
        else:
            self._ali.grid_remove()
            self._rate_box.grid()
            self._tree.configure(displaycolumns=('period', 'count', 'audio', 'tokens', 'fail', 'cost'))
            self._note.configure(text=(
                'Google 没有提供「按 Key 查询剩余额度」的接口，以上是本程序自己的记账；费用按官方公开单价估算。'
                '限额按「项目」计算，同一项目下别的程序也在占用。官方的用量、限额与账单请在 AI Studio 查看。'))
            self._official.configure(text='在 AI Studio 查看官方用量与限额')

    def _refresh_aliyun(self) -> None:
        """免费额度进度条 + 限流提示"""
        free = float(Config.aliyun_free_seconds or 0)
        used = tracker.totals().audio_seconds
        if free > 0:
            self._free_gauge.set(used, free)
            config_if_changed(self._free_value, text=f'已用 {fmt_minutes(used)} / {fmt_minutes(free)}')
            config_if_changed(self._free_label, text='免费额度')
        else:
            self._free_gauge.set(0, 0)
            config_if_changed(self._free_value, text=f'累计已用 {fmt_minutes(used)}')
            config_if_changed(self._free_label, text='累计音频')
        w = tracker.window()
        last = tracker.last_rate_limit
        if w.cooldown() > 0:
            config_if_changed(self._ali_state, foreground=self.ctx.palette.warn, text=(
                f'⚠ 阿里云刚返回限流，约 {w.cooldown():.0f} 秒后恢复；文件转录会自动等待重试，这几秒内整段识别的听写可能失败（录音会保留）'))
        elif last and time.time() - last[0] < 3600:
            config_if_changed(self._ali_state, foreground='',
                              text=f'✓ 当前未被限流。最近一次限流在 {time.strftime("%H:%M:%S", time.localtime(last[0]))}')
        else:
            config_if_changed(self._ali_state, text='✓ 当前未被限流', foreground='')

    def refresh(self) -> None:
        aliyun = provider() == 'aliyun'
        self._refresh_provider_view(aliyun)
        if aliyun:
            self._refresh_aliyun()
            self._refresh_common()
            return
        w = tracker.window()
        rpm, tpm = int(Config.quota_rpm), int(Config.quota_tpm)
        self._rpm_gauge.set(w.requests, rpm)
        config_if_changed(self._rpm_value, text=f'{w.requests} / {fmt_count(rpm)} 次')
        self._tpm_gauge.set(w.input_tokens, tpm)
        config_if_changed(self._tpm_value, text=f'{fmt_count(w.input_tokens)} / {fmt_count(tpm)}')

        cooldown = w.cooldown()
        last = tracker.last_rate_limit
        if cooldown > 0:
            config_if_changed(self._state, text=f'⚠ 云端刚返回 429（请求过于频繁），要求退避，约 {cooldown:.0f} 秒后恢复；'
                                                f'文件转录会自动等待重试，这几秒内整段识别的听写可能失败（录音会保留）',
                              foreground=self.ctx.palette.warn)
        elif last and time.time() - last[0] < 3600:
            config_if_changed(self._state, foreground='',
                              text=f'✓ 当前未被限流。最近一次 429 在 {time.strftime("%H:%M:%S", time.localtime(last[0]))}')
        else:
            config_if_changed(self._state, text='✓ 当前未被限流', foreground='')
        info = tracker.limit_info
        config_if_changed(self._limit_note, text=(
            f'云端在 429 里报告的限额：{describe_limit(info)}；本页进度条按「设置」里填的限额计算' if info else ''))
        config_if_changed(self._live_note,
                          text=f'近 60 秒 Live 会话 {w.live_sessions} 个（Live 不占用上面的整段识别额度，限额以 AI Studio 为准）')

        self._refresh_common()

    def _refresh_common(self) -> None:
        """用量表、预算、近 14 天柱状图（两个服务商共用）"""
        month = tracker.this_month()
        elapsed, total_days = month_progress()
        self._projection.configure(
            text=f'按日均外推，本月预估 {fmt_money(project_month(month.cost_usd))}'
                 f'（已花 {fmt_money(month.cost_usd)}，{elapsed}/{total_days} 天；不是账单）')
        for iid, t in zip(self._rows, (tracker.today(), month, tracker.totals())):
            values = (self._tree.set(iid, 'period'), fmt_count(t.ok), fmt_minutes(t.audio_seconds),
                      fmt_count(t.input_tokens) if t.input_tokens else '—',
                      f'{t.failed} / {t.rate_limited}', fmt_money(t.cost_usd))
            if tuple(self._tree.item(iid, 'values')) != values:
                self._tree.item(iid, values=values)

        budget = float(Config.monthly_budget_usd or 0)
        spent = tracker.this_month().cost_usd
        if budget > 0:
            self._budget_gauge.set(spent, budget)
            config_if_changed(self._budget_value, text=f'{fmt_money(spent)} / {fmt_money(budget)}（{spent / budget:.0%}）')
        else:
            self._budget_gauge.set(0, 0)
            config_if_changed(self._budget_value, text='未设置预算')

        rows = tracker.daily_minutes(14)
        self._chart.set([(f'{d.month}/{d.day}', s, l) for d, s, l in rows])
