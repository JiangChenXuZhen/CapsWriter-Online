# coding: utf-8
"""
原生 Win32 分层窗口「正在听…」悬浮条（零 Tkinter 依赖）

按住说话期间在屏幕下方居中显示精致的圆角胶囊（「正在听…」），松手后显示「识别中…」，结果上屏后消失；
「实时字幕」模式下，Live 返回的临时识别文本会边说边显示在这里。

实现要点：
1. 纯 64 位安全 ctypes Win32 API（RegisterClassExW / CreateWindowExW / UpdateLayeredWindow /
   CreateDIBSection / GetMessageW / PostMessageW）+ Pillow 2x 超采样抗锯齿圆角胶囊与文字。
2. 视觉采用精致原生系统浮层风格：无生硬左侧竖条、无高饱和外描边；对称内边距 + 单个带柔光晕的
   矢量抗锯齿语义圆点（录音红 / 识别主题强调色 / 警告琥珀 / 错误红）+ 极淡中性微边框与柔和底投影。
3. 窗口样式严格包含 WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT | WS_EX_TOPMOST：
   绝不抢焦点、鼠标穿透、不进入任务栏或 Alt+Tab。
4. 独立轻量 Win32 消息泵线程，销毁时完整释放所有 GDI 位图/DC 与 HWND 句柄，杜绝句柄泄漏。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import sys
import threading
from typing import List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from config_client import ClientConfig as Config

from .. import logger
from .theme import Palette, _blend, resolve_palette

MODE_OFF, MODE_STATUS, MODE_LIVE = 'off', 'status', 'live'
SHOW_DELAY_MS = 350                 # 略大于触发阈值（Config.threshold 默认 0.3s）
PROCESSING_TIMEOUT_MS = 10000       # 松手后最多显示这么久「识别中…」，防止结果丢了条子一直挂着
HIDE_DELAY_MS = 250
NOTICE_MS = 2800                    # 一行提示（静音 / 云端忙 / 网络失败）停留时间
NOTICE_COLORS = {'warn': '#f59e0b', 'error': '#ef4444'}

# Win32 窗口样式与消息常量
WS_POPUP = 0x80000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020      # 鼠标穿透
WS_EX_TOOLWINDOW = 0x00000080       # 不出现在任务栏 / Alt+Tab
WS_EX_LAYERED = 0x00080000          # 分层窗口（每像素 Alpha 真透明抗锯齿）
WS_EX_NOACTIVATE = 0x08000000       # 点击或显示都不激活（不抢焦点）
CAPTION_EX_STYLE = (
    WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT | WS_EX_TOPMOST
)

SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
BI_RGB = 0
DIB_RGB_COLORS = 0
SPI_GETWORKAREA = 0x0030
SM_CXSCREEN = 0
SM_CYSCREEN = 1

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_APP_SYNC = 0x8001
ERROR_CLASS_ALREADY_EXISTS = 1410

LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)


class _POINT(ctypes.Structure):
    _fields_ = [('x', ctypes.c_long), ('y', ctypes.c_long)]


class _SIZE(ctypes.Structure):
    _fields_ = [('cx', ctypes.c_long), ('cy', ctypes.c_long)]


class _RECT(ctypes.Structure):
    _fields_ = [
        ('left', ctypes.c_long),
        ('top', ctypes.c_long),
        ('right', ctypes.c_long),
        ('bottom', ctypes.c_long),
    ]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ('BlendOp', ctypes.c_ubyte),
        ('BlendFlags', ctypes.c_ubyte),
        ('SourceConstantAlpha', ctypes.c_ubyte),
        ('AlphaFormat', ctypes.c_ubyte),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ('biSize', wintypes.DWORD),
        ('biWidth', ctypes.c_long),
        ('biHeight', ctypes.c_long),
        ('biPlanes', wintypes.WORD),
        ('biBitCount', wintypes.WORD),
        ('biCompression', wintypes.DWORD),
        ('biSizeImage', wintypes.DWORD),
        ('biXPelsPerMeter', ctypes.c_long),
        ('biYPelsPerMeter', ctypes.c_long),
        ('biClrUsed', wintypes.DWORD),
        ('biClrImportant', wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ('bmiHeader', _BITMAPINFOHEADER),
        ('bmiColors', wintypes.DWORD * 1),
    ]


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ('cbSize', wintypes.UINT),
        ('style', wintypes.UINT),
        ('lpfnWndProc', WNDPROC),
        ('cbClsExtra', ctypes.c_int),
        ('cbWndExtra', ctypes.c_int),
        ('hInstance', wintypes.HINSTANCE),
        ('hIcon', wintypes.HICON),
        ('hCursor', wintypes.HICON),
        ('hbrBackground', wintypes.HBRUSH),
        ('lpszMenuName', wintypes.LPCWSTR),
        ('lpszClassName', wintypes.LPCWSTR),
        ('hIconSm', wintypes.HICON),
    ]


_WIN32_CONFIGURED = False
_WIN32_LOCK = threading.Lock()


def _configure_caption_win32():
    """显式声明 64 位安全的 Win32 GDI / 分层窗口 API 签名（幂等）"""
    global _WIN32_CONFIGURED
    if sys.platform != 'win32':
        return None, None, None
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    kernel32 = ctypes.windll.kernel32
    with _WIN32_LOCK:
        if not _WIN32_CONFIGURED:
            kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
            kernel32.GetModuleHandleW.restype = wintypes.HMODULE
            kernel32.GetLastError.argtypes = []
            kernel32.GetLastError.restype = wintypes.DWORD

            user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
            user32.RegisterClassExW.restype = wintypes.ATOM

            user32.CreateWindowExW.argtypes = [
                wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
            ]
            user32.CreateWindowExW.restype = wintypes.HWND

            user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
            user32.DefWindowProcW.restype = LRESULT

            user32.DestroyWindow.argtypes = [wintypes.HWND]
            user32.DestroyWindow.restype = wintypes.BOOL

            user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            user32.ShowWindow.restype = wintypes.BOOL

            user32.UpdateLayeredWindow.argtypes = [
                wintypes.HWND, wintypes.HDC, ctypes.POINTER(_POINT), ctypes.POINTER(_SIZE),
                wintypes.HDC, ctypes.POINTER(_POINT), wintypes.COLORREF,
                ctypes.POINTER(_BLENDFUNCTION), wintypes.DWORD,
            ]
            user32.UpdateLayeredWindow.restype = wintypes.BOOL

            user32.GetMessageW.argtypes = [
                ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT,
            ]
            user32.GetMessageW.restype = ctypes.c_int

            user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
            user32.TranslateMessage.restype = wintypes.BOOL

            user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
            user32.DispatchMessageW.restype = LRESULT

            user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
            user32.PostMessageW.restype = wintypes.BOOL

            user32.PostQuitMessage.argtypes = [ctypes.c_int]
            user32.PostQuitMessage.restype = None

            user32.GetDC.argtypes = [wintypes.HWND]
            user32.GetDC.restype = wintypes.HDC

            user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
            user32.ReleaseDC.restype = ctypes.c_int

            user32.GetSystemMetrics.argtypes = [ctypes.c_int]
            user32.GetSystemMetrics.restype = ctypes.c_int

            user32.SystemParametersInfoW.argtypes = [
                wintypes.UINT, wintypes.UINT, wintypes.LPVOID, wintypes.UINT,
            ]
            user32.SystemParametersInfoW.restype = wintypes.BOOL

            if hasattr(user32, 'GetDpiForSystem'):
                user32.GetDpiForSystem.argtypes = []
                user32.GetDpiForSystem.restype = wintypes.UINT

            gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
            gdi32.CreateCompatibleDC.restype = wintypes.HDC

            gdi32.DeleteDC.argtypes = [wintypes.HDC]
            gdi32.DeleteDC.restype = wintypes.BOOL

            gdi32.CreateDIBSection.argtypes = [
                wintypes.HDC, ctypes.POINTER(_BITMAPINFO), wintypes.UINT,
                ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
            ]
            gdi32.CreateDIBSection.restype = wintypes.HBITMAP

            gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
            gdi32.SelectObject.restype = wintypes.HGDIOBJ

            gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
            gdi32.DeleteObject.restype = wintypes.BOOL

            _WIN32_CONFIGURED = True
    return user32, gdi32, kernel32


def _hex_rgba(color: str, alpha: int = 255) -> Tuple[int, int, int, int]:
    c = (color or '#202020').lstrip('#')
    if len(c) != 6:
        return (32, 32, 32, alpha)
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), int(alpha))


def _caption_colors(pal: Palette) -> dict:
    """根据当前主题派生克制、精致的原生系统浮层配色（无生硬彩色边框）"""
    if pal.dark:
        bg = _blend(pal.bg, '#ffffff', 0.08) if pal.kind != 'm3' else pal.field
        border_rgba = (255, 255, 255, 34)
        recording_dot = '#ff6b6b'
    else:
        bg = '#ffffff' if pal.kind != 'm3' else pal.field
        border_rgba = (0, 0, 0, 26)
        recording_dot = '#f04438'
    return {
        'bg': bg,
        'fg': pal.text,
        'border_rgba': border_rgba,
        'recording_dot': recording_dot,
        'accent': pal.accent,
        'muted': pal.muted,
        'warn': pal.warn,
        'error': pal.bad,
    }


def _load_font(px: int) -> ImageFont.ImageFont:
    """优先加载 Windows 清晰中英文字体（Microsoft YaHei UI / Segoe UI），失败回退 Pillow 默认字体"""
    win_dir = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Fonts'
    candidates = (
        win_dir / 'msyh.ttc',
        win_dir / 'msyhl.ttc',
        win_dir / 'segoeui.ttf',
        win_dir / 'arial.ttf',
    )
    for path in candidates:
        if path.is_file():
            try:
                return ImageFont.truetype(str(path), size=max(10, int(px)))
            except OSError:
                continue
    return ImageFont.load_default()


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_w: int) -> List[str]:
    """按像素宽度将单行或多行文字温和断行，避免实时字幕超宽裁切"""
    lines: List[str] = []
    for para in (text or '').splitlines() or ['']:
        if not para:
            lines.append('')
            continue
        cur = ''
        for ch in para:
            cand = cur + ch
            bbox = draw.textbbox((0, 0), cand, font=font)
            if cur and (bbox[2] - bbox[0]) > max_w:
                lines.append(cur)
                cur = ch
            else:
                cur = cand
        if cur:
            lines.append(cur)
    return lines or ['']


def render_caption_bitmap(
    text: str,
    palette: Palette,
    *,
    notice: bool = False,
    notice_level: str = 'warn',
    processing: bool = False,
    scale: float = 1.0,
    max_width: int = 720,
) -> Image.Image:
    """
    用 Pillow 2x 超采样渲染精致原生系统浮层圆角胶囊（返回 RGBA Image）。
    - 无左侧竖条，左右内边距对称；
    - 单个抗锯齿矢量语义圆点 + 极淡外光晕，与文字严格垂直居中；
    - 极淡中性微边框 + 柔和底部投影。
    """
    sc = max(0.75, float(scale or 1.0))
    ss = 2
    c = _caption_colors(palette)

    # 剥离可能传入的旧前缀圆点，避免与矢量语义圆点重叠
    clean_text = (text or '正在听…').lstrip()
    if clean_text.startswith('●'):
        clean_text = clean_text[1:].lstrip()
    if not clean_text:
        clean_text = '正在听…'

    if notice:
        dot_hex = c['error'] if notice_level == 'error' else c['warn']
        fg_hex = dot_hex
    elif processing:
        dot_hex = c['accent']
        fg_hex = c['fg']
    else:
        dot_hex = c['recording_dot']
        fg_hex = c['fg']

    font_px = max(12, int(round(14.5 * sc)))
    font_hi = _load_font(font_px * ss)

    pad_x = int(round(16 * sc))
    pad_y = int(round(9 * sc))
    dot_r = max(3.5, 4.2 * sc)
    halo_r = dot_r * 1.9
    dot_gap = int(round(9 * sc))
    margin_x = int(round(6 * sc))
    margin_top = int(round(4 * sc))
    margin_bottom = int(round(8 * sc))  # 底部留出柔和投影空间
    dot_slot_w = int(round(dot_r * 2))
    max_text_w = max(120, int(round(max_width * sc)) - (pad_x * 2 + dot_slot_w + dot_gap + margin_x * 2))

    probe_img = Image.new('RGBA', (8, 8), (0, 0, 0, 0))
    probe_draw = ImageDraw.Draw(probe_img)
    lines = _wrap_text(probe_draw, clean_text, font_hi, max_text_w * ss)
    line_boxes: List[Tuple[int, int, int, int]] = []
    max_line_w = 0
    for ln in lines:
        bbox = probe_draw.textbbox((0, 0), ln or ' ', font=font_hi)
        max_line_w = max(max_line_w, bbox[2] - bbox[0])
        line_boxes.append(bbox)
    line_heights = [max(font_px * ss, b[3] - b[1]) for b in line_boxes]
    line_gap_hi = int(round(5 * sc * ss))
    total_text_h_hi = sum(line_heights) + line_gap_hi * max(0, len(lines) - 1)

    content_w = int(round(max_line_w / ss))
    content_h = int(round(total_text_h_hi / ss))

    pill_w = max(int(round(112 * sc)), pad_x + dot_slot_w + dot_gap + content_w + pad_x)
    pill_h = max(int(round(38 * sc)), content_h + pad_y * 2)
    img_w = pill_w + margin_x * 2
    img_h = pill_h + margin_top + margin_bottom

    hi = Image.new('RGBA', (img_w * ss, img_h * ss), (0, 0, 0, 0))
    draw = ImageDraw.Draw(hi)

    # 单行呈现标准完整胶囊圆角，多行收束为克制大圆角
    if len(lines) == 1:
        radius = pill_h // 2
    else:
        radius = min(pill_h // 2, int(round((18 if palette.kind == 'm3' else 12) * sc)))

    x0 = margin_x * ss
    y0 = margin_top * ss
    x1 = (margin_x + pill_w) * ss - 1
    y1 = (margin_top + pill_h) * ss - 1

    # 两层极柔和底部投影（无脏边）
    if palette.dark:
        shadow_passes = ((4, 2, 24), (2, 1, 46))
    else:
        shadow_passes = ((4, 2, 14), (2, 1, 28))
    for dy, spread, alpha in shadow_passes:
        sp = int(round(spread * sc * ss))
        off = int(round(dy * sc * ss))
        draw.rounded_rectangle(
            [x0 - sp, y0 + off, x1 + sp, y1 + off + sp],
            radius=radius * ss + sp,
            fill=(0, 0, 0, alpha),
        )

    # 胶囊主体 + 极淡中性微边框
    draw.rounded_rectangle(
        [x0, y0, x1, y1],
        radius=radius * ss,
        fill=_hex_rgba(c['bg'], 242),
        outline=c['border_rgba'],
        width=max(1, int(round(1 * sc * ss))),
    )

    # 左侧单个抗锯齿矢量语义圆点 + 极淡柔和外光晕（与第一行文字中心严格对齐）
    dot_cx = x0 + (pad_x + dot_r) * ss
    dot_cy = (y0 + y1) / 2.0
    halo_alpha = 52 if not notice and not processing else 40
    draw.ellipse(
        [dot_cx - halo_r * ss, dot_cy - halo_r * ss, dot_cx + halo_r * ss, dot_cy + halo_r * ss],
        fill=_hex_rgba(dot_hex, halo_alpha),
    )
    draw.ellipse(
        [dot_cx - dot_r * ss, dot_cy - dot_r * ss, dot_cx + dot_r * ss, dot_cy + dot_r * ss],
        fill=_hex_rgba(dot_hex, 255),
    )

    # 绘制文字（精准按实际字形 bbox 垂直居中，杜绝基线偏低）
    tx = x0 + (pad_x + dot_slot_w + dot_gap) * ss
    ty = y0 + max(0, ((y1 - y0) - total_text_h_hi) // 2)
    fg_rgba = _hex_rgba(fg_hex, 255)
    for ln, lh, bbox in zip(lines, line_heights, line_boxes):
        # 补偿字体上沿留白 bbox[1]，让文字视觉中线与圆点中心严丝合缝
        draw.text((tx, ty - bbox[1] // 2), ln, font=font_hi, fill=fg_rgba)
        ty += lh + line_gap_hi

    return hi.resize((img_w, img_h), Image.Resampling.LANCZOS)


def rgba_to_premultiplied_bgra(img: Image.Image) -> bytes:
    """将 RGBA Image 转换为 Win32 UpdateLayeredWindow 所需的预乘 Alpha BGRA 字节流"""
    rgba = img if img.mode == 'RGBA' else img.convert('RGBA')
    arr = np.asarray(rgba, dtype=np.uint16)
    a = arr[:, :, 3:4]
    premul_rgb = (arr[:, :, :3] * a + 127) // 255
    bgra = np.empty((arr.shape[0], arr.shape[1], 4), dtype=np.uint8)
    bgra[:, :, 0] = premul_rgb[:, :, 2]  # B
    bgra[:, :, 1] = premul_rgb[:, :, 1]  # G
    bgra[:, :, 2] = premul_rgb[:, :, 0]  # R
    bgra[:, :, 3] = a[:, :, 0]           # A
    return bgra.tobytes()


class _NativeLayeredHost:
    """
    独立轻量 Win32 分层窗口消息泵线程。
    仅在需要绘制/显示时通过 PostMessageW(WM_APP_SYNC) 唤醒，空闲 0 CPU 占用；
    退出时严格清理所有 GDI 位图/DC 与 HWND。
    """

    CLASS_NAME = 'CapsWriterNativeCaptionOverlay'

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: Optional[Tuple[bool, Optional[Image.Image]]] = None
        self._hwnd: Optional[int] = None
        self._ready = threading.Event()
        self._stopped = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._wndproc_ref = None  # 防止 WNDPROC 回调被 GC 回收

    def ensure_started(self) -> bool:
        if sys.platform != 'win32':
            return False
        with self._lock:
            if self._stopped.is_set():
                return False
            if self._thread is not None and self._thread.is_alive():
                return bool(self._hwnd)
            self._ready.clear()
            self._thread = threading.Thread(target=self._run, name='CaptionWin32', daemon=True)
            self._thread.start()
        self._ready.wait(2.0)
        return bool(self._hwnd)

    @property
    def hwnd(self) -> Optional[int]:
        return self._hwnd

    def present(self, image: Image.Image) -> None:
        if not self.ensure_started():
            return
        with self._lock:
            self._pending = (True, image)
            hwnd = self._hwnd
        if hwnd:
            user32, _, _ = _configure_caption_win32()
            if user32 is not None:
                user32.PostMessageW(hwnd, WM_APP_SYNC, 0, 0)

    def hide(self) -> None:
        with self._lock:
            hwnd = self._hwnd
            if not hwnd:
                self._pending = (False, None)
                return
            self._pending = (False, None)
        user32, _, _ = _configure_caption_win32()
        if user32 is not None:
            user32.PostMessageW(hwnd, WM_APP_SYNC, 0, 0)

    def destroy(self) -> None:
        self._stopped.set()
        with self._lock:
            hwnd = self._hwnd
            thread = self._thread
        if hwnd:
            try:
                user32, _, _ = _configure_caption_win32()
                if user32 is not None:
                    user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            except Exception:  # noqa: BLE001
                pass
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    def _work_area(self, user32) -> Tuple[int, int, int, int]:
        rect = _RECT()
        if user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
            return rect.left, rect.top, rect.right, rect.bottom
        return 0, 0, int(user32.GetSystemMetrics(SM_CXSCREEN) or 1920), int(user32.GetSystemMetrics(SM_CYSCREEN) or 1080)

    def _dpi_scale(self, user32) -> float:
        if hasattr(user32, 'GetDpiForSystem'):
            try:
                dpi = int(user32.GetDpiForSystem() or 96)
                if dpi > 0:
                    return dpi / 96.0
            except Exception:  # noqa: BLE001
                pass
        return 1.0

    def _apply_pending(self, user32, gdi32, hwnd: int) -> None:
        with self._lock:
            item = self._pending
            self._pending = None
        if item is None:
            return
        visible, img = item
        if not visible or img is None:
            user32.ShowWindow(hwnd, SW_HIDE)
            return

        w, h = img.size
        raw = rgba_to_premultiplied_bgra(img)

        left, top, right, bottom = self._work_area(user32)
        scale = self._dpi_scale(user32)
        x = left + max(0, ((right - left) - w) // 2)
        y = max(top + 8, bottom - h - int(round(68 * scale)))

        screen_dc = user32.GetDC(None)
        if not screen_dc:
            return
        mem_dc = None
        hbitmap = None
        old_obj = None
        try:
            mem_dc = gdi32.CreateCompatibleDC(screen_dc)
            if not mem_dc:
                return
            bmi = _BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = w
            bmi.bmiHeader.biHeight = -h  # 负高度 = Top-Down DIB
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = BI_RGB

            bits = ctypes.c_void_p()
            hbitmap = gdi32.CreateDIBSection(
                mem_dc, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0
            )
            if not hbitmap or not bits.value:
                return
            ctypes.memmove(bits.value, raw, len(raw))
            old_obj = gdi32.SelectObject(mem_dc, hbitmap)

            pt_dst = _POINT(x, y)
            pt_src = _POINT(0, 0)
            sz = _SIZE(w, h)
            blend = _BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)

            user32.UpdateLayeredWindow(
                hwnd,
                screen_dc,
                ctypes.byref(pt_dst),
                ctypes.byref(sz),
                mem_dc,
                ctypes.byref(pt_src),
                0,
                ctypes.byref(blend),
                ULW_ALPHA,
            )
            user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        finally:
            if mem_dc and old_obj:
                gdi32.SelectObject(mem_dc, old_obj)
            if hbitmap:
                gdi32.DeleteObject(hbitmap)
            if mem_dc:
                gdi32.DeleteDC(mem_dc)
            user32.ReleaseDC(None, screen_dc)

    def _run(self) -> None:
        user32, gdi32, kernel32 = _configure_caption_win32()
        if user32 is None or gdi32 is None or kernel32 is None:
            self._ready.set()
            return

        hinstance = kernel32.GetModuleHandleW(None)

        def _wndproc(hwnd, msg, wparam, lparam):
            if msg == WM_APP_SYNC:
                try:
                    self._apply_pending(user32, gdi32, hwnd)
                except Exception as e:  # noqa: BLE001
                    logger.debug(f"原生悬浮条刷新失败: {e}")
                return 0
            if msg == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc_ref = WNDPROC(_wndproc)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinstance
        wc.lpszClassName = self.CLASS_NAME

        atom = user32.RegisterClassExW(ctypes.byref(wc))
        if not atom and kernel32.GetLastError() != ERROR_CLASS_ALREADY_EXISTS:
            logger.debug("注册悬浮条窗口类失败")
            self._ready.set()
            return

        hwnd = user32.CreateWindowExW(
            CAPTION_EX_STYLE,
            self.CLASS_NAME,
            'CapsWriter Caption',
            WS_POPUP,
            0, 0, 1, 1,
            None, None, hinstance, None,
        )
        if not hwnd:
            logger.debug("创建原生分层悬浮条窗口失败")
            self._ready.set()
            return

        with self._lock:
            self._hwnd = int(hwnd)
        self._ready.set()

        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            with self._lock:
                self._hwnd = None


class CaptionOverlay:
    """
    录音状态 / 实时字幕 / 短提示悬浮条（纯 Python + 原生 Win32 分层窗口，零 Tk 依赖）。
    所有公开事件方法均可安全从任意线程调用。
    """

    def __init__(
        self,
        palette: Optional[Palette] = None,
        *,
        native_window: Optional[bool] = None,
    ) -> None:
        self.palette: Palette = palette or resolve_palette()
        self._use_native = (sys.platform == 'win32') if native_window is None else bool(native_window)
        self._host: Optional[_NativeLayeredHost] = _NativeLayeredHost() if self._use_native else None

        self._lock = threading.RLock()
        self._recording = False
        self._processing = False
        self._visible = False
        self._destroyed = False
        self._interim = ''
        self._notice = ''
        self._notice_level = 'warn'
        self._last_image: Optional[Image.Image] = None

        self._show_timer: Optional[threading.Timer] = None
        self._timeout_timer: Optional[threading.Timer] = None
        self._hide_timer: Optional[threading.Timer] = None
        self._notice_timer: Optional[threading.Timer] = None

    # ---- 事件入口（线程安全，可从任意线程调用）----

    @property
    def mode(self) -> str:
        return str(getattr(Config, 'caption_mode', MODE_STATUS)).lower()

    @property
    def visible(self) -> bool:
        with self._lock:
            return self._visible

    @property
    def last_image(self) -> Optional[Image.Image]:
        with self._lock:
            return self._last_image

    @property
    def hwnd(self) -> Optional[int]:
        return self._host.hwnd if self._host is not None else None

    def _cancel_timer(self, attr: str) -> None:
        t = getattr(self, attr, None)
        if t is not None:
            t.cancel()
            setattr(self, attr, None)

    def _schedule(self, attr: str, delay_ms: int, fn) -> None:
        self._cancel_timer(attr)
        if self._destroyed:
            return
        t = threading.Timer(max(0.0, delay_ms / 1000.0), fn)
        t.daemon = True
        setattr(self, attr, t)
        t.start()

    def on_recording(self, active: bool) -> None:
        with self._lock:
            if self._destroyed or self.mode == MODE_OFF:
                return
            self._cancel_timer('_hide_timer')
            if active:
                self._recording = True
                self._processing = False
                self._interim = ''
                self._notice = ''
                self._cancel_timer('_notice_timer')
                self._cancel_timer('_timeout_timer')
                self._schedule('_show_timer', SHOW_DELAY_MS, self._show_if_still_recording)
            else:
                self._recording = False
                self._cancel_timer('_show_timer')
                if self._visible:
                    self._processing = True
                    self._render_locked()
                    self._schedule('_timeout_timer', PROCESSING_TIMEOUT_MS, self._hide)

    def on_interim(self, text: str) -> None:
        with self._lock:
            if self._destroyed or self.mode != MODE_LIVE or not (self._recording or self._processing):
                return
            self._interim = str(text or '')
            if self._visible:
                self._render_locked()

    def on_done(self) -> None:
        """结果已上屏 / 识别失败：提示条可以收起了"""
        with self._lock:
            if self._destroyed:
                return
            self._cancel_timer('_timeout_timer')
            if self._visible:
                self._schedule('_hide_timer', HIDE_DELAY_MS, self._hide)
            self._processing = False

    def on_notice(self, text: str, level: str = 'warn') -> None:
        """一行短提示（静音 / 云端忙 / 网络失败）：显示在「正在听…」同一个位置"""
        msg = str(text or '').strip()
        if not msg:
            return
        with self._lock:
            if self._destroyed:
                return
            self._cancel_timer('_hide_timer')
            self._cancel_timer('_timeout_timer')
            self._notice = msg
            self._notice_level = level if level in NOTICE_COLORS else 'warn'
            self._visible = True
            self._render_locked()
            self._schedule('_notice_timer', NOTICE_MS, self._notice_expired)

    def apply_palette(self, palette: Palette) -> None:
        """热切主题或系统强调色变化时实时同步悬浮条配色"""
        with self._lock:
            if self._destroyed:
                return
            self.palette = palette
            if self._visible:
                self._render_locked()

    # ---- 内部状态转换 ----

    def _show_if_still_recording(self) -> None:
        with self._lock:
            self._show_timer = None
            if self._destroyed or not self._recording:
                return
            self._visible = True
            self._render_locked()

    def _notice_expired(self) -> None:
        with self._lock:
            self._notice_timer = None
            self._notice = ''
            if not (self._recording or self._processing):
                self._hide_locked()

    def _hide(self) -> None:
        with self._lock:
            self._hide_locked()

    def _hide_locked(self) -> None:
        self._cancel_timer('_timeout_timer')
        self._cancel_timer('_hide_timer')
        self._cancel_timer('_notice_timer')
        self._processing = False
        self._notice = ''
        self._visible = False
        if self._host is not None:
            self._host.hide()

    def _text_locked(self) -> str:
        if self._processing:
            return self._interim + ' …' if self._interim else '识别中…'
        if self._notice:
            return self._notice
        if self.mode == MODE_LIVE and self._interim:
            return self._interim
        return '正在听…'

    def _scale_factor(self) -> float:
        if sys.platform == 'win32':
            try:
                user32, _, _ = _configure_caption_win32()
                if user32 is not None and hasattr(user32, 'GetDpiForSystem'):
                    dpi = int(user32.GetDpiForSystem() or 96)
                    if dpi > 0:
                        return dpi / 96.0
            except Exception:  # noqa: BLE001
                pass
        return 1.0

    def _render_locked(self) -> None:
        text = self._text_locked()
        notice = bool(self._notice) and not self._processing
        img = render_caption_bitmap(
            text,
            self.palette,
            notice=notice,
            notice_level=self._notice_level,
            processing=self._processing,
            scale=self._scale_factor(),
        )
        self._last_image = img
        if self._host is not None:
            self._host.present(img)

    def destroy(self) -> None:
        """取消全部定时器并释放原生 Win32 窗口与 GDI 资源（幂等）"""
        with self._lock:
            self._destroyed = True
            for attr in ('_show_timer', '_timeout_timer', '_hide_timer', '_notice_timer'):
                self._cancel_timer(attr)
            self._visible = False
            self._recording = False
            self._processing = False
            host = self._host
            self._host = None
        if host is not None:
            host.destroy()
