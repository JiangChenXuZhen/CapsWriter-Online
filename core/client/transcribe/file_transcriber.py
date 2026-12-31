# coding: utf-8
"""
文件转录模块

提供 FileTranscriber 类用于将音视频文件转录为字幕。

流程：
  1. ffmpeg 把音视频抽成 16kHz/单声道/16bit 的临时 WAV
  2. 按 file_seg_duration 切块（切点落在静音处），块间重叠 file_seg_overlap 秒
  3. 每块走同步端点：verbatim + 词级时间戳（不带自定义词表，二者互斥）
  4. 词级信息转成 tokens/timestamps，加上块起点偏移后用 token_merger 去重合并
  5. 热词替换后交给 ResultHandler 输出 .srt / .txt / .json
"""

from __future__ import annotations

import asyncio
import os
import tempfile
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, List, Optional

import numpy as np

from config_client import ClientConfig as Config
from core.client.events import bus
from core.client.state import console
from core.client.stt import SttError, SttOptions
from core.client.stt.audio_utils import encode_audio
from core.client.stt.parse import words_to_tokens
from core.protocol import RecognitionMessage
from core.tools.format_tools import adjust_space
from core.tools.proc import NO_WINDOW
from core.tools.token_sync import sync_tokens_from_text
from core.tools.zhconv import convert as zhconv_convert
from .chunker import Chunk, plan_chunks, quietest_point
from .media_tool import MediaTool
from .result_handler import ResultHandler
from .token_merger import merge_tokens_by_sequence_matcher
from .timestamps import smooth_timestamps
from . import logger

if TYPE_CHECKING:
    from core.client.state import ClientState
    from core.client.app import CapsWriterClient

SAMPLE_RATE = 16000
# 寻找静音切点时，在理想切点前后各看多少秒
CUT_SEARCH_WINDOW = 30.0
ENERGY_FRAME_SEC = 0.05
# 单块 429 时最多愿意等多久（文件转录不赶时间）
FILE_RATE_LIMIT_WAIT = 120.0
# 单块请求超时（20 分钟的音频，云端处理需要时间）
FILE_CHUNK_TIMEOUT = 600.0
# ffmpeg 音频抽取超时（秒）
EXTRACT_AUDIO_TIMEOUT = 300.0


class FileTranscriber:
    """
    文件转录器

    协调转录流程：检查环境 → 抽取音频 → 分块 → 云端识别 → 合并 → 保存结果
    """

    def __init__(self, app: CapsWriterClient, file: Path):
        """
        初始化文件转录器

        Args:
            app: 客户端 App 实例
            file: 要转录的文件路径
        """
        self.app = app
        self.file = file
        self.task_id: Optional[str] = None
        self._audio_duration: float = 0.0
        self._wav_path: Optional[Path] = None
        self.fail_reason: str = ''      # 失败原因（界面展示用）

    @property
    def state(self) -> ClientState:
        """快捷访问状态单例"""
        return self.app.state

    async def check(self) -> bool:
        """检查转录条件"""
        # 检查文件是否存在
        if not self.file.exists():
            logger.error(f"文件不存在: {self.file}")
            self.fail_reason = '文件不存在'
            return False

        # 检查媒体工具环境 (FFmpeg)
        if not MediaTool.check_environment():
            self.fail_reason = '未检测到 FFmpeg：请安装 FFmpeg 并把它的 bin 目录加入系统 Path'
            return False

        # 检查 API Key
        if str(Config.stt_backend).lower() != 'fake':
            from core.client.stt.env import get_api_key
            try:
                get_api_key()
            except SttError as e:
                console.print(f'[bold red]{e.user_message}[/]')
                logger.error(e.user_message)
                self.fail_reason = e.user_message
                return False

        return True

    # ------------------------------------------------------------------
    # 主流程
    # ------------------------------------------------------------------

    def _emit(self, stage: str, **extra) -> None:
        """发布文件转录进度（界面订阅）"""
        bus.emit('file', file=str(self.file), stage=stage, **extra)

    def _outputs(self) -> List[str]:
        """已生成的结果文件"""
        names = [self.file.with_suffix(ext) for ext in ('.srt', '.txt', '.json', '.merge.txt')]
        return [str(p) for p in names if p.exists()]

    async def run(self) -> Optional[RecognitionMessage]:
        """转录整个文件并保存结果；失败返回 None"""
        self._emit('extract')
        message = await self._run()
        if message is None:
            self._emit('failed', message=self.fail_reason or '转录失败，详见日志')
        else:
            self._emit('done', outputs=self._outputs())
        return message

    async def _run(self) -> Optional[RecognitionMessage]:
        self.task_id = str(uuid.uuid1())
        t_start = time.time()
        console.print(f'\n任务标识：{self.task_id}')
        console.print(f'    处理文件：{self.file}')
        logger.info(f"开始转录文件: {self.file}, 任务ID: {self.task_id}")

        try:
            console.print('    提取音频...', end='\r')
            self._wav_path = await self._extract_audio()
            if self._wav_path is None:
                self.fail_reason = self.fail_reason or '提取音频失败（文件损坏或格式不受支持）'
                return None

            self._audio_duration = await asyncio.to_thread(self._probe_wav_duration)
            console.print(f'\033[K    音频长度：{self._audio_duration:.2f}s')
            if self._audio_duration <= 0:
                console.print('[bold red]    没有提取到音频[/]')
                self.fail_reason = '没有提取到音频'
                return None

            chunks = await asyncio.to_thread(
                plan_chunks,
                self._audio_duration, float(Config.file_seg_duration), float(Config.file_seg_overlap),
                find_cut=self._find_silent_cut,
            )
            console.print(f'    分块：{len(chunks)} 块（每块约 {Config.file_seg_duration / 60:g} 分钟，'
                          f'重叠 {Config.file_seg_overlap}s）')
            self._emit('chunks', done=0, total=len(chunks))

            opts = self.app.stt.build_options(for_subtitle=True)
            tokens, stamps = await self._transcribe_chunks(chunks, opts)
            if tokens is None:
                return None

            message = await asyncio.to_thread(self._build_message, tokens, stamps, t_start)
        finally:
            self._cleanup_wav()

        # 热词 / 规则替换并同步 tokens（迁出事件循环避免阻塞实时听写）
        await asyncio.to_thread(self._apply_hotwords, message)

        # 调用结果处理器进行保存和格式化（磁盘 I/O 迁出事件循环）
        text_display = await asyncio.to_thread(ResultHandler.save_results, self.file, message)

        process_duration = message.time_complete - message.time_start
        console.print(f'\033[K    处理耗时：{process_duration:.2f}s')
        console.print(f'    识别结果：\n[green]{text_display}')

        logger.info(
            f"转录完成: {self.file}, 处理耗时: {process_duration:.2f}s, "
            f"文本长度: {len(text_display)}"
        )
        return message

    # ------------------------------------------------------------------
    # 音频抽取与分块
    # ------------------------------------------------------------------

    def _probe_wav_duration(self) -> float:
        import soundfile as sf
        info = sf.info(str(self._wav_path))
        return info.frames / info.samplerate if info.samplerate > 0 else 0.0

    def _prepare_chunk_audio(self, chunk: Chunk) -> tuple[bytes, str]:
        pcm = self._read_pcm(chunk.start, chunk.end)
        return encode_audio(pcm.astype('<i2').tobytes(), self.app.stt.audio_format)

    async def _extract_audio(self) -> Optional[Path]:
        """ffmpeg 抽取为 16k/单声道/16bit 临时 WAV（-nostdin/DEVNULL/.resolve()/超时/BaseException 清理）"""
        resolved_input = self.file.resolve()
        fd, tmp = tempfile.mkstemp(prefix='capswriter_', suffix='.wav')
        os.close(fd)
        tmp_path = Path(tmp)
        cmd = [
            'ffmpeg', '-nostdin', '-y', '-loglevel', 'error',
            '-i', str(resolved_input), '-vn',
            '-ac', '1', '-ar', str(SAMPLE_RATE), '-c:a', 'pcm_s16le', str(tmp_path),
        ]
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
                creationflags=NO_WINDOW,
            )
            _, err = await asyncio.wait_for(proc.communicate(), timeout=EXTRACT_AUDIO_TIMEOUT)
        except asyncio.TimeoutError:
            if proc is not None and proc.returncode is None:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass
            tmp_path.unlink(missing_ok=True)
            self.fail_reason = f'ffmpeg 抽取音频超时（>{EXTRACT_AUDIO_TIMEOUT:.0f}s）'
            logger.error(self.fail_reason)
            return None
        except asyncio.CancelledError:
            if proc is not None and proc.returncode is None:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass
            tmp_path.unlink(missing_ok=True)
            raise
        except BaseException as e:
            if proc is not None and proc.returncode is None:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass
            tmp_path.unlink(missing_ok=True)
            if isinstance(e, Exception):
                logger.error(f"启动 ffmpeg 失败: {e}", exc_info=True)
                self.fail_reason = f'启动 ffmpeg 失败：{e}'
                return None
            raise
        if proc.returncode != 0:
            msg = err.decode('utf-8', 'replace').strip()[-300:]
            console.print(f'[bold red]    ffmpeg 抽取音频失败：{msg}[/]')
            logger.error(f"ffmpeg 抽取音频失败: {msg}")
            self.fail_reason = f'ffmpeg 抽取音频失败：{msg}'
            tmp_path.unlink(missing_ok=True)
            return None
        return tmp_path

    def _cleanup_wav(self) -> None:
        if self._wav_path is not None:
            try:
                self._wav_path.unlink(missing_ok=True)
            except OSError as e:
                logger.debug(f"清理临时 WAV 失败: {e}")
            self._wav_path = None

    def _read_pcm(self, start: float, end: float) -> np.ndarray:
        """从临时 WAV 里读 [start, end) 秒的 int16 采样"""
        import soundfile as sf
        a, b = int(start * SAMPLE_RATE), int(end * SAMPLE_RATE)
        data, _ = sf.read(str(self._wav_path), start=a, stop=b, dtype='int16', always_2d=False)
        return data

    def _find_silent_cut(self, ideal: float) -> float:
        """在理想切点前后找最安静的位置"""
        lo = max(0.0, ideal - CUT_SEARCH_WINDOW)
        hi = min(self._audio_duration, ideal + CUT_SEARCH_WINDOW)
        pcm = self._read_pcm(lo, hi).astype(np.float32) / 32768.0
        frame = int(ENERGY_FRAME_SEC * SAMPLE_RATE)
        n = pcm.size // frame
        if n == 0:
            return ideal
        energy = np.sqrt((pcm[:n * frame].reshape(n, frame) ** 2).mean(axis=1))
        return quietest_point(energy, ENERGY_FRAME_SEC, lo)

    # ------------------------------------------------------------------
    # 云端识别与合并
    # ------------------------------------------------------------------

    async def _transcribe_chunks(self, chunks: List[Chunk], opts: SttOptions):
        """并发识别所有块，按顺序合并；任何一块失败则整体失败"""
        sem = asyncio.Semaphore(max(1, int(Config.file_concurrency)))
        done = 0
        lock = asyncio.Lock()

        async def one(chunk: Chunk):
            nonlocal done
            async with sem:
                audio, mime = await asyncio.to_thread(self._prepare_chunk_audio, chunk)
                logger.info(f"块 {chunk.index + 1}/{len(chunks)}: {chunk.start:.1f}s–{chunk.end:.1f}s，"
                            f"{len(audio) / 1024 / 1024:.1f}MB")
                result = await self._transcribe_with_timeout(audio, mime, opts, chunk.end - chunk.start)
            async with lock:
                done += 1
                console.print(f'\033[K    转录进度：{done}/{len(chunks)} 块', end='\r')
                self._emit('chunks', done=done, total=len(chunks))
            return result

        tasks = [asyncio.create_task(one(c)) for c in chunks]
        try:
            results = await asyncio.gather(*tasks)
        except BaseException as e:
            # 任一分片失败或被取消：先显式取消并等待全部同级分片退出，再允许外层 finally 删除临时 WAV
            for t in tasks:
                if not t.done():
                    t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if isinstance(e, SttError):
                console.print(f'\033[K[bold red]    云端识别失败：{e.user_message}'
                              f'{"：" + e.detail if e.detail else ""}[/]')
                logger.error(f"文件转录失败: {e.user_message} {e.detail}", exc_info=True)
                self.fail_reason = f'{e.user_message}：{e.detail}' if e.detail else e.user_message
                self.app.stt.notify_error(e)
                return None, None
            raise

        tokens: List[str] = []
        stamps: List[float] = []
        for i, (chunk, result) in enumerate(zip(chunks, results)):
            # 块内相对时间；偏移交给 merge 统一加
            new_tokens, new_stamps = words_to_tokens(result.words)
            if not new_tokens and result.text:
                # 没有词级信息（极端情况）：退化为整段文本，时间戳全部落在块起点
                new_tokens = [result.text]
                new_stamps = [0.0]
            tokens, stamps = merge_tokens_by_sequence_matcher(
                tokens, stamps, new_tokens, new_stamps,
                offset=chunk.start, overlap=float(Config.file_seg_overlap),
                is_first_segment=(i == 0),
            )
        console.print('\033[K', end='')
        return tokens, stamps

    async def _transcribe_with_timeout(self, audio: bytes, mime: str, opts: SttOptions, seconds: float = 0.0):
        return await self.app.stt.sync_backend.transcribe(
            audio, mime, opts,
            max_rate_limit_wait=FILE_RATE_LIMIT_WAIT, timeout=FILE_CHUNK_TIMEOUT, audio_seconds=seconds)

    def _build_message(self, tokens: List[str], stamps: List[float], t_start: float) -> RecognitionMessage:
        """合并后的 tokens → RecognitionMessage；繁简统一"""
        tokens, stamps = self._unify_script(tokens, stamps)
        stamps = smooth_timestamps(stamps)
        joined = ''.join(tokens)
        text = self._convert_script(joined)
        text = adjust_space(text)
        now = time.time()
        return RecognitionMessage(
            task_id=self.task_id,
            is_final=True,
            duration=self._audio_duration,
            time_start=t_start,
            time_submit=t_start,
            time_complete=now,
            text=text,
            text_accu=text,
            tokens=tokens,
            timestamps=stamps,
            backend=getattr(self.app.stt.sync_backend, 'name', ''),
        )

    # ------------------------------------------------------------------
    # 繁简
    # ------------------------------------------------------------------

    @staticmethod
    def _target_locale() -> str:
        return Config.traditional_locale if Config.traditional_convert else 'zh-cn'

    def _convert_script(self, text: str) -> str:
        """词级时间戳模式下模型常输出繁体字；按配置统一成简体（或用户要的繁体地区）"""
        if not any('一' <= ch <= '鿿' for ch in text):
            return text
        try:
            return zhconv_convert(text, self._target_locale())
        except Exception as e:
            logger.warning(f"繁简转换失败: {e}")
            return text

    def _unify_script(self, tokens: List[str], stamps: List[float]):
        """逐 token 转换（字符级），保持 tokens 与 timestamps 一一对应"""
        return [self._convert_script(t) for t in tokens], stamps

    # ------------------------------------------------------------------
    # 热词
    # ------------------------------------------------------------------

    def _apply_hotwords(self, message: RecognitionMessage) -> None:
        """对识别结果应用热词替换并同步 tokens"""
        text_accu = message.text_accu or message.text
        corrected = text_accu

        # 1. 音素热词替换
        if Config.hot:
            correction = self.app.hotword.get_phoneme_corrector().correct(text_accu, k=10)
            corrected = correction.text
            # 记录热词匹配日志
            for origin, hw, score in correction.matches:
                logger.info(f"热词匹配: 「{origin}」→「{hw}」(分数={score:.2f})")
                console.print(f'    [cyan]热词匹配:[/] 「{origin}」→「[green]{hw}[/]」(分数={score:.2f})')
            for origin, hw, score in correction.similars:
                logger.debug(f"热词参考: 「{origin}」≈「{hw}」(分数={score:.2f})")

        # 2. 规则替换
        if Config.hot_rule:
            corrected = self.app.hotword.get_rule_corrector().substitute(corrected)

        # 3. 有变化则同步到 tokens 并更新 message
        if corrected != text_accu and message.tokens:
            new_tokens, new_timestamps = sync_tokens_from_text(
                message.tokens, message.timestamps, corrected
            )
            message.text_accu = corrected
            message.text = corrected
            message.tokens = new_tokens
            message.timestamps = new_timestamps
            logger.debug(f"热词修正: {text_accu[:60]} → {corrected[:60]}")
