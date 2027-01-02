# coding: utf-8
"""
纯 Python 主题色板、Windows DWM 动态取色与 WCAG AA 对比度派生模块（零 Tkinter 依赖）

供 WebView2 前端 Token 生成（webui/api.py）与原生 Win32 分层悬浮条（gui/caption.py）共用。
"""

from __future__ import annotations

import colorsys
import ctypes
from dataclasses import dataclass, replace
from typing import Optional

FONT_FAMILY = 'Microsoft YaHei UI'

THEME_NATIVE, THEME_MODERN, THEME_DARK, THEME_AUTO = 'native', 'modern', 'dark', 'auto'
THEME_WINUI3_LIGHT, THEME_WINUI3_DARK = 'winui3-light', 'winui3-dark'
THEME_M3_AUTO, THEME_M3_LIGHT, THEME_M3_DARK = 'm3-auto', 'm3-light', 'm3-dark'

_current: Optional['Palette'] = None


@dataclass(frozen=True)
class Palette:
    dark: bool
    bg: str          # 页面背景
    text: str        # 主文字
    muted: str       # 次要文字
    track: str       # 进度条底轨 / 网格线
    accent: str      # 主强调色 / 同步识别
    accent2: str     # 第二强调色 / Live 流式
    ok: str
    warn: str
    bad: str
    select: str = '#0078d7'
    on_select: str = '#ffffff'
    field: str = '#ffffff'
    kind: str = 'classic'        # 'classic' / 'm3' / 'winui3'


LIGHT = Palette(False, '#fafafa', '#1b1b1b', '#6b7280', '#e5e7eb', '#2563eb', '#10b981', '#16a34a', '#d97706', '#dc2626')
DARK = Palette(True, '#1c1c1c', '#f3f4f6', '#9ca3af', '#3a3a3a', '#60a5fa', '#34d399', '#4ade80', '#fbbf24', '#f87171',
               select='#2f5d9e', field='#262626')

# WinUI 3（Windows 11 Fluent Design 2 / PowerToys 原厂四层色阶基线色板）
WINUI3_LIGHT = Palette(
    False, '#f3f3f3', '#1a1a1a', '#5c5c5c', '#e0e0e0', '#005fb8', '#008272', '#0f7b0f', '#9d5d00', '#c42b1c',
    select='#e5f1fb', on_select='#1a1a1a', field='#ffffff', kind='winui3',
)
WINUI3_DARK = Palette(
    True, '#202020', '#ffffff', '#c8c8c8', '#3a3a3a', '#60cdff', '#34d399', '#6ccb5f', '#f6c445', '#ff99a4',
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

# Material 3 Expressive 基线色板
M3_LIGHT = Palette(False, '#fef7ff', '#1d1b20', '#49454f', '#e8def8', '#6750a4', '#00696f', '#386a20', '#8a5100', '#b3261e',
                   select='#ddd0f5', on_select='#1d192b', field='#f3edf7', kind='m3')
M3_DARK = Palette(True, '#141218', '#e6e0e9', '#cac4d0', '#4a4458', '#d0bcff', '#4fd8eb', '#9cd67d', '#ffb867', '#ffb4ab',
                  select='#4f378b', on_select='#eaddff', field='#211f26', kind='m3')
M3_UI = {
    False: {'outline': '#79747e', 'outline_variant': '#cac4d0', 'primary': '#6750a4', 'on_primary': '#ffffff',
            'tonal': '#e8def8', 'on_tonal': '#1d192b'},
    True: {'outline': '#938f99', 'outline_variant': '#49454f', 'primary': '#d0bcff', 'on_primary': '#381e72',
           'tonal': '#4a4458', 'on_tonal': '#e8def8'},
}

DARK_UI = {
    'field': '#262626',
    'surface': '#333333',
    'surface_hi': '#404040',
    'surface_lo': '#2a2a2a',
    'border': '#454545',
    'select': '#2f5d9e',
    'on_select': '#ffffff',
    'accent_btn': '#1d4ed8',
    'accent_hover': '#2563eb',
    'accent_down': '#1e40af',
    'on_accent': '#ffffff',
    'disabled': '#6b7280',
    'check_border': '#8b919c',
    'check_on': '#60a5fa',
    'check_mark': '#0b1220',
}


def enable_dpi_awareness() -> None:
    """开启 Per-Monitor DPI 感知，防止高分屏位图被系统模糊缩放"""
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
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize',
        ) as k:
            return winreg.QueryValueEx(k, 'AppsUseLightTheme')[0] == 0
    except Exception:
        return False


def system_accent_color() -> Optional[str]:
    """读取 Windows DWM 系统强调色（#rrggbb）；非 Windows 或不可用返回 None"""
    from .win32_utils import get_windows_accent_color
    return get_windows_accent_color()


def _valid_hex(color: Optional[str]) -> bool:
    if not isinstance(color, str) or len(color) != 7 or not color.startswith('#'):
        return False
    try:
        int(color[1:], 16)
        return True
    except ValueError:
        return False


def _blend(a: str, b: str, t: float) -> str:
    """在颜色 a 上叠加不透明度 t 的颜色 b"""
    ca, cb = ([int(c[i:i + 2], 16) for i in (1, 3, 5)] for c in (a, b))
    return '#%02x%02x%02x' % tuple(round(x + (y - x) * t) for x, y in zip(ca, cb))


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
    """从原始系统强调色派生满足 WCAG AA 对比度（文字 >= 4.5、图形 >= 3.0）的强调色组"""
    r, g, b = (int(accent_hex[i:i + 2], 16) / 255.0 for i in (1, 3, 5))
    h, l, sat = colorsys.rgb_to_hls(r, g, b)
    if sat < 0.08:
        sat = 0.0

    if not dark:
        on_primary = '#ffffff'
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
    """派生选中底色：融入强调色，确保 on_select 对比度 >= 4.5 且不与 field 撞色"""
    t = 0.24 if dark else 0.14
    for _ in range(10):
        sel = _blend(bg, accent, t)
        if contrast_ratio(on_select, sel) >= 4.5 and sel.lower() != field.lower():
            return sel
        t *= 0.72
    return _blend(bg, accent, 0.08)


def derive_winui3_colors(dark: bool, accent_hex: Optional[str] = None) -> tuple[Palette, dict]:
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


def derive_m3_colors(dark: bool, accent_hex: Optional[str] = None) -> tuple[Palette, dict]:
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


def resolve_palette(
    mode: str = THEME_AUTO,
    *,
    system_dark: Optional[bool] = None,
    accent_hex: Optional[str] = None,
) -> Palette:
    """将主题模式字符串解析为生效的 Palette（供原生 Win32 悬浮条与 WebView2 共享）"""
    raw = str(mode or THEME_AUTO).lower()
    sys_dark = system_prefers_dark() if system_dark is None else bool(system_dark)
    accent = system_accent_color() if accent_hex is None else accent_hex

    if raw in (THEME_AUTO, THEME_MODERN):
        dark = sys_dark
        pal, _ = derive_winui3_colors(dark, accent)
    elif raw == THEME_M3_AUTO:
        dark = sys_dark
        pal, _ = derive_m3_colors(dark, accent)
    elif raw in (THEME_M3_LIGHT, THEME_M3_DARK):
        pal, _ = derive_m3_colors(raw == THEME_M3_DARK, accent)
    elif raw in (THEME_WINUI3_LIGHT, THEME_WINUI3_DARK):
        pal, _ = derive_winui3_colors(raw == THEME_WINUI3_DARK, accent)
    elif raw == THEME_DARK:
        pal, _ = derive_winui3_colors(True, accent)
    else:
        pal, _ = derive_winui3_colors(False, accent)
    set_current(pal)
    return pal


def set_current(pal: Palette) -> None:
    global _current
    _current = pal


def current() -> Palette:
    return _current or WINUI3_LIGHT
