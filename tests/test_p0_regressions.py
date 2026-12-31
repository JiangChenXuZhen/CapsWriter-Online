# coding: utf-8
"""P0 止血修复（C1、C3、C4、C5、H1、H2）离线回归测试。"""

from __future__ import annotations

import asyncio
import json
import logging
import pickle
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest


# ---------------------------------------------------------------- C1: SingleInstance JSON IPC


def test_c1_decode_rejects_pickle_oversized_and_disallowed_cmds():
    from core import single_instance as si

    evil_pickle = pickle.dumps({'cmd': 'quit'})
    assert si._decode_message(evil_pickle) is None
    assert si._decode_message(b'not-json') is None
    assert si._decode_message(b'[]') is None
    assert si._decode_message(b'{"cmd": "exec", "arg": "calc"}') is None
    assert si._decode_message(b'{"cmd": "files", "paths": [123]}') is None
    assert si._decode_message(b'x' * (si.MAX_MESSAGE_BYTES + 1)) is None

    assert si._decode_message(b'{"cmd": "show", "extra": 1}') == {'cmd': 'show'}
    assert si._decode_message(b'{"cmd": "quit"}') == {'cmd': 'quit'}
    assert si._decode_message(b'{"cmd": "files", "paths": ["a.mp3", "b.wav"]}') == {
        'cmd': 'files',
        'paths': ['a.mp3', 'b.wav'],
    }


def test_c1_listener_and_notify_use_json_bytes_and_session_authkey(monkeypatch, tmp_path):
    from core import single_instance as si

    key_file = tmp_path / 'ipc.key'
    monkeypatch.setattr(si, '_authkey_path', lambda: key_file)

    captured = {}
    sent_payloads = []
    received = []
    done = threading.Event()

    class FakeServerConn:
        def __init__(self, payload):
            self._payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def recv(self):
            raise AssertionError('绝不能调用 pickle recv()')

        def recv_bytes(self, maxlength=None):
            assert maxlength == si.MAX_MESSAGE_BYTES
            return self._payload

    payload_queue = [
        pickle.dumps({'cmd': 'quit'}),                  # 必须被拒绝
        b'{"cmd": "evil"}',                             # 非白名单命令，必须被拒绝
        b'{"cmd": "files", "paths": ["a.wav"]}',        # 合法 JSON，必须被投递
    ]

    class FakeListener:
        def __init__(self, address, family=None, authkey=None):
            captured['listener_authkey'] = authkey

        def accept(self):
            if payload_queue:
                return FakeServerConn(payload_queue.pop(0))
            done.wait(2.0)
            raise OSError('closed')

        def close(self):
            pass

    class FakeClientConn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def send(self, obj):
            raise AssertionError('绝不能调用 pickle send()')

        def send_bytes(self, data):
            sent_payloads.append(data)

    def fake_client(address, family=None, authkey=None):
        captured['client_authkey'] = authkey
        return FakeClientConn()

    monkeypatch.setattr(si, 'Listener', FakeListener)
    monkeypatch.setattr(si, 'Client', fake_client)

    inst = si.SingleInstance()
    inst.listen(lambda m: (received.append(m), done.set()))
    try:
        assert done.wait(3.0)
        assert received == [{'cmd': 'files', 'paths': ['a.wav']}]
        assert key_file.is_file() and len(key_file.read_bytes()) == 32
        assert captured['listener_authkey'] == key_file.read_bytes()

        assert si.SingleInstance.notify_existing({'cmd': 'show'}) is True
        assert captured['client_authkey'] == captured['listener_authkey']
        assert json.loads(sent_payloads[0].decode('utf-8')) == {'cmd': 'show'}
        assert si.SingleInstance.notify_existing({'cmd': 'invalid'}) is False
    finally:
        inst.close()


def test_c1_acquire_returns_false_when_create_mutex_returns_null(monkeypatch):
    from core import single_instance as si

    class FakeKernel32:
        class _Fn:
            restype = None
            argtypes = None

            def __call__(self, *a):
                return 0

        CreateMutexW = _Fn()

    monkeypatch.setattr(si.ctypes, 'WinDLL', lambda *a, **k: FakeKernel32())
    monkeypatch.setattr(si.ctypes, 'get_last_error', lambda: 5)
    assert si.SingleInstance().acquire() is False


# ---------------------------------------------------------------- C3: PortAudio safe recovery


def test_c3_finished_callback_never_reopens_synchronously_and_coalesces(monkeypatch):
    from core.client.audio import stream as sm

    callback_thread = threading.current_thread()
    reopen_threads = []
    reopen_done = threading.Event()

    app = SimpleNamespace(loop=None, state=SimpleNamespace(recording=False, stream=None, queue_in=None))
    mgr = sm.AudioStreamManager(app)
    mgr._running = True
    mgr.REOPEN_DEBOUNCE = 0.02
    mgr.REOPEN_BACKOFFS = (0.01, 0.01)

    def fake_reopen(*, reload_portaudio=True):
        reopen_threads.append(threading.current_thread())
        reopen_done.set()
        return object()

    monkeypatch.setattr(mgr, 'reopen', fake_reopen)

    # 连续触发多次 finished_callback：同步不执行 reopen，且只合并成一次后台恢复
    mgr._on_stream_finished()
    mgr._on_stream_finished()
    mgr._on_stream_finished()
    assert reopen_threads == []
    assert reopen_done.wait(2.0)
    assert len(reopen_threads) == 1
    assert reopen_threads[0] is not callback_thread


def test_c3_reopen_never_calls_dlclose_and_recovery_stops_after_cap(monkeypatch):
    from core.client.audio import stream as sm

    calls = []
    errors = []

    class FakeFFI:
        def dlclose(self, *a):
            raise AssertionError('禁止在 reopen 中 dlclose(sd._lib)')

    monkeypatch.setattr(sm.sd, '_ffi', FakeFFI(), raising=False)
    monkeypatch.setattr(sm.sd, '_terminate', lambda: calls.append('terminate'))
    monkeypatch.setattr(sm.sd, '_initialize', lambda: calls.append('initialize'))
    monkeypatch.setattr(sm.sd, 'query_devices', lambda kind='input': (_ for _ in ()).throw(sm.sd.PortAudioError('no mic')))
    monkeypatch.setattr(sm.time, 'sleep', lambda _: None)
    unsub = sm.bus.subscribe('error', lambda message: errors.append(message))
    try:
        app = SimpleNamespace(loop=None, state=SimpleNamespace(recording=False, stream=None, queue_in=None))
        mgr = sm.AudioStreamManager(app)
        mgr._running = True
        mgr.REOPEN_DEBOUNCE = 0.005
        mgr.REOPEN_BACKOFFS = (0.005, 0.005, 0.005)
        mgr._on_stream_finished()
        t = mgr._recover_thread
        assert t is not None
        t.join(timeout=2.0)
        assert not t.is_alive()
        assert calls.count('terminate') == 3
        assert calls.count('initialize') == 3
        assert any('自动恢复失败' in m for m in errors)
    finally:
        unsub()


# ---------------------------------------------------------------- C4: ToastMessageManager Tk-thread queue


async def test_c4_toast_operations_only_touch_widgets_on_tk_thread(monkeypatch):
    from core.ui import toast_manager as tm

    tk_thread = threading.current_thread()
    ops = []

    class FakeTkWidget:
        def __init__(self):
            self.alive = True
            self.bindings = {}

        def bind(self, event, cb, add=None):
            self.bindings[event] = cb

        def winfo_exists(self):
            assert threading.current_thread() is tk_thread
            return self.alive

        def destroy(self):
            assert threading.current_thread() is tk_thread
            self.alive = False

    class FakeToastWindow:
        def __init__(self, root, text, *a, streaming=False, **kw):
            assert threading.current_thread() is tk_thread
            self.window = FakeTkWidget()
            self.streaming = streaming
            self.texts = [text]
            self.finished = False
            ops.append(('create', text))

        def update_text(self, text):
            assert threading.current_thread() is tk_thread
            self.texts.append(text)
            ops.append(('update', text))

        def finish(self):
            assert threading.current_thread() is tk_thread
            self.finished = True
            ops.append(('finish',))

    class FakeRoot:
        def after(self, ms, fn):
            return 'job'

    monkeypatch.setattr(tm, 'ToastWindowText', FakeToastWindow)
    # 独立构造一个管理器实例，避免干扰全局 Tk 单例
    mgr = object.__new__(tm.ToastMessageManager)
    mgr._initialized = False
    saved_inst, saved_root = tm.ToastMessageManager._instance, tm.ToastMessageManager._external_root
    tm.ToastMessageManager._external_root = FakeRoot()
    try:
        mgr.__init__()
        msg = tm.ToastMessage(text='init', streaming=True)
        msg_id = mgr.add_message(msg)

        # 从后台线程并发投递多次 update、finish、close：此时绝不直接触碰窗口
        def bg_worker():
            mgr.update_toast(msg_id, 'chunk-1')
            mgr.update_toast(msg_id, 'chunk-2')
            mgr.update_toast(msg_id, 'chunk-3')
            mgr.finish_toast(msg_id)

        t = threading.Thread(target=bg_worker)
        t.start()
        t.join()
        assert ops == []

        # 在 Tk 线程消费队列：连续 update 合并为 chunk-3，且全部在 tk_thread 执行
        mgr._process_queue()
        win = await mgr.wait_for_window(msg_id, timeout=0.5)
        assert win is not None
        assert ops == [('create', 'init'), ('update', 'chunk-3'), ('finish',)]

        # 子控件 <Destroy> 冒泡不得误删活跃窗口
        child_event = SimpleNamespace(widget=object())
        win.window.bindings['<Destroy>'](child_event)
        assert win in mgr.active_windows

        # 从后台线程关闭窗口，同样走队列在 Tk 线程销毁
        t2 = threading.Thread(target=lambda: mgr.close_toast(msg_id))
        t2.start()
        t2.join()
        assert win.window.alive is True
        mgr._process_queue()
        assert win.window.alive is False
        assert mgr.active_windows == []
    finally:
        tm.ToastMessageManager._instance = saved_inst
        tm.ToastMessageManager._external_root = saved_root


# ---------------------------------------------------------------- C5: Single-active recording session


async def test_c5_concurrent_shortcuts_and_cancel_isolation():
    from core.client.shortcut.shortcut_config import Shortcut
    from core.client.shortcut.task import ShortcutTask
    from core.client.shortcut.event_handler import ShortcutEventHandler
    from core.client.state import ClientState
    from core.client.udp.udp_control import UDPController

    loop = asyncio.get_running_loop()
    started_recorders = []

    class FakeRecorder:
        def __init__(self, app, *, queue_in=None):
            self.app = app
            self.queue_in = queue_in
            self.events = []
            self.cancelled = False
            started_recorders.append(self)

        async def record_and_send(self):
            try:
                while True:
                    item = await self.queue_in.get()
                    self.events.append(item)
                    if item['type'] == 'finish':
                        break
            except asyncio.CancelledError:
                self.cancelled = True
                while not self.queue_in.empty():
                    self.queue_in.get_nowait()
                raise

    app = SimpleNamespace(loop=loop)
    app.state = ClientState(app=app)
    sc1 = Shortcut(key='caps_lock', type='keyboard', suppress=False, hold_mode=True)
    sc2 = Shortcut(key='x2', type='mouse', suppress=True, hold_mode=True)
    task1 = ShortcutTask(app, sc1, recorder_class=FakeRecorder)
    task2 = ShortcutTask(app, sc2, recorder_class=FakeRecorder)
    # 屏蔽控制台动画
    task1._status = SimpleNamespace(start=lambda: None, stop=lambda: None)
    task2._status = SimpleNamespace(start=lambda: None, stop=lambda: None)
    restored = []
    task1._restore_key = lambda: restored.append('caps_lock')

    # 1. 空任务取消/重复取消不能抛 AttributeError
    task1.cancel()
    task1.cancel()

    # 2. 两个快捷键几乎同时按下：只有一个能赢得单活会话
    handler = ShortcutEventHandler({'caps_lock': task1, 'x2': task2}, pool=None, emulator=None)
    handler.handle_keydown('caps_lock', task1)
    handler.handle_keydown('x2', task2)
    await asyncio.sleep(0.02)
    assert task1.is_recording is True
    assert task2.is_recording is False
    assert len(started_recorders) == 1

    # 3. 音频数据仅投递到当前会话专属队列；取消 session 1 后立即启动 session 2 不互串
    app.state.enqueue_audio(np.ones((10, 1), dtype=np.float32), 1.0)
    task1.cancel()
    assert task2.launch() is True
    app.state.enqueue_audio(np.full((10, 1), 2.0, dtype=np.float32), 2.0)
    task2.finish()
    await asyncio.sleep(0.05)

    assert len(started_recorders) == 2
    rec1, rec2 = started_recorders
    assert rec1.queue_in is not rec2.queue_in
    assert rec1.cancelled is True
    assert [e['type'] for e in rec2.events] == ['begin', 'data', 'finish']
    assert float(rec2.events[1]['data'][0, 0]) == pytest.approx(2.0)

    # 4. UDP START/STOP：STOP 走 restore_key=False 不误翻 CapsLock
    udp = UDPController(SimpleNamespace(state=app.state, tasks={'caps_lock': task1, 'x2': task2}))
    udp._handle_command('START', ('127.0.0.1', 9999))
    await asyncio.sleep(0.02)
    assert task1.is_recording is True
    udp._handle_command('START', ('127.0.0.1', 9999))  # 重复 START 必须被忽略
    assert len(started_recorders) == 3
    udp._handle_command('STOP', ('127.0.0.1', 9999))
    await asyncio.sleep(0.02)
    assert task1.is_recording is False
    assert restored == []


# ---------------------------------------------------------------- H1: SQLite WAL + singleton + graceful shutdown


def test_h1_history_store_singleton_wal_and_batched_import(tmp_path, monkeypatch):
    from core.client.history import HistoryStore
    from core.client.diary.diary_writer import DiaryWriter

    s1 = HistoryStore(tmp_path)
    s2 = HistoryStore(tmp_path)
    writer = DiaryWriter(tmp_path)
    assert s1 is s2 is writer.history

    # 验证开启了 WAL 与 NORMAL synchronous
    conn = sqlite3.connect(s1.path)
    try:
        assert conn.execute('PRAGMA journal_mode').fetchone()[0].lower() == 'wal'
    finally:
        conn.close()

    # 构造 50 条旧日记，验证分批事务提交而非逐行建连
    diary_dir = tmp_path / '2026' / '11'
    diary_dir.mkdir(parents=True)
    lines = [f'12:00:{i:02d} 历史句子 {i}\n\n' for i in range(50)]
    (diary_dir / '05.md').write_text(''.join(lines), encoding='utf-8')

    connect_count = 0
    orig_connect = s1._connect

    def counting_connect(*a, **kw):
        nonlocal connect_count
        connect_count += 1
        return orig_connect(*a, **kw)

    monkeypatch.setattr(s1, '_connect', counting_connect)
    imported = s1.import_legacy(batch_size=200)
    assert imported == 50
    # before count + 1 批写入 + after count = 3 次连接（远小于旧版的 52 次）
    assert connect_count <= 4

    # 验证协作式停止事件能立即打断导入
    stop_ev = threading.Event()
    stop_ev.set()
    assert s1.import_legacy(stop_event=stop_ev) == 0


def test_h1_app_stop_is_thread_safe_idempotent_and_awaits_stt_aclose():
    from core.client.app import CapsWriterClient

    loop = asyncio.new_event_loop()
    events = []
    ready = threading.Event()

    class FakeStt:
        async def aclose(self, timeout=2.0):
            await asyncio.sleep(0.02)
            events.append('stt.aclose')

        def stop(self):
            events.append('stt.stop')

    class FakeComp:
        def __init__(self, name):
            self.name = name

        def stop(self):
            events.append(f'{self.name}.stop')

    app = object.__new__(CapsWriterClient)
    app.loop = loop
    app._loop_thread_id = None
    app._stop_lock = threading.Lock()
    app._stopping = False
    app._stopped_event = threading.Event()
    app.udp = FakeComp('udp')
    app.shortcut = FakeComp('shortcut')
    app.stream = FakeComp('stream')
    app.tray = FakeComp('tray')
    app.hotword = FakeComp('hotword')
    app.llm = FakeComp('llm')
    app.stt = FakeStt()
    app.state = SimpleNamespace(reset=lambda: events.append('state.reset'))
    app._runner = SimpleNamespace(processor=SimpleNamespace(request_exit=lambda: events.append('processor.exit')))

    def run_loop():
        asyncio.set_event_loop(loop)
        app._loop_thread_id = threading.get_ident()
        loop.call_soon(ready.set)
        loop.run_forever()
        events.append('loop.exited')
        loop.close()

    t = threading.Thread(target=run_loop, daemon=True)
    t.start()
    assert ready.wait(2.0)

    # 从跨线程连续调用两次 stop()：幂等、不抛错，且 stt.aclose 必须发生在 loop.exited 之前
    app.stop()
    app.stop()
    t.join(timeout=3.0)
    assert not t.is_alive()
    assert events.count('stt.aclose') == 1
    assert events.index('processor.exit') < events.index('stt.aclose') < events.index('loop.exited')


def test_h1_signal_handler_requires_double_press_and_runs_callback_off_signal():
    import signal
    from core.tools.signal_handler import SignalHandler

    called = threading.Event()
    call_threads = []
    main_thread = threading.current_thread()

    def cb():
        call_threads.append(threading.current_thread())
        called.set()

    handler = SignalHandler(cb)
    assert handler.last_time == 0.0
    # 启动后立即按第一次 Ctrl+C 不得直接退出
    handler(signal.SIGINT, None)
    assert not called.wait(0.05)
    # 1 秒内第二次按下才确认退出，且在独立线程触发回调避免信号处理器死锁
    handler(signal.SIGINT, None)
    assert called.wait(1.0)
    assert call_threads and call_threads[0] is not main_thread


# ---------------------------------------------------------------- H2: Keepalive backoff, auth pause & log suppression


async def test_h2_keepalive_exponential_backoff_and_log_suppression(monkeypatch, caplog):
    from core.client.stt import manager as mgr
    from core.client.stt.errors import SttNetworkError

    sleeps = []
    attempts = []

    class FlakyBackend:
        async def warmup(self):
            attempts.append(1)
            if len(attempts) <= 5:
                raise SttNetworkError('timed out during opening handshake')

        async def aclose(self):
            pass

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(attempts) >= 6:
            raise asyncio.CancelledError

    monkeypatch.setattr(mgr.asyncio, 'sleep', fake_sleep)
    monkeypatch.setattr(mgr.random, 'uniform', lambda a, b: 1.0)
    monkeypatch.setattr(mgr.Config, 'keepalive_interval', 240)

    m = mgr.SttManager(None, sync_backend=FlakyBackend(), live_backend=None)
    with caplog.at_level(logging.WARNING, logger='client'):
        with pytest.raises(asyncio.CancelledError):
            await m._keepalive_loop()

    # 20 -> 40 -> 80 -> 160 -> 300(cap)，第 6 次成功后回到正常 240s
    assert sleeps == [20.0, 40.0, 80.0, 160.0, 300.0, 240.0]
    # 5 次相同失败在抑制窗口内只记 1 条 WARNING，防止刷屏 7500 条
    warn_msgs = [r.message for r in caplog.records if r.levelno == logging.WARNING and '云端预热失败' in r.message]
    assert len(warn_msgs) == 1


async def test_h2_keepalive_pauses_on_auth_error_until_reload(monkeypatch):
    from core.client.stt import manager as mgr
    from core.client.stt.errors import SttAuthError

    attempts = []

    class BadKeyBackend:
        async def warmup(self):
            attempts.append('bad')
            raise SttAuthError('Invalid API key')

        async def aclose(self):
            pass

    class GoodKeyBackend:
        async def warmup(self):
            attempts.append('good')

        async def aclose(self):
            pass

    monkeypatch.setattr(mgr.Config, 'keepalive_interval', 240)
    m = mgr.SttManager(None, sync_backend=BadKeyBackend(), live_backend=None)
    monkeypatch.setattr(m, '_notify', lambda *a, **k: None)

    m.start_keepalive()
    task = m._keepalive_task
    assert task is not None
    await asyncio.sleep(0.05)
    assert attempts == ['bad']
    assert m.auth_failed is True

    # 持续等待也不会再次轰炸云端
    await asyncio.sleep(0.05)
    assert attempts == ['bad']

    # 模拟用户更换 Key 触发 reload_backends：唤醒保活并成功恢复
    def rebuild():
        m.sync_backend = GoodKeyBackend()
        m.live_backend = None

    monkeypatch.setattr(m, '_build_backends', rebuild)
    m.reload_backends()
    await asyncio.sleep(0.05)
    assert m.ready is True and m.auth_failed is False
    assert 'good' in attempts

    await m.aclose()
    assert task.done()
