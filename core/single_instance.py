# coding: utf-8
"""
单实例：同一用户只允许运行一份（只依赖标准库，第二份启动时不必加载整个客户端，能很快退出）

第二份启动时不另起窗口，而是通过命名管道告诉第一份「显示窗口」或「转录这些文件」，然后自己退出。
管道只有本机能连，消息只能做这两件事。
"""

from __future__ import annotations

import ctypes
import getpass
import json
import logging
import os
import secrets
import tempfile
import threading
import time
from multiprocessing.connection import Client, Listener
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger('client')

MUTEX_NAME = 'Local\\CapsWriterOnline.SingleInstance'
ERROR_ALREADY_EXISTS = 183
MAX_MESSAGE_BYTES = 65536
MAX_FILE_PATHS = 512
ALLOWED_COMMANDS = frozenset({'show', 'files', 'quit'})


def _pipe_address() -> str:
    user = ''.join(c for c in getpass.getuser() if c.isalnum()) or 'user'
    return rf'\\.\pipe\CapsWriterOnline-{user}'


def _authkey_path() -> Path:
    base = os.environ.get('LOCALAPPDATA') or tempfile.gettempdir()
    return Path(base) / 'CapsWriter-Online' / 'ipc.key'


def _write_session_authkey() -> bytes:
    """为当前实例生成随机会话认证密钥，写入当前用户目录（%LOCALAPPDATA%）。"""
    key = secrets.token_bytes(32)
    path = _authkey_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
        tmp.write_bytes(key)
        os.replace(tmp, path)
    except OSError as e:
        logger.debug(f"写入单实例认证密钥失败，将仅内存保存: {e}")
    return key


def _read_session_authkey() -> Optional[bytes]:
    path = _authkey_path()
    try:
        data = path.read_bytes()
        return data if len(data) == 32 else None
    except OSError:
        return None


def _encode_message(message: dict) -> bytes:
    validated = _validate_message_dict(message)
    if validated is None:
        raise ValueError(f"非法单实例 IPC 消息: {message!r}")
    payload = json.dumps(validated, ensure_ascii=False).encode('utf-8')
    if len(payload) > MAX_MESSAGE_BYTES:
        raise ValueError(f"单实例 IPC 消息超过上限 ({len(payload)} > {MAX_MESSAGE_BYTES})")
    return payload


def _validate_message_dict(msg: object) -> Optional[dict]:
    if not isinstance(msg, dict):
        return None
    cmd = msg.get('cmd')
    if not isinstance(cmd, str) or cmd not in ALLOWED_COMMANDS:
        return None
    if cmd == 'files':
        raw_paths = msg.get('paths', [])
        if not isinstance(raw_paths, list) or len(raw_paths) > MAX_FILE_PATHS:
            return None
        if not all(isinstance(p, str) and p for p in raw_paths):
            return None
        return {'cmd': 'files', 'paths': list(raw_paths)}
    return {'cmd': cmd}


def _decode_message(raw: bytes) -> Optional[dict]:
    if not isinstance(raw, (bytes, bytearray)) or not raw or len(raw) > MAX_MESSAGE_BYTES:
        return None
    try:
        parsed = json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return _validate_message_dict(parsed)


def files_message(files) -> dict:
    """第二份实例发给第一份的消息：有文件就转录，没有就显示窗口"""
    return {'cmd': 'files', 'paths': [str(f) for f in files]} if files else {'cmd': 'show'}


class SingleInstance:
    def __init__(self) -> None:
        self._handle = None
        self._listener: Optional[Listener] = None
        self._stop_event = threading.Event()

    def acquire(self) -> bool:
        """成为第一份实例返回 True；已有别的实例在运行返回 False"""
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        self._handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
        if not self._handle:
            logger.warning(f"单实例互斥锁创建失败，错误码: {ctypes.get_last_error()}")
            return False
        return ctypes.get_last_error() != ERROR_ALREADY_EXISTS

    def listen(self, on_message: Callable[[dict], None]) -> None:
        """后台监听第二份实例发来的消息（严格 JSON 字节帧，禁止 pickle 反序列化）"""
        authkey = _write_session_authkey()
        try:
            self._listener = Listener(_pipe_address(), family='AF_PIPE', authkey=authkey)
        except OSError as e:
            logger.warning(f"单实例通信管道创建失败: {e}")
            return

        self._stop_event.clear()

        def loop() -> None:
            while not self._stop_event.is_set():
                try:
                    with self._listener.accept() as conn:
                        raw = conn.recv_bytes(MAX_MESSAGE_BYTES)
                    msg = _decode_message(raw)
                    if msg is not None:
                        logger.info(f"收到其他实例的消息: {msg.get('cmd')}")
                        on_message(msg)
                    else:
                        logger.warning("忽略非法或不符合白名单的单实例 IPC 消息")
                except (OSError, EOFError, ValueError) as e:
                    if self._stop_event.is_set():
                        break
                    logger.debug(f"单实例管道出错，重试: {e}")
                    time.sleep(0.05)        # 出错时别空转占 CPU
                except Exception as e:      # noqa: BLE001
                    logger.debug(f"单实例消息处理出错: {e}")

        threading.Thread(target=loop, name='SingleInstanceIPC', daemon=True).start()

    def close(self) -> None:
        """关闭单实例监听管道"""
        self._stop_event.set()
        listener, self._listener = self._listener, None
        if listener is not None:
            try:
                listener.close()
            except OSError:
                pass

    @staticmethod
    def notify_existing(message: dict) -> bool:
        """把消息发给已在运行的实例（严格 JSON 字节帧）"""
        try:
            payload = _encode_message(message)
        except ValueError as e:
            logger.warning(str(e))
            return False

        authkey = _read_session_authkey()
        if authkey is None:
            logger.warning("无法联系已运行的实例: 未找到有效会话认证密钥")
            return False

        try:
            with Client(_pipe_address(), family='AF_PIPE', authkey=authkey) as conn:
                conn.send_bytes(payload)
            return True
        except (OSError, EOFError) as e:
            logger.warning(f"无法联系已运行的实例: {e}")
            return False
