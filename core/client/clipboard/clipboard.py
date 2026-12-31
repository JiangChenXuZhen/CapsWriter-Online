# coding: utf-8
"""
剪贴板工具模块

提供统一的线程安全剪贴板操作接口，包括：
1. 统一互斥锁，避免并发粘贴与 LLM 读选区互相踩踏
2. Windows 下全格式（文本 / 图片 DIB / 文件列表 HDROP / 富文本注册格式）快照与恢复，绝不以空串清空非文本剪贴板
3. 安全读写剪贴板文本（支持多种编码）
4. 可配置恢复延迟的模拟粘贴（默认 0.35s，防止慢应用误贴旧剪贴板密码/内容）
"""
from __future__ import annotations

import asyncio
import platform
import struct
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

import pyclip
from pynput import keyboard

from config_client import ClientConfig as Config
from . import logger


# 支持的编码列表
CLIPBOARD_ENCODINGS = ['utf-8', 'gbk', 'utf-16', 'latin1']

# 统一剪贴板互斥锁（非可重入，配合 asyncio.to_thread 同时互斥同事件循环协程与工作线程）
_CLIPBOARD_LOCK = threading.Lock()

# Windows 剪贴板标准格式常量
_CF_TEXT = 1
_CF_BITMAP = 2
_CF_METAFILEPICT = 3
_CF_TIFF = 6
_CF_OEMTEXT = 7
_CF_DIB = 8
_CF_RIFF = 11
_CF_WAVE = 12
_CF_UNICODETEXT = 13
_CF_ENHMETAFILE = 14
_CF_HDROP = 15
_CF_DIBV5 = 17

_TEXT_FORMATS = {_CF_TEXT, _CF_OEMTEXT, _CF_UNICODETEXT}
_BINARY_FORMATS = {_CF_DIB, _CF_DIBV5, _CF_TIFF, _CF_RIFF, _CF_WAVE}


@dataclass
class ClipboardSnapshot:
    """剪贴板快照（支持 Win32 多格式或跨平台纯文本备份）"""
    win32_formats: Dict[int, Any] = field(default_factory=dict)
    text: Optional[str] = None
    has_non_text: bool = False
    restorable: bool = False


def get_clipboard_lock() -> threading.Lock:
    """返回全局剪贴板互斥锁（供同步调用方如 llm_get_selection 共用）"""
    return _CLIPBOARD_LOCK


def get_restore_delay(override: Optional[float] = None) -> float:
    """获取粘贴后恢复剪贴板的延迟秒数（默认 0.35s）"""
    raw = override if override is not None else getattr(Config, 'clipboard_restore_delay', 0.35)
    try:
        delay = float(raw)
    except (TypeError, ValueError):
        delay = 0.35
    return max(0.05, min(delay, 5.0))


def _pack_hdrop(paths) -> bytes:
    """将 pywin32 返回的文件路径元组重新封装为 Win32 Unicode DROPFILES 字节块"""
    joined = '\0'.join(str(p) for p in paths) + '\0\0'
    # DROPFILES: pFiles=20, pt=(0,0), fNC=0, fWide=1
    return struct.pack('<IiiII', 20, 0, 0, 0, 1) + joined.encode('utf-16-le')


def _snapshot_win32() -> Optional[ClipboardSnapshot]:
    """尝试通过 win32clipboard 抓取当前剪贴板全部可安全恢复的格式；不可用时返回 None"""
    if sys.platform != 'win32':
        return None
    try:
        import win32clipboard
    except ImportError:
        return None

    opened = False
    for _ in range(5):
        try:
            win32clipboard.OpenClipboard()
            opened = True
            break
        except Exception:
            time.sleep(0.01)
    if not opened:
        return None

    snap = ClipboardSnapshot()
    try:
        fmt = win32clipboard.EnumClipboardFormats(0)
        while fmt:
            try:
                if fmt == _CF_UNICODETEXT:
                    data = win32clipboard.GetClipboardData(fmt)
                    if isinstance(data, str):
                        snap.text = data
                        snap.win32_formats[fmt] = data
                elif fmt in (_CF_TEXT, _CF_OEMTEXT):
                    data = win32clipboard.GetClipboardData(fmt)
                    if isinstance(data, (bytes, bytearray)):
                        snap.win32_formats[fmt] = bytes(data)
                elif fmt == _CF_HDROP:
                    snap.has_non_text = True
                    data = win32clipboard.GetClipboardData(fmt)
                    if isinstance(data, (tuple, list)) and data:
                        snap.win32_formats[fmt] = _pack_hdrop(data)
                elif fmt in _BINARY_FORMATS or fmt >= 0xC000:
                    snap.has_non_text = True
                    data = win32clipboard.GetClipboardData(fmt)
                    if isinstance(data, (bytes, bytearray)):
                        snap.win32_formats[fmt] = bytes(data)
                    elif isinstance(data, str):
                        snap.win32_formats[fmt] = data
                else:
                    # 句柄型非文本格式（如 CF_BITMAP / CF_ENHMETAFILE）无法直接拷贝字节
                    snap.has_non_text = True
            except Exception:
                if fmt not in _TEXT_FORMATS:
                    snap.has_non_text = True
            fmt = win32clipboard.EnumClipboardFormats(fmt)
    finally:
        try:
            win32clipboard.CloseClipboard()
        except Exception:
            pass

    snap.restorable = bool(snap.win32_formats)
    return snap


def _restore_win32(snap: ClipboardSnapshot) -> bool:
    """用 win32clipboard 原子恢复快照里的全部格式"""
    if sys.platform != 'win32' or not snap.win32_formats:
        return False
    try:
        import win32clipboard
    except ImportError:
        return False

    opened = False
    for _ in range(5):
        try:
            win32clipboard.OpenClipboard()
            opened = True
            break
        except Exception:
            time.sleep(0.01)
    if not opened:
        return False

    restored = 0
    try:
        win32clipboard.EmptyClipboard()
        for fmt, data in snap.win32_formats.items():
            try:
                win32clipboard.SetClipboardData(fmt, data)
                restored += 1
            except Exception as e:
                logger.debug(f"恢复剪贴板格式 {fmt} 失败: {e}")
    finally:
        try:
            win32clipboard.CloseClipboard()
        except Exception:
            pass
    return restored > 0


def _decode_clipboard_bytes(clipboard_data: Any) -> Optional[str]:
    if isinstance(clipboard_data, str):
        return clipboard_data
    if isinstance(clipboard_data, (bytes, bytearray)):
        for encoding in CLIPBOARD_ENCODINGS:
            try:
                return bytes(clipboard_data).decode(encoding)
            except UnicodeDecodeError:
                continue
    return None


def snapshot_clipboard() -> ClipboardSnapshot:
    """
    安全拍摄剪贴板快照（调用方应持有 _CLIPBOARD_LOCK）。

    Windows 下优先使用 Win32 API 备份全格式（文本/图片/文件/HTML 等）；
    不可用时回退至 pyclip 文本读取，遇到非文本内容标记 has_non_text=True 且绝不伪造空字符串。
    """
    win32_snap = _snapshot_win32()
    if win32_snap is not None:
        return win32_snap

    try:
        raw = pyclip.paste()
        decoded = _decode_clipboard_bytes(raw)
        if decoded is not None:
            return ClipboardSnapshot(text=decoded, has_non_text=False, restorable=bool(decoded))
        return ClipboardSnapshot(text=None, has_non_text=True, restorable=False)
    except Exception as e:
        logger.debug(f"剪贴板文本快照失败（可能含图片/文件等非文本格式）: {e}")
        return ClipboardSnapshot(text=None, has_non_text=True, restorable=False)


def restore_clipboard_snapshot(snap: Optional[ClipboardSnapshot]) -> bool:
    """
    安全恢复剪贴板快照（调用方应持有 _CLIPBOARD_LOCK）。

    若原剪贴板为无法序列化的非文本内容，绝不调用 pyclip.copy('') 清空剪贴板。
    """
    if snap is None:
        return False
    if snap.win32_formats and _restore_win32(snap):
        logger.debug(f"剪贴板已按全格式恢复（{len(snap.win32_formats)} 种格式）")
        return True
    if snap.text:
        try:
            pyclip.copy(snap.text)
            logger.debug("剪贴板文本已恢复")
            return True
        except Exception as e:
            logger.warning(f"恢复剪贴板文本失败: {e}")
            return False
    if snap.has_non_text:
        logger.debug("原剪贴板为非文本内容且无法二进制恢复，已跳过空串覆盖")
    return False


def safe_paste() -> str:
    """
    安全地从剪贴板读取并解码文本

    尝试多种编码方式，确保能够正确读取

    Returns:
        解码后的文本字符串，失败返回空字符串
    """
    try:
        clipboard_data = pyclip.paste()
        decoded = _decode_clipboard_bytes(clipboard_data)
        if decoded is not None:
            return decoded

        logger.debug(f"剪贴板解码失败，尝试了编码: {CLIPBOARD_ENCODINGS}")
        return ""

    except Exception as e:
        logger.warning(f"剪贴板读取失败: {e}")
        return ""


def safe_copy(content: str) -> bool:
    """
    安全地复制内容到剪贴板

    Args:
        content: 要复制的内容

    Returns:
        是否成功
    """
    if not content:
        return False

    try:
        pyclip.copy(content)
        logger.debug(f"剪贴板写入成功，长度: {len(content)}")
        return True
    except Exception as e:
        logger.warning(f"剪贴板写入失败: {e}")
        return False


def copy_to_clipboard(content: str):
    """
    复制内容到剪贴板（兼容旧 API）

    Args:
        content: 要复制的内容
    """
    safe_copy(content)


@contextmanager
def save_and_restore_clipboard():
    """
    线程安全的剪贴板保存/恢复上下文管理器

    用法:
        with save_and_restore_clipboard():
            pyclip.copy("临时内容")
    """
    with _CLIPBOARD_LOCK:
        snap = snapshot_clipboard()
        try:
            yield snap
        finally:
            restore_clipboard_snapshot(snap)


def _send_paste_shortcut() -> None:
    controller = keyboard.Controller()
    if platform.system() == 'Darwin':
        with controller.pressed(keyboard.Key.cmd):
            controller.tap('v')
    else:
        with controller.pressed(keyboard.Key.ctrl):
            controller.tap('v')


async def paste_text(
    text: str,
    restore_clipboard: bool = True,
    restore_delay: Optional[float] = None,
):
    """
    通过模拟 Ctrl+V 粘贴文本（全局互斥锁串行化 + 全格式剪贴板保护 + 可配置恢复延迟）

    Args:
        text: 要粘贴的文本
        restore_clipboard: 粘贴后是否恢复原剪贴板内容
        restore_delay: 粘贴后等待恢复的秒数（None 则读取 Config.clipboard_restore_delay，默认 0.35s）
    """
    if not text:
        return

    delay = get_restore_delay(restore_delay)

    await asyncio.to_thread(_CLIPBOARD_LOCK.acquire)
    try:
        snap = snapshot_clipboard() if restore_clipboard else None
        try:
            pyclip.copy(text)
            logger.debug(f"已复制文本到剪贴板，长度: {len(text)}")
            _send_paste_shortcut()
            logger.debug("已发送粘贴命令 (Ctrl+V)")
        finally:
            if restore_clipboard and snap is not None and (snap.restorable or snap.text):
                await asyncio.sleep(delay)
                restore_clipboard_snapshot(snap)
    finally:
        _CLIPBOARD_LOCK.release()
