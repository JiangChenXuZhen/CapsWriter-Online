# coding: utf-8
"""同步后端：请求形状、错误映射、重试、Files API 回退（用 httpx.MockTransport，不联网）"""

import base64
import json

import httpx
import pytest

from core.client.stt import gemini_sync
from core.client.stt.errors import (
    SttAuthError, SttBadRequestError, SttNetworkError, SttRateLimitError, SttServerError, SttTimeoutError,
)
from core.client.stt.gemini_sync import GeminiSyncBackend
from core.client.stt.options import SttOptions

OK_BODY = {'status': 'completed', 'steps': [{'type': 'model_output', 'content': [
    {'type': 'text', 'text': '你好 world', 'annotations': [
        {'type': 'word_info', 'text': '你', 'start_offset': '0.1s', 'end_offset': '0.2s'},
        {'type': 'word_info', 'text': '好', 'start_offset': '0.2s', 'end_offset': '0.4s'},
    ]}]}]}


def make_backend(handler):
    import asyncio
    b = GeminiSyncBackend()
    b._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    b._client_loop = asyncio.get_running_loop()
    return b


@pytest.fixture(autouse=True)
def fast_retries(monkeypatch):
    monkeypatch.setattr(gemini_sync.Config, 'stt_retries', 2)

    async def no_sleep(_):
        return None
    monkeypatch.setattr(gemini_sync.asyncio, 'sleep', no_sleep)


async def test_request_shape_and_result():
    seen = {}

    def handler(req: httpx.Request):
        seen['url'] = str(req.url)
        seen['key'] = req.headers['x-goog-api-key']
        seen['body'] = json.loads(req.content)
        return httpx.Response(200, json=OK_BODY)

    b = make_backend(handler)
    opts = SttOptions(mode='smart', language_codes=['cmn-Hans-CN'], vocabulary=['Kubernetes'])
    res = await b.transcribe(b'fLaC-fake-bytes', 'audio/flac', opts)

    assert seen['url'].endswith('/v1beta/interactions')
    assert seen['key'] == 'test-key-not-real'
    body = seen['body']
    assert body['model'] == 'gemini-3.5-transcribe'
    item = body['input'][0]
    assert item['type'] == 'audio' and item['mime_type'] == 'audio/flac'
    assert base64.b64decode(item['data']) == b'fLaC-fake-bytes'
    assert body['generation_config']['transcription_config'] == {
        'language_codes': ['cmn-Hans-CN'], 'custom_vocabulary': ['Kubernetes'], 'mode': 'smart'}
    assert res.text == '你好 world'
    assert [w.text for w in res.words] == ['你', '好']
    assert res.time_submit <= res.time_first_byte <= res.time_complete
    assert res.backend == 'gemini-sync'


async def test_conflicting_options_rejected_before_network():
    called = []
    b = make_backend(lambda r: called.append(r) or httpx.Response(200, json=OK_BODY))
    with pytest.raises(Exception, match='互斥'):
        await b.transcribe(b'x', 'audio/wav', SttOptions(mode='smart', word_timestamps=True))
    assert not called


async def test_auth_error_no_retry_and_key_not_leaked():
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(403, json={'error': {'message': 'API key test-key-not-real is invalid'}})

    b = make_backend(handler)
    with pytest.raises(SttAuthError) as ei:
        await b.transcribe(b'x', 'audio/wav', SttOptions())
    assert len(calls) == 1
    assert 'test-key-not-real' not in ei.value.detail


async def test_bad_request_no_retry():
    calls = []
    b = make_backend(lambda r: calls.append(1) or httpx.Response(
        400, json={'error': {'message': 'custom_vocabulary is incompatible with word timestamps.'}}))
    with pytest.raises(SttBadRequestError, match='incompatible'):
        await b.transcribe(b'x', 'audio/wav', SttOptions())
    assert len(calls) == 1


async def test_5xx_retries_then_succeeds():
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(503, json={'error': {'message': 'overloaded'}}) if len(calls) < 3 \
            else httpx.Response(200, json=OK_BODY)

    b = make_backend(handler)
    res = await b.transcribe(b'x', 'audio/wav', SttOptions())
    assert len(calls) == 3 and res.text == '你好 world'


async def test_5xx_exhausts_retries():
    calls = []
    b = make_backend(lambda r: calls.append(1) or httpx.Response(500, json={'error': {'message': 'boom'}}))
    with pytest.raises(SttServerError):
        await b.transcribe(b'x', 'audio/wav', SttOptions())
    assert len(calls) == 3      # 1 次 + stt_retries(2)


async def test_429_short_wait_is_retried():
    calls = []

    def handler(req):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, json={'error': {
                'message': 'Rate limit exceeded (limit: 10 requests per minute on Tier 1). Please retry in 2s'}})
        return httpx.Response(200, json=OK_BODY)

    b = make_backend(handler)
    assert (await b.transcribe(b'x', 'audio/wav', SttOptions())).text == '你好 world'
    assert len(calls) == 2


async def test_429_long_wait_fails_fast_for_dictation():
    calls = []
    b = make_backend(lambda r: calls.append(1) or httpx.Response(429, json={'error': {
        'message': 'Rate limit exceeded. Please retry in 39s or upgrade your tier'}}))
    with pytest.raises(SttRateLimitError):
        await b.transcribe(b'x', 'audio/wav', SttOptions())        # 默认最多等 5s
    assert len(calls) == 1


async def test_429_long_wait_allowed_for_files():
    calls = []

    def handler(req):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, json={'error': {'message': 'Please retry in 39s'}})
        return httpx.Response(200, json=OK_BODY)

    b = make_backend(handler)
    res = await b.transcribe(b'x', 'audio/wav', SttOptions(), max_rate_limit_wait=120)
    assert res.text and len(calls) == 2


async def test_timeout_and_network_errors_are_mapped():
    def timeout_handler(req):
        raise httpx.ReadTimeout('slow', request=req)

    def net_handler(req):
        raise httpx.ConnectError('no route', request=req)

    with pytest.raises(SttTimeoutError):
        await make_backend(timeout_handler).transcribe(b'x', 'audio/wav', SttOptions())
    with pytest.raises(SttNetworkError):
        await make_backend(net_handler).transcribe(b'x', 'audio/wav', SttOptions())


async def test_bad_json_response():
    b = make_backend(lambda r: httpx.Response(200, content=b'<html>nope</html>'))
    with pytest.raises(Exception, match='解析'):
        await b.transcribe(b'x', 'audio/wav', SttOptions())


async def test_large_audio_uses_files_api_and_cleans_up(monkeypatch):
    monkeypatch.setattr(gemini_sync, 'INLINE_LIMIT_BYTES', 100)
    log = []

    def handler(req: httpx.Request):
        log.append((req.method, req.url.path))
        if req.url.path == '/upload/v1beta/files':
            return httpx.Response(200, json={'file': {
                'name': 'files/abc', 'uri': 'https://example/files/abc', 'state': 'ACTIVE'}})
        if req.url.path.endswith('/interactions'):
            item = json.loads(req.content)['input'][0]
            assert item['uri'] == 'https://example/files/abc' and 'data' not in item
            return httpx.Response(200, json=OK_BODY)
        if req.method == 'DELETE':
            return httpx.Response(200, json={})
        return httpx.Response(404)

    b = make_backend(handler)
    res = await b.transcribe(b'x' * 500, 'audio/flac', SttOptions())
    import asyncio
    # 让后台的云端文件删除任务跑完（fast_retries 已把 asyncio.sleep 换成空操作，不能靠 sleep 等）
    await asyncio.gather(*[t for t in asyncio.all_tasks() if t is not asyncio.current_task()])
    assert res.text
    assert ('POST', '/upload/v1beta/files') in log
    assert ('DELETE', '/v1beta/files/abc') in log


async def test_missing_key_fails_before_network(monkeypatch):
    monkeypatch.delenv('GEMINI_API_KEY', raising=False)
    monkeypatch.setattr('core.client.stt.env.load_env', lambda: None)
    calls = []
    b = make_backend(lambda r: calls.append(1) or httpx.Response(200, json=OK_BODY))
    with pytest.raises(SttAuthError, match='GEMINI_API_KEY'):
        await b.transcribe(b'x', 'audio/wav', SttOptions())
    assert not calls


async def test_warmup_validates_key():
    b = make_backend(lambda r: httpx.Response(200, json={'name': 'models/gemini-3.5-transcribe'}))
    await b.warmup()
    b = make_backend(lambda r: httpx.Response(401, json={'error': {'message': 'bad key'}}))
    with pytest.raises(SttAuthError):
        await b.warmup()


async def test_warmup_retries_once_when_the_kept_alive_connection_went_stale():
    """实测 Gemini 的 h2 保活连接每隔几分钟会「RECV_PING in state CLOSED」：重试一次即可，不该判为断网"""
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.RemoteProtocolError('Invalid input ConnectionInputs.RECV_PING in state ConnectionState.CLOSED')
        return httpx.Response(200, json={'name': 'models/gemini-3.5-transcribe'})

    b = make_backend(handler)
    await b.warmup()
    assert len(calls) == 2
    calls.clear()

    def always_broken(request):
        calls.append(1)
        raise httpx.RemoteProtocolError('peer closed connection')

    b = make_backend(always_broken)
    with pytest.raises(SttNetworkError):
        await b.warmup()
    assert len(calls) == 2


async def test_invalid_key_comes_back_as_400_but_is_an_auth_error():
    """Google 对无效 Key 返回 HTTP 400（数组包裹）而不是 401"""
    body = [{'error': {'code': 400, 'message': 'API key not valid. Please pass a valid API key.',
                       'status': 'INVALID_ARGUMENT'}}]
    b = make_backend(lambda r: httpx.Response(400, json=body))
    with pytest.raises(SttAuthError):
        await b.transcribe(b'x', 'audio/wav', SttOptions())
    with pytest.raises(SttAuthError):
        await b.warmup()
