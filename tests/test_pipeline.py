# coding: utf-8
"""
整条听写流水线（不接触真实麦克风 / 键盘 / 网络）：
    录音器 → 云端会话（Fake）→ 结果 Future 队列 → ResultProcessor 后处理 → 输出
"""

import asyncio
import time
from types import SimpleNamespace

import numpy as np
import pytest

import config_client
from core.client.audio.recorder import AudioRecorder
from core.client.output.result_processor import ResultProcessor
from core.client.state import ClientState
from core.client.stt import SttManager
from core.client.stt.errors import SttNetworkError, SttServerError
from core.client.stt.fake import FakeBackend

Config = config_client.ClientConfig


class FakeOutput:
    def __init__(self):
        self.outputs = []

    async def output(self, text, paste=False):
        self.outputs.append(text)


class FakeHotword:
    """不加载真实热词库，只做固定替换，验证流水线顺序"""

    def __init__(self):
        self.pc = SimpleNamespace(correct=lambda text, k=10: SimpleNamespace(
            text=text.replace('开普斯', 'CapsWriter'), matches=[], similars=[]))
        self.rc = SimpleNamespace(substitute=lambda text: text)
        self.files = {'hot': __import__('pathlib').Path('hot.txt')}

    def get_phoneme_corrector(self):
        return self.pc

    def get_rule_corrector(self):
        return self.rc


class FakeDiary:
    def __init__(self):
        self.entries = []

    def write(self, text, t, audio, **metadata):
        self.entries.append(text)


@pytest.fixture
def cfg(monkeypatch):
    monkeypatch.setattr(Config, 'save_audio', False)
    monkeypatch.setattr(Config, 'llm_enabled', False)
    monkeypatch.setattr(Config, 'threshold', 0.0)
    monkeypatch.setattr(Config, 'trash_punc_thresh', 0)
    monkeypatch.setattr(Config, 'udp_broadcast', False)
    return Config


def make_app(backend):
    app = SimpleNamespace()
    app.loop = asyncio.get_running_loop()
    app.state = ClientState(app=app)
    app.stt = SttManager(app, sync_backend=backend, live_backend=backend if backend.live else None)
    app.hotword = FakeHotword()
    app.output = FakeOutput()
    app.diary = FakeDiary()
    app.llm = None
    return app


async def press(app, seconds=1.0, block=0.05, amplitude=0.2):
    """模拟一次按住说话：begin → 若干 48kHz 数据块 → finish"""
    q = app.state.queue_in
    rec = AudioRecorder(app)
    task = asyncio.ensure_future(rec.record_and_send())
    t0 = time.time()
    await q.put({'type': 'begin', 'time': t0, 'data': None})
    n = int(seconds / block)
    for i in range(n):
        data = (amplitude * np.sin(np.arange(int(48000 * block)) * 0.05)).astype(np.float32).reshape(-1, 1)
        await q.put({'type': 'data', 'time': t0 + (i + 1) * block, 'data': data})
    await q.put({'type': 'finish', 'time': t0 + seconds, 'data': None})
    await task
    return rec


async def run_processor(app, count):
    proc = ResultProcessor(app)
    runner = asyncio.ensure_future(proc.start())
    for _ in range(200):
        if len(app.output.outputs) >= count:
            break
        await asyncio.sleep(0.02)
    proc.request_exit()
    await asyncio.wait_for(runner, 2)
    return proc


async def test_live_press_to_output(cfg):
    app = make_app(FakeBackend(text='你好，开普斯 test。'))
    await press(app)
    await run_processor(app, 1)
    assert app.output.outputs == ['你好，CapsWriter test']      # 热词替换 + 去末尾标点 + 中英间距
    assert app.diary.entries == ['你好，CapsWriter test']          # 即使关闭录音保存，文字历史仍永久保存


async def test_raw_text_survives_a_hotword_processing_error(cfg, tmp_path, monkeypatch):
    from core.client.diary.diary_writer import DiaryWriter
    app = make_app(FakeBackend(text='规则出错也保留这句原文'))
    app.diary = DiaryWriter(tmp_path)
    await press(app)
    message = await (await app.state.queue_out.get())
    def broken(*args, **kwargs):
        raise RuntimeError('broken rule')
    monkeypatch.setattr(app.hotword.pc, 'correct', broken)
    with pytest.raises(RuntimeError, match='broken rule'):
        await ResultProcessor(app)._handle_message(message)
    assert app.diary.history.search('规则出错也保留')[0] == 1


async def test_audio_compression_does_not_delay_typing(cfg, tmp_path, monkeypatch):
    from core.client.audio.file_manager import AudioFileManager
    from core.client.diary.diary_writer import DiaryWriter
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Config, 'save_audio', True)
    app = make_app(FakeBackend(text='先上屏，再校验录音'))
    app.diary = DiaryWriter(tmp_path)
    order = []
    original = AudioFileManager.rename
    def rename(self, *args):
        order.append('compress')
        return original(self, *args)
    async def output(*args, **kwargs):
        order.append('typed')
    monkeypatch.setattr(AudioFileManager, 'rename', rename)
    monkeypatch.setattr(app.output, 'output', output)
    await press(app)
    message = await (await app.state.queue_out.get())
    await ResultProcessor(app)._handle_message(message)
    assert order == ['typed', 'compress']
    total, rows = app.diary.history.search()
    assert total == 1 and rows[0]['audio'].endswith(('.opus', '.wav'))
    assert __import__('pathlib').Path(rows[0]['audio']).is_file()
    app.diary.history.import_legacy()
    assert app.diary.history.search()[0] == 1


async def test_target_output_error_still_archives_the_record(cfg, tmp_path, monkeypatch):
    from core.client.diary.diary_writer import DiaryWriter
    app = make_app(FakeBackend(text='输入窗口出错，文字仍可找回'))
    app.diary = DiaryWriter(tmp_path)
    async def broken(*args, **kwargs):
        raise RuntimeError('typing failed')
    monkeypatch.setattr(app.output, 'output', broken)
    await press(app)
    message = await (await app.state.queue_out.get())
    with pytest.raises(RuntimeError, match='typing failed'):
        await ResultProcessor(app)._handle_message(message)
    total, rows = app.diary.history.search('文字仍可找回')
    assert total == 1 and rows[0]['status'] == 'output_failed'


async def test_archive_failure_does_not_leave_the_result_queue_stuck(cfg, monkeypatch):
    app = make_app(FakeBackend(error=SttServerError('503'), live_error=SttNetworkError('offline')))
    monkeypatch.setattr(app.stt, 'notify_error', lambda *args: None)
    def broken(*args, **kwargs):
        raise OSError('disk unavailable')
    monkeypatch.setattr(app.diary, 'write', broken)
    await press(app)
    future = await app.state.queue_out.get()
    assert await asyncio.wait_for(future, 2) is None


async def test_sync_press_to_output(cfg):
    app = make_app(FakeBackend(text='整段识别结果。', live=False))
    await press(app)
    await run_processor(app, 1)
    assert app.output.outputs == ['整段识别结果']


async def test_live_failure_falls_back_and_still_outputs(cfg):
    b = FakeBackend(text='回退文本', live_error=SttNetworkError('断了'))
    app = make_app(b)
    await press(app)
    await run_processor(app, 1)
    assert app.output.outputs == ['回退文本']
    assert len(b.calls) == 1


async def test_total_failure_outputs_nothing_and_notifies(cfg, monkeypatch):
    b = FakeBackend(live_error=SttNetworkError('x'), error=SttServerError('503'))
    app = make_app(b)
    errors = []
    monkeypatch.setattr(app.stt, 'notify_error', errors.append)
    await press(app)
    await run_processor(app, 0)
    assert app.output.outputs == []
    assert len(errors) == 1 and isinstance(errors[0], SttServerError)
    assert app.diary.entries == ['[识别失败]']


async def test_empty_result_is_skipped(cfg):
    app = make_app(FakeBackend(text='  '))
    await press(app)
    proc = ResultProcessor(app)
    runner = asyncio.ensure_future(proc.start())
    await asyncio.sleep(0.3)
    proc.request_exit()
    await asyncio.wait_for(runner, 2)
    assert app.output.outputs == []
    assert app.diary.entries == ['[空结果]']


async def test_rapid_presses_keep_order(cfg):
    """第一次识别慢、第二次快：输出顺序仍按松手顺序"""
    slow = FakeBackend(text='第一句', delay=0.3)
    app = make_app(slow)
    await press(app, seconds=0.3)
    slow.text, slow.delay = '第二句', 0.0
    await press(app, seconds=0.3)
    await run_processor(app, 2)
    assert app.output.outputs == ['第一句', '第二句']


async def test_cancelled_press_aborts_session_and_drains_queue(cfg):
    backend = FakeBackend()
    app = make_app(backend)
    q = app.state.queue_in
    rec = AudioRecorder(app)
    task = asyncio.ensure_future(rec.record_and_send())
    await q.put({'type': 'begin', 'time': time.time(), 'data': None})
    await asyncio.sleep(0.05)
    live = rec._session._live
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert live.aborted
    assert q.empty()
    assert app.state.queue_out.empty()


async def test_max_record_seconds_auto_finishes_once(cfg, monkeypatch):
    monkeypatch.setattr(Config, 'max_record_seconds', 0.5)
    backend = FakeBackend(text='超长录音')
    app = make_app(backend)
    await press(app, seconds=1.2)               # 超过上限后的数据被丢弃，松手时不重复登记
    assert app.state.queue_out.qsize() == 1
    await run_processor(app, 1)
    assert app.output.outputs == ['超长录音']


async def test_missing_key_is_reported_and_nothing_crashes(cfg, monkeypatch):
    monkeypatch.setattr(Config, 'stt_backend', 'live')
    app = make_app(FakeBackend())
    monkeypatch.delenv('GEMINI_API_KEY', raising=False)
    monkeypatch.setattr('core.client.stt.env.load_env', lambda: None)
    errors = []
    monkeypatch.setattr(app.stt, 'notify_error', errors.append)
    await press(app, seconds=0.3)
    await run_processor(app, 0)
    assert app.output.outputs == []
    assert errors and 'GEMINI_API_KEY' in errors[0].user_message


async def test_digital_silence_is_not_sent_to_the_cloud(cfg):
    """麦克风被静音 / 被隐私设置拦截时录到的是全 0：不浪费云端请求，直接提示检查麦克风"""
    from core.client.stt.errors import SttSilentAudioError
    backend = FakeBackend()
    app = make_app(backend)
    errors = []
    app.stt.notify_error = errors.append
    rec = await press(app, seconds=1.0, amplitude=0.0)
    live = rec._session._live
    await asyncio.sleep(0.2)
    assert backend.calls == [] and live.aborted
    assert len(errors) == 1 and isinstance(errors[0], SttSilentAudioError)
    assert '麦克风' in errors[0].user_message
    proc = ResultProcessor(app)
    runner = asyncio.ensure_future(proc.start())
    await asyncio.sleep(0.1)
    proc.request_exit()
    await asyncio.wait_for(runner, 2)
    assert app.output.outputs == []


async def test_quiet_but_real_microphone_is_still_recognized(cfg):
    backend = FakeBackend(text='小声说话')
    app = make_app(backend)
    errors = []
    app.stt.notify_error = errors.append
    await press(app, seconds=1.0, amplitude=0.002)       # 很小的声音，但远高于数字静音
    await run_processor(app, 1)
    assert app.output.outputs == ['小声说话'] and errors == []


async def test_very_short_silence_is_ignored_by_the_guard(cfg):
    """不足半秒的录音不做静音判断（交给原有的「没录到声音」逻辑）"""
    backend = FakeBackend(text='嗯')
    app = make_app(backend)
    errors = []
    app.stt.notify_error = errors.append
    await press(app, seconds=0.3, amplitude=0.0)
    await asyncio.sleep(0.2)
    assert errors == []
