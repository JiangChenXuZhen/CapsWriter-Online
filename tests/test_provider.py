# coding: utf-8
"""识别服务商切换：Key 查找顺序、设置读写、管理器建后端、整条听写会话（阿里云）"""

import asyncio
import os
import sys
import types

import pytest

from core.client import settings
from core.client.stt import aliyun, env
from core.client.stt.aliyun import AliyunBackend
from core.client.stt.errors import (SttAuthError, SttRateLimitError, SttServerError,
                                    SttSilentAudioError)


def test_error_short_messages_are_one_or_two_words():
    """底部提示条只放极简提示：2~4 个字，不出现 503 / 429 这类代码，也不放整段说明"""
    assert SttSilentAudioError().short == '静音'
    assert SttServerError().short == '云端忙'
    assert '503' not in SttServerError().short and '5xx' not in SttServerError().short
    assert '429' not in SttRateLimitError().short
    assert all(len(e().short) <= 6 for e in (SttSilentAudioError, SttServerError, SttRateLimitError, SttAuthError))


def test_notify_error_sends_short_notice_and_keeps_full_text_for_the_overview(monkeypatch):
    from core.client.stt import manager as manager_module
    events = []
    monkeypatch.setattr(manager_module.bus, 'emit', lambda name, **kw: events.append((name, kw)))
    mgr = object.__new__(manager_module.SttManager)          # 只测通知逻辑，不需要真的建后端
    mgr.notify_error(SttSilentAudioError())
    notice = [kw for name, kw in events if name == 'notice']
    assert notice == [{'message': '静音', 'level': 'warn'}]
    assert any(name == 'error' and '静音' in kw['message'] for name, kw in events)
from core.client.stt.manager import SttManager
from tests.test_aliyun import FakeServer, SECOND, fake_server_factory  # noqa: F401  (夹具复用)


# ---------------------------------------------------------------- Key 的查找

def test_provider_selection_follows_config(monkeypatch):
    monkeypatch.setattr(env.Config, 'stt_provider', 'gemini')
    assert env.provider() == 'gemini' and env.key_env_name() == 'GEMINI_API_KEY'
    monkeypatch.setattr(env.Config, 'stt_provider', 'aliyun')
    assert env.provider() == 'aliyun' and env.key_env_name() == 'ALIYUN-APIKEY'
    monkeypatch.setattr(env.Config, 'stt_provider', 'whatever')      # 未知值按阿里云（默认）处理
    assert env.provider() == 'aliyun'


def test_aliyun_key_lookup_order(monkeypatch, aliyun_provider):
    monkeypatch.delenv('ALIYUN-APIKEY', raising=False)
    monkeypatch.delenv('DASHSCOPE_API_KEY', raising=False)
    assert env.find_api_key() == ''
    monkeypatch.setenv('DASHSCOPE_API_KEY', 'from-dashscope')
    assert env.find_api_key() == 'from-dashscope'                    # 兜底的常见变量名
    monkeypatch.setenv('ALIYUN-APIKEY', '  from-aliyun  ')
    assert env.find_api_key() == 'from-aliyun'                       # 主变量名优先，并去掉空白
    monkeypatch.setenv('ALIYUN-APIKEY', '   ')
    assert env.find_api_key() == 'from-dashscope'                    # 全是空白等于没设


def test_missing_key_message_names_the_variable(monkeypatch, aliyun_provider):
    monkeypatch.delenv('ALIYUN-APIKEY', raising=False)
    monkeypatch.delenv('DASHSCOPE_API_KEY', raising=False)
    with pytest.raises(SttAuthError) as ei:
        env.get_api_key()
    assert 'ALIYUN-APIKEY' in ei.value.user_message and '阿里云' in ei.value.user_message


def test_gemini_key_is_independent_of_aliyun_key(monkeypatch):
    monkeypatch.setattr(env.Config, 'stt_provider', 'gemini')
    monkeypatch.setenv('GEMINI_API_KEY', 'g-key')
    monkeypatch.setenv('ALIYUN-APIKEY', 'a-key')
    assert env.get_api_key() == 'g-key'
    assert env.find_api_key('aliyun') == 'a-key'


def _fake_winreg(values):
    """假的 winreg：values = {('HKCU'|'HKLM'): {名字: 值}}"""
    mod = types.ModuleType('winreg')
    mod.HKEY_CURRENT_USER, mod.HKEY_LOCAL_MACHINE = 'HKCU', 'HKLM'

    class Key:
        def __init__(self, hive):
            self.hive = hive

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    mod.OpenKey = lambda hive, path: Key(hive)

    def query(key, name):
        if name not in values.get(key.hive, {}):
            raise FileNotFoundError(name)
        return values[key.hive][name], 1
    mod.QueryValueEx = query
    return mod


def test_registry_fallback_finds_freshly_added_variable(monkeypatch, aliyun_provider):
    """用户刚在系统设置里加的环境变量，进程环境里还没有时，从注册表里读到"""
    monkeypatch.delenv('ALIYUN-APIKEY', raising=False)
    monkeypatch.delenv('DASHSCOPE_API_KEY', raising=False)
    monkeypatch.setitem(sys.modules, 'winreg', _fake_winreg({'HKCU': {'ALIYUN-APIKEY': 'sk-from-registry'}}))
    monkeypatch.setattr(env, '_REGISTRY_FALLBACK', True)
    monkeypatch.setattr(env, '_registry_cache', {})
    assert env.find_api_key() == 'sk-from-registry'
    assert env.redact('oops sk-from-registry leaked') == 'oops *** leaked'      # 日志脱敏也认得它
    # 进程环境里有，就不碰注册表
    monkeypatch.setenv('ALIYUN-APIKEY', 'sk-from-process')
    assert env.find_api_key() == 'sk-from-process'


def test_registry_fallback_is_off_in_tests():
    assert env._REGISTRY_FALLBACK is False


def test_redact_covers_both_providers(monkeypatch):
    monkeypatch.setenv('GEMINI_API_KEY', 'gem-secret-1')
    monkeypatch.setenv('ALIYUN-APIKEY', 'ali-secret-2')
    monkeypatch.setenv('DASHSCOPE_API_KEY', 'dash-secret-3')
    out = env.redact('a gem-secret-1 b ali-secret-2 c dash-secret-3 d')
    assert out == 'a *** b *** c *** d'


# ---------------------------------------------------------------- 设置

def test_set_api_key_writes_the_providers_variable(tmp_path, monkeypatch):
    monkeypatch.setenv('ALIYUN-APIKEY', 'old')
    path = tmp_path / '.env'
    path.write_text('GEMINI_API_KEY=keep-me\nALIYUN-APIKEY=\n', encoding='utf-8')
    settings.set_api_key(path, ' sk-new ', 'aliyun')
    assert path.read_text(encoding='utf-8').splitlines() == ['GEMINI_API_KEY=keep-me', 'ALIYUN-APIKEY=sk-new']
    assert os.environ['ALIYUN-APIKEY'] == 'sk-new' and os.environ['GEMINI_API_KEY'] == 'test-key-not-real'
    # 不指定服务商时，写当前服务商的
    monkeypatch.setattr(settings.Config, 'stt_provider', 'aliyun')
    settings.set_api_key(tmp_path / 'b.env', 'k2')
    assert (tmp_path / 'b.env').read_text(encoding='utf-8') == 'ALIYUN-APIKEY=k2\n'


def test_dotenv_with_hyphenated_name_is_loaded(tmp_path, monkeypatch):
    (tmp_path / '.env').write_text('ALIYUN-APIKEY=sk-from-dotenv\n', encoding='utf-8')
    monkeypatch.setattr(env, 'BASE_DIR', str(tmp_path))
    monkeypatch.setattr(env, '_loaded', False)
    monkeypatch.setenv('ALIYUN-APIKEY', 'from-system')
    env.load_env()
    assert os.environ['ALIYUN-APIKEY'] == 'sk-from-dotenv'


def test_has_api_key_per_provider(monkeypatch, aliyun_provider):
    monkeypatch.setenv('ALIYUN-APIKEY', 'x')
    monkeypatch.delenv('GEMINI_API_KEY', raising=False)
    assert settings.has_api_key() and settings.has_api_key('aliyun') and not settings.has_api_key('gemini')


def test_provider_settings_are_validated_and_only_diffs_are_saved(tmp_path, restore_config):
    path = tmp_path / 'user_settings.json'
    settings.save(path, {'stt_provider': 'gemini', 'aliyun_region': 'cn', 'aliyun_model': ' qwen-audio-3.1-asr-flash-streaming ',
                         'aliyun_workspace_id': 'ws_01-a', 'aliyun_free_seconds': 36000})
    saved = settings.load(path)
    assert saved['aliyun_region'] == 'cn' and saved['aliyun_model'] == 'qwen-audio-3.1-asr-flash-streaming'
    assert saved['aliyun_workspace_id'] == 'ws_01-a' and saved['aliyun_free_seconds'] == 36000
    applied = settings.apply({'stt_provider': 'nonsense', 'aliyun_region': 'mars', 'aliyun_workspace_id': 'bad id!',
                              'aliyun_free_seconds': -5, 'aliyun_model': '   '})
    assert applied == {}                                           # 全都不合法，一个也不生效
    assert settings.apply({'aliyun_workspace_id': ''}) == {'aliyun_workspace_id': ''}      # 空串表示不用专属域名


# ---------------------------------------------------------------- 管理器

def test_manager_builds_aliyun_backend(monkeypatch, aliyun_provider):
    monkeypatch.setattr(aliyun.Config, 'stt_backend', 'live')
    mgr = SttManager()
    assert isinstance(mgr.sync_backend, AliyunBackend) and mgr.live_backend is mgr.sync_backend
    assert mgr.audio_format == 'wav'
    monkeypatch.setattr(aliyun.Config, 'stt_backend', 'sync')
    mgr = SttManager()
    assert isinstance(mgr.sync_backend, AliyunBackend) and mgr.live_backend is None


def test_manager_builds_gemini_backend(monkeypatch):
    monkeypatch.setattr(aliyun.Config, 'stt_provider', 'gemini')
    monkeypatch.setattr(aliyun.Config, 'stt_backend', 'live')
    from core.client.stt.gemini_live import GeminiLiveBackend
    from core.client.stt.gemini_sync import GeminiSyncBackend
    mgr = SttManager()
    assert isinstance(mgr.sync_backend, GeminiSyncBackend) and isinstance(mgr.live_backend, GeminiLiveBackend)
    assert mgr.audio_format == aliyun.Config.sync_audio_format


def test_build_options_for_each_provider(monkeypatch, tmp_path):
    hot = tmp_path / 'hot.txt'
    hot.write_text('Kubernetes\n小红书|xhs\n', encoding='utf-8')
    app = types.SimpleNamespace(hotword=types.SimpleNamespace(files={'hot': hot}))
    monkeypatch.setattr(aliyun.Config, 'stt_backend', 'sync')
    monkeypatch.setattr(aliyun.Config, 'hot', True)

    monkeypatch.setattr(aliyun.Config, 'stt_provider', 'aliyun')
    mgr = SttManager(app)
    o = mgr.build_options()
    assert o.provider == 'aliyun' and o.vocabulary == ['Kubernetes', '小红书']
    sub = mgr.build_options(for_subtitle=True)
    assert sub.word_timestamps and sub.vocabulary == ['Kubernetes', '小红书']        # 阿里云：字幕也能带热词
    sub.validate()

    monkeypatch.setattr(aliyun.Config, 'stt_provider', 'gemini')
    mgr = SttManager(app)
    sub = mgr.build_options(for_subtitle=True)
    assert sub.provider == 'gemini' and sub.vocabulary == []                      # Gemini：与词级时间戳互斥


def test_keepalive_is_short_for_aliyun(monkeypatch):
    monkeypatch.setattr(aliyun.Config, 'stt_backend', 'live')
    monkeypatch.setattr(aliyun.Config, 'stt_provider', 'aliyun')
    assert SttManager._keepalive_seconds() == 30.0
    monkeypatch.setattr(aliyun.Config, 'stt_provider', 'gemini')
    assert SttManager._keepalive_seconds() == float(aliyun.Config.keepalive_interval)
    monkeypatch.setattr(aliyun.Config, 'stt_backend', 'fake')
    monkeypatch.setattr(aliyun.Config, 'stt_provider', 'aliyun')
    assert SttManager._keepalive_seconds() == float(aliyun.Config.keepalive_interval)


async def test_manager_warmup_connects_and_syncs_vocabulary(fake_server_factory, monkeypatch, tmp_path, aliyun_provider):  # noqa: F811
    server = await fake_server_factory()
    try:
        hot = tmp_path / 'hot.txt'
        hot.write_text('Kubernetes\n', encoding='utf-8')
        app = types.SimpleNamespace(hotword=types.SimpleNamespace(files={'hot': hot}))
        monkeypatch.setattr(aliyun.Config, 'stt_backend', 'live')
        monkeypatch.setattr(aliyun.Config, 'hot', True)
        mgr = SttManager(app)
        synced = []

        async def fake_sync(terms):
            synced.append(terms)
            return 'vid'
        mgr.sync_backend.sync_vocabulary = fake_sync
        assert await mgr.warmup() is True and mgr.ready          # 不等热词同步
        await asyncio.sleep(0.05)
        assert server.connections == 1 and synced == [['Kubernetes']]
        await mgr.sync_backend.aclose()
    finally:
        await server.__aexit__()


async def test_warmup_reports_auth_failure(fake_server_factory, monkeypatch, tmp_path, aliyun_provider):  # noqa: F811
    from http import HTTPStatus
    server = await fake_server_factory()
    try:
        server.reject_handshake = HTTPStatus.FORBIDDEN
        monkeypatch.setattr(aliyun.Config, 'stt_backend', 'live')
        monkeypatch.setattr(SttManager, '_notify', staticmethod(lambda message: None))
        mgr = SttManager()
        assert await mgr.warmup() is False
        assert mgr.auth_failed and not mgr.ready and '阿里云' in mgr.last_error
    finally:
        await server.__aexit__()


# ---------------------------------------------------------------- 整条听写会话

async def test_dictation_session_end_to_end(fake_server_factory, monkeypatch, tmp_path, aliyun_provider):  # noqa: F811
    server = await fake_server_factory()
    try:
        monkeypatch.setattr(aliyun.Config, 'stt_backend', 'live')
        monkeypatch.setattr(aliyun.Config, 'hot', False)
        mgr = SttManager()
        interims = []
        sess = mgr.new_dictation('t1', 0.0, on_interim=interims.append)
        assert sess.is_live
        for _ in range(10):
            sess.feed(SECOND[:3200])
            await asyncio.sleep(0.001)
        msg = await sess.finish()
        assert msg.text == '你好世界' and msg.backend == 'aliyun-live' and not msg.fallback
        assert interims[0] == '你好' and interims[-1] == '你好世界'       # 临时文本，最后是定稿
        await mgr.sync_backend.aclose()
    finally:
        await server.__aexit__()


async def test_dictation_session_falls_back_to_whole_audio_when_live_fails(fake_server_factory, monkeypatch, tmp_path, aliyun_provider):  # noqa: F811
    server = await fake_server_factory()
    try:
        server.fail_times = 1                  # 第一次 run-task（流式）失败，第二次（整段回退）成功
        monkeypatch.setattr(aliyun.Config, 'stt_backend', 'live')
        monkeypatch.setattr(aliyun.Config, 'hot', False)
        mgr = SttManager()
        sess = mgr.new_dictation('t2', 0.0)
        for _ in range(10):
            sess.feed(SECOND[:3200])
            await asyncio.sleep(0.001)
        msg = await sess.finish()
        assert msg.text == '你好世界' and msg.fallback and msg.backend == 'aliyun-sync'
        await mgr.sync_backend.aclose()
    finally:
        await server.__aexit__()


async def test_slow_live_is_hedged_by_whole_audio_recognition(fake_server_factory, monkeypatch, tmp_path, aliyun_provider):  # noqa: F811
    """松手后流式迟迟没有定稿：2 秒（这里缩短）后并发发一次整段识别，谁先到用谁"""
    from core.client.stt import session as session_mod
    server = await fake_server_factory()
    try:
        server.finish_delay = 0.0
        monkeypatch.setattr(session_mod, 'HEDGE_DELAY', 0.05)
        monkeypatch.setattr(aliyun.Config, 'stt_backend', 'live')
        monkeypatch.setattr(aliyun.Config, 'hot', False)
        mgr = SttManager()
        sess = mgr.new_dictation('t3', 0.0)
        for _ in range(5):
            sess.feed(SECOND[:3200])
            await asyncio.sleep(0.001)
        msg = await sess.finish()
        assert msg.text == '你好世界'
        await mgr.sync_backend.aclose()
    finally:
        await server.__aexit__()
