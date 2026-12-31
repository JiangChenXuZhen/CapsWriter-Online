# coding: utf-8
"""用量记账：窗口、汇总、费用估算、持久化、同步后端的记账接入"""

import json
import time
from datetime import date, timedelta

import httpx
import pytest

from core.client.stt import gemini_sync
from core.client.stt.errors import SttRateLimitError, SttServerError
from core.client.stt.gemini_sync import GeminiSyncBackend
from core.client.stt.options import SttOptions
from core.client.usage import (KIND_LIVE, KIND_SYNC, UsageTracker, month_progress, project_month,
                               tracker as global_tracker)


def test_month_projection_extrapolates_by_elapsed_days():
    """本月预估 = 已花 ÷ 已过天数 × 本月天数（1 号也不会除以 0）"""
    assert month_progress(date(2026, 12, 2)) == (2, 31)
    assert month_progress(date(2028, 2, 10)) == (10, 29)          # 闰年 2 月
    assert project_month(0.0, date(2026, 12, 2)) == 0.0
    assert abs(project_month(0.0146, date(2026, 12, 2)) - 0.0146 / 2 * 31) < 1e-9
    assert project_month(1.0, date(2026, 12, 1)) == 31.0


@pytest.fixture
def t():
    return UsageTracker()


def test_totals_count_success_and_failures_separately(t):
    t.record(KIND_SYNC, audio_seconds=6.0, input_tokens=180, output_tokens=20)
    t.record(KIND_LIVE, audio_seconds=12.0)
    t.record(KIND_SYNC, audio_seconds=3.0, ok=False, error='503')
    t.record(KIND_SYNC, audio_seconds=3.0, ok=False, rate_limited=True, retry_after=20, error='retry in 20s')
    today = t.today()
    assert today.ok == 2 and today.failed == 2 and today.rate_limited == 1
    assert today.audio_seconds == pytest.approx(18.0)       # 失败的请求不计入音频时长
    assert today.input_tokens == 180 and today.output_tokens == 20


def test_cost_uses_per_minute_prices(t, monkeypatch):
    from core.client import usage
    monkeypatch.setattr(usage.Config, 'price_per_minute_sync', 0.01)
    monkeypatch.setattr(usage.Config, 'price_per_minute_live', 0.02)
    t.record(KIND_SYNC, audio_seconds=60)
    t.record(KIND_LIVE, audio_seconds=30)
    assert t.today().cost_usd == pytest.approx(0.01 + 0.01)


def test_window_counts_only_last_minute_and_separates_429(t):
    now = time.time()
    t._add(now - 90, KIND_SYNC, 5, 100, 0, True, False)       # 超出窗口
    t.record(KIND_SYNC, audio_seconds=5, input_tokens=100)
    t.record(KIND_SYNC, audio_seconds=5, input_tokens=150)
    t.record(KIND_SYNC, audio_seconds=5, ok=False, rate_limited=True, retry_after=30)
    t.record(KIND_LIVE, audio_seconds=8)
    w = t.window()
    assert (w.requests, w.input_tokens, w.rate_limited, w.live_sessions) == (2, 250, 1, 1)


def test_window_estimates_tokens_when_cloud_does_not_report(t):
    t.record(KIND_SYNC, audio_seconds=10)       # 没有真实 token 数：按约 25 token/秒估
    assert t.window().input_tokens == 250


def test_rate_limit_cooldown_and_last_event(t):
    t.record(KIND_SYNC, ok=False, rate_limited=True, retry_after=30, error='Please retry in 30s')
    w = t.window()
    assert 28 < w.cooldown() <= 30
    assert t.last_rate_limit[1] == 'Please retry in 30s'
    assert w.cooldown(now=time.time() + 60) == 0


def test_period_boundaries(t):
    now = time.time()
    t._add(now - 40 * 86400, KIND_LIVE, 60, 0, 0, True, False)     # 40 天前
    t._add(now - 1 * 86400, KIND_LIVE, 60, 0, 0, True, False)      # 昨天
    t.record(KIND_LIVE, audio_seconds=60)                          # 今天
    assert t.today().ok == 1
    assert t.totals().ok == 3
    assert t.totals(since=date.today() - timedelta(days=2)).ok == 2


def test_daily_minutes_fills_empty_days(t):
    t.record(KIND_SYNC, audio_seconds=120)
    t.record(KIND_LIVE, audio_seconds=60)
    rows = t.daily_minutes(7)
    assert len(rows) == 7 and rows[-1][0] == date.today()
    assert rows[-1][1:] == (pytest.approx(2.0), pytest.approx(1.0))
    assert all(r[1] == 0 and r[2] == 0 for r in rows[:-1])


def test_persistence_roundtrip_and_corrupt_lines(tmp_path):
    a = UsageTracker()
    a.configure(tmp_path)
    a.record(KIND_SYNC, audio_seconds=6, input_tokens=100)
    a.record(KIND_LIVE, audio_seconds=9)
    files = list(tmp_path.glob('usage-*.jsonl'))
    assert len(files) == 1
    with open(files[0], 'a', encoding='utf-8') as f:
        f.write('这不是 JSON\n{"t": "bad"}\n\n')

    b = UsageTracker()
    b.configure(tmp_path)
    assert b.today().ok == 2 and b.today().audio_seconds == pytest.approx(15)
    # 重启后读回的历史不算进「近 60 秒」窗口
    assert b.window().requests == 0


def test_usage_file_has_no_text_or_secrets(tmp_path):
    a = UsageTracker()
    a.configure(tmp_path)
    a.record(KIND_SYNC, audio_seconds=3, ok=False, error='boom')
    row = json.loads(next(tmp_path.glob('usage-*.jsonl')).read_text(encoding='utf-8').splitlines()[0])
    assert set(row) == {'t', 'k', 's', 'i', 'o', 'ok', 'rl'}        # 只有数字，不记报错正文 / 文本 / Key


def test_clear_removes_files_and_stats(tmp_path):
    a = UsageTracker()
    a.configure(tmp_path)
    a.record(KIND_SYNC, audio_seconds=3)
    a.clear()
    assert a.totals().ok == 0 and not list(tmp_path.glob('usage-*.jsonl'))
    import gzip
    archives = list((tmp_path / 'archive').glob('*.gz'))
    assert len(archives) == 1
    assert json.loads(gzip.decompress(archives[0].read_bytes()).decode('utf-8'))['s'] == 3


def test_record_emits_usage_event(t):
    from core.client.events import bus
    got = []
    unsub = bus.subscribe('usage', lambda: got.append(1))
    try:
        t.record(KIND_SYNC, audio_seconds=1)
    finally:
        unsub()
    assert got == [1]


# ---- 同步后端接入 ----

OK_BODY = {'status': 'completed', 'usage': {'total_input_tokens': 307, 'total_output_tokens': 35},
           'steps': [{'type': 'model_output', 'content': [{'type': 'text', 'text': '你好'}]}]}


@pytest.fixture
def clean_global():
    global_tracker.configure(None)
    yield global_tracker
    global_tracker.configure(None)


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


async def test_sync_backend_records_real_tokens_and_audio_seconds(clean_global):
    b = make_backend(lambda r: httpx.Response(200, json=OK_BODY))
    await b.transcribe(b'x', 'audio/wav', SttOptions(), audio_seconds=7.5)
    today = clean_global.today()
    assert today.ok == 1 and today.audio_seconds == pytest.approx(7.5)
    assert today.input_tokens == 307 and today.output_tokens == 35


async def test_sync_backend_records_429_with_retry_after(clean_global):
    b = make_backend(lambda r: httpx.Response(429, json={'error': {'message': 'Please retry in 39s'}}))
    with pytest.raises(SttRateLimitError):
        await b.transcribe(b'x', 'audio/wav', SttOptions(), audio_seconds=4)
    today = clean_global.today()
    assert today.ok == 0 and today.rate_limited == 1
    assert 36 < clean_global.window().cooldown() <= 39


async def test_sync_backend_records_each_retry_attempt(clean_global):
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(503, json={'error': {'message': 'overloaded'}}) if len(calls) == 1 \
            else httpx.Response(200, json=OK_BODY)

    b = make_backend(handler)
    await b.transcribe(b'x', 'audio/wav', SttOptions(), audio_seconds=2)
    today = clean_global.today()
    assert today.ok == 1 and today.failed == 1        # 一次 503 + 一次成功，各记一条


async def test_sync_backend_failure_without_audio_seconds(clean_global):
    b = make_backend(lambda r: httpx.Response(400, json={'error': {'message': 'bad'}}))
    with pytest.raises(Exception):
        await b.transcribe(b'x', 'audio/wav', SttOptions())
    assert clean_global.today().failed == 1


# ---- 从 429 报错里读云端限额 ----

REAL_429 = ('Rate limit exceeded for model gemini-3.5-transcribe (limit: 10 requests per minute on Tier 1). '
            'Please retry in 37s or upgrade your tier at https://ai.dev/rate-limit.')


def test_parse_and_describe_limit_from_real_429_text():
    from core.client.usage import describe_limit, parse_limit
    info = parse_limit(REAL_429)
    assert info == {'n': 10, 'what': 'requests', 'per': 'minute', 'tier': 'Tier 1'}
    assert describe_limit(info) == '10 次请求/分钟（Tier 1）'
    tpm = parse_limit('Quota exceeded (limit: 10,000 input tokens per minute). retry in 5s')
    assert tpm == {'n': 10000, 'what': 'input tokens', 'per': 'minute', 'tier': ''}
    assert describe_limit(tpm) == '10,000 输入 token/分钟'
    assert parse_limit('没有限额信息') is None and parse_limit('') is None


def test_tracker_keeps_the_latest_limit_info_and_clear_resets_it(t):
    t.record(KIND_SYNC, ok=False, rate_limited=True, retry_after=37, error=REAL_429)
    assert t.limit_info['n'] == 10 and t.limit_info['tier'] == 'Tier 1'
    t.record(KIND_SYNC, ok=False, rate_limited=True, retry_after=5, error='retry in 5s')     # 取不到就保留旧的
    assert t.limit_info['n'] == 10
    t.clear()
    assert t.limit_info is None
