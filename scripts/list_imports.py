# coding: utf-8
"""
列出项目源码里 import 的所有外部模块（标准库 + 第三方），供 PyInstaller 的 --hidden-import 使用

打包时 core/、LLM/、config_client.py 是 exe 旁边的散文件，不会被 PyInstaller 分析，
它们用到的标准库（如 logging.handlers）和第三方库必须显式声明，否则 exe 里没有。

用法：python scripts/list_imports.py        # 每行一个模块名
"""

import ast
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES = [ROOT / 'core', ROOT / 'LLM', ROOT / 'config_client.py', ROOT / 'start_client.py']
LOCAL = {'core', 'config_client', 'LLM', 'start_client'}


def iter_files():
    for src in SOURCES:
        if src.is_file():
            yield src
        else:
            yield from src.rglob('*.py')


def exists(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def main() -> None:
    found = set()
    for path in iter_files():
        try:
            tree = ast.parse(path.read_text(encoding='utf-8'))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                # from a.b import c：c 可能是子模块，存在才算
                names = [node.module] + [f'{node.module}.{a.name}' for a in node.names if a.name != '*']
            else:
                continue
            for name in names:
                if name.split('.')[0] in LOCAL:
                    continue
                if exists(name):
                    found.add(name)
    for name in sorted(found):
        print(name)


if __name__ == '__main__':
    sys.exit(main())
