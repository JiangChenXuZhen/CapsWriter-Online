# coding: utf-8
"""
v1.1.3 剪贴板粘贴上屏与 UIPI 提权感知离线回归测试：
1. 64 位安全 Win32 SendInput 结构体尺寸（40B）与 VK_CONTROL / VK_V 按下抬起及扫描码序列
2. 剪贴板写入后校验 GetClipboardSequenceNumber 变化并缓冲 40ms 后再发 Ctrl+V
3. 前台管理员提权窗口（UIPI）检测（TokenElevation / ERROR_ACCESS_DENIED）及自身管理员免误判
4. UIPI 拦截或 SendInput 失败时跳过恢复剪贴板并发送 notice 提示；普通窗口仍正常恢复原剪贴板
5. 打字模式 TextOutput._type_text() 遇到 UIPI 拦截时保留文本到剪贴板并提示
"""

from __future__ import annotations

import asyncio
import ctypes
from types import SimpleNamespace

import pytest


def test_win32_sendinput_paste_struct_and_vk_sequence(monkeypatch):
    from core.client.clipboard import clipboard as cb

    expected_size = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
    assert ctypes.sizeof(cb._INPUT) == expected_size

    captured = {}

    class FakeUser32:
        def __init__(self, ret_count=4):
            self.ret_count = ret_count

        def MapVirtualKeyW(self, vk, map_type):
            return {cb.VK_CONTROL: 0x1D, cb.VK_V: 0x2F}.get(vk, 0)

        def SendInput(self, count, ptr, cb_size):
            arr_type = cb._INPUT * count
            arr = ctypes.cast(ptr, ctypes.POINTER(arr_type)).contents
            captured['count'] = count
            captured['cb_size'] = cb_size
            captured['events'] = [
                (arr[i].type, arr[i].union.ki.wVk, arr[i].union.ki.wScan, arr[i].union.ki.dwFlags)
                for i in range(count)
            ]
            return self.ret_count

    monkeypatch.setattr(cb.sys, 'platform', 'win32')
    monkeypatch.setattr(cb, '_configure_clipboard_win32', lambda: (FakeUser32(4), None, None))
    assert cb._send_paste_shortcut() is True
    assert captured['count'] == 4
    assert captured['cb_size'] == expected_size
    assert captured['events'] == [
        (cb.INPUT_KEYBOARD, cb.VK_CONTROL, 0x1D, 0),
        (cb.INPUT_KEYBOARD, cb.VK_V, 0x2F, 0),
        (cb.INPUT_KEYBOARD, cb.VK_V, 0x2F, cb.KEYEVENTF_KEYUP),
        (cb.INPUT_KEYBOARD, cb.VK_CONTROL, 0x1D, cb.KEYEVENTF_KEYUP),
    ]

    # SendInput 返回发送数不足时必须返回 False
    monkeypatch.setattr(cb, '_configure_clipboard_win32', lambda: (FakeUser32(2), None, None))
    assert cb._send_paste_shortcut() is False


def test_paste_waits_for_sequence_change_and_40ms_buffer_then_restores(monkeypatch):
    from core.client.clipboard import clipboard as cb

    timeline = []
    sleeps = []
    seq_values = iter([100, 100, 100, 101])  # before=100, 第 3 次轮询变为 101
    fake_snap = cb.ClipboardSnapshot(text='old-secret', restorable=True)

    monkeypatch.setattr(cb, 'is_foreground_elevated', lambda: False)
    monkeypatch.setattr(cb, 'snapshot_clipboard', lambda: fake_snap)
    monkeypatch.setattr(cb, '_get_clipboard_sequence', lambda: next(seq_values, 101))
    monkeypatch.setattr(cb.pyclip, 'copy', lambda txt: timeline.append(('copy', txt)))
    monkeypatch.setattr(cb, '_send_paste_shortcut', lambda: (timeline.append(('ctrl_v',)), True)[1])
    monkeypatch.setattr(cb, 'restore_clipboard_snapshot', lambda snap: (timeline.append(('restore', snap.text)), True)[1])

    async def fake_sleep(sec):
        sleeps.append(sec)
        timeline.append(('sleep', round(sec, 4)))

    monkeypatch.setattr(cb.asyncio, 'sleep', fake_sleep)

    asyncio.run(cb.paste_text('识别结果', restore_clipboard=True, restore_delay=0.35))

    # 序列号轮询（5ms * 2）-> 40ms 缓冲 -> Ctrl+V -> 350ms 恢复延迟 -> 恢复原剪贴板
    assert timeline == [
        ('copy', '识别结果'),
        ('sleep', 0.005),
        ('sleep', 0.005),
        ('sleep', 0.04),
        ('ctrl_v',),
        ('sleep', 0.35),
        ('restore', 'old-secret'),
    ]


def test_is_foreground_elevated_detects_uipi_and_access_denied(monkeypatch):
    from core.client.clipboard import clipboard as cb

    monkeypatch.setattr(cb.sys, 'platform', 'win32')

    # 场景 1: 当前非管理员 + OpenProcess 返回 0 且 GetLastError == ERROR_ACCESS_DENIED (5)
    class FakeUser32:
        def GetForegroundWindow(self): return 0x20001
        def GetWindowThreadProcessId(self, hwnd, pid_ptr):
            ctypes.cast(pid_ptr, ctypes.POINTER(ctypes.c_uint32)).contents.value = 99999
            return 1

    class FakeKernelDenied:
        def GetCurrentProcess(self): return 1
        def OpenProcess(self, access, inherit, pid): return 0
        def CloseHandle(self, h): return 1

    monkeypatch.setattr(cb, '_configure_clipboard_win32', lambda: (FakeUser32(), FakeKernelDenied(), object()))
    monkeypatch.setattr(cb, '_is_process_elevated', lambda h, adv, k: False if h == 1 else True)
    monkeypatch.setattr(cb.ctypes, 'get_last_error', lambda: cb.ERROR_ACCESS_DENIED)
    assert cb.is_foreground_elevated() is True

    # 场景 2: 当前进程自身已管理员提权 -> 不被 UIPI 拦截，返回 False
    monkeypatch.setattr(cb, '_is_process_elevated', lambda h, adv, k: True)
    assert cb.is_foreground_elevated() is False

    # 场景 3: 当前非管理员 + 前台进程可打开且 TokenElevation=True -> True
    closed = []

    class FakeKernelOpen:
        def GetCurrentProcess(self): return 1
        def OpenProcess(self, access, inherit, pid): return 42
        def CloseHandle(self, h):
            closed.append(h)
            return 1

    monkeypatch.setattr(cb, '_configure_clipboard_win32', lambda: (FakeUser32(), FakeKernelOpen(), object()))
    monkeypatch.setattr(cb, '_is_process_elevated', lambda h, adv, k: h == 42)
    assert cb.is_foreground_elevated() is True
    assert closed == [42]


def test_paste_text_skips_restore_and_emits_notice_on_uipi_or_sendinput_failure(monkeypatch):
    from core.client.clipboard import clipboard as cb
    from core.client.events import bus

    notices = []
    unsub = bus.subscribe('notice', lambda message='', level='warn': notices.append((message, level)))
    try:
        copied = []
        restored = []
        ctrl_v_called = []
        fake_snap = cb.ClipboardSnapshot(text='old-clip', restorable=True)

        async def fast_sleep(_):
            return None

        monkeypatch.setattr(cb, 'snapshot_clipboard', lambda: fake_snap)
        monkeypatch.setattr(cb, '_get_clipboard_sequence', lambda: None)
        monkeypatch.setattr(cb.asyncio, 'sleep', fast_sleep)
        monkeypatch.setattr(cb.pyclip, 'copy', lambda txt: copied.append(txt))
        monkeypatch.setattr(cb, 'restore_clipboard_snapshot', lambda snap: restored.append(snap) or True)
        monkeypatch.setattr(cb, '_send_paste_shortcut', lambda: (ctrl_v_called.append(True), True)[1])

        # 1. 前台提权窗口（UIPI）：保留识别文本在剪贴板、不恢复旧剪贴板、不发被拦截的 Ctrl+V、发 notice
        monkeypatch.setattr(cb, 'is_foreground_elevated', lambda: True)
        asyncio.run(cb.paste_text('管理员窗口文本', restore_clipboard=True, restore_delay=0.05))
        assert copied == ['管理员窗口文本']
        assert ctrl_v_called == []
        assert restored == []
        assert notices == [(cb.UIPI_NOTICE_MESSAGE, 'warn')]

        # 2. SendInput 返回 False：同样保留识别文本在剪贴板并提示，不恢复旧剪贴板
        copied.clear()
        notices.clear()
        monkeypatch.setattr(cb, 'is_foreground_elevated', lambda: False)
        monkeypatch.setattr(cb, '_send_paste_shortcut', lambda: False)
        asyncio.run(cb.paste_text('发送失败文本', restore_clipboard=True, restore_delay=0.05))
        assert copied == ['发送失败文本']
        assert restored == []
        assert notices == [(cb.PASTE_FAIL_NOTICE_MESSAGE, 'warn')]
    finally:
        unsub()


def test_type_text_preserves_to_clipboard_and_notifies_on_uipi(monkeypatch):
    from core.client.events import bus
    from core.client.output import text_output as to

    notices = []
    copied = []
    unsub = bus.subscribe('notice', lambda message='', level='warn': notices.append((message, level)))
    try:
        monkeypatch.setattr(to.sys, 'platform', 'win32')
        monkeypatch.setattr(to, 'is_foreground_elevated', lambda: True)
        monkeypatch.setattr(to, 'safe_copy', lambda txt: (copied.append(txt), True)[1])
        monkeypatch.setattr(to, 'send_unicode_win32', lambda txt: (_ for _ in ()).throw(AssertionError('UIPI 下不应调用 SendInput')))
        monkeypatch.setattr(to.keyboard, 'write', lambda txt: (_ for _ in ()).throw(AssertionError('UIPI 下不应调用 keyboard.write')))

        to.TextOutput()._type_text('提权打字测试')
        assert copied == ['提权打字测试']
        assert notices == [(to.UIPI_NOTICE_MESSAGE, 'warn')]
    finally:
        unsub()
