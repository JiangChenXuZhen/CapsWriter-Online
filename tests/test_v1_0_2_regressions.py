# coding: utf-8
"""
v1.0.2 离线回归测试（纯逻辑与 Win32 API 契约；GUI 滚轮与悬浮条联动测试位于 tests/test_gui.py）：
1. Windows DWM 动态取色（ABGR->RGB）、WCAG AA 对比度钳制与回退
2. 默认 paste=True 与 Win32 SendInput 64 位安全批量 Unicode 注入及回退
3. 阿里云百炼 qwen-audio-4-asr-streaming 协议参数、心跳忽略与按模型估算单价
"""

from __future__ import annotations

import ctypes
import sys

import pytest


def test_windows_accent_abgr_to_rgb_and_wcag_clamping(monkeypatch):
    from core.client.gui import theme, win32_utils

    class FakeKey:
        def __enter__(self): return self
        def __exit__(self, *a): return False

    if sys.platform == 'win32':
        import winreg
        monkeypatch.setattr(winreg, 'OpenKey', lambda *a, **k: FakeKey())
        monkeypatch.setattr(winreg, 'QueryValueEx', lambda *a, **k: (0xFFD47800, 4))
        assert win32_utils.get_windows_accent_color() == '#0078d4'

        monkeypatch.setattr(winreg, 'QueryValueEx', lambda *a, **k: (_ for _ in ()).throw(OSError('no key')))
        assert win32_utils.get_windows_accent_color() is None

    for dark in (False, True):
        base_w = theme.WINUI3_DARK if dark else theme.WINUI3_LIGHT
        base_m = theme.M3_DARK if dark else theme.M3_LIGHT
        assert theme.derive_winui3_colors(dark, None)[0] == base_w
        assert theme.derive_winui3_colors(dark, 'not-a-color')[0] == base_w
        assert theme.derive_m3_colors(dark, None)[0] == base_m

    samples = ('#ffff00', '#ffffff', '#000000', '#0078d4', '#e81123', '#107c10', '#c30052', '#808080')
    for dark in (False, True):
        for raw in samples:
            p, ui = theme.derive_winui3_colors(dark, raw)
            assert p.on_select.lower() != p.field.lower()
            assert theme.contrast_ratio(p.accent, p.bg) >= 4.5
            assert theme.contrast_ratio(ui['on_primary'], ui['accent']) >= 4.5
            assert theme.contrast_ratio(ui['on_primary'], ui['accent_hover']) >= 4.5
            assert theme.contrast_ratio(ui['on_primary'], ui['accent_pressed']) >= 4.5
            assert theme.contrast_ratio(p.on_select, p.select) >= 4.5

            mp, mui = theme.derive_m3_colors(dark, raw)
            assert mp.on_select.lower() != mp.field.lower()
            assert theme.contrast_ratio(mp.accent, mp.bg) >= 4.5
            assert theme.contrast_ratio(mui['on_primary'], mui['primary']) >= 4.5
            assert theme.contrast_ratio(mp.on_select, mp.select) >= 4.5
            assert theme.contrast_ratio(mui['on_tonal'], mui['tonal']) >= 4.5


def test_default_paste_is_true_and_sendinput_unicode_batching(monkeypatch):
    from config_client import ClientConfig as Config
    from core.client import settings
    from core.client.output import text_output as to

    assert settings.DEFAULTS['paste'] is True
    assert Config.paste is True or settings.DEFAULTS['paste'] is True

    expected_size = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
    assert ctypes.sizeof(to._INPUT) == expected_size

    events = to._build_unicode_inputs('中\n😀')
    assert len(events) == 8
    assert events[0] == (0, ord('中'), to.KEYEVENTF_UNICODE)
    assert events[1] == (0, ord('中'), to.KEYEVENTF_UNICODE | to.KEYEVENTF_KEYUP)
    assert events[2] == (to.VK_RETURN, 0, 0)
    assert events[3] == (to.VK_RETURN, 0, to.KEYEVENTF_KEYUP)
    assert events[4][2] == to.KEYEVENTF_UNICODE and events[6][2] == to.KEYEVENTF_UNICODE

    calls = []

    class FakeUser32:
        def SendInput(self, count, ptr, cb_size):
            calls.append((count, cb_size))
            return count

    monkeypatch.setattr(to, '_configure_sendinput', lambda: FakeUser32())
    assert to.send_unicode_win32('这是一段流畅输出的中文句子') is True
    assert len(calls) == 1 and calls[0] == (26, expected_size)

    written = []
    monkeypatch.setattr(to, 'send_unicode_win32', lambda text: False)
    monkeypatch.setattr(to.keyboard, 'write', lambda text: written.append(text))
    to.TextOutput()._type_text('fallback')
    assert written == ['fallback']


def test_qwen_audio_4_params_heartbeat_and_pricing(monkeypatch):
    from core.client.gui import page_settings
    from core.client.stt import aliyun
    from core.client.stt.options import SttOptions
    from core.client import usage

    assert 'qwen-audio-4-asr-streaming' in page_settings.ALIYUN_MODELS

    opts = SttOptions(provider='aliyun')
    q4 = aliyun.AliyunBackend(model='qwen-audio-4-asr-streaming')
    live_params = q4.task_params(opts, None, live=True)
    assert live_params.get('intermediate_result_enabled') is True
    sync_params = q4.task_params(opts, None, live=False)
    assert 'intermediate_result_enabled' not in sync_params

    fun = aliyun.AliyunBackend(model='fun-asr-realtime')
    assert 'intermediate_result_enabled' not in fun.task_params(opts, None, live=True)

    interims = []
    task = aliyun._Task(None, 'qwen-audio-4-asr-streaming', live_params, on_interim=interims.append)
    task._on_result({'output': {'sentence': {'heartbeat': True, 'text': '噪声', 'sentence_end': True}}})
    task._on_result({'output': {'heartbeat': True, 'sentence': {'text': '噪声', 'sentence_end': True}}})
    task._on_result({'heartbeat': True, 'output': {'sentence': {'text': '噪声', 'sentence_end': True}}})
    assert task.text == '' and task.partial == '' and interims == []

    task._on_result({'output': {'sentence': {'sentence_id': 0, 'text': '你好', 'sentence_end': True}}})
    task._on_result({'output': {'sentence': {'sentence_id': 0, 'text': '你好世界', 'sentence_end': True}}})
    assert task.text == '你好世界'

    monkeypatch.setattr(aliyun.Config, 'stt_provider', 'aliyun')
    monkeypatch.setattr(aliyun.Config, 'aliyun_price_per_second', 0.00009)
    monkeypatch.setattr(aliyun.Config, 'aliyun_model', 'qwen-audio-4-asr-streaming')
    assert aliyun.effective_price_per_second() == pytest.approx(0.00005)
    assert usage.prices_per_minute() == (pytest.approx(0.003), pytest.approx(0.003))

    monkeypatch.setattr(aliyun.Config, 'aliyun_model', 'fun-asr-realtime')
    assert aliyun.effective_price_per_second() == pytest.approx(0.00009)

    monkeypatch.setattr(aliyun.Config, 'aliyun_model', 'qwen-audio-4-asr-streaming')
    monkeypatch.setattr(aliyun.Config, 'aliyun_price_per_second', 0.00012)
    assert aliyun.effective_price_per_second() == pytest.approx(0.00012)
    assert usage.prices_per_minute() == (pytest.approx(0.0072), pytest.approx(0.0072))
