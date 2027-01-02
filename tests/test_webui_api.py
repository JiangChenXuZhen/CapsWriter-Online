# coding: utf-8
"""
WebView2（路线 C 里程碑 1）Python API 桥接与宿主路径解析离线单元测试：
覆盖脱敏（绝不泄露明文 API Key）、设置保存与热生效钩子、历史分页/白名单音频安全校验/重试防重入、
用量统计（含 qwen-audio-4-asr-streaming 单价）、文件转录任务事件、主题与动态强调色 WCAG 约束。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest


class DummyController:
    def __init__(self):
        self.app = None
        self.reloaded_stt = 0
        self.reloaded_shortcuts = 0
        self.reopened_audio = 0
        self.submitted_files = []
        self.retry_calls = []

    def snapshot(self):
        from core.client.gui.controller import Snapshot
        return Snapshot(
            started=True,
            key_ok=True,
            ready=True,
            mic_ok=True,
            mic_level=0.25,
            backend='live',
            hotkeys='CapsLock / 鼠标侧键 X2',
        )

    def reload_stt(self):
        self.reloaded_stt += 1

    def reload_shortcuts(self):
        self.reloaded_shortcuts += 1

    def reopen_audio(self):
        self.reopened_audio += 1

    def submit_files(self, paths):
        self.submitted_files.extend(Path(p) for p in paths)
        return True

    def test_connection(self, cb):
        cb(True, '')

    def shutdown(self):
        pass

    def retry_history_record(self, record_id, audio_path, *, store=None, force_silent=False, on_done=None):
        from core.client.history_retry import RetryResult
        self.retry_calls.append((record_id, Path(audio_path), force_silent))
        if not force_silent:
            res = RetryResult(
                status='needs_confirm_silent',
                record_id=record_id,
                duration=2.5,
                message='检测到该录音几乎全静音',
            )
        else:
            res = RetryResult(
                status='ok',
                record_id=record_id,
                text='救回成功文本',
                raw_text='救回成功文本',
                duration=2.5,
                backend='aliyun-sync',
                message='已重新识别并复制到剪贴板',
            )
        if on_done:
            on_done(res)
        return True


def test_resolve_dist_dir_finds_built_frontend_and_supports_meipass(tmp_path, monkeypatch):
    from core.client.webui import host

    src_root = Path(__file__).resolve().parents[1]
    dist = host.resolve_dist_dir(src_root)
    assert dist == src_root / 'ui-web' / 'dist'

    # 模拟 PyInstaller _MEIPASS 环境优先命中打包内 dist
    fake_mei = tmp_path / 'meipass'
    (fake_mei / 'ui-web' / 'dist').mkdir(parents=True)
    (fake_mei / 'ui-web' / 'dist' / 'index.html').write_text('<html></html>', encoding='utf-8')
    monkeypatch.setattr(host.sys, '_MEIPASS', str(fake_mei), raising=False)
    assert host.resolve_dist_dir(tmp_path) == fake_mei / 'ui-web' / 'dist'


def test_build_theme_tokens_dual_skin_and_wcag_accent_clamping():
    from core.client.gui import theme
    from core.client.webui.api import build_theme_tokens

    # 默认 auto -> fluent，跟随 system_dark
    t_light = build_theme_tokens('auto', system_dark=False, accent_hex='#0078d4')
    assert t_light['design'] == 'fluent' and t_light['dark'] is False
    assert theme.contrast_ratio(t_light['tokens']['accent'], t_light['tokens']['bg']) >= 4.5
    assert theme.contrast_ratio(t_light['tokens']['on_primary'], t_light['tokens']['accent']) >= 4.5
    assert t_light['tokens']['on_select'].lower() != t_light['tokens']['field'].lower()

    # m3-auto -> m3，极端亮黄强调色必须被 WCAG 钳制
    t_m3 = build_theme_tokens('m3-auto', system_dark=True, accent_hex='#ffff00')
    assert t_m3['design'] == 'm3' and t_m3['dark'] is True
    assert theme.contrast_ratio(t_m3['tokens']['accent'], t_m3['tokens']['bg']) >= 4.5
    assert theme.contrast_ratio(t_m3['tokens']['on_primary'], t_m3['tokens']['accent']) >= 4.5
    assert theme.contrast_ratio(t_m3['tokens']['on_tonal'], t_m3['tokens']['tonal']) >= 4.5


def test_web_api_never_leaks_plaintext_api_key(tmp_path, monkeypatch):
    from core.client.webui.api import WebApi

    secret = 'sk-super-secret-webui-key-99887766'
    monkeypatch.setenv('ALIYUN-APIKEY', secret)
    ctrl = DummyController()
    api = WebApi(tmp_path, ctrl)

    boot = api.get_bootstrap()
    dumped = json.dumps(boot, ensure_ascii=False)
    assert secret not in dumped
    assert boot['settings']['keys']['aliyun']['configured'] is True
    assert '••••' in boot['settings']['keys']['aliyun']['masked']

    # 通过 set_api_key 写入新密钥：写盘成功但返回值绝不含明文
    from config_client import ClientConfig as Config
    new_secret = 'sk-new-secret-key-1122334455'
    monkeypatch.setattr(Config, 'stt_provider', 'aliyun')
    res = api.set_api_key('aliyun', new_secret)
    assert res['ok'] is True
    assert new_secret not in json.dumps(res, ensure_ascii=False)
    assert res['key_status']['configured'] is True
    assert ctrl.reloaded_stt == 1
    assert (tmp_path / '.env').is_file()


def test_web_api_save_settings_validates_hot_reloads_and_isolates_autostart(tmp_path, monkeypatch):
    from core.client import settings as store
    from core.client.gui import autostart
    from core.client.webui.api import WebApi

    saved_cfg = store.current()
    try:
        ctrl = DummyController()
        theme_events = []
        api = WebApi(tmp_path, ctrl, host_hooks={'on_theme_changed': theme_events.append})

        # 非法空模型名被拒绝
        bad = api.save_settings({'aliyun_model': '   '})
        assert bad['ok'] is False

        # 自启写入异常时不阻断其余设置生效
        monkeypatch.setattr(autostart, 'set_enabled', lambda enabled: (_ for _ in ()).throw(OSError('reg denied')))
        monkeypatch.setattr(autostart, 'is_enabled', lambda: False)

        ok = api.save_settings({
            'stt_provider': 'aliyun',
            'aliyun_model': 'qwen-audio-4-asr-streaming',
            'gui_theme': 'm3-dark',
            'mic_on_demand': True,
            'autostart': True,
        })
        assert ok['ok'] is True
        assert '开机自启失败' in ok['warning']
        assert ctrl.reloaded_stt >= 1
        assert ctrl.reopened_audio >= 1
        assert len(theme_events) == 1 and theme_events[0]['design'] == 'm3'
        assert (tmp_path / store.SETTINGS_FILE).is_file()
    finally:
        for k, v in saved_cfg.items():
            setattr(store.Config, k, v)


def test_web_api_history_security_pagination_and_retry(tmp_path, monkeypatch):
    from core.client.history import HistoryStore
    from core.client.webui import api as web_api_mod
    from core.client.webui.api import WebApi

    store_h = HistoryStore(tmp_path)
    wav_ok = tmp_path / 'sample.wav'
    wav_ok.write_bytes(b'RIFF\x24\x00\x00\x00WAVEfmt ')
    bad_exe = tmp_path / 'evil.exe'
    bad_exe.write_bytes(b'MZ')

    store_h.add('识别失败记录', 1700000100.0, audio=wav_ok, task_id='t-1', status='failed')
    store_h.add('正常记录一条', 1700000200.0, task_id='t-2', status='ok')

    ctrl = DummyController()
    api = WebApi(tmp_path, ctrl, history_store=store_h)

    page1 = api.query_history('', page=1, page_size=1)
    assert page1['ok'] is True and page1['total'] == 2 and len(page1['items']) == 1
    assert page1['items'][0]['text'] == '正常记录一条'

    filtered = api.query_history('失败', page=1, page_size=10)
    assert filtered['total'] == 1 and filtered['items'][0]['has_audio'] is True
    rid = filtered['items'][0]['id']

    # 白名单拦截 .exe / 不存在路径
    assert api.open_audio_file(str(bad_exe))['ok'] is False
    assert api.open_audio_file(str(tmp_path / 'missing.wav'))['ok'] is False

    # 合法音频调用 os.startfile
    opened = []
    monkeypatch.setattr(web_api_mod.os, 'startfile', opened.append, raising=False)
    assert api.open_audio_file(str(wav_ok))['ok'] is True
    assert opened == [str(wav_ok.resolve())]

    # 重试：先触发静音二次确认，确认后强制重试成功并写剪贴板
    copied = []
    monkeypatch.setattr(web_api_mod, '_copy_to_clipboard', lambda t: (copied.append(t), True)[1])
    r1 = api.retry_history_record(rid, force_silence=False)
    assert r1['status'] == 'needs_confirm_silent' and r1['ok'] is False
    r2 = api.retry_history_record(rid, force_silence=True)
    assert r2['status'] == 'ok' and r2['ok'] is True
    assert copied == ['救回成功文本']


def test_web_api_usage_files_logs_and_window_hooks(tmp_path, monkeypatch):
    from config_client import ClientConfig as Config
    from core.client.gui.log_buffer import LogBuffer
    from core.client.usage import KIND_LIVE, tracker
    from core.client.webui.api import WebApi

    tracker.configure(None)
    monkeypatch.setattr(Config, 'stt_provider', 'aliyun')
    monkeypatch.setattr(Config, 'aliyun_model', 'qwen-audio-4-asr-streaming')
    monkeypatch.setattr(Config, 'aliyun_price_per_second', 0.00009)
    tracker.record(KIND_LIVE, audio_seconds=60.0, ok=True)

    log_buf = LogBuffer()
    log_buf.records.append((logging.DEBUG, 'debug-line'))
    log_buf.records.append((logging.INFO, 'info-line'))
    log_buf.records.append((logging.ERROR, 'error-line'))

    hook_calls = []
    ctrl = DummyController()
    media = tmp_path / 'demo.mp3'
    media.write_bytes(b'ID3')

    api = WebApi(
        tmp_path,
        ctrl,
        log_buffer=log_buf,
        host_hooks={
            'pick_media_files': lambda: [str(media)],
            'win_minimize': lambda: hook_calls.append('min'),
            'win_toggle_maximize': lambda: hook_calls.append('max'),
            'win_close': lambda: hook_calls.append('close'),
        },
    )

    u = api.get_usage()
    assert u['provider'] == 'aliyun'
    assert u['price_per_second'] == pytest.approx(0.00005)
    assert u['today']['ok'] == 1 and len(u['daily_14']) == 14

    picked = api.pick_media_files()
    assert picked['ok'] is True and picked['paths'] == [str(media)]
    started = api.start_file_transcribe([str(media)])
    assert started['ok'] is True and len(ctrl.submitted_files) == 1
    api._record_file_event(str(media), 'done', outputs=[str(tmp_path / 'demo.srt')])
    assert api.get_file_jobs()[0]['stage'] == 'done'
    assert api.clear_finished_files()['jobs'] == []

    logs_info = api.get_logs('INFO', 50)
    assert [r['text'] for r in logs_info['items']] == ['info-line', 'error-line']
    logs_err = api.get_logs('ERROR', 50)
    assert [r['text'] for r in logs_err['items']] == ['error-line']

    api.win_minimize()
    api.win_toggle_maximize()
    api.win_close()
    assert hook_calls == ['min', 'max', 'close']


def test_theme_dynamic_icons_and_hicon_lifecycle(tmp_path, monkeypatch):
    from core.client.gui import icon_theme
    from core.client.webui import host

    # 1. 主题到图标色系映射
    assert icon_theme.resolve_icon_scheme_name('auto', 'fluent') == 'winui3'
    assert icon_theme.resolve_icon_scheme_name('winui3-dark', 'fluent') == 'winui3'
    assert icon_theme.resolve_icon_scheme_name('m3-auto', 'm3') == 'm3'
    assert icon_theme.resolve_icon_scheme_name('m3-light', 'm3') == 'm3'
    assert icon_theme.resolve_icon_scheme_name('native') == 'classic'
    assert icon_theme.resolve_icon_scheme_name('dark') == 'classic'

    # 2. WinUI 3（Fluent 蓝）与 M3（薰衣草紫）生成主色明显不同的多帧高清图标
    win_img = icon_theme.render_themed_icon(64, 'winui3')
    m3_img = icon_theme.render_themed_icon(64, 'm3')
    cls_img = icon_theme.render_themed_icon(64, 'classic')
    # 取角落圆角方块内的底色像素（避开中央图形）
    p_win = win_img.getpixel((6, 32))
    p_m3 = m3_img.getpixel((6, 32))
    p_cls = cls_img.getpixel((6, 32))
    assert p_win[2] > p_win[0] + 120   # Fluent 蓝：B 远大于 R
    assert p_m3[0] > 80 and p_m3[2] > 140 and p_m3 != p_win  # M3 薰衣草紫
    assert p_cls != p_m3

    # 3. 缓存落盘生成合法多帧 ICO，且二次调用直接命中缓存
    ico_w = icon_theme.ensure_theme_icon('winui3', cache_dir=tmp_path)
    ico_m = icon_theme.ensure_theme_icon('m3', cache_dir=tmp_path)
    assert ico_w.is_file() and ico_m.is_file() and ico_w != ico_m
    assert ico_w.read_bytes() != ico_m.read_bytes()

    # 4. WebWindow._apply_icons 热切主题时释放旧 HICON 并同步刷新托盘图标
    destroyed = []
    tray_updates = []
    seq = iter([(101, 102), (201, 202)])
    monkeypatch.setattr(host, 'ensure_theme_icon', lambda s: ico_w if s == 'winui3' else ico_m)
    monkeypatch.setattr(host, 'set_hwnd_icons', lambda hwnd, path: next(seq))
    monkeypatch.setattr(host, 'destroy_icon', lambda h: destroyed.append(h) if h else None)

    win = host.WebWindow(tmp_path, controller=DummyController(), use_tray=False)
    try:
        win._hwnd = 0x12345
        win._tray = SimpleNamespace(update_theme_icon=tray_updates.append, stop=lambda: None)
        win._apply_icons({'mode': 'auto', 'design': 'fluent'}, force=True)
        assert win._win_icons == (101, 102)
        assert tray_updates == ['winui3']

        # 热切到 M3 -> 加载新 HICON 并释放旧 (101, 102)
        win._apply_icons({'mode': 'm3-auto', 'design': 'm3'})
        assert win._win_icons == (201, 202)
        assert destroyed == [101, 102]
        assert tray_updates == ['winui3', 'm3']
    finally:
        win._cleanup()
    assert destroyed == [101, 102, 201, 202]


def test_webui_scroll_layout_contract_and_native_zoom_disable():
    import re

    src_root = Path(__file__).resolve().parents[1]
    css = (src_root / 'ui-web' / 'src' / 'styles' / 'global.css').read_text(encoding='utf-8')
    main_tsx = (src_root / 'ui-web' / 'src' / 'main.tsx').read_text(encoding='utf-8')
    host_py = (src_root / 'core' / 'client' / 'webui' / 'host.py').read_text(encoding='utf-8')

    def _rule_block(selector: str) -> str:
        m = re.search(rf'{re.escape(selector)}\s*\{{([^}}]*)\}}', css)
        assert m is not None, f'缺少 CSS 规则 {selector}'
        return m.group(1)

    app_shell = _rule_block('.app-shell')
    assert 'grid-template-rows: minmax(0, 1fr)' in app_shell
    assert 'overflow: hidden' in app_shell

    main_stage = _rule_block('.main-stage')
    assert 'min-height: 0' in main_stage
    assert 'overflow: hidden' in main_stage

    page_scroll = _rule_block('.page-scroll')
    assert 'min-height: 0' in page_scroll
    assert 'overflow-y: auto' in page_scroll

    # 禁止前端在 window 上挂非被动 wheel 监听器阻断合成器平滑滚动
    assert 'passive: false' not in main_tsx
    assert "addEventListener(\n  'wheel'" not in main_tsx
    assert "addEventListener('wheel'" not in main_tsx
    # 改为在 WebView2 宿主侧禁用缩放控件
    assert 'IsZoomControlEnabled = False' in host_py


def test_winui3_powertoys_four_layer_tokens_and_css_rules():
    from core.client.gui import theme
    from core.client.webui.api import build_theme_tokens

    # 1. WinUI 3 浅色 / 深色四层色阶与微高光控件 Token
    wl = build_theme_tokens('winui3-light', accent_hex='#005fb8')['tokens']
    wd = build_theme_tokens('winui3-dark', accent_hex='#60cdff')['tokens']
    m3 = build_theme_tokens('m3-dark', accent_hex='#d0bcff')['tokens']

    assert wl['bg'] == '#f3f3f3'
    assert wl['layer'] == 'rgba(255, 255, 255, 0.50)'
    assert wl['layer_border'] == 'rgba(0, 0, 0, 0.058)'
    assert wl['surface'] == 'rgba(255, 255, 255, 0.72)'
    assert wl['border'] == 'rgba(0, 0, 0, 0.058)'
    assert wl['ctrl_bg'] == 'rgba(255, 255, 255, 0.72)'
    assert wl['ctrl_border_edge'] == 'rgba(0, 0, 0, 0.16)'
    assert wl['text'] == '#1a1a1a' and wl['muted'] == '#5c5c5c'

    assert wd['bg'] == '#202020'
    assert wd['layer'] == 'rgba(58, 58, 58, 0.30)'
    assert wd['layer_border'] == 'rgba(0, 0, 0, 0.22)'
    assert wd['surface'] == 'rgba(255, 255, 255, 0.0512)'
    assert wd['surface_alt'] == 'rgba(255, 255, 255, 0.0326)'
    assert wd['border'] == 'rgba(0, 0, 0, 0.16)'
    assert wd['border_strong'] == 'rgba(255, 255, 255, 0.08)'
    assert wd['ctrl_bg'] == 'rgba(255, 255, 255, 0.0605)'
    assert wd['ctrl_hover'] == 'rgba(255, 255, 255, 0.0837)'
    assert wd['ctrl_pressed'] == 'rgba(255, 255, 255, 0.0326)'
    assert wd['ctrl_border_edge'] == 'rgba(255, 255, 255, 0.095)'
    assert wd['text'] == '#ffffff' and wd['muted'] == '#c8c8c8'

    # Material 3 保持原色板不变
    assert m3['bg'] == theme.M3_DARK.bg and m3['text'] == theme.M3_DARK.text

    # 2. CSS 规则与 bridge.ts 映射完整
    src_root = Path(__file__).resolve().parents[1]
    css = (src_root / 'ui-web' / 'src' / 'styles' / 'global.css').read_text(encoding='utf-8')
    bridge = (src_root / 'ui-web' / 'src' / 'bridge.ts').read_text(encoding='utf-8')

    for snippet in (
        'border-right: none;',
        'background: var(--layer);',
        'border-top-left-radius: 8px;',
        'border-top: 1px solid var(--layer-border);',
        'border-left: 1px solid var(--layer-border);',
        'var(--ctrl-bg)',
        'var(--ctrl-border-edge)',
        'var(--flyout-bg',
    ):
        assert snippet in css

    for css_var in ('--layer', '--layer-border', '--ctrl-bg', '--ctrl-hover', '--ctrl-pressed', '--ctrl-border', '--ctrl-border-edge', '--flyout-bg'):
        assert css_var in bridge
