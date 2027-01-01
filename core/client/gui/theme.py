# coding: utf-8
"""
界面主题

风格（config_client.gui_theme）：
  auto          跟随系统（默认）：WinUI 3（Windows 11 Fluent Design 2），Windows 的「应用模式」是深色就用 winui3-dark，否则用 winui3-light。
  winui3-light  WinUI 3（Fluent 2）浅色：Windows 11 浅灰底色 + 纯白控件 + 强调蓝 #005FB8、小圆角微立体按钮、底部指示条标签页、
  winui3-dark   极细胶囊滚动条与一体标题栏。基于 clam + 预合成不透明 9 宫格，切页极快，无虚拟机卡顿。
  m3-auto       Material 3 Expressive 跟随系统深浅色（深色→m3-dark，浅色→m3-light）。
  m3-light      Material 3 Expressive 浅色：M3 基线色板（和图标同一个主色），胶囊按钮（按下时圆角收紧）、胶囊标签页指示器、
  m3-dark       大圆角输入框 / 列表 / 卡片。基于 clam，按 DPI 现画，切页和 dark 一样快。
  native        Windows 原生控件（ttk 的 vista 主题）。绘制由系统完成，切换页面几十毫秒、随 DPI 自动清晰；只有浅色。
  dark          经典暗色。用 ttk 的 clam 主题（纯矢量绘制、不用位图）+ 自己配的深色样式，和 native 一样快；标题栏也跟着变暗。
  modern        Sun Valley（sv_ttk，Win11 风格，跟随系统深浅色）。好看，但它用位图元素绘制，在没有 GPU 加速的
                环境（虚拟机、远程桌面）里切一页要 0.3~0.7 秒，所以不是默认。

自绘的仪表条 / 柱状图用这里的调色板。
"""

from __future__ import annotations

import colorsys
import ctypes
import tkinter as tk
import tkinter.font as tkfont
from dataclasses import dataclass, replace
from tkinter import ttk

from .. import logger

SCALE = 1.0                         # apply() 里按屏幕 DPI 设置
_backdrop: 'str | None' = None      # 建 M3 图元素期间 = 页面底色；_shape 据此把圆角图合成成不透明的
STRETCH_PAD = 256                   # M3 可拉伸图（卡片 / 列表 / 输入框 / 按钮 / 标签页 / 滚动条）中间纯色块额外加大的像素，减少 ttk 平铺次数（实测 200% 缩放下 64→256 设置页首次绘制 1.0→0.47 秒，再大收益很小）
FONT_FAMILY = 'Microsoft YaHei UI'      # 中文字形统一用雅黑，避免 Segoe UI 回退时字重不一

THEME_NATIVE, THEME_MODERN, THEME_DARK, THEME_AUTO = 'native', 'modern', 'dark', 'auto'
THEME_WINUI3_LIGHT, THEME_WINUI3_DARK = 'winui3-light', 'winui3-dark'
THEME_M3_AUTO, THEME_M3_LIGHT, THEME_M3_DARK = 'm3-auto', 'm3-light', 'm3-dark'
_keep: list = []                    # 需要常驻的 Font 对象
_current: 'Palette | None' = None   # 最近一次 apply() 返回的调色板（给 muted() / 对话框用）
_built_accent: dict[str, 'str | None'] = {}  # 记录每个自定义 ttk 主题构建时的系统强调色


@dataclass(frozen=True)
class Palette:
    dark: bool
    bg: str          # 页面背景（与 ttk 一致，运行时取实际值）
    text: str
    muted: str
    track: str       # 仪表条底色 / 网格线
    accent: str      # 同步识别
    accent2: str     # Live 流式
    ok: str
    warn: str
    bad: str
    select: str = '#0078d7'      # 选中行 / 下拉列表选中项的底
    on_select: str = '#ffffff'
    field: str = '#ffffff'       # 输入框、列表的底（放在 on_select 后面：两者同色时 recolor 按 field 换）
    kind: str = 'classic'        # 'classic'（native / dark / modern）/'m3'/'winui3'


LIGHT = Palette(False, '#fafafa', '#1b1b1b', '#6b7280', '#e5e7eb', '#2563eb', '#10b981', '#16a34a', '#d97706', '#dc2626')
DARK = Palette(True, '#1c1c1c', '#f3f4f6', '#9ca3af', '#3a3a3a', '#60a5fa', '#34d399', '#4ade80', '#fbbf24', '#f87171',
               select='#2f5d9e', field='#262626')

# WinUI 3（Windows 11 Fluent Design 2）色板：遵循 Win11 浅/深层次与强调蓝，确保 WCAG 对比度
WINUI3_LIGHT = Palette(
    False, '#f3f3f3', '#1a1a1a', '#5f5f5f', '#e0e0e0', '#005fb8', '#008272', '#0f7b0f', '#9d5d00', '#c42b1c',
    select='#e5f1fb', on_select='#1a1a1a', field='#ffffff', kind='winui3',
)
WINUI3_DARK = Palette(
    True, '#202020', '#f3f3f3', '#c5c5c5', '#3a3a3a', '#60cdff', '#34d399', '#6ccb5f', '#f6c445', '#ff99a4',
    select='#293b4d', on_select='#ffffff', field='#2d2d2d', kind='winui3',
)
WINUI3_UI = {
    False: {
        'surface': '#fbfbfb', 'surface_hover': '#f6f6f6', 'surface_pressed': '#efefef',
        'border': '#e5e5e5', 'border_strong': '#d1d1d1', 'border_bottom': '#bdbdbd',
        'outline': '#767676',
        'accent': '#005fb8', 'accent_hover': '#196ebf', 'accent_pressed': '#004f9a', 'on_primary': '#ffffff',
        'tab_selected': '#ffffff', 'tab_hover': '#eaeaea',
        'disabled_text': '#8a8a8a', 'disabled_fill': '#ececec',
    },
    True: {
        'surface': '#2d2d2d', 'surface_hover': '#353535', 'surface_pressed': '#272727',
        'border': '#3a3a3a', 'border_strong': '#454545', 'border_bottom': '#545454',
        'outline': '#8d8d8d',
        'accent': '#60cdff', 'accent_hover': '#4cc2f7', 'accent_pressed': '#3bb3ea', 'on_primary': '#000000',
        'tab_selected': '#2d2d2d', 'tab_hover': '#292929',
        'disabled_text': '#7a7a7a', 'disabled_fill': '#262626',
    },
}

# Material 3 基线色板（主色 #6750A4，和图标一致）。Live 用青色而不是三级色：三级色和主色明暗太接近，堆叠柱分不清
M3_LIGHT = Palette(False, '#fef7ff', '#1d1b20', '#49454f', '#e8def8', '#6750a4', '#00696f', '#386a20', '#8a5100', '#b3261e',
                   select='#ddd0f5', on_select='#1d192b', field='#f3edf7', kind='m3')
M3_DARK = Palette(True, '#141218', '#e6e0e9', '#cac4d0', '#4a4458', '#d0bcff', '#4fd8eb', '#9cd67d', '#ffb867', '#ffb4ab',
                  select='#4f378b', on_select='#eaddff', field='#211f26', kind='m3')
# M3 里调色板以外的角色色：outline 是输入框边（对底 ≥ 3:1），outline_variant 是卡片 / 列表的装饰边；
# tonal 是普通按钮和标签页指示器（secondary container）
M3_UI = {
    False: {'outline': '#79747e', 'outline_variant': '#cac4d0', 'primary': '#6750a4', 'on_primary': '#ffffff',
            'tonal': '#e8def8', 'on_tonal': '#1d192b'},
    True: {'outline': '#938f99', 'outline_variant': '#49454f', 'primary': '#d0bcff', 'on_primary': '#381e72',
           'tonal': '#4a4458', 'on_tonal': '#e8def8'},
}

# 暗色风格里各类控件的底色（除了 DARK 调色板里的文字 / 状态色）；测试按它们核对文字对比度
DARK_UI = {
    'field': '#262626',         # 输入框、列表、表格的底
    'surface': '#333333',       # 按钮
    'surface_hi': '#404040',    # 按钮悬停
    'surface_lo': '#2a2a2a',    # 按钮按下 / 禁用、没选中的标签页
    'border': '#454545',
    'select': '#2f5d9e',        # 选中行 / 选中文字的底
    'on_select': '#ffffff',
    'accent_btn': '#1d4ed8',    # 强调按钮（Accent.TButton）
    'accent_hover': '#2563eb',
    'accent_down': '#1e40af',
    'on_accent': '#ffffff',
    'disabled': '#6b7280',
    'check_border': '#8b919c',  # 复选框：没选中时的边（对深底要有 3:1 以上）
    'check_on': '#60a5fa',      # 选中时的底
    'check_mark': '#0b1220',    # 选中时的对勾（深色字压浅蓝底）
}


def enable_dpi_awareness() -> None:
    """高分屏上不让系统把窗口位图放大（否则发虚）；必须在创建 Tk 之前调用"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def system_prefers_dark() -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize') as k:
            return winreg.QueryValueEx(k, 'AppsUseLightTheme')[0] == 0
    except Exception:
        return False


def system_accent_color() -> 'str | None':
    """读取 Windows DWM 系统强调色（#rrggbb）；非 Windows 或不可用返回 None"""
    from .win32_utils import get_windows_accent_color
    return get_windows_accent_color()


def _valid_hex(color: 'str | None') -> bool:
    if not isinstance(color, str) or len(color) != 7 or not color.startswith('#'):
        return False
    try:
        int(color[1:], 16)
        return True
    except ValueError:
        return False


def luminance(color: str) -> float:
    """计算 #rrggbb 的 WCAG 2.1 相对亮度（0.0~1.0）"""
    r, g, b = (int(color[i:i + 2], 16) / 255.0 for i in (1, 3, 5))
    lin = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4  # noqa: E731
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def contrast_ratio(a: str, b: str) -> float:
    """计算两个 #rrggbb 颜色的 WCAG 对比度（1.0~21.0）"""
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _hls_to_hex(h: float, l: float, sat: float) -> str:
    r, g, b = colorsys.hls_to_rgb(h % 1.0, max(0.0, min(1.0, l)), max(0.0, min(1.0, sat)))
    return '#%02x%02x%02x' % (int(round(r * 255)), int(round(g * 255)), int(round(b * 255)))


def _clamp_accent(accent_hex: str, bg: str, dark: bool) -> tuple[str, str, str, str]:
    """
    从原始系统强调色派生满足 WCAG AA 对比度（文字 >= 4.5、图形 >= 3.0）的
    (accent, accent_hover, accent_pressed, on_primary)。
    """
    r, g, b = (int(accent_hex[i:i + 2], 16) / 255.0 for i in (1, 3, 5))
    h, l, sat = colorsys.rgb_to_hls(r, g, b)
    # 极端无彩灰（如纯黑/纯白）保持适度饱和或低饱和，避免色相跳变
    if sat < 0.08:
        sat = 0.0

    if not dark:
        on_primary = '#ffffff'
        # 浅色模式：强调色压在浅底(bg)上需 >= 4.5，且白字压在强调色(含 hover/pressed)上均需 >= 4.5
        lo_l, hi_l = 0.14, min(0.46, max(0.24, l))
        cand = _hls_to_hex(h, hi_l, sat)
        if contrast_ratio(cand, bg) < 4.7 or contrast_ratio(on_primary, cand) < 4.9:
            a, b_hi = lo_l, hi_l
            for _ in range(18):
                mid = (a + b_hi) / 2.0
                c = _hls_to_hex(h, mid, sat)
                if contrast_ratio(c, bg) >= 4.7 and contrast_ratio(on_primary, c) >= 4.9:
                    a = mid
                else:
                    b_hi = mid
            cand = _hls_to_hex(h, a, sat)
        hover = _blend(cand, '#ffffff', 0.06)
        if contrast_ratio(on_primary, hover) < 4.5 or contrast_ratio(hover, bg) < 4.5:
            hover = _blend(cand, '#000000', 0.08)
        pressed = _blend(cand, '#000000', 0.14)
        return cand, hover, pressed, on_primary

    # 深色模式：强调色提亮至压在深底(bg)上 >= 5.5，且黑字压在强调色(含 hover/pressed)上均 >= 4.5
    on_primary = '#000000'
    lo_l, hi_l = max(0.58, min(0.76, l)), 0.86
    cand = _hls_to_hex(h, lo_l, min(0.95, sat))
    if contrast_ratio(cand, bg) < 5.5 or contrast_ratio(on_primary, cand) < 5.5:
        a, b_hi = lo_l, hi_l
        for _ in range(18):
            mid = (a + b_hi) / 2.0
            c = _hls_to_hex(h, mid, min(0.95, sat))
            if contrast_ratio(c, bg) >= 5.5 and contrast_ratio(on_primary, c) >= 5.5:
                b_hi = mid
            else:
                a = mid
        cand = _hls_to_hex(h, b_hi, min(0.95, sat))
    hover = _blend(cand, '#000000', 0.08)
    if contrast_ratio(on_primary, hover) < 4.5:
        hover = _blend(cand, '#ffffff', 0.08)
    pressed = _blend(cand, '#000000', 0.16)
    if contrast_ratio(on_primary, pressed) < 4.5:
        pressed = hover
    return cand, hover, pressed, on_primary


def _derive_select(bg: str, accent: str, on_select: str, field: str, dark: bool) -> str:
    """派生选中行底色：柔和融入强调色，确保 on_select 对比度 >= 4.5 且绝不与 field 撞色"""
    t = 0.24 if dark else 0.14
    for _ in range(10):
        sel = _blend(bg, accent, t)
        if contrast_ratio(on_select, sel) >= 4.5 and sel.lower() != field.lower():
            return sel
        t *= 0.72
    return _blend(bg, accent, 0.08)


def derive_winui3_colors(dark: bool, accent_hex: 'str | None' = None) -> tuple[Palette, dict]:
    """根据 Windows 强调色派生 WinUI 3 色板与角色色，严格钳制 WCAG 对比度，失败时回退默认"""
    base_pal = WINUI3_DARK if dark else WINUI3_LIGHT
    base_ui = dict(WINUI3_UI[dark])
    if not _valid_hex(accent_hex):
        return base_pal, base_ui
    try:
        acc, hover, pressed, on_primary = _clamp_accent(accent_hex, base_pal.bg, dark)
        sel = _derive_select(base_pal.bg, acc, base_pal.on_select, base_pal.field, dark)
        checks = (
            contrast_ratio(acc, base_pal.bg) >= 4.5,
            contrast_ratio(on_primary, acc) >= 4.5,
            contrast_ratio(on_primary, hover) >= 4.5,
            contrast_ratio(on_primary, pressed) >= 4.5,
            contrast_ratio(base_pal.on_select, sel) >= 4.5,
            base_pal.on_select.lower() != base_pal.field.lower(),
        )
        if not all(checks):
            return base_pal, base_ui
        pal = replace(base_pal, accent=acc, select=sel)
        ui = {**base_ui, 'accent': acc, 'accent_hover': hover, 'accent_pressed': pressed, 'on_primary': on_primary}
        return pal, ui
    except Exception:  # noqa: BLE001
        return base_pal, base_ui


def derive_m3_colors(dark: bool, accent_hex: 'str | None' = None) -> tuple[Palette, dict]:
    """根据 Windows 强调色派生 Material 3 角色色与选中底，严格钳制 WCAG 对比度，失败时回退默认"""
    base_pal = M3_DARK if dark else M3_LIGHT
    base_ui = dict(M3_UI[dark])
    if not _valid_hex(accent_hex):
        return base_pal, base_ui
    try:
        acc, _, _, on_primary = _clamp_accent(accent_hex, base_pal.bg, dark)
        sel = _derive_select(base_pal.bg, acc, base_pal.on_select, base_pal.field, dark)
        tonal = _derive_select(base_pal.bg, acc, base_ui['on_tonal'], base_pal.field, dark)
        checks = (
            contrast_ratio(acc, base_pal.bg) >= 4.5,
            contrast_ratio(on_primary, acc) >= 4.5,
            contrast_ratio(base_pal.on_select, sel) >= 4.5,
            contrast_ratio(base_ui['on_tonal'], tonal) >= 4.5,
            base_pal.on_select.lower() != base_pal.field.lower(),
        )
        if not all(checks):
            return base_pal, base_ui
        pal = replace(base_pal, accent=acc, select=sel)
        ui = {**base_ui, 'primary': acc, 'on_primary': on_primary, 'tonal': tonal}
        return pal, ui
    except Exception:  # noqa: BLE001
        return base_pal, base_ui


def apply(root: tk.Tk, dark: bool | None = None, mode: str = THEME_NATIVE) -> Palette:
    """给根窗口套主题，返回自绘控件用的调色板；不认识的值都按 native 处理"""
    global SCALE, _current
    SCALE = max(1.0, root.winfo_fpixels('1i') / 96.0)
    if mode == THEME_AUTO:      # dark 参数给定时按它（测试 / 截图用），否则跟随系统深浅色使用 WinUI 3
        mode = THEME_WINUI3_DARK if (system_prefers_dark() if dark is None else dark) else THEME_WINUI3_LIGHT
    elif mode == THEME_M3_AUTO:
        mode = THEME_M3_DARK if (system_prefers_dark() if dark is None else dark) else THEME_M3_LIGHT
    palette = None
    if mode in (THEME_WINUI3_LIGHT, THEME_WINUI3_DARK):
        try:
            palette = _apply_winui3(root, mode == THEME_WINUI3_DARK)
        except Exception as e:      # 没有 PIL 等：退回经典的同深浅风格
            logger.warning(f"WinUI 3 主题不可用，改用经典风格: {e}")
            mode = THEME_DARK if mode == THEME_WINUI3_DARK else THEME_NATIVE
    if mode in (THEME_M3_LIGHT, THEME_M3_DARK):
        try:
            palette = _apply_m3(root, mode == THEME_M3_DARK)
        except Exception as e:      # 没有 PIL 等：退回经典的同深浅风格
            logger.warning(f"Material 3 主题不可用，改用经典风格: {e}")
            mode = THEME_DARK if mode == THEME_M3_DARK else THEME_NATIVE
    if mode == THEME_DARK:
        palette = _apply_dark(root)
    elif mode == THEME_MODERN:
        try:
            import sv_ttk  # noqa: F401  只是探测是否装了
            palette = _apply_modern(root, system_prefers_dark() if dark is None else dark)
        except Exception as e:      # 主题包缺失不影响功能，退回原生控件
            logger.warning(f"Sun Valley 主题不可用，改用原生控件: {e}")
    if palette is None:
        palette = _apply_native(root)
    _current = palette
    root.configure(background=palette.bg)
    field, selected, on_selected = palette.field, palette.select, palette.on_select
    for key, value in {
        '*TCombobox*Listbox.background': field, '*TCombobox*Listbox.foreground': palette.text,
        '*TCombobox*Listbox.selectBackground': selected, '*TCombobox*Listbox.selectForeground': on_selected,
        '*Menu.background': field, '*Menu.foreground': palette.text,
        '*Menu.activeBackground': selected, '*Menu.activeForeground': on_selected,
    }.items():
        root.option_add(key, value)
    return palette


def recolor(widget: tk.Misc, old: Palette, new: Palette) -> None:
    """切换主题时同步已存在的 Tk 控件、自绘图形和页面缓存，保留表格与转录任务。"""
    colors = {str(getattr(old, name)).lower(): getattr(new, name)
              for name in Palette.__dataclass_fields__ if name not in ('dark', 'kind')}
    colors['gray50'] = muted(new)
    for name, value in list(widget.__dict__.items()):
        if isinstance(value, Palette):
            setattr(widget, name, new)
        elif name.endswith('_color') and isinstance(value, str) and value.lower() in colors:
            setattr(widget, name, colors[value.lower()])
    widget.__dict__.pop('_cfg_cache', None)
    for option in ('background', 'foreground', 'insertbackground', 'selectbackground', 'selectforeground', 'highlightbackground'):
        try:
            value = str(widget.cget(option)).lower()
            if value in colors:
                widget.configure(**{option: colors[value]})
        except tk.TclError:
            pass
    if isinstance(widget, tk.Canvas):
        for item in widget.find_all():
            for option in ('fill', 'outline'):
                try:
                    value = str(widget.itemcget(item, option)).lower()
                    if value in colors:
                        widget.itemconfigure(item, **{option: colors[value]})
                except tk.TclError:
                    pass
    if isinstance(widget, tk.Text):
        for tag in widget.tag_names():
            for option in ('foreground', 'background'):
                value = str(widget.tag_cget(tag, option)).lower()
                if value in colors:
                    widget.tag_configure(tag, **{option: colors[value]})
    if isinstance(widget, ttk.Combobox):
        # Tcl 创建的下拉窗口不在 Python 的 children 表里，选项库也不会更新已存在的 Listbox。
        popup = str(widget) + '.popdown'
        if widget.tk.getboolean(widget.tk.call('winfo', 'exists', popup)):
            widget.tk.call(popup + '.f.l', 'configure',
                           '-background', new.field, '-foreground', new.text,
                           '-selectbackground', new.select, '-selectforeground', new.on_select,
                           '-highlightbackground', new.bg)
    for child in widget.winfo_children():
        recolor(child, old, new)
    if isinstance(widget, (tk.Tk, tk.Toplevel)):
        set_dark_titlebar(widget, new.dark)


def current() -> Palette:
    """当前界面在用的调色板（还没套过主题时按浅色）"""
    return _current or LIGHT


def muted(pal: 'Palette | None' = None) -> str:
    """次要文字的颜色：经典浅色沿用 Tk 的 gray50，深色底及 M3/WinUI 3 使用调色板里的次要文字色"""
    pal = pal or current()
    return pal.muted if pal.dark or pal.kind in ('m3', 'winui3') else 'gray50'


def _colorref(color: str) -> int:
    """#rrggbb → Windows 的 COLORREF（0x00bbggrr）"""
    return int(color[5:7], 16) << 16 | int(color[3:5], 16) << 8 | int(color[1:3], 16)


def set_dark_titlebar(win: tk.Misc, on: bool = True) -> bool:
    """
    让 Windows 的标题栏跟着变暗（Win10 1809+ / Win11，64 位安全 HWND）；老系统或失败时返回 False。
    WinUI 3 与 M3 风格在 Win11 上还把标题栏染成页面底色，窗口看起来是一整块；其他风格恢复系统默认色。
    """
    from .win32_utils import apply_dark_titlebar
    pal = current()
    unified = pal.kind in ('m3', 'winui3')
    caption_color = _colorref(pal.bg) if unified else 0xFFFFFFFF
    text_color = _colorref(pal.text) if unified else 0xFFFFFFFF
    return apply_dark_titlebar(win, dark=on, caption_color=caption_color, text_color=text_color)


def _apply_modern(root: tk.Tk, dark: bool) -> Palette:
    import sv_ttk
    sv_ttk.set_theme('dark' if dark else 'light')

    # sv_ttk 的字体是像素大小（-14 等），不会跟着 DPI 缩放；这里统一放大，并换成雅黑
    for name in tkfont.names(root):
        try:
            f = tkfont.nametofont(name, root)
            f.configure(family=FONT_FAMILY)
            if name.startswith('SunValley') and f.cget('size') < 0:
                f.configure(size=int(round(f.cget('size') * SCALE)))
        except tk.TclError:
            pass
    body = tkfont.nametofont('SunValleyBodyFont', root)
    style = ttk.Style()
    style.configure('Treeview', rowheight=body.metrics('linespace') + s(8))

    base = DARK if dark else LIGHT
    bg = style.lookup('TFrame', 'background') or base.bg
    return Palette(**{**base.__dict__, 'bg': bg})


def _native_base(root: tk.Tk, themes: tuple) -> ttk.Style:
    """native / dark 共用的底：选 ttk 主题，字体、行高、内边距、Card / Accent 样式（颜色由各自再配）"""
    style = ttk.Style(root)         # 不带参数会绑到进程里第一个 Tk 窗口；明确绑到传进来的这个
    for name in themes:
        try:
            style.theme_use(name)
            break
        except tk.TclError:
            continue

    body = _base_fonts(root)
    style.configure('Treeview', rowheight=body.metrics('linespace') + s(8))
    style.configure('TNotebook.Tab', padding=(s(16), s(7)))
    style.configure('TButton', padding=(s(12), s(5)))
    # 卡片：原生主题没有 sv_ttk 的 Card.TFrame，用一圈细边框代替；强调按钮用粗体
    style.configure('Card.TFrame', relief='solid', borderwidth=1)
    _keep.append(font(root, 10, bold=True))         # Font 对象被回收后样式里的字体名就失效（按钮会变成衬线体），要一直持有
    style.configure('Accent.TButton', font=_keep[-1])
    return style


def _base_fonts(root: tk.Tk) -> tkfont.Font:
    """Tk 的标准字体是「磅」为单位，会随 tk scaling（= DPI / 72）自动放大；统一换成雅黑、10 磅。返回正文字体"""
    for name in tkfont.names(root):
        try:
            f = tkfont.nametofont(name, root)
            f.configure(family=FONT_FAMILY)
            if name in ('TkDefaultFont', 'TkTextFont', 'TkMenuFont', 'TkHeadingFont'):
                f.configure(size=10)
        except tk.TclError:
            pass
    return tkfont.nametofont('TkDefaultFont', root)


def _apply_native(root: tk.Tk) -> Palette:
    style = _native_base(root, ('vista', 'winnative', 'clam'))
    bg = _hex(root, style.lookup('TFrame', 'background') or root.cget('background'))
    return Palette(**{**LIGHT.__dict__, 'bg': bg, 'text': '#1b1b1b'})


def _checkbutton(root: tk.Tk, style: ttk.Style, name: str, colors: dict, size: int = 15, radius: int = 3) -> None:
    """
    按 DPI 画的复选框：clam 自带的方块固定 10 像素、不随 DPI 放大，高分屏上只剩一个看不清的小点，
    所以改成 4 张小图（没选 / 选中 / 两者的禁用态）。PIL 不可用时保留 clam 自带的。
    colors 的键同 DARK_UI：check_border / check_on / check_mark / field / disabled / surface_lo
    """
    element = name + '.indicator'
    if element in style.element_names():
        return
    try:
        from PIL import Image, ImageDraw, ImageTk
    except ImportError:
        return
    ui = colors
    box, gap, k = s(size), s(6), 4      # 方块边长、与文字的间距（像素），k 倍超采样

    def draw(checked: bool, disabled: bool) -> 'ImageTk.PhotoImage':
        border = ui['disabled'] if disabled else (ui['check_on'] if checked else ui['check_border'])
        img = Image.new('RGBA', ((box + gap) * k, box * k), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        r, w = max(2, s(radius)) * k, max(1, round(1.5 * k))
        if checked:
            d.rounded_rectangle([0, 0, box * k - 1, box * k - 1], radius=r, fill=border)
            mark = ui['surface_lo'] if disabled else ui['check_mark']
            pts = [(box * .24 * k, box * .52 * k), (box * .43 * k, box * .71 * k), (box * .77 * k, box * .30 * k)]
            d.line(pts, fill=mark, width=max(2, round(box * .13 * k)), joint='curve')
            for x, y in (pts[0], pts[-1]):      # 线段两头补圆
                rr = max(2, round(box * .13 * k)) / 2
                d.ellipse([x - rr, y - rr, x + rr, y + rr], fill=mark)
        else:
            d.rounded_rectangle([0, 0, box * k - 1, box * k - 1], radius=r, fill=ui['surface_lo' if disabled else 'field'],
                                outline=border, width=w)
        return ImageTk.PhotoImage(img.resize((box + gap, box), Image.Resampling.LANCZOS), master=root)

    imgs = {(c, d_): draw(c, d_) for c in (False, True) for d_ in (False, True)}
    _keep.extend(imgs.values())             # PhotoImage 被回收后图就没了
    style.element_create(element, 'image', imgs[(False, False)],
                         ('disabled', 'selected', imgs[(True, True)]), ('disabled', imgs[(False, True)]),
                         ('selected', imgs[(True, False)]), sticky='')
    style.layout('TCheckbutton', [('Checkbutton.padding', {'sticky': 'nswe', 'children': [
        (element, {'side': 'left', 'sticky': ''}),
        ('Checkbutton.focus', {'side': 'left', 'sticky': 'w', 'children': [('Checkbutton.label', {'sticky': 'nswe'})]})]})])


def _apply_dark(root: tk.Tk) -> Palette:
    """暗色：clam 是纯矢量的 ttk 主题，没有位图，和 native 一样快；颜色全部在这里配"""
    style = _native_base(root, ('clam',))
    pal, ui = DARK, DARK_UI
    bg, text, muted_ = pal.bg, pal.text, pal.muted

    def flat(bgcolor: str) -> dict:
        """clam 的控件有「亮边 / 暗边」立体效果；把两条边都设成底色，就是扁平的"""
        return {'background': bgcolor, 'lightcolor': bgcolor, 'darkcolor': bgcolor}

    def flat_map(**states: str) -> dict:
        """按状态切换底色，亮边 / 暗边跟着变（否则按下时会露出立体边）"""
        out = {'background': [], 'lightcolor': [], 'darkcolor': []}
        for state, color in states.items():
            for key in out:
                out[key].append((state, color))
        return out

    root.configure(background=bg)
    style.configure('.', background=bg, foreground=text, fieldbackground=ui['field'], troughcolor=bg,
                    bordercolor=ui['border'], lightcolor=bg, darkcolor=bg, insertcolor=text, focuscolor=muted_,
                    selectbackground=ui['select'], selectforeground=ui['on_select'])
    style.map('.', foreground=[('disabled', ui['disabled'])])

    style.configure('TLabelframe', **flat(bg), bordercolor=ui['border'])
    style.configure('TLabelframe.Label', background=bg, foreground=text)
    style.configure('TSeparator', background=ui['border'])
    style.configure('Card.TFrame', bordercolor=ui['border'], lightcolor=ui['border'], darkcolor=ui['border'])

    style.configure('TButton', **flat(ui['surface']), foreground=text, bordercolor=ui['border'])
    style.map('TButton', foreground=[('disabled', ui['disabled'])], bordercolor=[('focus', pal.accent)],
              **flat_map(disabled=ui['surface_lo'], pressed=ui['surface_lo'], active=ui['surface_hi']))
    style.configure('Accent.TButton', **flat(ui['accent_btn']), foreground=ui['on_accent'], bordercolor=ui['accent_btn'])
    style.map('Accent.TButton', foreground=[('disabled', ui['disabled'])], bordercolor=[('focus', pal.accent)],
              **flat_map(disabled=ui['surface_lo'], pressed=ui['accent_down'], active=ui['accent_hover']))

    for name in ('TEntry', 'TSpinbox', 'TCombobox'):
        style.configure(name, fieldbackground=ui['field'], foreground=text, bordercolor=ui['border'],
                        lightcolor=ui['field'], darkcolor=ui['field'], insertcolor=text, arrowcolor=text,
                        background=ui['surface'])
        style.map(name, bordercolor=[('focus', pal.accent)], foreground=[('disabled', ui['disabled'])],
                  fieldbackground=[('disabled', ui['surface_lo']), ('readonly', ui['field'])],
                  # 只读下拉框默认会把当前文字整块高亮成选中色，看着像被选中了；让它和平时一样
                  selectbackground=[('readonly', ui['field'])], selectforeground=[('readonly', text)],
                  arrowcolor=[('disabled', ui['disabled'])], background=[('active', ui['surface_hi'])])
    # 下拉列表是个 tk.Listbox，不吃 ttk 样式，要用选项库设置
    root.option_add('*TCombobox*Listbox.background', ui['field'])
    root.option_add('*TCombobox*Listbox.foreground', text)
    root.option_add('*TCombobox*Listbox.selectBackground', ui['select'])
    root.option_add('*TCombobox*Listbox.selectForeground', ui['on_select'])

    style.configure('TCheckbutton', background=bg, foreground=text)
    style.map('TCheckbutton', background=[('active', bg)], foreground=[('disabled', ui['disabled'])])
    _checkbutton(root, style, 'DarkCheck', DARK_UI)

    style.configure('TNotebook', background=bg, bordercolor=ui['border'], lightcolor=bg, darkcolor=bg)
    style.configure('TNotebook.Tab', **flat(ui['surface_lo']), foreground=muted_, bordercolor=ui['border'])
    style.map('TNotebook.Tab', foreground=[('selected', text), ('active', text)],
              **flat_map(selected=bg, active=ui['surface']))

    style.configure('Treeview', background=ui['field'], fieldbackground=ui['field'], foreground=text,
                    bordercolor=ui['border'], lightcolor=ui['field'], darkcolor=ui['field'])
    style.map('Treeview', background=[('selected', ui['select'])], foreground=[('selected', ui['on_select'])])
    style.configure('Treeview.Heading', **flat(ui['surface']), foreground=text, bordercolor=ui['border'], relief='flat')
    style.map('Treeview.Heading', **flat_map(active=ui['surface_hi']))

    for name in ('Vertical.TScrollbar', 'Horizontal.TScrollbar'):
        style.configure(name, **flat(ui['surface']), troughcolor=bg, bordercolor=bg, arrowcolor=muted_, gripcount=0)
        style.map(name, arrowcolor=[('active', text)], **flat_map(disabled=bg, active=ui['surface_hi']))

    return pal


def _blend(a: str, b: str, t: float) -> str:
    """a 上叠一层不透明度 t 的 b（M3 的状态层：悬停 8%、按下 12%；禁用的底 12%、字 38%）"""
    ca, cb = ([int(c[i:i + 2], 16) for i in (1, 3, 5)] for c in (a, b))
    return '#%02x%02x%02x' % tuple(round(x + (y - x) * t) for x, y in zip(ca, cb))


def _swap(layout: list, old: str, new: str) -> list:
    """把 ttk 布局里名叫 old 的元素换成 new，子元素原样保留"""
    out = []
    for name, opts in layout:
        opts = dict(opts)
        if 'children' in opts:
            opts['children'] = _swap(opts['children'], old, new)
        out.append((new if name == old else name, opts))
    return out


def _shape(root: tk.Misc, w: int, h: int, radius: int, fill: str, outline: str | None = None, width: int = 0,
           inset: int = 0, ring: str | None = None):
    """一张圆角矩形小图（透明底、4 倍超采样后缩小，边缘平滑）；ring 给定时在 inset 留出的外圈画焦点环"""
    from PIL import Image, ImageDraw, ImageTk
    k = 4
    img = Image.new('RGBA', (w * k, h * k), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if ring:
        d.rounded_rectangle([0, 0, w * k - 1, h * k - 1], radius=(radius + inset) * k, outline=ring, width=s(2) * k)
    d.rounded_rectangle([inset * k, inset * k, (w - inset) * k - 1, (h - inset) * k - 1], radius=radius * k,
                        fill=fill, outline=outline, width=width * k if outline else 0)
    img = img.resize((w, h), Image.Resampling.LANCZOS)
    if _backdrop:
        # 控件都落在页面底色上：把底色预先合成进去，让图变成不透明的。
        # 带 alpha 的图 Tk 每贴一块都要「读回目标像素 → 软件混合 → 写回」，在高分屏上慢一个数量级；不透明图直接贴
        base = Image.new('RGBA', (w, h), _backdrop)
        base.alpha_composite(img)
        img = base.convert('RGB')
    photo = ImageTk.PhotoImage(img, master=root)
    _keep.append(photo)             # PhotoImage 被回收后图就没了
    return photo


def _winui3_tab_img(
    root: tk.Misc,
    w: int,
    h: int,
    radius: int,
    fill: str,
    *,
    outline: str | None = None,
    indicator: str | None = None,
    inset: int = 0,
):
    """WinUI 3 清爽标签页小图：预合成不透明，选中态底部带圆角 Fluent 强调色指示条"""
    from PIL import Image, ImageDraw, ImageTk
    k = 4
    img = Image.new('RGBA', (w * k, h * k), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    x0, y0 = inset * k, inset * k
    x1, y1 = (w - inset) * k - 1, (h - inset) * k - 1
    d.rounded_rectangle([x0, y0, x1, y1], radius=radius * k, fill=fill,
                        outline=outline, width=max(1, s(1)) * k if outline else 0)
    if indicator:
        bar_h = max(2, s(3)) * k
        pad_x = max(s(10), radius + s(4)) * k
        bx0 = min(x0 + pad_x, (x0 + x1) // 2 - k)
        bx1 = max(x1 - pad_x, (x0 + x1) // 2 + k)
        by1 = y1 - max(1, s(1)) * k
        by0 = max(y0, by1 - bar_h)
        d.rounded_rectangle([bx0, by0, bx1, by1], radius=bar_h // 2, fill=indicator)
    img = img.resize((w, h), Image.Resampling.LANCZOS)
    if _backdrop:
        base = Image.new('RGBA', (w, h), _backdrop)
        base.alpha_composite(img)
        img = base.convert('RGB')
    photo = ImageTk.PhotoImage(img, master=root)
    _keep.append(photo)
    return photo


def _winui3_control_img(
    root: tk.Misc,
    w: int,
    h: int,
    radius: int,
    fill: str,
    outline: str | None = None,
    *,
    width: int = 1,
    inset: int = 0,
    bottom_accent: str | None = None,
    ring: str | None = None,
):
    """WinUI 3 小圆角微立体控件小图（按钮/输入框），可选底部微立体线或键盘焦点环"""
    from PIL import Image, ImageDraw, ImageTk
    k = 4
    img = Image.new('RGBA', (w * k, h * k), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if ring:
        d.rounded_rectangle([0, 0, w * k - 1, h * k - 1], radius=(radius + inset) * k,
                            outline=ring, width=max(1, s(2)) * k)
    x0, y0 = inset * k, inset * k
    x1, y1 = (w - inset) * k - 1, (h - inset) * k - 1
    d.rounded_rectangle([x0, y0, x1, y1], radius=radius * k, fill=fill,
                        outline=outline, width=max(1, width) * k if outline else 0)
    if bottom_accent:
        line_h = max(1, s(1)) * k
        pad_x = max(2, radius) * k
        if x1 - pad_x > x0 + pad_x:
            d.rectangle([x0 + pad_x, y1 - line_h + 1, x1 - pad_x, y1], fill=bottom_accent)
    img = img.resize((w, h), Image.Resampling.LANCZOS)
    if _backdrop:
        base = Image.new('RGBA', (w, h), _backdrop)
        base.alpha_composite(img)
        img = base.convert('RGB')
    photo = ImageTk.PhotoImage(img, master=root)
    _keep.append(photo)
    return photo


def _apply_winui3(root: tk.Tk, dark: bool) -> Palette:
    """
    WinUI 3（Windows 11 Fluent Design 2）：浅色 / 深色各建独立 clam 子主题，
    预合成不透明 9 宫格 + STRETCH_PAD 拉伸加速，首次绘制快、切页零卡顿。
    """
    import PIL  # noqa: F401  没装就让 apply() 退回经典风格
    style = ttk.Style(root)
    name = THEME_WINUI3_DARK if dark else THEME_WINUI3_LIGHT
    fresh = name not in style.theme_names()
    if fresh:
        style.theme_create(name, parent='clam')
    style.theme_use(name)
    body = _base_fonts(root)
    accent_hex = system_accent_color()
    pal, ui = derive_winui3_colors(dark, accent_hex)
    if fresh:
        global _backdrop
        _backdrop = pal.bg
        try:
            _build_winui3(root, style, pal, ui, body)
        finally:
            _backdrop = None
        _built_accent[name] = pal.accent
    elif _built_accent.get(name) != pal.accent:
        # 系统强调色运行期变化时同步静态样式色，保持主题名与既有布局元素不变
        style.configure('.', focuscolor=ui['accent'], selectbackground=pal.select, selectforeground=pal.on_select)
        style.configure('TLabelframe.Label', foreground=ui['accent'])
        style.configure('Accent.TButton', foreground=ui['on_primary'])
        style.map('Treeview', background=[('selected', pal.select)], foreground=[('selected', pal.on_select)])
        _built_accent[name] = pal.accent
    return pal


def _build_winui3(root: tk.Tk, style: ttk.Style, pal: Palette, ui: dict, body: tkfont.Font) -> None:
    bg, text, muted_, field = pal.bg, pal.text, pal.muted, pal.field
    off_text, off_fill = ui['disabled_text'], ui['disabled_fill']
    _keep.append(font(root, 10, bold=True))
    bold = _keep[-1]
    g = STRETCH_PAD

    def flat(color: str) -> dict:
        return {'background': color, 'lightcolor': color, 'darkcolor': color}

    style.configure('.', background=bg, foreground=text, fieldbackground=field, troughcolor=bg,
                    bordercolor=ui['border'], lightcolor=bg, darkcolor=bg, insertcolor=text,
                    focuscolor=ui['accent'], selectbackground=pal.select, selectforeground=pal.on_select)
    style.map('.', foreground=[('disabled', off_text)])
    style.configure('TSeparator', background=ui['border'])

    # 1. 按钮：WinUI 3 4~5px 小圆角微立体细描边（普通按钮 Control Fill + 强调按钮实心 Accent）
    bh, br, bi = s(36), s(5), s(2)
    bw = 2 * (br + bi) + s(16) + g
    b_border = br + bi + s(2)

    def std_btn(fill: str, outline: str, bottom: str | None = None, ring: str | None = None):
        return _winui3_control_img(root, bw, bh, br, fill, outline, width=s(1), inset=bi,
                                   bottom_accent=bottom, ring=ring)

    def acc_btn(fill: str, ring: str | None = None):
        return _winui3_control_img(root, bw, bh, br, fill, None, inset=bi, ring=ring)

    style.element_create(
        'Win3Btn.bg', 'image',
        std_btn(ui['surface'], ui['border_strong'], ui['border_bottom']),
        ('disabled', std_btn(off_fill, ui['border'])),
        ('pressed', std_btn(ui['surface_pressed'], ui['border_strong'])),
        ('active', std_btn(ui['surface_hover'], ui['border_strong'], ui['border_bottom'])),
        ('focus', std_btn(ui['surface'], ui['border_strong'], ui['border_bottom'], ring=ui['accent'])),
        border=(b_border, br + bi + 1), padding=0, sticky='nsew', width=2 * b_border + s(8), height=bh,
    )
    style.layout('TButton', [('Win3Btn.bg', {'sticky': 'nswe', 'children': [
        ('Button.padding', {'sticky': 'nswe', 'children': [('Button.label', {'sticky': 'nswe'})]})]})])
    style.configure('TButton', foreground=text, padding=(s(14), s(4)), anchor='center')
    style.map('TButton', foreground=[('disabled', off_text)])

    style.element_create(
        'Win3Accent.bg', 'image',
        acc_btn(ui['accent']),
        ('disabled', std_btn(off_fill, ui['border'])),
        ('pressed', acc_btn(ui['accent_pressed'])),
        ('active', acc_btn(ui['accent_hover'])),
        ('focus', acc_btn(ui['accent'], ring=text)),
        border=(b_border, br + bi + 1), padding=0, sticky='nsew', width=2 * b_border + s(8), height=bh,
    )
    style.layout('Accent.TButton', [('Win3Accent.bg', {'sticky': 'nswe', 'children': [
        ('Button.padding', {'sticky': 'nswe', 'children': [('Button.label', {'sticky': 'nswe'})]})]})])
    style.configure('Accent.TButton', foreground=ui['on_primary'], font=bold, padding=(s(14), s(4)), anchor='center')
    style.map('Accent.TButton', foreground=[('disabled', off_text)])

    # 2. 标签页：清爽 WinUI 3 风格（选中态微亮底 + 底部圆角强调蓝指示条，无 M3 大胶囊）
    th, tr, ti = s(36), s(5), s(2)
    t_border = max(s(14), tr + ti + s(6))

    def tab_img(fill: str, outline: str | None = None, indicator: str | None = None):
        return _winui3_tab_img(root, 2 * t_border + g, th, tr, fill, outline=outline, indicator=indicator, inset=ti)

    style.element_create(
        'Win3Tab.bg', 'image',
        tab_img(bg),
        ('selected', 'active', tab_img(ui['tab_selected'], outline=ui['border'], indicator=ui['accent'])),
        ('selected', tab_img(ui['tab_selected'], outline=ui['border'], indicator=ui['accent'])),
        ('active', tab_img(ui['tab_hover'])),
        border=(t_border, tr + ti + s(3)), padding=0, sticky='nsew', width=2 * t_border + s(8), height=th,
    )
    style.layout('TNotebook.Tab', [('Win3Tab.bg', {'sticky': 'nswe', 'children': [
        ('Notebook.padding', {'side': 'top', 'sticky': 'nswe', 'children': [
            ('Notebook.label', {'side': 'top', 'sticky': ''})]})]})])
    style.configure('TNotebook', **flat(bg), bordercolor=bg, tabmargins=(s(4), s(2), s(4), s(6)))
    style.configure('TNotebook.Tab', **flat(bg), bordercolor=bg, foreground=muted_, padding=(s(16), s(6)))
    style.map('TNotebook.Tab', foreground=[('selected', text), ('active', text)],
              padding=[('selected', (s(16), s(6)))], expand=[('selected', (0, 0, 0, 0))])

    # 3. 输入框 / 下拉框：5px 小圆角，默认细描边 + 底线，聚焦时 2px Accent 强调边框；悬停保持内底与 textarea 同色防双框重影
    fr = s(5)

    def field_box(fill: str, outline: str, width: int, bottom: str | None = None):
        return _winui3_control_img(root, 2 * fr + s(8) + g, 2 * fr + s(8) + g, fr, fill, outline,
                                   width=width, bottom_accent=bottom)

    style.element_create(
        'Win3Field.field', 'image',
        field_box(field, ui['border_strong'], s(1), bottom=ui['outline']),
        ('disabled', field_box(off_fill, ui['border'], s(1))),
        ('focus', field_box(field, ui['accent'], s(2))),
        ('hover', field_box(field, ui['outline'], s(1), bottom=ui['outline'])),
        border=fr + s(2), padding=(s(9), s(5), s(6), s(5)), sticky='nsew',
        width=2 * fr + s(8), height=2 * fr + s(8),
    )
    for name, element in (('TEntry', 'Entry.field'), ('TSpinbox', 'Spinbox.field')):
        style.layout(name, _swap(style.layout(name), element, 'Win3Field.field'))
    style.layout('TCombobox', [('Win3Field.field', {'sticky': 'nswe', 'children': [
        ('Combobox.downarrow', {'side': 'right', 'sticky': ''}),
        ('Combobox.padding', {'expand': '1', 'sticky': 'nswe', 'children': [('Combobox.textarea', {'sticky': 'nswe'})]})]})])
    for name in ('TEntry', 'TSpinbox', 'TCombobox'):
        style.configure(name, **flat(field), fieldbackground=field, foreground=text, bordercolor=field, insertcolor=text,
                        arrowcolor=muted_, arrowsize=s(13), padding=(s(2), s(2)))
        style.map(name, foreground=[('disabled', off_text)], arrowcolor=[('disabled', off_text), ('active', text)],
                  background=[('disabled', off_fill), ('active', field), ('pressed', field)],
                  fieldbackground=[('disabled', off_fill), ('readonly', field)],
                  selectbackground=[('readonly', field)], selectforeground=[('readonly', text)])
    root.option_add('*TCombobox*Listbox.relief', 'flat')

    # 4. 列表（Treeview）：6px 小圆角容器，清爽平直表头
    lr = s(6)

    def box(fill: str, outline: str, width: int, r: int):
        return _shape(root, 2 * r + 2 + g, 2 * r + 2 + g, r, fill, outline=outline, width=width)

    style.element_create(
        'Win3List.field', 'image',
        box(field, ui['border'], s(1), lr),
        ('focus', box(field, ui['outline'], s(1), lr)),
        border=lr, padding=s(5), sticky='nsew', width=2 * lr + 2, height=2 * lr + 2,
    )
    style.layout('Treeview', _swap(style.layout('Treeview'), 'Treeview.field', 'Win3List.field'))
    style.configure('Treeview', **flat(field), fieldbackground=field, foreground=text, bordercolor=field,
                    rowheight=body.metrics('linespace') + s(11))
    style.map('Treeview', background=[('selected', pal.select)], foreground=[('selected', pal.on_select)])
    style.configure('Treeview.Heading', **flat(field), foreground=muted_, bordercolor=field, relief='flat', padding=(s(6), s(6)))
    style.map('Treeview.Heading', background=[('active', ui['tab_hover'])],
              lightcolor=[('active', ui['tab_hover'])], darkcolor=[('active', ui['tab_hover'])])

    # 5. 卡片 / 分组框：8px 圆角细描边（LabelFrame 标题留白防压边）
    cr = s(8)
    card = box(bg, ui['border'], s(1), cr)
    style.element_create('Win3Card.border', 'image', card, border=cr, padding=(s(4), s(4)), sticky='nsew',
                         width=2 * cr + 2, height=2 * cr + 2)
    style.layout('Card.TFrame', [('Win3Card.border', {'sticky': 'nswe'})])
    style.layout('TLabelframe', [('Win3Card.border', {'sticky': 'nswe'})])
    style.configure('TLabelframe', background=bg, labelmargins=(s(14), 0, s(14), s(6)))
    style.configure('TLabelframe.Label', background=bg, foreground=ui['accent'], font=bold, padding=(s(4), 0))

    # 6. 复选框：4px 圆角 WinUI 3 方框与清晰对勾
    _checkbutton(
        root, style, 'Win3Check',
        {'check_border': ui['outline'], 'check_on': ui['accent'], 'check_mark': ui['on_primary'],
         'field': field, 'disabled': off_text, 'surface_lo': off_fill},
        size=16, radius=4,
    )
    style.configure('TCheckbutton', background=bg, foreground=text)
    style.map('TCheckbutton', background=[('active', bg)], foreground=[('disabled', off_text)])

    # 7. 滚动条：极细 Win11 胶囊滑块，无箭头
    ts, sti = s(10), s(3)

    def thumb(fill: str):
        return _shape(root, ts + g, ts + g, max(2, (ts - 2 * sti) // 2), fill, inset=sti)

    thumbs = (thumb(ui['outline']), ('pressed', thumb(text)), ('active', thumb(muted_)))
    for orient, sticky in (('Vertical', 'ns'), ('Horizontal', 'ew')):
        style.element_create(f'{orient}.Scrollbar.thumb', 'image', *thumbs, border=max(2, ts // 2 - 1), padding=0,
                             sticky='nsew', width=ts, height=ts)
        style.layout(f'{orient}.TScrollbar', [(f'{orient}.Scrollbar.trough', {'sticky': sticky, 'children': [
            (f'{orient}.Scrollbar.thumb', {'expand': '1', 'sticky': 'nswe'})]})])
        style.configure(f'{orient}.TScrollbar', **flat(bg), troughcolor=bg, bordercolor=bg, gripcount=0)


def _apply_m3(root: tk.Tk, dark: bool) -> Palette:
    """
    Material 3 Expressive：浅色 / 深色各建一个以 clam 为父的 ttk 主题，图元素和样式只在第一次建；
    之后再切回来只是 theme_use，和 native / dark 一样快。经典的 dark 仍用原来的 clam，互不影响。
    """
    import PIL  # noqa: F401  没装就让 apply() 退回经典风格
    style = ttk.Style(root)
    name = THEME_M3_DARK if dark else THEME_M3_LIGHT
    fresh = name not in style.theme_names()
    if fresh:
        style.theme_create(name, parent='clam')
    style.theme_use(name)
    body = _base_fonts(root)
    accent_hex = system_accent_color()
    pal, ui = derive_m3_colors(dark, accent_hex)
    if fresh:
        global _backdrop
        _backdrop = pal.bg
        try:
            _build_m3(root, style, pal, ui, body)
        finally:
            _backdrop = None
        _built_accent[name] = pal.accent
    elif _built_accent.get(name) != pal.accent:
        style.configure('.', focuscolor=ui['primary'], selectbackground=pal.select, selectforeground=pal.on_select)
        style.configure('TLabelframe.Label', foreground=ui['primary'])
        style.configure('Accent.TButton', foreground=ui['on_primary'])
        style.map('Treeview', background=[('selected', pal.select)], foreground=[('selected', pal.on_select)])
        _built_accent[name] = pal.accent
    return pal


def _build_m3(root: tk.Tk, style: ttk.Style, pal: Palette, ui: dict, body: tkfont.Font) -> None:
    bg, text, muted_, field = pal.bg, pal.text, pal.muted, pal.field
    off_text, off_fill = _blend(bg, text, .38), _blend(bg, text, .12)      # 禁用态
    _keep.append(font(root, 10, bold=True))
    bold = _keep[-1]
    # ttk 图元素是 9 宫格，边和中间块靠「平铺」撑满控件：中间块只有 2~3 像素时，一个控件要贴上百次（GDI 很慢）。
    # 所以所有可拉伸的图都把中间的纯色块加大 g 像素（圆角和描边不变），再用 width/height 把控件最小尺寸固定回原值，
    # 外观和布局不变，首次绘制从 1.6 秒降到零点几秒。
    g = STRETCH_PAD

    def flat(color: str) -> dict:
        return {'background': color, 'lightcolor': color, 'darkcolor': color}

    style.configure('.', background=bg, foreground=text, fieldbackground=field, troughcolor=bg,
                    bordercolor=ui['outline_variant'], lightcolor=bg, darkcolor=bg, insertcolor=text,
                    focuscolor=ui['primary'], selectbackground=pal.select, selectforeground=pal.on_select)
    style.map('.', foreground=[('disabled', off_text)])
    style.configure('TSeparator', background=ui['outline_variant'])

    # 按钮：胶囊形；按下时圆角收紧（Expressive 的形状变化）；键盘焦点是外圈一道主色环。普通按钮是 tonal，强调按钮实心主色
    h, inset = s(40), s(3)
    radius = (h - 2 * inset) // 2

    def pill(fill: str, r: int = radius, ring: str | None = None):
        return _shape(root, h + 2 + g, h, r, fill, inset=inset, ring=ring)      # 只加宽：高度由圆角决定

    for element, layout, base, on in (('M3Tonal.bg', 'TButton', ui['tonal'], ui['on_tonal']),
                                      ('M3Filled.bg', 'Accent.TButton', ui['primary'], ui['on_primary'])):
        style.element_create(element, 'image', pill(base), ('disabled', pill(off_fill)),
                             ('pressed', pill(_blend(base, on, .12), s(10))), ('active', pill(_blend(base, on, .08))),
                             ('focus', pill(base, ring=ui['primary'])), border=(h // 2, h // 2 - 1), padding=0, sticky='nsew',
                             width=h + 2, height=h)
        style.layout(layout, [(element, {'sticky': 'nswe', 'children': [
            ('Button.padding', {'sticky': 'nswe', 'children': [('Button.label', {'sticky': 'nswe'})]})]})])
        style.configure(layout, foreground=on, padding=(s(18), s(4)), anchor='center')
        style.map(layout, foreground=[('disabled', off_text)])
    style.configure('Accent.TButton', font=bold)

    # 标签页：选中的是一颗 tonal 胶囊（类似导航栏的活动指示器），悬停有 8% 状态层
    th = s(36)

    def tab(fill: str):
        return _shape(root, th + 2 + g, th, (th - 2 * s(2)) // 2, fill, inset=s(2))

    tonal_hover = _blend(ui['tonal'], ui['on_tonal'], .08)
    style.element_create('M3Tab.bg', 'image', tab(bg), ('selected', 'active', tab(tonal_hover)),
                         ('selected', tab(ui['tonal'])), ('active', tab(_blend(bg, text, .08))),
                         border=(th // 2, th // 2 - 1), padding=0, sticky='nsew', width=th + 2, height=th)
    style.layout('TNotebook.Tab', [('M3Tab.bg', {'sticky': 'nswe', 'children': [
        ('Notebook.padding', {'side': 'top', 'sticky': 'nswe', 'children': [
            ('Notebook.label', {'side': 'top', 'sticky': ''})]})]})])
    style.configure('TNotebook', **flat(bg), bordercolor=bg, tabmargins=(s(4), s(2), s(4), s(8)))
    style.configure('TNotebook.Tab', **flat(bg), bordercolor=bg, foreground=muted_, padding=(s(18), s(6)))
    style.map('TNotebook.Tab', foreground=[('selected', ui['on_tonal']), ('active', text)],
              padding=[('selected', (s(18), s(6)))], expand=[('selected', (0, 0, 0, 0))])

    # 输入框 / 下拉框：大圆角描边，悬停边变深、聚焦换 2 像素主色边
    # 一个 900x600 的卡片如果中间块只有 2x2 像素，要贴十几万次（GDI 很慢，实测单次重绘 8 秒、启动卡 2 分钟），
    # 所以这些图同样用 g 加大中间块（见上面 g 的说明）。
    fr = s(12)

    def box(fill: str, outline: str, width: int, r: int = fr):
        return _shape(root, 2 * r + 2 + g, 2 * r + 2 + g, r, fill, outline=outline, width=width)

    style.element_create('M3Field.field', 'image', box(field, ui['outline'], s(1)),
                         ('disabled', box(_blend(bg, text, .04), off_fill, s(1))), ('focus', box(field, ui['primary'], s(2))),
                         ('hover', box(field, text, s(1))), border=fr, padding=(s(12), s(5), s(8), s(5)), sticky='nsew',
                         width=2 * fr + 2, height=2 * fr + 2)
    for name, element in (('TEntry', 'Entry.field'), ('TSpinbox', 'Spinbox.field')):
        style.layout(name, _swap(style.layout(name), element, 'M3Field.field'))
    # clam 的下拉箭头在输入框外面，会成一个方块；挪进圆角框内并留足左右安全边距，避免裁切圆角弧线
    style.layout('TCombobox', [('M3Field.field', {'sticky': 'nswe', 'children': [
        ('Combobox.downarrow', {'side': 'right', 'sticky': ''}),
        ('Combobox.padding', {'expand': '1', 'sticky': 'nswe', 'children': [('Combobox.textarea', {'sticky': 'nswe'})]})]})])
    for name in ('TEntry', 'TSpinbox', 'TCombobox'):
        style.configure(name, **flat(field), fieldbackground=field, foreground=text, bordercolor=field, insertcolor=text,
                        arrowcolor=muted_, arrowsize=s(13), padding=(s(2), s(2)))
        style.map(name, foreground=[('disabled', off_text)], arrowcolor=[('disabled', off_text), ('active', text)],
                  background=[('disabled', _blend(bg, text, .04)), ('active', field), ('pressed', field)],
                  fieldbackground=[('disabled', _blend(bg, text, .04)), ('readonly', field)],
                  selectbackground=[('readonly', field)], selectforeground=[('readonly', text)])
    root.option_add('*TCombobox*Listbox.relief', 'flat')

    # 列表：圆角容器，表头与列表同底、不画格线
    lr = s(14)
    style.element_create('M3List.field', 'image', box(field, ui['outline_variant'], s(1), lr),
                         ('focus', box(field, ui['outline'], s(1), lr)), border=lr, padding=s(6), sticky='nsew',
                         width=2 * lr + 2, height=2 * lr + 2)
    style.layout('Treeview', _swap(style.layout('Treeview'), 'Treeview.field', 'M3List.field'))
    style.configure('Treeview', **flat(field), fieldbackground=field, foreground=text, bordercolor=field,
                    rowheight=body.metrics('linespace') + s(12))
    style.map('Treeview', background=[('selected', pal.select)], foreground=[('selected', pal.on_select)])
    style.configure('Treeview.Heading', **flat(field), foreground=muted_, bordercolor=field, relief='flat', padding=(s(6), s(6)))
    style.map('Treeview.Heading', background=[('active', _blend(field, text, .08))],
              lightcolor=[('active', _blend(field, text, .08))], darkcolor=[('active', _blend(field, text, .08))])

    # 卡片 / 分组框：大圆角细描边（页面里卡片上的文字用页面底色，所以卡片不填色）
    cr = s(16)
    card = _shape(root, 2 * cr + 2 + g, 2 * cr + 2 + g, cr, bg, outline=ui['outline_variant'], width=s(1))
    # 留出适当圆角内边距与标题外边距，避免卡片内容或标题紧压圆角弧线
    style.element_create('M3Card.border', 'image', card, border=cr, padding=(s(6), s(4)), sticky='nsew',
                         width=2 * cr + 2, height=2 * cr + 2)
    style.layout('Card.TFrame', [('M3Card.border', {'sticky': 'nswe'})])
    style.layout('TLabelframe', [('M3Card.border', {'sticky': 'nswe'})])
    style.configure('TLabelframe', background=bg, labelmargins=(s(18), 0, s(18), s(6)))
    style.configure('TLabelframe.Label', background=bg, foreground=ui['primary'], font=bold, padding=(s(4), 0))

    _checkbutton(root, style, 'M3Check', {'check_border': muted_, 'check_on': ui['primary'], 'check_mark': ui['on_primary'],
                                          'field': bg, 'disabled': off_text, 'surface_lo': off_fill}, size=17)
    style.configure('TCheckbutton', background=bg, foreground=text)
    style.map('TCheckbutton', background=[('active', bg)], foreground=[('disabled', off_text)])

    # 滚动条：细胶囊，没有箭头
    ts, ti = s(12), s(3)

    def thumb(fill: str):
        return _shape(root, ts + g, ts + g, (ts - 2 * ti) // 2, fill, inset=ti)

    thumbs = (thumb(ui['outline']), ('pressed', thumb(text)), ('active', thumb(muted_)))
    for orient, sticky in (('Vertical', 'ns'), ('Horizontal', 'ew')):
        style.element_create(f'{orient}.Scrollbar.thumb', 'image', *thumbs, border=ts // 2 - 1, padding=0, sticky='nsew',
                             width=ts, height=ts)
        style.layout(f'{orient}.TScrollbar', [(f'{orient}.Scrollbar.trough', {'sticky': sticky, 'children': [
            (f'{orient}.Scrollbar.thumb', {'expand': '1', 'sticky': 'nswe'})]})])
        style.configure(f'{orient}.TScrollbar', **flat(bg), troughcolor=bg, bordercolor=bg, gripcount=0)


def _hex(root: tk.Misc, color: str) -> str:
    """Tk 颜色名（含 SystemButtonFace 这类系统色）→ #rrggbb"""
    try:
        r, g, b = root.winfo_rgb(color)
        return '#%02x%02x%02x' % (r >> 8, g >> 8, b >> 8)
    except tk.TclError:
        return LIGHT.bg


def s(n: float) -> int:
    """96 DPI 下的像素数 → 当前屏幕的像素数"""
    return int(round(n * SCALE))


def font(root: tk.Misc, size: int = 10, bold: bool = False) -> tkfont.Font:
    """size 是 96 DPI 下的磅数（10 ≈ 正文），内部换算成随 DPI 缩放的像素字号"""
    return tkfont.Font(root=root, family=FONT_FAMILY, size=-s(size * 96 / 72), weight='bold' if bold else 'normal')
