# coding: utf-8
"""永久保存听写历史；旧日记、录音只读导入，分页只限制显示数量。"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import weakref
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import unquote

from . import logger

AUDIO_SUFFIXES = {'.mp3', '.wav', '.opus', '.ogg', '.flac', '.m4a', '.aac'}
ENTRY = re.compile(r'^(?:\[(\d{2}:\d{2}:\d{2})\]\((.*\.(?:mp3|wav|opus|ogg|flac|m4a|aac))\)|(\d{2}:\d{2}:\d{2}))\s*(.*)$', re.I)
STAMP = re.compile(r'^\((\d{8}-\d{6})\)(.*)$')
RECORD_MARKER = re.compile(r'^<!-- capswriter-record:(.+) -->$')
IMPORT_BATCH_SIZE = 200
DEFAULT_SQLITE_TIMEOUT = 5.0


def validate_audio_path(audio: str | Path | None) -> Optional[Path]:
    """
    校验历史记录中的音频路径是否安全可访问：
    1. 必须是本地存在的普通文件（拒绝目录/空路径/非法路径）
    2. 扩展名必须命中 AUDIO_SUFFIXES 白名单（防止 os.startfile 执行任意文件）
    """
    if not audio:
        return None
    raw = str(audio).strip()
    if not raw:
        return None
    try:
        resolved = Path(raw).resolve(strict=False)
    except (OSError, ValueError, RuntimeError):
        return None
    if resolved.suffix.lower() not in AUDIO_SUFFIXES:
        return None
    try:
        if not resolved.is_file():
            return None
    except OSError:
        return None
    return resolved


class HistoryStore:
    # 进程内按数据库路径共享单例（WeakValueDictionary 避免测试 tmp_path 长期驻留内存）
    _instances_lock = threading.Lock()
    _instances: "weakref.WeakValueDictionary[str, HistoryStore]" = weakref.WeakValueDictionary()

    def __new__(cls, base_dir: Path):
        resolved_base = Path(base_dir).resolve()
        db_path = resolved_base / 'history' / 'history.sqlite3'
        key = str(db_path).casefold()
        with cls._instances_lock:
            existing = cls._instances.get(key)
            if existing is not None:
                return existing
            inst = super().__new__(cls)
            inst._initialized = False
            inst._instance_key = key
            cls._instances[key] = inst
            return inst

    @classmethod
    def request_stop_all(cls) -> None:
        """通知所有活跃的 HistoryStore 停止后台旧记录导入"""
        with cls._instances_lock:
            stores = list(cls._instances.values())
        for store in stores:
            store.request_stop()

    @classmethod
    def checkpoint_all(cls) -> None:
        """在进程优雅退出前将所有活跃 SQLite 的 WAL 刷回主库文件"""
        with cls._instances_lock:
            stores = list(cls._instances.values())
        for store in stores:
            store.checkpoint()

    def __init__(self, base_dir: Path):
        resolved_base = Path(base_dir).resolve()
        db_path = resolved_base / 'history' / 'history.sqlite3'
        if self._initialized and db_path.is_file():
            return
        self.base_dir = resolved_base
        self.path = db_path
        if not hasattr(self, '_lock'):
            self._lock = threading.RLock()
        if not hasattr(self, '_stop_event'):
            self._stop_event = threading.Event()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, self._connect(init_wal=True) as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS records (
                    id TEXT PRIMARY KEY, task_id TEXT NOT NULL DEFAULT '',
                    ts REAL NOT NULL, text TEXT NOT NULL, raw_text TEXT NOT NULL DEFAULT '',
                    output_text TEXT NOT NULL DEFAULT '', audio TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'ok', backend TEXT NOT NULL DEFAULT '',
                    duration REAL NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS records_time ON records(ts DESC);
                CREATE INDEX IF NOT EXISTS records_task ON records(task_id);
                CREATE INDEX IF NOT EXISTS records_audio ON records(audio COLLATE NOCASE);
                CREATE TABLE IF NOT EXISTS store_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            ''')
            previous = db.execute("SELECT value FROM store_meta WHERE key='base_dir'").fetchone()
            if previous and previous[0].casefold() != str(self.base_dir).casefold():
                old_base = Path(previous[0])
                old_roots = (
                    old_base / 'dist' / 'CapsWriter-Online',
                    old_base / 'runtime',
                    old_base / 'src',
                    old_base,
                )
                for row in db.execute("SELECT id, audio FROM records WHERE audio != ''").fetchall():
                    audio_path = Path(row['audio'])
                    moved = None
                    for candidate_root in old_roots:
                        try:
                            moved = self.base_dir / audio_path.relative_to(candidate_root)
                            break
                        except ValueError:
                            continue
                    if moved is not None:
                        db.execute('UPDATE records SET audio=? WHERE id=?', (str(moved), row['id']))
            db.execute("INSERT OR REPLACE INTO store_meta(key, value) VALUES ('base_dir', ?)", (str(self.base_dir),))
        self._initialized = True

    def request_stop(self) -> None:
        """协作式中止正在进行的 import_legacy()"""
        self._stop_event.set()

    def checkpoint(self) -> None:
        """执行 WAL checkpoint（退出前收尾，避免残留大 WAL 文件）"""
        if not self.path.is_file():
            return
        try:
            with self._lock, self._connect(timeout=1.5) as db:
                db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        except sqlite3.Error as e:
            logger.debug(f'历史库 WAL checkpoint 跳过: {e}')

    @contextmanager
    def _connect(self, timeout=DEFAULT_SQLITE_TIMEOUT, *, init_wal: bool = False):
        db = sqlite3.connect(self.path, timeout=timeout)
        db.row_factory = sqlite3.Row
        try:
            busy_ms = max(50, int(float(timeout) * 1000))
            db.execute(f'PRAGMA busy_timeout={busy_ms}')
            if init_wal:
                db.execute('PRAGMA journal_mode=WAL')
            db.execute('PRAGMA synchronous=NORMAL')
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _upsert_record(
        db: sqlite3.Connection,
        text: str,
        ts: float,
        audio=None,
        *,
        task_id='',
        raw_text='',
        output_text='',
        status='ok',
        backend='',
        duration=0,
        source_id='',
        imported=False,
    ) -> None:
        audio_str = str(Path(audio).resolve()) if audio else ''
        identity = ('audio:' + audio_str.casefold()) if audio_str else ('task:' + task_id if task_id else source_id)
        if not identity:
            identity = hashlib.sha256(f'{ts}:{text}'.encode('utf-8')).hexdigest()
        # 任务从原始 WAV 到压缩成品仍是一条历史；旧日记导入也复用同一条记录。
        existing = db.execute('SELECT id FROM records WHERE task_id=? LIMIT 1', (task_id,)).fetchone() if task_id else None
        if existing is None and audio_str:
            existing = db.execute('SELECT id FROM records WHERE audio=? COLLATE NOCASE LIMIT 1', (audio_str,)).fetchone()
        if existing is not None:
            identity = existing['id']
        db.execute('''INSERT INTO records
            (id, task_id, ts, text, raw_text, output_text, audio, status, backend, duration)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET task_id=excluded.task_id, text=excluded.text,
                raw_text=excluded.raw_text, output_text=excluded.output_text, status=excluded.status,
                audio=COALESCE(NULLIF(excluded.audio, ''), records.audio),
                backend=excluded.backend, duration=excluded.duration
            WHERE (?=0 AND excluded.task_id != '') OR (records.status='audio' AND excluded.status != 'audio')''',
            (identity, task_id, ts, text, raw_text, output_text, audio_str, status, backend, duration, int(imported)))

    def add(self, text: str, ts: float, audio=None, *, task_id='', raw_text='',
            output_text='', status='ok', backend='', duration=0, source_id='', imported=False) -> None:
        with self._lock, self._connect() as db:
            self._upsert_record(
                db, text, ts, audio, task_id=task_id, raw_text=raw_text,
                output_text=output_text, status=status, backend=backend,
                duration=duration, source_id=source_id, imported=imported,
            )

    def update_output(self, task_id: str, text: str) -> None:
        with self._lock, self._connect() as db:
            db.execute('UPDATE records SET output_text=? WHERE task_id=?', (text, task_id))

    def get(self, record_id: str, *, timeout: float = DEFAULT_SQLITE_TIMEOUT) -> Optional[dict]:
        """按 record_id 精确查询单条历史记录"""
        if not record_id:
            return None
        with self._lock, self._connect(timeout=timeout) as db:
            row = db.execute('SELECT * FROM records WHERE id=? LIMIT 1', (record_id,)).fetchone()
        return dict(row) if row is not None else None

    def update_transcription(
        self,
        record_id: str,
        text: str,
        *,
        raw_text: Optional[str] = None,
        output_text: Optional[str] = None,
        status: str = 'ok',
        backend: Optional[str] = None,
        duration: Optional[float] = None,
        timeout: float = DEFAULT_SQLITE_TIMEOUT,
    ) -> Optional[dict]:
        """
        按 record_id 原地更新识别结果，严格保留原 audio 路径与时间戳（不破坏已有日记链接）。

        Returns:
            更新后的完整记录字典；若 record_id 不存在则返回 None
        """
        if not record_id:
            return None
        with self._lock, self._connect(timeout=timeout) as db:
            existing = db.execute('SELECT * FROM records WHERE id=? LIMIT 1', (record_id,)).fetchone()
            if existing is None:
                return None
            new_raw = existing['raw_text'] if raw_text is None else raw_text
            new_out = existing['output_text'] if output_text is None else output_text
            new_backend = existing['backend'] if backend is None else backend
            new_duration = existing['duration'] if duration is None else float(duration)
            db.execute(
                'UPDATE records SET text=?, raw_text=?, output_text=?, status=?, backend=?, duration=? WHERE id=?',
                (text, new_raw, new_out, status, new_backend, new_duration, record_id),
            )
            updated = db.execute('SELECT * FROM records WHERE id=? LIMIT 1', (record_id,)).fetchone()
        return dict(updated) if updated is not None else None

    def search(self, query='', *, offset=0, limit=100, timeout=DEFAULT_SQLITE_TIMEOUT):
        lim = max(1, min(limit, 1000))
        off = max(0, offset)
        with self._lock, self._connect(timeout=timeout) as db:
            if not query:
                # 空查询省略 LIKE '%%'，直接走 records_time 索引分页与计数
                total = db.execute('SELECT count(*) FROM records').fetchone()[0]
                rows = db.execute(
                    'SELECT * FROM records ORDER BY ts DESC, id LIMIT ? OFFSET ?',
                    (lim, off),
                ).fetchall()
            else:
                # LIKE 中的 % / _ 也按普通文字搜索，避免搜索内容改变查询范围。
                escaped = query.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
                pattern = '%' + escaped + '%'
                where = "WHERE text LIKE ? ESCAPE '\\' OR raw_text LIKE ? ESCAPE '\\' OR output_text LIKE ? ESCAPE '\\'"
                total = db.execute('SELECT count(*) FROM records ' + where, (pattern,) * 3).fetchone()[0]
                rows = db.execute(
                    'SELECT * FROM records ' + where + ' ORDER BY ts DESC, id LIMIT ? OFFSET ?',
                    (pattern,) * 3 + (lim, off),
                ).fetchall()
        return total, [dict(row) for row in rows]

    def _flush_import_batch(self, pending: list) -> None:
        if not pending:
            return
        with self._lock, self._connect() as db:
            for record_args, record_kwargs, stale_cleanup in pending:
                self._upsert_record(db, *record_args, **record_kwargs)
                if stale_cleanup is not None:
                    db.execute('''DELETE FROM records WHERE id=? AND task_id='' AND text=?
                        AND raw_text='' AND output_text='' AND ts=?
                        AND EXISTS (SELECT 1 FROM records WHERE id=? AND text=?)''',
                        stale_cleanup)
        pending.clear()

    def import_legacy(self, *, batch_size: int = IMPORT_BATCH_SIZE,
                      stop_event: Optional[threading.Event] = None) -> int:
        """导入源码版和打包版留下的日记及未被日记引用的录音，不改动原文件。分批提交事务，可重复执行。"""
        stop = stop_event if stop_event is not None else self._stop_event
        if stop_event is None:
            self._stop_event.clear()
        batch_limit = max(1, int(batch_size))

        roots = [self.base_dir]
        packaged = self.base_dir / 'dist' / 'CapsWriter-Online'
        if packaged.is_dir():
            roots.append(packaged)
        if self.base_dir.parent.name == 'dist' and (self.base_dir.parent.parent / 'start_client.py').is_file():
            roots.append(self.base_dir.parent.parent)
        if self.base_dir.name in ('src', 'runtime'):
            sibling = self.base_dir.parent / ('runtime' if self.base_dir.name == 'src' else 'src')
            if sibling.is_dir():
                roots.append(sibling)

        before = self.search(limit=1)[0]
        pending: list = []

        for root in roots:
            if stop.is_set():
                break
            for year in sorted(root.glob('20[0-9][0-9]')):
                if stop.is_set():
                    break
                if not year.is_dir():
                    continue
                for diary in year.glob('[0-1][0-9]/[0-3][0-9].md'):
                    if stop.is_set():
                        break
                    try:
                        lines = diary.read_text(encoding='utf-8-sig').splitlines()
                        for n, line in enumerate(lines):
                            if stop.is_set():
                                break
                            match = ENTRY.match(line)
                            if not match:
                                continue
                            clock, link, plain_clock, text = match.groups()
                            continuation = []
                            end = n + 1
                            while end < len(lines):
                                following = lines[end]
                                if ENTRY.match(following) or RECORD_MARKER.match(following):
                                    break
                                continuation.append(following)
                                end += 1
                            if any(part.strip() for part in continuation):
                                text += '\n' + '\n'.join(continuation).strip()
                            stamp = datetime.strptime(f'{year.name}-{diary.parent.name}-{diary.stem} {clock or plain_clock}',
                                                      '%Y-%m-%d %H:%M:%S').timestamp()
                            metadata = {}
                            marker = RECORD_MARKER.match(lines[n - 1]) if n else None
                            if marker:
                                try:
                                    parsed = json.loads(marker[1])
                                    metadata = parsed if isinstance(parsed, dict) else {}
                                    stamp = float(metadata.get('ts', stamp))
                                except (ValueError, TypeError):
                                    metadata = {}
                            audio = None
                            stale = None
                            if link:
                                decoded = unquote(link)
                                stale = (diary.parent / decoded).resolve()
                                # 旧版把相对程序目录的路径写进了月日记，例如 2026/11/assets/xx.mp3。
                                # 优先使用有效路径，兼容整个程序目录搬家后留下的绝对链接。
                                candidates = (stale, (root / decoded).resolve(),
                                              (diary.parent / 'assets' / Path(decoded).name).resolve())
                                audio = next((p for p in candidates if p.is_file()), stale)
                            stale_cleanup = None
                            if stale and stale != audio and not stale.exists():
                                # 仅合并旧导入器产生的完全相同的错误索引，不碰原文件或有额外内容的记录。
                                stale_cleanup = (
                                    'audio:' + str(stale).casefold(), text, stamp,
                                    'audio:' + str(audio).casefold(), text,
                                )
                            pending.append((
                                (text, stamp, audio),
                                dict(
                                    task_id=str(metadata.get('task_id', '')),
                                    status=metadata.get('status', 'ok'),
                                    backend=metadata.get('backend', ''),
                                    raw_text=metadata.get('raw_text', ''),
                                    output_text=metadata.get('output_text', ''),
                                    duration=metadata.get('duration', 0),
                                    source_id=f'diary:{diary.resolve()}:{n}',
                                    imported=True,
                                ),
                                stale_cleanup,
                            ))
                            if len(pending) >= batch_limit:
                                self._flush_import_batch(pending)
                    except (OSError, ValueError) as e:
                        logger.warning(f'导入旧日记失败（原文件保留）: {diary}: {e}')
                for audio in year.glob('*/assets/*'):
                    if stop.is_set():
                        break
                    if audio.suffix.lower() not in AUDIO_SUFFIXES or '.encoding.' in audio.name or not audio.is_file():
                        continue
                    try:
                        match = STAMP.match(audio.stem)
                        stamp = datetime.strptime(match[1], '%Y%m%d-%H%M%S').timestamp() if match else audio.stat().st_mtime
                        text = match[2] if match else audio.stem
                        status = 'failed' if '[识别失败]' in text else 'audio'
                        pending.append((
                            (text, stamp, audio),
                            dict(status=status, imported=True),
                            None,
                        ))
                        if len(pending) >= batch_limit:
                            self._flush_import_batch(pending)
                    except (OSError, ValueError) as e:
                        logger.warning(f'导入旧录音失败（原文件保留）: {audio}: {e}')
        self._flush_import_batch(pending)
        return max(0, self.search(limit=1)[0] - before)
