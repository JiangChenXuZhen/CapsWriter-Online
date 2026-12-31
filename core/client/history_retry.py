# coding: utf-8
"""
历史录音一键重新识别（手动救回）

职责：
1. 严格校验音频路径（本地普通文件 + AUDIO_SUFFIXES 白名单）
2. 后台解码任意常见录音格式（WAV/FLAC/OGG/OPUS/MP3/M4A/AAC）为 16kHz 单声道 int16 PCM，
   全程在内存完成，不向 assets/ 目录写入 .srt/.txt/.json 等散文件
3. 检测数字静音（沿用 SILENCE_MIN_SECONDS / SILENCE_PEAK），未强制确认时不消耗云端额度
4. 直调当前 STT sync 后端并复用 ResultProcessor 同款后处理链路（默认不自动触发 LLM 润色或粘贴）
5. 原地更新 HistoryStore（保留原 audio 路径，不破坏已有日记链接）
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np

from config_client import ClientConfig as Config
from core.client.audio.recorder import SILENCE_MIN_SECONDS, SILENCE_PEAK
from core.client.history import HistoryStore, validate_audio_path
from core.client.output.result_processor import postprocess_recognition_text
from core.client.stt.audio_utils import (
    TARGET_RATE,
    StreamingResampler,
    encode_audio,
    float_to_pcm16,
)
from core.client.stt.env import redact
from core.client.stt.errors import SttError
from core.tools.proc import NO_WINDOW
from . import logger

FFMPEG_DECODE_TIMEOUT = 30.0


@dataclass
class PreparedAudio:
    """已解码待识别的 16kHz 单声道 PCM 及质量特征"""
    pcm16: bytes
    duration: float
    peak: float
    is_silent: bool


@dataclass
class RetryResult:
    """一次历史记录手动重新识别的结果"""
    status: str  # 'ok' | 'needs_confirm_silent' | 'empty' | 'error'
    record_id: str
    text: str = ''
    raw_text: str = ''
    duration: float = 0.0
    peak: float = 0.0
    backend: str = ''
    message: str = ''
    record: Optional[dict] = None


def _read_wav_stdlib(path: Path) -> Optional[tuple[np.ndarray, int]]:
    """使用标准库 wave 快速读取标准 PCM WAV，失败返回 None 交由下游解码器处理"""
    if path.suffix.lower() != '.wav':
        return None
    try:
        with wave.open(str(path), 'rb') as wf:
            sampwidth = wf.getsampwidth()
            channels = wf.getnchannels()
            rate = wf.getframerate()
            frames = wf.getnframes()
            if channels <= 0 or rate <= 0 or frames <= 0:
                return np.zeros(0, dtype=np.float32), max(1, rate)
            raw = wf.readframes(frames)
    except (wave.Error, OSError, EOFError):
        return None

    if sampwidth == 2:
        data = np.frombuffer(raw, dtype='<i2').astype(np.float32) / 32768.0
    elif sampwidth == 1:
        data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif sampwidth == 4:
        data = np.frombuffer(raw, dtype='<i4').astype(np.float32) / 2147483648.0
    else:
        return None

    if channels > 1:
        usable = (data.size // channels) * channels
        data = data[:usable].reshape(-1, channels).mean(axis=1)
    return data, int(rate)


def _read_with_soundfile(path: Path) -> Optional[tuple[np.ndarray, int]]:
    """使用 soundfile 读取 FLAC/OGG/OPUS/WAV/MP3 等格式，不支持时返回 None"""
    try:
        import soundfile as sf
        data, rate = sf.read(str(path), dtype='float32', always_2d=False)
    except Exception:
        return None
    arr = np.asarray(data, dtype=np.float32)
    if arr.ndim == 2:
        arr = arr.mean(axis=1)
    return arr, int(rate)


def _decode_with_ffmpeg(path: Path, timeout: float = FFMPEG_DECODE_TIMEOUT) -> tuple[np.ndarray, int]:
    """回退使用 ffmpeg -nostdin 直接在内存管道解码为 16kHz 单声道 PCM（零临时文件）"""
    ffmpeg_bin = shutil.which('ffmpeg')
    if not ffmpeg_bin:
        raise RuntimeError('无法解码该音频格式且未检测到 FFmpeg')
    cmd = [
        ffmpeg_bin, '-nostdin', '-v', 'error',
        '-i', str(path), '-vn',
        '-ac', '1', '-ar', str(TARGET_RATE),
        '-f', 's16le', '-',
    ]
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=NO_WINDOW,
        )
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f'FFmpeg 解码音频超时（>{timeout:.0f}s）') from e
    except OSError as e:
        raise RuntimeError(f'启动 FFmpeg 失败：{e}') from e

    if proc.returncode != 0:
        err_msg = proc.stderr.decode('utf-8', 'replace').strip()[-240:]
        raise RuntimeError(f'FFmpeg 解码失败：{err_msg or f"exit {proc.returncode}"}')

    raw = proc.stdout
    usable = (len(raw) // 2) * 2
    if usable == 0:
        return np.zeros(0, dtype=np.float32), TARGET_RATE
    samples = np.frombuffer(raw[:usable], dtype='<i2').astype(np.float32) / 32768.0
    return samples, TARGET_RATE


def load_audio_for_retry(
    audio_path: str | Path,
    *,
    ffmpeg_timeout: float = FFMPEG_DECODE_TIMEOUT,
) -> PreparedAudio:
    """
    校验并加载本地音频文件，返回 16kHz 单声道 PCM、时长、峰值与数字静音判定。
    """
    resolved = validate_audio_path(audio_path)
    if resolved is None:
        raise ValueError('录音文件不存在或不在允许的音频格式白名单中')

    decoded = _read_wav_stdlib(resolved)
    if decoded is None:
        decoded = _read_with_soundfile(resolved)
    if decoded is None:
        decoded = _decode_with_ffmpeg(resolved, timeout=ffmpeg_timeout)

    samples, sample_rate = decoded
    if sample_rate <= 0 or samples.size == 0:
        raise ValueError('录音文件为空或未包含有效音频')

    duration = float(samples.size) / float(sample_rate)
    peak = float(np.abs(samples).max()) if samples.size else 0.0
    is_silent = (duration >= SILENCE_MIN_SECONDS) and (peak < SILENCE_PEAK)

    if sample_rate != TARGET_RATE:
        resampled = StreamingResampler(sample_rate, TARGET_RATE).process(samples)
    else:
        resampled = samples

    pcm16 = float_to_pcm16(resampled)
    if not pcm16:
        raise ValueError('录音文件未解码出有效音频数据')

    return PreparedAudio(
        pcm16=pcm16,
        duration=duration,
        peak=peak,
        is_silent=is_silent,
    )


async def retry_history_transcription(
    app,
    store: HistoryStore,
    record_id: str,
    audio_path: str | Path,
    *,
    force_silent: bool = False,
) -> RetryResult:
    """
    针对单条历史记录执行后台重新识别并原地更新 HistoryStore：
    - 直调当前 STT sync 后端（不生成 .srt/.txt/.json 散文件）
    - 复用 ResultProcessor 同款后处理链路（默认不自动触发 LLM 润色或粘贴）
    - 检测到数字静音且 force_silent=False 时返回 needs_confirm_silent，不盲目调用云端 API
    """
    resolved = validate_audio_path(audio_path)
    if resolved is None:
        return RetryResult(
            status='error',
            record_id=record_id,
            message='录音文件不存在或格式不受支持',
        )

    stt = getattr(app, 'stt', None)
    sync_backend = getattr(stt, 'sync_backend', None) if stt is not None else None
    if stt is None or sync_backend is None:
        return RetryResult(
            status='error',
            record_id=record_id,
            message='识别后端尚未就绪',
        )

    # 先校验 API Key（非 fake 后端），避免先解码/请求再失败
    if str(Config.stt_backend).lower() != 'fake':
        from core.client.stt.env import get_api_key
        try:
            get_api_key()
        except SttError as e:
            return RetryResult(
                status='error',
                record_id=record_id,
                message=redact(e.user_message),
            )

    try:
        prepared = await asyncio.to_thread(load_audio_for_retry, resolved)
    except Exception as e:
        logger.warning(f'历史记录 {record_id} 解码音频失败: {e}')
        return RetryResult(
            status='error',
            record_id=record_id,
            message=redact(str(e)),
        )

    # 数字静音二次确认门禁：未显式确认时不消耗云端识别额度
    if prepared.is_silent and not force_silent:
        return RetryResult(
            status='needs_confirm_silent',
            record_id=record_id,
            duration=prepared.duration,
            peak=prepared.peak,
            message=f'检测到该录音（{prepared.duration:.1f} 秒）几乎全静音，仍要消耗额度重新识别吗？',
        )

    try:
        audio_bytes, mime = await asyncio.to_thread(
            encode_audio, prepared.pcm16, stt.audio_format
        )
        opts = stt.build_options(for_subtitle=False)
        opts.validate(live=False)
        stt_result = await sync_backend.transcribe(
            audio_bytes,
            mime,
            opts,
            audio_seconds=prepared.duration,
        )
    except SttError as e:
        err_msg = f'{e.user_message}（{e.detail}）' if e.detail else e.user_message
        safe_msg = redact(err_msg)
        logger.warning(f'历史记录 {record_id} 重新识别失败: {safe_msg}')
        return RetryResult(
            status='error',
            record_id=record_id,
            duration=prepared.duration,
            peak=prepared.peak,
            message=safe_msg,
        )
    except Exception as e:
        safe_msg = redact(str(e))
        logger.warning(f'历史记录 {record_id} 重新识别异常: {safe_msg}', exc_info=True)
        return RetryResult(
            status='error',
            record_id=record_id,
            duration=prepared.duration,
            peak=prepared.peak,
            message=safe_msg,
        )

    raw_text = (getattr(stt_result, 'text', '') or '').strip()
    backend_name = getattr(stt_result, 'backend', '') or getattr(sync_backend, 'name', '')
    hotword = getattr(app, 'hotword', None)

    pp = await asyncio.to_thread(postprocess_recognition_text, raw_text, hotword)
    final_text = pp.text.strip()
    if not final_text:
        return RetryResult(
            status='empty',
            record_id=record_id,
            raw_text=raw_text,
            duration=prepared.duration,
            peak=prepared.peak,
            backend=backend_name,
            message='云端未识别出文字，已保留原记录',
        )

    try:
        updated = await asyncio.to_thread(
            store.update_transcription,
            record_id,
            final_text,
            raw_text=raw_text,
            output_text=final_text,
            status='ok',
            backend=backend_name,
            duration=prepared.duration,
        )
    except Exception as e:
        safe_msg = redact(str(e))
        logger.warning(f'历史记录 {record_id} 写回数据库失败: {safe_msg}')
        return RetryResult(
            status='error',
            record_id=record_id,
            text=final_text,
            raw_text=raw_text,
            duration=prepared.duration,
            peak=prepared.peak,
            backend=backend_name,
            message=f'识别成功但写回历史库失败：{safe_msg}',
        )

    return RetryResult(
        status='ok',
        record_id=record_id,
        text=final_text,
        raw_text=raw_text,
        duration=prepared.duration,
        peak=prepared.peak,
        backend=backend_name,
        message='已重新识别并复制到剪贴板',
        record=updated,
    )
