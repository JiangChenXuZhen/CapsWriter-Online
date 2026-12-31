# coding: utf-8
"""DictationSession：Live 优先、失败回退 Sync、取消、选项冲突"""

import numpy as np
import pytest

from core.client.stt.audio_utils import float_to_pcm16
from core.client.stt.errors import SttAuthError, SttConfigError, SttNetworkError
from core.client.stt.fake import FakeBackend
from core.client.stt.options import SttOptions
from core.client.stt.session import DictationSession


def pcm(seconds: float) -> bytes:
    t = np.arange(int(seconds * 16000)) / 16000
    return float_to_pcm16((0.3 * np.sin(2 * np.pi * 440 * t)).astype(np.float32))


def make(backend, *, live=True, opts=None):
    return DictationSession(
        task_id='t1', time_start=1000.0, opts=opts or SttOptions(),
        sync_backend=backend, live_backend=backend if live else None, audio_format='wav')


async def test_live_success():
    b = FakeBackend(text='你好 world')
    s = make(b)
    assert s.is_live
    s.feed(pcm(1.0))
    s.feed(pcm(0.5))
    assert s.duration == pytest.approx(1.5)
    msg = await s.finish()
    assert msg.text == '你好 world' and msg.is_final and not msg.fallback
    assert msg.backend == 'fake-live'
    assert msg.duration == pytest.approx(1.5) and msg.task_id == 't1' and msg.time_start == 1000.0
    assert b.calls == []        # 没走同步


async def test_sync_only_when_no_live_backend():
    b = FakeBackend(text='整段')
    s = make(b, live=False)
    assert not s.is_live
    s.feed(pcm(1.0))
    msg = await s.finish()
    assert msg.text == '整段' and msg.backend == 'fake-sync' and not msg.fallback
    size, mime, _ = b.calls[0]
    assert mime == 'audio/wav' and size > 32000


async def test_live_network_error_falls_back_to_sync_with_all_audio():
    b = FakeBackend(text='回退成功', live_error=SttNetworkError('ws closed'))
    s = make(b)
    s.feed(pcm(1.0))
    s.feed(pcm(1.0))
    msg = await s.finish()
    assert msg.text == '回退成功' and msg.fallback is True and msg.backend == 'fake-sync'
    size, _, _ = b.calls[0]
    assert size > 2 * 32000         # 两秒音频都带上了


async def test_live_auth_error_also_falls_back():
    b = FakeBackend(text='x', live_error=SttAuthError('bad'))
    s = make(b)
    s.feed(pcm(0.5))
    assert (await s.finish()).fallback is True


async def test_fallback_failure_propagates():
    from core.client.stt.errors import SttServerError
    b = FakeBackend(live_error=SttNetworkError('x'), error=SttServerError('503'))
    s = make(b)
    s.feed(pcm(0.5))
    with pytest.raises(SttServerError):
        await s.finish()


async def test_live_unusable_session_is_closed_on_fallback():
    b = FakeBackend(live_error=SttNetworkError('x'))
    s = make(b)
    live = s._live
    s.feed(pcm(0.5))
    await s.finish()
    assert live.aborted


async def test_abort_discards_live():
    b = FakeBackend()
    s = make(b)
    live = s._live
    s.feed(pcm(0.2))
    s.abort()
    assert live.aborted
    s.feed(pcm(1.0))            # abort 之后的音频被忽略
    assert s.duration == pytest.approx(0.2)


async def test_config_error_in_live_options_surfaces_immediately():
    with pytest.raises(SttConfigError):
        make(FakeBackend(), opts=SttOptions(mode='verbatim', word_timestamps=True))


async def test_sync_only_session_validates_options_on_finish():
    s = make(FakeBackend(), live=False, opts=SttOptions(mode='smart', diarization=True))
    s.feed(pcm(0.3))
    with pytest.raises(SttConfigError):
        await s.finish()


async def test_interim_callback_is_attached():
    b = FakeBackend()
    got = []
    s = DictationSession(task_id='t', time_start=0.0, opts=SttOptions(), sync_backend=b, live_backend=b,
                         on_interim=got.append)
    assert s._live.on_interim is not None


# ---- 赛跑：Live 迟迟没有定稿时并发发起整段识别 ----

from core.client.stt import session as session_mod
from core.client.stt.errors import SttServerError


@pytest.fixture
def fast_hedge(monkeypatch):
    monkeypatch.setattr(session_mod, 'HEDGE_DELAY', 0.1)


async def test_slow_live_loses_race_to_sync(fast_hedge):
    b = FakeBackend(text='整段赢', delay=0.05, live_delay=2.0)
    s = make(b)
    live = s._live
    s.feed(pcm(0.5))
    msg = await s.finish()
    assert msg.text == '整段赢' and msg.fallback is True and msg.backend == 'fake-sync'
    assert live.aborted                 # 输掉的 Live 会话被放弃，不留残余


async def test_slow_live_wins_race_when_sync_is_slower(fast_hedge):
    b = FakeBackend(text='流式赢', delay=2.0, live_delay=0.3)
    s = make(b)
    s.feed(pcm(0.5))
    msg = await s.finish()
    assert msg.text == '流式赢' and msg.backend == 'fake-live' and not msg.fallback


async def test_race_both_fail_raises_sync_error(fast_hedge):
    b = FakeBackend(live_delay=0.3, live_error=SttNetworkError('ws'), error=SttServerError('503'), delay=0.15)
    s = make(b)
    s.feed(pcm(0.5))
    with pytest.raises(SttServerError):
        await s.finish()


async def test_race_live_fails_first_then_sync_succeeds(fast_hedge):
    b = FakeBackend(text='靠整段', live_delay=0.2, live_error=SttNetworkError('ws'), delay=0.4)
    s = make(b)
    s.feed(pcm(0.5))
    msg = await s.finish()
    assert msg.text == '靠整段' and msg.fallback


async def test_fast_live_does_not_trigger_hedge(fast_hedge):
    b = FakeBackend(text='快', live_delay=0.0)
    s = make(b)
    s.feed(pcm(0.5))
    msg = await s.finish()
    assert msg.text == '快' and b.calls == []       # 没有多发整段请求（省额度）
