# coding: utf-8
"""
从 hot.txt 抽取 custom_vocabulary

hot.txt 每行一个热词，可用 | 分隔别名；# 开头为注释。
传给云端的只取主词（第一项），并过滤掉「自定义短语」（手机号、邮箱、很长的句子）——
那些是给客户端替换用的，不是识别词。
"""

from __future__ import annotations

from pathlib import Path
from typing import List

# 超过这个长度的条目认为是短语而不是词
MAX_TERM_LEN = 24


def parse_vocabulary(text: str, max_terms: int = 100) -> List[str]:
    """从 hot.txt 文本里取前 max_terms 个主词（去重、保序）"""
    terms: List[str] = []
    seen = set()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        main = line.split('|', 1)[0].strip()
        if not main or main in seen:
            continue
        if len(main) > MAX_TERM_LEN or '@' in main or main.replace(' ', '').isdigit():
            continue
        seen.add(main)
        terms.append(main)
        if len(terms) >= max_terms:
            break
    return terms


_cache: dict = {}


def load_vocabulary(path: Path, max_terms: int = 100) -> List[str]:
    """读取热词文件并按修改时间缓存"""
    try:
        path = Path(path)
        mtime = path.stat().st_mtime
    except OSError:
        return []
    key = (str(path), max_terms)
    hit = _cache.get(key)
    if hit and hit[0] == mtime:
        return list(hit[1])
    try:
        terms = parse_vocabulary(path.read_text(encoding='utf-8'), max_terms)
    except OSError:
        return []
    _cache[key] = (mtime, terms)
    return list(terms)
