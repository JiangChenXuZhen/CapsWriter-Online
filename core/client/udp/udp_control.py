# coding: utf-8
"""
UDP 控制模块

通过 UDP 信号控制录音的开始和停止，使外部程序能够触发语音转录。

安全协议（H5）：
- Windows 使用 SO_EXCLUSIVEADDRUSE 防止本地端口劫持
- 支持 HMAC-SHA256 鉴权 + 时间戳/Nonce 防重放：
  报文格式：`START|<unix_ts>|<nonce>|<hmac_sha256_hex>`（亦兼容 3 段 `START|<unix_ts>|<hmac_sha256_hex>`）
  密钥取自 `Config.udp_control_secret` 或环境变量 `CAPSWRITER_UDP_SECRET`
- 绑定非 loopback 地址时，若未配置密钥则拒绝启动
- 通过 ShortcutManager 线程安全接口触发启停，STOP 强制 restore_key=False（不翻 CapsLock）
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
import secrets
import socket
import sys
import threading
import time
from typing import TYPE_CHECKING, Dict, Optional

from config_client import ClientConfig as Config
from . import logger

if TYPE_CHECKING:
    from core.client.shortcut.shortcut_manager import ShortcutManager

ALLOWED_COMMANDS = frozenset({'START', 'STOP'})
DEFAULT_REPLAY_WINDOW = 30.0
MAX_SEEN_TOKENS = 1024
REJECT_LOG_INTERVAL = 10.0


def is_loopback_addr(addr: str) -> bool:
    """判断地址是否为本地回环地址（127.0.0.0/8、::1、localhost）"""
    if not addr:
        return False
    cleaned = str(addr).strip().lower()
    if cleaned == 'localhost':
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


def get_udp_secret() -> str:
    """读取 UDP 鉴权共享密钥（优先配置项，其次环境变量 CAPSWRITER_UDP_SECRET）"""
    configured = str(getattr(Config, 'udp_control_secret', '') or '').strip()
    if configured:
        return configured
    return str(os.environ.get('CAPSWRITER_UDP_SECRET', '') or '').strip()


def sign_udp_command(
    command: str,
    secret: str,
    *,
    ts: Optional[int] = None,
    nonce: Optional[str] = None,
) -> bytes:
    """构造带 HMAC-SHA256 签名与防重放时间戳/Nonce 的 UDP 控制报文"""
    cmd = str(command).strip().upper()
    stamp = int(time.time()) if ts is None else int(ts)
    tok = secrets.token_hex(8) if nonce is None else str(nonce)
    payload = f'{cmd}|{stamp}|{tok}'
    sig = hmac.new(secret.encode('utf-8'), payload.encode('utf-8'), hashlib.sha256).hexdigest()
    return f'{payload}|{sig}'.encode('utf-8')


class UDPController:
    """
    UDP 控制器

    在后台线程监听 UDP 端口，经鉴权与防重放校验后通过 ShortcutManager 安全控制录音启停。
    """

    def __init__(self, shortcut_manager: ShortcutManager):
        """
        初始化 UDP 控制器

        Args:
            shortcut_manager: 快捷键管理器实例，用于调用录音控制方法
        """
        self.manager = shortcut_manager
        self.running = False
        self._thread: Optional[threading.Thread] = None
        self._sock: Optional[socket.socket] = None
        self._seen_lock = threading.Lock()
        self._seen_tokens: Dict[str, float] = {}
        self._last_reject_log = 0.0
        self._reject_suppressed = 0

    def _log_rejected(self, reason: str, addr: tuple) -> None:
        now = time.monotonic()
        if (now - self._last_reject_log) < REJECT_LOG_INTERVAL:
            self._reject_suppressed += 1
            return
        suppressed = self._reject_suppressed
        self._reject_suppressed = 0
        self._last_reject_log = now
        suffix = f"（此前合并 {suppressed} 次同类拦截）" if suppressed else ""
        logger.warning(f"UDP 控制报文已拒绝（{reason}，来自 {addr[0]}:{addr[1]}）{suffix}")

    def _verify_packet(self, raw: bytes, addr: tuple, *, now: Optional[float] = None) -> Optional[str]:
        """校验 UDP 报文鉴权、时间戳窗口与防重放；通过返回大写命令，否则返回 None"""
        try:
            text = raw.decode('utf-8').strip()
        except UnicodeDecodeError:
            self._log_rejected('非法 UTF-8 编码', addr)
            return None
        if not text:
            return None

        secret = get_udp_secret()
        now_ts = time.time() if now is None else float(now)
        window = max(1.0, float(getattr(Config, 'udp_control_replay_window', DEFAULT_REPLAY_WINDOW)))

        if not secret:
            # 无密钥仅允许来自本机回环的明文命令（非回环绑定在 start() 已直接拒绝）
            if not is_loopback_addr(addr[0]):
                self._log_rejected('未配置密钥且来源非本地回环', addr)
                return None
            cmd = text.upper()
            if cmd not in ALLOWED_COMMANDS:
                self._log_rejected(f'未知命令 {cmd!r}', addr)
                return None
            return cmd

        parts = text.split('|')
        if len(parts) == 4:
            cmd_raw, ts_raw, nonce, sig = parts
            payload = f'{cmd_raw.upper()}|{ts_raw}|{nonce}'
        elif len(parts) == 3:
            cmd_raw, ts_raw, sig = parts
            nonce = ''
            payload = f'{cmd_raw.upper()}|{ts_raw}'
        else:
            self._log_rejected('缺少 HMAC 鉴权签名', addr)
            return None

        cmd = cmd_raw.strip().upper()
        if cmd not in ALLOWED_COMMANDS:
            self._log_rejected(f'非法命令 {cmd!r}', addr)
            return None

        try:
            ts_val = float(ts_raw)
        except ValueError:
            self._log_rejected('非法时间戳', addr)
            return None

        if abs(now_ts - ts_val) > window:
            self._log_rejected('时间戳超出防重放窗口', addr)
            return None

        expected = hmac.new(secret.encode('utf-8'), payload.encode('utf-8'), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected.lower(), sig.strip().lower()):
            self._log_rejected('HMAC 签名校验失败', addr)
            return None

        token_key = f'{ts_raw}|{nonce}|{sig.strip().lower()}'
        with self._seen_lock:
            cutoff = now_ts - window
            stale = [k for k, t in self._seen_tokens.items() if t < cutoff]
            for k in stale:
                self._seen_tokens.pop(k, None)
            if token_key in self._seen_tokens:
                self._log_rejected('检测到重放报文', addr)
                return None
            if len(self._seen_tokens) >= MAX_SEEN_TOKENS:
                # 淘汰最早记录防止内存膨胀
                oldest = min(self._seen_tokens, key=self._seen_tokens.get)
                self._seen_tokens.pop(oldest, None)
            self._seen_tokens[token_key] = now_ts

        return cmd

    def _create_bound_socket(self, bind_addr: str, bind_port: int) -> socket.socket:
        """创建并绑定 UDP Socket：Windows 使用 SO_EXCLUSIVEADDRUSE 防止端口劫持"""
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            if sys.platform == 'win32':
                exclusive_opt = getattr(socket, 'SO_EXCLUSIVEADDRUSE', None)
                if exclusive_opt is not None:
                    sock.setsockopt(socket.SOL_SOCKET, exclusive_opt, 1)
            else:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((bind_addr, bind_port))
            sock.settimeout(0.5)
            return sock
        except Exception:
            sock.close()
            raise

    def start(self) -> bool:
        """启动 UDP 监听（绑定非回环地址但未配置密钥时拒绝启动）"""
        if self.running and self._thread and self._thread.is_alive():
            logger.debug("UDP 控制器已在运行，跳过启动")
            return True

        bind_addr = str(getattr(Config, 'udp_control_addr', '127.0.0.1') or '127.0.0.1').strip()
        secret = get_udp_secret()
        if not is_loopback_addr(bind_addr) and not secret:
            logger.error(
                f"UDP 控制器拒绝启动：监听地址 {bind_addr} 非本地回环且未配置 udp_control_secret "
                "(或环境变量 CAPSWRITER_UDP_SECRET)"
            )
            return False

        if not secret:
            logger.warning(
                "UDP 控制器当前仅监听本地回环且未配置 udp_control_secret，建议配置共享密钥开启 HMAC 鉴权"
            )

        self.running = True
        self._thread = threading.Thread(target=self._listen, daemon=True, name="UDPController")
        self._thread.start()
        logger.info(f"UDP 控制器已启动，监听 {bind_addr}:{Config.udp_control_port}（鉴权: {'HMAC' if secret else '仅回环'}）")
        return True

    def stop(self) -> None:
        """停止 UDP 监听"""
        if not self.running and self._sock is None:
            return

        self.running = False
        sock, self._sock = self._sock, None
        if sock:
            try:
                sock.close()
            except Exception:
                pass
        logger.info("UDP 控制器已停止")

    def _listen(self) -> None:
        """监听循环"""
        bind_addr = str(getattr(Config, 'udp_control_addr', '127.0.0.1') or '127.0.0.1').strip()
        bind_port = int(Config.udp_control_port)
        try:
            self._sock = self._create_bound_socket(bind_addr, bind_port)
            logger.debug(f"UDP 控制器绑定到 {bind_addr}:{bind_port}")

            while self.running:
                try:
                    data, addr = self._sock.recvfrom(1024)
                    command = self._verify_packet(data, addr)
                    if command is not None:
                        self._handle_command(command, addr)
                except socket.timeout:
                    continue
                except OSError:
                    if self.running:
                        logger.debug("UDP 控制器 Socket 已关闭")
                    break
                except Exception as e:
                    if self.running:
                        logger.error(f"UDP 控制器接收错误: {e}")

        except Exception as e:
            logger.error(f"UDP 控制器启动失败: {e}")
        finally:
            self.running = False
            sock, self._sock = self._sock, None
            if sock:
                try:
                    sock.close()
                except Exception:
                    pass

    def _handle_command(self, command: str, addr: tuple) -> None:
        """
        处理已通过校验的命令（优先经 ShortcutManager 线程安全接口触发，STOP 保持 restore_key=False）。

        Args:
            command: 命令字符串 (START/STOP)
            addr: 发送方地址
        """
        if command == 'START':
            trigger_start = getattr(self.manager, 'trigger_remote_start', None)
            if callable(trigger_start):
                trigger_start(source=f'UDP {addr[0]}:{addr[1]}')
                return
            if not self.manager.tasks:
                logger.debug("UDP 控制：无可用快捷键任务，忽略 START 命令")
                return
            first_task = next(iter(self.manager.tasks.values()))
            if first_task.launch():
                logger.info(f"UDP 控制：开始录音 (来自 {addr[0]}:{addr[1]})")
            else:
                logger.debug("UDP 控制：忽略 START 命令（已在录音中）")

        elif command == 'STOP':
            trigger_stop = getattr(self.manager, 'trigger_remote_stop', None)
            if callable(trigger_stop):
                trigger_stop(source=f'UDP {addr[0]}:{addr[1]}')
                return
            stopped = False
            for task in self.manager.tasks.values():
                if task.is_recording:
                    task.finish(restore_key=False)
                    stopped = True
                    break
            if stopped:
                logger.info(f"UDP 控制：停止录音 (来自 {addr[0]}:{addr[1]})")
            else:
                logger.debug("UDP 控制：忽略 STOP 命令（未在录音）")

        else:
            logger.warning(f"UDP 控制：未知命令 '{command}' (来自 {addr[0]}:{addr[1]})")
