# coding: utf-8
"""
阿里云百炼实时语音识别（WebSocket）：Fun-ASR / Qwen-Audio 流式模型

协议（官方文档 + 实测）：
  - 连接 wss://<域名>/api-ws/v1/inference，握手时校验 Key（Authorization: Bearer）
  - 发 run-task（模型名、format=pcm、sample_rate=16000，可选 vocabulary_id / language_hints），等 task-started
  - 之后发二进制音频帧；服务端回 result-generated：sentence_end=false 是临时文本，true 是该句定稿
  - 发 finish-task，等 task-finished；同一条连接可以接着跑下一个 task
实测结论（新加坡节点、Tier 无关）：
  - 建连 1.4~2.2s，run-task 到 task-started 约 0.35s；所以保留一条空闲连接，按键时直接复用
    （空闲 90s 仍可用，200s 时已被服务端断开，所以预热每 30s 检查一次，旧了就换新的）
  - 松手（finish-task）到最后一个事件约 0.4~0.6s
  - 音频可以远快于实时地发（3 分钟音频 1.3 秒发完，整体约 11 倍速出结果）：
    回退整段识别、文件转录都靠这点，不必走「上传到 OSS + 异步任务」那条慢路径
  - qwen-audio-3.x / qwen-audio-4-asr-streaming 与 fun-asr-realtime 沿用同一套 DashScope WebSocket 协议；
    qwen-audio-4-asr-streaming 默认 intermediate_result_enabled=false，实时听写时自动显式开启以支持边说边预览
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from config_client import BASE_DIR, ClientConfig as Config

from . import logger
from .base import SttResult
from .env import get_api_key, redact
from .errors import (
    SttAuthError, SttBadRequestError, SttConfigError, SttError, SttNetworkError, SttRateLimitError,
    SttServerError, SttTimeoutError, from_http_status,
)
from .options import SttOptions
from .parse import WordInfo
from ..usage import KIND_LIVE, KIND_SYNC, tracker

SAMPLE_RATE = 16000
BYTES_PER_SECOND = SAMPLE_RATE * 2

LIVE_FRAME = 3200               # 麦克风听写：每帧约 100ms
BURST_FRAME = 16000             # 整段 / 文件：每帧 0.5s（官方要求单帧 1~16KB）

CONNECT_TIMEOUT = 8.0           # 建连正常 1.4~2.2s；超过 8s 多半网络有问题
START_TIMEOUT = 8.0             # 新连接上 run-task 到 task-started
POOLED_START_TIMEOUT = 3.0      # 复用的连接 3s 内没动静就当它已经死了，换新连接
FINAL_TIMEOUT = 6.0             # 松手后等 task-finished 的基础时长（正常约 0.5s），再加上还没处理完的积压
POOL_MAX_IDLE = 90.0            # 空闲连接最多复用多久（实测 90s 仍可用，200s 已被服务端断开；预热每 30s 检查并更换）

WS_URLS = {
    'sg': 'wss://dashscope-intl.aliyuncs.com/api-ws/v1/inference',
    'cn': 'wss://dashscope.aliyuncs.com/api-ws/v1/inference',
}
HTTP_BASES = {
    'sg': 'https://dashscope-intl.aliyuncs.com/api/v1',
    'cn': 'https://dashscope.aliyuncs.com/api/v1',
}
WORKSPACE_HOSTS = {'sg': 'ap-southeast-1', 'cn': 'cn-beijing'}

# BCP-47 前缀 → 阿里云 language_hints（只能给一个）
_LANGUAGE_HINTS = {
    'cmn': 'zh', 'zh': 'zh', 'yue': 'yue', 'en': 'en', 'ja': 'ja', 'ko': 'ko', 'de': 'de', 'fr': 'fr',
    'ru': 'ru', 'es': 'es', 'pt': 'pt', 'ar': 'ar', 'hi': 'hi', 'th': 'th', 'vi': 'vi', 'id': 'id',
}

VOCAB_PREFIX = 'capsw'          # 热词表前缀：仅小写字母和数字，最多 10 个字符
VOCAB_WEIGHT = 4                # 官方建议权重
VOCAB_FILE = 'aliyun_vocab.json'

DEFAULT_PRICE_PER_SECOND = 0.00009
# 按模型区分的估算单价（美元 / 音频秒）；若用户显式修改了 Config.aliyun_price_per_second 则以用户配置为准
MODEL_PRICES_PER_SECOND = (
    ('qwen-audio-4-asr-streaming', 0.00005),
)


def is_qwen_audio_4(model: Optional[str]) -> bool:
    """判断是否为 2026-12-30 发布的 qwen-audio-4 系列流式模型"""
    return str(model or '').strip().lower().startswith('qwen-audio-4')


def effective_price_per_second(model: Optional[str] = None) -> float:
    """返回当前阿里云模型生效的估算单价（美元 / 音频秒），兼容用户自定义 aliyun_price_per_second"""
    configured = float(getattr(Config, 'aliyun_price_per_second', DEFAULT_PRICE_PER_SECOND) or 0.0)
    if abs(configured - DEFAULT_PRICE_PER_SECOND) > 1e-12:
        return configured
    name = str(model if model is not None else getattr(Config, 'aliyun_model', '')).strip().lower()
    for prefix, price in MODEL_PRICES_PER_SECOND:
        if name.startswith(prefix):
            return price
    return configured


# ----------------------------------------------------------------------
# 地址 / 参数 / 音频格式
# ----------------------------------------------------------------------

def _workspace_id() -> str:
    import os
    return (str(Config.aliyun_workspace_id or '') or os.environ.get('DASHSCOPE_WORKSPACE_ID', '')).strip()


def region() -> str:
    return 'cn' if str(Config.aliyun_region).lower() == 'cn' else 'sg'


def ws_url() -> str:
    ws = _workspace_id()
    if ws:
        return f'wss://{ws}.{WORKSPACE_HOSTS[region()]}.maas.aliyuncs.com/api-ws/v1/inference'
    return WS_URLS[region()]


def http_base() -> str:
    ws = _workspace_id()
    if ws:
        return f'https://{ws}.{WORKSPACE_HOSTS[region()]}.maas.aliyuncs.com/api/v1'
    return HTTP_BASES[region()]


def language_hint(codes: List[str]) -> Optional[str]:
    """识别语言提示：只有明确指定单一语言才给，其余（auto / 中英混说）交给模型自动判断"""
    if len(codes) != 1:
        return None
    return _LANGUAGE_HINTS.get(str(codes[0]).split('-')[0].lower())


def wav_to_pcm(audio: bytes) -> bytes:
    """WAV（16bit PCM）→ 裸 PCM；直接按 RIFF 块找 data，不额外复制整段"""
    if audio[:4] != b'RIFF' or audio[8:12] != b'WAVE':
        raise SttBadRequestError('不是有效的 WAV 音频')
    pos = 12
    while pos + 8 <= len(audio):
        chunk_id = audio[pos:pos + 4]
        size = int.from_bytes(audio[pos + 4:pos + 8], 'little')
        if chunk_id == b'data':
            end = len(audio) if size == 0xFFFFFFFF else min(len(audio), pos + 8 + size)
            return audio[pos + 8:end]
        pos += 8 + size + (size & 1)
    raise SttBadRequestError('WAV 里没有音频数据')


def audio_to_pcm(audio: bytes, mime: str) -> bytes:
    """后端收到的编码音频 → 16kHz/单声道/int16 裸 PCM"""
    if 'wav' in mime:
        return wav_to_pcm(audio)
    import io
    import soundfile as sf
    data, rate = sf.read(io.BytesIO(audio), dtype='int16', always_2d=False)
    if rate != SAMPLE_RATE:
        raise SttBadRequestError(f'音频采样率应为 16kHz，实际 {rate}Hz')
    if data.ndim > 1:
        data = data[:, 0]
    return data.astype('<i2').tobytes()


# ----------------------------------------------------------------------
# 错误映射
# ----------------------------------------------------------------------

def map_task_failed(code: str, message: str) -> SttError:
    """task-failed 事件 → SttError"""
    code = code or ''
    message = redact(message or '')[:300]
    detail = f'{code}: {message}'.strip(': ')
    low = f'{code} {message}'.lower()
    if 'arrearage' in low or 'good standing' in low:
        return SttAuthError(detail, user_message='阿里云账户欠费或未开通该服务，请到百炼控制台检查')
    if any(h in low for h in ('invalidapikey', 'invalid api-key', 'accessdenied', 'unauthorized', 'api key')):
        return SttAuthError(detail)
    if 'throttling' in low or 'rate limit' in low or 'too many' in low or 'quota' in low:
        return SttRateLimitError(detail, user_message='阿里云提示请求过于频繁或额度用完（限流）')
    if 'model' in low and ('not exist' in low or 'not found' in low or 'notfound' in low):
        return SttBadRequestError(detail, user_message='阿里云不认识这个模型 ID，请到「设置」里检查模型名')
    if 'timeout' in low:
        return SttTimeoutError(detail)
    if code.startswith(('InternalError', 'ServiceUnavailable', 'ServerError')) or 'internal' in low:
        return SttServerError(detail)
    if code in ('InvalidParameter', 'BadRequest') or code.startswith('InvalidParameter'):
        return SttBadRequestError(detail)
    return SttError(detail)


def map_exception(e: BaseException) -> SttError:
    """websockets / 网络异常 → SttError"""
    if isinstance(e, SttError):
        return e
    if isinstance(e, (asyncio.TimeoutError, TimeoutError)):
        return SttTimeoutError(redact(str(e)) or '连接或等待超时')
    name = type(e).__name__
    text = redact(f'{name}: {e}')
    if 'InvalidStatus' in name:
        status = getattr(getattr(e, 'response', None), 'status_code', None)
        if status:
            err = from_http_status(int(status), text[:300])
            if isinstance(err, SttAuthError):
                err.user_message = ('阿里云拒绝了 API Key（401/403）：请检查 Key 是否正确，以及「设置」里的地域是否匹配'
                                    '（新加坡和北京的 Key 不通用）')
            return err
    if 'ConnectionClosed' in name:
        return SttNetworkError(text[:300], user_message='与阿里云的连接被中断')
    if isinstance(e, (OSError, ConnectionError)) or 'WebSocket' in name or 'Handshake' in name:
        return SttNetworkError(text[:300])
    return SttError(text[:300])


# ----------------------------------------------------------------------
# 一次 run-task ... task-finished
# ----------------------------------------------------------------------

class _Task:
    """在一条已连接的 WebSocket 上跑一个识别任务"""

    def __init__(self, ws, model: str, params: dict, on_interim: Optional[Callable[[str], None]] = None):
        self.ws = ws
        self.model = model
        self.params = params
        self.on_interim = on_interim
        self.id = uuid.uuid4().hex

        self.started = asyncio.Event()
        self.finished = asyncio.Event()     # 读循环结束（成功 / 失败 / 断线）
        self.ok = False                     # 收到了 task-finished
        self.error: Optional[SttError] = None
        self._sentences: dict = {}          # sentence_id → (定稿文字, 词级信息)；同一句重复定稿时后者覆盖前者
        self.partial = ''
        self.billed_seconds = 0.0
        self.t_release = 0.0                # 松手 / 发出 finish-task 的时刻（由调用方置位）
        self.t_first = 0.0                  # 松手后第一个结果事件
        self.t_complete = 0.0
        self._reader: Optional[asyncio.Future] = None

    async def start(self) -> None:
        msg = {
            'header': {'action': 'run-task', 'task_id': self.id, 'streaming': 'duplex'},
            'payload': {'task_group': 'audio', 'task': 'asr', 'function': 'recognition', 'model': self.model,
                        'input': {}, 'parameters': self.params},
        }
        await self.ws.send(json.dumps(msg))
        self._reader = asyncio.ensure_future(self._read())

    async def wait_started(self, timeout: float) -> None:
        try:
            await asyncio.wait_for(self.started.wait(), timeout)
        except asyncio.TimeoutError:
            raise SttTimeoutError(f'{timeout:.0f}s 内没有等到 task-started')
        if self.error is not None:
            raise self.error
        if self.finished.is_set() and not self.ok:
            raise SttNetworkError('连接在任务开始前被关闭')

    async def send_audio(self, data: bytes) -> None:
        await self.ws.send(data)

    async def finish_input(self) -> None:
        self.t_release = self.t_release or time.time()
        await self.ws.send(json.dumps({
            'header': {'action': 'finish-task', 'task_id': self.id, 'streaming': 'duplex'},
            'payload': {'input': {}},
        }))

    async def wait_done(self, timeout: float) -> None:
        try:
            await asyncio.wait_for(self.finished.wait(), timeout)
        except asyncio.TimeoutError:
            raise SttTimeoutError(f'发出 finish-task 后 {timeout:.0f}s 内没有等到 task-finished')
        if self.error is not None:
            raise self.error
        if not self.ok:
            raise SttNetworkError('连接在识别完成前被关闭')

    def cancel(self) -> None:
        if self._reader is not None and not self._reader.done():
            self._reader.cancel()

    @property
    def finals(self) -> List[str]:
        return [text for text, _ in self._sentences.values()]

    @property
    def words(self) -> List[WordInfo]:
        return [w for _, words in self._sentences.values() for w in words]

    @property
    def text(self) -> str:
        return ''.join(self.finals).strip()

    # ------------------------------------------------------------------

    async def _read(self) -> None:
        try:
            while True:
                raw = await self.ws.recv()
                if isinstance(raw, (bytes, bytearray)):
                    continue
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                header = msg.get('header') or {}
                event = header.get('event')
                if event == 'task-started':
                    self.started.set()
                elif event == 'result-generated':
                    self._on_result(msg.get('payload') or {})
                elif event == 'task-finished':
                    usage = (msg.get('payload') or {}).get('usage') or {}
                    self.billed_seconds = float(usage.get('duration') or self.billed_seconds or 0)
                    self.t_complete = time.time()
                    self.ok = True
                    return
                elif event == 'task-failed':
                    self.error = map_task_failed(header.get('error_code', ''), header.get('error_message', ''))
                    return
        except asyncio.CancelledError:
            raise
        except BaseException as e:      # noqa: BLE001 — 统一映射，交给等待方抛出
            self.error = map_exception(e)
        finally:
            self.started.set()
            self.finished.set()

    def _on_result(self, payload: dict) -> None:
        output = payload.get('output') or {}
        sentence = output.get('sentence') or {}
        if payload.get('heartbeat') or output.get('heartbeat') or sentence.get('heartbeat'):
            return
        text = sentence.get('text') or ''
        now = time.time()
        if self.t_release and not self.t_first:
            self.t_first = now
        if sentence.get('sentence_end'):
            if text.strip():
                words = []
                for w in sentence.get('words') or []:
                    # 阿里云把标点单独放在 punctuation 字段里，拼回词尾
                    wt = f"{w.get('text') or ''}{w.get('punctuation') or ''}"
                    if wt:
                        words.append(WordInfo(text=wt, start=float(w.get('begin_time') or 0) / 1000.0,
                                              end=float(w.get('end_time') or 0) / 1000.0))
                sid = sentence.get('sentence_id')
                self._sentences[sid if sid is not None else -(len(self._sentences) + 1)] = (text, words)
            self.partial = ''
            usage = payload.get('usage') or {}
            if usage.get('duration'):
                self.billed_seconds = float(usage['duration'])
            shown = ''.join(self.finals)
        else:
            self.partial = text
            shown = ''.join(self.finals) + text
        if self.on_interim is not None and shown.strip():
            try:
                self.on_interim(shown)
            except Exception:       # noqa: BLE001 — 字幕回调出错不能影响识别
                pass


# ----------------------------------------------------------------------
# 一次按住说话
# ----------------------------------------------------------------------

class AliyunLiveSession:
    """按住说话的流式会话：按下就建连（或复用空闲连接），音频先排队，连上后补发"""

    def __init__(self, backend: 'AliyunBackend', opts: SttOptions):
        self._backend = backend
        self._opts = opts
        self.on_interim: Optional[Callable[[str], None]] = None

        self._queue: asyncio.Queue = asyncio.Queue()
        self._task: Optional[_Task] = None
        self._error: Optional[BaseException] = None
        self._sent_bytes = 0
        self._queued_bytes = 0
        self._t_start = time.time()
        self._t_connected = 0.0
        self._t_release = 0.0
        self._closed = False
        self._ready = asyncio.Event()
        self._vocab_id = backend.vocabulary_id_for(opts.vocabulary)

        self._run_future = asyncio.ensure_future(self._run())

    # -- 外部接口 --------------------------------------------------------

    def push(self, pcm16: bytes) -> None:
        if self._closed:
            return
        self._queued_bytes += len(pcm16)
        self._queue.put_nowait(pcm16)

    async def finish(self) -> SttResult:
        if self._closed:
            raise SttError('流式会话已关闭')
        self._t_release = time.time()
        self._queue.put_nowait(None)
        # 积压的音频还要时间处理（连接慢时，按下后说了很久才连上），按 ~5 倍速估算
        budget = CONNECT_TIMEOUT + START_TIMEOUT + FINAL_TIMEOUT + self._queued_bytes / BYTES_PER_SECOND / 5.0
        try:
            await asyncio.wait_for(self._ready.wait(), timeout=budget)
        except asyncio.TimeoutError:
            self.abort()
            raise SttTimeoutError('等待阿里云返回识别结果超时')
        except asyncio.CancelledError:
            self.abort()
            raise
        self._closed = True

        if self._error is not None:
            raise map_exception(self._error)

        task = self._task
        assert task is not None
        return SttResult(
            text=task.text, words=list(task.words),
            time_submit=self._t_release,
            time_first_byte=task.t_first or task.t_complete or time.time(),
            time_complete=task.t_complete or time.time(),
            backend=f'{self._backend.name}-live')

    def abort(self) -> None:
        self._closed = True
        if not self._run_future.done():
            self._run_future.cancel()

    # -- 会话主循环 ------------------------------------------------------

    async def _run(self) -> None:
        backend = self._backend
        ws = None
        task: Optional[_Task] = None
        clean = False
        cancelled = False
        try:
            for attempt in (0, 1):
                ws, pooled = await backend.acquire(allow_pooled=(attempt == 0))
                self._t_connected = time.time()
                task = _Task(ws, backend.model, backend.task_params(self._opts, self._vocab_id, live=True), self._interim)
                self._task = task
                try:
                    await task.start()
                    await task.wait_started(POOLED_START_TIMEOUT if pooled else START_TIMEOUT)
                    break
                except Exception as e:      # 不含 CancelledError：按键被取消时要照常取消，不能当成连接失效去重试
                    backend.discard(ws, task)
                    ws = None
                    if pooled and attempt == 0:
                        logger.debug(f"复用的空闲连接已失效（{type(e).__name__}），换新连接重试")
                        continue
                    raise
            logger.debug(f"阿里云会话已就绪，按下后 {time.time() - self._t_start:.2f}s")

            await self._send_loop(task)
            await task.finish_input()
            budget = FINAL_TIMEOUT + (self._queued_bytes / BYTES_PER_SECOND) / 5.0
            await task.wait_done(budget)
            clean = True
            logger.debug(
                f"阿里云会话完成：就绪 {self._t_connected - self._t_start:.2f}s，松手→首个结果 "
                f"{(task.t_first or task.t_complete) - self._t_release:.2f}s，松手→定稿 "
                f"{task.t_complete - self._t_release:.2f}s，计费 {task.billed_seconds:.0f}s")
        except asyncio.CancelledError:
            cancelled = True            # 短按取消 / 整段识别先到而放弃流式：不是失败，也不记账
            raise
        except BaseException as e:      # noqa: BLE001 — 统一记录，交给 finish() 映射
            self._error = e
            logger.debug(f"阿里云会话出错: {redact(type(e).__name__ + ': ' + str(e))}")
        finally:
            if task is not None:
                task.cancel()
            if ws is not None:
                if clean:
                    backend.release(ws)
                else:
                    backend.discard(ws, task)
            if not cancelled:
                self._record_usage(task, clean)
            self._ready.set()

    async def _send_loop(self, task: _Task) -> None:
        """把队列里的 PCM 按 ~100ms 一块发出去，遇到 None（松手）结束"""
        buf = bytearray()
        while True:
            chunk = await self._queue.get()
            if chunk is None:
                break
            buf += chunk
            while len(buf) >= LIVE_FRAME:
                await task.send_audio(bytes(buf[:LIVE_FRAME]))
                self._sent_bytes += LIVE_FRAME
                del buf[:LIVE_FRAME]
        if buf:
            await task.send_audio(bytes(buf))
            self._sent_bytes += len(buf)

    def _interim(self, text: str) -> None:
        if self.on_interim is not None:
            self.on_interim(text)

    def _record_usage(self, task: Optional[_Task], clean: bool) -> None:
        """会话结束（成功 / 失败 / 被放弃）时记一次用量；没连上就没发出音频，不记"""
        if not self._t_connected:
            return
        ok = clean and self._error is None
        seconds = task.billed_seconds if (task is not None and task.billed_seconds) else self._sent_bytes / BYTES_PER_SECOND
        tracker.record(KIND_LIVE, audio_seconds=seconds, ok=ok,
                       error='' if ok else redact(str(self._error or ''))[:200])


# ----------------------------------------------------------------------
# 热词表（speech-biasing）
# ----------------------------------------------------------------------

def _has_kana(text: str) -> bool:
    return any('぀' <= ch <= 'ヿ' for ch in text)


def build_vocabulary(terms: List[str]) -> List[dict]:
    """热词列表 → 阿里云热词表条目；不合规的（太长的）跳过。英文最多 7 个词，含中文最多 15 字"""
    words, seen = [], set()
    for raw in terms:
        text = ' '.join(str(raw).split())
        if not text or text.lower() in seen:
            continue
        if text.isascii():
            if len(text.split()) > 7:
                continue
            lang = 'en'
        else:
            if len(text) > 15:
                continue
            lang = 'ja' if _has_kana(text) else 'zh'
        seen.add(text.lower())
        words.append({'text': text, 'weight': VOCAB_WEIGHT, 'lang': lang})
    return words


class VocabularyStore:
    """
    把 hot.txt 的热词同步成云端热词表，并把 vocabulary_id 缓存在本地

    每个账号最多 10 张热词表，所以内容变了就 update 同一张，而不是每次新建。
    缓存键含「地域|模型」：热词表绑定了目标模型，换模型要另建。
    """

    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path else Path(BASE_DIR) / VOCAB_FILE
        self._failed_hash = ''      # 上次同步失败的热词内容，同样的内容不再反复重试

    # -- 本地缓存 --------------------------------------------------------

    @staticmethod
    def _cache_key() -> str:
        return f'{http_base()}|{Config.aliyun_model}'

    def _read(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}

    def _write(self, data: dict) -> None:
        try:
            self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        except OSError as e:
            logger.debug(f"保存热词表缓存失败（不影响使用）: {e}")

    @staticmethod
    def digest(words: List[dict]) -> str:
        return hashlib.sha256(json.dumps(words, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]

    def cached_id(self, words: List[dict]) -> Optional[str]:
        """本地缓存里与当前热词一致的热词表 ID；没有或内容已变返回 None"""
        entry = self._read().get(self._cache_key())
        if entry and entry.get('hash') == self.digest(words):
            return entry.get('vocabulary_id')
        return None

    def stale_id(self) -> Optional[str]:
        """热词内容变了但还没同步完时，先用旧表顶着"""
        entry = self._read().get(self._cache_key())
        return entry.get('vocabulary_id') if entry else None

    # -- 云端 ------------------------------------------------------------

    async def _call(self, client, payload: dict) -> dict:
        resp = await client.post(f'{http_base()}/services/audio/asr/customization',
                                 json={'model': 'speech-biasing', 'input': payload},
                                 headers={'Authorization': f'Bearer {get_api_key()}'}, timeout=30)
        if resp.status_code != 200:
            raise from_http_status(resp.status_code, redact(resp.text[:300]))
        return resp.json()

    async def sync(self, client, words: List[dict]) -> Optional[str]:
        """创建或更新云端热词表，返回 vocabulary_id；失败返回 None（记日志，不影响识别）"""
        if not words:
            return None
        digest = self.digest(words)
        cache = self._read()
        key = self._cache_key()
        entry = cache.get(key) or {}
        vid = entry.get('vocabulary_id')
        if vid and entry.get('hash') == digest:
            return vid
        if digest == self._failed_hash:
            return vid
        try:
            if vid:
                try:
                    await self._call(client, {'action': 'update_vocabulary', 'vocabulary_id': vid,
                                              'vocabulary': words})
                    logger.info(f"已更新阿里云热词表 {vid}（{len(words)} 个词）")
                except SttError as e:
                    logger.warning(f"更新旧热词表失败，改为新建: {e.detail or e.user_message}")
                    vid = None
            if not vid:
                out = await self._call(client, {'action': 'create_vocabulary', 'target_model': Config.aliyun_model,
                                                'prefix': VOCAB_PREFIX, 'vocabulary': words})
                vid = out['output']['vocabulary_id']
                logger.info(f"已创建阿里云热词表 {vid}（{len(words)} 个词）")
        except Exception as e:      # noqa: BLE001 — 热词是锦上添花，同步失败不能影响听写
            self._failed_hash = digest
            logger.warning(f"同步阿里云热词表失败（本次不用热词，修改热词后会重试）: {redact(str(e))[:200]}")
            return entry.get('vocabulary_id')
        cache[key] = {'vocabulary_id': vid, 'hash': digest}
        self._write(cache)
        # 刚建好的热词表要几秒才就绪：这里不等，识别时带上去不认的话由服务端忽略 / 报错，下一句就好了
        return vid


# ----------------------------------------------------------------------
# 后端
# ----------------------------------------------------------------------

class AliyunBackend:
    """阿里云百炼：同时提供流式（open_live）和整段（transcribe）识别"""

    name = 'aliyun'

    def __init__(self, model: Optional[str] = None):
        self.model = model or Config.aliyun_model
        self._idle: Optional[Tuple[object, float]] = None       # (空闲连接, 放回时间)
        self._http = None
        self._http_loop: Optional[asyncio.AbstractEventLoop] = None
        self._vocab = VocabularyStore()
        self._vocab_terms: List[str] = []
        self._vocab_future: Optional[asyncio.Future] = None
        self._vocab_lock: Optional[asyncio.Lock] = None
        self._closed = False

    # -- 连接池 ----------------------------------------------------------

    @staticmethod
    def _is_open(ws) -> bool:
        try:
            from websockets.protocol import State
            return ws.state is State.OPEN
        except Exception:       # noqa: BLE001
            return False

    async def _connect(self):
        from websockets.asyncio.client import connect
        try:
            return await connect(
                ws_url(), additional_headers={'Authorization': f'Bearer {get_api_key()}'},
                max_size=None, open_timeout=CONNECT_TIMEOUT, ping_interval=20, ping_timeout=20,
                user_agent_header=None)
        except BaseException as e:      # noqa: BLE001
            if isinstance(e, asyncio.CancelledError):
                raise
            raise map_exception(e)

    async def acquire(self, allow_pooled: bool = True) -> Tuple[object, bool]:
        """取一条连接：优先复用空闲的；返回 (ws, 是否复用)"""
        idle, self._idle = self._idle, None
        if idle is not None:
            ws, since = idle
            if allow_pooled and self._is_open(ws) and time.time() - since < POOL_MAX_IDLE:
                return ws, True
            asyncio.ensure_future(self._close(ws))
        return await self._connect(), False

    def release(self, ws) -> None:
        """任务正常结束：连接留着给下一次用；已经有一条空闲的就关掉多余的"""
        if self._closed or not self._is_open(ws):
            asyncio.ensure_future(self._close(ws))
            return
        if self._idle is not None:
            old, _ = self._idle
            asyncio.ensure_future(self._close(old))
        self._idle = (ws, time.time())

    def discard(self, ws, task: Optional[_Task] = None) -> None:
        """出错 / 被放弃：连接状态不确定，不再复用"""
        if task is not None:
            task.cancel()
        if ws is not None:
            asyncio.ensure_future(self._close(ws))

    @staticmethod
    async def _close(ws) -> None:
        try:
            await asyncio.wait_for(ws.close(), 3)
        except BaseException as e:      # noqa: BLE001
            if isinstance(e, asyncio.CancelledError):
                raise

    # -- 参数 ------------------------------------------------------------

    def task_params(self, opts: SttOptions, vocabulary_id: Optional[str], *, live: bool = False) -> dict:
        params = {'format': 'pcm', 'sample_rate': SAMPLE_RATE}
        if live and is_qwen_audio_4(self.model):
            params['intermediate_result_enabled'] = True
        if vocabulary_id:
            params['vocabulary_id'] = vocabulary_id
        hint = language_hint(opts.language_codes)
        if hint:
            params['language_hints'] = [hint]
        silence = int(Config.aliyun_max_sentence_silence or 0)
        if 200 <= silence <= 6000:
            params['max_sentence_silence'] = silence
        return params

    # -- 热词 ------------------------------------------------------------

    def vocabulary_id_for(self, terms: List[str]) -> Optional[str]:
        """
        取与当前热词一致的云端热词表 ID（不阻塞）

        热词变了就在后台同步，同步完之前先用旧表；没有热词返回 None。
        """
        words = build_vocabulary(terms)
        if not words:
            return None
        vid = self._vocab.cached_id(words)
        if vid:
            return vid
        self._schedule_vocab_sync(terms)
        return self._vocab.stale_id()

    def _schedule_vocab_sync(self, terms: List[str]) -> None:
        if self._closed or (self._vocab_future is not None and not self._vocab_future.done()):
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        self._vocab_future = asyncio.ensure_future(self.sync_vocabulary(terms))

    async def sync_vocabulary(self, terms: List[str]) -> Optional[str]:
        """把热词同步到云端（预热时和热词文件变化后调用）"""
        words = build_vocabulary(terms)
        if not words:
            return None
        if self._vocab_lock is None:
            self._vocab_lock = asyncio.Lock()
        async with self._vocab_lock:        # 预热和按键可能同时触发同步：串行，第二个发现已同步就直接返回
            return await self._vocab.sync(self._get_http(), words)

    def _get_http(self):
        import httpx
        loop = asyncio.get_running_loop()
        if self._http is None or self._http.is_closed or self._http_loop is not loop:
            self._http = httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10.0))
            self._http_loop = loop
        return self._http

    # -- 接口 ------------------------------------------------------------

    def open_live(self, opts: SttOptions) -> AliyunLiveSession:
        opts.validate(live=True)
        get_api_key()
        return AliyunLiveSession(self, opts)

    async def warmup(self) -> None:
        """保证有一条可用的空闲连接（同时验证 Key：握手阶段就会被拒绝）"""
        get_api_key()
        idle = self._idle
        if idle is not None and self._is_open(idle[0]) and time.time() - idle[1] < POOL_MAX_IDLE:
            return
        ws = await self._connect()      # 新连接握手成功就说明 Key 有效
        if self._closed:
            await self._close(ws)
            return
        self.release(ws)                # 顺带关掉旧的那条

    async def transcribe(self, audio: bytes, mime: str, opts: SttOptions, *,
                         max_rate_limit_wait: float = 5.0, timeout: Optional[float] = None,
                         audio_seconds: float = 0.0) -> SttResult:
        """整段音频识别：把整段 PCM 快速灌进一个 task（回退整段识别、文件转录都走这里）"""
        opts.validate(live=False)
        pcm = audio_to_pcm(audio, mime)
        seconds = len(pcm) / BYTES_PER_SECOND
        if not pcm:
            return SttResult(text='', backend=f'{self.name}-sync')

        attempts = 1 + max(0, int(Config.stt_retries))
        rate_wait_left = max(0.0, float(max_rate_limit_wait))
        last: Optional[SttError] = None
        for attempt in range(attempts):
            try:
                result = await self._transcribe_once(pcm, opts, timeout)
                tracker.record(KIND_SYNC, audio_seconds=seconds, ok=True)
                return result
            except SttError as e:
                last = e
                limited = isinstance(e, SttRateLimitError)
                tracker.record(KIND_SYNC, audio_seconds=seconds, ok=False, rate_limited=limited,
                               retry_after=5.0 if limited else 0.0, error=e.detail or e.user_message)
                if not e.retryable or attempt == attempts - 1:
                    raise
                if limited:
                    delay = min(5.0 * (attempt + 1), rate_wait_left)
                    if delay <= 0:
                        raise
                    rate_wait_left -= delay
                else:
                    delay = 0.5 * (2 ** attempt)
                logger.warning(f"阿里云识别失败（{e.user_message}），{delay:.1f}s 后重试 "
                               f"({attempt + 1}/{attempts - 1}): {e.detail}")
                await asyncio.sleep(delay)
        raise last or SttError('识别失败')

    async def _transcribe_once(self, pcm: bytes, opts: SttOptions, timeout: Optional[float]) -> SttResult:
        seconds = len(pcm) / BYTES_PER_SECOND
        # 灌音频本身很快，主要时间在服务端处理（实测约 11 倍速）
        budget = float(timeout or max(Config.stt_timeout, 20.0 + seconds / 4.0))
        vocab_id = self.vocabulary_id_for(opts.vocabulary)
        t_submit = time.time()
        ws, pooled = await self.acquire(allow_pooled=True)
        task = _Task(ws, self.model, self.task_params(opts, vocab_id))
        clean = False
        try:
            try:
                await task.start()
                await task.wait_started(POOLED_START_TIMEOUT if pooled else START_TIMEOUT)
            except BaseException as e:      # noqa: BLE001
                if not pooled or isinstance(e, asyncio.CancelledError):
                    raise
                # 复用的连接已失效：换一条新的再来一次
                self.discard(ws, task)
                ws, _ = await self.acquire(allow_pooled=False)
                task = _Task(ws, self.model, self.task_params(opts, vocab_id))
                await task.start()
                await task.wait_started(START_TIMEOUT)

            async def pump():
                for i in range(0, len(pcm), BURST_FRAME):
                    await task.send_audio(pcm[i:i + BURST_FRAME])
                await task.finish_input()
            await asyncio.wait_for(pump(), budget)
            await task.wait_done(budget)
            clean = True
        except BaseException as e:      # noqa: BLE001
            if isinstance(e, asyncio.CancelledError):
                raise
            raise map_exception(e)
        finally:
            task.cancel()
            if clean:
                self.release(ws)
            else:
                self.discard(ws, task)
        return SttResult(text=task.text, words=list(task.words), time_submit=t_submit,
                         time_first_byte=task.t_first or task.t_complete, time_complete=task.t_complete or time.time(),
                         backend=f'{self.name}-sync')

    async def aclose(self) -> None:
        self._closed = True
        idle, self._idle = self._idle, None
        if idle is not None:
            await self._close(idle[0])
        if self._http is not None:
            try:
                await self._http.aclose()
            except Exception:       # noqa: BLE001
                pass
            self._http = None
