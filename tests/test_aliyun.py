# coding: utf-8
"""
阿里云百炼识别后端：用本机的假 WebSocket 服务器复现 run-task / task-started / result-generated /
task-finished / task-failed 的协议，不联网、不用真实 Key。
"""

import asyncio
import json
import time
import wave
from http import HTTPStatus

import httpx
import pytest
from websockets.asyncio.server import serve

from core.client.stt import aliyun
from core.client.stt.aliyun import (
    AliyunBackend, VocabularyStore, audio_to_pcm, build_vocabulary, language_hint, map_exception,
    map_task_failed, wav_to_pcm,
)
from core.client.stt.audio_utils import encode_audio, pcm16_to_wav
from core.client.stt.errors import (
    SttAuthError, SttBadRequestError, SttError, SttNetworkError, SttRateLimitError, SttServerError, SttTimeoutError,
)
from core.client.stt.options import SttOptions
from core.client.usage import KIND_LIVE, KIND_SYNC, tracker

pytestmark = pytest.mark.usefixtures('aliyun_provider')

SECOND = b'\x01\x02' * 16000          # 1 秒 16k int16


def sentence(text, *, end, sid=1, begin=240, finish=1000, words=None, usage=None):
    return {'header': {'event': 'result-generated'},
            'payload': {'output': {'sentence': {
                'sentence_id': sid, 'begin_time': begin, 'end_time': finish if end else None, 'text': text,
                'sentence_end': end, 'words': words or []}}, 'usage': usage}}


class FakeServer:
    """按需配置的假 Fun-ASR 服务端"""

    def __init__(self):
        self.connections = 0
        self.run_tasks = []                 # 收到的 run-task 的 parameters
        self.audio_bytes = 0
        self.sentences = [('你好世界', [])]  # 定稿句 [(文字, words)]
        self.fail_run = None                # (error_code, error_message)：run-task 后直接 task-failed
        self.fail_times = 0                 # 前几次 run-task 失败
        self.drop_on_finish = False         # 收到 finish-task 就断开连接
        self.reject_handshake = None        # HTTPStatus：握手阶段拒绝
        self.close_after_task = False       # 每个 task 结束后服务端主动关连接（模拟空闲被断开）
        self.mute_connection = None         # 第几条连接对 run-task 装死（模拟半死不活的空闲连接）
        self.finish_delay = 0.0
        self.server = None
        self.url = ''

    async def _handler(self, ws):
        self.connections += 1
        mine = self.connections
        task_id = None
        sent_partial = False
        try:
            async for msg in ws:
                if isinstance(msg, bytes):
                    self.audio_bytes += len(msg)
                    if not sent_partial and task_id:
                        sent_partial = True
                        await ws.send(json.dumps(sentence('你好', end=False)))
                    continue
                data = json.loads(msg)
                action = data['header']['action']
                task_id = data['header']['task_id']
                if action == 'run-task':
                    if mine == self.mute_connection:
                        continue
                    self.run_tasks.append(data['payload']['parameters'] | {'model': data['payload']['model']})
                    if self.fail_run or self.fail_times > 0:
                        self.fail_times -= 1
                        code, text = self.fail_run or ('Throttling', 'Requests throttled')
                        await ws.send(json.dumps({'header': {'event': 'task-failed', 'task_id': task_id,
                                                              'error_code': code, 'error_message': text}}))
                        continue
                    await ws.send(json.dumps({'header': {'event': 'task-started', 'task_id': task_id}}))
                elif action == 'finish-task':
                    if self.drop_on_finish:
                        await ws.close(1011)
                        return
                    if self.finish_delay:
                        await asyncio.sleep(self.finish_delay)
                    for i, (text, words) in enumerate(self.sentences, 1):
                        await ws.send(json.dumps(sentence(text, end=True, sid=i, words=words, usage={'duration': i})))
                    await ws.send(json.dumps({'header': {'event': 'task-finished', 'task_id': task_id},
                                              'payload': {'output': {}, 'usage': {'duration': 3}}}))
                    sent_partial = False
                    if self.close_after_task:
                        await ws.close()
                        return
        except Exception:       # noqa: BLE001 — 客户端断开等
            pass

    async def __aenter__(self):
        async def process_request(connection, request):
            if self.reject_handshake:
                return connection.respond(self.reject_handshake, 'rejected\n')
            return None
        self.server = await serve(self._handler, '127.0.0.1', 0, process_request=process_request)
        port = self.server.sockets[0].getsockname()[1]
        self.url = f'ws://127.0.0.1:{port}/api-ws/v1/inference'
        return self

    async def __aexit__(self, *exc):
        self.server.close()
        await self.server.wait_closed()


@pytest.fixture
def fake_server_factory(monkeypatch):
    async def make():
        server = await FakeServer().__aenter__()
        monkeypatch.setattr(aliyun, 'ws_url', lambda: server.url)
        return server
    return make


def fresh_backend(monkeypatch, tmp_path):
    monkeypatch.setattr(aliyun, 'VOCAB_FILE', str(tmp_path / 'vocab.json'))
    backend = AliyunBackend()
    backend._vocab = VocabularyStore(tmp_path / 'vocab.json')
    return backend


async def run_live(backend, opts, seconds=1.0, interim=None):
    sess = backend.open_live(opts)
    sess.on_interim = interim
    for _ in range(int(seconds * 10)):
        sess.push(SECOND[:3200])
        await asyncio.sleep(0.001)
    return await sess.finish()


# ---------------------------------------------------------------- 纯函数

def test_language_hint_only_for_single_language():
    assert language_hint([]) is None
    assert language_hint(['cmn-Hans-CN']) == 'zh'
    assert language_hint(['en-US']) == 'en'
    assert language_hint(['yue-Hant-HK']) == 'yue'
    assert language_hint(['cmn-Hans-CN', 'en-US']) is None       # 中英夹杂交给自动检测
    assert language_hint(['xx-YY']) is None


def test_wav_to_pcm_roundtrip_and_errors():
    pcm = SECOND * 2
    assert wav_to_pcm(pcm16_to_wav(pcm)) == pcm
    assert audio_to_pcm(pcm16_to_wav(pcm), 'audio/wav') == pcm
    flac, mime = encode_audio(pcm, 'flac')
    assert audio_to_pcm(flac, mime) == pcm
    with pytest.raises(SttBadRequestError):
        wav_to_pcm(b'not a wav file at all')


def test_wav_to_pcm_skips_extra_chunks():
    import io
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(SECOND)
    raw = buf.getvalue()
    # 在 fmt 与 data 之间插一个 LIST 块
    fmt_end = 12 + 8 + 16
    extra = b'LIST' + (5).to_bytes(4, 'little') + b'abcde' + b'\x00'
    patched = raw[:fmt_end] + extra + raw[fmt_end:]
    assert wav_to_pcm(patched) == SECOND


def test_build_vocabulary_filters_and_dedups():
    words = build_vocabulary(['Kubernetes', 'kubernetes', '小红书', 'a b c d e f g h', '一二三四五六七八九十一二三四五六', 'ひらがな', ' '])
    assert [(w['text'], w['lang']) for w in words] == [('Kubernetes', 'en'), ('小红书', 'zh'), ('ひらがな', 'ja')]
    assert all(w['weight'] == 4 for w in words)


@pytest.mark.parametrize('code,message,cls', [
    ('InvalidApiKey', 'Invalid API-key provided.', SttAuthError),
    ('AccessDenied', 'Access denied.', SttAuthError),
    ('Arrearage', 'Access denied, please make sure your account is in good standing.', SttAuthError),
    ('Throttling.RateQuota', 'Requests rate limit exceeded', SttRateLimitError),
    ('InvalidParameter', 'Model not exist.', SttBadRequestError),
    ('InvalidParameter', 'request timeout after 23 seconds', SttTimeoutError),
    ('InternalError', 'oops', SttServerError),
    ('Weird', 'something else', SttError),
])
def test_map_task_failed(code, message, cls):
    err = map_task_failed(code, message)
    assert type(err) is cls or isinstance(err, cls)
    if cls is SttBadRequestError and 'Model' in message:
        assert '模型' in err.user_message


def test_map_exception_variants():
    assert isinstance(map_exception(asyncio.TimeoutError()), SttTimeoutError)
    assert isinstance(map_exception(ConnectionResetError('x')), SttNetworkError)

    class InvalidStatus(Exception):
        response = type('R', (), {'status_code': 401})()
    err = map_exception(InvalidStatus('HTTP 401'))
    assert isinstance(err, SttAuthError) and '地域' in err.user_message

    class ConnectionClosedError(Exception):
        pass
    assert isinstance(map_exception(ConnectionClosedError('no close frame')), SttNetworkError)


def test_error_text_never_contains_key(monkeypatch):
    monkeypatch.setenv('ALIYUN-APIKEY', 'sk-super-secret-value')
    err = map_task_failed('InvalidApiKey', 'bad key sk-super-secret-value given')
    assert 'sk-super-secret-value' not in err.detail and '***' in err.detail


# ---------------------------------------------------------------- 实时会话

async def test_live_session_text_interim_and_params(fake_server_factory, monkeypatch, tmp_path):
    server = await fake_server_factory()
    try:
        backend = fresh_backend(monkeypatch, tmp_path)
        interims = []
        opts = SttOptions(language_codes=['cmn-Hans-CN'], provider='aliyun')
        res = await run_live(backend, opts, 1.0, interims.append)
        assert res.text == '你好世界'
        assert res.backend == 'aliyun-live'
        assert interims and interims[0] == '你好'              # 临时文本回调
        assert server.audio_bytes >= 30000
        p = server.run_tasks[0]
        assert p['model'] == 'fun-asr-realtime' and p['format'] == 'pcm' and p['sample_rate'] == 16000
        assert p['language_hints'] == ['zh'] and 'vocabulary_id' not in p
        await backend.aclose()
    finally:
        await server.__aexit__()


async def test_live_multiple_sentences_are_joined(fake_server_factory, monkeypatch, tmp_path):
    server = await fake_server_factory()
    try:
        server.sentences = [('今天天气不错，', []), ('Please open the dashboard. ', []), ('好的。', [])]
        backend = fresh_backend(monkeypatch, tmp_path)
        res = await run_live(backend, SttOptions(provider='aliyun'))
        assert res.text == '今天天气不错，Please open the dashboard. 好的。'
        await backend.aclose()
    finally:
        await server.__aexit__()


async def test_repeated_final_for_the_same_sentence_replaces_instead_of_duplicating(fake_server_factory, monkeypatch, tmp_path):
    server = await fake_server_factory()
    try:
        original = FakeServer._handler

        async def handler(self, ws):
            # 同一个 sentence_id 定稿两次（第二次是修正后的文字）
            self.sentences = []
            async for msg in ws:
                if isinstance(msg, bytes):
                    continue
                data = json.loads(msg)
                tid = data['header']['task_id']
                if data['header']['action'] == 'run-task':
                    await ws.send(json.dumps({'header': {'event': 'task-started', 'task_id': tid}}))
                else:
                    await ws.send(json.dumps(sentence('今天天汽不错', end=True, sid=1)))
                    await ws.send(json.dumps(sentence('今天天气不错', end=True, sid=1)))
                    await ws.send(json.dumps(sentence('是的', end=True, sid=2)))
                    await ws.send(json.dumps({'header': {'event': 'task-finished', 'task_id': tid}, 'payload': {}}))
        monkeypatch.setattr(FakeServer, '_handler', handler)
        await server.__aexit__()
        server = await FakeServer().__aenter__()
        monkeypatch.setattr(aliyun, 'ws_url', lambda: server.url)
        backend = fresh_backend(monkeypatch, tmp_path)
        res = await run_live(backend, SttOptions(provider='aliyun'), 0.3)
        assert res.text == '今天天气不错是的'
        await backend.aclose()
    finally:
        monkeypatch.setattr(FakeServer, '_handler', original)
        await server.__aexit__()


async def test_live_empty_result_is_not_an_error(fake_server_factory, monkeypatch, tmp_path):
    server = await fake_server_factory()
    try:
        server.sentences = []
        backend = fresh_backend(monkeypatch, tmp_path)
        res = await run_live(backend, SttOptions(provider='aliyun'))
        assert res.text == ''
        await backend.aclose()
    finally:
        await server.__aexit__()


async def test_connection_is_reused_between_sessions(fake_server_factory, monkeypatch, tmp_path):
    server = await fake_server_factory()
    try:
        backend = fresh_backend(monkeypatch, tmp_path)
        await backend.warmup()
        assert server.connections == 1
        for _ in range(3):
            res = await run_live(backend, SttOptions(provider='aliyun'), 0.5)
            assert res.text == '你好世界'
        assert server.connections == 1            # 预热的那条连接一直在复用
        assert len(server.run_tasks) == 3
        await backend.aclose()
    finally:
        await server.__aexit__()


async def test_stale_pooled_connection_is_replaced(fake_server_factory, monkeypatch, tmp_path):
    """空闲连接被服务端悄悄断了：本次按键换新连接重试，用户感觉不到"""
    server = await fake_server_factory()
    try:
        backend = fresh_backend(monkeypatch, tmp_path)
        server.close_after_task = True
        res = await run_live(backend, SttOptions(provider='aliyun'), 0.5)
        assert res.text == '你好世界'
        res = await run_live(backend, SttOptions(provider='aliyun'), 0.5)      # 池里的连接已被服务端关闭
        assert res.text == '你好世界'
        assert server.connections == 2
        await backend.aclose()
    finally:
        await server.__aexit__()


async def test_dead_looking_pooled_connection_times_out_and_retries(fake_server_factory, monkeypatch, tmp_path):
    """池里的连接看着还开着，其实对端早没响应了：短超时后自动换新连接，整次按键仍然成功"""
    server = await fake_server_factory()
    try:
        monkeypatch.setattr(aliyun, 'POOLED_START_TIMEOUT', 0.3)
        server.mute_connection = 1
        backend = fresh_backend(monkeypatch, tmp_path)
        await backend.warmup()
        res = await run_live(backend, SttOptions(provider='aliyun'), 0.5)
        assert res.text == '你好世界'
        assert server.connections == 2
        await backend.aclose()
    finally:
        await server.__aexit__()


async def test_dead_looking_pooled_connection_is_replaced_for_whole_audio_too(fake_server_factory, monkeypatch, tmp_path):
    server = await fake_server_factory()
    try:
        monkeypatch.setattr(aliyun, 'POOLED_START_TIMEOUT', 0.3)
        server.mute_connection = 1
        backend = fresh_backend(monkeypatch, tmp_path)
        await backend.warmup()
        audio, mime = encode_audio(SECOND, 'wav')
        res = await backend.transcribe(audio, mime, SttOptions(provider='aliyun'))
        assert res.text == '你好世界' and server.connections == 2
        await backend.aclose()
    finally:
        await server.__aexit__()


async def test_abort_during_startup_really_stops_the_session(fake_server_factory, monkeypatch, tmp_path):
    """复用的连接在等 task-started 时用户短按取消：要真的取消，不能被当成「连接失效」换条连接接着跑"""
    server = await fake_server_factory()
    try:
        server.mute_connection = 1
        backend = fresh_backend(monkeypatch, tmp_path)
        await backend.warmup()
        sess = backend.open_live(SttOptions(provider='aliyun'))
        sess.push(SECOND[:3200])
        await asyncio.sleep(0.2)
        sess.abort()
        await asyncio.sleep(0.3)
        assert sess._run_future.done() and server.connections == 1
        await backend.aclose()
    finally:
        await server.__aexit__()


async def test_abort_does_not_poison_the_pool(fake_server_factory, monkeypatch, tmp_path):
    server = await fake_server_factory()
    try:
        backend = fresh_backend(monkeypatch, tmp_path)
        await backend.warmup()
        sess = backend.open_live(SttOptions(provider='aliyun'))
        sess.push(SECOND[:3200])
        await asyncio.sleep(0.2)
        sess.abort()
        await asyncio.sleep(0.1)
        res = await run_live(backend, SttOptions(provider='aliyun'), 0.5)
        assert res.text == '你好世界'
        await backend.aclose()
    finally:
        await server.__aexit__()


async def test_aborted_session_is_not_counted_as_failure(fake_server_factory, monkeypatch, tmp_path):
    server = await fake_server_factory()
    try:
        tracker.configure(None)
        backend = fresh_backend(monkeypatch, tmp_path)
        await backend.warmup()
        sess = backend.open_live(SttOptions(provider='aliyun'))
        sess.push(SECOND[:3200])
        await asyncio.sleep(0.3)
        sess.abort()
        await asyncio.sleep(0.2)
        t = tracker.totals()
        assert t.ok == 0 and t.failed == 0
        await backend.aclose()
    finally:
        tracker.configure(None)
        await server.__aexit__()


async def test_task_failed_is_mapped(fake_server_factory, monkeypatch, tmp_path):
    server = await fake_server_factory()
    try:
        server.fail_run = ('InvalidParameter', 'Model not exist.')
        backend = fresh_backend(monkeypatch, tmp_path)
        with pytest.raises(SttBadRequestError) as ei:
            await run_live(backend, SttOptions(provider='aliyun'), 0.3)
        assert '模型' in ei.value.user_message
        await backend.aclose()
    finally:
        await server.__aexit__()


async def test_handshake_rejection_is_auth_error(fake_server_factory, monkeypatch, tmp_path):
    server = await fake_server_factory()
    try:
        server.reject_handshake = HTTPStatus.UNAUTHORIZED
        backend = fresh_backend(monkeypatch, tmp_path)
        with pytest.raises(SttAuthError):
            await backend.warmup()
        with pytest.raises(SttAuthError):
            await run_live(backend, SttOptions(provider='aliyun'), 0.3)
        await backend.aclose()
    finally:
        await server.__aexit__()


async def test_connection_dropped_mid_task_is_network_error(fake_server_factory, monkeypatch, tmp_path):
    server = await fake_server_factory()
    try:
        server.drop_on_finish = True
        backend = fresh_backend(monkeypatch, tmp_path)
        with pytest.raises(SttError) as ei:
            await run_live(backend, SttOptions(provider='aliyun'), 0.3)
        assert ei.value.retryable                       # 断线可重试 / 可回退整段识别
        await backend.aclose()
    finally:
        await server.__aexit__()


# ---------------------------------------------------------------- 整段识别

WORDS = [
    {'begin_time': 240, 'end_time': 800, 'text': '今天', 'punctuation': ''},
    {'begin_time': 800, 'end_time': 1500, 'text': '天气', 'punctuation': '，'},
    {'begin_time': 1600, 'end_time': 2000, 'text': 'Hello', 'punctuation': '.'},
]


async def test_transcribe_whole_audio_with_words(fake_server_factory, monkeypatch, tmp_path):
    server = await fake_server_factory()
    try:
        server.sentences = [('今天天气，Hello.', WORDS)]
        backend = fresh_backend(monkeypatch, tmp_path)
        audio, mime = encode_audio(SECOND * 3, 'wav')
        res = await backend.transcribe(audio, mime, SttOptions(provider='aliyun', word_timestamps=True))
        assert res.text == '今天天气，Hello.'
        assert res.backend == 'aliyun-sync'
        assert [w.text for w in res.words] == ['今天', '天气，', 'Hello.']       # 标点拼回词尾
        assert res.words[0].start == pytest.approx(0.24) and res.words[1].end == pytest.approx(1.5)
        assert server.audio_bytes == len(SECOND * 3)
        await backend.aclose()
    finally:
        await server.__aexit__()


async def test_transcribe_accepts_flac_too(fake_server_factory, monkeypatch, tmp_path):
    server = await fake_server_factory()
    try:
        backend = fresh_backend(monkeypatch, tmp_path)
        audio, mime = encode_audio(SECOND * 2, 'flac')
        res = await backend.transcribe(audio, mime, SttOptions(provider='aliyun'))
        assert res.text == '你好世界' and server.audio_bytes == len(SECOND * 2)
        await backend.aclose()
    finally:
        await server.__aexit__()


async def test_transcribe_retries_throttling_then_succeeds(fake_server_factory, monkeypatch, tmp_path):
    server = await fake_server_factory()
    try:
        server.fail_times = 1
        backend = fresh_backend(monkeypatch, tmp_path)
        monkeypatch.setattr(asyncio, 'sleep', _fast_sleep)
        audio, mime = encode_audio(SECOND, 'wav')
        res = await backend.transcribe(audio, mime, SttOptions(provider='aliyun'), max_rate_limit_wait=30)
        assert res.text == '你好世界' and len(server.run_tasks) == 2
        await backend.aclose()
    finally:
        await server.__aexit__()


_real_sleep = asyncio.sleep


async def _fast_sleep(delay, *a, **k):
    await _real_sleep(0)


async def test_transcribe_gives_up_on_throttling_when_wait_budget_is_zero(fake_server_factory, monkeypatch, tmp_path):
    server = await fake_server_factory()
    try:
        server.fail_run = ('Throttling.RateQuota', 'Requests rate limit exceeded')
        backend = fresh_backend(monkeypatch, tmp_path)
        audio, mime = encode_audio(SECOND, 'wav')
        with pytest.raises(SttRateLimitError):
            await backend.transcribe(audio, mime, SttOptions(provider='aliyun'), max_rate_limit_wait=0)
        assert len(server.run_tasks) == 1
        await backend.aclose()
    finally:
        await server.__aexit__()


async def test_transcribe_does_not_retry_bad_request(fake_server_factory, monkeypatch, tmp_path):
    server = await fake_server_factory()
    try:
        server.fail_run = ('InvalidParameter', 'Model not exist.')
        backend = fresh_backend(monkeypatch, tmp_path)
        audio, mime = encode_audio(SECOND, 'wav')
        with pytest.raises(SttBadRequestError):
            await backend.transcribe(audio, mime, SttOptions(provider='aliyun'))
        assert len(server.run_tasks) == 1
        await backend.aclose()
    finally:
        await server.__aexit__()


# ---------------------------------------------------------------- 用量

async def test_usage_is_recorded_per_provider(fake_server_factory, monkeypatch, tmp_path):
    server = await fake_server_factory()
    try:
        tracker.configure(tmp_path / 'usage')
        backend = fresh_backend(monkeypatch, tmp_path)
        await run_live(backend, SttOptions(provider='aliyun'), 1.0)
        audio, mime = encode_audio(SECOND * 2, 'wav')
        await backend.transcribe(audio, mime, SttOptions(provider='aliyun'))
        t = tracker.totals()
        assert t.ok == 2 and t.audio_seconds > 0 and t.cost_usd > 0
        # 另一个服务商（Gemini）看不到这些记录
        monkeypatch.setattr(aliyun.Config, 'stt_provider', 'gemini')
        assert tracker.totals().ok == 0
        monkeypatch.setattr(aliyun.Config, 'stt_provider', 'aliyun')
        # 重启后从磁盘恢复，行里带 "p":"a"
        rows = [json.loads(l) for f in (tmp_path / 'usage').glob('*.jsonl') for l in f.read_text(encoding='utf-8').splitlines()]
        assert rows and all(r.get('p') == 'a' for r in rows)
        assert {r['k'] for r in rows} == {KIND_LIVE, KIND_SYNC}
        tracker.configure(tmp_path / 'usage')
        assert tracker.totals().ok == 2
        await backend.aclose()
    finally:
        tracker.configure(None)
        await server.__aexit__()


def test_clear_only_removes_current_provider(tmp_path, monkeypatch):
    tracker.configure(tmp_path)
    try:
        monkeypatch.setattr(aliyun.Config, 'stt_provider', 'gemini')
        tracker.record(KIND_SYNC, audio_seconds=10, ok=True)
        monkeypatch.setattr(aliyun.Config, 'stt_provider', 'aliyun')
        tracker.record(KIND_LIVE, audio_seconds=20, ok=True)
        tracker.clear()
        assert tracker.totals().ok == 0
        tracker.configure(tmp_path)
        assert tracker.totals().ok == 0
        monkeypatch.setattr(aliyun.Config, 'stt_provider', 'gemini')
        assert tracker.totals().ok == 1 and tracker.totals().audio_seconds == 10
    finally:
        tracker.configure(None)


# ---------------------------------------------------------------- 热词表

def _mock_http(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_vocabulary_created_cached_and_updated(monkeypatch, tmp_path):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body['input'])
        assert request.headers['Authorization'].startswith('Bearer ')
        action = body['input']['action']
        if action == 'create_vocabulary':
            return httpx.Response(200, json={'output': {'vocabulary_id': 'vocab-abc'}})
        return httpx.Response(200, json={'output': {}})

    store = VocabularyStore(tmp_path / 'v.json')
    async with _mock_http(handler) as client:
        words = build_vocabulary(['Kubernetes', '小红书'])
        assert await store.sync(client, words) == 'vocab-abc'
        assert calls[0]['action'] == 'create_vocabulary' and calls[0]['target_model'] == 'fun-asr-realtime'
        assert store.cached_id(words) == 'vocab-abc'
        # 内容没变：不再请求
        assert await store.sync(client, words) == 'vocab-abc' and len(calls) == 1
        # 内容变了：更新同一张表（每个账号最多 10 张）
        words2 = build_vocabulary(['Kubernetes', '小红书', 'OKR'])
        assert store.cached_id(words2) is None and store.stale_id() == 'vocab-abc'
        assert await store.sync(client, words2) == 'vocab-abc'
        assert calls[1]['action'] == 'update_vocabulary' and calls[1]['vocabulary_id'] == 'vocab-abc'
        # 换模型：另建一张
        monkeypatch.setattr(aliyun.Config, 'aliyun_model', 'qwen-audio-3.1-asr-flash-streaming')
        assert store.cached_id(words2) is None


async def test_vocabulary_failure_does_not_break_dictation(monkeypatch, tmp_path):
    def handler(request):
        return httpx.Response(500, text='boom')

    store = VocabularyStore(tmp_path / 'v.json')
    async with _mock_http(handler) as client:
        words = build_vocabulary(['Kubernetes'])
        assert await store.sync(client, words) is None
        assert await store.sync(client, words) is None          # 同样内容不反复重试


async def test_hotword_id_is_sent_in_run_task(fake_server_factory, monkeypatch, tmp_path):
    server = await fake_server_factory()
    try:
        backend = fresh_backend(monkeypatch, tmp_path)
        words = build_vocabulary(['Kubernetes'])
        backend._vocab._write({backend._vocab._cache_key(): {'vocabulary_id': 'vocab-xyz', 'hash': backend._vocab.digest(words)}})
        res = await run_live(backend, SttOptions(vocabulary=['Kubernetes'], provider='aliyun'), 0.3)
        assert res.text == '你好世界'
        assert server.run_tasks[0]['vocabulary_id'] == 'vocab-xyz'
        await backend.aclose()
    finally:
        await server.__aexit__()


# ---------------------------------------------------------------- 选项 / 地址

def test_task_params_silence_and_region(monkeypatch):
    backend = AliyunBackend()
    monkeypatch.setattr(aliyun.Config, 'aliyun_max_sentence_silence', 2500)
    assert backend.task_params(SttOptions(provider='aliyun'), None)['max_sentence_silence'] == 2500
    monkeypatch.setattr(aliyun.Config, 'aliyun_max_sentence_silence', 0)
    assert 'max_sentence_silence' not in backend.task_params(SttOptions(provider='aliyun'), None)

    monkeypatch.setattr(aliyun.Config, 'aliyun_region', 'sg')
    assert aliyun.ws_url() == 'wss://dashscope-intl.aliyuncs.com/api-ws/v1/inference'
    monkeypatch.setattr(aliyun.Config, 'aliyun_region', 'cn')
    assert aliyun.ws_url() == 'wss://dashscope.aliyuncs.com/api-ws/v1/inference'
    monkeypatch.setattr(aliyun.Config, 'aliyun_workspace_id', 'ws123')
    assert aliyun.ws_url() == 'wss://ws123.cn-beijing.maas.aliyuncs.com/api-ws/v1/inference'
    assert aliyun.http_base() == 'https://ws123.cn-beijing.maas.aliyuncs.com/api/v1'


def test_options_allow_word_timestamps_with_vocabulary_on_aliyun():
    SttOptions(provider='aliyun', mode='verbatim', word_timestamps=True, vocabulary=['x']).validate()
    with pytest.raises(Exception):
        SttOptions(provider='gemini', mode='verbatim', word_timestamps=True, vocabulary=['x']).validate()
