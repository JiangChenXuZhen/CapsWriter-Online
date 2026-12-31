# coding: utf-8
"""
Gemini 3.5 Transcribe 同步端点（Interactions API，REST）

POST https://generativelanguage.googleapis.com/v1beta/interactions

阶段 0 实测结论：
  - 内联 base64 可用：input=[{"type": "audio", "data": <b64>, "mime_type": "audio/flac"}]，不必先走 Files API
  - 音频较大（文件转录的分块）时改走 Files API，避免请求体过大
  - Tier 1 额度：10 次/分钟，429 的报错信息里带「Please retry in 39s」
"""

from __future__ import annotations

import asyncio
import base64
import re
import time
from typing import Optional

import httpx

from config_client import ClientConfig as Config

from . import logger
from .base import LiveSession, SttResult
from .env import get_api_key, redact
from .errors import (
    SttAuthError, SttError, SttNetworkError, SttRateLimitError, SttTimeoutError, from_http_status,
)
from .options import SttOptions
from .parse import parse_interaction
from ..usage import KIND_SYNC, tracker

API_BASE = 'https://generativelanguage.googleapis.com/v1beta'
UPLOAD_URL = 'https://generativelanguage.googleapis.com/upload/v1beta/files'

# 超过这个大小的音频走 Files API（base64 会膨胀 1/3，整个请求上限约 20MB）
INLINE_LIMIT_BYTES = 8 * 1024 * 1024

_RETRY_IN_RE = re.compile(r'retry in\s+(\d+(?:\.\d+)?)\s*s', re.I)


def _http2_available() -> bool:
    try:
        import h2  # noqa: F401
        return True
    except ImportError:
        return False


def _error_detail(resp: httpx.Response) -> str:
    """取出云端报错信息（不含 Key）"""
    try:
        data = resp.json()
        if isinstance(data, list) and data:      # 部分 Google 接口把错误包在数组里
            data = data[0]
        err = data.get('error', data)
        msg = err.get('message') if isinstance(err, dict) else str(err)
        return redact(str(msg or resp.text)[:300])
    except Exception:
        return redact(resp.text[:300])


class GeminiSyncBackend:
    """整段音频一次性识别"""

    name = 'gemini-sync'

    def __init__(self, model: Optional[str] = None):
        self.model = model or Config.gemini_model_sync
        self._client: Optional[httpx.AsyncClient] = None
        self._client_loop: Optional[asyncio.AbstractEventLoop] = None

    # ------------------------------------------------------------------
    # 连接
    # ------------------------------------------------------------------

    def _get_client(self) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        if self._client is None or self._client.is_closed or self._client_loop is not loop:
            self._client = httpx.AsyncClient(
                http2=_http2_available(),
                timeout=httpx.Timeout(Config.stt_timeout, connect=10.0),
                limits=httpx.Limits(max_keepalive_connections=4, keepalive_expiry=300),
            )
            self._client_loop = loop
        return self._client

    def _headers(self) -> dict:
        return {'x-goog-api-key': get_api_key(), 'Content-Type': 'application/json'}

    async def warmup(self) -> None:
        """预热 TLS 连接，同时验证 Key 与模型可用"""
        client = self._get_client()
        for attempt in (0, 1):
            try:
                resp = await client.get(f'{API_BASE}/models/{self.model}', headers=self._headers())
                break
            except httpx.TimeoutException as e:
                raise SttTimeoutError(redact(str(e)))
            except (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError) as e:
                # 保活连接被服务端关掉后再被复用（h2 的 RECV_PING in state CLOSED 等）：连接池丢掉坏连接重试一次就好，
                # 不要让界面每隔几分钟闪一次「云端未连接」
                if attempt == 0:
                    logger.debug(f"预热复用的连接已失效，重试一次: {redact(str(e))[:120]}")
                    continue
                raise SttNetworkError(redact(str(e)))
            except httpx.HTTPError as e:
                raise SttNetworkError(redact(str(e)))
        if resp.status_code != 200:
            raise from_http_status(resp.status_code, _error_detail(resp))

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    def open_live(self, opts: SttOptions) -> Optional[LiveSession]:
        return None

    # ------------------------------------------------------------------
    # 识别
    # ------------------------------------------------------------------

    async def transcribe(self, audio: bytes, mime: str, opts: SttOptions,
                         *, max_rate_limit_wait: float = 5.0, timeout: Optional[float] = None,
                         audio_seconds: float = 0.0) -> SttResult:
        """
        整段识别，可重试错误按 stt_retries 指数退避

        Args:
            max_rate_limit_wait: 429 时最多愿意等多少秒（麦克风听写别让用户干等 39 秒）
            timeout: 单次请求读超时（秒），None 用 stt_timeout；文件转录的大块需要更久
            audio_seconds: 这段音频的时长，仅用于用量统计
        """
        opts.validate(live=False)
        get_api_key()   # 缺 Key 立刻报错，不浪费一次网络往返

        attempts = 1 + max(0, int(Config.stt_retries))
        last: Optional[SttError] = None
        for attempt in range(attempts):
            try:
                result = await self._transcribe_once(audio, mime, opts, timeout)
                tracker.record(KIND_SYNC, audio_seconds=audio_seconds, input_tokens=result.input_tokens,
                               output_tokens=result.output_tokens)
                return result
            except SttError as e:
                last = e
                self._record_failure(e, audio_seconds)
                if not e.retryable or attempt == attempts - 1:
                    raise
                delay = 0.5 * (2 ** attempt)
                if isinstance(e, SttRateLimitError):
                    m = _RETRY_IN_RE.search(e.detail)
                    wait = float(m.group(1)) + 1 if m else 10.0
                    if wait > max_rate_limit_wait:
                        raise
                    delay = wait
                logger.warning(f"云端识别失败（{e.user_message}），{delay:.1f}s 后重试 "
                               f"({attempt + 1}/{attempts - 1}): {e.detail}")
                await asyncio.sleep(delay)
        raise last or SttError('识别失败')

    @staticmethod
    def _record_failure(e: SttError, audio_seconds: float) -> None:
        """失败的尝试也记账：429 记下云端要求的退避时间，界面据此显示「限流中」"""
        if isinstance(e, SttRateLimitError):
            m = _RETRY_IN_RE.search(e.detail)
            tracker.record(KIND_SYNC, audio_seconds=audio_seconds, ok=False, rate_limited=True,
                           retry_after=float(m.group(1)) if m else 10.0, error=e.detail)
        else:
            tracker.record(KIND_SYNC, audio_seconds=audio_seconds, ok=False, error=e.detail)

    async def _transcribe_once(self, audio: bytes, mime: str, opts: SttOptions,
                               timeout: Optional[float] = None) -> SttResult:
        client = self._get_client()
        file_name: Optional[str] = None
        try:
            if len(audio) > INLINE_LIMIT_BYTES:
                uri, file_name = await self._upload(client, audio, mime)
                item = {'type': 'audio', 'uri': uri, 'mime_type': mime}
            else:
                item = {'type': 'audio', 'data': base64.b64encode(audio).decode(), 'mime_type': mime}

            body = {'model': self.model, 'input': [item]}
            cfg = opts.transcription_config()
            if cfg:
                body['generation_config'] = {'transcription_config': cfg}

            t_submit = time.time()
            try:
                req_timeout = httpx.Timeout(timeout or Config.stt_timeout, connect=10.0)
                async with client.stream('POST', f'{API_BASE}/interactions', json=body,
                                         headers=self._headers(), timeout=req_timeout) as resp:
                    t_first = time.time()
                    raw = await resp.aread()
            except httpx.TimeoutException as e:
                raise SttTimeoutError(redact(str(e) or '请求超时'))
            except httpx.HTTPError as e:
                raise SttNetworkError(redact(f'{type(e).__name__}: {e}'))

            if resp.status_code != 200:
                detail = redact(raw.decode('utf-8', 'replace')[:300])
                try:
                    import json
                    data = json.loads(raw)
                    if isinstance(data, list) and data:
                        data = data[0]
                    err = data.get('error', {})
                    detail = redact(str(err.get('message', detail)))
                except Exception:
                    pass
                raise from_http_status(resp.status_code, detail)

            try:
                import json
                payload = json.loads(raw)
                parsed = parse_interaction(payload)
            except Exception as e:
                raise SttError(f'无法解析云端响应: {e}')

            usage = payload.get('usage') if isinstance(payload, dict) else None
            usage = usage if isinstance(usage, dict) else {}
            return SttResult(text=parsed.text, words=parsed.words, time_submit=t_submit,
                             time_first_byte=t_first, time_complete=time.time(), backend=self.name,
                             input_tokens=int(usage.get('total_input_tokens') or 0),
                             output_tokens=int(usage.get('total_output_tokens') or 0))
        finally:
            if file_name:
                asyncio.ensure_future(self._delete_file(file_name))

    # ------------------------------------------------------------------
    # Files API（大文件）
    # ------------------------------------------------------------------

    async def _upload(self, client: httpx.AsyncClient, audio: bytes, mime: str) -> tuple[str, str]:
        """上传到 Files API，返回 (uri, name)"""
        try:
            resp = await client.post(
                UPLOAD_URL,
                headers={'x-goog-api-key': get_api_key(), 'X-Goog-Upload-Protocol': 'raw', 'Content-Type': mime},
                content=audio,
                timeout=httpx.Timeout(max(Config.stt_timeout, 120), connect=10.0),
            )
        except httpx.TimeoutException as e:
            raise SttTimeoutError(redact(str(e) or '上传超时'))
        except httpx.HTTPError as e:
            raise SttNetworkError(redact(f'{type(e).__name__}: {e}'))
        if resp.status_code != 200:
            raise from_http_status(resp.status_code, _error_detail(resp))
        data = resp.json()
        info = data.get('file', data)
        uri, name = info.get('uri'), info.get('name')
        try:
            if not uri:
                raise SttError('文件上传成功但没有返回 uri')

            # 音频一般立刻 ACTIVE；若处于 PROCESSING 则轮询，任何网络错误/超时/取消均清理云端文件
            state = info.get('state')
            deadline = time.time() + 60
            while state not in (None, 'ACTIVE'):
                if state == 'FAILED':
                    raise SttError('云端处理上传的音频失败')
                if time.time() >= deadline:
                    raise SttTimeoutError('等待云端处理上传音频超时')
                await asyncio.sleep(1)
                try:
                    r = await client.get(f'{API_BASE}/{name}', headers=self._headers())
                except httpx.TimeoutException as e:
                    raise SttTimeoutError(redact(str(e) or '轮询上传状态超时'))
                except httpx.HTTPError as e:
                    raise SttNetworkError(redact(f'{type(e).__name__}: {e}'))
                if r.status_code != 200:
                    raise from_http_status(r.status_code, _error_detail(r))
                state = r.json().get('state')
            return uri, name
        except BaseException:
            if name:
                try:
                    await asyncio.shield(self._delete_file(name))
                except BaseException:
                    pass
            raise

    async def _delete_file(self, name: str) -> None:
        """识别完立即删除云端副本（Files API 默认保留 48 小时）"""
        try:
            await self._get_client().delete(f'{API_BASE}/{name}', headers=self._headers())
        except Exception as e:
            logger.debug(f"删除云端临时文件失败（不影响结果）: {redact(str(e))}")
