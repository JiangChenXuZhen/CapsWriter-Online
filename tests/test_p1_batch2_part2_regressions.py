# coding: utf-8
"""
P1-Batch2 第二组离线回归测试：
覆盖 H5（UDP HMAC 鉴权/防重放/端口独占/关闭释放）、
H10（Gemini Live 句中停顿静默锚点、duration<=0 中止 WS、Gemini Sync 上传轮询失败清理）、
H11（FileTranscriber 分片失败取消同级后再删 WAV、ffmpeg 加固与 BaseException 清理、to_thread 卸载）、
H12-Win32（64 位 HWND/HRGN 签名与 SetWindowRgn==0 DeleteObject 防泄漏）、
H13（llm_error_handler 移除 finish_last_toast、Tray 互斥锁/异步派发/锚定 base_dir）、
H14-HistoryPage（空查询走索引、HistoryPage 后台异步刷新与序号防乱序回写）。
"""
from __future__ import annotations

import asyncio
import ctypes
from ctypes import wintypes
import socket
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import numpy as np
import pytest


# =============================================================================
# H5: UDP 鉴权、防重放、Windows SO_EXCLUSIVEADDRUSE、reload_shortcuts 停旧实例
# =============================================================================

def test_h5_udp_auth_replay_exclusive_socket_and_reload_stop(monkeypatch):
    from config_client import ClientConfig as Config
    from core.client.app import CapsWriterClient
    from core.client.udp.udp_control import (
        UDPController,
        is_loopback_addr,
        sign_udp_command,
    )

    assert is_loopback_addr('127.0.0.1') is True
    assert is_loopback_addr('localhost') is True
    assert is_loopback_addr('::1') is True
    assert is_loopback_addr('0.0.0.0') is False
    assert is_loopback_addr('192.168.1.50') is False

    mgr = SimpleNamespace(state=SimpleNamespace(), tasks={})
    ctrl = UDPController(mgr)

    # 1. 绑定非回环地址且无密钥时必须拒绝启动
    monkeypatch.setattr(Config, 'udp_control_addr', '0.0.0.0')
    monkeypatch.setattr(Config, 'udp_control_secret', '')
    monkeypatch.delenv('CAPSWRITER_UDP_SECRET', raising=False)
    assert ctrl.start() is False
    assert ctrl.running is False

    # 2. 配置共享密钥后：拒绝明文、伪造签名、过期时间戳与重放报文
    secret = 'unit-test-udp-secret-key'
    monkeypatch.setattr(Config, 'udp_control_addr', '127.0.0.1')
    monkeypatch.setattr(Config, 'udp_control_secret', secret)
    monkeypatch.setattr(Config, 'udp_control_replay_window', 30.0)

    now = 1735600000.0
    assert ctrl._verify_packet(b'START', ('127.0.0.1', 5000), now=now) is None
    assert ctrl._verify_packet(f'START|{int(now)}|n1|deadbeef'.encode(), ('127.0.0.1', 5000), now=now) is None

    expired_pkt = sign_udp_command('START', secret, ts=int(now - 120), nonce='old')
    assert ctrl._verify_packet(expired_pkt, ('127.0.0.1', 5000), now=now) is None

    good_pkt = sign_udp_command('START', secret, ts=int(now), nonce='nonce-1')
    assert ctrl._verify_packet(good_pkt, ('127.0.0.1', 5000), now=now) == 'START'
    # 同一报文重放必须被拒绝
    assert ctrl._verify_packet(good_pkt, ('127.0.0.1', 5000), now=now + 1.0) is None

    # 3. Windows 下必须设置 SO_EXCLUSIVEADDRUSE 且不得开启 SO_REUSEADDR
    sock = ctrl._create_bound_socket('127.0.0.1', 0)
    try:
        if sys.platform == 'win32' and hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            assert sock.getsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE) != 0
            assert sock.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR) == 0
    finally:
        sock.close()

    # 4. 通过 ShortcutManager 线程安全接口触发启停（STOP 保持 restore_key=False）
    calls = []
    safe_mgr = SimpleNamespace(
        trigger_remote_start=lambda source='': calls.append(('start', source)),
        trigger_remote_stop=lambda source='': calls.append(('stop', source)),
    )
    ctrl2 = UDPController(safe_mgr)
    ctrl2._handle_command('START', ('127.0.0.1', 1234))
    ctrl2._handle_command('STOP', ('127.0.0.1', 1234))
    assert calls == [('start', 'UDP 127.0.0.1:1234'), ('stop', 'UDP 127.0.0.1:1234')]

    # 5. reload_shortcuts 关闭 udp_control 时必须停止旧 UDPController（M7）
    old_udp = MagicMock()
    old_sc = MagicMock()
    dummy_app = object.__new__(CapsWriterClient)
    dummy_app.udp = old_udp
    dummy_app.shortcut = old_sc
    monkeypatch.setattr(Config, 'udp_control', False)
    monkeypatch.setattr(Config, 'shortcuts', [])
    monkeypatch.setattr('core.client.app.ShortcutManager', lambda app, scs: MagicMock())
    new_udp_mock = MagicMock()
    monkeypatch.setattr('core.client.app.UDPController', lambda sc: new_udp_mock)
    dummy_app.reload_shortcuts()
    old_udp.stop.assert_called_once()
    old_sc.stop.assert_called_once()
    new_udp_mock.start.assert_not_called()


# =============================================================================
# H10: Gemini Live 停顿锚点、duration<=0 中止 WS、Gemini Sync 上传轮询清理
# =============================================================================

async def test_h10_gemini_live_wait_final_anchors_to_t_sent():
    from core.client.stt.gemini_live import GeminiLiveSession

    sess = object.__new__(GeminiLiveSession)
    now = time.time()
    # 模拟句中停顿：3 秒前收到前半句，刚松手发送完音频（_t_sent = now）
    sess._finals = ['前半句']
    sess._t_last_final = now - 3.0
    sess._t_sent = now
    sess._t_complete = 0.0

    async def late_second_half():
        await asyncio.sleep(0.15)
        sess._finals.append('后半句')
        sess._t_last_final = time.time()
        sess._t_complete = time.time()

    recv_task = asyncio.create_task(late_second_half())
    await sess._wait_final(recv_task)
    assert ''.join(sess._finals) == '前半句后半句'


async def test_h10_recorder_finalize_aborts_zero_duration_session():
    from core.client.audio.recorder import AudioRecorder
    from core.client.state import ClientState

    loop = asyncio.get_running_loop()
    state = ClientState()
    app = SimpleNamespace(
        loop=loop,
        state=state,
        stream=SimpleNamespace(sample_rate=48000),
        diary=SimpleNamespace(write=lambda *a, **k: None),
        stt=SimpleNamespace(notify_error=lambda e: None),
    )
    rec = AudioRecorder(app)
    rec.task_id = 'zero-dur-task'
    rec._start_time = time.time()

    aborted = []
    fake_session = SimpleNamespace(duration=0.0, abort=lambda: aborted.append(True))
    fut = loop.create_future()
    await rec._finalize(fake_session, fut, start_error=None, silent=False)

    assert aborted == [True]
    assert fut.done() and fut.result() is None


async def test_h10_gemini_sync_upload_cleans_remote_file_on_poll_error_and_timeout(monkeypatch):
    from core.client.stt import gemini_sync as gs
    from core.client.stt.errors import SttNetworkError, SttTimeoutError

    async def _noop_sleep(_):
        return None

    monkeypatch.setattr(gs, 'get_api_key', lambda: 'test-gemini-key')
    monkeypatch.setattr(gs.asyncio, 'sleep', _noop_sleep)

    deleted = []
    backend = gs.GeminiSyncBackend(model='gemini-test')

    async def spy_delete(name: str):
        deleted.append(name)

    monkeypatch.setattr(backend, '_delete_file', spy_delete)

    class FakeResp:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload
            self.text = str(payload)

        def json(self):
            return self._payload

    # 1. 轮询抛 httpx.ConnectError -> 映射为可重试 SttNetworkError 并删除云端文件
    class ClientPollError:
        async def post(self, *a, **k):
            return FakeResp(200, {'file': {'uri': 'https://example/f1', 'name': 'files/f1', 'state': 'PROCESSING'}})

        async def get(self, *a, **k):
            raise httpx.ConnectError('network down')

    with pytest.raises(SttNetworkError):
        await backend._upload(ClientPollError(), b'audio', 'audio/flac')
    assert deleted == ['files/f1']

    # 2. 轮询超时（始终 PROCESSING）-> 抛 SttTimeoutError 并删除云端文件
    deleted.clear()
    fake_clock = {'t': 1000.0}

    def fake_time():
        fake_clock['t'] += 40.0
        return fake_clock['t']

    monkeypatch.setattr(gs.time, 'time', fake_time)

    class ClientAlwaysProcessing:
        async def post(self, *a, **k):
            return FakeResp(200, {'file': {'uri': 'https://example/f2', 'name': 'files/f2', 'state': 'PROCESSING'}})

        async def get(self, *a, **k):
            return FakeResp(200, {'state': 'PROCESSING'})

    with pytest.raises(SttTimeoutError):
        await backend._upload(ClientAlwaysProcessing(), b'audio', 'audio/flac')
    assert deleted == ['files/f2']


# =============================================================================
# H11: FileTranscriber 分片取消、ffmpeg 参数/取消清理、to_thread 卸载
# =============================================================================

async def test_h11_file_transcriber_cancels_siblings_before_deleting_wav(monkeypatch, tmp_path: Path):
    from core.client.stt.errors import SttNetworkError
    from core.client.stt.options import SttOptions
    from core.client.transcribe.chunker import Chunk
    from core.client.transcribe.file_transcriber import FileTranscriber

    src = tmp_path / 'sample.mp3'
    src.write_bytes(b'fake')
    wav = tmp_path / 'tmp_audio.wav'
    wav.write_bytes(b'RIFF0000')

    order = []

    class FakeSync:
        name = 'fake'

        async def transcribe(self, audio, mime, opts, **kw):
            if audio == b'chunk0':
                await asyncio.sleep(0.02)
                raise SttNetworkError('chunk 0 failed')
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                # 被取消时临时 WAV 必须尚未被外层删除
                order.append(('sibling_cancelled', wav.exists()))
                raise

    app = SimpleNamespace(
        state=SimpleNamespace(),
        stt=SimpleNamespace(
            sync_backend=FakeSync(),
            audio_format='wav',
            notify_error=lambda e: None,
        ),
    )
    ft = FileTranscriber(app, src)
    ft._wav_path = wav
    monkeypatch.setattr(ft, '_prepare_chunk_audio', lambda c: (f'chunk{c.index}'.encode(), 'audio/wav'))

    chunks = [Chunk(index=0, start=0.0, end=5.0), Chunk(index=1, start=4.0, end=9.0)]
    tokens, stamps = await ft._transcribe_chunks(chunks, SttOptions(language_codes=['zh'], provider='aliyun'))
    assert (tokens, stamps) == (None, None)
    assert order == [('sibling_cancelled', True)]
    ft._cleanup_wav()
    assert not wav.exists()


async def test_h11_extract_audio_uses_nostdin_resolve_and_kills_on_cancel(monkeypatch, tmp_path: Path):
    from core.client.transcribe import file_transcriber as ft_mod
    from core.client.transcribe.media_tool import MediaTool

    src = tmp_path / '-weird-name.mp3'
    src.write_bytes(b'data')

    # MediaTool.build_ffmpeg_cmd 也使用 -nostdin + resolve()
    cmd_tool = MediaTool.build_ffmpeg_cmd(src)
    assert '-nostdin' in cmd_tool
    assert str(src.resolve()) in cmd_tool

    captured = {}
    killed = []

    class HangingProc:
        returncode = None

        async def communicate(self):
            await asyncio.sleep(10.0)
            return b'', b''

        def kill(self):
            killed.append(True)
            self.returncode = -9

        async def wait(self):
            return -9

    async def fake_exec(*cmd, **kwargs):
        captured['cmd'] = cmd
        captured['kwargs'] = kwargs
        return HangingProc()

    monkeypatch.setattr(ft_mod.asyncio, 'create_subprocess_exec', fake_exec)

    app = SimpleNamespace(state=SimpleNamespace(), stt=SimpleNamespace())
    ft = ft_mod.FileTranscriber(app, src)
    task = asyncio.create_task(ft._extract_audio())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert '-nostdin' in captured['cmd']
    assert str(src.resolve()) in captured['cmd']
    assert captured['kwargs']['stdin'] == asyncio.subprocess.DEVNULL
    assert killed == [True]
    # 临时 WAV 必须在 CancelledError 清理中被删除
    tmp_wav = Path(captured['cmd'][-1])
    assert not tmp_wav.exists()


# =============================================================================
# H12-Win32: 64 位 HWND / HRGN 签名与 SetWindowRgn 失败 DeleteObject 防泄漏
# =============================================================================

@pytest.mark.skipif(sys.platform != 'win32', reason='Win32 only')
def test_h12_win32_64bit_signatures_and_hrgn_cleanup(monkeypatch):
    from core.client.gui import win32_utils as w32

    user32, gdi32, dwmapi = w32._configure_win32_apis()
    assert user32.GetParent.argtypes == [wintypes.HWND]
    assert user32.GetParent.restype == wintypes.HWND
    assert user32.GetWindowLongW.argtypes == [wintypes.HWND, ctypes.c_int]
    assert user32.SetWindowLongW.argtypes == [wintypes.HWND, ctypes.c_int, ctypes.c_long]
    assert user32.SetWindowRgn.argtypes == [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
    assert gdi32.CreateRoundRectRgn.restype == wintypes.HRGN
    assert gdi32.DeleteObject.argtypes == [wintypes.HGDIOBJ]
    if dwmapi is not None:
        assert dwmapi.DwmSetWindowAttribute.argtypes[0] == wintypes.HWND

    # 模拟 64 位高地址 HWND (> 0x7FFFFFFF) 与 SetWindowRgn 返回 0 必须 DeleteObject
    high_hwnd = 0x1_0000_ABCD
    fake_rgn = 0x2_0000_5678
    deleted_rgns = []
    rgn_result = {'ok': 0}

    fake_user32 = SimpleNamespace(
        GetParent=lambda wid: high_hwnd,
        SetWindowRgn=lambda hwnd, rgn, redraw: rgn_result['ok'],
    )
    fake_gdi32 = SimpleNamespace(
        CreateRoundRectRgn=lambda *a: fake_rgn,
        DeleteObject=lambda obj: deleted_rgns.append(obj) or 1,
    )
    monkeypatch.setattr(w32, '_configure_win32_apis', lambda: (fake_user32, fake_gdi32, None))

    dummy_widget = SimpleNamespace(winfo_id=lambda: 0x100)
    assert w32.get_window_hwnd(dummy_widget) == high_hwnd

    # SetWindowRgn == 0 -> 必须释放 HRGN
    assert w32.set_rounded_window_region(dummy_widget, 200, 40, 12) is False
    assert deleted_rgns == [fake_rgn]

    # SetWindowRgn != 0 -> 系统接管，不得释放
    deleted_rgns.clear()
    rgn_result['ok'] = 1
    assert w32.set_rounded_window_region(dummy_widget, 200, 40, 12) is True
    assert deleted_rgns == []


# =============================================================================
# H13: Toast 错误路径修复 + pystray 加锁 + 异步派发 + hot.txt 锚定 base_dir
# =============================================================================

def test_h13_toast_error_handler_no_finish_last_toast_and_tray_thread_safety(monkeypatch, tmp_path: Path):
    from core.client.gui.tray import Tray
    from core.client.llm.llm_error_handler import show_error_notification
    from core.client.llm.llm_exceptions import AuthenticationErrorWrapper
    from core.client.manager.tray_manager import TrayManager
    from core.ui import tray as ui_tray

    # 1. show_error_notification 不再调用不存在的 finish_last_toast()
    added = []

    class FakeToastMgr:
        def add_message(self, msg):
            added.append(msg)
            return 'm1'

    import importlib
    toast_mod = importlib.import_module('core.ui.toast')
    monkeypatch.setattr(toast_mod, 'ToastMessageManager', lambda: FakeToastMgr())
    show_error_notification(AuthenticationErrorWrapper(Exception('bad key')), role_name='assistant')
    assert len(added) == 1
    assert added[0].streaming is False

    # 2. gui/tray.py::Tray 多线程并发读写与 stop() 互斥安全 + 异步派发
    reopened = []
    ctx = SimpleNamespace(
        controller=SimpleNamespace(app=None, reopen_audio=lambda: reopened.append(True)),
        bridge=SimpleNamespace(post=lambda *a, **k: None),
        base_dir=tmp_path,
    )
    tray = Tray(ctx, lambda: None, lambda: None)
    tray._idle_image = 'idle'
    tray._rec_image = 'rec'

    stop_calls = []

    class FakeIcon:
        def __init__(self):
            self.icon = None
            self.title = ''

        def notify(self, msg, title):
            pass

        def stop(self):
            stop_calls.append(True)

    tray.icon = FakeIcon()
    tray.running = True
    errors = []

    def churn():
        try:
            for i in range(50):
                tray.set_recording(i % 2 == 0)
                tray.set_tooltip(f'status-{i}')
                tray.notify('hi')
        except Exception as e:
            errors.append(e)

    t1 = threading.Thread(target=churn)
    t2 = threading.Thread(target=tray.stop)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert errors == []
    assert stop_calls == [True]
    assert tray.icon is None

    # 重开音频走 controller.reopen_audio()
    tray._app_call('_restart_audio')()
    assert reopened == [True]

    # 3. TrayManager: _restart_audio 异步派发 + _add_hotword 锚定 base_dir（不受 CWD 影响）
    reopen_thread = []
    done = threading.Event()

    def fake_reopen():
        reopen_thread.append(threading.current_thread())
        done.set()

    app = SimpleNamespace(
        base_dir=tmp_path,
        stream=SimpleNamespace(reopen=fake_reopen),
        hotword=None,
    )
    tm = TrayManager(app)
    tm._restart_audio()
    assert done.wait(2.0)
    assert reopen_thread[0] is not threading.current_thread()

    other_dir = tmp_path / 'elsewhere'
    other_dir.mkdir()
    monkeypatch.chdir(other_dir)
    opened_paths = []
    monkeypatch.setattr('core.client.manager.tray_manager.os.startfile', lambda p: opened_paths.append(p))
    tm._add_hotword()
    assert opened_paths == [str((tmp_path / 'hot.txt').resolve())]

    # 4. core/ui/tray.py::stop_tray() 加锁并设置 should_exit
    ui_stop = []
    fake_sys = SimpleNamespace(should_exit=False, stop_icon=lambda: (setattr(fake_sys, 'should_exit', True), ui_stop.append(True)))
    monkeypatch.setattr(ui_tray, '_tray_instance', fake_sys)
    ui_tray.stop_tray()
    assert fake_sys.should_exit is True
    assert ui_stop == [True]
    assert ui_tray._tray_instance is None


# =============================================================================
# H14-HistoryPage: 空查询走索引、后台异步刷新、序号防乱序回写
# =============================================================================

def test_h14_history_empty_query_uses_index_and_async_reload_drops_stale(tmp_path: Path):
    from core.client.gui import page_history as ph_mod
    from core.client.gui import theme
    from core.client.gui.bridge import UiBridge
    from core.client.gui.context import Ctx
    from core.client.history import HistoryStore

    store = HistoryStore(tmp_path)
    store.add('第一条记录', 1735600001.0, task_id='t1')
    store.add('第二条关键词', 1735600002.0, task_id='t2')

    # 1. 空查询省略 LIKE，SQLite 执行计划直接走 records_time 索引
    with store._connect() as db:
        plan = db.execute(
            'EXPLAIN QUERY PLAN SELECT * FROM records ORDER BY ts DESC, id LIMIT 100 OFFSET 0'
        ).fetchall()
    plan_text = ' '.join(str(row[-1]) for row in plan)
    assert 'records_time' in plan_text

    total_all, rows_all = store.search('')
    assert total_all == 2 and len(rows_all) == 2
    total_hit, rows_hit = store.search('关键词')
    assert total_hit == 1 and rows_hit[0]['text'] == '第二条关键词'

    # 2. HistoryPage.reload_async() 在后台线程执行查询与文件检测，且丢弃过期序号结果
    root = tk.Tk()
    root.withdraw()
    bridge = UiBridge(root)
    ctx = Ctx(root=root, palette=theme.current(), bridge=bridge, controller=SimpleNamespace(), base_dir=tmp_path)
    page = ph_mod.HistoryPage(root, ctx)
    if page._import_job is not None:
        page.after_cancel(page._import_job)
        page._import_job = None

    try:
        fetch_threads = []
        orig_fetch = page._fetch_page_data

        def spy_fetch(query, offset, limit=ph_mod.PAGE_SIZE, timeout=0.5):
            fetch_threads.append(threading.current_thread())
            return orig_fetch(query, offset, limit=limit, timeout=timeout)

        page._fetch_page_data = spy_fetch
        store.add('第三条异步记录', 1735600003.0, task_id='t3')

        assert page.reload_async() is True
        assert page._reload_thread is not None
        page._reload_thread.join(timeout=2.0)
        bridge._poll()

        assert len(fetch_threads) == 1
        assert fetch_threads[0] is not threading.current_thread()
        assert len(page._tree.get_children()) == 3

        # 序号防乱序：用过期的 seq 调用 _finish_async_reload 绝不覆盖当前页面
        stale_seq = page._reload_seq - 1
        page._finish_async_reload(stale_seq, '', 0, 1, [rows_all[0]], {rows_all[0]['id']: '—'}, None)
        assert len(page._tree.get_children()) == 3
    finally:
        page.stop_background()
        bridge.close()
        root.destroy()
