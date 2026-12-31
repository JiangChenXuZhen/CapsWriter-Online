# coding: utf-8
"""MicRunner 的启动顺序：云端预热先发起，本地资源在线程里初始化、不卡事件循环"""

import asyncio
import threading
import time
from types import SimpleNamespace

from core.client.manager.mic_runner import MicRunner


class _Recorder:
    def __init__(self):
        self.events = []
        self.threads = {}

    def note(self, name):
        self.events.append(name)
        self.threads[name] = threading.current_thread()


def _fake_app(rec, slow_stream=0.0):
    def make(name, delay=0.0):
        def fn(*a, **k):
            rec.note(name)
            if delay:
                time.sleep(delay)
        return SimpleNamespace(start=fn)

    return SimpleNamespace(
        tray=make('tray'), stream=make('stream', slow_stream), shortcut=make('shortcut'), udp=make('udp'),
        hotword=make('hotword'), llm=make('llm'),
        stt=SimpleNamespace(start_keepalive=lambda: rec.note('keepalive')),
    )


class _FakeProcessor:
    def __init__(self, app):
        pass

    async def start(self):
        return None


def _run(monkeypatch, app):
    import core.client.output as output
    from core.client.manager import mic_runner
    monkeypatch.setattr(output, 'ResultProcessor', _FakeProcessor)
    monkeypatch.setattr(mic_runner.TipsDisplay, 'show_mic_tips', staticmethod(lambda: None), raising=False)
    asyncio.run(MicRunner(app).run())


def test_keepalive_first_then_resources_in_order(monkeypatch):
    rec = _Recorder()
    _run(monkeypatch, _fake_app(rec))
    assert rec.events[0] == 'keepalive'
    assert rec.events[1:] == ['tray', 'stream', 'shortcut', 'hotword', 'llm']


def test_resources_start_off_the_loop_thread_and_loop_stays_responsive(monkeypatch):
    rec = _Recorder()
    app = _fake_app(rec, slow_stream=0.3)         # 开麦克风要 0.3 秒
    ticks = []

    async def main():
        import core.client.output as output
        from core.client.manager import mic_runner
        monkeypatch.setattr(output, 'ResultProcessor', _FakeProcessor)
        monkeypatch.setattr(mic_runner.TipsDisplay, 'show_mic_tips', staticmethod(lambda: None), raising=False)

        async def heartbeat():                   # 代表「云端预热」这类要在事件循环里跑的东西
            while True:
                ticks.append(time.perf_counter())
                await asyncio.sleep(0.03)

        hb = asyncio.ensure_future(heartbeat())
        await MicRunner(app).run()
        hb.cancel()

    asyncio.run(main())
    assert rec.threads['stream'] is not threading.main_thread()
    assert len(ticks) >= 5, f'开麦克风期间事件循环被卡住了（只跑了 {len(ticks)} 次心跳）'


def test_resource_error_still_propagates(monkeypatch):
    rec = _Recorder()
    app = _fake_app(rec)
    app.hotword = SimpleNamespace(start=lambda: (_ for _ in ()).throw(RuntimeError('热词文件打不开')))
    try:
        _run(monkeypatch, app)
    except RuntimeError as e:
        assert '热词文件' in str(e)
    else:
        raise AssertionError('启动资源出错应该抛出来，让界面看到')
