# coding: utf-8
"""录音先落盘 WAV，再压缩为 Opus；编码失败、超时或退出时保留 WAV。"""

from __future__ import annotations

import re
import os
import shutil
import tempfile
import threading
import time
import wave
from pathlib import Path
from subprocess import DEVNULL, PIPE, Popen, TimeoutExpired, run
from typing import Optional

import numpy as np

from config_client import ClientConfig as Config
from core.tools.proc import NO_WINDOW
from . import logger

# 结果处理器可能用另一个管理器重命名，因此按原始 WAV 路径共享编码任务。
_ENCODERS_LOCK = threading.Lock()
_ENCODERS: dict[Path, tuple[Popen, Path]] = {}


class AudioFileManager:
    SAMPLE_RATE = 48000

    def __init__(self, sample_rate: Optional[int] = None):
        self.file_path: Optional[Path] = None
        self.file_handle = None
        self.channels = 1
        self.sample_rate = int(sample_rate or self.SAMPLE_RATE)
        self._has_ffmpeg = shutil.which('ffmpeg') is not None

    def create(self, channels: int, time_start: float):
        self.channels = channels
        stamp = time.localtime(time_start)
        folder = Path(time.strftime('%Y/%m', stamp)) / 'assets'
        folder.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=time.strftime('(%Y%m%d-%H%M%S)', stamp), suffix='.wav', dir=folder)
        os.close(fd)
        self.file_path = Path(name)
        self.file_handle = wave.open(str(self.file_path), 'wb')
        self.file_handle.setnchannels(channels)
        self.file_handle.setsampwidth(2)
        self.file_handle.setframerate(self.sample_rate)
        return self.file_path, self.file_handle

    def write(self, data: np.ndarray) -> None:
        if self.file_handle is not None:
            pcm = (np.clip(data, -1, 1) * 32767).astype('<i2').tobytes()
            self.file_handle.writeframes(pcm)
            self.file_handle._file.flush()

    def finish(self) -> Optional[Path]:
        if self.file_handle is None:
            return self.file_path
        self.file_handle.close()
        self.file_handle = None
        audio_format = str(getattr(Config, 'audio_archive_format', 'opus')).lower()
        if self._has_ffmpeg and audio_format != 'wav':
            suffix = '.mp3' if audio_format == 'mp3' else '.opus'
            pending = self.file_path.with_suffix('.encoding' + suffix)
            codec = (['-c:a', 'libmp3lame', '-b:a', '64k'] if suffix == '.mp3' else
                     ['-c:a', 'libopus', '-b:a', '24k', '-vbr', 'on', '-application', 'voip', '-compression_level', '10'])
            command = ['ffmpeg', '-nostdin', '-v', 'error', '-n', '-i', str(self.file_path),
                       '-ac', '1', '-ar', '24000', *codec, str(pending)]
            try:
                encoder = Popen(command, stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL, creationflags=NO_WINDOW)
                with _ENCODERS_LOCK:
                    _ENCODERS[self.file_path] = (encoder, pending)
            except OSError as e:
                logger.warning(f'无法压缩录音，已保留 WAV: {e}')
        return self.file_path

    @classmethod
    def wait_or_cleanup_encoders(cls, timeout: float = 2.0) -> None:
        """退出时等待在途压缩子进程收尾，超时则终止并清理未完成的临时文件（原 WAV 始终保留）。"""
        with _ENCODERS_LOCK:
            items = list(_ENCODERS.items())
            _ENCODERS.clear()
        deadline = time.monotonic() + max(0.0, timeout)
        for _, (encoder, pending) in items:
            try:
                remaining = max(0.0, deadline - time.monotonic())
                if encoder.poll() is None:
                    try:
                        encoder.wait(timeout=remaining)
                    except TimeoutExpired:
                        encoder.kill()
                        try:
                            encoder.wait(timeout=1.0)
                        except TimeoutExpired:
                            pass
            except OSError:
                pass
            finally:
                if pending.exists() and encoder.poll() is not None:
                    try:
                        pending.unlink()
                    except OSError:
                        pass

    def rename(self, text: str, time_start: float) -> Optional[Path]:
        if self.file_path is None:
            return None
        with _ENCODERS_LOCK:
            job = _ENCODERS.pop(self.file_path, None)
        if job:
            encoder, pending = job
            try:
                code = encoder.wait(timeout=10)
                if code == 0 and pending.is_file() and self._valid_encoding(pending):
                    compressed = pending.with_name(pending.name.replace('.encoding', ''))
                    pending.replace(compressed)
                    original = self.file_path
                    self.file_path = compressed
                    # 只清理本次新录音的中间 WAV，已有历史录音从不转码或删除。
                    try:
                        original.unlink()
                    except OSError as e:
                        logger.warning(f'压缩完成，中间 WAV 另行保留: {e}')
                else:
                    logger.warning('录音压缩失败，保留原始 WAV')
            except TimeoutExpired:
                encoder.kill()
                encoder.wait()
                logger.warning('录音压缩超时，保留原始 WAV')
            except OSError as e:
                logger.warning(f'录音压缩收尾失败，原始录音保留: {e}')
            finally:
                if pending.exists() and encoder.poll() is not None:
                    try:
                        pending.unlink()
                    except OSError:
                        pass
        if not self.file_path.exists():
            logger.warning(f'录音文件不存在: {self.file_path}')
            return None
        stamp = time.strftime('%Y%m%d-%H%M%S', time.localtime(time_start))
        clean = re.sub(r'[\\/:\"*?<>|\x00-\x1f]', ' ', text[:Config.audio_name_len]).rstrip(' .')
        stem = f'({stamp}){clean}'
        target = self.file_path.with_name(stem + self.file_path.suffix)
        count = 2
        while target.exists() and target != self.file_path:
            target = self.file_path.with_name(f'{stem} ({count}){self.file_path.suffix}')
            count += 1
        try:
            self.file_path.rename(target)
            self.file_path = target
        except OSError as e:
            logger.error(f'录音重命名失败，文件仍保留: {e}')
        return self.file_path

    def _valid_encoding(self, pending: Path) -> bool:
        """完整解码并核对时长后才清理 WAV，不仅依赖编码器退出码和文件大小。"""
        try:
            with wave.open(str(self.file_path), 'rb') as source:
                expected = source.getnframes() / source.getframerate()
            result = run(['ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-i', str(pending),
                          '-progress', 'pipe:1', '-nostats', '-f', 'null', '-'],
                         stdin=DEVNULL, stdout=PIPE, stderr=DEVNULL, timeout=10,
                         creationflags=NO_WINDOW, text=True)
            timestamps = [int(line.split('=', 1)[1]) / 1e6 for line in result.stdout.splitlines()
                          if line.startswith('out_time_us=') and line.split('=', 1)[1].lstrip('-').isdigit()]
            return result.returncode == 0 and bool(timestamps) and abs(timestamps[-1] - expected) <= 0.1
        except (OSError, ValueError, wave.Error, TimeoutExpired):
            return False
