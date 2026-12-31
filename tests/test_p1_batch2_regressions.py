# coding: utf-8
"""
P1-Batch2 Part 1 离线回归测试：覆盖 H3（音频多采样率/重采样/溢出限频/蓝牙按需开麦）、
H4（Win32 低级钩子非阻塞/XBUTTON2/模拟器未映射键与引用计数/全锁键恢复/单击模式状态机）、
H8（剪贴板统一互斥锁/全格式保护/恢复延迟/终端进程跳过自动 Ctrl+C）。
"""
from __future__ import annotations

import asyncio
import struct
import threading
import time
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest


# =============================================================================
# H3: 多采样率协商、任意采样率流式重采样、回调溢出限频、蓝牙按需开麦
# =============================================================================

@pytest.mark.parametrize("in_rate", [44100, 22050, 24000, 8000])
def test_h3_resampler_arbitrary_rates_streaming_consistency(in_rate: int):
    from core.client.stt.audio_utils import StreamingResampler

    out_rate = 16000
    duration = 0.5
    n_in = int(in_rate * duration)
    t = np.arange(n_in, dtype=np.float64) / in_rate
    # 600 Hz 正弦波，位于所有测试采样率 Nyquist 之内
    signal = (0.5 * np.sin(2.0 * np.pi * 600.0 * t)).astype(np.float32)

    whole = StreamingResampler(in_rate, out_rate).process(signal)
    expected_len = int(round(n_in * out_rate / in_rate))
    assert abs(len(whole) - expected_len) <= 2

    # 以不规则分块流式送入，结果必须与整段一致
    stream_rs = StreamingResampler(in_rate, out_rate)
    chunks = []
    pos = 0
    sizes = [137, 512, 1023, 257, 777]
    idx = 0
    while pos < len(signal):
        step = sizes[idx % len(sizes)]
        chunks.append(stream_rs.process(signal[pos:pos + step]))
        pos += step
        idx += 1
    streamed = np.concatenate(chunks)
    assert len(streamed) == len(whole)
    assert np.allclose(streamed, whole, atol=1e-5)

    # reset() 后完全可重复
    stream_rs.reset()
    again = stream_rs.process(signal)
    assert np.allclose(again, whole, atol=1e-6)


def test_h3_resampler_44100_passband_and_antialiasing():
    from core.client.stt.audio_utils import StreamingResampler

    in_rate, out_rate = 44100, 16000
    t = np.arange(in_rate, dtype=np.float64) / in_rate  # 1s

    # 1 kHz 通带信号应保留能量
    low = np.sin(2.0 * np.pi * 1000.0 * t).astype(np.float32)
    out_low = StreamingResampler(in_rate, out_rate).process(low)
    rms_in = float(np.sqrt(np.mean(low[2000:] ** 2)))
    rms_out = float(np.sqrt(np.mean(out_low[1000:] ** 2)))
    assert rms_out > 0.75 * rms_in

    # 14 kHz 高于 16k Nyquist (8 kHz) 的信号应被抗混叠滤波器强衰减
    high = np.sin(2.0 * np.pi * 14000.0 * t).astype(np.float32)
    out_high = StreamingResampler(in_rate, out_rate).process(high)
    rms_high = float(np.sqrt(np.mean(out_high[1000:] ** 2)))
    assert rms_high < 0.15 * rms_in


def test_h3_negotiate_sample_rate_and_propagate_to_recorder_and_wav(monkeypatch, tmp_path: Path):
    from config_client import ClientConfig as Config
    from core.client.audio import stream as stream_mod
    from core.client.audio.file_manager import AudioFileManager
    from core.client.audio.recorder import AudioRecorder
    from core.client.state import ClientState

    monkeypatch.setattr(Config, "mic_on_demand", False)

    opened_kwargs = {}

    class DummyInputStream:
        def __init__(self, **kwargs):
            opened_kwargs.update(kwargs)
            self.started = False
            self.closed = False

        def start(self):
            self.started = True

        def close(self):
            self.closed = True

    monkeypatch.setattr(
        stream_mod.sd,
        "query_devices",
        lambda kind="input": {"name": "USB Mic 44.1k", "max_input_channels": 1, "default_samplerate": 44100.0},
    )

    def fake_check_input_settings(device=None, channels=1, dtype="float32", samplerate=48000):
        if samplerate != 44100:
            raise ValueError(f"unsupported rate {samplerate}")

    monkeypatch.setattr(stream_mod.sd, "check_input_settings", fake_check_input_settings)
    monkeypatch.setattr(stream_mod.sd, "InputStream", DummyInputStream)

    state = ClientState()
    app = SimpleNamespace(state=state, loop=None)
    mgr = stream_mod.AudioStreamManager(app)
    app.stream = mgr

    s = mgr.start()
    assert s is not None
    assert opened_kwargs["samplerate"] == 44100
    assert opened_kwargs["blocksize"] == int(round(0.05 * 44100))
    assert mgr.sample_rate == 44100
    assert state.sample_rate == 44100

    # AudioRecorder 自动继承协商后的 44100 Hz
    recorder = AudioRecorder(app)
    assert recorder._sample_rate == 44100
    assert recorder._resampler.in_rate == 44100

    # AudioFileManager 按真实采样率写入 WAV 头
    monkeypatch.chdir(tmp_path)
    fm = AudioFileManager(sample_rate=44100)
    fm._has_ffmpeg = False
    wav_path, _ = fm.create(channels=1, time_start=1700000000.0)
    fm.write(np.zeros((100, 1), dtype=np.float32))
    fm.finish()
    with wave.open(str(wav_path), "rb") as wf:
        assert wf.getframerate() == 44100

    # 蓝牙 HFP 8000 Hz 回退协商
    monkeypatch.setattr(
        stream_mod.sd,
        "query_devices",
        lambda kind="input": {"name": "BT HFP", "max_input_channels": 1, "default_samplerate": 8000.0},
    )
    monkeypatch.setattr(
        stream_mod.sd,
        "check_input_settings",
        lambda device=None, channels=1, dtype="float32", samplerate=48000: (
            None if samplerate == 8000 else (_ for _ in ()).throw(ValueError("nope"))
        ),
    )
    assert mgr._negotiate_sample_rate({"default_samplerate": 8000.0}, 1) == 8000
    mgr.stop()


def test_h3_audio_callback_overflow_logging_rate_limited(monkeypatch):
    from core.client.audio import stream as stream_mod

    warnings = []
    monkeypatch.setattr(stream_mod.logger, "warning", lambda msg, *a, **k: warnings.append(str(msg)))

    state = SimpleNamespace(recording=False, queue_in=None, sample_rate=48000)
    app = SimpleNamespace(state=state, loop=None)
    mgr = stream_mod.AudioStreamManager(app)

    buf = np.zeros((240, 1), dtype=np.float32)
    for _ in range(10):
        mgr._audio_callback(buf, 240, None, "input overflow")

    assert len(warnings) == 1
    assert mgr._overflow_suppressed == 9

    # 超过限频间隔后，下一次告警报告合并次数
    mgr._last_overflow_log -= (mgr.OVERFLOW_LOG_INTERVAL + 1.0)
    mgr._audio_callback(buf, 240, None, "input overflow")
    assert len(warnings) == 2
    assert "9 次" in warnings[1]


def test_h3_mic_on_demand_standby_open_and_idle_release(monkeypatch):
    from config_client import ClientConfig as Config
    from core.client.audio import stream as stream_mod
    from core.client.gui.controller import ClientController
    from core.client.state import ClientState

    monkeypatch.setattr(Config, "mic_on_demand", True)
    monkeypatch.setattr(Config, "mic_idle_close_seconds", 0.05)

    created = []

    class DummyInputStream:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.closed = False
            created.append(self)

        def start(self):
            pass

        def close(self):
            self.closed = True

    monkeypatch.setattr(
        stream_mod.sd,
        "query_devices",
        lambda kind="input": {"name": "Bluetooth Headset", "max_input_channels": 1, "default_samplerate": 16000.0},
    )
    monkeypatch.setattr(stream_mod.sd, "check_input_settings", lambda **kwargs: None)
    monkeypatch.setattr(stream_mod.sd, "InputStream", DummyInputStream)

    state = ClientState()
    state.queue_out = SimpleNamespace(qsize=lambda: 0)
    app = SimpleNamespace(
        state=state,
        loop=None,
        shortcuts=[],
        stt=SimpleNamespace(ready=True, last_error="", auth_failed=False),
    )
    mgr = stream_mod.AudioStreamManager(app)
    app.stream = mgr

    ctrl = ClientController()
    ctrl.app = app
    # 未启动且未进入待机时，mic_ok 必须为 False
    assert ctrl.snapshot().mic_ok is False

    # 启动仅探测并进入待机，不打开 InputStream
    assert mgr.start() is None
    assert len(created) == 0
    assert mgr.standby_ready is True
    assert state.stream is None

    # GUI 状态快照应把按需待机视为 mic_ok=True
    assert ctrl.snapshot().mic_ok is True

    # 录音前即时打开
    opened = mgr.ensure_started_for_recording()
    assert opened is not None
    assert len(created) == 1
    assert state.stream is opened
    assert mgr.standby_ready is False

    # 录音结束后在空闲宽限期后关闭流并回到待机
    state.recording = False
    mgr.release_after_recording()
    time.sleep(0.18)
    assert created[0].closed is True
    assert state.stream is None
    assert mgr.standby_ready is True
    assert ctrl.snapshot().mic_ok is True
    mgr.stop()


# =============================================================================
# H4: Win32 低级钩子非阻塞、XBUTTON 严格校验、模拟器与全锁键恢复、单击模式状态机
# =============================================================================

def test_h4_filters_nonblocking_and_strict_xbutton_check():
    from core.client.shortcut.key_mapper import WM_KEYDOWN, WM_XBUTTONDOWN, XBUTTON1, XBUTTON2
    from core.client.shortcut.shortcut_config import Shortcut
    from core.client.shortcut.shortcut_manager import ShortcutManager
    from core.client.state import ClientState

    state = ClientState()
    app = SimpleNamespace(state=state, loop=None)
    shortcuts = [
        Shortcut(key="caps_lock", type="keyboard", hold_mode=True, suppress=True, enabled=True),
        Shortcut(key="x2", type="mouse", hold_mode=True, suppress=True, enabled=True),
    ]
    mgr = ShortcutManager(app, shortcuts)
    try:
        kb_suppress = MagicMock()
        mouse_suppress = MagicMock()
        mgr.keyboard_listener = SimpleNamespace(suppress_event=kb_suppress)
        mgr.mouse_listener = SimpleNamespace(suppress_event=mouse_suppress)

        started = threading.Event()
        gate = threading.Event()
        called = []

        def blocking_keydown(key_name, task, event_time=None):
            called.append((key_name, threading.current_thread().name))
            started.set()
            gate.wait(timeout=2.0)

        mgr._event_handler.handle_keydown = blocking_keydown

        # 键盘过滤回调必须立刻返回，不得等待阻塞的业务处理器
        kb_filter = mgr.create_keyboard_filter()
        t0 = time.monotonic()
        assert kb_filter(WM_KEYDOWN, SimpleNamespace(vkCode=0x14)) is True
        elapsed = time.monotonic() - t0
        assert elapsed < 0.1
        kb_suppress.assert_called_once()
        assert started.wait(timeout=1.0)
        assert called[0][0] == "caps_lock"
        assert called[0][1].startswith("ShortcutDispatch")
        gate.set()

        # 鼠标过滤器：未知 xbutton (0x0004) 与未绑定的 XBUTTON1 绝不能误触发 x2
        called.clear()
        started.clear()
        mouse_filter = mgr.create_mouse_filter()
        assert mouse_filter(WM_XBUTTONDOWN, SimpleNamespace(mouseData=(0x0004 << 16))) is True
        assert mouse_filter(WM_XBUTTONDOWN, SimpleNamespace(mouseData=(XBUTTON1 << 16))) is True
        time.sleep(0.05)
        assert called == []
        mouse_suppress.assert_not_called()

        # 显式 XBUTTON2 才命中 x2 并抑制
        assert mouse_filter(WM_XBUTTONDOWN, SimpleNamespace(mouseData=(XBUTTON2 << 16))) is True
        assert started.wait(timeout=1.0)
        assert called[0][0] == "x2"
        mouse_suppress.assert_called_once()
    finally:
        mgr.stop()


def test_h4_key_mapper_numpad_and_emulator_safety():
    from core.client.shortcut.emulator import ShortcutEmulator
    from core.client.shortcut.key_mapper import KeyMapper, NUMPAD_KEYS

    for vk, name in NUMPAD_KEYS.items():
        key_obj = KeyMapper.name_to_key(name)
        assert key_obj is not None, f"{name} 映射失败"
        assert getattr(key_obj, "vk", None) == vk

    vk_key = KeyMapper.name_to_key("vk_135")
    assert vk_key is not None and getattr(vk_key, "vk", None) == 135

    emu = ShortcutEmulator()
    emu._keyboard_controller = MagicMock()
    emu._mouse_controller = MagicMock()

    # 未映射按键绝不污染 _emulating_counts
    assert emu.emulate_key("nonexistent_weird_key") is False
    assert emu.is_emulating("nonexistent_weird_key") is False
    assert emu.emulate_mouse_click("x9") is False
    assert emu.is_emulating("x9") is False

    # 引用计数：连续两次补发需消费两次才清空
    assert emu.emulate_key("numpad0") is True
    assert emu.emulate_key("numpad0") is True
    assert emu.is_emulating("numpad0") is True
    emu.clear_emulating_flag("numpad0")
    assert emu.is_emulating("numpad0") is True
    emu.clear_emulating_flag("numpad0")
    assert emu.is_emulating("numpad0") is False

    # TTL 过期自动清理残留标记，避免永久卡死
    emu.FLAG_TTL_SECONDS = 0.05
    assert emu.emulate_key("caps_lock") is True
    assert emu.is_emulating("caps_lock") is True
    time.sleep(0.08)
    assert emu.is_emulating("caps_lock") is False


def test_h4_schedule_restore_supports_all_restorable_keys():
    from core.client.shortcut.key_mapper import RESTORABLE_KEY_OBJECTS
    from core.client.shortcut.shortcut_manager import ShortcutManager
    from core.client.state import ClientState

    app = SimpleNamespace(state=ClientState(), loop=None)
    mgr = ShortcutManager(app, [])
    try:
        mock_ctrl = MagicMock()
        mgr._keyboard_controller = mock_ctrl

        # 未知按键返回 False 且不污染恢复标记
        assert mgr.schedule_restore("not_a_real_lock_key") is False
        assert mgr.is_restoring("not_a_real_lock_key") is False

        # caps_lock / num_lock / scroll_lock 全部支持
        for key_name, expected_obj in RESTORABLE_KEY_OBJECTS.items():
            assert mgr.schedule_restore(key_name) is True
            assert mgr.is_restoring(key_name) is True

        time.sleep(0.15)
        pressed = [call.args[0] for call in mock_ctrl.press.call_args_list]
        released = [call.args[0] for call in mock_ctrl.release.call_args_list]
        for expected_obj in RESTORABLE_KEY_OBJECTS.values():
            assert expected_obj in pressed
            assert expected_obj in released
    finally:
        mgr.stop()


def test_h4_click_mode_state_machine_deterministic():
    from core.client.shortcut.event_handler import ShortcutEventHandler

    events = []
    state = SimpleNamespace(recording=False)

    class FakeTask:
        def __init__(self):
            self.shortcut = SimpleNamespace(key="caps_lock", hold_mode=False, suppress=False)
            self.state = state
            self.threshold = 0.3
            self.is_recording = False
            self.pressed = False
            self.released = True
            self.recording_start_time = 0.0

        def launch(self):
            events.append("launch")
            self.is_recording = True
            self.state.recording = True
            return True

        def cancel(self):
            events.append("cancel")
            self.is_recording = False
            self.state.recording = False

        def finish(self):
            events.append("finish")
            self.is_recording = False
            self.state.recording = False

    task = FakeTask()
    handler = ShortcutEventHandler({"caps_lock": task}, MagicMock(), MagicMock())

    # 第 1 次轻点：按住 0.26s <= 0.30s（旧实现 0.8*0.3=0.24s 会误取消！）
    handler.handle_keydown("caps_lock", task, event_time=10.00)
    # 按住期间的重复 keydown 应被忽略
    handler.handle_keydown("caps_lock", task, event_time=10.10)
    handler.handle_keyup("caps_lock", task, event_time=10.26)
    assert events == ["launch"]
    assert task.is_recording is True

    # 第 2 次轻点：松开时完成录音
    handler.handle_keydown("caps_lock", task, event_time=12.00)
    handler.handle_keyup("caps_lock", task, event_time=12.08)
    assert events == ["launch", "finish"]
    assert task.is_recording is False

    # 单击模式下长按超过 threshold (> 0.30s) 视为误触取消
    events.clear()
    handler.handle_keydown("caps_lock", task, event_time=20.00)
    handler.handle_keyup("caps_lock", task, event_time=20.45)
    assert events == ["launch", "cancel"]
    assert task.is_recording is False


# =============================================================================
# H8: 剪贴板统一互斥锁、全格式保护、恢复延迟与终端进程跳过自动 Ctrl+C
# =============================================================================

def test_h8_clipboard_delay_non_text_guard_and_hdrop_packing(monkeypatch):
    from config_client import ClientConfig as Config
    from core.client.clipboard import clipboard as clip_mod

    monkeypatch.setattr(Config, "clipboard_restore_delay", 0.35)
    assert clip_mod.get_restore_delay() == pytest.approx(0.35)
    assert clip_mod.get_restore_delay(0.01) == pytest.approx(0.05)
    assert clip_mod.get_restore_delay(99.0) == pytest.approx(5.0)

    # 非文本且不可恢复快照绝不调用 pyclip.copy('')
    copy_calls = []
    monkeypatch.setattr(clip_mod.pyclip, "copy", lambda val: copy_calls.append(val))
    unrestorable = clip_mod.ClipboardSnapshot(text=None, has_non_text=True, restorable=False)
    assert clip_mod.restore_clipboard_snapshot(unrestorable) is False
    assert copy_calls == []

    # DROPFILES 二进制封包格式校验
    packed = clip_mod._pack_hdrop(["C:\\dir\\a.txt", "C:\\dir\\b.txt"])
    p_files, x, y, f_nc, f_wide = struct.unpack("<IiiII", packed[:20])
    assert (p_files, x, y, f_nc, f_wide) == (20, 0, 0, 0, 1)
    assert packed[20:].decode("utf-16-le") == "C:\\dir\\a.txt\0C:\\dir\\b.txt\0\0"


def test_h8_paste_text_serializes_and_restores_multiformat_snapshot(monkeypatch):
    from core.client.clipboard import clipboard as clip_mod
    from core.client.output.text_output import TextOutput

    timeline = []
    restored_snaps = []

    fake_snap = clip_mod.ClipboardSnapshot(
        win32_formats={clip_mod._CF_DIB: b"FAKE_BMP_BYTES", clip_mod._CF_UNICODETEXT: "old"},
        text="old",
        has_non_text=True,
        restorable=True,
    )

    monkeypatch.setattr(clip_mod, "snapshot_clipboard", lambda: fake_snap)
    monkeypatch.setattr(
        clip_mod.pyclip,
        "copy",
        lambda txt: timeline.append(("copy", txt)),
    )
    monkeypatch.setattr(
        clip_mod,
        "_send_paste_shortcut",
        lambda: timeline.append(("ctrl_v", None)),
    )

    def fake_restore(snap):
        timeline.append(("restore", len(snap.win32_formats)))
        restored_snaps.append(snap)
        return True

    monkeypatch.setattr(clip_mod, "restore_clipboard_snapshot", fake_restore)

    async def run_concurrent():
        await asyncio.gather(
            clip_mod.paste_text("FIRST", restore_clipboard=True, restore_delay=0.05),
            clip_mod.paste_text("SECOND", restore_clipboard=True, restore_delay=0.05),
        )

    asyncio.run(run_concurrent())

    # 两次并发粘贴必须严格串行：一次完整的 (copy -> ctrl_v -> restore) 后才开始下一次
    assert len(timeline) == 6
    assert timeline[0][0] == "copy"
    assert timeline[1][0] == "ctrl_v"
    assert timeline[2] == ("restore", 2)
    assert timeline[3][0] == "copy"
    assert timeline[4][0] == "ctrl_v"
    assert timeline[5] == ("restore", 2)
    assert {timeline[0][1], timeline[3][1]} == {"FIRST", "SECOND"}
    assert all(s is fake_snap for s in restored_snaps)

    # TextOutput._paste_text 应委托给统一的 core.client.clipboard.paste_text
    from core.client.output import text_output as text_out_mod
    assert text_out_mod.paste_text is clip_mod.paste_text
    delegated = []

    async def spy_paste(text, restore_clipboard=True, restore_delay=None):
        delegated.append((text, restore_clipboard))

    monkeypatch.setattr(text_out_mod, "paste_text", spy_paste)
    asyncio.run(TextOutput()._paste_text("hello"))
    assert delegated and delegated[0][0] == "hello"


def test_h8_llm_selection_skips_terminals_and_restores_on_exception(monkeypatch):
    from config_client import ClientConfig as Config
    from core.client.clipboard import ClipboardSnapshot
    from core.client.llm import llm_get_selection as sel_mod

    # 终端进程识别（大小写不敏感）
    assert sel_mod.is_terminal_window("WindowsTerminal.exe") is True
    assert sel_mod.is_terminal_window("CMD.EXE") is True
    assert sel_mod.is_terminal_window("PowerShell.exe") is True
    assert sel_mod.is_terminal_window("pwsh.exe") is True
    assert sel_mod.is_terminal_window("notepad.exe") is False

    role = SimpleNamespace(
        name="translator",
        enable_read_selection=True,
        enable_history=False,
        selection_max_length=1000,
    )
    state = SimpleNamespace(last_output_text="")

    # 1. 前台为终端进程时跳过自动 Ctrl+C，防止误发 SIGINT
    monkeypatch.setattr(Config, "selection_skip_terminals", True)
    monkeypatch.setattr(sel_mod, "get_active_window_info", lambda: {"process_name": "WindowsTerminal.exe"})
    press_mock = MagicMock()
    monkeypatch.setattr(sel_mod.keyboard, "press_and_release", press_mock)
    assert sel_mod.get_selected_text(role, state) == ""
    press_mock.assert_not_called()

    # 2. 非终端进程 + Ctrl+C 抛异常时，finally 仍必须恢复原多格式快照
    monkeypatch.setattr(sel_mod, "get_active_window_info", lambda: {"process_name": "notepad.exe"})
    img_snap = ClipboardSnapshot(win32_formats={8: b"DIB_DATA"}, text=None, has_non_text=True, restorable=True)
    restored = []
    monkeypatch.setattr(sel_mod, "snapshot_clipboard", lambda: img_snap)
    monkeypatch.setattr(sel_mod, "restore_clipboard_snapshot", lambda s: restored.append(s) or True)
    monkeypatch.setattr(
        sel_mod.keyboard,
        "press_and_release",
        MagicMock(side_effect=RuntimeError("simulated hook failure")),
    )
    assert sel_mod.get_selected_text(role, state) == ""
    assert restored == [img_snap]

    # 3. 剪贴板为不可恢复的非文本内容时跳过 Ctrl+C，避免覆盖用户数据
    unrestorable_snap = ClipboardSnapshot(text=None, has_non_text=True, restorable=False)
    press_mock2 = MagicMock()
    monkeypatch.setattr(sel_mod, "snapshot_clipboard", lambda: unrestorable_snap)
    monkeypatch.setattr(sel_mod.keyboard, "press_and_release", press_mock2)
    assert sel_mod.get_selected_text(role, state) == ""
    press_mock2.assert_not_called()
