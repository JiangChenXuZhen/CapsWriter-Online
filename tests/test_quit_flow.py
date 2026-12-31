# coding: utf-8
"""退出流程：看门狗必须最先启动；超时强制退出前要把各线程调用栈写进日志"""

import threading
from types import SimpleNamespace

import pytest

from core.client.gui import window as w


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
    fake = SimpleNamespace(_quitting=False, hide=lambda: order.append('hide'))
    w.MainWindow.quit(fake)

    assert order.index('timer-start') < order.index('hide') < order.index('thread-start')
    assert order[0][2] is w._force_exit and order[0][1] == w.EXIT_WATCHDOG_SECONDS
    # 重复调用不会再启动第二个看门狗
    n = len(order)
    w.MainWindow.quit(fake)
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
    assert '卡住的线程' in logged[0] and 'wait' in logged[0]       # 调用栈里能看到谁停在哪


def test_force_exit_still_exits_if_logging_fails(monkeypatch):
    exits = []

    def boom(*a, **k):
        raise RuntimeError('日志坏了')

    monkeypatch.setattr(w, 'logger', SimpleNamespace(error=boom, info=boom))
    monkeypatch.setattr(w.os, '_exit', lambda code: exits.append(code))
    w._force_exit()
    assert exits == [0]


def test_deliver_message_runs_on_ui_thread_quickly(monkeypatch):
    from core.client import gui

    handled = []
    queue = []
    window = SimpleNamespace(bridge=SimpleNamespace(post=lambda fn: queue.append(fn)),
                             handle_message=lambda m: handled.append(m))
    logged = []
    monkeypatch.setattr(gui, 'logger', SimpleNamespace(error=lambda m, *a, **k: logged.append(m)))

    def ui_thread():                      # 代表界面线程：稍后取走队列里的函数执行
        for _ in range(100):
            if queue:
                queue.pop(0)()
                return
            threading.Event().wait(0.01)

    t = threading.Thread(target=ui_thread)
    t.start()
    gui.deliver_message(window, {'cmd': 'show'})
    t.join()
    assert handled == [{'cmd': 'show'}] and logged == []


def test_deliver_message_logs_stacks_when_ui_thread_is_stuck(monkeypatch):
    from core.client import gui

    window = SimpleNamespace(bridge=SimpleNamespace(post=lambda fn: None),      # 没人取队列 = 界面线程卡住
                             handle_message=lambda m: None)
    logged = []
    monkeypatch.setattr(gui, 'logger', SimpleNamespace(error=lambda m, *a, **k: logged.append(m)))
    monkeypatch.setattr(gui, 'UI_STALL_SECONDS', 0.2)
    gui.deliver_message(window, {'cmd': 'quit'})
    assert logged and '疑似卡住' in logged[0] and 'quit' in logged[0] and '--- 线程' in logged[0]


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
            threading.Event().wait(5)       # 之后一直等着，别空转
            raise OSError('结束')

    monkeypatch.setattr(si, 'Listener', FakeListener)
    inst = si.SingleInstance()
    inst.listen(lambda m: (received.append(m), got.set()))
    assert got.wait(3), '出错两次后应该还能收到消息'
    assert received == [{'cmd': 'quit'}]
