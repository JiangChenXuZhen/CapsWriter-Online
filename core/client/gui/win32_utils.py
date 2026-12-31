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
import sys
from typing import Optional

from .. import logger

GWL_EXSTYLE = -20
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_USE_IMMERSIVE_DARK_MODE_OLD = 19
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36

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


def apply_dark_titlebar(
    widget,
    *,
    dark: bool,
    caption_color: int = 0xFFFFFFFF,
    text_color: int = 0xFFFFFFFF,
) -> bool:
    """使用 64 位安全 DwmSetWindowAttribute 与 SetWindowPos 设置暗色标题栏与自定义标题栏色"""
    try:
        user32, _, dwmapi = _configure_win32_apis()
        if user32 is None or dwmapi is None:
            return False
        widget.update_idletasks()
        hwnd = get_window_hwnd(widget)
        if not hwnd:
            return False
        dwm = dwmapi.DwmSetWindowAttribute
        for attr, color in ((DWMWA_CAPTION_COLOR, caption_color), (DWMWA_TEXT_COLOR, text_color)):
            ref = ctypes.c_uint(int(color) & 0xFFFFFFFF)
            dwm(hwnd, attr, ctypes.byref(ref), ctypes.sizeof(ref))
        value = ctypes.c_int(1 if dark else 0)
        for attr in (DWMWA_USE_IMMERSIVE_DARK_MODE, DWMWA_USE_IMMERSIVE_DARK_MODE_OLD):
            if dwm(hwnd, attr, ctypes.byref(value), ctypes.sizeof(value)) == 0:
                user32.SetWindowPos(
                    hwnd, 0, 0, 0, 0, 0,
                    SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
                )
                return True
    except Exception as e:  # noqa: BLE001
        logger.debug(f"设置暗色标题栏失败: {e}")
    return False
