# coding: utf-8
"""
64 位安全的 Win32 窗口/GDI/DWM ctypes 封装（H12）

显式声明所有 HWND / HRGN / HGDIOBJ 句柄的 64 位 argtypes / restype，
防止 64 位 Windows 上高地址句柄 (> 0x7FFFFFFF) 被 ctypes 默认 c_int 静默截断，
并在 SetWindowRgn 失败时释放 CreateRoundRectRgn 创建的 HRGN，杜绝 GDI 句柄泄漏。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from pathlib import Path
import sys
from typing import Optional, Tuple, Union

from .. import logger

GWL_EXSTYLE = -20
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020

WM_GETICON = 0x007F
WM_SETICON = 0x0080
ICON_SMALL = 0
ICON_BIG = 1
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
SM_CXICON = 11
SM_CYICON = 12
SM_CXSMICON = 49
SM_CYSMICON = 50

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_USE_IMMERSIVE_DARK_MODE_OLD = 19
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36
DWMWA_SYSTEMBACKDROP_TYPE = 38
DWMSBT_AUTO = 0
DWMSBT_NONE = 1
DWMSBT_MAINWINDOW = 2       # Win11 Mica
DWMSBT_TRANSIENTWINDOW = 3  # Win11 Acrylic
DWMSBT_TABBEDWINDOW = 4     # Win11 Mica Alt

_CONFIGURED = False


def _configure_win32_apis():
    """首次调用时声明 64 位安全的 Win32 API 签名（幂等）"""
    global _CONFIGURED
    if sys.platform != 'win32':
        return None, None, None

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    dwmapi = getattr(ctypes.windll, 'dwmapi', None)

    if not _CONFIGURED:
        user32.GetParent.argtypes = [wintypes.HWND]
        user32.GetParent.restype = wintypes.HWND

        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongW.restype = ctypes.c_long

        user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
        user32.SetWindowLongW.restype = ctypes.c_long

        user32.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.UINT,
        ]
        user32.SetWindowPos.restype = wintypes.BOOL

        user32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
        user32.SetWindowRgn.restype = ctypes.c_int

        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
            ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        user32.LoadImageW.restype = wintypes.HANDLE

        user32.SendMessageW.argtypes = [
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
        ]
        user32.SendMessageW.restype = ctypes.c_ssize_t

        user32.DestroyIcon.argtypes = [wintypes.HICON]
        user32.DestroyIcon.restype = wintypes.BOOL

        user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        user32.GetSystemMetrics.restype = ctypes.c_int

        if hasattr(user32, 'GetDpiForWindow'):
            user32.GetDpiForWindow.argtypes = [wintypes.HWND]
            user32.GetDpiForWindow.restype = wintypes.UINT

        if hasattr(user32, 'GetSystemMetricsForDpi'):
            user32.GetSystemMetricsForDpi.argtypes = [ctypes.c_int, wintypes.UINT]
            user32.GetSystemMetricsForDpi.restype = ctypes.c_int

        gdi32.CreateRoundRectRgn.argtypes = [
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int,
        ]
        gdi32.CreateRoundRectRgn.restype = wintypes.HRGN

        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        gdi32.DeleteObject.restype = wintypes.BOOL

        if dwmapi is not None:
            dwmapi.DwmSetWindowAttribute.argtypes = [
                wintypes.HWND, wintypes.DWORD, wintypes.LPCVOID, wintypes.DWORD,
            ]
            dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long

        _CONFIGURED = True

    return user32, gdi32, dwmapi


def get_window_hwnd(widget) -> Optional[int]:
    """返回 Tk 顶层窗口的 64 位 HWND（优先 GetParent，回退 winfo_id）"""
    user32, _, _ = _configure_win32_apis()
    if user32 is None:
        return None
    wid = int(widget.winfo_id())
    parent = user32.GetParent(wid)
    return int(parent) if parent else wid


def add_window_exstyle(widget, flags: int) -> bool:
    """为窗口追加扩展样式（GWL_EXSTYLE），全程使用 64 位安全 HWND"""
    try:
        user32, _, _ = _configure_win32_apis()
        if user32 is None:
            return False
        hwnd = get_window_hwnd(widget)
        if not hwnd:
            return False
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | int(flags))
        return True
    except Exception as e:  # noqa: BLE001
        logger.debug(f"设置窗口扩展样式失败: {e}")
        return False


def set_rounded_window_region(widget, width: int, height: int, radius: int) -> bool:
    """
    为窗口设置圆角裁剪区域（HRGN）。
    SetWindowRgn 成功时系统接管 HRGN；失败（返回 0）时立刻 DeleteObject 防止 GDI 句柄泄漏。
    """
    try:
        user32, gdi32, _ = _configure_win32_apis()
        if user32 is None or gdi32 is None:
            return False
        hwnd = get_window_hwnd(widget)
        if not hwnd:
            return False
        region = gdi32.CreateRoundRectRgn(0, 0, int(width) + 1, int(height) + 1, int(radius), int(radius))
        if not region:
            return False
        ok = user32.SetWindowRgn(hwnd, region, True)
        if not ok:
            gdi32.DeleteObject(region)
            return False
        return True
    except Exception:  # noqa: BLE001
        return False


def apply_hwnd_dark_titlebar(
    hwnd: int,
    *,
    dark: bool,
    caption_color: int = 0xFFFFFFFF,
    text_color: int = 0xFFFFFFFF,
    backdrop: Optional[int] = None,
) -> bool:
    """对裸 64 位 HWND 应用暗色标题栏、自定义标题栏底/字色与可选 Win11 Mica 背景（供 Tk 与 WebView2 共用）"""
    if not hwnd or sys.platform != 'win32':
        return False
    try:
        user32, _, dwmapi = _configure_win32_apis()
        if user32 is None or dwmapi is None:
            return False
        dwm = dwmapi.DwmSetWindowAttribute
        for attr, color in ((DWMWA_CAPTION_COLOR, caption_color), (DWMWA_TEXT_COLOR, text_color)):
            ref = ctypes.c_uint(int(color) & 0xFFFFFFFF)
            dwm(int(hwnd), attr, ctypes.byref(ref), ctypes.sizeof(ref))
        if backdrop is not None:
            bd = ctypes.c_int(int(backdrop))
            dwm(int(hwnd), DWMWA_SYSTEMBACKDROP_TYPE, ctypes.byref(bd), ctypes.sizeof(bd))
        value = ctypes.c_int(1 if dark else 0)
        for attr in (DWMWA_USE_IMMERSIVE_DARK_MODE, DWMWA_USE_IMMERSIVE_DARK_MODE_OLD):
            if dwm(int(hwnd), attr, ctypes.byref(value), ctypes.sizeof(value)) == 0:
                user32.SetWindowPos(
                    int(hwnd), 0, 0, 0, 0, 0,
                    SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
                )
                return True
    except Exception as e:  # noqa: BLE001
        logger.debug(f"设置暗色标题栏失败: {e}")
    return False


def apply_dark_titlebar(
    widget,
    *,
    dark: bool,
    caption_color: int = 0xFFFFFFFF,
    text_color: int = 0xFFFFFFFF,
) -> bool:
    """使用 64 位安全 DwmSetWindowAttribute 与 SetWindowPos 设置暗色标题栏与自定义标题栏色"""
    try:
        if sys.platform != 'win32':
            return False
        widget.update_idletasks()
        hwnd = get_window_hwnd(widget)
        if not hwnd:
            return False
        return apply_hwnd_dark_titlebar(
            hwnd, dark=dark, caption_color=caption_color, text_color=text_color,
        )
    except Exception as e:  # noqa: BLE001
        logger.debug(f"设置暗色标题栏失败: {e}")
    return False


def _window_icon_sizes(user32, hwnd: int) -> Tuple[Tuple[int, int], Tuple[int, int]]:
    """按窗口当前 DPI 计算任务栏/Alt-Tab（ICON_BIG）与标题栏（ICON_SMALL）目标像素尺寸"""
    dpi = 96
    if hasattr(user32, 'GetDpiForWindow'):
        try:
            got = int(user32.GetDpiForWindow(hwnd) or 0)
            if got > 0:
                dpi = got
        except Exception:  # noqa: BLE001
            pass

    def _metric(index: int, fallback: int) -> int:
        val = 0
        if hasattr(user32, 'GetSystemMetricsForDpi'):
            try:
                val = int(user32.GetSystemMetricsForDpi(index, dpi) or 0)
            except Exception:  # noqa: BLE001
                val = 0
        if val <= 0:
            try:
                val = int(user32.GetSystemMetrics(index) or 0)
            except Exception:  # noqa: BLE001
                val = 0
        return val if val > 0 else fallback

    cx_big = max(32, _metric(SM_CXICON, 32))
    cy_big = max(32, _metric(SM_CYICON, 32))
    cx_small = max(16, _metric(SM_CXSMICON, 16))
    cy_small = max(16, _metric(SM_CYSMICON, 16))
    return (cx_big, cy_big), (cx_small, cy_small)


def get_windows_accent_color() -> Optional[str]:
    """
    读取 Windows DWM 系统强调色（HKCU\\Software\\Microsoft\\Windows\\DWM\\AccentColor）。
    注册表值格式为 0xAABBGGRR（ABGR），转换为标准 #rrggbb；非 Windows 或读取失败返回 None。
    """
    if sys.platform != 'win32':
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\DWM') as key:
            val, _ = winreg.QueryValueEx(key, 'AccentColor')
        dword = int(val) & 0xFFFFFFFF
        r = dword & 0xFF
        g = (dword >> 8) & 0xFF
        b = (dword >> 16) & 0xFF
        return f'#{r:02x}{g:02x}{b:02x}'
    except Exception:  # noqa: BLE001
        return None


def destroy_icon(hicon: Optional[int]) -> bool:
    """安全释放 LoadImageW 创建的 HICON 句柄（幂等）"""
    if not hicon or sys.platform != 'win32':
        return False
    try:
        user32, _, _ = _configure_win32_apis()
        if user32 is None:
            return False
        return bool(user32.DestroyIcon(int(hicon)))
    except Exception as e:  # noqa: BLE001
        logger.debug(f"释放 HICON 失败: {e}")
        return False


def set_hwnd_icons(hwnd: int, ico_path: Union[str, Path]) -> Tuple[Optional[int], Optional[int]]:
    """
    对裸 64 位 HWND 按窗口 DPI 从 .ico 加载高清 ICON_BIG（任务栏 / Alt-Tab）与 ICON_SMALL（标题栏），
    并通过 64 位安全的 WM_SETICON 设置。调用方负责在窗口销毁或替换后调用 destroy_icon() 释放。
    """
    path = Path(ico_path)
    if not hwnd or sys.platform != 'win32' or not path.is_file():
        return None, None
    h_big: Optional[int] = None
    h_small: Optional[int] = None
    try:
        user32, _, _ = _configure_win32_apis()
        if user32 is None:
            return None, None
        (cx_big, cy_big), (cx_small, cy_small) = _window_icon_sizes(user32, int(hwnd))
        ico_str = str(path.resolve())
        raw_big = user32.LoadImageW(None, ico_str, IMAGE_ICON, cx_big, cy_big, LR_LOADFROMFILE)
        raw_small = user32.LoadImageW(None, ico_str, IMAGE_ICON, cx_small, cy_small, LR_LOADFROMFILE)
        h_big = int(raw_big) if raw_big else None
        h_small = int(raw_small) if raw_small else None
        if h_big:
            user32.SendMessageW(int(hwnd), WM_SETICON, ICON_BIG, ctypes.c_ssize_t(h_big).value)
        if h_small:
            user32.SendMessageW(int(hwnd), WM_SETICON, ICON_SMALL, ctypes.c_ssize_t(h_small).value)
        return h_big, h_small
    except Exception as e:  # noqa: BLE001
        destroy_icon(h_big)
        destroy_icon(h_small)
        logger.debug(f"设置窗口高清图标失败: {e}")
        return None, None


def set_window_icons(widget, ico_path: Union[str, Path]) -> Tuple[Optional[int], Optional[int]]:
    """
    按窗口 DPI 从 .ico 加载高清 ICON_BIG（任务栏 / Alt-Tab）与 ICON_SMALL（标题栏），
    并通过 64 位安全的 WM_SETICON 设置到 Tk 顶层 HWND。
    返回 (hicon_big, hicon_small)，调用方负责在窗口销毁或替换后调用 destroy_icon() 释放。
    """
    if sys.platform != 'win32':
        return None, None
    try:
        widget.update_idletasks()
        hwnd = get_window_hwnd(widget)
        if not hwnd:
            return None, None
        return set_hwnd_icons(hwnd, ico_path)
    except Exception as e:  # noqa: BLE001
        logger.debug(f"设置窗口高清图标失败: {e}")
        return None, None
