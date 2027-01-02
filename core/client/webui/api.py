# coding: utf-8
"""
Python <-> WebView2 前端 JSON API 桥接（暴露给 window.pywebview.api）

原则：
1. 纯 JSON 字典入参/出参，严格校验所有路径、分页、提供商与设置项。
2. 绝不向前端或日志返回明文 API Key（仅暴露 configured / masked / env_name）。
3. 复用全部现有后端核心，不重写听写流水线。
"""

from __future__ import annotations

from collections import deque
from datetime import date, datetime
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Deque, Dict, Iterable, List, Optional
import webbrowser

from config_client import ClientConfig as Config, __version__

from .. import logger
from .. import settings as store
from ..gui import autostart, links, theme
from ..gui.controller import ClientController, active_model, compute_status, hotkey_text
from ..gui.log_buffer import LogBuffer
from ..gui.options import (
    ALIYUN_MODELS,
    ARCHIVE_FORMATS,
    BACKENDS,
    BACKEND_KEYS,
    CAPTIONS,
    EXTRA_KEYS,
    LANGUAGE_NAMES,
    MODES,
    PROVIDERS,
    REGIONS,
    SHORTCUT_PRESETS,
    THEMES,
)
from ..gui.win32_utils import get_windows_accent_color
from ..history import HistoryStore, validate_audio_path
from ..stt.env import find_api_key, key_env_name, provider as active_provider, redact
from ..stt.options import LANGUAGE_MAP
from ..usage import aliyun_price_per_second, describe_limit, prices_per_minute, project_month, tracker

STAGE_LABELS = {
    'queued': '等待中',
    'extract': '提取音频…',
    'chunks': '云端转录中',
    'done': '完成',
    'failed': '失败',
}
LEVEL_MAP = {
    'DEBUG': logging.DEBUG,
    'INFO': logging.INFO,
    'WARNING': logging.WARNING,
    'ERROR': logging.ERROR,
}


def mask_api_key(prov: str) -> Dict[str, Any]:
    """返回指定服务商 Key 的脱敏摘要，绝不暴露明文"""
    raw = (find_api_key(prov) or '').strip()
    if not raw:
        masked = ''
    elif len(raw) >= 10:
        masked = f'{raw[:4]}••••{raw[-4:]}'
    else:
        masked = '••••••••'
    return {
        'provider': prov,
        'configured': bool(raw),
        'masked': masked,
        'env_name': key_env_name(prov),
    }


def build_theme_tokens(
    mode: Optional[str] = None,
    *,
    system_dark: Optional[bool] = None,
    accent_hex: Optional[str] = None,
) -> Dict[str, Any]:
    """
    结合用户选择的主题模式、系统深浅色与 Windows DWM 动态强调色，
    输出 100% 满足 WCAG AA 对比度约束的前端 CSS Token 字典。
    """
    raw_mode = str(mode or getattr(Config, 'gui_theme', 'auto') or 'auto').lower()
    sys_dark = theme.system_prefers_dark() if system_dark is None else bool(system_dark)
    sys_accent = get_windows_accent_color() if accent_hex is None else accent_hex

    if raw_mode in ('auto', 'modern'):
        resolved_mode = 'winui3-dark' if sys_dark else 'winui3-light'
    elif raw_mode == 'm3-auto':
        resolved_mode = 'm3-dark' if sys_dark else 'm3-light'
    elif raw_mode in ('winui3-light', 'winui3-dark', 'm3-light', 'm3-dark'):
        resolved_mode = raw_mode
    elif raw_mode == 'dark':
        resolved_mode = 'winui3-dark'
    else:
        resolved_mode = 'winui3-light'

    is_m3 = resolved_mode.startswith('m3-')
    dark = resolved_mode.endswith('-dark')

    if is_m3:
        pal, ui = theme.derive_m3_colors(dark, sys_accent)
        surface = '#23202a' if dark else '#ffffff'
        surface_hover = '#2c2835' if dark else '#f6f0fc'
        surface_pressed = '#1e1b24' if dark else '#ece3f7'
        tokens = {
            'bg': pal.bg,
            'layer': pal.bg,
            'layer_border': ui['outline_variant'],
            'surface': surface,
            'surface_alt': pal.field,
            'surface_hover': surface_hover,
            'surface_pressed': surface_pressed,
            'flyout_bg': surface,
            'field': pal.field,
            'text': pal.text,
            'muted': pal.muted,
            'border': ui['outline_variant'],
            'border_strong': ui['outline'],
            'ctrl_bg': surface,
            'ctrl_hover': surface_hover,
            'ctrl_pressed': surface_pressed,
            'ctrl_border': ui['outline'],
            'ctrl_border_edge': ui['outline'],
            'track': pal.track,
            'accent': ui['primary'],
            'accent_hover': theme._blend(ui['primary'], ui['on_primary'], 0.08),
            'accent_pressed': theme._blend(ui['primary'], ui['on_primary'], 0.14),
            'on_primary': ui['on_primary'],
            'accent2': pal.accent2,
            'tonal': ui['tonal'],
            'on_tonal': ui['on_tonal'],
            'select': pal.select,
            'on_select': pal.on_select,
            'ok': pal.ok,
            'warn': pal.warn,
            'bad': pal.bad,
        }
    else:
        pal, ui = theme.derive_winui3_colors(dark, sys_accent)
        if dark:
            layer = 'rgba(58, 58, 58, 0.30)'
            layer_border = 'rgba(0, 0, 0, 0.22)'
            surface = 'rgba(255, 255, 255, 0.0512)'
            surface_alt = 'rgba(255, 255, 255, 0.0326)'
            surface_hover = 'rgba(255, 255, 255, 0.0605)'
            surface_pressed = 'rgba(255, 255, 255, 0.0419)'
            flyout_bg = '#2c2c2c'
            border = 'rgba(0, 0, 0, 0.16)'
            border_strong = 'rgba(255, 255, 255, 0.08)'
            ctrl_bg = 'rgba(255, 255, 255, 0.0605)'
            ctrl_hover = 'rgba(255, 255, 255, 0.0837)'
            ctrl_pressed = 'rgba(255, 255, 255, 0.0326)'
            ctrl_border = 'rgba(255, 255, 255, 0.07)'
            ctrl_border_edge = 'rgba(255, 255, 255, 0.095)'
        else:
            layer = 'rgba(255, 255, 255, 0.50)'
            layer_border = 'rgba(0, 0, 0, 0.058)'
            surface = 'rgba(255, 255, 255, 0.72)'
            surface_alt = 'rgba(249, 249, 249, 0.65)'
            surface_hover = 'rgba(0, 0, 0, 0.0373)'
            surface_pressed = 'rgba(0, 0, 0, 0.0241)'
            flyout_bg = '#fcfcfc'
            border = 'rgba(0, 0, 0, 0.058)'
            border_strong = 'rgba(0, 0, 0, 0.14)'
            ctrl_bg = 'rgba(255, 255, 255, 0.72)'
            ctrl_hover = 'rgba(249, 249, 249, 0.50)'
            ctrl_pressed = 'rgba(249, 249, 249, 0.30)'
            ctrl_border = 'rgba(0, 0, 0, 0.058)'
            ctrl_border_edge = 'rgba(0, 0, 0, 0.16)'
        tokens = {
            'bg': pal.bg,
            'layer': layer,
            'layer_border': layer_border,
            'surface': surface,
            'surface_alt': surface_alt,
            'surface_hover': surface_hover,
            'surface_pressed': surface_pressed,
            'flyout_bg': flyout_bg,
            'field': pal.field,
            'text': pal.text,
            'muted': pal.muted,
            'border': border,
            'border_strong': border_strong,
            'ctrl_bg': ctrl_bg,
            'ctrl_hover': ctrl_hover,
            'ctrl_pressed': ctrl_pressed,
            'ctrl_border': ctrl_border,
            'ctrl_border_edge': ctrl_border_edge,
            'track': pal.track,
            'accent': ui['accent'],
            'accent_hover': ui['accent_hover'],
            'accent_pressed': ui['accent_pressed'],
            'on_primary': ui['on_primary'],
            'accent2': pal.accent2,
            'tonal': pal.select,
            'on_tonal': pal.on_select,
            'select': pal.select,
            'on_select': pal.on_select,
            'ok': pal.ok,
            'warn': pal.warn,
            'bad': pal.bad,
        }

    return {
        'mode': raw_mode,
        'resolved_mode': resolved_mode,
        'design': 'm3' if is_m3 else 'fluent',
        'dark': dark,
        'system_dark': sys_dark,
        'system_accent': sys_accent or '',
        'tokens': tokens,
    }


def _copy_to_clipboard(text: str) -> bool:
    """线程安全复制到系统剪贴板"""
    try:
        import pyclip
        pyclip.copy(text)
        return True
    except Exception:  # noqa: BLE001
        pass
    try:
        import win32clipboard
        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardText(text, win32clipboard.CF_UNICODETEXT)
        finally:
            win32clipboard.CloseClipboard()
        return True
    except Exception as e:  # noqa: BLE001
        logger.debug(f"写入剪贴板失败: {e}")
        return False


class WebApi:
    """暴露给 WebView2 前端的业务接口层（所有方法均为纯 JSON 契约）"""

    def __init__(
        self,
        base_dir: Path,
        controller: ClientController,
        *,
        log_buffer: Optional[LogBuffer] = None,
        history_store: Optional[HistoryStore] = None,
        host_hooks: Optional[Dict[str, Callable]] = None,
    ) -> None:
        self._base_dir = Path(base_dir).resolve()
        self._controller = controller
        self._log_buffer = log_buffer or LogBuffer()
        self._history_store = history_store
        self._hooks = host_hooks or {}

        self._lock = threading.RLock()
        self._recent_results: Deque[Dict[str, Any]] = deque(maxlen=50)
        self._file_jobs: Dict[str, Dict[str, Any]] = {}
        self._retrying_ids: set[str] = set()
        self._last_error: str = ''
        self._last_notice: Optional[Dict[str, Any]] = None

    # ------------------------------------------------------------------
    # 内部工具（带下划线前缀，pywebview 不会将其暴露给 JS）
    # ------------------------------------------------------------------

    def _store(self) -> HistoryStore:
        if self._history_store is None:
            self._history_store = HistoryStore(self._base_dir)
        return self._history_store

    @property
    def _settings_path(self) -> Path:
        return self._base_dir / store.SETTINGS_FILE

    @property
    def _env_path(self) -> Path:
        return self._base_dir / '.env'

    def _record_result(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        item = {
            'id': f"{payload.get('ts', time.time()):.3f}-{len(self._recent_results)}",
            'ts': float(payload.get('ts') or time.time()),
            'text': str(payload.get('text') or ''),
            'backend': str(payload.get('backend') or ''),
            'fallback': bool(payload.get('fallback', False)),
            'duration': float(payload.get('duration') or 0.0),
            'latency': float(payload.get('latency') or 0.0),
        }
        with self._lock:
            self._recent_results.appendleft(item)
            self._last_error = ''
        return item

    def _record_error(self, message: str) -> str:
        safe = redact(str(message or ''))
        with self._lock:
            self._last_error = safe
        return safe

    def _record_notice(self, message: str, level: str = 'warn') -> Dict[str, Any]:
        item = {'message': redact(str(message or '')), 'level': str(level or 'warn'), 'ts': time.time()}
        with self._lock:
            self._last_notice = item
        return item

    def _record_file_event(
        self,
        file: str,
        stage: str,
        done: int = 0,
        total: int = 0,
        message: str = '',
        outputs: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        key = str(file)
        with self._lock:
            existing = self._file_jobs.get(key) or {
                'path': key,
                'name': Path(key).name,
                'stage': 'queued',
                'stage_label': STAGE_LABELS['queued'],
                'done': 0,
                'total': 0,
                'progress_text': '',
                'result': '',
                'outputs': [],
                'updated_at': time.time(),
            }
            existing['stage'] = stage
            existing['stage_label'] = STAGE_LABELS.get(stage, stage)
            existing['updated_at'] = time.time()
            if stage == 'chunks':
                existing['done'] = int(done or 0)
                existing['total'] = int(total or 0)
                existing['progress_text'] = f'{done}/{total} 块' if total else ''
            elif stage == 'done':
                outs = list(outputs or [])
                existing['outputs'] = outs
                exts = '、'.join(Path(o).suffix.lstrip('.') for o in outs) or '无输出'
                existing['result'] = f'已生成：{exts}'
                existing['progress_text'] = '100%'
            elif stage == 'failed':
                existing['result'] = redact(str(message or '转录失败'))
            else:
                if message:
                    existing['result'] = redact(str(message))
            self._file_jobs[key] = existing
            return dict(existing)

    # ------------------------------------------------------------------
    # Bootstrap & 主题
    # ------------------------------------------------------------------

    def get_bootstrap(self) -> Dict[str, Any]:
        """首屏一次性拉取全部初始数据，切页零闪屏、零逐条重绘"""
        return {
            'version': str(__version__),
            'ui_milestone': '1.1.0',
            'platform': sys.platform,
            'theme': self.get_theme_tokens(),
            'settings': self.get_settings(),
            'overview': self.get_overview(),
            'usage': self.get_usage(),
            'logs': self.get_logs('INFO', 250),
            'files': self.get_file_jobs(),
            'needs_onboarding': not store.has_api_key(),
        }

    def get_theme_tokens(self, mode: Optional[str] = None) -> Dict[str, Any]:
        return build_theme_tokens(mode)

    # ------------------------------------------------------------------
    # 概览与快捷控制
    # ------------------------------------------------------------------

    def get_overview(self) -> Dict[str, Any]:
        snap = self._controller.snapshot()
        level, title, detail = compute_status(snap)
        today = tracker.today()
        month = tracker.this_month()
        total = tracker.totals()
        prov = active_provider()
        with self._lock:
            recent = list(self._recent_results)
            last_error = self._last_error
        return {
            'status': {'level': level, 'title': title, 'detail': detail},
            'started': snap.started,
            'key_ok': snap.key_ok,
            'ready': snap.ready,
            'auth_failed': snap.auth_failed,
            'recording': snap.recording,
            'mic_ok': snap.mic_ok,
            'mic_level': round(float(snap.mic_level), 4),
            'pending': int(snap.pending),
            'provider': prov,
            'backend': snap.backend,
            'model': active_model(snap.backend),
            'hotkeys': snap.hotkeys,
            'conflicts': list(snap.conflicts),
            'last_error': last_error,
            'today': {
                'ok': today.ok,
                'failed': today.failed,
                'audio_seconds': round(today.audio_seconds, 2),
                'cost_usd': round(today.cost_usd, 6),
            },
            'month': {
                'ok': month.ok,
                'audio_seconds': round(month.audio_seconds, 2),
                'cost_usd': round(month.cost_usd, 6),
                'projection_usd': round(project_month(month.cost_usd), 6),
            },
            'total_audio_seconds': round(total.audio_seconds, 2),
            'aliyun_free_seconds': float(getattr(Config, 'aliyun_free_seconds', 0) or 0),
            'monthly_budget_usd': float(getattr(Config, 'monthly_budget_usd', 0) or 0),
            'recent_results': recent,
        }

    def copy_text(self, text: str) -> Dict[str, Any]:
        ok = _copy_to_clipboard(str(text or ''))
        return {'ok': ok}

    def reopen_audio(self) -> Dict[str, Any]:
        self._controller.reopen_audio()
        return {'ok': True}

    def open_diary(self) -> Dict[str, Any]:
        now = datetime.now()
        diary_file = self._base_dir / f'{now:%Y}' / f'{now:%m}' / f'{now:%d}.md'
        target = diary_file if diary_file.is_file() else (
            diary_file.parent if diary_file.parent.is_dir() else self._base_dir
        )
        try:
            os.startfile(str(target))
            return {'ok': True, 'path': str(target)}
        except OSError as e:
            return {'ok': False, 'error': str(e)}

    def open_hotwords(self) -> Dict[str, Any]:
        target = self._base_dir / 'hot.txt'
        try:
            if not target.exists():
                target.write_text('', encoding='utf-8')
            os.startfile(str(target))
            return {'ok': True, 'path': str(target)}
        except OSError as e:
            return {'ok': False, 'error': str(e)}

    def open_data_dir(self) -> Dict[str, Any]:
        try:
            os.startfile(str(self._base_dir))
            return {'ok': True, 'path': str(self._base_dir)}
        except OSError as e:
            return {'ok': False, 'error': str(e)}

    def clear_llm_memory(self) -> Dict[str, Any]:
        app = self._controller.app
        if app is None:
            return {'ok': False, 'error': '客户端尚未启动'}
        tray = getattr(app, 'tray', None)
        clear_fn = getattr(tray, '_clear_memory', None)
        if not callable(clear_fn):
            return {'ok': False, 'error': '当前未启用 LLM 对话记忆'}
        threading.Thread(target=clear_fn, name='WebClearLlmMemory', daemon=True).start()
        return {'ok': True}

    # ------------------------------------------------------------------
    # 历史页
    # ------------------------------------------------------------------

    def query_history(self, query: str = '', page: int = 1, page_size: int = 50) -> Dict[str, Any]:
        q = str(query or '').strip()
        try:
            p = max(1, int(page))
        except (TypeError, ValueError):
            p = 1
        try:
            ps = max(1, min(200, int(page_size)))
        except (TypeError, ValueError):
            ps = 50

        offset = (p - 1) * ps
        total, rows = self._store().search(q, offset=offset, limit=ps)
        with self._lock:
            retrying = set(self._retrying_ids)
        items = []
        for row in rows:
            audio = row.get('audio') or ''
            valid_audio = validate_audio_path(audio) is not None
            items.append({
                'id': row['id'],
                'task_id': row.get('task_id') or '',
                'ts': float(row.get('ts') or 0.0),
                'text': row.get('text') or '',
                'raw_text': row.get('raw_text') or '',
                'output_text': row.get('output_text') or '',
                'audio': audio if valid_audio else '',
                'has_audio': valid_audio,
                'status': row.get('status') or 'ok',
                'backend': row.get('backend') or '',
                'duration': float(row.get('duration') or 0.0),
                'retrying': row['id'] in retrying,
            })
        return {
            'ok': True,
            'query': q,
            'page': p,
            'page_size': ps,
            'total': int(total),
            'items': items,
        }

    def open_audio_file(self, path: str) -> Dict[str, Any]:
        resolved = validate_audio_path(path)
        if resolved is None:
            return {'ok': False, 'error': '录音文件不存在或不在允许的音频格式白名单中'}
        try:
            os.startfile(str(resolved))
            return {'ok': True}
        except OSError as e:
            return {'ok': False, 'error': str(e)}

    def retry_history_record(self, record_id: str, force_silence: bool = False) -> Dict[str, Any]:
        rid = str(record_id or '').strip()
        if not rid:
            return {'ok': False, 'status': 'error', 'message': '缺少记录 ID'}

        row = self._store().get(rid)
        if row is None:
            return {'ok': False, 'status': 'error', 'message': '未找到该历史记录'}

        resolved = validate_audio_path(row.get('audio'))
        if resolved is None:
            return {'ok': False, 'status': 'error', 'message': '该记录没有合法的本地录音文件'}

        with self._lock:
            if rid in self._retrying_ids:
                return {'ok': False, 'status': 'busy', 'message': '该记录正在重新识别中，请稍候'}
            self._retrying_ids.add(rid)

        done_ev = threading.Event()
        holder: Dict[str, Any] = {}

        def _on_done(result) -> None:
            holder['result'] = result
            done_ev.set()

        try:
            started = self._controller.retry_history_record(
                rid,
                resolved,
                store=self._store(),
                force_silent=bool(force_silence),
                on_done=_on_done,
            )
            if not started and not done_ev.is_set():
                return {'ok': False, 'status': 'error', 'message': '客户端尚未就绪'}
            if not done_ev.wait(120.0):
                return {'ok': False, 'status': 'error', 'message': '重新识别超时，请稍后重试'}
            res = holder.get('result')
            if res is None:
                return {'ok': False, 'status': 'error', 'message': '未收到识别结果'}
            if res.status == 'ok' and res.text:
                _copy_to_clipboard(res.text)
            return {
                'ok': res.status == 'ok',
                'status': res.status,
                'record_id': res.record_id,
                'text': res.text,
                'raw_text': res.raw_text,
                'duration': round(float(res.duration or 0.0), 2),
                'backend': res.backend,
                'message': res.message,
                'record': res.record,
            }
        finally:
            with self._lock:
                self._retrying_ids.discard(rid)

    # ------------------------------------------------------------------
    # 额度页
    # ------------------------------------------------------------------

    def get_usage(self) -> Dict[str, Any]:
        prov = active_provider()
        today = tracker.today()
        month = tracker.this_month()
        total = tracker.totals()
        win = tracker.window()
        ps, pl = prices_per_minute()
        daily = [
            {
                'iso': d.isoformat(),
                'label': d.strftime('%m-%d'),
                'sync_min': round(sync_m, 3),
                'live_min': round(live_m, 3),
            }
            for d, sync_m, live_m in tracker.daily_minutes(14)
        ]
        last_rl = tracker.last_rate_limit
        return {
            'provider': prov,
            'model': active_model(str(Config.stt_backend).lower()),
            'region': str(getattr(Config, 'aliyun_region', 'sg') or 'sg'),
            'price_per_second': aliyun_price_per_second() if prov == 'aliyun' else round(ps / 60.0, 6),
            'price_per_minute_sync': round(ps, 6),
            'price_per_minute_live': round(pl, 6),
            'today': {
                'ok': today.ok,
                'failed': today.failed,
                'rate_limited': today.rate_limited,
                'audio_seconds': round(today.audio_seconds, 2),
                'input_tokens': today.input_tokens,
                'cost_usd': round(today.cost_usd, 6),
            },
            'month': {
                'ok': month.ok,
                'failed': month.failed,
                'rate_limited': month.rate_limited,
                'audio_seconds': round(month.audio_seconds, 2),
                'input_tokens': month.input_tokens,
                'cost_usd': round(month.cost_usd, 6),
                'projection_usd': round(project_month(month.cost_usd), 6),
            },
            'total': {
                'ok': total.ok,
                'failed': total.failed,
                'rate_limited': total.rate_limited,
                'audio_seconds': round(total.audio_seconds, 2),
                'input_tokens': total.input_tokens,
                'cost_usd': round(total.cost_usd, 6),
            },
            'window': {
                'requests': win.requests,
                'input_tokens': win.input_tokens,
                'rate_limited': win.rate_limited,
                'live_sessions': win.live_sessions,
                'cooldown': round(win.cooldown(), 1),
                'last_rate_limit_ts': last_rl[0] if last_rl else 0.0,
                'limit_text': describe_limit(tracker.limit_info) if tracker.limit_info else '',
            },
            'limits': {
                'quota_rpm': int(getattr(Config, 'quota_rpm', 10) or 10),
                'quota_tpm': int(getattr(Config, 'quota_tpm', 10000) or 10000),
                'aliyun_free_seconds': float(getattr(Config, 'aliyun_free_seconds', 0) or 0),
                'monthly_budget_usd': float(getattr(Config, 'monthly_budget_usd', 0) or 0),
            },
            'daily_14': daily,
            'console_url': links.console_url(prov, str(getattr(Config, 'aliyun_region', 'sg') or 'sg')),
            'key_url': links.key_page_url(prov, str(getattr(Config, 'aliyun_region', 'sg') or 'sg')),
        }

    def clear_usage(self) -> Dict[str, Any]:
        try:
            tracker.clear()
            return {'ok': True, 'usage': self.get_usage()}
        except OSError as e:
            return {'ok': False, 'error': str(e)}

    def open_console_url(self, provider: Optional[str] = None, region: Optional[str] = None) -> Dict[str, Any]:
        prov = str(provider or active_provider()).lower()
        reg = str(region or getattr(Config, 'aliyun_region', 'sg') or 'sg').lower()
        url = links.console_url(prov, reg)
        webbrowser.open(url)
        return {'ok': True, 'url': url}

    def open_key_url(self, provider: Optional[str] = None, region: Optional[str] = None) -> Dict[str, Any]:
        prov = str(provider or active_provider()).lower()
        reg = str(region or getattr(Config, 'aliyun_region', 'sg') or 'sg').lower()
        url = links.key_page_url(prov, reg)
        webbrowser.open(url)
        return {'ok': True, 'url': url}

    # ------------------------------------------------------------------
    # 文件转录页
    # ------------------------------------------------------------------

    def get_file_jobs(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(v) for v in self._file_jobs.values()]

    def pick_media_files(self) -> Dict[str, Any]:
        picker = self._hooks.get('pick_media_files')
        if not callable(picker):
            return {'ok': False, 'paths': [], 'error': '当前宿主未提供文件选择对话框'}
        try:
            paths = list(picker() or [])
            return {'ok': True, 'paths': [str(p) for p in paths]}
        except Exception as e:  # noqa: BLE001
            return {'ok': False, 'paths': [], 'error': str(e)}

    def start_file_transcribe(self, paths: List[str]) -> Dict[str, Any]:
        valid = [Path(p) for p in (paths or []) if p and Path(p).is_file()]
        if not valid:
            return {'ok': False, 'error': '没有有效的本地文件可转录', 'jobs': self.get_file_jobs()}
        for f in valid:
            self._record_file_event(str(f), 'queued')
        submitted = self._controller.submit_files(valid)
        if not submitted:
            for f in valid:
                self._record_file_event(str(f), 'failed', message='客户端尚未启动，请稍后再试')
            return {'ok': False, 'error': '客户端尚未启动，请稍后再试', 'jobs': self.get_file_jobs()}
        return {'ok': True, 'count': len(valid), 'jobs': self.get_file_jobs()}

    def clear_finished_files(self) -> Dict[str, Any]:
        with self._lock:
            for k in [k for k, v in self._file_jobs.items() if v.get('stage') in ('done', 'failed')]:
                self._file_jobs.pop(k, None)
        return {'ok': True, 'jobs': self.get_file_jobs()}

    def reveal_in_explorer(self, path: str) -> Dict[str, Any]:
        raw = str(path or '').strip()
        if not raw:
            return {'ok': False, 'error': '路径为空'}
        target = Path(raw)
        with self._lock:
            job = self._file_jobs.get(raw)
            if job and job.get('outputs'):
                first_out = Path(job['outputs'][0])
                if first_out.exists():
                    target = first_out
        if not target.exists():
            return {'ok': False, 'error': '文件不存在'}
        try:
            subprocess.Popen(['explorer', '/select,', os.path.normpath(str(target))])
            return {'ok': True}
        except OSError as e:
            return {'ok': False, 'error': str(e)}

    # ------------------------------------------------------------------
    # 设置页
    # ------------------------------------------------------------------

    def get_settings(self) -> Dict[str, Any]:
        cur = store.current()
        return {
            'values': cur,
            'autostart': autostart.is_enabled(),
            'keys': {
                'aliyun': mask_api_key('aliyun'),
                'gemini': mask_api_key('gemini'),
            },
            'options': {
                'providers': [{'value': k, 'label': v} for k, v in PROVIDERS.items()],
                'aliyun_models': list(ALIYUN_MODELS),
                'regions': [{'value': k, 'label': v} for k, v in REGIONS.items()],
                'backends': [{'value': k, 'label': v} for k, v in BACKENDS.items()],
                'captions': [{'value': k, 'label': v} for k, v in CAPTIONS.items()],
                'themes': [{'value': k, 'label': v} for k, v in THEMES.items()],
                'modes': [{'value': k, 'label': v} for k, v in MODES.items()],
                'archive_formats': [{'value': k, 'label': v} for k, v in ARCHIVE_FORMATS.items()],
                'languages': [{'value': k, 'label': LANGUAGE_NAMES.get(k, k)} for k in LANGUAGE_MAP],
                'shortcut_presets': [
                    {'key': key, 'type': kind, 'label': label}
                    for key, kind, label in SHORTCUT_PRESETS
                ],
                'extra_keys': [{'label': label, 'value': val or ''} for label, val in EXTRA_KEYS.items()],
            },
        }

    def save_settings(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(patch, dict):
            return {'ok': False, 'error': '设置参数必须是对象'}
        values = dict(patch)
        autostart_req = values.pop('autostart', None)

        if 'aliyun_model' in values and not str(values['aliyun_model'] or '').strip():
            return {'ok': False, 'error': '请填写阿里云的模型 ID，例如 fun-asr-realtime'}
        if 'shortcuts' in values:
            sc = values['shortcuts']
            if not isinstance(sc, list) or not any(isinstance(e, dict) and e.get('enabled', True) for e in sc):
                return {'ok': False, 'error': '至少要保留一个启用的快捷键'}

        before_backend = tuple(getattr(Config, k, None) for k in BACKEND_KEYS)
        before_theme = getattr(Config, 'gui_theme', 'auto')
        before_shortcuts = [dict(e) for e in getattr(Config, 'shortcuts', [])]
        before_mic_on_demand = bool(getattr(Config, 'mic_on_demand', False))

        try:
            applied = store.save(self._settings_path, values)
        except OSError as e:
            return {'ok': False, 'error': f'保存失败：{e}'}

        rejected = [k for k in values if k in store.KEYS and k not in applied]
        if rejected:
            return {'ok': False, 'error': '存在不合法的设置项：' + '、'.join(rejected)}

        warning = ''
        if autostart_req is not None:
            try:
                autostart.set_enabled(bool(autostart_req))
            except OSError as e:
                logger.warning(f"设置开机自启失败: {e}")
                warning = f'其余设置已生效，但设置开机自启失败：{e}'

        if tuple(getattr(Config, k, None) for k in BACKEND_KEYS) != before_backend:
            self._controller.reload_stt()
        if list(getattr(Config, 'shortcuts', [])) != before_shortcuts:
            self._controller.reload_shortcuts()
        if bool(getattr(Config, 'mic_on_demand', False)) != before_mic_on_demand:
            self._controller.reopen_audio()

        tokens = self.get_theme_tokens()
        if getattr(Config, 'gui_theme', 'auto') != before_theme:
            on_theme = self._hooks.get('on_theme_changed')
            if callable(on_theme):
                on_theme(tokens)

        return {
            'ok': True,
            'applied': applied,
            'warning': warning,
            'settings': self.get_settings(),
            'theme': tokens,
        }

    def set_api_key(self, provider: str, key: str) -> Dict[str, Any]:
        prov = str(provider or active_provider()).lower()
        if prov not in ('aliyun', 'gemini'):
            return {'ok': False, 'error': f'不支持的识别服务：{prov}'}
        try:
            store.set_api_key(self._env_path, str(key or ''), prov)
        except (ValueError, OSError) as e:
            return {'ok': False, 'error': str(e)}
        if prov == active_provider():
            self._controller.reload_stt()
        return {
            'ok': True,
            'key_status': mask_api_key(prov),
            'active_provider': active_provider(),
        }

    def test_connection(self) -> Dict[str, Any]:
        prov = active_provider()
        if not store.has_api_key(prov):
            return {'ok': False, 'message': '请先配置当前识别服务的 API Key'}
        done_ev = threading.Event()
        result = {'ok': False, 'message': '测试超时'}

        def _cb(ok: bool, msg: str) -> None:
            result['ok'] = bool(ok)
            result['message'] = '连接正常，Key 有效' if ok else redact(str(msg or '连接失败'))
            done_ev.set()

        self._controller.test_connection(_cb)
        done_ev.wait(20.0)
        return result

    # ------------------------------------------------------------------
    # 日志页
    # ------------------------------------------------------------------

    def get_logs(self, level: str = 'INFO', limit: int = 300) -> Dict[str, Any]:
        min_level = LEVEL_MAP.get(str(level or 'INFO').upper(), logging.INFO)
        try:
            lim = max(1, min(2000, int(limit)))
        except (TypeError, ValueError):
            lim = 300
        rows = [
            {
                'levelno': int(lvl),
                'level': logging.getLevelName(lvl),
                'text': text,
            }
            for lvl, text in list(self._log_buffer.records)
            if lvl >= min_level
        ][-lim:]
        return {'ok': True, 'level': str(level or 'INFO').upper(), 'items': rows}

    def clear_logs(self) -> Dict[str, Any]:
        self._log_buffer.records.clear()
        return {'ok': True}

    def open_logs_dir(self) -> Dict[str, Any]:
        folder = self._base_dir / 'logs'
        try:
            folder.mkdir(exist_ok=True)
            os.startfile(str(folder))
            return {'ok': True, 'path': str(folder)}
        except OSError as e:
            return {'ok': False, 'error': str(e)}

    # ------------------------------------------------------------------
    # 窗口控制
    # ------------------------------------------------------------------

    def win_minimize(self) -> Dict[str, Any]:
        fn = self._hooks.get('win_minimize')
        if callable(fn):
            fn()
        return {'ok': True}

    def win_toggle_maximize(self) -> Dict[str, Any]:
        fn = self._hooks.get('win_toggle_maximize')
        if callable(fn):
            fn()
        return {'ok': True}

    def win_close(self) -> Dict[str, Any]:
        fn = self._hooks.get('win_close')
        if callable(fn):
            fn()
        return {'ok': True}

    def quit_app(self) -> Dict[str, Any]:
        fn = self._hooks.get('quit_app')
        if callable(fn):
            fn()
        return {'ok': True}
