"""
LLM 客户端池

功能：
1. 线程安全地缓存 OpenAI / Ollama 客户端实例
2. 缓存键纳入 provider、api_url、api_key 摘要与超时，防止不同角色串用 Key
3. 严禁非 openai 提供商缺失 api_url 时回退到 OpenAI 默认地址导致 Key 外泄
4. clear() 时关闭底层 HTTP 客户端连接池，避免 socket 泄漏
"""
from __future__ import annotations

import hashlib
import threading
from typing import Any, Dict, Tuple

from . import logger
from .llm_constants import APIConfig

# openai / ollama / httpx 在第一次真正建客户端时才导入：避免拖慢纯听写启动速度


def _close_client_safely(client: Any) -> None:
    """尽最大努力关闭 OpenAI / Ollama / httpx 底层连接池，绝不抛出。"""
    for target in (client, getattr(client, '_client', None)):
        close_fn = getattr(target, 'close', None)
        if callable(close_fn):
            try:
                close_fn()
                return
            except Exception as e:      # noqa: BLE001
                logger.debug(f"关闭 LLM 客户端连接池失败: {e}")


class ClientPool:
    """线程安全的 LLM 客户端池"""

    def __init__(self):
        self._lock = threading.RLock()
        self._clients: Dict[Tuple[str, str, str, float], Any] = {}

    def get_client(self, provider: str, api_url: str = '', api_key: str = '') -> Any:
        """获取 LLM 客户端（线程安全带缓存）

        Args:
            provider: API 提供商（如 'ollama', 'openai', 'deepseek'）
            api_url: API 地址（可选，优先使用此值）
            api_key: API Key（可选）

        Returns:
            OpenAI 或 ollama.Client 客户端实例
        """
        norm_provider = str(provider or '').strip().lower()
        final_url = str(api_url or '').strip() or APIConfig.DEFAULT_API_URLS.get(norm_provider, '')

        # 非 openai 提供商缺失 base_url 时必须显式报错，绝不允许 OpenAI(base_url=None) 把第三方 Key 发往 api.openai.com
        if norm_provider != 'openai' and not final_url:
            raise ValueError(
                f"提供商 '{provider}' 没有默认 API 地址，请在角色配置中显式填写 api_url"
            )

        final_key = str(api_key or '').strip() or APIConfig.DEFAULT_API_KEYS.get(norm_provider, '')
        if final_key:
            try:
                from core.client.stt.env import register_secret
                register_secret(final_key)
            except Exception:
                pass

        read_timeout = float(APIConfig.DEFAULT_TIMEOUTS.get(norm_provider, APIConfig.DEFAULT_TIMEOUT))
        key_digest = hashlib.sha256(final_key.encode('utf-8')).hexdigest()
        cache_key = (norm_provider, final_url, key_digest, read_timeout)

        with self._lock:
            existing = self._clients.get(cache_key)
            if existing is not None:
                return existing

            if norm_provider == 'ollama':
                from ollama import Client as OllamaClient
                client = OllamaClient(
                    host=final_url,
                    timeout=read_timeout,
                )
            else:
                import openai
                from openai import OpenAI
                # openai 3.x 迁移至 httpx2，优先使用 openai 导出的 Timeout 类型以同时兼容 httpx / httpx2
                timeout_cls = getattr(openai, 'Timeout', None)
                if timeout_cls is None:
                    import httpx
                    timeout_cls = httpx.Timeout
                http_timeout = timeout_cls(read_timeout, connect=APIConfig.DEFAULT_CONNECT_TIMEOUT)
                client = OpenAI(
                    base_url=final_url or None,
                    api_key=final_key,
                    timeout=http_timeout,
                )

            self._clients[cache_key] = client
            return client

    def clear(self) -> None:
        """清空客户端缓存并关闭全部底层连接池"""
        with self._lock:
            old_clients = list(self._clients.values())
            self._clients.clear()
        for client in old_clients:
            _close_client_safely(client)

    close = clear
