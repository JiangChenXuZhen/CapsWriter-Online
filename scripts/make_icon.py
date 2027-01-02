# coding: utf-8
"""
生成应用图标 assets/icon.ico（Material 3 风格）和预览图

    python scripts/make_icon.py                  # 按 DEFAULT_GLYPH 重新生成 assets/icon.ico、icon.png、icon_preview.png
    python scripts/make_icon.py mic_text         # 指定图案：mic 话筒（默认，居中对称）/ mic_text 话筒+下方文字 / mic_flow 话筒+右侧文字 /
                                                 #           mic_caret 胶囊里带文字光标 / bars 声波条 / bubble 语音气泡 / caps 大写锁定键 / caret 文字光标
    python scripts/make_icon.py --candidates     # 只出一张候选对比图 assets/icon_candidates.png，不改 icon.ico（可再跟图案名指定对比哪几个）

设计：M3 基线色板的「主色」圆角方块做底，图案用主色容器（浅薰衣草）、三级容器（浅粉）和白色，纯扁平、无渐变，
和旧版的黑底红字 Cw 完全不同。每个尺寸单独按矢量重画（不是缩放大图），小尺寸会加粗笔画、减少细节，保证 16 像素下也认得出。
"""

from __future__ import annotations

import io
import math
import struct
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]

# 默认主题色板：WinUI 3（Fluent 2）蓝色；支持 --scheme m3 / classic 切换其他色板
SCHEMES = {
    'winui3': (
        (0, 120, 212, 255),             # #0078D4 Fluent 蓝主底色
        (255, 255, 255, 255),           # #FFFFFF 白色线条
        (207, 232, 255, 255),           # #CFE8FF 浅天蓝话筒胶囊
        (224, 242, 254, 255),           # #E0F2FE 冰蓝文字横条
    ),
    'm3': (
        (103, 80, 164, 255),            # #6750A4 Material 3 薰衣草紫
        (255, 255, 255, 255),           # #FFFFFF
        (234, 221, 255, 255),           # #EADDFF
        (255, 216, 228, 255),           # #FFD8E4
    ),
    'classic': (
        (37, 99, 235, 255),             # #2563EB 钴蓝
        (255, 255, 255, 255),           # #FFFFFF
        (219, 234, 254, 255),           # #DBEAFE
        (191, 219, 254, 255),           # #BFDBFE
    ),
}
DEFAULT_SCHEME = 'winui3'
PRIMARY, ON_PRIMARY, PRIMARY_CONTAINER, TERTIARY_CONTAINER = SCHEMES[DEFAULT_SCHEME]

SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)
SS = 8                                      # 超采样倍数
DEFAULT_GLYPH = 'mic_flow'


# ---------------------------------------------------------------- 画图小工具

def _line(d, p0, p1, width: float, fill) -> None:
    """带圆头的线段"""
    d.line([p0, p1], fill=fill, width=round(width))
    r = width / 2
    for x, y in (p0, p1):
        d.ellipse([x - r, y - r, x + r, y + r], fill=fill)


def _arc(d, box, start: float, end: float, width: float, fill) -> None:
    """带圆头的圆弧（角度按 PIL 的约定：0 度在 3 点钟方向，顺时针）"""
    d.arc(box, start, end, fill=fill, width=round(width))
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    rx, ry = (box[2] - box[0]) / 2 - width / 2, (box[3] - box[1]) / 2 - width / 2
    r = width / 2
    for ang in (start, end):
        x, y = cx + rx * math.cos(math.radians(ang)), cy + ry * math.sin(math.radians(ang))
        d.ellipse([x - r, y - r, x + r, y + r], fill=fill)


def _bar(d, cx: float, cy: float, w: float, h: float, fill) -> None:
    """以 (cx, cy) 为中心的竖直胶囊"""
    d.rounded_rectangle([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2], radius=w / 2, fill=fill)


def _rounded_polygon(d, pts, width: float, fill) -> None:
    """圆角多边形：填充后再沿边描一圈圆头线，把尖角磨圆"""
    d.polygon(pts, fill=fill)
    for a, b in zip(pts, pts[1:] + pts[:1]):
        _line(d, a, b, width, fill)


# ---------------------------------------------------------------- 各个图案（设计坐标 100×100）

def _mic_drop(size):
    """胶囊相对支架往下沉多少：让支架两臂把胶囊下半截抱得更深"""
    return 5.0 if size <= 24 else 7.0


def _mic_height(size, k=1.0):
    """话筒（胶囊顶到立柱底）的高度，设计坐标"""
    return (68.0 - _mic_drop(size)) * k


def _mic(d, u, size, k=1.0, ox=0.0, top_y=None, base=True):
    """
    话筒：胶囊 + 拾音支架 + 底座。中轴线在 x = 50 + ox，左右严格对称。
    k 是整体缩放；top_y 给定时让话筒上边缘落在这个高度，否则上下居中（占 y=16..84）。
    返回胶囊的位置，给要在胶囊里加东西的变体用。
    """
    small, tiny = size <= 24, size <= 16
    stroke = 9.0 if tiny else 7.5 if small else 6.0
    cap_w = 32.0 if tiny else 30.0 if small else 28.0
    gap = 3.5 if small else 5.0                      # 胶囊和支架之间的缝
    cx = (50 + ox) * u - 0.5                         # 中轴线（PIL 的坐标含右端点，要减半个超采样格才真正居中）

    hold_r = cap_w / 2 + gap + stroke / 2            # 支架圆弧的中心线半径
    stem_len = 6.0 if tiny else 9.0
    drop = _mic_drop(size)
    top, bottom = 16.0 + drop / 2, 84.0 - drop / 2   # 局部坐标里的上下边缘：胶囊下沉后上边缘降了 drop，整体再上提半个 drop，仍关于 y=50 对称
    hold_cy = bottom - stroke / 2 - stem_len - hold_r    # 支架圆心
    cap_bottom = hold_cy + 5.0 + drop                # 胶囊长度不变，相对支架下移 drop

    oy = 0.0 if top_y is None else top_y - (50 + (top - 50) * k)

    def Y(y):                                        # 局部坐标 → 设计坐标（缩放 k 以 y=50 为中心，再平移 oy）
        return 50 + (y - 50) * k + oy

    L = k * u
    d.rounded_rectangle([cx - cap_w / 2 * L, Y(top) * u, cx + cap_w / 2 * L, Y(cap_bottom) * u],
                        radius=cap_w / 2 * L, fill=PRIMARY_CONTAINER)
    outer = hold_r + stroke / 2                      # _arc 的 box 是外缘，笔画向内画
    _arc(d, [cx - outer * L, Y(hold_cy - outer) * u, cx + outer * L, Y(hold_cy + outer) * u], 0, 180, stroke * L, ON_PRIMARY)
    stem_bottom = bottom - stroke / 2
    _line(d, (cx, Y(hold_cy + hold_r) * u), (cx, Y(stem_bottom) * u), stroke * L, ON_PRIMARY)
    if base and not tiny:
        half = (11.0 if not small else 9.0) * L
        _line(d, (cx - half, Y(stem_bottom) * u), (cx + half, Y(stem_bottom) * u), stroke * L, ON_PRIMARY)
    return {'cx': 50 + ox, 'cap_top': Y(top), 'cap_bottom': Y(cap_bottom), 'cap_w': cap_w * k, 'outer': outer * k}


def _text_line(d, u, cx, cy, width, stroke, fill):
    """一行「文字」：水平圆头线，总长 width（含圆头），中心 (cx, cy)，设计坐标"""
    half = (width - stroke) / 2
    _line(d, ((cx - half) * u - 0.5, cy * u), ((cx + half) * u - 0.5, cy * u), stroke * u, fill)


def glyph_mic(d, u, size):
    """话筒（默认）：居中、上下居中、左右对称，没有文字元素"""
    _mic(d, u, size)


def glyph_mic_text(d, u, size):
    """话筒 + 底下两行居中的「文字」：话筒立在一小段话上，说的话变成文字"""
    small, tiny = size <= 24, size <= 16
    k = 0.8 if small else 0.74
    ls = 8.0 if tiny else 7.0 if small else 5.0               # 文字行的粗细
    pitch = 11.0
    widths = (44.0,) if small else (46.0, 30.0)
    gap = 5.0 if small else 6.0
    lines_h = ls + pitch * (len(widths) - 1)
    total = _mic_height(size, k) + gap + lines_h
    start = 50 - total / 2
    _mic(d, u, size, k=k, top_y=start, base=False)
    y = start + _mic_height(size, k) + gap + ls / 2
    for w in widths:
        _text_line(d, u, 50, y, w, ls, TERTIARY_CONTAINER)
        y += pitch


def glyph_mic_flow(d, u, size):
    """话筒在左、右边三行「文字」：左边说，右边出字；整组左右居中"""
    small, tiny = size <= 24, size <= 16
    k = 0.66 if small else 0.7
    outer = 26.0 if small else 25.0                           # 话筒局部半宽（支架外缘），和 _mic 里一致
    mic_w, gap = 2 * outer * k, 7.0
    ls = 8.0 if tiny else 7.0 if small else 5.0
    widths = (24.0, 15.0) if small else (28.0, 28.0, 18.0)
    text_w = max(widths)
    left = 50 - (mic_w + gap + text_w) / 2
    ox = left + mic_w / 2 - 50
    _mic(d, u, size, k=k, ox=ox, top_y=50 - _mic_height(size, k) / 2)
    pitch = 12.0 if small else 11.0
    x0 = left + mic_w + gap
    y = 50 - pitch * (len(widths) - 1) / 2
    for w in widths:
        _text_line(d, u, x0 + w / 2, y, w, ls, TERTIARY_CONTAINER)
        y += pitch


def glyph_mic_caret(d, u, size):
    """话筒的胶囊里放一个「文字光标」：按住说话 = 光标处出字。话筒位置和默认版完全一样"""
    geo = _mic(d, u, size)
    if size < 32:
        return
    cx = geo['cx'] * u - 0.5
    cy = (geo['cap_top'] + geo['cap_bottom']) / 2
    half_h, serif, stroke = 10.5, 5.0, 3.6
    _line(d, (cx, (cy - half_h) * u), (cx, (cy + half_h) * u), stroke * u, PRIMARY)
    for yy in (cy - half_h, cy + half_h):
        _line(d, (cx - serif * u, yy * u), (cx + serif * u, yy * u), stroke * u, PRIMARY)


def glyph_bars(d, u, size):
    """声波条（M3 的 graphic_eq）：几根高低不一的圆头竖条，中间最高，颜色由外向内渐亮"""
    if size <= 24:
        heights, colors, w, gap = (44, 78, 44), (PRIMARY_CONTAINER, ON_PRIMARY, PRIMARY_CONTAINER), 17, 8
    else:
        heights = (30, 54, 80, 50, 28)
        colors = (TERTIARY_CONTAINER, PRIMARY_CONTAINER, ON_PRIMARY, PRIMARY_CONTAINER, TERTIARY_CONTAINER)
        w, gap = 11, 5.5
    total = len(heights) * w + (len(heights) - 1) * gap
    x = 50 - total / 2 + w / 2
    for h, c in zip(heights, colors):
        _bar(d, x * u, 50 * u, w * u, h * u, c)
        x += w + gap


def glyph_bubble(d, u, size):
    """语音气泡：浅色对话气泡里一组主色声波条"""
    small = size <= 24
    d.rounded_rectangle([14 * u, 18 * u, 86 * u, 70 * u], radius=(14 if small else 18) * u, fill=PRIMARY_CONTAINER)
    d.polygon([(26 * u, 64 * u), (26 * u, 86 * u), (48 * u, 66 * u)], fill=PRIMARY_CONTAINER)
    _line(d, (26 * u, 70 * u), (26 * u, 82 * u), 6 * u, PRIMARY_CONTAINER)       # 把尾巴尖磨圆一点
    if small:
        heights, w, gap = (18, 32, 18), 11, 7
    else:
        heights, w, gap = (16, 28, 38, 24), 8, 5.5
    total = len(heights) * w + (len(heights) - 1) * gap
    x = 50 - total / 2 + w / 2
    for h in heights:
        _bar(d, x * u, 44 * u, w * u, h * u, PRIMARY)
        x += w + gap


def glyph_caps(d, u, size):
    """大写锁定键 ⇪：圆角上箭头 + 下面一条横杠（按住 CapsLock 说话）"""
    small = size <= 24
    pts = [(50 * u, 13 * u), (82 * u, 46 * u), (64 * u, 46 * u), (64 * u, 66 * u),
           (36 * u, 66 * u), (36 * u, 46 * u), (18 * u, 46 * u)]
    _rounded_polygon(d, pts, (8 if small else 7) * u, ON_PRIMARY)
    d.rounded_rectangle([36 * u, 76 * u, 64 * u, 86 * u], radius=5 * u, fill=TERTIARY_CONTAINER)


def glyph_caret(d, u, size):
    """文字光标 I 形 + 向右扩散的声波：说出来的话落在光标处"""
    small, tiny = size <= 24, size <= 16
    stroke = (11 if tiny else 9 if small else 7) * u
    x = 33 * u
    _line(d, (x, 22 * u), (x, 78 * u), stroke, ON_PRIMARY)
    serif = (9 if small else 10) * u
    _line(d, (x - serif, 22 * u), (x + serif, 22 * u), stroke, ON_PRIMARY)
    _line(d, (x - serif, 78 * u), (x + serif, 78 * u), stroke, ON_PRIMARY)
    radii = (16, 30) if small else (14, 26, 38)
    colors = (PRIMARY_CONTAINER, PRIMARY_CONTAINER, TERTIARY_CONTAINER) if not small else (PRIMARY_CONTAINER, TERTIARY_CONTAINER)
    for rad, col in zip(radii, colors):
        box = [44 * u - rad * u, 50 * u - rad * u, 44 * u + rad * u, 50 * u + rad * u]
        _arc(d, box, -42, 42, (6.5 if small else 5.2) * u, col)


GLYPHS = {'mic': glyph_mic, 'mic_text': glyph_mic_text, 'mic_flow': glyph_mic_flow, 'mic_caret': glyph_mic_caret,
          'bars': glyph_bars, 'bubble': glyph_bubble, 'caps': glyph_caps, 'caret': glyph_caret}
CANDIDATES = ('mic', 'mic_text', 'mic_flow', 'mic_caret')       # --candidates 默认对比的几个


# ---------------------------------------------------------------- 渲染 / 输出

def render(size: int, glyph: str = DEFAULT_GLYPH) -> Image.Image:
    """画一个 size×size 的图标（RGBA）"""
    S = size * SS
    img = Image.new('RGBA', (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, S - 1, S - 1], radius=S * 0.225, fill=PRIMARY)       # 底：圆角方块（圆角约 22%）
    GLYPHS[glyph](d, S / 100.0, size)
    return img.resize((size, size), Image.Resampling.LANCZOS)


def _encode_dib_entry(im: Image.Image) -> bytes:
    """将 <256px 图像编码为标准 32-bit BGRA DIB（BITMAPINFOHEADER + 底向上 XOR + 1-bit AND mask）"""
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


def write_ico(path: Path, images: list[Image.Image]) -> None:
    """
    写 ICO：每个尺寸一张独立渲染的图。
    256px 及以上保留 PNG 压缩；256px 以下写标准 32-bit BGRA DIB（含 AND mask），
    确保 Windows Shell、LoadImageW 与 Tk 8.6 iconbitmap 均能精确命中对应 DPI 帧而不退化拉伸 16px。
    """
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
    path.write_bytes(header + entries + b''.join(blobs))


def _with_red_dot(img: Image.Image) -> Image.Image:
    """托盘录音时的样子：右下角红点（和 core/client/gui/tray.py 里的画法一致）"""
    s = img.size[0]
    out = img.copy()
    r = max(4, s // 4)
    ImageDraw.Draw(out).ellipse([s - 2 * r - 1, s - 2 * r - 1, s - 2, s - 2], fill=(235, 40, 40, 255),
                                outline=(255, 255, 255, 255), width=max(1, s // 32))
    return out


def preview(images: dict[int, Image.Image]) -> Image.Image:
    """浅色 / 深色背景上的预览图，含托盘录音时带红点的 16 / 32 像素版本"""
    pad = 24
    shown = (16, 24, 32, 48, 64, 128, 256)
    width = sum(shown) + pad * (len(shown) + 1)
    sheet = Image.new('RGBA', (width, 600), (255, 255, 255, 255))
    for row, bg in enumerate(((246, 242, 250, 255), (32, 31, 36, 255))):
        ImageDraw.Draw(sheet).rectangle([0, row * 300, width, row * 300 + 300], fill=bg)
        x = pad
        for s in shown:
            sheet.alpha_composite(images[s], (x, row * 300 + 20 + (256 - s) // 2))
            x += s + pad
        for j, s in enumerate((16, 32)):
            sheet.alpha_composite(_with_red_dot(images[s]), (pad + j * 60, row * 300 + 250))
    return sheet.convert('RGB')


def candidates_sheet(names=CANDIDATES) -> Image.Image:
    """图案并排：每个 160 像素大图 + 48 / 32 / 16 像素小图 + 托盘红点版，浅色底"""
    names = list(names)
    cell_w, h = 230, 330
    sheet = Image.new('RGB', (cell_w * len(names) + 20, h), (246, 242, 250))
    d = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype(r'C:\Windows\Fonts\segoeuib.ttf', 26)
    except OSError:
        font = ImageFont.load_default()
    for i, name in enumerate(names):
        x0 = 20 + i * cell_w
        sheet_rgba = sheet.convert('RGBA')
        sheet_rgba.alpha_composite(render(160, name), (x0, 50))
        x = x0
        for s in (48, 32, 16):
            sheet_rgba.alpha_composite(render(s, name), (x, 240))
            x += s + 14
        sheet_rgba.alpha_composite(_with_red_dot(render(32, name)), (x + 6, 240))
        sheet.paste(sheet_rgba.convert('RGB'))
        d = ImageDraw.Draw(sheet)
        d.text((x0, 8), f'{chr(65 + i)}  {name}', fill=(60, 50, 90), font=font)
    return sheet


def main(argv: list[str]) -> None:
    global PRIMARY, ON_PRIMARY, PRIMARY_CONTAINER, TERTIARY_CONTAINER
    scheme = DEFAULT_SCHEME
    if '--scheme' in argv:
        idx = argv.index('--scheme')
        if idx + 1 < len(argv) and argv[idx + 1] in SCHEMES:
            scheme = argv[idx + 1]
    PRIMARY, ON_PRIMARY, PRIMARY_CONTAINER, TERTIARY_CONTAINER = SCHEMES[scheme]
    assets = ROOT / 'assets'
    if '--candidates' in argv:
        names = [a for a in argv if a in GLYPHS] or CANDIDATES
        candidates_sheet(names).save(assets / 'icon_candidates.png', optimize=True)
        print('已生成', assets / 'icon_candidates.png')
        return
    glyph = next((a for a in argv if a in GLYPHS), DEFAULT_GLYPH)
    images = {s: render(s, glyph) for s in SIZES}
    write_ico(assets / 'icon.ico', [images[s] for s in SIZES])
    images[256].save(assets / 'icon.png', optimize=True)
    preview(images).save(assets / 'icon_preview.png', optimize=True)
    print('已生成', assets / 'icon.ico', '色系', scheme, '图案', glyph, '尺寸', SIZES)


if __name__ == '__main__':
    main(sys.argv[1:])
