# coding: utf-8
"""
主题联动动态应用图标生成器（纯 Pillow 矢量渲染，零外部工具依赖）

根据当前界面风格动态渲染对应色系的高清多帧图标（任务栏 / 标题栏 / 系统托盘）：
- winui3（默认 auto / winui3-light / winui3-dark）：Fluent 蓝（#0078D4 + 白色话筒 + 浅天蓝胶囊 #CFE8FF）
- m3（m3-auto / m3-light / m3-dark）：Material 3 薰衣草紫（#6750A4 + 浅薰衣草 #EADDFF + 浅粉 #FFD8E4）
- classic（native / dark）：清爽钴蓝（#2563EB + 浅蓝 #DBEAFE）

运行期缓存到 %LOCALAPPDATA%\\CapsWriter-Online\\icons\\，绝不写入 runtime\\ 或源码目录。
"""

from __future__ import annotations

from dataclasses import dataclass
import io
import math
import os
from pathlib import Path
import struct
import threading
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageDraw

RGBA = Tuple[int, int, int, int]


@dataclass(frozen=True)
class IconScheme:
    name: str
    primary: RGBA
    on_primary: RGBA
    primary_container: RGBA
    tertiary_container: RGBA


ICON_SCHEMES: Dict[str, IconScheme] = {
    'winui3': IconScheme(
        name='winui3',
        primary=(0, 120, 212, 255),             # #0078D4 Windows 11 Fluent Blue
        on_primary=(255, 255, 255, 255),        # #FFFFFF
        primary_container=(207, 232, 255, 255), # #CFE8FF 柔和浅天蓝胶囊
        tertiary_container=(224, 242, 254, 255),# #E0F2FE 冰蓝文字横条
    ),
    'm3': IconScheme(
        name='m3',
        primary=(103, 80, 164, 255),            # #6750A4 Material 3 薰衣草紫
        on_primary=(255, 255, 255, 255),        # #FFFFFF
        primary_container=(234, 221, 255, 255), # #EADDFF
        tertiary_container=(255, 216, 228, 255),# #FFD8E4
    ),
    'classic': IconScheme(
        name='classic',
        primary=(37, 99, 235, 255),             # #2563EB 清爽钴蓝
        on_primary=(255, 255, 255, 255),        # #FFFFFF
        primary_container=(219, 234, 254, 255), # #DBEAFE
        tertiary_container=(191, 219, 254, 255),# #BFDBFE
    ),
}

ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)
_SS = 8
_CACHE_VERSION = 'v1'
_WRITE_LOCK = threading.Lock()


def resolve_icon_scheme_name(theme_mode: Optional[str] = None, design: Optional[str] = None) -> str:
    """将 gui_theme 模式或前端 design 标识映射到图标色系名（winui3 / m3 / classic）"""
    mode = str(theme_mode or '').strip().lower()
    des = str(design or '').strip().lower()
    if mode.startswith('m3-') or mode == 'm3' or des == 'm3':
        return 'm3'
    if mode in ('native', 'dark', 'classic'):
        return 'classic'
    return 'winui3'


def get_icon_scheme(scheme_name: str) -> IconScheme:
    return ICON_SCHEMES.get(scheme_name, ICON_SCHEMES['winui3'])


def icon_cache_dir() -> Path:
    base = os.environ.get('LOCALAPPDATA') or str(Path.home() / 'AppData' / 'Local')
    return Path(base) / 'CapsWriter-Online' / 'icons'


# ---------------------------------------------------------------- 纯 Pillow 矢量绘制（mic_flow）

def _line(d: ImageDraw.ImageDraw, p0, p1, width: float, fill: RGBA) -> None:
    d.line([p0, p1], fill=fill, width=round(width))
    r = width / 2
    for x, y in (p0, p1):
        d.ellipse([x - r, y - r, x + r, y + r], fill=fill)


def _arc(d: ImageDraw.ImageDraw, box, start: float, end: float, width: float, fill: RGBA) -> None:
    d.arc(box, start, end, fill=fill, width=round(width))
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    rx, ry = (box[2] - box[0]) / 2 - width / 2, (box[3] - box[1]) / 2 - width / 2
    r = width / 2
    for ang in (start, end):
        x, y = cx + rx * math.cos(math.radians(ang)), cy + ry * math.sin(math.radians(ang))
        d.ellipse([x - r, y - r, x + r, y + r], fill=fill)


def _mic_drop(size: int) -> float:
    return 5.0 if size <= 24 else 7.0


def _mic_height(size: int, k: float = 1.0) -> float:
    return (68.0 - _mic_drop(size)) * k


def _draw_mic(d: ImageDraw.ImageDraw, u: float, size: int, scheme: IconScheme, k: float = 1.0, ox: float = 0.0, top_y=None) -> None:
    small, tiny = size <= 24, size <= 16
    stroke = 9.0 if tiny else 7.5 if small else 6.0
    cap_w = 32.0 if tiny else 30.0 if small else 28.0
    gap = 3.5 if small else 5.0
    cx = (50 + ox) * u - 0.5

    hold_r = cap_w / 2 + gap + stroke / 2
    stem_len = 6.0 if tiny else 9.0
    drop = _mic_drop(size)
    top, bottom = 16.0 + drop / 2, 84.0 - drop / 2
    hold_cy = bottom - stroke / 2 - stem_len - hold_r
    cap_bottom = hold_cy + 5.0 + drop

    oy = 0.0 if top_y is None else top_y - (50 + (top - 50) * k)

    def Y(y: float) -> float:
        return 50 + (y - 50) * k + oy

    L = k * u
    d.rounded_rectangle(
        [cx - cap_w / 2 * L, Y(top) * u, cx + cap_w / 2 * L, Y(cap_bottom) * u],
        radius=cap_w / 2 * L,
        fill=scheme.primary_container,
    )
    outer = hold_r + stroke / 2
    _arc(
        d,
        [cx - outer * L, Y(hold_cy - outer) * u, cx + outer * L, Y(hold_cy + outer) * u],
        0, 180, stroke * L, scheme.on_primary,
    )
    stem_bottom = bottom - stroke / 2
    _line(d, (cx, Y(hold_cy + hold_r) * u), (cx, Y(stem_bottom) * u), stroke * L, scheme.on_primary)
    if not tiny:
        half = (11.0 if not small else 9.0) * L
        _line(d, (cx - half, Y(stem_bottom) * u), (cx + half, Y(stem_bottom) * u), stroke * L, scheme.on_primary)


def _draw_text_line(d: ImageDraw.ImageDraw, u: float, cx: float, cy: float, width: float, stroke: float, fill: RGBA) -> None:
    half = (width - stroke) / 2
    _line(d, ((cx - half) * u - 0.5, cy * u), ((cx + half) * u - 0.5, cy * u), stroke * u, fill)


def render_themed_icon(size: int, scheme_name: str = 'winui3') -> Image.Image:
    """按指定主题色系渲染 size×size 的 mic_flow 矢量图标（RGBA）"""
    scheme = get_icon_scheme(scheme_name)
    S = int(size) * _SS
    img = Image.new('RGBA', (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, S - 1, S - 1], radius=S * 0.225, fill=scheme.primary)

    u = S / 100.0
    small, tiny = size <= 24, size <= 16
    k = 0.66 if small else 0.7
    outer = 26.0 if small else 25.0
    mic_w, gap = 2 * outer * k, 7.0
    ls = 8.0 if tiny else 7.0 if small else 5.0
    widths = (24.0, 15.0) if small else (28.0, 28.0, 18.0)
    text_w = max(widths)
    left = 50 - (mic_w + gap + text_w) / 2
    ox = left + mic_w / 2 - 50
    _draw_mic(d, u, size, scheme, k=k, ox=ox, top_y=50 - _mic_height(size, k) / 2)
    pitch = 12.0 if small else 11.0
    x0 = left + mic_w + gap
    y = 50 - pitch * (len(widths) - 1) / 2
    for w in widths:
        _draw_text_line(d, u, x0 + w / 2, y, w, ls, scheme.tertiary_container)
        y += pitch

    return img.resize((int(size), int(size)), Image.Resampling.LANCZOS)


def render_tray_images(scheme_name: str = 'winui3', size: int = 64) -> Tuple[Image.Image, Image.Image]:
    """生成系统托盘用的 (空闲图标, 录音中带红点图标)"""
    idle = render_themed_icon(size, scheme_name)
    rec = idle.copy().convert('RGBA')
    w, h = rec.size
    r = max(4, w // 4)
    ImageDraw.Draw(rec).ellipse(
        [w - 2 * r - 1, h - 2 * r - 1, w - 2, h - 2],
        fill=(235, 40, 40, 255),
        outline=(255, 255, 255, 255),
        width=max(1, w // 32),
    )
    return idle, rec


def _encode_dib_entry(im: Image.Image) -> bytes:
    rgba = im.convert('RGBA')
    w, h = rgba.size
    raw = rgba.tobytes('raw', 'BGRA')
    stride = w * 4
    xor_rows = b''.join(raw[y * stride:(y + 1) * stride] for y in range(h - 1, -1, -1))
    and_row_bytes = ((w + 31) // 32) * 4
    alpha = rgba.getchannel('A').tobytes()
    and_rows = bytearray()
    for y in range(h - 1, -1, -1):
        row = bytearray(and_row_bytes)
        base = y * w
        for x in range(w):
            if alpha[base + x] == 0:
                row[x >> 3] |= (0x80 >> (x & 7))
        and_rows.extend(row)
    bih = struct.pack(
        '<IiiHHIIiiII',
        40, w, h * 2, 1, 32, 0, len(xor_rows) + len(and_rows), 0, 0, 0, 0,
    )
    return bih + xor_rows + bytes(and_rows)


def write_multi_ico(path: Path, images: List[Image.Image]) -> None:
    """将多尺寸帧写入标准多帧 ICO（<256px 写 32-bit BGRA DIB，256px 保留 PNG），采用原子写防半截文件"""
    blobs = []
    for im in images:
        w, h = im.size
        if w >= 256 or h >= 256:
            buf = io.BytesIO()
            im.convert('RGBA').save(buf, format='PNG', optimize=True)
            blobs.append(buf.getvalue())
        else:
            blobs.append(_encode_dib_entry(im))
    header = struct.pack('<HHH', 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries = b''
    for im, blob in zip(images, blobs):
        w, h = im.size
        entries += struct.pack('<BBBBHHII', w % 256, h % 256, 0, 0, 1, 32, len(blob), offset)
        offset += len(blob)

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f'.{os.getpid()}.{threading.get_ident()}.tmp')
    try:
        tmp.write_bytes(header + entries + b''.join(blobs))
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def ensure_theme_icon(scheme_name: str, *, cache_dir: Optional[Path] = None) -> Path:
    """
    返回指定主题色系的高清多帧 .ico 文件路径；
    若缓存中已存在则直接复用，否则按需生成并原子落盘到 %LOCALAPPDATA%\\CapsWriter-Online\\icons\\。
    """
    key = get_icon_scheme(scheme_name).name
    target_dir = cache_dir if cache_dir is not None else icon_cache_dir()
    target = target_dir / f'icon-{key}-{_CACHE_VERSION}.ico'
    if target.is_file() and target.stat().st_size > 1024:
        return target
    with _WRITE_LOCK:
        if target.is_file() and target.stat().st_size > 1024:
            return target
        frames = [render_themed_icon(s, key) for s in ICON_SIZES]
        write_multi_ico(target, frames)
        return target
