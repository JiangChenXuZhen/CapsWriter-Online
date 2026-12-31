# coding: utf-8
"""录音文件管理：ffmpeg 编码 mp3 后立即重命名不能失败"""

import shutil
import time
import subprocess
import wave

import numpy as np
import pytest

from core.client.audio.file_manager import AudioFileManager

pytestmark = pytest.mark.skipif(shutil.which('ffmpeg') is None, reason='需要 ffmpeg')


def test_rename_right_after_finish_waits_for_ffmpeg(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fm = AudioFileManager()
    t0 = time.time()
    path, _ = fm.create(1, t0)
    assert path.suffix == '.wav'     # 先落盘，编码失败也有原始录音
    tone = (0.3 * np.sin(np.arange(48000 * 2) * 0.05)).astype(np.float32).reshape(-1, 1)
    fm.write(tone)
    fm.finish()

    # 识别失败 / 结果极快时，ResultProcessor 用的是另一个实例，只知道路径
    other = AudioFileManager()
    other.file_path = path
    renamed = other.rename('你好 world', t0)

    assert renamed is not None and renamed != path
    assert renamed.exists() and not path.exists()
    assert renamed.suffix == '.opus'
    assert '你好 world' in renamed.name


def test_opus_is_small_and_decodes_to_complete_audio(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fm = AudioFileManager()
    t0 = time.time()
    path, _ = fm.create(2, t0)
    tone = (0.3 * np.sin(np.arange(48000 * 3) * 0.05)).astype(np.float32)
    fm.write(np.column_stack((tone, tone)))
    fm.finish()
    final = fm.rename('压缩验证', t0)
    assert final.suffix == '.opus' and final.stat().st_size < 3 * 192000 // 8 / 2
    decoded = subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-i', str(final), '-f', 's16le', '-ar', '24000', '-ac', '1', '-'],
                             capture_output=True, timeout=15)
    assert decoded.returncode == 0
    assert abs(len(decoded.stdout) / 2 / 24000 - 3) < 0.05


def test_encoder_failure_keeps_complete_wav(tmp_path, monkeypatch):
    from core.client.audio import file_manager as module
    monkeypatch.chdir(tmp_path)
    class FailedEncoder:
        def __init__(self, *args, **kwargs): pass
        def wait(self, **kwargs): return 1
        def poll(self): return 1
    monkeypatch.setattr(module, 'Popen', FailedEncoder)
    fm = AudioFileManager()
    t0 = time.time()
    fm.create(1, t0)
    fm.write(np.ones((48000, 1), dtype=np.float32) * 0.2)
    fm.finish()
    final = fm.rename('编码失败', t0)
    assert final.suffix == '.wav'
    with wave.open(str(final)) as wav:
        assert wav.getnframes() == 48000


def test_same_second_and_same_text_do_not_overwrite_recordings(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(__import__('config_client').ClientConfig, 'audio_archive_format', 'wav')
    paths = []
    t0 = time.time()
    for _ in range(2):
        fm = AudioFileManager()
        fm.create(1, t0)
        fm.write(np.zeros((4800, 1), dtype=np.float32))
        fm.finish()
        paths.append(fm.rename('重复内容', t0))
    assert paths[0] != paths[1] and all(path.is_file() for path in paths)


def test_invalid_encoded_file_does_not_replace_the_original(tmp_path, monkeypatch):
    from core.client.audio import file_manager as module
    monkeypatch.chdir(tmp_path)
    class BrokenSuccess:
        def __init__(self, command, **kwargs):
            __import__('pathlib').Path(command[-1]).write_bytes(b'not a recording')
        def wait(self, **kwargs): return 0
        def poll(self): return 0
    monkeypatch.setattr(module, 'Popen', BrokenSuccess)
    fm = AudioFileManager()
    stamp = time.time()
    fm.create(1, stamp)
    fm.write(np.full((48000, 1), 0.1, dtype=np.float32))
    fm.finish()
    final = fm.rename('损坏编码保留原音', stamp)
    assert final.suffix == '.wav'
    with wave.open(str(final)) as original:
        assert original.getnframes() == 48000
