# coding: utf-8
"""文件转录：ffmpeg 抽取 → 云端词级识别 → 热词 → 输出 srt/txt/json（离线，用 FakeBackend）"""

import json
import shutil
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

import config_client
from core.client.state import ClientState
from core.client.stt import SttManager
from core.client.stt.fake import FakeBackend
from core.client.stt.parse import WordInfo
from core.client.transcribe.file_transcriber import FileTranscriber

Config = config_client.ClientConfig

pytestmark = pytest.mark.skipif(shutil.which('ffmpeg') is None, reason='需要 ffmpeg')


def make_wav(path: Path, seconds: float) -> None:
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b'\x00\x00' * int(16000 * seconds))


def words_for(text_with_times):
    return [WordInfo(t, s, e) for t, s, e in text_with_times]


class StubHotword:
    def __init__(self, mapping=None):
        m = mapping or {}
        self.pc = SimpleNamespace(correct=lambda text, k=10: SimpleNamespace(
            text=_replace(text, m), matches=[], similars=[]))
        self.rc = SimpleNamespace(substitute=lambda t: t)

    def get_phoneme_corrector(self):
        return self.pc

    def get_rule_corrector(self):
        return self.rc


def _replace(text, m):
    for a, b in m.items():
        text = text.replace(a, b)
    return text


def make_app(backend, hot=None):
    app = SimpleNamespace()
    app.state = ClientState(app=app)
    app.stt = SttManager(app, sync_backend=backend, live_backend=None)
    app.hotword = hot or StubHotword()
    return app


@pytest.fixture
def cfg(monkeypatch):
    monkeypatch.setattr(Config, 'file_save_srt', True)
    monkeypatch.setattr(Config, 'file_save_txt', True)
    monkeypatch.setattr(Config, 'file_save_json', True)
    monkeypatch.setattr(Config, 'file_save_merge', False)
    monkeypatch.setattr(Config, 'traditional_convert', False)
    monkeypatch.setattr(Config, 'hot', True)
    monkeypatch.setattr(Config, 'hot_rule', True)


async def test_single_chunk_end_to_end(tmp_path, cfg):
    media = tmp_path / 'talk.wav'
    make_wav(media, 6.0)
    # 模型在词级时间戳模式下输出繁体字（阶段 0 实测），应被统一成简体
    words = words_for([
        ('今', 0.1, 0.2), ('天', 0.2, 0.6), ('我', 0.6, 0.8), ('們', 0.8, 1.0), ('來', 1.0, 1.2),
        ('測', 1.2, 1.4), ('試', 1.4, 1.6), ('開普斯', 1.6, 2.4), ('。', 2.4, 2.5),
        ('Please', 3.0, 3.3), ('open', 3.3, 3.5), ('it.', 3.5, 4.0),
    ])
    backend = FakeBackend(words=words)
    app = make_app(backend, StubHotword({'开普斯': 'CapsWriter'}))
    ft = FileTranscriber(app, media)

    assert await ft.check()
    msg = await ft.run()

    assert msg is not None and msg.is_final
    assert msg.duration == pytest.approx(6.0, abs=0.05)
    # 繁→简 + 热词替换 + 英文间距
    assert '我们来测试' in msg.text
    assert 'CapsWriter' in msg.text
    assert 'Please open it.' in msg.text
    assert '們' not in msg.text and all('們' not in t and '來' not in t for t in msg.tokens)
    assert len(msg.tokens) == len(msg.timestamps)

    # 只调用了一次云端，且是字幕模式：verbatim + 词级时间戳 + 无词表
    assert len(backend.calls) == 1
    opts = backend.calls[0][2]
    assert opts.mode == 'verbatim' and opts.word_timestamps and opts.vocabulary == []

    # 输出文件
    srt_text = (tmp_path / 'talk.srt').read_text(encoding='utf-8')
    assert '00:00:00' in srt_text and 'CapsWriter' in srt_text
    txt = (tmp_path / 'talk.txt').read_text(encoding='utf-8')
    assert '我们来测试' in txt
    j = json.loads((tmp_path / 'talk.json').read_text(encoding='utf-8'))
    assert len(j['tokens']) == len(j['timestamps']) > 5
    assert not list(Path(__import__('tempfile').gettempdir()).glob('capswriter_*.wav'))   # 临时 WAV 已清理


async def test_traditional_requested_keeps_traditional(tmp_path, cfg, monkeypatch):
    monkeypatch.setattr(Config, 'traditional_convert', True)
    monkeypatch.setattr(Config, 'traditional_locale', 'zh-hant')
    media = tmp_path / 'a.wav'
    make_wav(media, 3.0)
    backend = FakeBackend(words=words_for([('软', 0.1, 0.3), ('件', 0.3, 0.6)]))
    ft = FileTranscriber(make_app(backend), media)
    msg = await ft.run()
    assert '軟' in msg.text or '軟件' in msg.text or '軟體' in msg.text


async def test_cloud_failure_is_reported_and_no_files_written(tmp_path, cfg):
    from core.client.stt.errors import SttServerError
    media = tmp_path / 'b.wav'
    make_wav(media, 3.0)
    app = make_app(FakeBackend(error=SttServerError('503 overloaded')))
    ft = FileTranscriber(app, media)
    assert await ft.run() is None
    assert not (tmp_path / 'b.srt').exists() and not (tmp_path / 'b.json').exists()


async def test_missing_file_and_bad_media(tmp_path, cfg):
    app = make_app(FakeBackend())
    assert not await FileTranscriber(app, tmp_path / 'nope.mp4').check()
    bad = tmp_path / 'bad.mp4'
    bad.write_bytes(b'not a media file')
    assert await FileTranscriber(app, bad).run() is None


async def test_multi_chunk_uses_silence_and_merges(tmp_path, cfg, monkeypatch):
    """24 秒音频、每块 12 秒：切点应落在 12 秒附近的静音处，块间合并后不重复"""
    import numpy as np
    monkeypatch.setattr(Config, 'file_seg_duration', 12)
    monkeypatch.setattr(Config, 'file_seg_overlap', 4)
    monkeypatch.setattr(Config, 'file_concurrency', 1)

    sr = 16000
    t = np.arange(sr * 24) / sr
    sig = (0.3 * np.sin(2 * np.pi * 300 * t) * 32767).astype('<i2')
    sig[int(sr * 11.0):int(sr * 12.5)] = 0                       # 11.0–12.5s 静音
    media = tmp_path / 'long.wav'
    with wave.open(str(media), 'wb') as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes(sig.tobytes())

    text = '今天我们一起去公园玩然后回家吃饭晚上看电影睡觉好'      # 24 字，每字 1 秒，对应整段音频 0..24s
    assert len(text) == 24

    class ChunkAwareBackend(FakeBackend):
        """按收到的音频时长反推块范围：第 1 块从 0 开始，第 2 块结尾对齐到 24s"""
        async def transcribe(self, audio, mime, opts, **kw):
            import io, soundfile as sf
            await super().transcribe(audio, mime, opts, **kw)
            data, rate = sf.read(io.BytesIO(audio), dtype='int16')
            d = len(data) / rate
            first = len(self.calls) == 1
            start = 0.0 if first else 24.0 - d
            lo, hi = int(round(start)), int(round(start + d))
            ws = [WordInfo(text[i], i - start, i - start + 1.0) for i in range(lo, min(hi, 24))]
            from core.client.stt.base import SttResult
            return SttResult(text=''.join(w.text for w in ws), words=ws, backend='fake')

    backend = ChunkAwareBackend()
    ft = FileTranscriber(make_app(backend), media)
    msg = await ft.run()

    assert len(backend.calls) == 2
    # 两块重叠 4 秒；合并后文本完整且不重复
    assert msg.text.replace(' ', '') == text
    assert msg.timestamps == sorted(msg.timestamps)
    assert (tmp_path / 'long.srt').exists()
