# coding: utf-8
"""开机自启：命令格式，以及「文件夹搬家后把旧路径改写成当前路径」"""

import sys

from core.client.gui import autostart


def test_frozen_command_quotes_exe_and_minimizes(monkeypatch):
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, 'executable', r'C:\App Folder\CapsWriter-Online.exe')
    assert autostart.command() == r'"C:\App Folder\CapsWriter-Online.exe" --minimized'


def test_source_command_uses_pythonw_plus_start_client(monkeypatch):
    monkeypatch.setattr(sys, 'frozen', False, raising=False)
    cmd = autostart.command()
    assert cmd.endswith('--minimized')
    assert 'start_client.py' in cmd
    assert cmd.count('"') == 4          # 两个路径都带引号，路径里有空格也不怕


def test_refresh_rewrites_stale_path(monkeypatch):
    calls = []
    monkeypatch.setattr(autostart, 'is_enabled', lambda: True)
    monkeypatch.setattr(autostart, 'stored_command', lambda: r'"C:\Old\CapsWriter-Online.exe" --minimized')
    monkeypatch.setattr(autostart, 'set_enabled', lambda value: calls.append(value))
    assert autostart.refresh() is True
    assert calls == [True]


def test_refresh_leaves_disabled_or_current_alone(monkeypatch):
    calls = []
    monkeypatch.setattr(autostart, 'set_enabled', lambda value: calls.append(value))

    monkeypatch.setattr(autostart, 'is_enabled', lambda: False)
    monkeypatch.setattr(autostart, 'stored_command', lambda: '')
    assert autostart.refresh() is False           # 用户没开，就不要替他把开机自启打开

    monkeypatch.setattr(autostart, 'is_enabled', lambda: True)
    monkeypatch.setattr(autostart, 'stored_command', lambda: autostart.command())
    assert autostart.refresh() is False           # 路径已经是对的，不写注册表
    assert calls == []
