# coding: utf-8
"""界面设置存储、API Key 写入 .env、.env 加载优先级、事件总线"""

import json
import os

import pytest

from core.client import settings
from core.client.events import EventBus
from core.client.stt import env


def test_apply_accepts_valid_and_ignores_invalid(restore_config):
    applied = settings.apply({
        'stt_backend': 'sync', 'transcribe_mode': 'bogus', 'hot': 'yes', 'quota_rpm': '15',
        'quota_tpm': -5, 'monthly_budget_usd': '2.5', 'language': '  chinese ', 'unknown_key': 1,
    })
    assert applied == {'stt_backend': 'sync', 'quota_rpm': 15, 'monthly_budget_usd': 2.5, 'language': 'chinese'}
    assert settings.Config.stt_backend == 'sync' and settings.Config.quota_rpm == 15
    assert settings.Config.transcribe_mode != 'bogus'


def test_save_writes_only_values_that_differ_from_defaults(tmp_path, restore_config):
    path = tmp_path / 'user_settings.json'
    settings.save(path, {'stt_backend': 'sync', 'paste': settings.DEFAULTS['paste']})
    data = json.loads(path.read_text(encoding='utf-8'))
    assert data == {'stt_backend': 'sync'}


def test_load_roundtrip_and_missing_or_corrupt_file(tmp_path, restore_config):
    path = tmp_path / 'user_settings.json'
    assert settings.load(path) == {}
    path.write_text('{坏的', encoding='utf-8')
    assert settings.load(path) == {}
    path.write_text('[1, 2]', encoding='utf-8')
    assert settings.load(path) == {}
    settings.save(path, {'quota_tpm': 20000})
    assert settings.load(path) == {'quota_tpm': 20000}


def test_set_api_key_creates_and_updates_env_file(tmp_path, monkeypatch):
    monkeypatch.setenv('GEMINI_API_KEY', 'old')
    path = tmp_path / '.env'
    path.write_text('# 注释\nDEEPSEEK_API_KEY=ds-keep\nGEMINI_API_KEY=\n', encoding='utf-8')
    settings.set_api_key(path, '  new-key-123  ')
    lines = path.read_text(encoding='utf-8').splitlines()
    assert lines == ['# 注释', 'DEEPSEEK_API_KEY=ds-keep', 'GEMINI_API_KEY=new-key-123']
    assert os.environ['GEMINI_API_KEY'] == 'new-key-123'

    fresh = tmp_path / 'fresh' / '.env'
    fresh.parent.mkdir()
    settings.set_api_key(fresh, 'abc')
    assert fresh.read_text(encoding='utf-8') == 'GEMINI_API_KEY=abc\n'


@pytest.mark.parametrize('bad', ['', '   ', 'has space', 'quo"te', "it's", 'a#b'])
def test_set_api_key_rejects_malformed(tmp_path, monkeypatch, bad):
    monkeypatch.setenv('GEMINI_API_KEY', 'keep')
    with pytest.raises(ValueError):
        settings.set_api_key(tmp_path / '.env', bad)
    assert os.environ['GEMINI_API_KEY'] == 'keep' and not (tmp_path / '.env').exists()


def test_key_never_written_to_settings_file(tmp_path, monkeypatch, restore_config):
    monkeypatch.setenv('GEMINI_API_KEY', 'secret-should-not-leak')
    settings.save(tmp_path / 'user_settings.json', {'stt_backend': 'sync'})
    assert 'secret' not in (tmp_path / 'user_settings.json').read_text(encoding='utf-8')
    assert 'GEMINI' not in (tmp_path / 'user_settings.json').read_text(encoding='utf-8')


def test_load_env_nonempty_dotenv_wins_but_empty_does_not(tmp_path, monkeypatch):
    (tmp_path / '.env').write_text('GEMINI_API_KEY=from-dotenv\nDEEPSEEK_API_KEY=\n', encoding='utf-8')
    monkeypatch.setattr(env, 'BASE_DIR', str(tmp_path))
    monkeypatch.setattr(env, '_loaded', False)
    monkeypatch.setenv('GEMINI_API_KEY', 'from-system')
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'system-ds')
    env.load_env()
    assert os.environ['GEMINI_API_KEY'] == 'from-dotenv'
    assert os.environ['DEEPSEEK_API_KEY'] == 'system-ds'      # .env 里的空值不会冲掉系统里的 Key


def test_has_api_key(monkeypatch):
    monkeypatch.setenv('GEMINI_API_KEY', 'x')
    assert settings.has_api_key()
    monkeypatch.setenv('GEMINI_API_KEY', '   ')
    assert not settings.has_api_key()


# ---- 事件总线 ----

def test_event_bus_delivers_unsubscribes_and_isolates_errors():
    bus = EventBus()
    got = []
    bus.subscribe('x', lambda **kw: (_ for _ in ()).throw(RuntimeError('订阅者炸了')))
    unsub = bus.subscribe('x', lambda **kw: got.append(kw))
    bus.emit('x', a=1)
    assert got == [{'a': 1}]
    unsub()
    bus.emit('x', a=2)
    assert got == [{'a': 1}]
    bus.emit('nobody-listens')          # 没有订阅者也不报错


# ---- 快捷键 ----

def test_shortcuts_are_completed_and_validated(restore_config):
    applied = settings.apply({'shortcuts': [{'key': 'f9', 'type': 'keyboard'}]})
    assert applied['shortcuts'] == [{'key': 'f9', 'type': 'keyboard', 'suppress': False,
                                     'hold_mode': True, 'enabled': True}]
    before = settings.current()['shortcuts']
    for bad in ([], 'x', [{'key': 'f9', 'type': 'joystick'}], [{'key': '', 'type': 'keyboard'}],
                [{'key': 'f9', 'enabled': False}], [5]):
        assert settings.apply({'shortcuts': bad}) == {}, bad
    assert settings.current()['shortcuts'] == before        # 非法值不会改动现有配置


def test_shortcuts_roundtrip_through_settings_file(tmp_path, restore_config):
    path = tmp_path / 'user_settings.json'
    settings.save(path, {'shortcuts': [{'key': 'caps_lock', 'type': 'keyboard', 'suppress': True},
                                       {'key': 'f9', 'type': 'keyboard'}]})
    data = settings.load(path)
    assert [e['key'] for e in data['shortcuts']] == ['caps_lock', 'f9']
    settings.apply(settings.DEFAULTS)           # 还原后再从文件读回
    settings.apply(data)
    assert [e['key'] for e in settings.Config.shortcuts] == ['caps_lock', 'f9']


def test_defaults_are_not_aliased_to_live_config(restore_config):
    settings.apply({'shortcuts': [{'key': 'f9', 'type': 'keyboard'}]})
    assert [e['key'] for e in settings.DEFAULTS['shortcuts']] != ['f9']       # DEFAULTS 是深拷贝


def test_log_level_defaults_to_info_and_is_configurable(restore_config):
    """默认 INFO：日志里不写识别原文；需要排错时可以用 user_settings.json 调到 DEBUG"""
    assert settings.DEFAULTS['log_level'] == 'INFO'
    assert settings.apply({'log_level': 'WARNING'}) == {'log_level': 'WARNING'}
    assert settings.Config.log_level == 'WARNING'
    assert settings.apply({'log_level': 'DUBUG'}) == {}                      # 拼错的值不会被接受
    assert settings.Config.log_level == 'WARNING'
