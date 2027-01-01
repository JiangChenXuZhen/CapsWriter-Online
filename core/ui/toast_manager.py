# coding: utf-8
"""
无边框 WebView2 Markdown Toast 消息管理器（零 Tkinter 依赖）

特性：
1. 保持与旧版完全兼容的 ToastMessage / ToastMessageManager 契约（add_message、
   wait_for_window、update_toast、finish_toast、close_toast、stop_callback）。
2. 复用进程内已运行的 pywebview EdgeChromium 主循环创建无边框置顶弹窗
   （frameless=True, on_top=True, easy_drag=True），杜绝双 Tk 跨线程崩溃。
3. 内置严格 HTML 白名单清洗器，Markdown 渲染流式输出并免疫恶意脚本/事件注入。
4. 支持完成后倒计时自动关闭、鼠标悬停暂停倒计时、点击复制与关闭即刻触发 stop_callback。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import html
from html.parser import HTMLParser
import json
from queue import Empty, Queue
import threading
import time
from typing import Any, Callable, Dict, List, Literal, Optional, Protocol, Union
import uuid

from .toast_constants import DEFAULT_DURATION_MS, DEFAULT_INITIAL_WIDTH
from .toast_logger import get_toast_logger

logger = get_toast_logger(__name__)

# 允许在 Markdown Toast 中渲染的安全 HTML 标签与属性白名单
_ALLOWED_TAGS = frozenset({
    'p', 'br', 'strong', 'b', 'em', 'i', 'code', 'pre', 'blockquote',
    'ul', 'ol', 'li', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'hr',
    'table', 'thead', 'tbody', 'tr', 'th', 'td', 'a', 'span', 'del',
})
_VOID_TAGS = frozenset({'br', 'hr'})
_DROP_CONTENT_TAGS = frozenset({'script', 'style', 'iframe', 'object', 'embed', 'svg', 'math'})


class _SafeHtmlSanitizer(HTMLParser):
    """基于标准库 HTMLParser 的零依赖严格白名单清洗器，防止 LLM 输出注入脚本"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._out: List[str] = []
        self._drop_depth = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        t = tag.lower()
        if t in _DROP_CONTENT_TAGS:
            self._drop_depth += 1
            return
        if self._drop_depth > 0 or t not in _ALLOWED_TAGS:
            return
        safe_attrs: List[str] = []
        if t == 'a':
            for k, v in attrs:
                if k.lower() == 'href' and v:
                    href = v.strip()
                    if href.startswith(('http://', 'https://')):
                        safe_attrs.append(f'href="{html.escape(href, quote=True)}"')
                        safe_attrs.append('target="_blank"')
                        safe_attrs.append('rel="noopener noreferrer"')
        attr_str = (' ' + ' '.join(safe_attrs)) if safe_attrs else ''
        self._out.append(f'<{t}{attr_str}>')

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _DROP_CONTENT_TAGS:
            if self._drop_depth > 0:
                self._drop_depth -= 1
            return
        if self._drop_depth > 0 or t not in _ALLOWED_TAGS or t in _VOID_TAGS:
            return
        self._out.append(f'</{t}>')

    def handle_data(self, data: str) -> None:
        if self._drop_depth == 0:
            self._out.append(html.escape(data, quote=False))

    def result(self) -> str:
        return ''.join(self._out)


def sanitize_html(raw_html: str) -> str:
    parser = _SafeHtmlSanitizer()
    parser.feed(raw_html or '')
    parser.close()
    return parser.result()


def render_toast_html(text: str, *, markdown_enabled: bool = True) -> str:
    """将纯文本或 Markdown 转换为经过白名单清洗的安全 HTML 片段"""
    body = str(text or '')
    if not markdown_enabled:
        return f'<div class="plain">{html.escape(body, quote=False)}</div>'
    try:
        import markdown as md_lib
        rendered = md_lib.markdown(
            body,
            extensions=['fenced_code', 'tables', 'nl2br', 'sane_lists'],
        )
        return sanitize_html(rendered)
    except Exception:  # noqa: BLE001
        return f'<div class="plain">{html.escape(body, quote=False)}</div>'


def _safe_css_color(value: str, fallback: str) -> str:
    val = str(value or '').strip()
    if not val:
        return fallback
    if all(ch.isalnum() or ch in '#(),. %-' for ch in val) and len(val) <= 40:
        return val
    return fallback


def _safe_font_family(value: str) -> str:
    val = str(value or '').strip()
    if not val:
        return '"Microsoft YaHei UI", "Segoe UI Variable", "Segoe UI", sans-serif'
    cleaned = ''.join(ch for ch in val if ch.isalnum() or ch in ' -_,')
    if not cleaned:
        return '"Microsoft YaHei UI", "Segoe UI Variable", "Segoe UI", sans-serif'
    return f'"{cleaned}", "Microsoft YaHei UI", "Segoe UI", sans-serif'


def build_toast_document(msg: ToastMessage) -> str:
    """构建无边框 WebView2 Markdown Toast 的独立离线 HTML 文档"""
    bg = _safe_css_color(msg.bg, '#1e293b')
    fg = _safe_css_color(msg.fg, '#f8fafc')
    font_size = max(11, min(32, int(msg.font_size or 14)))
    font_family = _safe_font_family(msg.font_family)
    initial_html = render_toast_html(msg.text, markdown_enabled=bool(msg.markdown))
    duration_ms = max(0, int(msg.duration or 0))
    streaming_js = 'true' if msg.streaming else 'false'

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<style>
  * {{ box-sizing: border-box; }}
  html, body {{
    margin: 0; padding: 0; width: 100%; height: 100%;
    background: {bg}; color: {fg};
    font-family: {font_family}; font-size: {font_size}px; line-height: 1.55;
    overflow: hidden; user-select: text;
  }}
  .shell {{
    display: flex; flex-direction: column; height: 100vh;
    border: 1px solid rgba(255,255,255,0.16);
  }}
  .bar {{
    display: flex; align-items: center; justify-content: space-between;
    padding: 6px 10px 6px 12px; background: rgba(0,0,0,0.18);
    border-bottom: 1px solid rgba(255,255,255,0.10);
    user-select: none; flex-shrink: 0;
  }}
  .title {{
    display: flex; align-items: center; gap: 8px;
    font-size: 12px; font-weight: 600; opacity: 0.92;
  }}
  .dot {{
    width: 8px; height: 8px; border-radius: 999px; background: #38bdf8;
    animation: pulse 1.1s ease-in-out infinite;
  }}
  .dot.done {{ background: #4ade80; animation: none; }}
  @keyframes pulse {{ 0%, 100% {{ opacity: 1; }} 50% {{ opacity: 0.35; }} }}
  .actions {{ display: flex; align-items: center; gap: 6px; }}
  .btn {{
    appearance: none; border: 1px solid rgba(255,255,255,0.22);
    background: rgba(255,255,255,0.08); color: {fg};
    border-radius: 5px; padding: 2px 8px; font-size: 12px; cursor: pointer;
  }}
  .btn:hover {{ background: rgba(255,255,255,0.18); }}
  .content {{
    flex: 1; overflow-y: auto; padding: 12px 16px; word-break: break-word;
  }}
  .content::-webkit-scrollbar {{ width: 6px; }}
  .content::-webkit-scrollbar-thumb {{ background: rgba(255,255,255,0.28); border-radius: 3px; }}
  .plain {{ white-space: pre-wrap; }}
  .content p {{ margin: 0 0 8px; }}
  .content p:last-child {{ margin-bottom: 0; }}
  .content pre {{
    background: rgba(0,0,0,0.28); padding: 8px 10px; border-radius: 6px;
    overflow-x: auto; font-family: Consolas, monospace; font-size: 0.9em;
  }}
  .content code {{
    background: rgba(0,0,0,0.24); padding: 1px 4px; border-radius: 4px;
    font-family: Consolas, monospace; font-size: 0.92em;
  }}
  .content pre code {{ background: transparent; padding: 0; }}
  .content blockquote {{
    margin: 6px 0; padding: 4px 10px; border-left: 3px solid rgba(255,255,255,0.45);
    background: rgba(0,0,0,0.14);
  }}
  .content table {{ border-collapse: collapse; width: 100%; margin: 6px 0; }}
  .content th, .content td {{ border: 1px solid rgba(255,255,255,0.22); padding: 4px 8px; }}
  .progress {{
    height: 3px; width: 100%; background: rgba(255,255,255,0.12); flex-shrink: 0;
  }}
  .progress-bar {{
    height: 100%; width: 100%; background: rgba(255,255,255,0.68);
    transform-origin: left center; transition: transform 0.1s linear;
  }}
</style>
</head>
<body>
<div class="shell" id="shell">
  <div class="bar pywebview-drag-region">
    <div class="title">
      <span class="dot{' ' if msg.streaming else ' done'}" id="dot"></span>
      <span id="statusText">{'正在生成…' if msg.streaming else '提示'}</span>
    </div>
    <div class="actions">
      <button class="btn" id="copyBtn" type="button">复制</button>
      <button class="btn" id="closeBtn" type="button" aria-label="关闭">×</button>
    </div>
  </div>
  <div class="content" id="content">{initial_html}</div>
  <div class="progress"><div class="progress-bar" id="pbar"></div></div>
</div>
<script>
(function() {{
  const shell = document.getElementById('shell');
  const content = document.getElementById('content');
  const dot = document.getElementById('dot');
  const statusText = document.getElementById('statusText');
  const pbar = document.getElementById('pbar');
  const copyBtn = document.getElementById('copyBtn');
  const closeBtn = document.getElementById('closeBtn');

  let streaming = {streaming_js};
  let hovered = false;
  let remainingMs = {duration_ms};
  let totalMs = {duration_ms};
  let timer = null;
  let lastTick = 0;

  function stopTimer() {{
    if (timer) {{ clearInterval(timer); timer = null; }}
  }}

  function startCountdown(ms) {{
    stopTimer();
    totalMs = Math.max(0, ms || 0);
    remainingMs = totalMs;
    if (totalMs <= 0) return;
    lastTick = performance.now();
    timer = setInterval(() => {{
      const now = performance.now();
      if (!hovered) {{
        remainingMs = Math.max(0, remainingMs - (now - lastTick));
        pbar.style.transform = 'scaleX(' + (remainingMs / totalMs).toFixed(4) + ')';
        if (remainingMs <= 0) {{
          stopTimer();
          window.pywebview && window.pywebview.api && window.pywebview.api.close_window(true);
        }}
      }}
      lastTick = now;
    }}, 80);
  }}

  shell.addEventListener('mouseenter', () => {{ hovered = true; }});
  shell.addEventListener('mouseleave', () => {{ hovered = false; lastTick = performance.now(); }});

  copyBtn.addEventListener('click', () => {{
    window.pywebview && window.pywebview.api && window.pywebview.api.copy_text();
    copyBtn.textContent = '已复制';
    setTimeout(() => {{ copyBtn.textContent = '复制'; }}, 1200);
  }});
  closeBtn.addEventListener('click', () => {{
    stopTimer();
    window.pywebview && window.pywebview.api && window.pywebview.api.close_window(false);
  }});
  window.addEventListener('keydown', (e) => {{
    if (e.key === 'Escape') {{
      stopTimer();
      window.pywebview && window.pywebview.api && window.pywebview.api.close_window(false);
    }}
  }});
  window.addEventListener('contextmenu', (e) => e.preventDefault());

  window.__cwToastUpdate = function(safeHtml) {{
    content.innerHTML = safeHtml;
    content.scrollTop = content.scrollHeight;
  }};
  window.__cwToastFinish = function(ms) {{
    streaming = false;
    dot.classList.add('done');
    statusText.textContent = '已完成';
    startCountdown(ms);
  }};

  if (!streaming && totalMs > 0) {{
    startCountdown(totalMs);
  }}
}})();
</script>
</body>
</html>
"""


@dataclass
class ToastMessage:
    """Toast 消息配置数据类"""
    text: str
    font_size: int = 14
    font_family: str = ''
    bg: str = '#075077'
    fg: str = 'white'
    duration: int = DEFAULT_DURATION_MS
    initial_width: Union[float, int] = DEFAULT_INITIAL_WIDTH
    initial_height: int = 0
    streaming: bool = False
    window_type: Literal['text', 'label'] = 'text'
    stop_callback: Optional[Callable[[], None]] = None
    markdown: bool = False
    editable: bool = False


class ToastWindowHandle(Protocol):
    streaming: bool
    def update_text(self, text: str) -> None: ...
    def finish(self) -> None: ...
    def close(self, *, user_initiated: bool = False) -> None: ...
    def is_alive(self) -> bool: ...


def _screen_size() -> tuple[int, int]:
    try:
        import ctypes
        u = ctypes.windll.user32
        return int(u.GetSystemMetrics(0) or 1920), int(u.GetSystemMetrics(1) or 1080)
    except Exception:  # noqa: BLE001
        return 1920, 1080


def _resolve_dimensions(msg: ToastMessage) -> tuple[int, int, int, int]:
    sw, sh = _screen_size()
    if isinstance(msg.initial_width, float) and 0 < msg.initial_width <= 1.0:
        w = int(sw * msg.initial_width)
    else:
        w = int(msg.initial_width or 600)
    w = max(320, min(int(sw * 0.85), w))
    h = int(msg.initial_height or 0)
    if h <= 0:
        h = 340 if msg.streaming else 180
    h = max(110, min(int(sh * 0.72), h))
    x = max(20, (sw - w) // 2)
    y = max(40, int(sh * 0.14))
    return w, h, x, y


def _copy_clipboard(text: str) -> None:
    try:
        import pyclip
        pyclip.copy(text)
    except Exception:  # noqa: BLE001
        pass


class _ToastJsApi:
    """暴露给 Toast WebView2 弹窗内部的精简 JS API"""

    def __init__(self, owner: WebViewToastWindow) -> None:
        self._owner = owner

    def copy_text(self) -> bool:
        _copy_clipboard(self._owner.text)
        return True

    def close_window(self, auto: bool = False) -> bool:
        self._owner.close(user_initiated=not bool(auto))
        return True


class WebViewToastWindow:
    """无边框置顶 WebView2 Markdown Toast 窗口"""

    def __init__(self, msg: ToastMessage, *, on_closed: Optional[Callable[[], None]] = None) -> None:
        import webview

        self.msg = msg
        self.text = str(msg.text or '')
        self.streaming = bool(msg.streaming)
        self._markdown = bool(msg.markdown)
        self._duration = int(msg.duration or DEFAULT_DURATION_MS)
        self._stop_callback = msg.stop_callback
        self._on_closed = on_closed
        self._finished = not self.streaming
        self._alive = True
        self._stop_fired = False
        self._lock = threading.Lock()
        self._window = None

        w, h, x, y = _resolve_dimensions(msg)
        html_doc = build_toast_document(msg)
        js_api = _ToastJsApi(self)

        # 仅当主窗口 pywebview 事件循环已在运行（webview.windows 非空）时直接创建子窗口；
        # 若在 --no-gui 控制台模式下无活跃 GUI 循环，则记录日志并安全降级，避免阻塞或崩溃。
        if not getattr(webview, 'windows', None):
            logger.info(f"[Toast 控制台回退] {self.text or '(流式输出)'}")
            self._window = None
            return

        win = webview.create_window(
            title='CapsWriter AI Toast',
            html=html_doc,
            js_api=js_api,
            width=w,
            height=h,
            x=x,
            y=y,
            frameless=True,
            easy_drag=True,
            on_top=True,
            background_color=_safe_css_color(msg.bg, '#1e293b'),
            text_select=True,
        )
        win.events.closed += self._handle_native_closed
        self._window = win

    def _fire_stop_once(self) -> None:
        cb = None
        with self._lock:
            if not self._stop_fired and not self._finished and self._stop_callback is not None:
                self._stop_fired = True
                cb = self._stop_callback
        if cb is not None:
            try:
                cb()
            except Exception as e:  # noqa: BLE001
                logger.warning(f"Toast stop_callback 执行出错: {e}")

    def _handle_native_closed(self) -> None:
        with self._lock:
            was_alive = self._alive
            self._alive = False
            self._window = None
        if was_alive:
            self._fire_stop_once()
            if self._on_closed is not None:
                self._on_closed()

    def is_alive(self) -> bool:
        with self._lock:
            return self._alive

    def update_text(self, new_text: str) -> None:
        with self._lock:
            if not self._alive:
                return
            self.text = str(new_text or '')
            win = self._window
        if win is None:
            return
        safe_html = render_toast_html(self.text, markdown_enabled=self._markdown)
        try:
            win.evaluate_js(f'window.__cwToastUpdate && window.__cwToastUpdate({json.dumps(safe_html, ensure_ascii=False)})')
        except Exception:  # noqa: BLE001
            pass

    def finish(self) -> None:
        with self._lock:
            if not self._alive:
                return
            self._finished = True
            self.streaming = False
            win = self._window
            dur = self._duration
        if win is None:
            return
        try:
            win.evaluate_js(f'window.__cwToastFinish && window.__cwToastFinish({int(dur)})')
        except Exception:  # noqa: BLE001
            pass

    def close(self, *, user_initiated: bool = False) -> None:
        with self._lock:
            if not self._alive:
                return
            self._alive = False
            win, self._window = self._window, None
        if user_initiated:
            self._fire_stop_once()
        if win is not None:
            try:
                win.destroy()
            except Exception:  # noqa: BLE001
                pass
        if self._on_closed is not None:
            self._on_closed()


class ToastMessageManager:
    """
    Toast 消息管理器（线程安全单例，零 Tkinter 依赖）

    使用单一后台工作线程串行处理创建、合并流式更新、完成倒计时与关闭指令，
    支持通过 set_window_factory() 注入测试替身以便离线自动化验证。
    """

    _instance: Optional[ToastMessageManager] = None
    _lock = threading.Lock()
    _window_factory: Optional[Callable[[ToastMessage, Callable[[], None]], ToastWindowHandle]] = None

    @classmethod
    def set_window_factory(
        cls,
        factory: Optional[Callable[[ToastMessage, Callable[[], None]], ToastWindowHandle]],
    ) -> None:
        """注入自定义窗口工厂（None 恢复默认 WebViewToastWindow），便于单元测试"""
        with cls._lock:
            cls._window_factory = factory

    @classmethod
    def use_root(cls, _root: Any = None) -> None:
        """历史兼容空方法：WebView2 架构不再需要共享 Tk 根窗口"""
        cls()

    @classmethod
    def release_root(cls) -> None:
        """退出时关闭所有活动 Toast 并重置单例"""
        with cls._lock:
            inst = cls._instance
            cls._instance = None
        if inst is not None:
            inst.shutdown()

    def __new__(cls) -> ToastMessageManager:
        with cls._lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._initialized = False
            return cls._instance

    def __init__(self) -> None:
        if self._initialized:
            return
        self._initialized = True
        self.message_queue: Queue[Any] = Queue()
        self.is_running = True
        self._state_lock = threading.Lock()
        self._windows_by_id: Dict[str, Any] = {}
        self._ready_events: Dict[str, threading.Event] = {}

        self.manager_thread = threading.Thread(
            target=self._worker_loop,
            daemon=True,
            name='ToastManagerThread',
        )
        self.manager_thread.start()

    def _create_window(self, msg: ToastMessage) -> None:
        msg_id = getattr(msg, '_id', 'unknown')
        try:
            factory = ToastMessageManager._window_factory
            on_closed = lambda mid=msg_id: self._remove_window_id(mid)
            if factory is not None:
                win = factory(msg, on_closed)
            else:
                win = WebViewToastWindow(msg, on_closed=on_closed)
            setattr(win, '_msg_id', msg_id)
            with self._state_lock:
                self._windows_by_id[msg_id] = win
        except Exception as e:  # noqa: BLE001
            logger.warning(f"创建 Toast 窗口失败: {e}")
        finally:
            with self._state_lock:
                ev = self._ready_events.get(msg_id)
                if ev is not None:
                    ev.set()

    def _remove_window_id(self, msg_id: str) -> None:
        with self._state_lock:
            self._windows_by_id.pop(msg_id, None)
            ev = self._ready_events.pop(msg_id, None)
            if ev is not None:
                ev.set()

    def _worker_loop(self) -> None:
        while self.is_running:
            try:
                first = self.message_queue.get(timeout=0.1)
            except Empty:
                continue

            batch = [first]
            for _ in range(63):
                try:
                    batch.append(self.message_queue.get_nowait())
                except Empty:
                    break

            # 合并同一窗口连续的流式 update 指令，减轻高频率输出时的渲染压力
            coalesced: List[Any] = []
            for item in batch:
                if (
                    isinstance(item, tuple)
                    and item[0] == 'update'
                    and coalesced
                    and isinstance(coalesced[-1], tuple)
                    and coalesced[-1][0] == 'update'
                    and coalesced[-1][1] == item[1]
                ):
                    coalesced[-1] = item
                else:
                    coalesced.append(item)

            for item in coalesced:
                if item == ('__stop__',):
                    self.is_running = False
                    break
                try:
                    if isinstance(item, ToastMessage):
                        self._create_window(item)
                    elif isinstance(item, tuple) and item:
                        op = item[0]
                        if op == 'create':
                            self._create_window(item[1])
                        elif op == 'update':
                            self._handle_update(item[1], item[2])
                        elif op == 'finish':
                            self._handle_finish(item[1])
                        elif op == 'close':
                            self._handle_close(item[1])
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"处理 Toast 指令出错: {e}")

    def _handle_update(self, msg_id: str, new_text: str) -> None:
        with self._state_lock:
            win = self._windows_by_id.get(msg_id)
        if win is not None and win.is_alive():
            win.update_text(new_text)

    def _handle_finish(self, msg_id: str) -> None:
        with self._state_lock:
            win = self._windows_by_id.get(msg_id)
        if win is not None and win.is_alive() and getattr(win, 'streaming', False):
            win.finish()

    def _handle_close(self, msg_id: str) -> None:
        with self._state_lock:
            win = self._windows_by_id.pop(msg_id, None)
            ev = self._ready_events.pop(msg_id, None)
            if ev is not None:
                ev.set()
        if win is not None:
            try:
                win.close(user_initiated=False)
            except Exception:  # noqa: BLE001
                pass

    def shutdown(self) -> None:
        self.is_running = False
        self.message_queue.put(('__stop__',))
        with self._state_lock:
            wins = list(self._windows_by_id.values())
            self._windows_by_id.clear()
            for ev in self._ready_events.values():
                ev.set()
            self._ready_events.clear()
        for w in wins:
            try:
                w.close(user_initiated=False)
            except Exception:  # noqa: BLE001
                pass

    def add_message(self, msg: ToastMessage) -> str:
        msg_id = str(uuid.uuid4())
        msg._id = msg_id
        with self._state_lock:
            self._ready_events[msg_id] = threading.Event()
        self.message_queue.put(msg)
        return msg_id

    def update_toast(self, msg_id: str, new_text: str) -> None:
        self.message_queue.put(('update', msg_id, new_text))

    def finish_toast(self, msg_id: str) -> None:
        self.message_queue.put(('finish', msg_id))

    def close_toast(self, msg_id: str) -> None:
        self.message_queue.put(('close', msg_id))

    async def wait_for_window(self, msg_id: str, timeout: float = 1.0) -> Optional[Any]:
        with self._state_lock:
            existing = self._windows_by_id.get(msg_id)
            if existing is not None:
                return existing
            ev = self._ready_events.get(msg_id)

        if ev is None:
            logger.warning(f"等待窗口失败（未知消息 ID）: {msg_id[:8]}")
            return None

        ready = ev.is_set() or await asyncio.to_thread(ev.wait, timeout)
        with self._state_lock:
            window = self._windows_by_id.get(msg_id)
            if window is None and ready:
                self._ready_events.pop(msg_id, None)
        if window is not None:
            return window

        logger.warning(f"等待窗口超时: {msg_id[:8]}")
        return None
