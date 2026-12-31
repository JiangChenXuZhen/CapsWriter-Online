# coding: utf-8
"""P1-Batch1 修复（H14、C2、H6、H7、H9、M9-WrapLabel）离线回归测试。"""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

SRC_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------- H14: build_exe.ps1 去 LLM /MIR


def test_h14_build_exe_ps1_does_not_mirror_or_wipe_llm_dir():
    script = (SRC_ROOT / 'scripts' / 'build_exe.ps1').read_text(encoding='utf-8')
    assert "robocopy 'LLM'" not in script
    assert 'robocopy "LLM"' not in script
    assert 'if (-not (Test-Path $targetRole))' in script


# ---------------------------------------------------------------- C2: LLM/*.py 安全 AST 解析


def test_c2_real_shipped_llm_roles_load_safely_via_ast(monkeypatch):
    from core.client.llm.llm_role_loader import RoleLoader

    monkeypatch.setenv('DEEPSEEK_API_KEY', 'sk-test-ast-deepseek-123456')
    loader = RoleLoader(llm_dir=SRC_ROOT / 'LLM')
    errors = loader.load_all_roles()
    assert errors == []

    roles = loader.get_roles()
    assert {'默认', '小助理', '大助理', '翻译'}.issubset(roles.keys())
    assert roles['大助理'].max_context_length == 1024 * 1024
    assert roles['大助理'].api_key == 'sk-test-ast-deepseek-123456'
    assert roles['默认'].api_key == 'sk-test-ast-deepseek-123456'
    assert roles['翻译'].output_mode == 'toast'
    assert roles['小助理'].provider == 'lmstudio'


@pytest.mark.parametrize('payload_name, payload_code', [
    ('os_system', "import os\nprovider = 'openai'\nmodel = 'm'\napi_key = os.system('echo pwned')\n"),
    ('dunder_import', "provider = 'openai'\nmodel = 'm'\nx = __import__('os').getcwd()\n"),
    ('open_call', "provider = 'openai'\nmodel = 'm'\nx = open('pwned.txt', 'w').write('bad')\n"),
    ('import_subprocess', "import subprocess\nprovider = 'openai'\nmodel = 'm'\n"),
    ('func_def', "def evil():\n    return 'x'\nprovider = 'openai'\nmodel = 'm'\n"),
    ('attr_escape', "provider = 'openai'\nmodel = 'm'\nx = ().__class__.__bases__\n"),
])
def test_c2_unsafe_role_files_are_rejected_without_execution(tmp_path, payload_name, payload_code):
    from core.client.llm.llm_role_loader import RoleLoader, UnsafeRoleConfigError, parse_role_file_safely

    role_file = tmp_path / f'{payload_name}.py'
    role_file.write_text(payload_code, encoding='utf-8')

    with pytest.raises(UnsafeRoleConfigError):
        parse_role_file_safely(role_file)

    loader = RoleLoader(llm_dir=tmp_path)
    errors = loader.load_all_roles()
    assert len(errors) == 1 and errors[0]['error'] == '不安全脚本'
    assert loader.get_roles() == {}
    assert not (tmp_path / 'pwned.txt').exists()

    ok, err = loader.reload_role(role_file)
    assert ok is False and '不安全脚本' in (err or '')


def test_c2_ast_parser_supports_safe_env_variants_and_concat(tmp_path, monkeypatch):
    from core.client.llm.llm_role_loader import parse_role_file_safely

    monkeypatch.setenv('CUSTOM_ROLE_KEY', 'sk-custom-999999')
    role_file = tmp_path / 'custom.py'
    role_file.write_text(
        '"""文档字符串"""\n'
        'from os import getenv\n'
        'BASE = "https://example.invalid"\n'
        'name = "测试角色"\n'
        'provider = "openai"\n'
        'api_url = BASE + "/v1"\n'
        'api_key = getenv("CUSTOM_ROLE_KEY", "")\n'
        'model = "gpt-test"\n'
        'max_context_length = 2048 * 2\n'
        'temperature = 0.5\n'
        'extra_options = {"a": [1, 2], "b": True, "c": None}\n',
        encoding='utf-8',
    )
    parsed = parse_role_file_safely(role_file)
    assert parsed['api_url'] == 'https://example.invalid/v1'
    assert parsed['api_key'] == 'sk-custom-999999'
    assert parsed['max_context_length'] == 4096
    assert parsed['extra_options'] == {'a': [1, 2], 'b': True, 'c': None}


# ---------------------------------------------------------------- H6: LLM 日志降级与全局脱敏


def test_h6_message_builder_never_logs_selection_or_content_at_info(caplog):
    from core.client.llm.llm_message_builder import MessageBuilder
    from core.client.llm.llm_role_config import RoleConfig

    builder = MessageBuilder(app=SimpleNamespace())
    role = RoleConfig(name='大助理', max_context_length=4096, enable_read_selection=True)
    secret_selection = 'MY_ULTRA_SECRET_BANK_PASSWORD_987654'
    private_speech = '帮我把这段私人内容整理一下'

    with caplog.at_level(logging.DEBUG, logger='client'):
        msgs = builder.build_messages(
            role,
            user_content=private_speech,
            image_data='data:image/png;base64,AAAA',
            selection_text=secret_selection,
        )

    assert len(msgs) == 1
    assert isinstance(msgs[0]['content'], list)  # 多模态列表不触发 TypeError
    all_logs = '\n'.join(r.getMessage() for r in caplog.records)
    assert secret_selection not in all_logs
    assert private_speech not in all_logs
    info_logs = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    assert any('估算 tokens' in m and '含选中文本: True' in m for m in info_logs)


def test_h6_global_redacting_filter_and_env_redact(monkeypatch):
    from core.client.stt import env
    from core.logger import RedactingFilter, install_redacting_filter

    monkeypatch.setenv('DEEPSEEK_API_KEY', 'ds-secret-token-abcdef')
    env.register_secret('role-custom-secret-xyz987')

    raw = (
        'err ds-secret-token-abcdef role-custom-secret-xyz987 '
        'sk-proj1234567890 AIzaSyD12345678901234567890 '
        'Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload '
        'https://host/ws?key=inline_query_secret_123&foo=1'
    )
    cleaned = env.redact(raw)
    for leaked in (
        'ds-secret-token-abcdef',
        'role-custom-secret-xyz987',
        'sk-proj1234567890',
        'AIzaSyD12345678901234567890',
        'eyJhbGciOiJIUzI1NiJ9.payload',
        'inline_query_secret_123',
    ):
        assert leaked not in cleaned

    # 测试 RedactingFilter 对消息正文和异常 traceback 同时生效
    test_logger = logging.getLogger('test.h6.redaction')
    records = []

    class CaptureHandler(logging.Handler):
        def emit(self, record):
            records.append(self.format(record))

    handler = CaptureHandler()
    test_logger.addHandler(handler)
    test_logger.setLevel(logging.DEBUG)
    test_logger.propagate = False
    install_redacting_filter(test_logger)
    try:
        try:
            raise RuntimeError('request failed for https://api.example/?key=my_leaked_key_999999 and sk-live123456789')
        except RuntimeError:
            test_logger.error('upstream error Bearer secret_bearer_token_888', exc_info=True)
    finally:
        test_logger.removeHandler(handler)

    assert len(records) == 1
    assert 'my_leaked_key_999999' not in records[0]
    assert 'sk-live123456789' not in records[0]
    assert 'secret_bearer_token_888' not in records[0]


def test_h6_stt_manager_redacts_bus_error_events(monkeypatch):
    from core.client.events import bus
    from core.client.stt.errors import SttNetworkError
    from core.client.stt.manager import SttManager

    monkeypatch.setenv('GEMINI_API_KEY', 'AIzaSySecretForBusTest1234567890')
    seen = []
    unsub = bus.subscribe('error', lambda message: seen.append(message))
    try:
        m = SttManager(None, sync_backend=SimpleNamespace(), live_backend=None)
        m.notify_error(SttNetworkError('failed url ?key=AIzaSySecretForBusTest1234567890'))
    finally:
        unsub()
    assert seen and 'AIzaSySecretForBusTest1234567890' not in seen[0]


# ---------------------------------------------------------------- H7: 原子写、.env 去重与 autostart 异常隔离


def test_h7_settings_save_does_not_mutate_config_on_disk_error(tmp_path, monkeypatch, restore_config):
    from core.client import settings

    before = settings.Config.stt_backend
    target = tmp_path / 'user_settings.json'

    def fail_replace(src, dst):
        raise OSError('disk full')

    monkeypatch.setattr(settings.os, 'replace', fail_replace)
    with pytest.raises(OSError, match='disk full'):
        settings.save(target, {'stt_backend': 'sync' if before != 'sync' else 'live'})

    assert settings.Config.stt_backend == before
    # 失败后不残留 .tmp 文件
    assert list(tmp_path.glob('*.tmp')) == []


def test_h7_set_api_key_deduplicates_duplicate_env_lines(tmp_path, monkeypatch):
    from dotenv import dotenv_values
    from core.client import settings

    monkeypatch.setenv('GEMINI_API_KEY', 'old1')
    env_file = tmp_path / '.env'
    env_file.write_text(
        '# comment\n'
        'GEMINI_API_KEY = old_first\n'
        'DEEPSEEK_API_KEY=keep_me\n'
        'export GEMINI_API_KEY=old_second\n'
        'GEMINI_API_KEY=old_third\n',
        encoding='utf-8',
    )

    settings.set_api_key(env_file, 'fresh-key-789', prov='gemini')
    lines = env_file.read_text(encoding='utf-8').splitlines()
    assert lines == ['# comment', 'GEMINI_API_KEY=fresh-key-789', 'DEEPSEEK_API_KEY=keep_me']
    assert dotenv_values(env_file)['GEMINI_API_KEY'] == 'fresh-key-789'
    assert os.environ['GEMINI_API_KEY'] == 'fresh-key-789'
    assert list(tmp_path.glob('*.tmp')) == []


def test_h7_settings_page_apply_isolates_autostart_failure(tmp_path, monkeypatch, restore_config):
    from core.client.gui import page_settings
    from core.client.gui.page_settings import SettingsPage

    reloaded = {'stt': 0, 'theme': [], 'shortcuts': 0, 'provider_changed': 0, 'failed': []}

    class DummyVar:
        def __init__(self, value):
            self._v = value

        def get(self):
            return self._v

    class DummyPage:
        def __init__(self):
            self.ctx = SimpleNamespace(
                settings_path=tmp_path / 'user_settings.json',
                controller=SimpleNamespace(
                    reload_stt=lambda: reloaded.__setitem__('stt', reloaded['stt'] + 1),
                    reload_shortcuts=lambda: reloaded.__setitem__('shortcuts', reloaded['shortcuts'] + 1),
                ),
                apply_theme=lambda t: reloaded['theme'].append(t),
                palette=SimpleNamespace(ok='#0f0', bad='#f00'),
            )
            self._vars = {'autostart': DummyVar(True)}
            self._status = SimpleNamespace(configure=lambda **kw: None)

        def _collect(self):
            return {
                'stt_provider': 'gemini' if page_settings.Config.stt_provider != 'gemini' else 'aliyun',
                'stt_backend': 'sync',
                'aliyun_model': 'fun-asr-realtime',
                'aliyun_region': 'sg',
                'quota_rpm': '10',
                'quota_tpm': '10000',
                'monthly_budget_usd': '0',
                'aliyun_free_seconds': '0',
                'gui_theme': 'dark' if page_settings.Config.gui_theme != 'dark' else 'native',
            }

        def _collect_shortcuts(self):
            return [{'key': 'f9', 'type': 'keyboard', 'suppress': True, 'hold_mode': True, 'enabled': True}]

        def _provider_changed(self):
            reloaded['provider_changed'] += 1

        def _fail(self, msg):
            reloaded['failed'].append(msg)

        def after(self, ms, fn):
            pass

    monkeypatch.setattr(page_settings.autostart, 'set_enabled', lambda enabled: (_ for _ in ()).throw(OSError('access denied')))
    SettingsPage.apply(DummyPage())

    assert reloaded['stt'] == 1
    assert len(reloaded['theme']) == 1
    assert reloaded['shortcuts'] == 1
    assert reloaded['provider_changed'] == 1
    assert reloaded['failed'] and '开机自启失败' in reloaded['failed'][0]


# ---------------------------------------------------------------- H9: LLM 超时、URL 防泄露、ClientPool、StopMonitor


def test_h9_timeouts_and_client_pool_url_key_isolation_and_close(monkeypatch):
    from core.client.llm.llm_constants import APIConfig
    from core.client.llm.llm_client_pool import ClientPool

    assert APIConfig.DEFAULT_TIMEOUT >= 60.0
    assert APIConfig.DEFAULT_CONNECT_TIMEOUT == 10.0
    assert all(v >= 60.0 for v in APIConfig.DEFAULT_TIMEOUTS.values())

    pool = ClientPool()

    # 非 openai 提供商缺失 base_url 必须报错，严禁落到 api.openai.com
    for prov in ('claude', 'gemini', 'unknown_vendor'):
        with pytest.raises(ValueError, match='api_url'):
            pool.get_client(prov, api_url='', api_key='sk-third-party-secret')

    created = []

    class FakeOpenAI:
        def __init__(self, *, base_url=None, api_key=None, timeout=None):
            self.base_url = base_url
            self.api_key = api_key
            self.timeout = timeout
            self.closed = False
            created.append(self)

        def close(self):
            self.closed = True

    import openai
    monkeypatch.setattr(openai, 'OpenAI', FakeOpenAI)

    # 同一 provider + url 但不同 api_key 不得命中同一缓存客户端
    c1 = pool.get_client('deepseek', 'https://api.deepseek.com/v1', 'sk-role-key-111111')
    c2 = pool.get_client('deepseek', 'https://api.deepseek.com/v1', 'sk-role-key-222222')
    c1_again = pool.get_client('deepseek', 'https://api.deepseek.com/v1', 'sk-role-key-111111')
    assert c1 is c1_again
    assert c1 is not c2
    assert c1.api_key == 'sk-role-key-111111' and c2.api_key == 'sk-role-key-222222'
    assert c1.timeout.read == 60.0 and c1.timeout.connect == 10.0

    # clear() 必须关闭所有缓存客户端，避免连接池泄漏
    pool.clear()
    assert c1.closed is True and c2.closed is True


def test_h9_stop_monitor_cross_thread_event_and_unregister_only(monkeypatch):
    from core.client.llm import llm_stop_monitor as sm

    monitor = sm.StopMonitor()
    stop_event = monitor.create_stop_callback()

    # 在工作线程检查由主线程/事件循环线程创建的 stop_event
    worker_results = []

    def worker():
        worker_results.append(monitor.should_stop(stop_event))
        stop_event.set()
        worker_results.append(monitor.should_stop(stop_event))

    t = threading.Thread(target=worker)
    t.start()
    t.join()
    assert worker_results == [False, True]

    # 按键格式化：单字符不包尖括号，特殊键包尖括号
    assert sm.StopMonitor._format_hotkey('esc') == '<esc>'
    assert sm.StopMonitor._format_hotkey('q') == 'q'
    assert sm.StopMonitor._format_hotkey('<ctrl>+q') == '<ctrl>+q'

    # stop() 只能 unregister 自己注册的快捷键，绝不能 stop 全局单例
    actions = []

    class FakeGlobalHotkey:
        def register(self, key, cb):
            actions.append(('register', key))
            return True

        def unregister(self, key):
            actions.append(('unregister', key))
            return True

        def start(self):
            actions.append(('start',))

        def stop(self):
            raise AssertionError('StopMonitor.stop() 不得停掉全局 GlobalHotkeyManager')

    import core.client.global_hotkey as gh
    monkeypatch.setattr(gh, 'get_global_hotkey_manager', lambda: FakeGlobalHotkey())
    monkeypatch.setattr(sm.Config, 'llm_stop_key', 'esc')

    monitor.start()
    monitor.stop()
    assert actions == [('register', '<esc>'), ('start',), ('unregister', '<esc>')]


# ---------------------------------------------------------------- M9: WrapLabel cget('text')


def test_m9_wrap_label_preserves_raw_text_in_cget_while_visually_wrapping():
    import tkinter as tk
    from core.client.gui.widgets import WrapLabel

    try:
        root = tk.Tk()
    except tk.TclError as e:
        pytest.skip(f'没有可用的图形环境: {e}')
    root.withdraw()
    try:
        text = 'Key 已保存。点「保存并应用」切换到这个识别服务后即可使用'
        label = WrapLabel(root, text=text)
        # 模拟窄容器 resize，强制触发中文断行
        label._width = 180
        label._rewrap()
        assert '\n' in label.wrapped_text
        assert label.cget('text') == text
        assert label['text'] == text
        assert '保存并应用' in label.cget('text')

        label['text'] = '另一段很长很长需要被自动换行的中文提示文字测试'
        assert '\n' in label.wrapped_text
        assert label.cget('text') == '另一段很长很长需要被自动换行的中文提示文字测试'
    finally:
        root.destroy()
