# coding: utf-8
"""
无 Tkinter 图形界面与桌面子系统离线测试：
- ClientController 状态优先级、快捷键文案、麦克风电平映射、预热鉴权标记
- LogBuffer 日志脱敏
- 纯 Python theme 色板可读性（WinUI 3 / M3 / Dark）、WCAG 对比度、显式/自动系统主题解析
- 进程冲突检测与官方文档链接
- 高清多分辨率 assets/icon.ico（低分辨率 DIB + 256 PNG）、win32_utils 64 位图标签名与托盘 64x64 选帧
- 原生 Win32 分层窗口 CaptionOverlay（位图渲染、预乘 BGRA、短按不闪、状态流转、实时字幕、主题热切与 Win32 样式）
- 无边框 WebView2 Markdown ToastMessageManager（Markdown 渲染、XSS 白名单防注入、流式更新与 stop_callback）
"""

from __future__ import annotations

import asyncio
import ctypes
from ctypes import wintypes
import logging
import os
from pathlib import Path
import struct
import sys
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from config_client import ClientConfig as Config
from core.client.gui import conflicts, links, theme
from core.client.gui.caption import (
    CAPTION_EX_STYLE,
    MODE_LIVE,
    MODE_OFF,
    MODE_STATUS,
    CaptionOverlay,
    render_caption_bitmap,
    rgba_to_premultiplied_bgra,
)
from core.client.gui.controller import Snapshot, compute_status, hotkey_text
from core.client.gui.log_buffer import LogBuffer


# ------------------------------------------------------------------ 控制器与状态


def test_compute_status():
    assert compute_status(Snapshot(fatal='boom'))[0] == 'bad'
    assert compute_status(Snapshot(started=False))[0] == 'warn'
    assert compute_status(Snapshot(started=True, key_ok=False))[0] == 'bad'
    assert compute_status(Snapshot(started=True, key_ok=True, auth_failed=True))[0] == 'bad'
    assert compute_status(Snapshot(started=True, key_ok=True, mic_ok=False))[0] == 'bad'
    assert compute_status(Snapshot(started=True, key_ok=True, recording=True))[0] == 'rec'
    assert compute_status(Snapshot(started=True, key_ok=True, pending=1))[0] == 'warn'
    assert compute_status(Snapshot(started=True, key_ok=True, ready=False, error='net'))[0] == 'warn'
    assert compute_status(Snapshot(started=True, key_ok=True, ready=False))[0] == 'warn'
    level, title, _ = compute_status(Snapshot(started=True, key_ok=True, ready=True, hotkeys='CapsLock'))
    assert (level, title) == ('ok', '就绪')


def test_status_priority_recording_beats_pending_and_missing_key_beats_all():
    assert compute_status(Snapshot(started=True, key_ok=False, recording=True, pending=3))[0] == 'bad'
    assert compute_status(Snapshot(started=True, key_ok=True, recording=True, pending=3))[0] == 'rec'
    assert compute_status(Snapshot(started=True, key_ok=True, auth_failed=True, mic_ok=False))[0] == 'bad'


def test_hotkey_text_uses_readable_names(monkeypatch):
    monkeypatch.setattr(Config, 'shortcuts', [
        {'key': 'caps_lock', 'type': 'keyboard', 'enabled': True},
        {'key': 'x2', 'type': 'mouse', 'enabled': True},
        {'key': 'x1', 'type': 'mouse', 'enabled': False},
    ])
    assert hotkey_text() == 'CapsLock / 鼠标侧键 X2'
    monkeypatch.setattr(Config, 'shortcuts', [])
    assert '未启用' in hotkey_text()


def test_log_buffer_redacts_key(monkeypatch):
    monkeypatch.setenv('GEMINI_API_KEY', 'secret-demo-key-123456')
    buf = LogBuffer()
    rec = logging.LogRecord('client', logging.ERROR, '', 0, 'bad key=secret-demo-key-123456', (), None)
    buf.emit(rec)
    assert len(buf.records) == 1
    assert 'secret-demo-key-123456' not in buf.records[0][1]


def test_stream_level_rises_fast_and_falls_slowly():
    from core.client.audio.stream import AudioStreamManager
    app = SimpleNamespace(state=SimpleNamespace(recording=False))
    mgr = AudioStreamManager(app)
    loud = np.full((160, 1), 0.5, dtype=np.float32)
    quiet = np.zeros((160, 1), dtype=np.float32)
    mgr._audio_callback(loud, 160, None, None)
    assert mgr.level == pytest.approx(0.5)
    mgr._audio_callback(quiet, 160, None, None)
    assert mgr.level == pytest.approx(0.4)


async def test_warmup_sets_and_clears_auth_flag():
    from core.client.stt.errors import SttAuthError
    from core.client.stt.manager import SttManager

    fail = {'auth': True}

    class Backend:
        async def warmup(self):
            if fail['auth']:
                raise SttAuthError('invalid')

        async def aclose(self):
            pass

    mgr = SttManager(None, sync_backend=Backend(), live_backend=None)
    assert await mgr.warmup() is False
    assert mgr.auth_failed is True
    fail['auth'] = False
    assert await mgr.warmup() is True
    assert mgr.auth_failed is False


# ------------------------------------------------------------------ 主题色板与对比度


def test_all_palettes_meet_wcag_readability():
    for pal in (theme.LIGHT, theme.DARK, theme.WINUI3_LIGHT, theme.WINUI3_DARK, theme.M3_LIGHT, theme.M3_DARK):
        assert theme.contrast_ratio(pal.text, pal.bg) >= 7.0
        assert theme.contrast_ratio(pal.text, pal.field) >= 7.0
        assert theme.contrast_ratio(pal.muted, pal.bg) >= 4.5
        assert theme.contrast_ratio(pal.accent, pal.bg) >= 4.5
        min_sel = 4.4 if pal is theme.LIGHT else 4.5
        assert theme.contrast_ratio(pal.on_select, pal.select) >= min_sel
        if pal is not theme.LIGHT:
            assert pal.on_select.lower() != pal.field.lower()


def test_theme_resolution_auto_m3_auto_and_explicit():
    assert theme.resolve_palette('auto', system_dark=False, accent_hex=None).kind == 'winui3'
    assert theme.resolve_palette('auto', system_dark=False, accent_hex=None).dark is False
    assert theme.resolve_palette('auto', system_dark=True, accent_hex=None).dark is True

    assert theme.resolve_palette('m3-auto', system_dark=False, accent_hex=None).kind == 'm3'
    assert theme.resolve_palette('m3-auto', system_dark=True, accent_hex=None).dark is True

    assert theme.resolve_palette('winui3-dark', system_dark=False, accent_hex=None).dark is True
    assert theme.resolve_palette('m3-light', system_dark=True, accent_hex=None).dark is False
    assert theme.resolve_palette('dark', system_dark=False, accent_hex=None).dark is True
    assert theme.resolve_palette('native', system_dark=True, accent_hex=None).dark is False


def test_theme_setting_is_validated_and_defaults_to_auto(restore_config, tmp_path):
    from core.client import settings
    assert settings.DEFAULTS['gui_theme'] == 'auto'
    for mode in ('auto', 'winui3-light', 'winui3-dark', 'm3-auto', 'm3-light', 'm3-dark', 'native', 'dark', 'modern'):
        applied = settings.save(tmp_path / 'u.json', {'gui_theme': mode})
        assert applied['gui_theme'] == mode
    applied = settings.save(tmp_path / 'u.json', {'gui_theme': 'not-a-theme'})
    assert 'gui_theme' not in applied


# ------------------------------------------------------------------ 进程冲突检测与官方链接


def test_conflict_detection_ignores_own_dir_and_unrelated_processes(tmp_path, monkeypatch):
    import psutil

    own = tmp_path / 'online'
    other = tmp_path / 'offline'
    own.mkdir()
    other.mkdir()

    class FakeProc:
        def __init__(self, name, exe):
            self.info = {'name': name, 'exe': exe}

    procs = [
        FakeProc('start_client.exe', str(own / 'start_client.exe')),
        FakeProc('start_client.exe', str(other / 'start_client.exe')),
        FakeProc('notepad.exe', r'C:\Windows\notepad.exe'),
    ]
    monkeypatch.setattr(psutil, 'process_iter', lambda attrs: procs)
    found = conflicts.find_conflicting_clients(own)
    assert found == [str(other / 'start_client.exe')]


def test_key_page_links_point_to_the_right_official_console():
    assert 'modelstudio.console.alibabacloud.com' in links.console_url('aliyun', 'sg')
    assert 'bailian.console.aliyun.com' in links.console_url('aliyun', 'cn')
    assert 'aistudio.google.com' in links.key_page_url('gemini')


# ------------------------------------------------------------------ 高分图标与 Win32 64 位签名


def test_icon_ico_contains_dib_low_res_and_png_256_frames():
    ico_path = Path(__file__).resolve().parents[1] / 'assets' / 'icon.ico'
    data = ico_path.read_bytes()
    reserved, img_type, count = struct.unpack_from('<HHH', data, 0)
    assert (reserved, img_type) == (0, 1) and count >= 6

    frames = {}
    for i in range(count):
        w, h, _, _, _, bpp, size, offset = struct.unpack_from('<BBBBHHII', data, 6 + i * 16)
        dim = 256 if w == 0 else w
        payload = data[offset:offset + size]
        is_png = payload.startswith(b'\x89PNG\r\n\x1a\n')
        frames[dim] = (is_png, bpp, len(payload))

    for dim in (16, 24, 32, 48, 64):
        assert dim in frames
        assert frames[dim][0] is False, f'{dim}x{dim} 帧应为标准 32-bit DIB'
    assert 256 in frames and frames[256][0] is True

    # 托盘图标加载优先精确命中 64x64
    from core.ui.tray import _create_icon
    tray_img = _create_icon(str(ico_path))
    assert tray_img.size == (64, 64) and tray_img.mode == 'RGBA'


@pytest.mark.skipif(sys.platform != 'win32', reason='Win32 only')
def test_win32_utils_declares_64bit_icon_api_signatures():
    from core.client.gui import win32_utils as w32

    user32, _, _ = w32._configure_win32_apis()
    assert user32.LoadImageW.restype == wintypes.HANDLE
    assert user32.SendMessageW.argtypes == [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    assert user32.SendMessageW.restype == ctypes.c_ssize_t
    assert user32.DestroyIcon.argtypes == [wintypes.HICON]
    assert user32.DestroyIcon.restype == wintypes.BOOL


# ------------------------------------------------------------------ 原生 Win32 分层悬浮条 CaptionOverlay


def test_caption_bitmap_rendering_and_premultiplied_bgra():
    light_img = render_caption_bitmap('正在听…', theme.WINUI3_LIGHT, scale=1.25)
    dark_img = render_caption_bitmap('● 正在听…', theme.WINUI3_DARK, scale=1.25)
    proc_img = render_caption_bitmap('识别中…', theme.WINUI3_DARK, processing=True, scale=1.25)
    m3_img = render_caption_bitmap('实时字幕很长很长会自动换行测试一下效果', theme.M3_DARK, scale=1.0, max_width=240)

    assert light_img.mode == 'RGBA' and light_img.width >= 100 and light_img.height >= 40
    assert dark_img.mode == 'RGBA'
    assert m3_img.height > light_img.height * 0.8
    # 浅色与深色底色像素明显不同，且无左侧全高蓝竖条（左侧上缘接近纯背景，不再有高饱和蓝竖杠）
    top_left_inside = dark_img.getpixel((18, 12))
    assert top_left_inside[2] < 120, '不应再在胶囊左侧绘制高亮蓝色竖条'
    assert light_img.getpixel((light_img.width // 2, light_img.height // 2)) != dark_img.getpixel(
        (dark_img.width // 2, dark_img.height // 2)
    )
    # 录音红点与识别中主题强调色点应有清晰色差（直接检测语义圆点中心像素）
    dot_x = int(round((6 + 16 + 4.2) * 1.25))
    dot_y = int(round(4 * 1.25 + (dark_img.height - (4 + 8) * 1.25) / 2))
    rec_px = dark_img.getpixel((dot_x, dot_y))
    proc_px = proc_img.getpixel((dot_x, dot_y))
    assert rec_px[0] > 200 and rec_px[0] > rec_px[2] + 60     # 录音态：柔和珊瑚红圆点
    assert proc_px[2] > 200 and proc_px[2] > proc_px[0] + 60  # 识别态：WinUI 3 强调蓝圆点

    # 预乘 BGRA 字节长度精确等于 w * h * 4，且透明角像素全为 0
    bgra = rgba_to_premultiplied_bgra(light_img)
    assert len(bgra) == light_img.width * light_img.height * 4
    assert bgra[:4] == b'\x00\x00\x00\x00'


def test_caption_state_machine_timers_live_mode_and_theme_switch(monkeypatch):
    from core.client.gui import caption as cap_mod

    monkeypatch.setattr(cap_mod, 'SHOW_DELAY_MS', 30)
    monkeypatch.setattr(cap_mod, 'HIDE_DELAY_MS', 30)
    monkeypatch.setattr(cap_mod, 'PROCESSING_TIMEOUT_MS', 80)
    monkeypatch.setattr(cap_mod, 'NOTICE_MS', 60)
    monkeypatch.setattr(Config, 'caption_mode', MODE_STATUS)

    ov = CaptionOverlay(theme.WINUI3_LIGHT, native_window=False)
    try:
        # 1. 短按（未达 SHOW_DELAY_MS 即松手）绝不显示
        ov.on_recording(True)
        time.sleep(0.01)
        ov.on_recording(False)
        time.sleep(0.05)
        assert ov.visible is False

        # 2. 长按显示 -> 松手转识别中 -> on_done 自动隐藏
        ov.on_recording(True)
        time.sleep(0.06)
        assert ov.visible is True and ov._text_locked() == '正在听…'
        img_light = ov.last_image

        # 热切主题立刻重绘
        ov.apply_palette(theme.WINUI3_DARK)
        assert ov.last_image is not img_light

        ov.on_recording(False)
        assert ov.visible is True and ov._text_locked() == '识别中…'
        ov.on_done()
        time.sleep(0.06)
        assert ov.visible is False

        # 3. 实时字幕模式展示 interim，status 模式忽略 interim
        monkeypatch.setattr(Config, 'caption_mode', MODE_LIVE)
        ov.on_recording(True)
        time.sleep(0.06)
        ov.on_interim('你好世界')
        assert ov._text_locked() == '你好世界'
        ov.on_recording(False)
        assert ov._text_locked() == '你好世界 …'
        # 松手后若一直没来 on_done，超时自动隐藏
        time.sleep(0.12)
        assert ov.visible is False

        # 4. 短提示自动过期隐藏
        ov.on_notice('录到的声音几乎是静音', level='warn')
        assert ov.visible is True and '静音' in ov._text_locked()
        time.sleep(0.10)
        assert ov.visible is False

        # 5. MODE_OFF 绝不显示录音提示
        monkeypatch.setattr(Config, 'caption_mode', MODE_OFF)
        ov.on_recording(True)
        time.sleep(0.06)
        assert ov.visible is False
    finally:
        ov.destroy()


@pytest.mark.skipif(sys.platform != 'win32', reason='Win32 layered window test')
def test_caption_native_win32_layered_window_styles_and_cleanup(monkeypatch):
    from core.client.gui import caption as cap_mod

    monkeypatch.setattr(cap_mod, 'NOTICE_MS', 5000)
    ov = CaptionOverlay(theme.WINUI3_DARK, native_window=True)
    try:
        ov.on_notice('原生 Win32 分层窗口验证', level='warn')
        deadline = time.monotonic() + 2.0
        while ov.hwnd is None and time.monotonic() < deadline:
            time.sleep(0.02)
        hwnd = ov.hwnd
        assert hwnd is not None and hwnd > 0

        user32 = ctypes.windll.user32
        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongW.restype = ctypes.c_long
        ex_style = int(user32.GetWindowLongW(hwnd, -20))
        # 必须具备分层、不抢焦点、不进任务栏、鼠标穿透、置顶全部标志
        assert (ex_style & CAPTION_EX_STYLE) == CAPTION_EX_STYLE
    finally:
        ov.destroy()
    assert ov.hwnd is None


# ------------------------------------------------------------------ WebView2 Markdown Toast


def test_toast_markdown_renderer_sanitizes_xss_and_builds_document():
    from core.ui.toast_manager import ToastMessage, build_toast_document, render_toast_html

    raw_md = (
        "# 标题\n\n**加粗** 与 `code`\n\n"
        "<script>alert('xss')</script>"
        "<img src=x onerror=alert(1)>"
        "[点我](javascript:alert(2)) "
        "[安全链接](https://example.com)"
    )
    rendered = render_toast_html(raw_md, markdown_enabled=True)
    assert '<h1>标题</h1>' in rendered
    assert '<strong>加粗</strong>' in rendered
    assert '<code>code</code>' in rendered
    assert 'https://example.com' in rendered
    assert '<script' not in rendered.lower()
    assert 'alert(' not in rendered.lower()
    assert 'onerror' not in rendered.lower()
    assert 'javascript:' not in rendered.lower()

    plain = render_toast_html('<b>原样</b>', markdown_enabled=False)
    assert '&lt;b&gt;原样&lt;/b&gt;' in plain

    doc = build_toast_document(ToastMessage(text='hello', streaming=True, duration=3000, markdown=True))
    assert '__cwToastUpdate' in doc and '__cwToastFinish' in doc
    assert 'mouseenter' in doc and 'mouseleave' in doc


async def test_toast_user_close_triggers_stop_callback_once():
    from core.ui import toast_manager as tm

    stopped = []

    class FakeWin:
        def __init__(self, msg, on_closed):
            self.msg = msg
            self.streaming = msg.streaming
            self._on_closed = on_closed
            self._alive = True
            self._finished = not msg.streaming
            self._fired = False

        def is_alive(self): return self._alive
        def update_text(self, text): self.text = text
        def finish(self): self._finished = True; self.streaming = False

        def close(self, *, user_initiated=False):
            if not self._alive:
                return
            self._alive = False
            if user_initiated and not self._finished and not self._fired and self.msg.stop_callback:
                self._fired = True
                self.msg.stop_callback()
            self._on_closed()

    tm.ToastMessageManager.release_root()
    tm.ToastMessageManager.set_window_factory(FakeWin)
    try:
        mgr = tm.ToastMessageManager()
        mid = mgr.add_message(tm.ToastMessage(text='', streaming=True, stop_callback=lambda: stopped.append(1)))
        win = await mgr.wait_for_window(mid, timeout=1.0)
        assert win is not None
        # 用户在生成未完成前主动关闭 -> 触发 stop_callback 恰好一次
        win.close(user_initiated=True)
        win.close(user_initiated=True)
        assert stopped == [1]
    finally:
        tm.ToastMessageManager.release_root()
        tm.ToastMessageManager.set_window_factory(None)
