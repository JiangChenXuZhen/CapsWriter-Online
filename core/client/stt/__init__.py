# coding: utf-8
"""
云端识别（阿里云百炼 Fun-ASR / Qwen-Audio，或 Gemini 3.5 Transcribe）

模块架构：
- options: 识别选项、语言映射、互斥规则校验
- errors: 带中文提示的异常
- aliyun: 阿里云百炼实时识别（WebSocket；流式和整段共用，常驻连接、热词表）
- gemini_sync: 同步端点（Interactions API，REST）
- gemini_live: 流式端点（Live API，经 google-genai SDK）
- fake: 返回固定文本的后端，离线测试用
- session: 一次按住说话的会话（Live 失败自动回退 Sync）
- manager: 后端生命周期、预热、选项构造
"""

from .. import logger

from .errors import (
    SttError, SttConfigError, SttAuthError, SttNetworkError, SttTimeoutError,
    SttRateLimitError, SttServerError, SttBadRequestError,
)
from .options import SttOptions, resolve_language
from .base import SttBackend, LiveSession, SttResult

__all__ = [
    'logger',
    'SttError', 'SttConfigError', 'SttAuthError', 'SttNetworkError', 'SttTimeoutError',
    'SttRateLimitError', 'SttServerError', 'SttBadRequestError',
    'SttOptions', 'resolve_language',
    'SttBackend', 'LiveSession', 'SttResult',
    'DictationSession', 'SttManager',
]


def __getattr__(name):
    """
    DictationSession / SttManager 按需加载：它们会带进 numpy、scipy 等重依赖（约 1 秒），
    只用到错误类型、选项、API Key 的模块（如界面）不必为此等待。
    """
    if name == 'DictationSession':
        from .session import DictationSession
        return DictationSession
    if name == 'SttManager':
        from .manager import SttManager
        return SttManager
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
