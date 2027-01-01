# coding: utf-8
"""退出流程：看门狗必须最先启动；超时强制退出前要把各线程调用栈写进日志"""

import threading
from types import SimpleNamespace

from core.client.webui import host as w


def test_quit_arms_watchdog_before_hiding(monkeypatch):
    order = []

    class FakeTimer:
        def __init__(self, interval, fn):
            order.append(('timer', interval, fn))
            self.daemon = False

        def start(self):
            order.append('timer-start')

    class FakeThread:
        def __init__(self, target=None, name=None, daemon=None):
            self.target = target

        def start(self):
            order.append('thread-start')

    monkeypatch.setattr(w.threading, 'Timer', FakeTimer)
    monkeypatch.setattr(w.threading, 'Thread', FakeThread)
    fake = SimpleNamespace(
        _quitting=False,
        _stop_event=threading.Event(),
        _exit_watchdog=None,
        hide=lambda: order.append('hide'),
        controller=SimpleNamespace(shutdown=lambda: None),
        _tray=None,
        _window=None,
    )
    w.WebWindow.quit(fake)

    assert order.index('timer-start') < order.index('hide') < order.index('thread-start')
    assert order[0][2] is w._force_exit and order[0][1] == w.EXIT_WATCHDOG_SECONDS
    # 重复调用不会再启动第二个看门狗
    n = len(order)
    w.WebWindow.quit(fake)
    assert len(order) == n


def test_force_exit_logs_thread_stacks_then_exits(monkeypatch):
    logged, exits = [], []
    monkeypatch.setattr(w, 'logger', SimpleNamespace(error=lambda m, *a, **k: logged.append(m),
                                                     info=lambda *a, **k: None))
    monkeypatch.setattr(w.os, '_exit', lambda code: exits.append(code))
    monkeypatch.setattr(w.logging, 'shutdown', lambda: None)

    stop = threading.Event()
    t = threading.Thread(target=stop.wait, name='卡住的线程', daemon=True)
    t.start()
    try:
        w._force_exit()
    finally:
        stop.set()
    assert exits == [0]
    assert logged and '强制结束' in logged[0]
    assert '卡住的线程' in logged[0] and 'wait' in logged[0]


def test_force_exit_still_exits_if_logging_fails(monkeypatch):
    exits = []

    def boom(*a, **k):
        raise RuntimeError('日志坏了')

    monkeypatch.setattr(w, 'logger', SimpleNamespace(error=boom, info=boom))
    monkeypatch.setattr(w.os, '_exit', lambda code: exits.append(code))
    w._force_exit()
    assert exits == [0]


def test_web_window_handle_message_routes_show_files_and_quit():
    events = []
    fake = SimpleNamespace(
        api=SimpleNamespace(start_file_transcribe=lambda paths: events.append(('files', paths))),
        show=lambda: events.append(('show',)),
        quit=lambda: events.append(('quit',)),
        emit_js=lambda ev, data: events.append(('emit', ev, data)),
    )
    w.WebWindow.handle_message(fake, {'cmd': 'show'})
    w.WebWindow.handle_message(fake, {'cmd': 'files', 'paths': ['a.mp3', 'b.wav']})
    w.WebWindow.handle_message(fake, {'cmd': 'quit'})
    assert events == [
        ('show',),
        ('files', ['a.mp3', 'b.wav']),
        ('show',),
        ('emit', 'navigate', {'page': 'files'}),
        ('quit',),
    ]


def test_single_instance_listener_survives_errors_and_delivers(monkeypatch):
    """监听线程遇到管道错误不空转、不退出，之后仍能收到消息"""
    from core import single_instance as si

    calls = {'n': 0}
    got = threading.Event()
    received = []

    class FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def recv(self):
            raise AssertionError('禁止调用 pickle 反序列化 recv()')

        def recv_bytes(self, maxlength=None):
            return b'{"cmd": "quit"}'

    class FakeListener:
        def __init__(self, *a, **k):
            pass

        def accept(self):
            calls['n'] += 1
            if calls['n'] <= 2:
                raise OSError('管道忙')
            if calls['n'] == 3:
                return FakeConn()
            threading.Event().wait(5)
            raise OSError('结束')

    monkeypatch.setattr(si, 'Listener', FakeListener)
    inst = si.SingleInstance()
    inst.listen(lambda m: (received.append(m), got.set()))
    assert got.wait(3), '出错两次后应该还能收到消息'
    assert received == [{'cmd': 'quit'}]
