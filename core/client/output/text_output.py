# coding: utf-8
"""
文本输出模块

提供 TextOutput 类用于将识别结果输出到当前窗口。
"""

from __future__ import annotations

import asyncio
import ctypes
from ctypes import wintypes
import platform
import re
import struct
import sys
from typing import Optional

import keyboard

from config_client import ClientConfig as Config
from core.client.clipboard import paste_text
from core.client.clipboard.clipboard import UIPI_NOTICE_MESSAGE, is_foreground_elevated, safe_copy
from core.client.events import bus
from core.tools.window_detector import get_active_window_info
from . import logger


# 语义字符计数模式：匹配中文字、英文单词、数字
# 中文字（含日韩等）各算 1 个语义单元，英文连续字母算 1 个，连续数字算 1 个
_SEMANTIC_UNIT_RE = re.compile(
    r'[一-鿿㐀-䶿豈-﫿]'
    r'|[a-zA-Z]+'
    r'|\d+'
)

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
VK_RETURN = 0x0D
_SENDINPUT_CHUNK_UNITS = 64  # 每批最多 64 个 UTF-16 单元（128 条 INPUT 事件）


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


_SENDINPUT_CONFIGURED = False


def _configure_sendinput():
    global _SENDINPUT_CONFIGURED
    if sys.platform != 'win32':
        return None
    user32 = ctypes.windll.user32
    if not _SENDINPUT_CONFIGURED:
        user32.SendInput.argtypes = [wintypes.UINT, ctypes.c_void_p, ctypes.c_int]
        user32.SendInput.restype = wintypes.UINT
        _SENDINPUT_CONFIGURED = True
    return user32


def _build_unicode_inputs(text: str) -> list:
    """将文本按 UTF-16LE 编码单元构建 Win32 SendInput KEYBDINPUT 序列（兼容 emoji 代理对与换行）"""
    normalized = text.replace('\r\n', '\n').replace('\r', '\n')
    events = []
    for ch in normalized:
        if ch == '\n':
            events.append((VK_RETURN, 0, 0))
            events.append((VK_RETURN, 0, KEYEVENTF_KEYUP))
            continue
        raw = ch.encode('utf-16-le')
        units = struct.unpack(f'<{len(raw) // 2}H', raw)
        for code_unit in units:
            events.append((0, code_unit, KEYEVENTF_UNICODE))
            events.append((0, code_unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
    return events


def send_unicode_win32(text: str) -> bool:
    """
    通过 64 位安全 Win32 SendInput 分批注入 KEYEVENTF_UNICODE 事件。
    成功返回 True；非 Windows 或底层返回事件数不完整时返回 False 供调用方回退。
    """
    if not text:
        return True
    user32 = _configure_sendinput()
    if user32 is None:
        return False
    events = _build_unicode_inputs(text)
    if not events:
        return True
    cb_size = ctypes.sizeof(_INPUT)
    batch_size = _SENDINPUT_CHUNK_UNITS * 2
    try:
        for i in range(0, len(events), batch_size):
            chunk = events[i:i + batch_size]
            arr = (_INPUT * len(chunk))()
            for idx, (vk, scan, flags) in enumerate(chunk):
                arr[idx].type = INPUT_KEYBOARD
                arr[idx].union.ki.wVk = vk
                arr[idx].union.ki.wScan = scan
                arr[idx].union.ki.dwFlags = flags
                arr[idx].union.ki.time = 0
                arr[idx].union.ki.dwExtraInfo = 0
            sent = int(user32.SendInput(len(chunk), ctypes.byref(arr), cb_size))
            if sent != len(chunk):
                logger.warning(f"Win32 SendInput 仅发送 {sent}/{len(chunk)} 条事件，将回退 keyboard.write")
                return False
        return True
    except Exception as e:  # noqa: BLE001
        logger.debug(f"Win32 SendInput 批量注入失败，回退 keyboard.write: {e}")
        return False


def count_semantic_units(text: str) -> int:
    """计算语义字符数：中文字=1，英文单词=1，数字=1"""
    return len(_SEMANTIC_UNIT_RE.findall(text))



class TextOutput:
    """
    文本输出器
    
    提供文本输出功能，支持模拟打字和粘贴两种方式。
    """
    
    @staticmethod
    def strip_punc(text: str) -> str:
        """
        消除末尾最后一个标点

        语义字符数不超过 trash_punc_thresh 时去除末尾标点，
        超过时保留标点（长句正常说话场景）。
        在 trash_punc_apps 指定的应用中，不受阈值限制，必定去除。

        Args:
            text: 原始文本

        Returns:
            处理后的文本
        """
        if not text or not Config.trash_punc:
            return text

        # 检查是否在强制去标点的应用中
        force_strip = False
        if Config.trash_punc_apps:
            process_name = get_active_window_info().get('process_name', '').lower()
            if any(app.lower() == process_name for app in Config.trash_punc_apps):
                force_strip = True

        if not force_strip and Config.trash_punc_thresh > 0 and count_semantic_units(text) > Config.trash_punc_thresh:
            return text

        clean_text = re.sub(f"(?<=.)[{Config.trash_punc}]$", "", text)
        return clean_text
    
    async def output(self, text: str, paste: Optional[bool] = None) -> None:
        """
        输出识别结果
        
        根据配置选择使用模拟打字或粘贴方式输出文本。
        
        Args:
            text: 要输出的文本
            paste: 是否使用粘贴方式（None 表示使用配置值）
        """
        if not text:
            return
        
        # 确定输出方式
        if paste is None:
            paste = Config.paste
        
        if paste:
            await self._paste_text(text)
        else:
            self._type_text(text)
    
    async def _paste_text(self, text: str) -> None:
        """
        通过统一线程安全剪贴板通道粘贴输出文本（保留非文本剪贴板，遵循可配置恢复延迟）
        
        Args:
            text: 要粘贴的文本
        """
        logger.debug(f"使用粘贴方式输出文本，长度: {len(text)}")
        await paste_text(text, restore_clipboard=Config.restore_clip)
    
    def _type_text(self, text: str) -> None:
        """
        通过模拟打字方式输出文本

        Windows 下先检测前台管理员提权窗口（UIPI），若会拦截则将文本写入剪贴板并弹窗提示；
        否则优先使用 64 位安全 Win32 SendInput 批量注入 KEYEVENTF_UNICODE，
        非 Windows 或失败时回退 keyboard.write，并在回退也异常时写入剪贴板防丢字。

        Args:
            text: 要输出的文本
        """
        logger.debug(f"使用打字方式输出文本，长度: {len(text)}")
        if sys.platform == 'win32' and is_foreground_elevated():
            safe_copy(text)
            logger.warning("打字模式检测到前台窗口为管理员权限（UIPI），文本已保留在剪贴板")
            bus.emit('notice', message=UIPI_NOTICE_MESSAGE, level='warn')
            return
        if sys.platform == 'win32' and send_unicode_win32(text):
            return
        try:
            keyboard.write(text)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"模拟打字失败，文本已保留在剪贴板: {e}")
            safe_copy(text)
            bus.emit('notice', message='模拟打字失败，文本已保留在剪贴板，请手动 Ctrl+V', level='warn')
