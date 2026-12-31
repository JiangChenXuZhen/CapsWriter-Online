# coding: utf-8
"""
API Key 读取与日志脱敏

Key 只从环境变量 / .env 读取，绝不写进代码、不进日志。
识别服务商（Config.stt_provider）不同，读的变量也不同：
  - aliyun : ALIYUN-APIKEY（找不到再依次找 DASHSCOPE_API_KEY）
  - gemini : GEMINI_API_KEY
"""

from __future__ import annotations

import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import List, Set

from config_client import BASE_DIR, ClientConfig as Config

from .errors import SttAuthError

_loaded = False

# 进程环境里没有时，再去注册表里的用户 / 系统环境变量找一遍：
# 刚在系统设置里添加的变量，要重新登录或重启「资源管理器」后才会传给新进程，这样免得用户为此重启
_REGISTRY_FALLBACK = sys.platform == 'win32'
_REGISTRY_CACHE_SECONDS = 20.0
_registry_cache: dict = {}

# 运行期内出现过的敏感凭证集合（包含已轮换的旧 Key、LLM 角色 Key 等）
_secrets_lock = threading.Lock()
_known_secrets: Set[str] = set()
_MIN_SECRET_LEN = 6

# 常见 LLM / STT 环境变量名与后缀规则
_EXTRA_SECRET_ENVS = (
    'DEEPSEEK_API_KEY', 'OPENAI_API_KEY', 'ANTHROPIC_API_KEY', 'CLAUDE_API_KEY',
    'MOONSHOT_API_KEY', 'ZHIPU_API_KEY', 'VOLCENGINE_API_KEY', 'CEREBRAS_API_KEY',
    'ARK_API_KEY', 'DASHSCOPE_API_KEY', 'ALIYUN-APIKEY', 'GEMINI_API_KEY',
)
_SECRET_ENV_SUFFIXES = ('_API_KEY', '_APIKEY', '-APIKEY', '_ACCESS_TOKEN', '_SECRET_KEY')

_REDACT_PATTERNS = (
    (re.compile(r'\bsk-[A-Za-z0-9_-]{8,}'), 'sk-***'),
    (re.compile(r'\bAIza[0-9A-Za-z_-]{16,}'), 'AIza***'),
    (re.compile(r'(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}'), r'\1***'),
    (re.compile(r'(?i)([?&](?:api_?key|key|token)=)[^&\s\'")\]]+'), r'\1***'),
    (re.compile(r'(?i)(\b(?:api[_-]?key|x-api-key|authorization)\s*[:=]\s*["\']?)(?!\*\*\*)[^\s"\',;\}\]]{8,}'), r'\1***'),
)


def register_secret(value: str) -> None:
    """登记敏感密钥以便全局日志/事件脱敏（忽略过短占位值）。"""
    if not isinstance(value, str):
        return
    cleaned = value.strip()
    if len(cleaned) < _MIN_SECRET_LEN or cleaned.lower() in {'ollama', 'lmstudio'}:
        return
    with _secrets_lock:
        _known_secrets.add(cleaned)


def _iter_active_secrets() -> List[str]:
    secrets_set: Set[str] = set()
    with _secrets_lock:
        secrets_set.update(_known_secrets)

    for prov in ('aliyun', 'gemini'):
        for name in key_env_names(prov):
            val = os.environ.get(name, '').strip() or (_registry_cache.get(name) or (0, ''))[1]
            if val:
                secrets_set.add(val)

    for name in _EXTRA_SECRET_ENVS:
        val = os.environ.get(name, '').strip()
        if len(val) >= _MIN_SECRET_LEN:
            secrets_set.add(val)

    for env_name, env_val in list(os.environ.items()):
        upper = env_name.upper()
        if upper.endswith(_SECRET_ENV_SUFFIXES):
            cleaned = str(env_val).strip()
            if len(cleaned) >= 8:
                secrets_set.add(cleaned)

    # 长的先替换，避免短子串破坏长密钥脱敏
    return sorted(secrets_set, key=len, reverse=True)


def provider() -> str:
    """当前识别服务商：'aliyun' 或 'gemini'（fake 后端测试时也按配置走）"""
    return 'gemini' if str(Config.stt_provider).lower() == 'gemini' else 'aliyun'


def provider_label(prov: str | None = None) -> str:
    return '阿里云百炼' if (prov or provider()) == 'aliyun' else 'Google Gemini'


def key_env_name(prov: str | None = None) -> str:
    """界面里填的 Key 写进 .env 时用的变量名（优先级最高的那个）"""
    return Config.aliyun_api_key_env if (prov or provider()) == 'aliyun' else Config.api_key_env


def key_env_names(prov: str | None = None) -> List[str]:
    """当前服务商可接受的全部环境变量名，按优先级排序"""
    prov = prov or provider()
    if prov == 'aliyun':
        names = [Config.aliyun_api_key_env, *Config.aliyun_api_key_fallback_envs]
    else:
        names = [Config.api_key_env]
    return [n for n in names if n]


def load_env() -> None:
    """
    加载程序目录的 .env（幂等）

    .env 里「非空」的值优先于系统环境变量（界面里填的 Key 写在这里，应当比系统里的旧 Key 优先）；
    空值（比如刚从 .env.example 复制来、还没填的 GEMINI_API_KEY=）不会把系统环境变量冲掉。
    """
    global _loaded
    if _loaded:
        return
    _loaded = True
    try:
        from dotenv import dotenv_values
        for name, value in dotenv_values(Path(BASE_DIR) / '.env').items():
            if value and value.strip():
                cleaned = value.strip()
                os.environ[name] = cleaned
                if name.upper().endswith(_SECRET_ENV_SUFFIXES) or name in _EXTRA_SECRET_ENVS:
                    register_secret(cleaned)
    except ImportError:
        pass


def _from_registry(name: str) -> str:
    """读注册表里的环境变量（用户级优先，其次系统级）；结果缓存几十秒"""
    if not _REGISTRY_FALLBACK:
        return ''
    now = time.time()
    hit = _registry_cache.get(name)
    if hit and now - hit[0] < _REGISTRY_CACHE_SECONDS:
        return hit[1]
    value = ''
    try:
        import winreg
        for hive, path in ((winreg.HKEY_CURRENT_USER, 'Environment'),
                           (winreg.HKEY_LOCAL_MACHINE,
                            r'SYSTEM\CurrentControlSet\Control\Session Manager\Environment')):
            try:
                with winreg.OpenKey(hive, path) as k:
                    value = str(winreg.QueryValueEx(k, name)[0]).strip()
            except OSError:
                continue
            if value:
                break
    except ImportError:
        pass
    _registry_cache[name] = (now, value)
    return value


def find_api_key(prov: str | None = None) -> str:
    """当前（或指定）服务商的 Key；没有返回空串"""
    load_env()
    for name in key_env_names(prov):
        value = os.environ.get(name, '').strip() or _from_registry(name)
        if value:
            register_secret(value)
            return value
    return ''


def get_api_key() -> str:
    """读取当前服务商的 API Key；缺失时抛 SttAuthError"""
    key = find_api_key()
    if not key:
        name = key_env_name()
        raise SttAuthError(
            f'环境变量 {name} 未设置',
            user_message=f'未找到{provider_label()} API Key：请在界面「设置」页填入（或在 .env 里写 {name}=你的Key）',
        )
    return key


def redact(text: str) -> str:
    """把文本里出现的任何 STT/LLM Key、Bearer、URL key 参数与常见密钥前缀替换掉，避免进入日志或界面事件"""
    if not text or not isinstance(text, str):
        return text
    for secret in _iter_active_secrets():
        if secret in text:
            text = text.replace(secret, '***')
    for pattern, repl in _REDACT_PATTERNS:
        text = pattern.sub(repl, text)
    return text
