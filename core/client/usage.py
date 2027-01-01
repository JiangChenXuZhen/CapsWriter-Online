# coding: utf-8
"""
API 用量统计

Google 和阿里云都没有「按 API Key 查询剩余额度」的接口，所以这里在本机记账：
  - 每次同步识别请求 / 每个 Live 会话各记一条（时间、音频时长、token、成败、是否被限流）
  - 近 60 秒窗口：对照 Tier 的每分钟请求数 / token 上限，看离 429 还有多远
  - 按天汇总：今日 / 本月 / 累计的次数、音频时长、估算费用
  - 记录追加写入 usage/usage-YYYY-MM.jsonl，重启后继续累计
  - 两个识别服务商的用量分开记（行里 "p":"a" 表示阿里云，没有这个字段的是 Gemini），界面只显示当前服务商的

记账只记数字，不记任何识别文本、音频或 Key。
"""

from __future__ import annotations

import calendar
import json
import gzip
import shutil
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Deque, Dict, List, Optional, Tuple

from config_client import ClientConfig as Config

from . import logger
from .events import bus

WINDOW_SECONDS = 60.0
KIND_SYNC = 'sync'
KIND_LIVE = 'live'
# 音频约 25 token/秒（实测），仅用于没有真实 token 数时的估算
AUDIO_TOKENS_PER_SECOND = 25


# 429 的报错正文里带着云端当前生效的限额，例如：
#   Rate limit exceeded for model gemini-3.5-transcribe (limit: 10 requests per minute on Tier 1). Please retry in 37s ...
_LIMIT_RE = re.compile(r'limit:\s*([\d,]+)\s+([A-Za-z ]+?)\s+per\s+(minute|day|hour)(?:\s+on\s+([A-Za-z0-9 ]+?))?\s*\)', re.I)
_LIMIT_WHAT = {'requests': '次请求', 'request': '次请求', 'input tokens': '输入 token', 'tokens': 'token'}
_LIMIT_PER = {'minute': '分钟', 'day': '天', 'hour': '小时'}


def parse_limit(text: str) -> Optional[dict]:
    """从 429 报错正文里取出云端报告的限额；取不到返回 None"""
    m = _LIMIT_RE.search(text or '')
    if not m:
        return None
    return {'n': int(m.group(1).replace(',', '')), 'what': m.group(2).strip().lower(),
            'per': m.group(3).lower(), 'tier': (m.group(4) or '').strip()}


def describe_limit(info: dict) -> str:
    """{'n': 10, 'what': 'requests', 'per': 'minute', 'tier': 'Tier 1'} → '10 次请求/分钟（Tier 1）'"""
    what = _LIMIT_WHAT.get(info['what'], info['what'])
    text = f"{info['n']:,} {what}/{_LIMIT_PER.get(info['per'], info['per'])}"
    return f"{text}（{info['tier']}）" if info.get('tier') else text


@dataclass
class DayAgg:
    """一天的汇总"""
    sync_ok: int = 0
    sync_fail: int = 0
    sync_rl: int = 0
    sync_sec: float = 0.0
    sync_in: int = 0
    sync_out: int = 0
    live_ok: int = 0
    live_fail: int = 0
    live_sec: float = 0.0


@dataclass
class Totals:
    """一段时间的汇总（界面展示用）"""
    ok: int = 0                 # 成功次数
    failed: int = 0             # 失败次数（含限流）
    rate_limited: int = 0       # 其中被 429 限流的次数
    audio_seconds: float = 0.0  # 成功识别的音频时长
    input_tokens: int = 0       # 同步端点返回的真实输入 token（Live 不返回）
    output_tokens: int = 0
    cost_usd: float = 0.0       # 估算费用

    @property
    def audio_minutes(self) -> float:
        return self.audio_seconds / 60.0


@dataclass
class WindowStats:
    """近 60 秒的同步端点用量"""
    requests: int = 0
    input_tokens: int = 0
    rate_limited: int = 0
    live_sessions: int = 0
    rate_limited_until: float = 0.0     # 到这个时刻之前云端要求退避

    def cooldown(self, now: Optional[float] = None) -> float:
        return max(0.0, self.rate_limited_until - (now or time.time()))


@dataclass
class _Recent:
    ts: float
    kind: str
    tokens: int
    rate_limited: bool
    provider: str = 'gemini'


def current_provider() -> str:
    """当前识别服务商（与 core.client.stt.env.provider 一致，这里直接读配置，免得循环导入）"""
    return 'gemini' if str(Config.stt_provider).lower() == 'gemini' else 'aliyun'


def month_progress(today: Optional[date] = None) -> Tuple[int, int]:
    """(本月已经过了几天, 本月一共几天)"""
    today = today or date.today()
    return max(1, today.day), calendar.monthrange(today.year, today.month)[1]


def project_month(cost_so_far: float, today: Optional[date] = None) -> float:
    """
    按本月已过天数的日均花费外推到整月（「本月预估费用」用，不是账单）：

        这个月已经花了多少 ÷ 已经过了几天 × 这个月一共几天

    1 号当天就按 1 天算，不会除以 0。
    """
    today = today or date.today()
    days_elapsed = max(1, today.day)
    days_in_month = calendar.monthrange(today.year, today.month)[1]
    return cost_so_far / days_elapsed * days_in_month


def aliyun_price_per_second() -> float:
    """阿里云当前模型生效的估算单价（美元 / 音频秒），兼容用户自定义 aliyun_price_per_second"""
    default_price = 0.00009
    configured = float(getattr(Config, 'aliyun_price_per_second', default_price) or 0.0)
    if abs(configured - default_price) > 1e-12:
        return configured
    model = str(getattr(Config, 'aliyun_model', '') or '').strip().lower()
    if model.startswith('qwen-audio-4-asr-streaming'):
        return 0.00005
    return configured


def prices_per_minute() -> Tuple[float, float]:
    """(整段, 流式) 估算单价，美元 / 音频分钟"""
    if current_provider() == 'aliyun':
        p = aliyun_price_per_second() * 60.0
        return p, p
    return float(Config.price_per_minute_sync), float(Config.price_per_minute_live)


class UsageTracker:
    """线程安全的用量记账（识别线程写，界面线程读）"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._days: Dict[str, Dict[str, DayAgg]] = {'gemini': {}, 'aliyun': {}}     # 服务商 → 日期 → 汇总
        self._recent: Deque[_Recent] = deque()
        self._dir: Optional[Path] = None
        self._rate_limited_until = 0.0
        self.last_rate_limit: Optional[Tuple[float, str]] = None    # (时刻, 云端报错摘要)
        self.limit_info: Optional[dict] = None                      # 云端在 429 里报告的限额（见 parse_limit）

    # ------------------------------------------------------------------
    # 持久化
    # ------------------------------------------------------------------

    def configure(self, directory: Optional[Path]) -> None:
        """指定记账目录并载入历史；None 表示只在内存里记（测试 / 干跑）"""
        with self._lock:
            self._dir = Path(directory) if directory else None
            for bucket in self._days.values():
                bucket.clear()
            self._recent.clear()
            self._rate_limited_until = 0.0
            self.last_rate_limit = None
            self.limit_info = None
            if self._dir is None:
                return
            try:
                self._dir.mkdir(parents=True, exist_ok=True)
                files = sorted(self._dir.glob('usage-*.jsonl'))
            except OSError as e:
                logger.warning(f"无法使用用量记录目录 {self._dir}: {e}")
                self._dir = None
                return
            for path in files:
                self._load_file(path)

    def _load_file(self, path: Path) -> None:
        try:
            with open(path, 'r', encoding='utf-8') as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        d = json.loads(line)
                        self._add(float(d['t']), str(d['k']), float(d.get('s', 0)), int(d.get('i', 0)),
                                  int(d.get('o', 0)), bool(d.get('ok', 1)), bool(d.get('rl', 0)),
                                  remember=False, prov='aliyun' if d.get('p') == 'a' else 'gemini')
                    except (ValueError, KeyError, TypeError):
                        continue        # 坏行跳过，不影响其余记录
        except OSError as e:
            logger.warning(f"读取用量记录失败 {path.name}: {e}")

    def _append(self, ts: float, kind: str, seconds: float, tin: int, tout: int, ok: bool, rl: bool,
                prov: str = 'gemini') -> None:
        if self._dir is None:
            return
        path = self._dir / f"usage-{datetime.fromtimestamp(ts).strftime('%Y-%m')}.jsonl"
        row = {'t': round(ts, 3), 'k': kind, 's': round(seconds, 2), 'i': tin, 'o': tout,
               'ok': int(ok), 'rl': int(rl)}
        if prov == 'aliyun':
            row['p'] = 'a'
        try:
            with open(path, 'a', encoding='utf-8') as f:
                f.write(json.dumps(row, ensure_ascii=False) + '\n')
        except OSError as e:
            logger.debug(f"写用量记录失败: {e}")

    # ------------------------------------------------------------------
    # 记账
    # ------------------------------------------------------------------

    def _add(self, ts: float, kind: str, seconds: float, tin: int, tout: int, ok: bool, rl: bool,
             *, remember: bool = True, prov: Optional[str] = None) -> None:
        prov = prov or current_provider()
        day = self._days[prov].setdefault(datetime.fromtimestamp(ts).strftime('%Y-%m-%d'), DayAgg())
        if kind == KIND_SYNC:
            if ok:
                day.sync_ok += 1
                day.sync_sec += seconds
                day.sync_in += tin
                day.sync_out += tout
            else:
                day.sync_fail += 1
                day.sync_rl += int(rl)
        else:
            if ok:
                day.live_ok += 1
                day.live_sec += seconds
            else:
                day.live_fail += 1
        if remember:
            tokens = tin if tin else int(seconds * AUDIO_TOKENS_PER_SECOND)
            self._recent.append(_Recent(ts, kind, tokens, rl, prov))

    def record(self, kind: str, *, audio_seconds: float = 0.0, input_tokens: int = 0, output_tokens: int = 0,
               ok: bool = True, rate_limited: bool = False, retry_after: float = 0.0, error: str = '') -> None:
        """记一次云端请求（同步端点每次 HTTP 尝试一条；Live 每个会话一条）"""
        ts = time.time()
        with self._lock:
            prov = current_provider()
            self._add(ts, kind, audio_seconds, input_tokens, output_tokens, ok, rate_limited, prov=prov)
            self._append(ts, kind, audio_seconds, input_tokens, output_tokens, ok, rate_limited, prov)
            if rate_limited:
                self._rate_limited_until = max(self._rate_limited_until, ts + max(0.0, retry_after))
                self.last_rate_limit = (ts, error[:200])
                self.limit_info = parse_limit(error) or self.limit_info
        bus.emit('usage')

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------

    def window(self, now: Optional[float] = None) -> WindowStats:
        """近 60 秒的用量（同步端点的请求数与 token；被 429 拒绝的请求不算进用量，单独计数）"""
        now = now or time.time()
        with self._lock:
            while self._recent and now - self._recent[0].ts > WINDOW_SECONDS:
                self._recent.popleft()
            stats = WindowStats(rate_limited_until=self._rate_limited_until)
            prov = current_provider()
            for r in self._recent:
                if r.provider != prov:
                    continue
                if r.kind == KIND_LIVE:
                    stats.live_sessions += 1
                elif r.rate_limited:
                    stats.rate_limited += 1
                else:
                    stats.requests += 1
                    stats.input_tokens += r.tokens
            return stats

    def totals(self, since: Optional[date] = None, until: Optional[date] = None) -> Totals:
        """[since, until] 区间（含两端，本地日期）的汇总；都省略则为累计"""
        out = Totals()
        ps, pl = prices_per_minute()
        with self._lock:
            items = list(self._days[current_provider()].items())
        for key, d in items:
            day = date.fromisoformat(key)
            if (since and day < since) or (until and day > until):
                continue
            out.ok += d.sync_ok + d.live_ok
            out.failed += d.sync_fail + d.live_fail
            out.rate_limited += d.sync_rl
            out.audio_seconds += d.sync_sec + d.live_sec
            out.input_tokens += d.sync_in
            out.output_tokens += d.sync_out
            out.cost_usd += d.sync_sec / 60.0 * ps + d.live_sec / 60.0 * pl
        return out

    def today(self) -> Totals:
        return self.totals(date.today(), date.today())

    def this_month(self) -> Totals:
        return self.totals(date.today().replace(day=1))

    def month_projection(self) -> float:
        """按目前日均花费外推的整月费用（「本月预估费用」）"""
        return project_month(self.this_month().cost_usd)

    def daily_minutes(self, days: int = 14) -> List[Tuple[date, float, float]]:
        """最近 days 天，每天 (日期, 同步分钟, Live 分钟)，含没有记录的天"""
        today = date.today()
        with self._lock:
            snapshot = dict(self._days[current_provider()])
        rows = []
        for i in range(days - 1, -1, -1):
            d = today - timedelta(days=i)
            agg = snapshot.get(d.isoformat())
            rows.append((d, (agg.sync_sec / 60.0) if agg else 0.0, (agg.live_sec / 60.0) if agg else 0.0))
        return rows

    def clear(self) -> None:
        """归档原始记录后重置当前服务商的统计；另一个服务商的记录不动。"""
        with self._lock:
            prov = current_provider()
            if self._dir is not None:
                for path in self._dir.glob('usage-*.jsonl'):
                    self._drop_rows(path, prov)
            self._days[prov].clear()
            self._recent = deque(r for r in self._recent if r.provider != prov)
            self._rate_limited_until = 0.0
            self.last_rate_limit = None
            self.limit_info = None
        bus.emit('usage')

    @staticmethod
    def _drop_rows(path: Path, prov: str) -> None:
        """完整 gzip 归档成功后再重置当前计数文件，历史数字仍可追溯。"""
        try:
            keep = []
            with open(path, 'r', encoding='utf-8') as f:
                for line in f:
                    try:
                        row_prov = 'aliyun' if json.loads(line).get('p') == 'a' else 'gemini'
                    except ValueError:
                        keep.append(line)
                        continue
                    if row_prov != prov:
                        keep.append(line if line.endswith('\n') else line + '\n')
            archive_dir = path.parent / 'archive'
            archive_dir.mkdir(exist_ok=True)
            archive = archive_dir / f'{path.stem}-{datetime.now():%Y%m%d-%H%M%S-%f}.jsonl.gz'
            pending = archive.with_suffix('.gz.tmp')
            with path.open('rb') as src, gzip.open(pending, 'xb', compresslevel=9) as dst:
                shutil.copyfileobj(src, dst)
            pending.replace(archive)
            if keep:
                temp = path.with_suffix('.jsonl.tmp')
                temp.write_text(''.join(keep), encoding='utf-8')
                temp.replace(path)
            else:
                path.unlink()
        except OSError as e:
            logger.warning(f"清理用量记录失败 {path.name}: {e}")
            raise


tracker = UsageTracker()
