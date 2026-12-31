# coding: utf-8
"""启动路径不能加载没用的重依赖（每个都要多花 1 秒以上的启动时间）"""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# 纯听写用不到：scipy（已改用 numpy）、openai / ollama（大模型润色时才按需导入）、google.genai（只有选 Gemini 才用）
HEAVY = ('scipy', 'openai', 'ollama', 'google.genai')

PROBE = r'''
import sys
sys.path.insert(0, {root!r})
from core.client import CapsWriterClient          # 客户端启动时导入的全部模块
from core.client.llm.llm_exceptions import wrap_openai_error
heavy = [m for m in {heavy!r} if m in sys.modules]
print("LOADED=" + ",".join(heavy))
'''


def test_startup_does_not_import_heavy_libs():
    p = subprocess.run([sys.executable, '-c', PROBE.format(root=str(ROOT), heavy=HEAVY)],
                       capture_output=True, text=True, cwd=ROOT, timeout=120)
    assert p.returncode == 0, p.stderr[-2000:]
    loaded = [ln for ln in p.stdout.splitlines() if ln.startswith('LOADED=')]
    assert loaded == ['LOADED='], f'启动时不该加载：{loaded}'


def test_openai_errors_still_wrapped():
    """延迟导入 openai 之后，出错时仍能把 openai 的异常包装成自己的类型"""
    openai = pytest.importorskip('openai')
    import httpx
    from core.client.llm.llm_exceptions import (
        AuthenticationErrorWrapper, ConnectionErrorWrapper, OpenAIErrorWrapper, wrap_openai_error,
    )
    req = httpx.Request('POST', 'https://example.invalid/v1/chat/completions')
    auth = openai.AuthenticationError('bad key', response=httpx.Response(401, request=req), body=None)
    assert isinstance(wrap_openai_error(auth, 'deepseek'), AuthenticationErrorWrapper)
    assert isinstance(wrap_openai_error(openai.APIConnectionError(request=req), 'deepseek'), ConnectionErrorWrapper)
    assert type(wrap_openai_error(ValueError('x'), 'deepseek')) is OpenAIErrorWrapper


def test_client_pool_builds_lazily():
    pytest.importorskip('openai')
    from core.client.llm.llm_client_pool import ClientPool
    pool = ClientPool()
    c1 = pool.get_client('deepseek', 'https://example.invalid/v1', 'sk-test')
    assert c1 is pool.get_client('deepseek', 'https://example.invalid/v1', 'sk-test')     # 带缓存
    assert type(c1).__name__ == 'OpenAI'
