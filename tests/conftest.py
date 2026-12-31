# coding: utf-8
import gc
import os
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 先把真实 Key（若有）存起来，再把进程内的 Key 强制换成假的：
# 单元测试绝不会带着真 Key 联网，断言里的 Key 脱敏检查也才有意义
_REAL_KEY = os.environ.get('GEMINI_API_KEY', '')
os.environ['GEMINI_API_KEY'] = 'test-key-not-real'

# 阿里云同理：真 Key 可能在系统环境变量（ALIYUN-APIKEY），也可能只在注册表里
from core.client.stt import env as _env  # noqa: E402
_REAL_ALIYUN_KEY = _env.find_api_key('aliyun')
os.environ['ALIYUN-APIKEY'] = 'test-aliyun-key-not-real'
os.environ.pop('DASHSCOPE_API_KEY', None)

# 不让程序目录里的 .env（若有）把假 Key 换回真 Key，也不让注册表里的真 Key 补进来
_env._loaded = True
_env._REGISTRY_FALLBACK = False

# 默认服务商已经是阿里云；既有测试按 Gemini 写的，统一固定成 Gemini，阿里云的用例用 aliyun_provider 夹具切换
from config_client import ClientConfig as _Config  # noqa: E402
_Config.stt_provider = 'gemini'


@pytest.fixture
def real_key(monkeypatch):
    """集成测试用：恢复真实 Key；没开 RUN_INTEGRATION 或没有 Key 时跳过"""
    if os.environ.get('RUN_INTEGRATION') != '1':
        pytest.skip('设置 RUN_INTEGRATION=1 才跑联网集成测试')
    if not _REAL_KEY:
        pytest.skip('没有可用的 GEMINI_API_KEY')
    monkeypatch.setenv('GEMINI_API_KEY', _REAL_KEY)
    return _REAL_KEY


@pytest.fixture
def aliyun_provider(monkeypatch):
    """把识别服务商切到阿里云（用例结束后自动还原）"""
    monkeypatch.setattr(_Config, 'stt_provider', 'aliyun')
    monkeypatch.setattr(_Config, 'aliyun_model', 'fun-asr-realtime')
    return _Config


@pytest.fixture
def real_aliyun_key(monkeypatch):
    """集成测试用：恢复真实的阿里云 Key；没开 RUN_INTEGRATION 或没有 Key 时跳过"""
    if os.environ.get('RUN_INTEGRATION') != '1':
        pytest.skip('设置 RUN_INTEGRATION=1 才跑联网集成测试')
    if not _REAL_ALIYUN_KEY:
        pytest.skip('没有可用的阿里云 Key（ALIYUN-APIKEY）')
    monkeypatch.setenv('ALIYUN-APIKEY', _REAL_ALIYUN_KEY)
    return _REAL_ALIYUN_KEY


@pytest.fixture
def restore_config():
    """测试里会改 Config（经 settings.apply / save），结束后还原"""
    from core.client import settings as _settings
    saved = _settings.current()
    yield
    for k, v in saved.items():
        setattr(_settings.Config, k, v)


@pytest.fixture(autouse=True)
def _collect_tk_garbage_on_main_thread():
    """在主线程 teardown 时及时回收残留 Tk 封装对象，防止后续后台线程触发 GC 引发 Windows 0x80000003 (Tcl_AsyncDelete) 崩溃"""
    yield
    if 'tkinter' in sys.modules and threading.current_thread() is threading.main_thread():
        gc.collect()
