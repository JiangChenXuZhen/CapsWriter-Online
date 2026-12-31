# coding: utf-8
"""
客户端控制器：在后台线程里跑识别客户端，给界面提供「状态快照」和线程安全的操作入口

线程约定：
  - 界面（Tk）在主线程；客户端（asyncio 事件循环、录音、快捷键）在这里启动的后台线程
  - 界面只读 snapshot()，需要让客户端做事时走 run_coro() / call_soon()，不直接碰客户端对象
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Tuple

from config_client import BASE_DIR, ClientConfig as Config

from .. import logger
from ..events import bus
from ..settings import has_api_key
from ..stt.env import provider, provider_label

_KEY_NAMES = {
    'caps_lock': 'CapsLock', 'x1': '鼠标侧键 X1', 'x2': '鼠标侧键 X2',
    'ctrl_l': '左 Ctrl', 'ctrl_r': '右 Ctrl', 'alt_l': '左 Alt', 'alt_gr': '右 Alt',
    'shift': '左 Shift', 'shift_r': '右 Shift', 'space': '空格', 'esc': 'Esc',
}


def active_model(backend: str) -> str:
    """当前实际使用的模型 ID（界面角标用）"""
    if provider() == 'aliyun':
        return str(Config.aliyun_model)
    return str(Config.gemini_model_live if backend == 'live' else Config.gemini_model_sync)


def hotkey_text() -> str:
    """配置里启用的快捷键，给人看的文字"""
    keys = [_KEY_NAMES.get(sc['key'], str(sc['key']).upper()) for sc in Config.shortcuts if sc.get('enabled', True)]
    return ' / '.join(keys) or '（未启用快捷键）'


@dataclass
class Snapshot:
    started: bool = False       # 客户端线程已创建好 app
    fatal: str = ''             # 客户端线程异常退出的原因
    key_ok: bool = False        # 已配置 API Key
    ready: bool = False         # 云端预热通过
    error: str = ''             # 预热失败原因
    auth_failed: bool = False   # 云端拒绝了当前的 Key
    recording: bool = False
    conflicts: tuple = ()       # 同时在运行的其他 CapsWriter 客户端（旧离线版），会和本程序抢同一个快捷键
    mic_ok: bool = True         # 音频输入流已打开
    mic_level: float = 0.0      # 当前麦克风音量 0~1
    pending: int = 0            # 等待识别 / 输出的次数
    backend: str = ''           # 当前识别通道
    hotkeys: str = ''


def compute_status(s: Snapshot) -> Tuple[str, str, str]:
    """状态快照 → (等级, 标题, 说明)；等级 ∈ ok / warn / bad / rec"""
    if s.fatal:
        return 'bad', '客户端启动失败', s.fatal
    if not s.started:
        return 'warn', '正在启动…', ''
    if not s.key_ok:
        return 'bad', '未配置 API Key', f'到「设置」页填入{provider_label()} API Key 后即可使用'
    if s.auth_failed:
        return 'bad', 'API Key 无效', '云端拒绝了当前的 Key，请到「设置」页更换（可点「测试连接」确认）'
    if not s.mic_ok:
        return 'bad', '没有可用的麦克风', '检查麦克风是否已连接、Windows 隐私设置里是否允许桌面应用使用麦克风，然后点「重开音频设备」'
    if s.recording:
        return 'rec', '正在录音…', '松开按键后开始识别'
    if s.pending:
        return 'warn', '识别中…', ''
    if not s.ready and s.error:
        return 'warn', '云端未连接', f'{s.error}。仍可尝试说话，识别失败时录音会保留'
    if not s.ready:
        return 'warn', '正在连接云端…', ''
    return 'ok', '就绪', f'按住 {s.hotkeys} 说话，松开后文字出现在光标处'


def compute_title(s: Snapshot) -> str:
    """托盘提示用的一句话状态"""
    return compute_status(s)[1]


CONFLICT_CHECK_SECONDS = 20.0


class ClientController:
    """后台线程里的 CapsWriterClient"""

    def __init__(self) -> None:
        self.app = None
        self._thread: Optional[threading.Thread] = None
        self._fatal = ''
        self._file_lock: Optional[asyncio.Lock] = None
        self._exited = threading.Event()
        self._lock = threading.Lock()
        self._pending_files: List[Path] = []        # 客户端还没起来时收到的文件
        self.conflicts: tuple = ()
        self.base_dir: Optional[Path] = None

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------

    def start(self) -> None:
        self._thread = threading.Thread(target=self._main, name='CapsWriterClient', daemon=True)
        self._thread.start()
        threading.Thread(target=self._watch_conflicts, name='ConflictWatch', daemon=True).start()

    def _watch_conflicts(self) -> None:
        """每隔一会儿看看旧的离线版是否也开着（扫进程要几十毫秒，放在后台线程里）"""
        from .conflicts import find_conflicting_clients
        own = self.base_dir or Path(BASE_DIR).resolve()
        while not self._exited.is_set():
            try:
                self.conflicts = tuple(find_conflicting_clients(own))
            except Exception as e:      # noqa: BLE001 — 提示功能出问题不能影响主程序
                logger.debug(f"检测其他 CapsWriter 进程失败: {e}")
            if self._exited.wait(CONFLICT_CHECK_SECONDS):
                break

    def _main(self) -> None:
        try:
            from core.client import CapsWriterClient
            app = CapsWriterClient()
            self._file_lock = asyncio.Lock()
            with self._lock:
                self.app = app
                pending, self._pending_files = self._pending_files, []
            if pending:
                self._submit(pending)
            app.start(files=[])
        except BaseException as e:      # noqa: BLE001 — 任何启动失败都要让界面看得到
            self._fatal = f'{type(e).__name__}: {e}'
            logger.error(f"客户端线程异常退出: {e}", exc_info=True)
            bus.emit('error', message=f'客户端启动失败：{self._fatal}')
        finally:
            self._exited.set()

    def shutdown(self, timeout: float = 4.0) -> None:
        """让客户端在自己的线程里释放资源并停止事件循环，最多等 timeout 秒"""
        app = self.app
        if app is not None and not self._exited.is_set():
            try:
                app.loop.call_soon_threadsafe(app.stop)
            except RuntimeError:
                pass
        self._exited.wait(timeout)

    # ------------------------------------------------------------------
    # 状态
    # ------------------------------------------------------------------

    def snapshot(self) -> Snapshot:
        app = self.app
        snap = Snapshot(fatal=self._fatal, key_ok=has_api_key(), hotkeys=hotkey_text(),
                        backend=str(Config.stt_backend).lower(), conflicts=self.conflicts)
        if app is None:
            return snap
        snap.started = True
        try:
            snap.ready = bool(app.stt.ready)
            snap.error = app.stt.last_error
            snap.auth_failed = bool(getattr(app.stt, 'auth_failed', False))
            snap.recording = bool(app.state.recording)
            snap.mic_ok = (app.state.stream is not None) or bool(getattr(app.stream, 'standby_ready', False))
            snap.mic_level = float(getattr(app.stream, 'level', 0.0))
            snap.pending = app.state.queue_out.qsize()
        except Exception:       # noqa: BLE001 — 退出过程中对象可能已被清理
            pass
        return snap

    @property
    def loop(self) -> Optional[asyncio.AbstractEventLoop]:
        return getattr(self.app, 'loop', None)

    # ------------------------------------------------------------------
    # 让客户端做事
    # ------------------------------------------------------------------

    def call_soon(self, fn: Callable[[], None]) -> bool:
        """在客户端事件循环线程里执行 fn"""
        loop = self.loop
        if loop is None or loop.is_closed():
            return False
        loop.call_soon_threadsafe(fn)
        return True

    def run_coro(self, coro) -> Optional[concurrent.futures.Future]:
        loop = self.loop
        if loop is None or loop.is_closed():
            coro.close()
            return None
        return asyncio.run_coroutine_threadsafe(coro, loop)

    def submit_files(self, paths: Iterable[Path]) -> bool:
        """提交文件转录；依次处理，进度走 'file' 事件"""
        files: List[Path] = [Path(p) for p in paths]
        if not files:
            return False
        with self._lock:
            if self.app is None:        # 客户端还在启动：先记下，启动好后自动提交
                self._pending_files.extend(files)
                return True
        return self._submit(files)

    def _submit(self, files: List[Path]) -> bool:
        async def work() -> None:
            from core.client.manager.file_runner import process_file
            async with self._file_lock:
                for f in files:
                    try:
                        await process_file(self.app, f)
                    except Exception as e:      # noqa: BLE001 — 一个文件出错不影响后面的
                        logger.error(f"处理文件出错 {f}: {e}", exc_info=True)
                        bus.emit('file', file=str(f), stage='failed', message=f'{type(e).__name__}: {e}')

        return self.run_coro(work()) is not None

    def test_connection(self, callback: Callable[[bool, str], None]) -> None:
        """验证 Key 与网络；callback(ok, message) 在客户端线程里被调用"""
        async def work() -> None:
            ok = await self.app.stt.warmup()
            callback(ok, '' if ok else (self.app.stt.last_error or '连接失败'))

        if self.run_coro(work()) is None:
            callback(False, '客户端尚未启动')

    def reopen_audio(self) -> None:
        """重开麦克风（换了设备 / 之前没找到时用）；在客户端线程里执行，免得阻塞界面"""
        app = self.app
        if app is not None:
            threading.Thread(target=app.stream.reopen, name='ReopenAudio', daemon=True).start()

    def reload_shortcuts(self) -> None:
        """快捷键改了：在客户端线程里重建监听"""
        if self.app is not None:
            self.call_soon(self.app.reload_shortcuts)

    def reload_stt(self) -> None:
        """识别通道 / Key 改了：重建后端并重新预热"""
        if self.app is not None:
            self.call_soon(self.app.stt.reload_backends)

    def retry_history_record(
        self,
        record_id: str,
        audio_path: str | Path,
        *,
        store=None,
        force_silent: bool = False,
        on_done: Optional[Callable] = None,
    ) -> bool:
        """
        在客户端事件循环中重新识别一条历史记录的本地录音。

        on_done(RetryResult) 在客户端线程里被调用（界面侧应经 UiBridge.post 切回 Tk 线程）。
        """
        from ..history import HistoryStore
        from ..history_retry import RetryResult, retry_history_transcription
        from ..stt.env import redact

        app = self.app
        if app is None:
            if on_done is not None:
                on_done(RetryResult(status='error', record_id=record_id, message='客户端尚未启动'))
            return False

        target_store = (
            store
            or getattr(getattr(app, 'diary', None), 'history', None)
            or HistoryStore(self.base_dir or BASE_DIR)
        )

        async def work() -> None:
            try:
                result = await retry_history_transcription(
                    app, target_store, record_id, audio_path, force_silent=force_silent
                )
            except Exception as e:      # noqa: BLE001 — 必须保证回调被触发以释放 UI 重试锁
                logger.error(f"重新识别历史记录 {record_id} 异常: {e}", exc_info=True)
                result = RetryResult(status='error', record_id=record_id, message=redact(str(e)))
            if on_done is not None:
                on_done(result)

        if self.run_coro(work()) is None:
            if on_done is not None:
                on_done(RetryResult(status='error', record_id=record_id, message='客户端尚未就绪'))
            return False
        return True
