# coding: utf-8
"""
剪贴板工具模块

提供统一的线程安全剪贴板操作接口，包括：
1. 统一互斥锁，避免并发粘贴与 LLM 读选区互相踩踏
2. Windows 下全格式（文本 / 图片 DIB / 文件列表 HDROP / 富文本注册格式）快照与恢复，绝不以空串清空非文本剪贴板
3. 安全读写剪贴板文本（支持多种编码）
4. 64 位安全 Win32 SendInput 发送虚拟键码 Ctrl+V（含扫描码）+ GetClipboardSequenceNumber 写入校验 + 40ms 缓冲
5. 前台管理员提权窗口（UIPI）感知：被拦截或发送失败时保留识别文本在剪贴板并在悬浮条明确提示
"""
from __future__ import annotations

import asyncio
import ctypes
from ctypes import wintypes
import os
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
from core.client.events import bus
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

# Win32 SendInput / UIPI 常量
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
VK_CONTROL = 0x11
VK_V = 0x56
MAPVK_VK_TO_VSC = 0

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TokenElevation = 20
ERROR_ACCESS_DENIED = 5

# 剪贴板写入校验与稳定缓冲时间（秒）
CLIPBOARD_VERIFY_TIMEOUT = 0.10
CLIPBOARD_VERIFY_INTERVAL = 0.005
CLIPBOARD_SETTLE_DELAY = 0.04

UIPI_NOTICE_MESSAGE = '目标窗口为管理员权限，文本已保留在剪贴板，请手动 Ctrl+V'
PASTE_FAIL_NOTICE_MESSAGE = '粘贴快捷键发送失败，文本已保留在剪贴板，请手动 Ctrl+V'


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ('dx', wintypes.LONG),
        ('dy', wintypes.LONG),
        ('mouseData', wintypes.DWORD),
        ('dwFlags', wintypes.DWORD),
        ('time', wintypes.DWORD),
        ('dwExtraInfo', ctypes.c_size_t),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ('wVk', wintypes.WORD),
        ('wScan', wintypes.WORD),
        ('dwFlags', wintypes.DWORD),
        ('time', wintypes.DWORD),
        ('dwExtraInfo', ctypes.c_size_t),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ('uMsg', wintypes.DWORD),
        ('wParamL', wintypes.WORD),
        ('wParamH', wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ('mi', _MOUSEINPUT),
        ('ki', _KEYBDINPUT),
        ('hi', _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [
        ('type', wintypes.DWORD),
        ('union', _INPUT_UNION),
    ]


_WIN32_APIS = None
_WIN32_LOCK = threading.Lock()


def _configure_clipboard_win32():
    """配置 64 位安全的 Win32 SendInput / 剪贴板序列号 / UIPI 权限检测 API（幂等）"""
    global _WIN32_APIS
    if sys.platform != 'win32':
        return None, None, None
    if _WIN32_APIS is not None:
        return _WIN32_APIS
    with _WIN32_LOCK:
        if _WIN32_APIS is not None:
            return _WIN32_APIS
        user32 = ctypes.WinDLL('user32', use_last_error=True)
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        advapi32 = ctypes.WinDLL('advapi32', use_last_error=True)

        user32.SendInput.argtypes = [wintypes.UINT, ctypes.c_void_p, ctypes.c_int]
        user32.SendInput.restype = wintypes.UINT

        user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
        user32.MapVirtualKeyW.restype = wintypes.UINT

        user32.GetClipboardSequenceNumber.argtypes = []
        user32.GetClipboardSequenceNumber.restype = wintypes.DWORD

        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND

        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD

        kernel32.GetCurrentProcess.argtypes = []
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE

        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE

        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        advapi32.OpenProcessToken.restype = wintypes.BOOL

        advapi32.GetTokenInformation.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        advapi32.GetTokenInformation.restype = wintypes.BOOL

        _WIN32_APIS = (user32, kernel32, advapi32)
        return _WIN32_APIS


def _is_process_elevated(proc_handle, advapi32, kernel32) -> Optional[bool]:
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(proc_handle, TOKEN_QUERY, ctypes.byref(token)):
        return None
    try:
        elev = wintypes.DWORD(0)
        ret_len = wintypes.DWORD(0)
        ok = advapi32.GetTokenInformation(
            token,
            TokenElevation,
            ctypes.byref(elev),
            ctypes.sizeof(elev),
            ctypes.byref(ret_len),
        )
        if not ok:
            return None
        return bool(elev.value)
    finally:
        kernel32.CloseHandle(token)


def is_foreground_elevated() -> bool:
    """
    检测当前进程是否会被 Windows UIPI 拦截向前台窗口注入按键。

    仅当「当前进程非管理员提权」且「前台窗口所属进程为管理员提权（或 OpenProcess 返回
    ERROR_ACCESS_DENIED）」时返回 True；非 Windows、同进程或当前已是管理员则返回 False。
    """
    if sys.platform != 'win32':
        return False
    try:
        user32, kernel32, advapi32 = _configure_clipboard_win32()
        if user32 is None or kernel32 is None or advapi32 is None:
            return False

        # 当前进程本身已提权时，UIPI 不会拦截向管理员窗口注入输入
        self_elevated = _is_process_elevated(kernel32.GetCurrentProcess(), advapi32, kernel32)
        if self_elevated is True:
            return False

        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False

        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        fg_pid = int(pid.value)
        if fg_pid <= 0 or fg_pid == os.getpid():
            return False

        ctypes.set_last_error(0)
        hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, fg_pid)
        if not hproc:
            err = ctypes.get_last_error()
            return err == ERROR_ACCESS_DENIED
        try:
            fg_elevated = _is_process_elevated(hproc, advapi32, kernel32)
            return fg_elevated is True
        finally:
            kernel32.CloseHandle(hproc)
    except Exception as e:  # noqa: BLE001
        logger.debug(f"检测前台窗口提权状态失败: {e}")
        return False


def _get_clipboard_sequence() -> Optional[int]:
    if sys.platform != 'win32':
        return None
    try:
        user32, _, _ = _configure_clipboard_win32()
        if user32 is None:
            return None
        return int(user32.GetClipboardSequenceNumber())
    except Exception:  # noqa: BLE001
        return None


def _build_paste_inputs(user32) -> Any:
    """构建 64 位安全 Win32 SendInput 的 Ctrl+V 虚拟键码序列（含扫描码）"""
    scan_ctrl = int(user32.MapVirtualKeyW(VK_CONTROL, MAPVK_VK_TO_VSC) or 0)
    scan_v = int(user32.MapVirtualKeyW(VK_V, MAPVK_VK_TO_VSC) or 0)
    seq = (
        (VK_CONTROL, scan_ctrl, 0),
        (VK_V, scan_v, 0),
        (VK_V, scan_v, KEYEVENTF_KEYUP),
        (VK_CONTROL, scan_ctrl, KEYEVENTF_KEYUP),
    )
    arr = (_INPUT * len(seq))()
    for idx, (vk, scan, flags) in enumerate(seq):
        arr[idx].type = INPUT_KEYBOARD
        arr[idx].union.ki.wVk = vk
        arr[idx].union.ki.wScan = scan
        arr[idx].union.ki.dwFlags = flags
        arr[idx].union.ki.time = 0
        arr[idx].union.ki.dwExtraInfo = 0
    return arr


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


def _send_paste_shortcut() -> bool:
    """
    发送系统粘贴快捷键：
    - Windows：64 位安全 Win32 SendInput 发送 VK_CONTROL + VK_V（带扫描码），
      彻底免疫输入法激活 / CapsLock / 终端误识别；返回是否全部事件成功入队。
    - macOS / Linux：使用 pynput 发送 Cmd+V / Ctrl+V。
    """
    if sys.platform == 'win32':
        user32, _, _ = _configure_clipboard_win32()
        if user32 is None:
            return False
        arr = _build_paste_inputs(user32)
        expected = len(arr)
        try:
            sent = int(user32.SendInput(expected, ctypes.byref(arr), ctypes.sizeof(_INPUT)))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Win32 SendInput 发送 Ctrl+V 异常: {e}")
            return False
        if sent != expected:
            logger.warning(f"Win32 SendInput 发送 Ctrl+V 不完整（{sent}/{expected}），可能被 UIPI 拦截")
            return False
        return True

    controller = keyboard.Controller()
    if platform.system() == 'Darwin':
        with controller.pressed(keyboard.Key.cmd):
            controller.tap('v')
    else:
        with controller.pressed(keyboard.Key.ctrl):
            controller.tap('v')
    return True


async def _wait_clipboard_ready(seq_before: Optional[int], expected_text: str) -> None:
    """等待剪贴板序列号变化确认写入落地（最多 100ms），再缓冲 40ms 防第三方剪贴板工具竞态"""
    if seq_before is not None:
        deadline = time.monotonic() + CLIPBOARD_VERIFY_TIMEOUT
        while time.monotonic() < deadline:
            cur_seq = _get_clipboard_sequence()
            if cur_seq is not None and cur_seq != seq_before:
                break
            await asyncio.sleep(CLIPBOARD_VERIFY_INTERVAL)
    if CLIPBOARD_SETTLE_DELAY > 0:
        await asyncio.sleep(CLIPBOARD_SETTLE_DELAY)


async def paste_text(
    text: str,
    restore_clipboard: bool = True,
    restore_delay: Optional[float] = None,
):
    """
    通过模拟 Ctrl+V 粘贴文本（全局互斥锁串行化 + 全格式剪贴板保护 + 序列号校验 + UIPI 提权感知）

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
        uipi_blocked = is_foreground_elevated()
        snap = snapshot_clipboard() if restore_clipboard else None
        keep_in_clipboard = False
        try:
            seq_before = _get_clipboard_sequence()
            pyclip.copy(text)
            logger.debug(f"已复制文本到剪贴板，长度: {len(text)}")
            await _wait_clipboard_ready(seq_before, text)

            if uipi_blocked:
                keep_in_clipboard = True
                logger.warning("检测到前台窗口为管理员权限（UIPI），跳过 Ctrl+V 并将文本保留在剪贴板")
                bus.emit('notice', message=UIPI_NOTICE_MESSAGE, level='warn')
            else:
                sent = _send_paste_shortcut()
                if sent is False:
                    keep_in_clipboard = True
                    bus.emit('notice', message=PASTE_FAIL_NOTICE_MESSAGE, level='warn')
                else:
                    logger.debug("已发送粘贴命令 (Ctrl+V)")
        finally:
            if (
                restore_clipboard
                and not keep_in_clipboard
                and snap is not None
                and (snap.restorable or snap.text)
            ):
                await asyncio.sleep(delay)
                restore_clipboard_snapshot(snap)
    finally:
        _CLIPBOARD_LOCK.release()
