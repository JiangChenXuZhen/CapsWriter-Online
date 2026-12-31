# coding: utf-8
r"""
联网集成测试（默认跳过）

    set RUN_INTEGRATION=1 && .venv\Scripts\python -m pytest tests/test_integration.py -v

用 scripts/samples 里 Windows 自带 TTS 合成的音频（不含任何个人录音）。
同步端点 Tier 1 限额 10 次/分钟，所以这里的同步调用很少。
"""

import time
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

import config_client
from core.client.stt import SttManager
from core.client.stt.audio_utils import encode_audio
from core.client.stt.gemini_live import GeminiLiveBackend
from core.client.stt.gemini_sync import GeminiSyncBackend
from core.client.stt.options import SttOptions
from core.client.stt.session import DictationSession

pytestmark = pytest.mark.integration

SAMPLES = Path('scripts/samples')


def read_pcm(name: str) -> bytes:
    with wave.open(str(SAMPLES / name), 'rb') as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2)
        return w.readframes(w.getnframes())


async def test_sync_smart_with_vocab(real_key):
    backend = GeminiSyncBackend()
    try:
        await backend.warmup()
        audio, mime = encode_audio(read_pcm('mixed.wav'), 'flac')
        opts = SttOptions(mode='smart', vocabulary=['Kubernetes', 'BigQuery'])
        res = await backend.transcribe(audio, mime, opts)
    finally:
        await backend.aclose()
    assert '今天' in res.text and 'dashboard' in res.text.lower()
    assert 'Kubernetes' in res.text
    assert res.time_submit <= res.time_first_byte <= res.time_complete


async def test_sync_word_timestamps(real_key):
    backend = GeminiSyncBackend()
    try:
        audio, mime = encode_audio(read_pcm('mixed.wav'), 'flac')
        res = await backend.transcribe(audio, mime, SttOptions(mode='verbatim', word_timestamps=True))
    finally:
        await backend.aclose()
    assert len(res.words) > 20
    assert res.words[0].start < 1.0 and res.words[-1].end > 10.0


async def test_live_push_to_talk(real_key):
    import asyncio
    live = GeminiLiveBackend()
    s = DictationSession(task_id='it', time_start=time.time(), opts=SttOptions(mode='smart'),
                         sync_backend=GeminiSyncBackend(), live_backend=live, audio_format='flac')
    pcm = read_pcm('mixed.wav')
    step = 1600                                     # 50ms，和真实录音块一致
    for i in range(0, len(pcm), step * 2):
        s.feed(pcm[i:i + step * 2])
        await asyncio.sleep(0.01)                   # 比实时快：模拟「建连期间攒了一堆，连上后补发」
    t = time.time()
    msg = await s.finish()
    elapsed = time.time() - t
    assert msg.backend == 'gemini-live' and not msg.fallback
    assert '今天' in msg.text and 'dashboard' in msg.text.lower()
    print(f'\n松手→定稿 {elapsed:.2f}s  {msg.text}')


async def test_live_abort_leaves_no_task(real_key):
    import asyncio
    s = GeminiLiveBackend().open_live(SttOptions())
    s.push(read_pcm('zh.wav')[:16000])
    await asyncio.sleep(0.3)
    s.abort()
    await asyncio.sleep(0.2)
    assert s._task.done()


async def test_live_bad_key_falls_back_to_sync_error(real_key, monkeypatch):
    """Key 无效时 Live 与 Sync 都应给出清晰的 SttAuthError，而不是崩溃或卡死"""
    from core.client.stt.errors import SttAuthError
    monkeypatch.setenv('GEMINI_API_KEY', 'AIzaSy-invalid-key-for-test')
    s = DictationSession(task_id='bad', time_start=time.time(), opts=SttOptions(),
                         sync_backend=GeminiSyncBackend(), live_backend=GeminiLiveBackend())
    s.feed(read_pcm('zh.wav')[:32000])
    with pytest.raises(SttAuthError):
        await s.finish()


async def test_file_transcribe_multichunk_real(real_key, tmp_path, monkeypatch):
    """真实云端：12 秒中英夹杂音频切成 2 块（词级时间戳 + 合并），产出 srt/txt/json"""
    import shutil
    import json
    from types import SimpleNamespace

    from core.client.state import ClientState
    from core.client.transcribe.file_transcriber import FileTranscriber

    if shutil.which('ffmpeg') is None:
        pytest.skip('需要 ffmpeg')
    Config = config_client.ClientConfig
    monkeypatch.setattr(Config, 'file_seg_duration', 7)
    monkeypatch.setattr(Config, 'file_seg_overlap', 2)
    monkeypatch.setattr(Config, 'file_concurrency', 2)
    monkeypatch.setattr(Config, 'hot', False)
    monkeypatch.setattr(Config, 'hot_rule', False)

    media = tmp_path / 'mixed.wav'
    shutil.copy(SAMPLES / 'mixed.wav', media)
    app = SimpleNamespace()
    app.state = ClientState(app=app)
    app.stt = SttManager(app)
    msg = await FileTranscriber(app, media).run()
    await app.stt.sync_backend.aclose()

    assert msg is not None
    print('\n', msg.text)
    assert '今天' in msg.text and 'dashboard' in msg.text.lower()
    assert msg.text.lower().count('dashboard') == 1         # 块间重叠没有造成重复
    assert msg.timestamps == sorted(msg.timestamps) and msg.timestamps[-1] > 9.0
    assert (tmp_path / 'mixed.srt').stat().st_size > 20
    assert json.loads((tmp_path / 'mixed.json').read_text(encoding='utf-8'))['tokens']
    print((tmp_path / 'mixed.srt').read_text(encoding='utf-8'))
