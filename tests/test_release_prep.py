# coding: utf-8
"""
开源发布阶段 1 准备离线契约测试：
覆盖 scripts/gen_version_info.py 版本解析与 PyInstaller VSVersionInfo 合法性、
LICENSE / .gitignore / README 隐私与文档卫生、build_exe.ps1 与 release.yml 双 Job 契约。
"""
from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

import pytest

SRC_ROOT = Path(__file__).resolve().parents[1]


def _load_gen_version_info():
    path = SRC_ROOT / 'scripts' / 'gen_version_info.py'
    spec = importlib.util.spec_from_file_location('gen_version_info', path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_gen_version_info_parsing_and_priority():
    gvi = _load_gen_version_info()

    assert gvi.parse_version_tuple('3.2-online') == (3, 2, 0, 0)
    assert gvi.parse_version_tuple('v3.2.1') == (3, 2, 1, 0)
    assert gvi.parse_version_tuple('refs/tags/v3.2.1.4-beta') == (3, 2, 1, 4)
    assert gvi.parse_version_tuple('') == (0, 0, 0, 0)

    # 1. 默认回退读取 config_client.py 的 __version__（忽略非标签型分支名如 main）
    ver, tup = gvi.resolve_version(None, config_path=SRC_ROOT / 'config_client.py', env={'GITHUB_REF_NAME': 'main'})
    assert ver == '1.1.1'
    assert tup == (1, 1, 1, 0)

    # 2. 标签形态 GITHUB_REF_NAME 优先于 config_client.__version__
    ver2, tup2 = gvi.resolve_version(None, config_path=SRC_ROOT / 'config_client.py', env={'GITHUB_REF_NAME': 'v3.4.5'})
    assert ver2 == '3.4.5'
    assert tup2 == (3, 4, 5, 0)

    # 3. 命令行 --version 优先级最高
    ver3, tup3 = gvi.resolve_version('v4.0.1', config_path=SRC_ROOT / 'config_client.py', env={'GITHUB_REF_NAME': 'v3.4.5'})
    assert ver3 == '4.0.1'
    assert tup3 == (4, 0, 1, 0)


def test_gen_version_info_valid_ast_and_pyinstaller_parser(tmp_path: Path):
    gvi = _load_gen_version_info()

    out_file = tmp_path / 'build' / 'version_info.txt'
    written, ver_str, ver_tuple = gvi.generate_version_file(
        out_file,
        cli_version='v3.2.1',
        config_path=SRC_ROOT / 'config_client.py',
    )
    assert written == out_file and out_file.is_file()
    assert ver_str == '3.2.1' and ver_tuple == (3, 2, 1, 0)

    text = out_file.read_text(encoding='utf-8')
    tree = ast.parse(text, filename=str(out_file))
    assert len(tree.body) == 1
    assert isinstance(tree.body[0], ast.Expr)
    assert isinstance(tree.body[0].value, ast.Call)
    assert isinstance(tree.body[0].value.func, ast.Name)
    assert tree.body[0].value.func.id == 'VSVersionInfo'

    for expected in (
        "StringStruct('CompanyName',",
        "StringStruct('FileDescription',",
        "StringStruct('FileVersion', '3.2.1.0')",
        "StringStruct('InternalName', 'CapsWriter-Online')",
        "StringStruct('LegalCopyright',",
        "StringStruct('OriginalFilename', 'CapsWriter-Online.exe')",
        "StringStruct('ProductName', 'CapsWriter Online')",
        "StringStruct('ProductVersion', '3.2.1')",
    ):
        assert expected in text

    # 若当前测试环境已安装 PyInstaller，则用其真实版本解析器二次校验
    try:
        from PyInstaller.utils.win32 import versioninfo as pyi_vi
    except ImportError:
        pyi_vi = None
    if pyi_vi is not None:
        parsed = pyi_vi.load_version_info_from_text_file(str(out_file))
        assert parsed is not None
        assert parsed.ffi.fileVersionMS == ((3 << 16) | 2)
        assert parsed.ffi.fileVersionLS == ((1 << 16) | 0)
        raw_pe = parsed.toRaw()
        assert isinstance(raw_pe, (bytes, bytearray)) and len(raw_pe) > 64


def test_license_gitignore_and_readme_release_hygiene():
    license_text = (SRC_ROOT / 'LICENSE').read_text(encoding='utf-8')
    assert 'MIT License' in license_text
    assert 'Copyright (c) 2026 Haujet Zhao' in license_text
    assert 'Copyright (c) 2026-2027 ZhenHua Qian (JiangChenXuZhen)' in license_text
    assert license_text.index('Haujet Zhao') < license_text.index('ZhenHua Qian')

    gitignore_lines = {
        line.strip()
        for line in (SRC_ROOT / '.gitignore').read_text(encoding='utf-8').splitlines()
        if line.strip() and not line.strip().startswith('#')
    }
    for entry in ('runtime/', '*.bak', 'CapsWriter-Online-*.zip', 'SHA256SUMS.txt'):
        assert entry in gitignore_lines

    # 内部文档已移出 src/，且 README 无死链并包含代码签名与隐私政策章节
    assert not (SRC_ROOT / 'ONLINE_PORT_PLAN.md').exists()
    readme_text = (SRC_ROOT / 'README.md').read_text(encoding='utf-8')
    assert 'ONLINE_PORT_PLAN.md' not in readme_text
    assert 'Code Signing Policy & Privacy' in readme_text
    assert 'SHA256SUMS.txt' in readme_text
    assert 'gh attestation verify' in readme_text
    assert '--owner JiangChenXuZhen' in readme_text
    assert 'SignPath Foundation' in readme_text


def test_build_exe_ps1_and_release_workflow_contracts():
    ps1 = (SRC_ROOT / 'scripts' / 'build_exe.ps1').read_text(encoding='utf-8')
    assert 'scripts\\gen_version_info.py' in ps1
    assert "'--version-file'" in ps1
    assert "robocopy 'LLM'" not in ps1
    assert "'--exclude-module', 'tkinter'" in ps1
    assert 'ui-web\\dist' in ps1
    assert "'--collect-all', 'webview'" in ps1
    for flag in ('$ConfigOnly', '$SyncStage', '$SkipWebBuild', '$StopRunning', '$KeepStage'):
        assert flag in ps1

    wf_path = SRC_ROOT / '.github' / 'workflows' / 'release.yml'
    assert wf_path.is_file()
    wf_text = wf_path.read_text(encoding='utf-8')

    # 若环境有 PyYAML，严格校验 YAML 语法与双 Job 权限结构
    try:
        import yaml
    except ImportError:
        yaml = None
    if yaml is not None:
        data = yaml.safe_load(wf_text)
        assert isinstance(data, dict)
        jobs = data.get('jobs', {})
        assert 'build' in jobs and 'sign-and-release' in jobs
        assert jobs['build']['permissions'] == {'contents': 'read'}
        sr = jobs['sign-and-release']
        assert sr['needs'] == 'build'
        assert sr['environment'] == 'production-signing'
        assert sr['permissions'] == {
            'contents': 'write',
            'id-token': 'write',
            'attestations': 'write',
        }

    for required in (
        'actions/setup-node@v4',
        'npm --prefix ui-web ci',
        'npm --prefix ui-web run build',
        '-m "not integration" --tb=short',
        'scripts\\build_exe.ps1 -SkipWebBuild',
        'actions/upload-artifact@v4',
        'actions/download-artifact@v4',
        'SHA256SUMS.txt',
        'actions/attest-build-provenance@v2',
        'softprops/action-gh-release@v2',
        'Code Signing Policy & Privacy',
        'gh attestation verify',
        'SignPath Foundation',
    ):
        assert required in wf_text
