# coding: utf-8
r"""
联网集成测试：阿里云百炼（默认跳过）

    set RUN_INTEGRATION=1 && .venv\Scripts\python -m pytest tests/test_integration_aliyun.py -v

Key 取自系统环境变量 ALIYUN-APIKEY（或 DASHSCOPE_API_KEY）。
用 scripts/samples 里 Windows 自带 TTS 合成的音频（不含任何个人录音）。按音频秒数计费，整个文件约 1 分钟音频。
"""

import asyncio
import json
import time
import wave
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

import config_client
from core.client.stt import SttManager
from core.client.stt import aliyun as ali
from core.client.stt.aliyun import AliyunBackend, VocabularyStore
from core.client.stt.audio_utils import encode_audio
from core.client.stt.errors import SttAuthError
from core.client.stt.options import SttOptions
from core.client.stt.session import DictationSession

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures('aliyun_provider', 'real_aliyun_key')]

SAMPLES = Path('scripts/samples')
Config = config_client.ClientConfig


def read_pcm(name: str) -> bytes:
    with wave.open(str(SAMPLES / name), 'rb') as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2)
        return w.readframes(w.getnframes())


@pytest.fixture
def backend(tmp_path):
    b = AliyunBackend()
    b._vocab = VocabularyStore(tmp_path / 'vocab.json')
    yield b


async def test_warmup_validates_key_and_keeps_connection(backend):
    t = time.time()
    await backend.warmup()
    first = time.time() - t
    t = time.time()
    await backend.warmup()                          # 已有可用连接：不再重连
    assert time.time() - t < 0.2 < first
    await backend.aclose()


async def test_live_push_to_talk_latency(backend):
    await backend.warmup()
    s = DictationSession(task_id='it', time_start=time.time(), opts=SttOptions(provider='aliyun'),
                         sync_backend=backend, live_backend=backend, audio_format='wav')
    pcm = read_pcm('mixed.wav')
    interims = []
    s._live.on_interim = interims.append
    for i in range(0, len(pcm), 3200):             # 按真实速度喂
        s.feed(pcm[i:i + 3200])
        await asyncio.sleep(0.1)
    t = time.time()
    msg = await s.finish()
    elapsed = time.time() - t
    await backend.aclose()
    print(f'\n松手→定稿 {elapsed:.2f}s  {msg.text}')
    assert msg.backend == 'aliyun-live' and not msg.fallback
    assert '今天' in msg.text and 'dashboard' in msg.text.lower() and 'job status' in msg.text.lower()
    assert interims and elapsed < 3.0


async def test_whole_audio_with_word_timestamps(backend):
    audio, mime = encode_audio(read_pcm('mixed.wav'), 'wav')
    res = await backend.transcribe(audio, mime, SttOptions(provider='aliyun', mode='verbatim', word_timestamps=True))
    await backend.aclose()
    assert '今天' in res.text and 'dashboard' in res.text.lower()
    assert len(res.words) > 20 and res.words[0].start < 1.0 and res.words[-1].end > 10.0
    assert [w.start for w in res.words] == sorted(w.start for w in res.words)


async def test_qwen_audio_model_works_through_the_same_code(backend, monkeypatch):
    monkeypatch.setattr(Config, 'aliyun_model', 'qwen-audio-3.1-asr-flash-streaming')
    b = AliyunBackend()
    s = b.open_live(SttOptions(provider='aliyun'))
    for pcm in (read_pcm('zh.wav'),):
        for i in range(0, len(pcm), 3200):
            s.push(pcm[i:i + 3200])
    res = await s.finish()
    await b.aclose()
    assert '今天' in res.text


async def test_abort_then_dictate_again(backend):
    await backend.warmup()
    s = backend.open_live(SttOptions(provider='aliyun'))
    s.push(read_pcm('zh.wav')[:16000])
    await asyncio.sleep(0.3)
    s.abort()
    await asyncio.sleep(0.3)
    s2 = backend.open_live(SttOptions(provider='aliyun'))
    pcm = read_pcm('zh.wav')
    for i in range(0, len(pcm), 3200):
        s2.push(pcm[i:i + 3200])
    res = await s2.finish()
    await backend.aclose()
    assert '今天' in res.text


async def test_silence_returns_empty_text(backend):
    s = backend.open_live(SttOptions(provider='aliyun'))
    for _ in range(15):
        s.push(b'\x00' * 3200)
    res = await s.finish()
    await backend.aclose()
    assert res.text == ''


async def test_bad_key_is_reported_as_auth_error(backend, monkeypatch):
    monkeypatch.setenv('ALIYUN-APIKEY', 'sk-invalid-key-for-test')
    b = AliyunBackend()
    with pytest.raises(SttAuthError) as ei:
        await b.warmup()
    assert '地域' in ei.value.user_message
    s = DictationSession(task_id='bad', time_start=time.time(), opts=SttOptions(provider='aliyun'),
                         sync_backend=b, live_backend=b, audio_format='wav')
    s.feed(read_pcm('zh.wav')[:32000])
    with pytest.raises(SttAuthError):
        await s.finish()
    await b.aclose()


async def test_wrong_region_is_reported_as_auth_error(backend, monkeypatch):
    """Key 是国际站的，连北京地域会被拒：提示里要点出「地域」"""
    monkeypatch.setattr(Config, 'aliyun_region', 'cn')
    b = AliyunBackend()
    with pytest.raises(SttAuthError) as ei:
        await b.warmup()
    assert '地域' in ei.value.user_message
    await b.aclose()


async def test_unknown_model_is_reported_clearly(monkeypatch):
    monkeypatch.setattr(Config, 'aliyun_model', 'fun-asr-realtime-does-not-exist')
    b = AliyunBackend()
    audio, mime = encode_audio(read_pcm('zh.wav')[:32000], 'wav')
    from core.client.stt.errors import SttBadRequestError
    with pytest.raises(SttBadRequestError) as ei:
        await b.transcribe(audio, mime, SttOptions(provider='aliyun'))
    assert '模型' in ei.value.user_message
    await b.aclose()


async def test_hotword_table_roundtrip(backend):
    """创建 → 复用 → 更新同一张表 → 识别时带上 vocabulary_id；结束后把测试用的热词表删掉"""
    key = ali.get_api_key()
    words = ali.build_vocabulary(['Kubernetes', 'BigQuery'])
    client = backend._get_http()
    vid = None
    try:
        vid = await backend._vocab.sync(client, words)
        assert vid
        assert backend._vocab.cached_id(words) == vid
        words2 = ali.build_vocabulary(['Kubernetes', 'BigQuery', 'OKR'])
        assert await backend._vocab.sync(client, words2) == vid           # 更新而不是新建（每个账号最多 10 张）
        await asyncio.sleep(3)                                             # 新建 / 更新后要几秒才就绪
        s = backend.open_live(SttOptions(provider='aliyun', vocabulary=['Kubernetes', 'BigQuery', 'OKR']))
        pcm = read_pcm('en.wav')
        for i in range(0, len(pcm), 3200):
            s.push(pcm[i:i + 3200])
        res = await s.finish()
        assert 'dashboard' in res.text.lower()
    finally:
        if vid:
            async with httpx.AsyncClient(timeout=30) as c:
                await c.post(f'{ali.http_base()}/services/audio/asr/customization',
                             json={'model': 'speech-biasing', 'input': {'action': 'delete_vocabulary', 'vocabulary_id': vid}},
                             headers={'Authorization': f'Bearer {key}'})
        await backend.aclose()


async def test_file_transcribe_multichunk_real(tmp_path, monkeypatch):
    """真实云端：12 秒中英夹杂音频切成 2 块（词级时间戳 + 合并），产出 srt/txt/json"""
    import shutil

    from core.client.state import ClientState
    from core.client.transcribe.file_transcriber import FileTranscriber

    if shutil.which('ffmpeg') is None:
        pytest.skip('需要 ffmpeg')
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
