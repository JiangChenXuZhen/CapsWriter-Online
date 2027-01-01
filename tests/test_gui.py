# coding: utf-8
"""图形界面：状态判定、中文换行、各页面的构建与刷新（用假控制器，不联网、不开真实客户端）"""

import logging
import threading
import time
import tkinter as tk
from pathlib import Path

import pytest

from core.client.events import bus
from core.client.gui.controller import Snapshot, compute_status, compute_title, hotkey_text
from core.client.gui.widgets import wrap_text
from core.client.usage import KIND_LIVE, KIND_SYNC, tracker


# ---------------------------------------------------------------- 纯逻辑

READY = dict(started=True, key_ok=True, ready=True, hotkeys='CapsLock')


@pytest.mark.parametrize('snap, level, title', [
    (Snapshot(fatal='PortAudioError: 没有麦克风'), 'bad', '客户端启动失败'),
    (Snapshot(), 'warn', '正在启动…'),
    (Snapshot(started=True, key_ok=False), 'bad', '未配置 API Key'),
    (Snapshot(**READY, recording=True), 'rec', '正在录音…'),
    (Snapshot(**READY, pending=2), 'warn', '识别中…'),
    (Snapshot(started=True, key_ok=True, ready=False, error='网络连接失败'), 'warn', '云端未连接'),
    (Snapshot(started=True, key_ok=True, ready=False), 'warn', '正在连接云端…'),
    (Snapshot(**READY), 'ok', '就绪'),
])
def test_compute_status(snap, level, title):
    assert compute_status(snap)[:2] == (level, title)
    assert compute_title(snap) == title


def test_status_priority_recording_beats_pending_and_missing_key_beats_all():
    assert compute_status(Snapshot(**READY, recording=True, pending=3))[0] == 'rec'
    assert compute_status(Snapshot(started=True, key_ok=False, recording=True))[1] == '未配置 API Key'
    assert 'CapsLock' in compute_status(Snapshot(**READY))[2]


def test_hotkey_text_uses_readable_names(monkeypatch):
    from core.client.gui import controller
    monkeypatch.setattr(controller.Config, 'shortcuts', [
        {'key': 'caps_lock', 'enabled': True}, {'key': 'x2', 'enabled': True}, {'key': 'f9', 'enabled': False}])
    assert hotkey_text() == 'CapsLock / 鼠标侧键 X2'
    monkeypatch.setattr(controller.Config, 'shortcuts', [])
    assert '未启用' in hotkey_text()


def fake_measure(text):
    """每个字符 10px，汉字 20px"""
    return sum(20 if ord(c) > 0x2E80 else 10 for c in text)


def test_wrap_text_breaks_chinese_anywhere_but_not_before_punctuation():
    text = '这是一段没有空格的中文说明，用来确认可以在任意汉字之间换行。'
    out = wrap_text(text, fake_measure, 200)
    lines = out.split('\n')
    assert len(lines) > 1
    assert all(fake_measure(l) <= 200 + 20 for l in lines)
    assert all(l[0] not in '，。、；：！？）」' for l in lines)
    assert ''.join(lines) == text


def test_wrap_text_keeps_english_words_whole_and_preserves_newlines():
    out = wrap_text('Kubernetes cluster autoscaler\n第二段', fake_measure, 150)
    assert 'Kubernetes' in out.split('\n')[0] or 'Kubernetes' in out.split('\n')[1]
    assert not any('Kuber' in l and 'netes' not in l for l in out.split('\n'))
    assert out.rstrip().endswith('第二段')


def test_wrap_text_short_text_unchanged():
    assert wrap_text('短文本', fake_measure, 500) == '短文本'
    assert wrap_text('', fake_measure, 500) == ''


# ---------------------------------------------------------------- 日志缓冲

def test_log_buffer_redacts_key(monkeypatch):
    from core.client.gui.page_logs import LogBuffer
    monkeypatch.setenv('GEMINI_API_KEY', 'sk-very-secret-key')
    buf = LogBuffer()
    lg = logging.getLogger('gui-test')
    lg.setLevel(logging.DEBUG)
    lg.addHandler(buf)
    got = []
    buf.listener = lambda level, text: got.append(text)
    try:
        lg.warning('请求失败 key=sk-very-secret-key')
    finally:
        lg.removeHandler(buf)
    assert got and 'sk-very-secret-key' not in got[0] and '***' in got[0]
    assert buf.records[0][0] == logging.WARNING


# ---------------------------------------------------------------- 窗口

class FakeController:
    app = None

    def __init__(self):
        self.snap = Snapshot(started=True, key_ok=True, ready=True, backend='live', hotkeys='CapsLock')
        self.submitted = []
        self.reloaded = 0

    def start(self): pass
    def snapshot(self): return self.snap
    def submit_files(self, paths):
        self.submitted.extend(Path(p) for p in paths)
        return True
    def test_connection(self, cb): cb(True, '')
    def reload_stt(self): self.reloaded += 1
    def reopen_audio(self): self.reopened = getattr(self, 'reopened', 0) + 1
    def reload_shortcuts(self): self.shortcuts_reloaded = getattr(self, 'shortcuts_reloaded', 0) + 1
    def shutdown(self, timeout=4.0): pass


@pytest.fixture(scope='module')
def window(tmp_path_factory):
    from core.client.gui.window import MainWindow
    base = tmp_path_factory.mktemp('gui_base')
    try:
        win = MainWindow(base, FakeController(), use_tray=False, dark=False)
    except tk.TclError as e:
        pytest.skip(f'没有可用的图形环境: {e}')
    win.root.withdraw()
    yield win
    win.close()


def pump(win, seconds=0.15):
    end = time.time() + seconds
    while time.time() < end:
        win.root.update()
        time.sleep(0.01)


def test_all_pages_build_and_refresh(window):
    tracker.configure(None)
    tracker.record(KIND_SYNC, audio_seconds=5, input_tokens=120)
    tracker.record(KIND_LIVE, audio_seconds=8)
    pages = ('overview', 'history', 'usage', 'files', 'settings', 'logs')
    for name in pages:
        window.goto(name)
        window.root.withdraw()
        pump(window, 0.6)       # 让 _tick 刷新当前页
    assert set(window._pages) == set(pages)


def test_overview_shows_status_and_history(window):
    page = window._pages['overview']
    ctl = window.controller
    ctl.snap = Snapshot(started=True, key_ok=True, ready=True, backend='live', hotkeys='CapsLock', recording=True)
    page.refresh()
    assert page._title.cget('text') == '正在录音…'
    ctl.snap = Snapshot(started=True, key_ok=False, backend='live', hotkeys='CapsLock')
    page.refresh()
    assert page._title.cget('text') == '未配置 API Key' and page._fix.winfo_manager() == 'grid'
    ctl.snap = Snapshot(started=True, key_ok=True, ready=True, backend='sync', hotkeys='CapsLock')
    page.refresh()
    assert page._title.cget('text') == '就绪' and page._fix.winfo_manager() == ''
    assert 'gemini-3.5-transcribe' in page._chip.cget('text')


def test_result_event_reaches_history_via_bridge(window):
    page = window._pages['overview']
    page.clear()
    bus.emit('result', text='今天开会\n请准时', raw_text='今天开会 请准时', backend='gemini-live', fallback=False,
             duration=3.2, latency=0.55, ts=time.time())
    pump(window, 0.2)
    rows = page._tree.get_children()
    assert len(rows) == 1
    values = page._tree.item(rows[0], 'values')
    assert '今天开会 请准时' in values[1] and values[4] == 'Live' and values[3] == '0.55 秒'
    assert page._history_text[rows[0]] == '今天开会\n请准时'     # 复制出去的是原文（含换行）


def test_history_is_capped_and_newest_first(window):
    from core.client.gui import page_overview
    page = window._pages['overview']
    page.clear()
    for i in range(page_overview.MAX_HISTORY + 20):
        page.add_result(f'第{i}条', 'gemini-sync', True, 1.0, 0.5, time.time())
    rows = page._tree.get_children()
    assert len(rows) == page_overview.MAX_HISTORY
    assert '第219条' in page._tree.item(rows[0], 'values')[1]
    assert '（回退）' in page._tree.item(rows[0], 'values')[4]
    assert len(page._history_text) == page_overview.MAX_HISTORY
    page.clear()


def test_error_event_shows_red_hint(window):
    page = window._pages['overview']
    bus.emit('error', message='云端识别超时')
    pump(window, 0.2)
    assert page._hint.cget('text') == '云端识别超时'


def test_usage_page_reflects_tracker(window):
    tracker.configure(None)
    tracker.record(KIND_SYNC, audio_seconds=6, input_tokens=300)
    tracker.record(KIND_SYNC, audio_seconds=1, ok=False, rate_limited=True, retry_after=30, error='retry in 30s')
    page = window._pages['usage']
    page.refresh()
    assert page._rpm_value.cget('text').startswith('1 / ')
    assert '429' in page._state.cget('text') or '退避' in page._state.cget('text')
    today_row = page._tree.item(page._rows[0], 'values')
    assert today_row[1] == '1' and today_row[4] == '1 / 1'


def test_file_events_update_rows(window):
    page = window._pages['files']
    f = r'D:\x\a.mp4'
    for stage, kw in (('extract', {}), ('chunks', dict(done=1, total=3)),
                      ('done', dict(outputs=[r'D:\x\a.srt', r'D:\x\a.txt']))):
        bus.emit('file', file=f, stage=stage, **kw)
        pump(window, 0.1)
    values = page._tree.item(page._rows[f], 'values')
    assert values[1] == '完成' and 'srt' in values[3] and 'txt' in values[3]
    bus.emit('file', file=f, stage='failed', message='ffmpeg 失败')
    pump(window, 0.1)
    assert page._tree.item(page._rows[f], 'values')[1:4:2] == ('失败', 'ffmpeg 失败')
    page.clear_finished()
    assert f not in page._rows


def test_add_files_submits_only_existing_files(window, tmp_path):
    page = window._pages['files']
    real = tmp_path / 'a.wav'
    real.write_bytes(b'x')
    window.controller.submitted.clear()
    page.add_files([real, tmp_path / '不存在.mp3'])
    assert window.controller.submitted == [real]
    assert page._tree.item(page._rows[str(real)], 'values')[1] == '等待中'


@pytest.fixture
def settings_env(monkeypatch, tmp_path):
    """设置页保存时不碰真实的注册表和 Config"""
    from core.client import settings
    from core.client.gui import page_settings
    saved = settings.current()
    state = {'autostart': False}
    monkeypatch.setattr(page_settings.autostart, 'is_enabled', lambda: state['autostart'])
    monkeypatch.setattr(page_settings.autostart, 'set_enabled', lambda v: state.__setitem__('autostart', v))
    yield state
    for k, v in saved.items():
        setattr(settings.Config, k, v)


def test_settings_page_applies_and_persists(window, settings_env):
    page = window._pages['settings']
    page.load_from_config()
    page._combos['stt_backend'][0].set('整段识别（松手后整段上传）')
    page._vars['quota_rpm'].set('15')
    page._vars['monthly_budget_usd'].set('3.5')
    page._vars['autostart'].set(True)
    before = window.controller.reloaded
    page.apply()
    from config_client import ClientConfig as Config
    assert Config.stt_backend == 'sync' and Config.quota_rpm == 15 and Config.monthly_budget_usd == 3.5
    assert settings_env['autostart'] is True
    assert window.controller.reloaded == before + 1         # 切换识别通道要重建后端
    saved = window.ctx.settings_path.read_text(encoding='utf-8')
    assert '"stt_backend": "sync"' in saved and 'GEMINI' not in saved
    assert page._status.cget('text') == '已保存并生效'


def test_settings_page_rejects_bad_numbers_without_saving(window, settings_env):
    page = window._pages['settings']
    page.load_from_config()
    from config_client import ClientConfig as Config
    old_rpm = Config.quota_rpm
    page._vars['quota_rpm'].set('十')
    page.apply()
    assert Config.quota_rpm == old_rpm and '整数' in page._status.cget('text')
    page._vars['quota_rpm'].set(str(old_rpm))
    page._vars['monthly_budget_usd'].set('很多')
    page.apply()
    assert '数字' in page._status.cget('text')


def test_bridge_runs_callbacks_on_ui_thread(window):
    ui_thread = threading.current_thread()
    seen = []
    t = threading.Thread(target=lambda: window.bridge.post(lambda: seen.append(threading.current_thread())))
    t.start()
    t.join()
    pump(window, 0.2)
    assert seen == [ui_thread]


def test_second_instance_messages(window):
    window.handle_message({'cmd': 'show'})
    window.root.withdraw()
    window.handle_message({'cmd': 'files', 'paths': []})
    assert str(window.notebook.select()) == str(window._pages['files'])


# ---------------------------------------------------------------- 麦克风

def test_missing_microphone_status_sits_between_key_and_recording():
    snap = Snapshot(started=True, key_ok=True, ready=True, mic_ok=False, hotkeys='CapsLock')
    assert compute_status(snap)[:2] == ('bad', '没有可用的麦克风')
    assert compute_status(Snapshot(started=True, key_ok=False, mic_ok=False))[1] == '未配置 API Key'


def test_mic_level_fraction_maps_decibels():
    from core.client.gui.page_overview import mic_level_fraction
    assert mic_level_fraction(0) == 0 and mic_level_fraction(1.0) == 1.0
    assert mic_level_fraction(0.001) == pytest.approx(0.0, abs=1e-9)         # -60 dB
    assert mic_level_fraction(0.03162) == pytest.approx(0.5, abs=0.01)       # -30 dB
    assert mic_level_fraction(5.0) == 1.0


def test_stream_level_rises_fast_and_falls_slowly():
    import types
    import numpy as np
    from core.client.audio.stream import AudioStreamManager
    app = types.SimpleNamespace(loop=None, state=types.SimpleNamespace(recording=False, queue_in=None))
    m = AudioStreamManager(app)
    m._audio_callback(np.full((2400, 2), 0.2, dtype='float32'), 2400, None, None)
    assert m.level == pytest.approx(0.2, rel=1e-3)
    m._audio_callback(np.zeros((2400, 2), dtype='float32'), 2400, None, None)
    assert 0.1 < m.level < 0.2          # 回落是渐进的，不是瞬间归零


def test_settings_page_shortcuts_roundtrip(window, settings_env):
    from config_client import ClientConfig as Config
    page = window._pages['settings']
    page.load_from_config()
    assert page._sc_vars['caps_lock'].get() and page._sc_vars['x2'].get() and not page._sc_vars['x1'].get()
    page._sc_vars['x2'].set(False)
    page._sc_extra.set('F9')
    before = getattr(window.controller, 'shortcuts_reloaded', 0)
    page.apply()
    assert [e['key'] for e in Config.shortcuts] == ['caps_lock', 'f9']
    assert Config.shortcuts[0]['suppress'] is True          # 沿用已有配置的细节
    assert window.controller.shortcuts_reloaded == before + 1
    # 没改动时不重建监听
    page.apply()
    assert window.controller.shortcuts_reloaded == before + 1


def test_settings_page_refuses_to_remove_every_shortcut(window, settings_env):
    from config_client import ClientConfig as Config
    page = window._pages['settings']
    page.load_from_config()
    keep = [dict(e) for e in Config.shortcuts]
    for var in page._sc_vars.values():
        var.set(False)
    page._sc_extra.set('（不另加）')
    page.apply()
    assert Config.shortcuts == keep and '至少' in page._status.cget('text')


def test_settings_page_keeps_unmanaged_shortcuts(window, settings_env):
    from config_client import ClientConfig as Config
    Config.shortcuts = [{'key': 'ctrl+shift+a', 'type': 'keyboard', 'suppress': False, 'hold_mode': False,
                         'enabled': True}]
    page = window._pages['settings']
    page.load_from_config()
    page._sc_vars['x2'].set(True)
    page.apply()
    keys = [e['key'] for e in Config.shortcuts]
    assert keys == ['x2', 'ctrl+shift+a']
    assert Config.shortcuts[1]['hold_mode'] is False


# ---------------------------------------------------------------- 屏幕提示条

@pytest.fixture
def caption(window, monkeypatch):
    from core.client.gui import caption as cap
    monkeypatch.setattr(cap, 'SHOW_DELAY_MS', 60)
    monkeypatch.setattr(cap, 'HIDE_DELAY_MS', 40)
    monkeypatch.setattr(cap.Config, 'caption_mode', 'status', raising=False)
    window.caption._ensure_window()           # 生产里启动后空闲时预先建好，测试里等价处理
    yield window.caption
    window.caption._hide()


def shown(caption):
    return caption._win is not None and bool(caption._win.winfo_viewable())


def text_of(caption):
    return caption._label.cget('text')


def wait_for(window, condition, timeout=2.0):
    """按条件等待（Tk 的 update 偶尔会卡几百毫秒，不能按固定时长断言）"""
    end = time.time() + timeout
    while time.time() < end:
        window.root.update()
        if condition():
            return True
        time.sleep(0.01)
    return condition()


def test_caption_shows_listening_then_processing_then_hides(window, caption):
    caption._recording_changed(True)
    assert not shown(caption)                 # 还没过显示延迟，不闪
    assert wait_for(window, lambda: shown(caption)) and '正在听' in text_of(caption)
    caption._recording_changed(False)
    assert shown(caption) and '识别中' in text_of(caption)
    caption._finish()
    assert wait_for(window, lambda: not shown(caption))


def test_caption_recomputes_rounded_region_when_the_text_changes(window, caption, monkeypatch):
    """「正在听…」→「识别中…」时文字宽度会变，圆角裁剪区域必须跟着重算，否则右边两角被切成直角"""
    places = []
    original = caption._place
    monkeypatch.setattr(caption, '_place', lambda: (places.append(1), original())[1])
    caption._recording_changed(True)
    assert wait_for(window, lambda: shown(caption))
    places.clear()
    caption._recording_changed(False)
    assert places and '识别中' in text_of(caption)


def test_caption_shows_short_notice_in_the_same_place_then_hides(window, caption, monkeypatch):
    """静音 / 云端忙这类提示走底部提示条（跟随主题告警色），不再弹屏幕中间的 Toast"""
    from core.client.gui import caption as cap
    monkeypatch.setattr(cap, 'NOTICE_MS', 150)
    caption.on_notice('静音')
    assert wait_for(window, lambda: shown(caption))
    assert text_of(caption) == '静音'
    assert str(caption._label.cget('foreground')).lower() == caption.palette.warn.lower()
    assert wait_for(window, lambda: not shown(caption))          # 到时间自己收起


def test_caption_does_not_flash_for_a_short_tap(window, caption):
    caption._recording_changed(True)
    caption._recording_changed(False)         # 不足阈值就松手（正常敲一下 CapsLock）
    pump(window, 0.3)
    assert not shown(caption)


def test_caption_events_drive_the_overlay_through_the_bridge(window, caption):
    bus.emit('recording', active=True)
    assert wait_for(window, lambda: shown(caption))
    bus.emit('recording', active=False)
    bus.emit('result', text='好', raw_text='好', backend='gemini-live', fallback=False, duration=1.0,
             latency=0.5, ts=time.time())
    assert wait_for(window, lambda: not shown(caption))


def test_caption_live_mode_shows_interim_text_and_status_mode_does_not(window, caption, monkeypatch):
    from core.client.gui import caption as cap
    monkeypatch.setattr(cap.Config, 'caption_mode', 'live')
    caption._recording_changed(True)
    assert wait_for(window, lambda: shown(caption))
    caption._interim_changed('今天下午开')
    assert '今天下午开' in text_of(caption)
    caption._interim_changed('今天下午开会')
    assert '今天下午开会' in text_of(caption)
    caption._recording_changed(False)
    caption._finish()
    assert wait_for(window, lambda: not shown(caption))

    monkeypatch.setattr(cap.Config, 'caption_mode', 'status')
    caption._recording_changed(True)
    assert wait_for(window, lambda: shown(caption))
    caption._interim_changed('不该显示')
    assert '不该显示' not in text_of(caption)
    caption._recording_changed(False)
    caption._finish()
    assert wait_for(window, lambda: not shown(caption))


def test_caption_off_never_appears(window, caption, monkeypatch):
    from core.client.gui import caption as cap
    monkeypatch.setattr(cap.Config, 'caption_mode', 'off')
    caption._recording_changed(True)
    pump(window, 0.3)
    assert not shown(caption)
    caption._recording_changed(False)


def test_caption_processing_timeout_hides_a_stuck_overlay(window, caption, monkeypatch):
    from core.client.gui import caption as cap
    monkeypatch.setattr(cap, 'PROCESSING_TIMEOUT_MS', 100)
    caption._recording_changed(True)
    assert wait_for(window, lambda: shown(caption))
    caption._recording_changed(False)         # 之后既没有 result 也没有 error
    assert wait_for(window, lambda: not shown(caption))


def test_caption_window_never_takes_focus(window, caption):
    """窗口样式必须带上 NOACTIVATE + TOOLWINDOW + TRANSPARENT（点不到、不抢焦点、不进任务栏）"""
    import ctypes
    from core.client.gui import caption as cap
    win = caption._win
    user32 = ctypes.windll.user32
    hwnd = user32.GetParent(win.winfo_id()) or win.winfo_id()
    style = user32.GetWindowLongW(hwnd, cap.GWL_EXSTYLE)
    for flag in (cap.WS_EX_NOACTIVATE, cap.WS_EX_TOOLWINDOW, cap.WS_EX_TRANSPARENT):
        assert style & flag


# ---------------------------------------------------------------- Key 无效 / 预热失败

def test_auth_failure_has_its_own_status_and_beats_other_warnings():
    snap = Snapshot(started=True, key_ok=True, ready=False, auth_failed=True, error='API key not valid', hotkeys='x')
    assert compute_status(snap)[:2] == ('bad', 'API Key 无效')
    assert compute_status(Snapshot(started=True, key_ok=False, auth_failed=True))[1] == '未配置 API Key'


async def test_warmup_sets_and_clears_auth_flag(monkeypatch):
    from core.client.stt.errors import SttAuthError
    from core.client.stt.fake import FakeBackend
    from core.client.stt.manager import SttManager

    class Backend(FakeBackend):
        fail = True

        async def warmup(self):
            if self.fail:
                raise SttAuthError('API key not valid')

    monkeypatch.setattr(SttManager, '_notify', staticmethod(lambda message: None))      # 不弹 Toast
    backend = Backend()
    m = SttManager(None, sync_backend=backend, live_backend=None)
    assert await m.warmup() is False
    assert m.auth_failed and not m.ready and 'API key not valid' in m.last_error
    backend.fail = False
    assert await m.warmup() is True
    assert not m.auth_failed and m.ready and m.last_error == ''


async def test_failed_warmup_is_retried_sooner_than_the_normal_interval(monkeypatch):
    import asyncio
    from core.client.stt import manager as mgr
    from core.client.stt.errors import SttNetworkError
    from core.client.stt.fake import FakeBackend

    sleeps = []
    attempts = []

    class Backend(FakeBackend):
        async def warmup(self):
            attempts.append(1)
            if len(attempts) < 3:
                raise SttNetworkError('断网')

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(attempts) >= 4:
            raise asyncio.CancelledError

    monkeypatch.setattr(mgr.asyncio, 'sleep', fake_sleep)
    monkeypatch.setattr(mgr.random, 'uniform', lambda a, b: 1.0)
    monkeypatch.setattr(mgr.Config, 'keepalive_interval', 240)
    m = mgr.SttManager(None, sync_backend=Backend(), live_backend=None)
    with pytest.raises(asyncio.CancelledError):
        await m._keepalive_loop()
    assert sleeps[:2] == [mgr.RETRY_INTERVAL, mgr.RETRY_INTERVAL * 2]    # 连续失败指数退避（20s -> 40s）
    assert sleeps[2] == 240                                              # 成功之后恢复正常保活间隔


def test_usage_page_shows_limit_reported_by_the_cloud(window):
    from core.client.usage import tracker
    tracker.configure(None)
    page = window._pages['usage']
    page.refresh()
    assert page._limit_note._raw == ''
    tracker.record('sync', ok=False, rate_limited=True, retry_after=30,
                   error='Rate limit exceeded (limit: 10 requests per minute on Tier 1). Please retry in 30s')
    page.refresh()
    assert '10 次请求/分钟（Tier 1）' in page._limit_note._raw
    assert '听写可能失败' in page._state._raw
    tracker.configure(None)


# ---------------------------------------------------------------- Toast 与界面共用一个 Tk

def test_toast_shares_the_gui_tk_and_works_from_other_threads(window, monkeypatch):
    """Toast 若另起一个线程跑第二个 Tk，会报「main thread is not in main loop」而弹不出来"""
    from core.ui import toast
    from core.ui.toast_base import ToastWindowBase
    from core.ui.toast_manager import ToastMessageManager
    # 屏蔽鼠标悬停暂停自动关闭：Windows VM 默认光标位于屏幕中央，会正好落在 Toast 上导致自动关闭被暂停
    monkeypatch.setattr(ToastWindowBase, '_on_mouse_enter', lambda self, event=None: None)
    mgr = ToastMessageManager()
    assert mgr.root is window.root
    t = threading.Thread(target=lambda: toast('来自后台线程的提示', duration=500))
    t.start()
    t.join()
    assert wait_for(window, lambda: len(mgr.active_windows) == 1)
    assert wait_for(window, lambda: len(mgr.active_windows) == 0, timeout=4)


def test_usage_page_shows_limit_reported_by_the_cloud_after_clear(window):
    from core.client.usage import tracker
    tracker.configure(None)
    window._pages['usage'].refresh()
    assert window._pages['usage']._limit_note._raw == ''


# ---------------------------------------------------------------- 界面风格

@pytest.mark.parametrize('mode', ['auto', 'winui3-light', 'winui3-dark', 'm3-auto', 'm3-light', 'm3-dark', 'native', 'dark', 'modern', 'nonsense'])
def test_every_theme_mode_provides_the_custom_styles_the_pages_use(window, mode):
    """页面里用到的 Card.TFrame / Accent.TButton 在每种风格下都必须存在，否则建页面就会抛 TclError

    直接在 window.root 上套风格再还原，不另建 Tk 窗口：这台机器上 pytest 的输出捕获会让「再创建第二个 Tk」
    随机报 Can't find a usable init.tcl（和主题代码无关，加 -s 就不会）。
    """
    from tkinter import ttk
    from core.client.gui import theme
    root = window.root
    try:
        palette = theme.apply(root, dark=False, mode=mode)
        assert len(palette.bg) == 7 and palette.bg.startswith('#')
        card = ttk.Frame(root, style='Card.TFrame')
        button = ttk.Button(root, text='x', style='Accent.TButton')
        card.destroy()
        button.destroy()
        assert theme.s(10) >= 10
        assert palette.dark == (mode in ('dark', 'winui3-dark', 'm3-dark')) or mode == 'modern'    # modern 的深浅跟系统，其余由风格决定
        assert (palette.kind == 'winui3') == (mode in ('auto', 'winui3-light', 'winui3-dark'))
        assert (palette.kind == 'm3') == (mode in ('m3-auto', 'm3-light', 'm3-dark'))
    finally:
        theme.apply(root, dark=False, mode='native')       # 还原成模块级窗口在用的风格


def _luminance(color: str) -> float:
    r, g, b = (int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    lin = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4      # noqa: E731
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def _contrast(a: str, b: str) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_dark_theme_colors_are_readable():
    """按 WCAG 算对比度：正文 / 按钮字 / 表头 / 选中行 ≥ 4.5，自绘的图形（柱子、进度条、复选框）≥ 3"""
    from core.client.gui.theme import DARK as p, DARK_UI as ui
    text_on = [(p.text, p.bg), (p.muted, p.bg), (p.ok, p.bg), (p.warn, p.bg), (p.bad, p.bg),
               (p.text, ui['field']), (p.text, ui['surface']), (p.text, ui['surface_hi']),     # 输入框 / 列表 / 按钮 / 悬停
               (p.muted, ui['surface_lo']),                                                     # 没选中的标签页
               (ui['on_accent'], ui['accent_btn']), (ui['on_accent'], ui['accent_hover']),
               (ui['on_select'], ui['select'])]
    for fg, bg in text_on:
        assert _contrast(fg, bg) >= 4.5, f'文字 {fg} 压在 {bg} 上对比度不够：{_contrast(fg, bg):.2f}'
    graphics = [(p.accent, p.bg), (p.accent2, p.bg), (ui['check_border'], ui['field']),
                (ui['check_border'], p.bg), (ui['check_mark'], ui['check_on']), (ui['check_on'], p.bg)]
    for fg, bg in graphics:
        assert _contrast(fg, bg) >= 3.0, f'图形 {fg} 在 {bg} 上对比度不够：{_contrast(fg, bg):.2f}'


@pytest.mark.parametrize('dark', [False, True])
def test_winui3_theme_colors_are_readable(dark):
    """WinUI 3（Fluent 2）浅/深色配色：正文/按钮/选中行 ≥ 4.5，图形/输入框边 ≥ 3，且 on_select != field 防 recolor 覆盖"""
    from core.client.gui.theme import WINUI3_DARK, WINUI3_LIGHT, WINUI3_UI
    p, ui = (WINUI3_DARK if dark else WINUI3_LIGHT), WINUI3_UI[dark]
    assert p.kind == 'winui3'
    assert p.on_select.lower() != p.field.lower()
    text_on = [
        (p.text, p.bg), (p.muted, p.bg), (p.ok, p.bg), (p.warn, p.bg), (p.bad, p.bg), (ui['accent'], p.bg),
        (p.text, p.field), (p.muted, p.field), (p.text, ui['surface']), (p.text, ui['surface_hover']),
        (p.text, ui['tab_selected']), (p.on_select, p.select),
        (ui['on_primary'], ui['accent']), (ui['on_primary'], ui['accent_hover']), (ui['on_primary'], ui['accent_pressed']),
    ]
    for fg, bg in text_on:
        assert _contrast(fg, bg) >= 4.5, f'WinUI 3 文字 {fg} 压在 {bg} 上对比度不够：{_contrast(fg, bg):.2f}'
    graphics = [
        (p.accent, p.bg), (p.accent2, p.bg),
        (ui['outline'], p.bg), (ui['outline'], p.field), (p.muted, p.bg),
    ]
    for fg, bg in graphics:
        assert _contrast(fg, bg) >= 3.0, f'WinUI 3 图形 {fg} 在 {bg} 上对比度不够：{_contrast(fg, bg):.2f}'


def test_winui3_theme_applies_its_own_ttk_themes_and_switches_cleanly(window):
    """WinUI 3 浅 / 深各是一个独立 clam 子主题；与 M3 / 经典暗色来回切换互不污染布局"""
    from tkinter import ttk
    from core.client.gui import theme
    style = ttk.Style(window.root)
    try:
        for mode, dark in (('winui3-light', False), ('winui3-dark', True), ('winui3-light', False)):
            palette = theme.apply(window.root, mode=mode)
            assert palette.kind == 'winui3' and palette.dark == dark
            assert style.theme_use() == mode
            assert 'Win3Btn.bg' in str(style.layout('TButton'))
            assert 'Win3Accent.bg' in str(style.layout('Accent.TButton'))
            assert 'Win3Tab.bg' in str(style.layout('TNotebook.Tab'))
            assert 'Win3Field.field' in str(style.layout('TCombobox'))
            assert 'Win3List.field' in str(style.layout('Treeview'))
            assert 'Win3Card.border' in str(style.layout('Card.TFrame'))
            assert 'Win3Check.indicator' in str(style.layout('TCheckbutton'))
            assert style.lookup('TFrame', 'background') == palette.bg
            assert theme.muted() == palette.muted
            pump(window)
            for page in window._pages.values():
                if hasattr(page, 'refresh'):
                    page.refresh()
            pump(window)
        # 切到 M3 再切到经典暗色，互不残留元素
        m3_pal = theme.apply(window.root, mode='m3-light')
        assert m3_pal.kind == 'm3' and 'M3Filled.bg' in str(style.layout('Accent.TButton'))
        assert 'Win3' not in str(style.layout('TButton'))
        theme.apply(window.root, mode='dark')
        assert style.theme_use() == 'clam' and 'Win3' not in str(style.layout('TButton'))
    finally:
        theme.apply(window.root, dark=False, mode='native')


@pytest.mark.parametrize('dark', [False, True])
def test_m3_theme_colors_are_readable(dark):
    """M3 两套配色：文字 ≥ 4.5（分组框标题用主色），输入框边和自绘图形 ≥ 3"""
    from core.client.gui.theme import M3_DARK, M3_LIGHT, M3_UI
    p, ui = (M3_DARK if dark else M3_LIGHT), M3_UI[dark]
    text_on = [(p.text, p.bg), (p.muted, p.bg), (p.ok, p.bg), (p.warn, p.bg), (p.bad, p.bg), (ui['primary'], p.bg),
               (p.text, p.field), (p.muted, p.field), (p.on_select, p.select),
               (ui['on_tonal'], ui['tonal']), (ui['on_primary'], ui['primary'])]
    for fg, bg in text_on:
        assert _contrast(fg, bg) >= 4.5, f'文字 {fg} 压在 {bg} 上对比度不够：{_contrast(fg, bg):.2f}'
    graphics = [(p.accent, p.bg), (p.accent2, p.bg), (ui['outline'], p.bg), (ui['outline'], p.field), (p.muted, p.bg)]
    for fg, bg in graphics:
        assert _contrast(fg, bg) >= 3.0, f'图形 {fg} 在 {bg} 上对比度不够：{_contrast(fg, bg):.2f}'


def test_m3_theme_applies_its_own_ttk_themes_and_switches_back_cleanly(window):
    """M3 浅 / 深各是一个以 clam 为父的 ttk 主题；切回经典暗色时 clam 的布局不被 M3 改过"""
    from tkinter import ttk
    from core.client.gui import theme
    style = ttk.Style(window.root)
    try:
        for mode, dark in (('m3-light', False), ('m3-dark', True), ('m3-light', False)):    # 第二次进同一个主题不重复建元素
            palette = theme.apply(window.root, mode=mode)
            assert palette.kind == 'm3' and palette.dark == dark
            assert style.theme_use() == mode
            assert 'M3Filled.bg' in str(style.layout('Accent.TButton'))
            assert 'M3Field.field' in str(style.layout('TCombobox'))
            assert 'M3Check.indicator' in str(style.layout('TCheckbutton'))
            assert style.lookup('TFrame', 'background') == palette.bg
            assert theme.muted() == palette.muted
            pump(window)
            for page in window._pages.values():
                if hasattr(page, 'refresh'):
                    page.refresh()
            pump(window)
        theme.apply(window.root, mode='dark')
        assert style.theme_use() == 'clam' and 'M3' not in str(style.layout('TButton'))
    finally:
        theme.apply(window.root, dark=False, mode='native')


def test_dark_theme_applies_to_the_live_window_and_pages_still_refresh(window):
    from tkinter import ttk
    from core.client.gui import theme
    try:
        palette = theme.apply(window.root, dark=False, mode='dark')
        assert palette.dark and palette.bg == theme.DARK.bg
        style = ttk.Style(window.root)
        assert style.theme_use() == 'clam'
        assert style.lookup('TFrame', 'background') == theme.DARK.bg
        assert style.lookup('Treeview', 'fieldbackground') == theme.DARK_UI['field']
        assert style.lookup('Accent.TButton', 'background') == theme.DARK_UI['accent_btn']
        assert style.lookup('TButton', 'foreground') == theme.DARK.text
        assert theme.muted() == theme.DARK.muted                  # 次要文字在暗底上用浅灰，不再是 gray50
        pump(window)
        for page in window._pages.values():
            if hasattr(page, 'refresh'):
                page.refresh()
        pump(window)
    finally:
        theme.apply(window.root, dark=False, mode='native')
    assert theme.muted() == 'gray50' and not theme.current().dark       # 浅色风格不受影响


def test_dark_checkbutton_is_drawn_at_the_screens_dpi(window):
    """clam 自带的复选框固定 10 像素，高分屏上看不清；暗色风格换成按 DPI 画的图片"""
    from tkinter import ttk
    from core.client.gui import theme
    try:
        theme.apply(window.root, dark=False, mode='dark')
        style = ttk.Style(window.root)
        assert 'DarkCheck.indicator' in style.element_names()
        assert 'DarkCheck.indicator' in str(style.layout('TCheckbutton'))
        var = tk.BooleanVar(master=window.root, value=True)      # 指定窗口：不带 master 会建到别的窗口上
        cb = ttk.Checkbutton(window.root, text='x', variable=var)
        cb.pack()
        pump(window)
        assert 'selected' in cb.state()
        cb.destroy()
        tkc = window.root.tk.call
        sizes = [(int(tkc('image', 'width', n)), int(tkc('image', 'height', n))) for n in tkc('image', 'names')]
        # 没选 / 选中 × 正常 / 禁用 = 4 张，高度按 DPI 缩放，宽度多出和文字之间的间距
        assert sizes.count((theme.s(15) + theme.s(6), theme.s(15))) >= 4
        theme.apply(window.root, dark=False, mode='dark')         # 再套一次不能因为重复创建元素而抛错
    finally:
        theme.apply(window.root, dark=False, mode='native')


def test_dark_titlebar_call_never_raises(window):
    from core.client.gui import theme
    assert theme.set_dark_titlebar(window.root, on=False) in (True, False)


def test_key_dialog_uses_themed_buttons_and_dark_background(window, monkeypatch):
    """填 Key 的对话框：按钮是 ttk 的中文「确定 / 取消」；暗色下窗口底色跟着变（它是 tk.Toplevel，不吃 ttk 样式）"""
    from tkinter import ttk
    from core.client.gui import page_settings, theme
    for name in ('deiconify', 'wait_visibility', 'grab_set', 'wait_window'):      # 不真的弹窗、不阻塞
        monkeypatch.setattr(tk.Toplevel, name, lambda self, *a, **k: None)

    def buttons(dlg):
        found = []
        def walk(w):
            for c in w.winfo_children():
                if isinstance(c, ttk.Button):
                    found.append(c.cget('text'))
                walk(c)
        walk(dlg)
        return found

    try:
        theme.apply(window.root, dark=False, mode='dark')
        dlg = page_settings._KeyDialog(window.root, '阿里云百炼')
        try:
            assert buttons(dlg) == ['确定', '取消']
            assert str(dlg.cget('background')).lower() == theme.DARK.bg
        finally:
            dlg.destroy()
    finally:
        theme.apply(window.root, dark=False, mode='native')


def test_theme_setting_is_validated_and_defaults_to_auto(restore_theme):
    from core.client import settings
    assert settings.DEFAULTS['gui_theme'] == 'auto'
    assert settings.apply({'gui_theme': 'winui3-light'}) == {'gui_theme': 'winui3-light'}
    assert settings.apply({'gui_theme': 'winui3-dark'}) == {'gui_theme': 'winui3-dark'}
    assert settings.apply({'gui_theme': 'm3-auto'}) == {'gui_theme': 'm3-auto'}
    assert settings.apply({'gui_theme': 'native'}) == {'gui_theme': 'native'}
    assert settings.apply({'gui_theme': 'modern'}) == {'gui_theme': 'modern'}
    assert settings.apply({'gui_theme': 'dark'}) == {'gui_theme': 'dark'}
    assert settings.apply({'gui_theme': 'm3-dark'}) == {'gui_theme': 'm3-dark'}
    assert settings.apply({'gui_theme': 'neon'}) == {}


def test_theme_switch_recolors_existing_pages_without_losing_data(window):
    from core.client.gui import theme
    page = window._pages['overview']
    page.add_result('切换主题时保留', 'aliyun-live', False, 2, 0.5, time.time())
    ids = page._tree.get_children()
    history = window._pages['history']
    try:
        window.apply_theme('dark')
        assert window.ctx.palette.dark
        assert history._detail.cget('background') == theme.DARK.bg
        assert page._dot.cget('background') == theme.DARK.bg
        assert page._level._p.dark
        assert page._tree.get_children() == ids
        window.apply_theme('native')
        assert not window.ctx.palette.dark
        assert history._detail.cget('background') == window.palette.bg
        assert page._tree.get_children() == ids
    finally:
        window.apply_theme('native')


def test_theme_transition_overlay_fades_away_and_is_cleaned_up(window):
    """深浅色切换用「旧界面截图淡出」做过渡，结束后不能留下置顶窗口"""
    from PIL import Image
    window._show_fade_overlay((Image.new('RGB', (40, 30), 'white'), (0, 0, 40, 30)))
    assert window._fade_win is not None
    window._fade_out()
    pump(window, 0.5 + window.THEME_FADE_MS / 1000)
    assert window._fade_win is None and window._fade_photo is None


def test_theme_transition_does_not_grab_a_hidden_window(window):
    window.root.withdraw()
    try:
        assert window._grab_for_transition() is None
    finally:
        window.root.deiconify()


def test_explicit_dark_is_not_overridden_by_system_and_auto_follows_changes(window, monkeypatch):
    from core.client.gui import theme
    monkeypatch.setattr(theme, 'system_prefers_dark', lambda: False)
    try:
        window.apply_theme('dark')
        window._theme_checked = 0
        window._tick()
        assert window.palette.dark

        # auto 默认跟随系统深浅色使用 WinUI 3
        window.apply_theme('auto')
        assert not window.palette.dark and window.palette.kind == 'winui3'
        monkeypatch.setattr(theme, 'system_prefers_dark', lambda: True)
        window._theme_checked = 0
        window._tick()
        assert window.palette.dark and window.palette.kind == 'winui3'

        # m3-auto 跟随系统深浅色使用 Material 3 Expressive
        window.apply_theme('m3-auto')
        assert window.palette.dark and window.palette.kind == 'm3'
        monkeypatch.setattr(theme, 'system_prefers_dark', lambda: False)
        window._theme_checked = 0
        window._tick()
        assert not window.palette.dark and window.palette.kind == 'm3'
    finally:
        window.apply_theme('native')


def test_dark_message_and_file_dialogs_stay_dark_and_support_selection(window, monkeypatch, tmp_path):
    from tkinter import ttk
    from core.client.gui import theme, dialogs
    for name in ('deiconify', 'wait_visibility', 'grab_set', 'wait_window'):
        monkeypatch.setattr(tk.Toplevel, name, lambda self, *a, **k: None)
    monkeypatch.setattr(tk.Misc, 'focus_set', lambda *a, **k: None)
    audio = tmp_path / '录音.opus'
    audio.write_bytes(b'fixture')
    (tmp_path / '不相关.py').write_text('')
    try:
        theme.apply(window.root, mode='dark')
        message = dialogs.MessageDialog(window.root, '测试', '确认内容', question=True)
        try:
            assert message.cget('background') == theme.DARK.bg
            message.apply()
            assert message.result is True
        finally:
            message.destroy()
        dlg = dialogs.FileDialog(window.root, '选择录音', [('录音', '*.opus'), ('所有文件', '*.*')], tmp_path)
        try:
            assert dlg.cget('background') == theme.DARK.bg
            assert list(dlg.paths.values()) == [audio]
            dlg.tree.selection_set(dlg.tree.get_children()[0])
            assert dlg.validate()
            dlg.apply()
            assert dlg.result == (str(audio.resolve()),)
        finally:
            dlg.destroy()
    finally:
        theme.apply(window.root, mode='native')


def test_history_page_shows_records_after_reopening_and_can_search(window):
    page = window._pages['history']
    page.store.add('需要查找的旧记录', time.time(), task_id='history-ui-restart', raw_text='旧的原文')
    page._search.delete(0, 'end')
    page._search.insert(0, '旧的原文')
    page.search()
    assert len(page._tree.get_children()) == 1
    iid = page._tree.get_children()[0]
    page._tree.selection_set(iid)
    page.show_detail()
    assert '旧的原文' in page._detail.get('1.0', 'end')
    page.reset()


def test_existing_combobox_dropdown_changes_with_theme_without_opening_it(window):
    from core.client.gui import theme
    combo = window._pages['settings']._combos['gui_theme'][0]
    popup = window.root.tk.call('ttk::combobox::PopdownWindow', str(combo))
    listbox = str(popup) + '.f.l'
    try:
        window.apply_theme('dark')
        assert window.root.tk.call(listbox, 'cget', '-background') == theme.DARK_UI['field']
        assert window.root.tk.call(listbox, 'cget', '-foreground') == theme.DARK.text
        window.apply_theme('native')
        assert window.root.tk.call(listbox, 'cget', '-background') == '#ffffff'
    finally:
        window.apply_theme('native')


def test_file_picker_resolves_relative_paths_inside_the_current_folder(window, monkeypatch, tmp_path):
    from core.client.gui import dialogs
    for name in ('deiconify', 'wait_visibility', 'grab_set', 'wait_window'):
        monkeypatch.setattr(tk.Toplevel, name, lambda self, *a, **k: None)
    monkeypatch.setattr(tk.Misc, 'focus_set', lambda *a, **k: None)
    audio = tmp_path / 'example.opus'
    audio.write_bytes(b'fixture')
    dlg = dialogs.FileDialog(window.root, '测试相对路径', [('录音', '*.opus')], tmp_path)
    try:
        dlg.location.delete(0, 'end')
        dlg.location.insert(0, audio.name)
        assert dlg.validate()
        dlg.apply()
        assert dlg.result == (str(audio),)
    finally:
        dlg.destroy()


@pytest.fixture
def restore_theme():
    from core.client import settings
    saved = settings.current()
    yield
    for k, v in saved.items():
        setattr(settings.Config, k, v)


# ---------------------------------------------------------------- 与旧版离线客户端冲突

def test_conflict_detection_ignores_own_dir_and_unrelated_processes(monkeypatch, tmp_path):
    import psutil
    from core.client.gui import conflicts

    class FakeProc:
        def __init__(self, name, exe):
            self.info = {'name': name, 'exe': exe}

    procs = [FakeProc('start_client.exe', r'C:\CapsWriter-Offline\start_client.exe'),
             FakeProc('Start_Client.EXE', str(tmp_path / 'start_client.exe')),         # 自己目录里的不算
             FakeProc('python.exe', r'C:\Python312\python.exe'),
             FakeProc('start_server.exe', r'C:\CapsWriter-Offline\start_server.exe'),   # 服务端不抢快捷键
             FakeProc('start_client.exe', '')]
    monkeypatch.setattr(psutil, 'process_iter', lambda attrs=None: procs)
    assert conflicts.find_conflicting_clients(tmp_path) == [r'C:\CapsWriter-Offline\start_client.exe']


def test_overview_warns_when_the_old_client_is_running(window):
    page = window._pages['overview']
    ctl = window.controller
    ctl.snap = Snapshot(started=True, key_ok=True, ready=True, backend='live', hotkeys='CapsLock',
                        conflicts=(r'C:\CapsWriter-Offline\start_client.exe',))
    page.refresh()
    assert page._warn.winfo_manager() == 'grid'
    assert r'C:\CapsWriter-Offline\start_client.exe' in page._warn._raw and '两遍' in page._warn._raw
    ctl.snap = Snapshot(started=True, key_ok=True, ready=True, backend='live', hotkeys='CapsLock')
    page.refresh()
    assert page._warn.winfo_manager() == ''


# ---------------------------------------------------------------- 阿里云视图

def test_overview_shows_aliyun_model_and_usage_tiles(window, monkeypatch, aliyun_provider):
    from config_client import ClientConfig as Config
    monkeypatch.setattr(Config, 'aliyun_free_seconds', 600)
    tracker.configure(None)
    tracker.record(KIND_LIVE, audio_seconds=120)
    page = window._pages['overview']
    window.controller.snap = Snapshot(started=True, key_ok=True, ready=True, backend='live', hotkeys='CapsLock')
    page.refresh()
    assert 'fun-asr-realtime' in page._chip.cget('text') and 'gemini' not in page._chip.cget('text')
    assert page._tiles[2]._caption.cget('text') == '本月音频时长'
    assert '2.0 分钟' in page._tiles[2]._value.cget('text')
    assert '免费额度剩余' in page._tiles[2]._hint.cget('text')
    window._update_head()
    assert 'fun-asr-realtime' in window._head_info.cget('text')


def test_overview_month_tile_is_a_projection_not_the_amount_already_spent(window, monkeypatch):
    """「本月预估费用」= 按日均外推到月底，不是本月已花金额；已花放在下面一行"""
    from core.client.gui import page_overview
    from core.client.usage import Totals
    monkeypatch.setattr(tracker, 'this_month', lambda: Totals(ok=3, audio_seconds=180, cost_usd=0.01))
    monkeypatch.setattr(page_overview, 'project_month', lambda cost: 0.155)      # 固定日期，避免按"今天几号"变化
    page = window._pages['overview']
    page.refresh()
    assert page._tiles[1]._value.cget('text') == '$0.155'
    assert '已花 $0.010' in page._tiles[1]._hint.cget('text') and '3 次' in page._tiles[1]._hint.cget('text')


def test_overview_missing_key_message_names_the_provider(aliyun_provider):
    assert '阿里云百炼' in compute_status(Snapshot(started=True, key_ok=False))[2]


def test_usage_page_switches_between_provider_views(window, monkeypatch):
    from config_client import ClientConfig as Config
    tracker.configure(None)
    page = window._pages['usage']
    monkeypatch.setattr(Config, 'stt_provider', 'gemini')
    page.refresh()
    assert page._rate_box.winfo_manager() == 'grid' and page._ali.winfo_manager() == ''
    assert 'AI Studio' in page._official.cget('text')

    monkeypatch.setattr(Config, 'stt_provider', 'aliyun')
    monkeypatch.setattr(Config, 'aliyun_free_seconds', 600)
    tracker.record(KIND_LIVE, audio_seconds=150)
    tracker.record(KIND_SYNC, audio_seconds=30)
    page.refresh()
    assert page._ali.winfo_manager() == 'grid' and page._rate_box.winfo_manager() == ''
    assert '百炼' in page._official.cget('text')
    assert '已用 3.0 分钟 / 10.0 分钟' in page._free_value.cget('text')
    assert 'tokens' not in page._tree.cget('displaycolumns')              # 阿里云没有 token 这一列
    today = page._tree.item(page._rows[0], 'values')
    assert today[1] == '2' and today[2] == '3.0 分钟'
    assert today[5].startswith('$')                                        # 按每秒单价估算了费用
    monkeypatch.setattr(Config, 'aliyun_free_seconds', 0)
    page.refresh()
    assert '累计已用' in page._free_value.cget('text')

    monkeypatch.setattr(Config, 'stt_provider', 'gemini')                 # 切回去，表头也跟着回来
    page.refresh()
    assert 'tokens' in page._tree.cget('displaycolumns')


def test_usage_page_aliyun_shows_throttling(window, aliyun_provider):
    tracker.configure(None)
    tracker.record(KIND_SYNC, audio_seconds=3, ok=False, rate_limited=True, retry_after=20, error='Throttling')
    page = window._pages['usage']
    page.refresh()
    assert '限流' in page._ali_state.cget('text') and '秒后恢复' in page._ali_state.cget('text')


def test_settings_page_provider_switch_shows_matching_options(window, settings_env, monkeypatch):
    from config_client import ClientConfig as Config
    page = window._pages['settings']
    page.load_from_config()
    combo, options = page._combos['stt_provider']
    combo.set(options['aliyun'])
    page._provider_changed()
    assert page._vars['aliyun_model'].get() and page._get_key.cget('text') == '去百炼控制台获取 Key'
    shown = lambda w: w.winfo_manager() == 'grid'          # noqa: E731
    assert all(shown(w) for w in page._prov_widgets['aliyun'])
    assert not any(shown(w) for w in page._prov_widgets['gemini'])
    assert 'ALIYUN-APIKEY' in page._key_note.cget('text')

    combo.set(options['gemini'])
    page._provider_changed()
    assert all(shown(w) for w in page._prov_widgets['gemini'])
    assert not any(shown(w) for w in page._prov_widgets['aliyun'])
    assert 'GEMINI_API_KEY' in page._key_note.cget('text') and 'AI Studio' in page._get_key.cget('text')


def test_settings_page_saves_aliyun_options_and_reloads_backend(window, settings_env, monkeypatch):
    from config_client import ClientConfig as Config
    page = window._pages['settings']
    page.load_from_config()
    combo, options = page._combos['stt_provider']
    combo.set(options['aliyun'])
    page._provider_changed()
    page._vars['aliyun_model'].set('qwen-audio-3.1-asr-flash-streaming')
    page._combos['aliyun_region'][0].set('北京（国内站，dashscope）')
    page._vars['aliyun_free_seconds'].set('36000')
    before = window.controller.reloaded
    page.apply()
    assert Config.stt_provider == 'aliyun' and Config.aliyun_model == 'qwen-audio-3.1-asr-flash-streaming'
    assert Config.aliyun_region == 'cn' and Config.aliyun_free_seconds == 36000
    assert window.controller.reloaded == before + 1
    saved = window.ctx.settings_path.read_text(encoding='utf-8')
    assert 'qwen-audio' in saved and 'ALIYUN' not in saved and 'sk-' not in saved
    # 只改地域也要重建后端；什么都没改就不重建
    page._combos['aliyun_region'][0].set('新加坡（国际站，dashscope-intl）')
    page.apply()
    assert window.controller.reloaded == before + 2
    page.apply()
    assert window.controller.reloaded == before + 2


def test_settings_page_rejects_empty_aliyun_model(window, settings_env):
    page = window._pages['settings']
    page.load_from_config()
    combo, options = page._combos['stt_provider']
    combo.set(options['aliyun'])
    page._vars['aliyun_model'].set('   ')
    page.apply()
    assert '模型' in page._status.cget('text')


def test_key_dialog_writes_the_selected_providers_variable(window, settings_env, monkeypatch, tmp_path):
    """先在下拉框里选了另一个服务商、还没保存：填的 Key 也要写给选中的那个，并提示还要「保存并应用」"""
    import os
    from config_client import ClientConfig as Config
    from core.client.gui import page_settings
    page = window._pages['settings']
    monkeypatch.setenv('ALIYUN-APIKEY', 'test-aliyun-key-not-real')      # 让 monkeypatch 负责事后还原（set_api_key 会直接改环境变量）
    monkeypatch.setattr(Config, 'stt_provider', 'gemini')
    page.load_from_config()
    combo, options = page._combos['stt_provider']
    combo.set(options['aliyun'])
    page._provider_changed()
    monkeypatch.setattr(page_settings, '_KeyDialog', lambda parent, label='': type('D', (), {'result': 'sk-typed-by-user'})())
    env_file = window.ctx.env_path                  # 窗口夹具用的是临时目录，不会碰真实的 .env
    page.change_key()
    try:
        assert env_file.read_text(encoding='utf-8') == 'ALIYUN-APIKEY=sk-typed-by-user\n'
        assert '保存并应用' in page._test_result.cget('text')
    finally:
        env_file.unlink(missing_ok=True)


# ---------------------------------------------------------------- 新手引导与可点击链接

def test_key_page_links_point_to_the_right_official_console():
    from core.client.gui import links
    assert links.key_page_url('gemini') == 'https://aistudio.google.com/apikey'
    assert 'bailian.console.aliyun.com' in links.key_page_url('aliyun', 'cn')
    assert 'modelstudio.console.alibabacloud.com' in links.key_page_url('aliyun', 'sg')
    assert links.key_page_url('aliyun', 'mars') == links.key_page_url('aliyun', 'sg')      # 未知地域按国际站
    assert 'aistudio.google.com/usage' in links.console_url('gemini')


def test_link_label_opens_url_and_prefers_command(window):
    from core.client.gui.widgets import LinkLabel
    opened, called = [], []
    link = LinkLabel(window.root, text='创建 Key', url='https://example.com/key', opener=opened.append)
    try:
        link.invoke()
        assert opened == ['https://example.com/key']
        link.configure(url='https://example.com/other', command=lambda: called.append(1))
        link.invoke()
        assert called == [1] and opened == ['https://example.com/key']          # 有 command 就不开浏览器
    finally:
        link.destroy()


def test_settings_page_shows_clickable_console_link_when_key_missing(window, settings_env, monkeypatch):
    from config_client import ClientConfig as Config
    from core.client import settings as store
    from core.client.gui import page_settings
    page = window._pages['settings']
    page.load_from_config()
    combo, options = page._combos['stt_provider']
    combo.set(options['aliyun'])
    page._combos['aliyun_region'][0].set('北京（国内站，dashscope）')
    monkeypatch.setattr(store, 'has_api_key', lambda prov=None: False)
    page._provider_changed()
    assert '还没有配置' in page._key_state.cget('text')
    assert page._key_link.winfo_manager() == 'pack'
    assert 'bailian.console.aliyun.com' in page._key_link._url
    assert '创建 Key' in page._key_link.cget('text')

    monkeypatch.setattr(store, 'has_api_key', lambda prov=None: True)
    page._refresh_key_state()
    assert page._key_link.winfo_manager() == ''                          # 配好 Key 后链接不再占位


def test_onboarding_walks_three_steps_saves_provider_and_key(window, monkeypatch):
    from core.client.gui import onboarding
    saved, keys = {}, []
    monkeypatch.setattr(onboarding.store, 'save', lambda path, values: (saved.update(values), values)[1])
    monkeypatch.setattr(onboarding.store, 'set_api_key', lambda path, key, prov: keys.append((key, prov)))
    monkeypatch.setattr(onboarding.store, 'has_api_key', lambda prov=None: bool(keys))

    dlg = onboarding.OnboardingDialog(window.root, window.ctx)
    try:
        assert dlg._step == 1 and '选择识别服务' in dlg._title.cget('text')
        dlg._provider.set('gemini')
        dlg._next()
        assert dlg._step == 2 and saved['stt_provider'] == 'gemini'
        assert 'aistudio.google.com' in dlg._open_link._url
        assert str(dlg._next_btn.cget('state')) == 'disabled'            # 没填 Key 不能进下一步
        dlg._key.set('sk-test-not-real')
        dlg._save_key()
        assert keys == [('sk-test-not-real', 'gemini')]
        dlg._next()
        assert dlg._step == 3 and '开始使用' in dlg._title.cget('text')
        done = []
        dlg.on_done = done.append
        dlg._finish()
        assert done == [True]
    finally:
        try:
            dlg.destroy()
        except tk.TclError:
            pass


# ---------------------------------------------------------------- HiDPI 图标与 Win32 HICON

def test_icon_ico_contains_dib_low_res_and_png_256_frames(tmp_path):
    """验证 assets/icon.ico 含多尺寸帧（<256 为标准 32-bit DIB 含 AND mask，256 为 PNG）且托盘不放大 16px 小图"""
    import struct
    from PIL import Image
    from core.ui.tray import _create_icon
    from scripts.make_icon import write_ico

    ico_path = Path(__file__).resolve().parents[1] / 'assets' / 'icon.ico'
    assert ico_path.is_file()
    data = ico_path.read_bytes()
    rsv, typ, count = struct.unpack_from('<HHH', data, 0)
    assert (rsv, typ) == (0, 1) and count >= 8

    found_sizes = set()
    for i in range(count):
        w, h, _cc, _res, _planes, bpp, size, offset = struct.unpack_from('<BBBBHHII', data, 6 + i * 16)
        w, h = w or 256, h or 256
        found_sizes.add(w)
        assert w == h and bpp == 32 and size > 0
        payload = data[offset:offset + size]
        if w >= 256:
            assert payload.startswith(b'\x89PNG\r\n\x1a\n')
        else:
            bi_size, bi_w, bi_h, bi_planes, bi_bpp, bi_comp = struct.unpack_from('<IiiHHI', payload, 0)
            assert (bi_size, bi_w, bi_h, bi_planes, bi_bpp, bi_comp) == (40, w, h * 2, 1, 32, 0)

    for required in (16, 20, 24, 32, 40, 48, 64, 96, 128, 256):
        assert required in found_sizes

    # 真实 icon.ico 加载到托盘为 64x64 RGBA
    tray_img = _create_icon(str(ico_path))
    assert tray_img.size == (64, 64) and tray_img.mode == 'RGBA'

    # 合成 16px(红) + 64px(绿) 的多帧 ICO，确认 _create_icon 命中 64px 帧而非放大 16px
    synth = tmp_path / 'synth.ico'
    write_ico(synth, [
        Image.new('RGBA', (16, 16), (220, 20, 20, 255)),
        Image.new('RGBA', (64, 64), (20, 180, 40, 255)),
    ])
    picked = _create_icon(str(synth))
    assert picked.size == (64, 64)
    r, g, b, a = picked.getpixel((32, 32))
    assert g > 150 and r < 60 and a == 255


def test_win32_utils_declares_64bit_icon_api_signatures(tmp_path):
    """验证 win32_utils 显式声明 64 位安全的图标相关 Win32 API 签名且空句柄/缺文件安全返回"""
    import ctypes
    from ctypes import wintypes
    import sys
    from core.client.gui import win32_utils as w32

    assert w32.destroy_icon(None) is False
    assert w32.destroy_icon(0) is False
    assert w32.set_window_icons(None, tmp_path / 'missing.ico') == (None, None)

    if sys.platform != 'win32':
        pytest.skip('仅在 Windows 验证 Win32 API 签名')

    user32, _, _ = w32._configure_win32_apis()
    assert user32 is not None
    assert user32.LoadImageW.argtypes == [
        wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
        ctypes.c_int, ctypes.c_int, wintypes.UINT,
    ]
    assert user32.LoadImageW.restype == wintypes.HANDLE
    assert user32.SendMessageW.argtypes == [
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
    ]
    assert user32.SendMessageW.restype == ctypes.c_ssize_t
    assert user32.DestroyIcon.argtypes == [wintypes.HICON]
    assert user32.DestroyIcon.restype == wintypes.BOOL
    if hasattr(user32, 'GetDpiForWindow'):
        assert user32.GetDpiForWindow.argtypes == [wintypes.HWND]
        assert user32.GetDpiForWindow.restype == wintypes.UINT
    if hasattr(user32, 'GetSystemMetricsForDpi'):
        assert user32.GetSystemMetricsForDpi.argtypes == [ctypes.c_int, wintypes.UINT]
        assert user32.GetSystemMetricsForDpi.restype == ctypes.c_int


def test_main_window_sets_hidpi_win32_icon_and_releases_on_close(tmp_path):
    """验证 MainWindow 设置高清 ICON_BIG (>=32px) 在 _reveal 后保持有效，且 close() 完整释放 HICON"""
    import ctypes
    from ctypes import wintypes
    import shutil
    import sys
    from core.client.gui import win32_utils as w32
    from core.client.gui.window import MainWindow

    src_assets = Path(__file__).resolve().parents[1] / 'assets'
    dst_assets = tmp_path / 'assets'
    dst_assets.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_assets / 'icon.ico', dst_assets / 'icon.ico')
    if (src_assets / 'icon.png').is_file():
        shutil.copy2(src_assets / 'icon.png', dst_assets / 'icon.png')

    try:
        win = MainWindow(tmp_path, FakeController(), use_tray=False, dark=False)
    except tk.TclError as e:
        pytest.skip(f'没有可用的图形环境: {e}')

    saved_handles = (None, None)
    try:
        assert len(win._icon_photos) >= 4
        if sys.platform == 'win32':
            class ICONINFO(ctypes.Structure):
                _fields_ = [
                    ('fIcon', wintypes.BOOL), ('xHotspot', wintypes.DWORD), ('yHotspot', wintypes.DWORD),
                    ('hbmMask', wintypes.HBITMAP), ('hbmColor', wintypes.HBITMAP),
                ]

            class BITMAP(ctypes.Structure):
                _fields_ = [
                    ('bmType', wintypes.LONG), ('bmWidth', wintypes.LONG), ('bmHeight', wintypes.LONG),
                    ('bmWidthBytes', wintypes.LONG), ('bmPlanes', wintypes.WORD), ('bmBitsPixel', wintypes.WORD),
                    ('bmBits', wintypes.LPVOID),
                ]

            user32 = ctypes.windll.user32
            gdi32 = ctypes.windll.gdi32
            user32.GetIconInfo.argtypes = [wintypes.HICON, ctypes.POINTER(ICONINFO)]
            user32.GetIconInfo.restype = wintypes.BOOL
            gdi32.GetObjectW.argtypes = [wintypes.HGDIOBJ, ctypes.c_int, wintypes.LPVOID]
            gdi32.GetObjectW.restype = ctypes.c_int

            def _icon_dims(hicon: int):
                ii = ICONINFO()
                if not hicon or not user32.GetIconInfo(hicon, ctypes.byref(ii)):
                    return None
                try:
                    bm = BITMAP()
                    assert gdi32.GetObjectW(ii.hbmColor, ctypes.sizeof(bm), ctypes.byref(bm)) > 0
                    return bm.bmWidth, bm.bmHeight
                finally:
                    if ii.hbmColor:
                        gdi32.DeleteObject(ii.hbmColor)
                    if ii.hbmMask:
                        gdi32.DeleteObject(ii.hbmMask)

            hwnd = w32.get_window_hwnd(win.root)
            assert hwnd
            big_init = user32.SendMessageW(hwnd, w32.WM_GETICON, w32.ICON_BIG, 0)
            sm_init = user32.SendMessageW(hwnd, w32.WM_GETICON, w32.ICON_SMALL, 0)
            assert big_init == win._win_icons[0] and sm_init == win._win_icons[1]
            big_dims = _icon_dims(big_init)
            sm_dims = _icon_dims(sm_init)
            assert big_dims is not None and big_dims[0] >= 32 and big_dims[1] >= 32
            assert sm_dims is not None and sm_dims[0] >= 16 and sm_dims[1] >= 16

            win._reveal()
            win.root.withdraw()
            big_after = user32.SendMessageW(hwnd, w32.WM_GETICON, w32.ICON_BIG, 0)
            big_after_dims = _icon_dims(big_after)
            assert big_after == win._win_icons[0]
            assert big_after_dims is not None and big_after_dims[0] >= 32 and big_after_dims[1] >= 32
            saved_handles = win._win_icons
    finally:
        win.close()

    assert win._win_icons == (None, None)
    if sys.platform == 'win32':
        for handle in saved_handles:
            if handle:
                ii = ICONINFO()
                assert user32.GetIconInfo(handle, ctypes.byref(ii)) == 0


# ---------------------------------------------------------------- v1.0.2 GUI 滚轮防护与悬浮条主题联动

def test_combobox_wheel_does_not_change_value_and_forwards_to_scrollpage(window):
    """未展开的 TCombobox 上滚轮绝不误改选项并转发给外层 ScrollPage；popdown / Tcl 路径字符串不抛异常也不带动背景页"""
    from types import SimpleNamespace
    from core.client.gui.widgets import _find_scroll_page, _is_combobox_popdown

    page = window._pages['settings']
    combo = page._combos['gui_theme'][0]
    before = combo.get()
    assert not page.bind('<Leave>')
    assert not page.bind('<Enter>')

    scrolled = []
    orig_scroll = page.scroll_wheel
    page.scroll_wheel = lambda ev: (scrolled.append(ev.delta), orig_scroll(ev))[1]
    try:
        window.root.tk.call('event', 'generate', str(combo), '<MouseWheel>', '-delta', -120)
        window.root.update_idletasks()
        assert combo.get() == before
        assert scrolled == [-120]

        popdown_str = f'{combo}.popdown.f.l'
        assert _is_combobox_popdown(popdown_str) is True
        ev_pop = SimpleNamespace(widget=popdown_str, delta=-120, x_root=None, y_root=None)
        assert _find_scroll_page(window.root, ev_pop) is None

        ev_unknown = SimpleNamespace(widget='.!nonexistent.!child', delta=-120, x_root=None, y_root=None)
        assert _find_scroll_page(window.root, ev_unknown) is None
    finally:
        page.scroll_wheel = orig_scroll


def test_overlay_follows_theme_and_updates_on_hot_switch(window, monkeypatch):
    """「正在听…」悬浮条彻底去掉写死暗色，联动当前深浅色/强调色并在热切主题时即时同步"""
    from core.client.gui import theme

    try:
        monkeypatch.setattr(theme, 'system_accent_color', lambda: '#107c10')
        window.apply_theme('winui3-light')
        cap = window.caption
        cap._ensure_window()
        cap._render()
        assert str(cap._label.cget('background')).lower() == window.palette.field.lower()
        assert str(cap._label.cget('foreground')).lower() == window.palette.text.lower()
        assert str(cap._stripe.cget('background')).lower() == window.palette.accent.lower()
        assert str(cap._label.cget('background')).lower() != '#1f2937'

        monkeypatch.setattr(theme, 'system_accent_color', lambda: '#e81123')
        window.apply_theme('winui3-dark')
        assert str(cap._label.cget('background')).lower() == window.palette.field.lower()
        assert str(cap._label.cget('foreground')).lower() == window.palette.text.lower()
        assert str(cap._stripe.cget('background')).lower() == window.palette.accent.lower()
    finally:
        monkeypatch.setattr(theme, 'system_accent_color', lambda: None)
        window.apply_theme('native')


