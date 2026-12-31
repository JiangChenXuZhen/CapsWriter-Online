# coding: utf-8
"""
历史页「识别失败一键手动救回（重新 ASR）」离线回归测试：
1. 音频路径安全校验（本地普通文件 + AUDIO_SUFFIXES 白名单，含 open_audio() 防护）
2. HistoryStore.get() 与 update_transcription() 原地更新（保留原 audio 路径）
3. 音频解码、重采样、FFmpeg 回退与数字静音检测门禁
4. 后台直调 sync 后端 + 共享后处理链路（ITN/空格/繁体/热词/去标点/正则）+ 零散文件 + 不触碰 LLM/粘贴
5. HistoryPage 按钮/防重复点击/静音二次确认/自动复制剪贴板/错误恢复完整闭环
"""
from __future__ import annotations

import asyncio
import time
import tkinter as tk
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest

from core.client.history import AUDIO_SUFFIXES, HistoryStore, validate_audio_path
from core.client.history_retry import (
    RetryResult,
    load_audio_for_retry,
    retry_history_transcription,
)
from core.client.output.result_processor import postprocess_recognition_text
from core.client.stt.base import SttResult
from core.client.stt.errors import SttNetworkError
from core.client.stt.options import SttOptions


def _write_wav(path: Path, samples: np.ndarray, rate: int = 48000, channels: int = 1) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype('<i2')
    if channels > 1:
        pcm = np.repeat(pcm[:, None], channels, axis=1)
    with wave.open(str(path), 'wb') as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm.tobytes())
    return path


def _tone(seconds: float = 0.8, rate: int = 48000, amp: float = 0.25, freq: float = 440.0) -> np.ndarray:
    t = np.arange(int(seconds * rate), dtype=np.float32) / rate
    return (amp * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)


# =============================================================================
# 1. 音频路径安全校验（H12 open_audio + 重试共用）
# =============================================================================

def test_validate_audio_path_whitelist_and_regular_file(tmp_path: Path):
    for ext in AUDIO_SUFFIXES:
        p = tmp_path / f'clip{ext}'
        p.write_bytes(b'dummy')
        assert validate_audio_path(p) == p.resolve()

    upper = tmp_path / 'UPPER.WAV'
    upper.write_bytes(b'dummy')
    assert validate_audio_path(upper) == upper.resolve()

    # 拒绝非音频后缀、目录、缺失文件与空路径
    for bad_name in ('evil.exe', 'run.bat', 'script.py', 'note.txt'):
        bad = tmp_path / bad_name
        bad.write_bytes(b'dummy')
        assert validate_audio_path(bad) is None

    fake_dir = tmp_path / 'folder.wav'
    fake_dir.mkdir()
    assert validate_audio_path(fake_dir) is None
    assert validate_audio_path(tmp_path / 'missing.wav') is None
    assert validate_audio_path('') is None
    assert validate_audio_path(None) is None


# =============================================================================
# 2. HistoryStore 按 record_id 查询与原地更新
# =============================================================================

def test_history_store_get_and_update_transcription_preserves_audio(tmp_path: Path):
    audio = _write_wav(tmp_path / '2026' / '12' / 'assets' / 'fail.wav', _tone())
    store = HistoryStore(tmp_path)
    ts = 1735600000.0
    store.add('[识别失败]', ts, audio, task_id='task-001', status='failed', backend='aliyun-live', duration=0.8)

    total, rows = store.search()
    assert total == 1
    rid = rows[0]['id']

    fetched = store.get(rid)
    assert fetched is not None
    assert fetched['status'] == 'failed'
    assert fetched['audio'] == str(audio.resolve())

    updated = store.update_transcription(
        rid,
        '救回后的文本',
        raw_text='原始救回文本',
        output_text='救回后的文本',
        status='ok',
        backend='aliyun-sync',
        duration=1.25,
    )
    assert updated is not None
    assert updated['id'] == rid
    assert updated['task_id'] == 'task-001'
    assert updated['ts'] == ts
    # 严禁改写原 audio 字段，避免破坏 .md 日记链接
    assert updated['audio'] == str(audio.resolve())
    assert updated['text'] == '救回后的文本'
    assert updated['raw_text'] == '原始救回文本'
    assert updated['output_text'] == '救回后的文本'
    assert updated['status'] == 'ok'
    assert updated['backend'] == 'aliyun-sync'
    assert updated['duration'] == pytest.approx(1.25)

    # 仍是原地 1 条记录，未产生重复行
    assert store.search()[0] == 1
    assert store.get('non-existent-id') is None
    assert store.update_transcription('non-existent-id', 'x') is None


# =============================================================================
# 3. 音频解码、重采样、FFmpeg 回退与静音检测
# =============================================================================

def test_load_audio_for_retry_resamples_and_detects_silence(tmp_path: Path):
    # 44.1 kHz 有声录音
    voiced = _write_wav(tmp_path / 'voiced.wav', _tone(seconds=0.8, rate=44100, amp=0.2), rate=44100)
    prep = load_audio_for_retry(voiced)
    assert prep.is_silent is False
    assert prep.duration == pytest.approx(0.8, abs=0.02)
    assert prep.peak > 0.1
    # 16kHz * 2 bytes * 0.8s ≈ 25600 bytes
    assert abs(len(prep.pcm16) - int(16000 * 2 * 0.8)) <= 64

    # 数字静音（时长 >= 0.5s 且 peak < 0.0002）
    silent = _write_wav(tmp_path / 'silent.wav', np.zeros(int(1.0 * 16000), dtype=np.float32), rate=16000)
    prep_silent = load_audio_for_retry(silent)
    assert prep_silent.is_silent is True
    assert prep_silent.duration == pytest.approx(1.0, abs=0.02)
    assert prep_silent.peak < 0.0002

    # 非白名单后缀抛 ValueError
    bad = tmp_path / 'malicious.exe'
    bad.write_bytes(b'MZ')
    with pytest.raises(ValueError):
        load_audio_for_retry(bad)


def test_load_audio_for_retry_ffmpeg_fallback_uses_nostdin_and_no_temp_files(monkeypatch, tmp_path: Path):
    from core.client import history_retry as retry_mod

    m4a = tmp_path / 'clip.m4a'
    m4a.write_bytes(b'fake-m4a')

    monkeypatch.setattr(retry_mod, '_read_with_soundfile', lambda p: None)
    monkeypatch.setattr(retry_mod.shutil, 'which', lambda name: 'ffmpeg')

    captured = {}
    fake_pcm = (np.clip(_tone(seconds=0.6, rate=16000, amp=0.3), -1.0, 1.0) * 32767).astype('<i2').tobytes()

    def fake_run(cmd, **kwargs):
        captured['cmd'] = cmd
        captured['kwargs'] = kwargs
        return SimpleNamespace(returncode=0, stdout=fake_pcm, stderr=b'')

    monkeypatch.setattr(retry_mod.subprocess, 'run', fake_run)

    prep = retry_mod.load_audio_for_retry(m4a, ffmpeg_timeout=12.0)
    assert '-nostdin' in captured['cmd']
    assert captured['kwargs']['stdin'] == retry_mod.subprocess.DEVNULL
    assert captured['kwargs']['timeout'] == 12.0
    assert prep.is_silent is False
    assert prep.duration == pytest.approx(0.6, abs=0.02)
    # 目录中仅原 m4a 文件，无任何临时或散文件残留
    assert [p.name for p in tmp_path.iterdir()] == ['clip.m4a']


# =============================================================================
# 4. 后台直调 sync 后端 + 共享后处理 + 静音门禁 + 零散文件
# =============================================================================

def test_retry_history_transcription_pipeline_postprocess_and_no_sidecars(monkeypatch, tmp_path: Path):
    from config_client import ClientConfig as Config

    assets = tmp_path / '2026' / '12' / 'assets'
    audio = _write_wav(assets / '(20261231-220000)[识别失败].wav', _tone(seconds=0.8, rate=48000, amp=0.25), rate=48000)

    store = HistoryStore(tmp_path)
    store.add('[识别失败]', 1735600000.0, audio, task_id='t-retry', status='failed')
    rid = store.search()[1][0]['id']

    monkeypatch.setattr(Config, 'stt_backend', 'fake')
    monkeypatch.setattr(Config, 'format_num', True)
    monkeypatch.setattr(Config, 'format_spell', True)
    monkeypatch.setattr(Config, 'traditional_convert', False)
    monkeypatch.setattr(Config, 'hot', True)
    monkeypatch.setattr(Config, 'hot_rule', True)
    monkeypatch.setattr(Config, 'trash_punc', '，。,.')
    monkeypatch.setattr(Config, 'trash_punc_thresh', 100)
    monkeypatch.setattr(Config, 'trash_punc_apps', [])

    transcribe_calls = []

    class FakeSyncBackend:
        name = 'fake-sync'

        async def transcribe(self, audio_bytes, mime, opts, *, audio_seconds=0.0, **kwargs):
            transcribe_calls.append((len(audio_bytes), mime, audio_seconds))
            return SttResult(text='我有三个python词条测试。', backend='fake-sync')

    class FakePhoneme:
        def correct(self, text, k=10):
            return SimpleNamespace(
                text=text.replace('词条', '热词'),
                matches=[('词条', '热词', 0.98)],
                similars=[],
            )

    class FakeRule:
        def substitute(self, text):
            return text.replace('测试', '验证')

    fake_hotword = SimpleNamespace(
        get_phoneme_corrector=lambda: FakePhoneme(),
        get_rule_corrector=lambda: FakeRule(),
    )
    fake_llm = MagicMock()
    fake_output = MagicMock()

    fake_stt = SimpleNamespace(
        sync_backend=FakeSyncBackend(),
        audio_format='wav',
        build_options=lambda for_subtitle=False: SttOptions(language_codes=['zh'], provider='aliyun'),
    )
    app = SimpleNamespace(stt=fake_stt, hotword=fake_hotword, llm=fake_llm, output=fake_output)

    res = asyncio.run(retry_history_transcription(app, store, rid, audio))

    assert res.status == 'ok'
    assert len(transcribe_calls) == 1
    assert transcribe_calls[0][1] == 'audio/wav'
    # 验证与共享 postprocess_recognition_text 结果完全一致（ITN + 中英文空格 + 热词 + 去末尾标点 + 正则）
    expected = postprocess_recognition_text('我有三个python词条测试。', fake_hotword).text
    assert res.text == expected
    assert '3' in res.text and 'python' in res.text and '热词' in res.text and '验证' in res.text
    assert not res.text.endswith('。')

    # 不触发 LLM 润色或自动粘贴输出
    fake_llm.process_and_output.assert_not_called()
    fake_output.output.assert_not_called()

    # 原地更新 SQLite 且不修改原 audio 路径
    row = store.get(rid)
    assert row['status'] == 'ok'
    assert row['text'] == res.text
    assert row['raw_text'] == '我有三个python词条测试。'
    assert row['audio'] == str(audio.resolve())

    # assets/ 目录下绝不产生 .srt/.txt/.json/.merge.txt 散文件
    assert [p.name for p in assets.iterdir()] == [audio.name]


def test_retry_history_silence_gate_and_empty_or_error_preserves_record(monkeypatch, tmp_path: Path):
    from config_client import ClientConfig as Config

    monkeypatch.setattr(Config, 'stt_backend', 'fake')
    silent_audio = _write_wav(tmp_path / 'silent.wav', np.zeros(16000, dtype=np.float32), rate=16000)

    store = HistoryStore(tmp_path)
    store.add('[识别失败]', 1735600001.0, silent_audio, task_id='t-sil', status='failed')
    rid = store.search()[1][0]['id']

    calls = []
    mode = {'reply': 'ok'}

    class FakeSync:
        name = 'fake-sync'

        async def transcribe(self, audio_bytes, mime, opts, *, audio_seconds=0.0, **kwargs):
            calls.append(audio_seconds)
            if mode['reply'] == 'empty':
                return SttResult(text='   ', backend='fake-sync')
            if mode['reply'] == 'error':
                raise SttNetworkError('连接超时', detail='sk-secret-token-12345')
            return SttResult(text='强行识别成功', backend='fake-sync')

    fake_stt = SimpleNamespace(
        sync_backend=FakeSync(),
        audio_format='wav',
        build_options=lambda for_subtitle=False: SttOptions(language_codes=['zh'], provider='aliyun'),
    )
    app = SimpleNamespace(stt=fake_stt, hotword=None)

    # 1. 未强制确认时拦截数字静音，绝不调用 sync_backend
    res_gate = asyncio.run(retry_history_transcription(app, store, rid, silent_audio, force_silent=False))
    assert res_gate.status == 'needs_confirm_silent'
    assert calls == []
    assert store.get(rid)['status'] == 'failed'

    # 2. 云端返回空文本时保留原记录
    mode['reply'] = 'empty'
    res_empty = asyncio.run(retry_history_transcription(app, store, rid, silent_audio, force_silent=True))
    assert res_empty.status == 'empty'
    assert len(calls) == 1
    assert store.get(rid)['status'] == 'failed'
    assert store.get(rid)['text'] == '[识别失败]'

    # 3. 后端报错时保留原记录且脱敏错误信息
    mode['reply'] = 'error'
    res_err = asyncio.run(retry_history_transcription(app, store, rid, silent_audio, force_silent=True))
    assert res_err.status == 'error'
    assert 'sk-secret-token-12345' not in res_err.message
    assert store.get(rid)['status'] == 'failed'

    # 4. 用户确认 force_silent=True 且成功 -> 原地更新为 ok
    mode['reply'] = 'ok'
    res_ok = asyncio.run(retry_history_transcription(app, store, rid, silent_audio, force_silent=True))
    assert res_ok.status == 'ok'
    assert res_ok.text == '强行识别成功'
    assert store.get(rid)['status'] == 'ok'
    assert store.get(rid)['text'] == '强行识别成功'


# =============================================================================
# 5. HistoryPage UI 交互：open_audio 白名单、防重复点击、静音确认、自动复制
# =============================================================================

@pytest.fixture
def history_page_env(tmp_path: Path, monkeypatch):
    from core.client.gui import page_history as ph_mod
    from core.client.gui import theme
    from core.client.gui.bridge import UiBridge
    from core.client.gui.context import Ctx

    root = tk.Tk()
    root.withdraw()
    bridge = UiBridge(root)

    copied = []
    monkeypatch.setattr(ph_mod, 'safe_copy', lambda text: copied.append(text) or True)

    retry_requests = []

    class FakeController:
        def retry_history_record(self, record_id, audio_path, *, store=None, force_silent=False, on_done=None):
            retry_requests.append((record_id, Path(audio_path), force_silent, on_done))
            return True

    ctx = Ctx(root=root, palette=theme.current(), bridge=bridge, controller=FakeController(), base_dir=tmp_path)
    page = ph_mod.HistoryPage(root, ctx)
    # 取消自动后台扫描，保持单测确定性（用 page.after_cancel 同步清理 page._tclCommands）
    if page._import_job is not None:
        page.after_cancel(page._import_job)
        page._import_job = None

    yield SimpleNamespace(
        root=root,
        page=page,
        bridge=bridge,
        copied=copied,
        retry_requests=retry_requests,
        ph_mod=ph_mod,
        tmp_path=tmp_path,
    )

    page.stop_background()
    bridge.close()
    root.destroy()


def test_history_page_open_audio_rejects_non_whitelist_and_allows_valid(history_page_env, monkeypatch):
    env = history_page_env
    page = env.page
    bad_exe = env.tmp_path / 'bad.exe'
    bad_exe.write_bytes(b'MZ')
    good_wav = _write_wav(env.tmp_path / 'ok.wav', _tone(seconds=0.3))

    page.store.add('危险路径记录', time.time(), bad_exe, task_id='t-bad', status='failed')
    page.store.add('正常音频记录', time.time() + 1, good_wav, task_id='t-good', status='ok')
    page._signature = None
    page.reload()

    started = []
    monkeypatch.setattr(env.ph_mod.os, 'startfile', lambda p: started.append(p))

    rows_by_task = {r['task_id']: r for r in page._rows.values()}
    bad_id = rows_by_task['t-bad']['id']
    good_id = rows_by_task['t-good']['id']

    # 选中非法扩展名记录：按钮禁用，即使强行调用 open_audio() 也绝不触发 os.startfile
    page._tree.selection_set(bad_id)
    page.show_detail()
    assert str(page._audio_button.cget('state')) == 'disabled'
    assert str(page._retry_button.cget('state')) == 'disabled'
    page.open_audio()
    assert started == []
    assert '白名单' in page._count.cget('text')

    # 选中合法音频记录（即使 status='ok'）：打开录音和重新识别按钮均启用
    page._tree.selection_set(good_id)
    page.show_detail()
    assert str(page._audio_button.cget('state')) == 'normal'
    assert str(page._retry_button.cget('state')) == 'normal'
    page.open_audio()
    assert started == [str(good_wav.resolve())]


def test_history_page_retry_dedup_silence_confirm_and_autocopy(history_page_env, monkeypatch):
    env = history_page_env
    page = env.page
    wav = _write_wav(env.tmp_path / 'retry.wav', _tone(seconds=0.8))

    page.store.add('[识别失败]', time.time(), wav, task_id='t-ui', status='failed')
    page._signature = None
    page.reload()
    rid = next(iter(page._rows))
    page._tree.selection_set(rid)
    page.show_detail()

    # 1. 连续点击两次只发一次请求（防重复点击）
    assert page.retry_selected() is True
    assert page.retry_selected() is False
    assert len(env.retry_requests) == 1
    assert str(page._retry_button.cget('state')) == 'disabled'
    assert page._retry_button.cget('text') == '识别中…'
    assert page._tree.item(rid, 'values')[2] == '识别中…'

    # 2. 回调返回静音需确认：用户点「否」则取消且释放重试锁
    monkeypatch.setattr(env.ph_mod.messagebox, 'askyesno', lambda *a, **k: False)
    _, _, _, on_done = env.retry_requests[0]
    on_done(RetryResult(status='needs_confirm_silent', record_id=rid, message='几乎静音'))
    env.bridge._poll()
    assert rid not in page._retrying
    assert len(env.retry_requests) == 1
    assert '已取消' in page._count.cget('text')
    assert str(page._retry_button.cget('state')) == 'normal'

    # 3. 再次触发，用户点「是」-> 自动以 force_silent=True 发起第二次请求
    monkeypatch.setattr(env.ph_mod.messagebox, 'askyesno', lambda *a, **k: True)
    assert page.retry_selected() is True
    env.retry_requests[-1][3](RetryResult(status='needs_confirm_silent', record_id=rid, message='几乎静音'))
    env.bridge._poll()
    assert len(env.retry_requests) == 3
    assert env.retry_requests[-1][2] is True  # force_silent=True

    # 4. 第二次识别成功 -> 写入库 + 自动复制剪贴板 + 刷新列表与详情 + 恢复按钮
    page.store.update_transcription(rid, '手动救回成功文本', raw_text='手动救回成功文本', output_text='手动救回成功文本', status='ok')
    env.retry_requests[-1][3](RetryResult(status='ok', record_id=rid, text='手动救回成功文本', message='已重新识别并复制到剪贴板'))
    env.bridge._poll()

    assert rid not in page._retrying
    assert env.copied == ['手动救回成功文本']
    assert '已重新识别并复制到剪贴板' in page._count.cget('text')
    assert '手动救回成功文本' in page._detail.get('1.0', 'end')
    assert page._tree.item(rid, 'values')[2] == '已识别'
    assert str(page._retry_button.cget('state')) == 'normal'

    # 5. 失败回调 -> 释放重试锁并展示失败提示，保留原记录
    assert page.retry_selected() is True
    env.retry_requests[-1][3](RetryResult(status='error', record_id=rid, message='网络超时'))
    env.bridge._poll()
    assert rid not in page._retrying
    assert '网络超时' in page._count.cget('text')
    assert str(page._retry_button.cget('state')) == 'normal'


def test_controller_retry_history_record_handles_unstarted_and_runs_coro(tmp_path: Path):
    from core.client.gui.controller import ClientController

    ctl = ClientController()
    got = []
    # 客户端尚未启动时必须安全回调 error，不抛异常
    assert ctl.retry_history_record('rec-1', tmp_path / 'a.wav', on_done=got.append) is False
    assert len(got) == 1 and got[0].status == 'error'
