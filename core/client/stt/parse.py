# coding: utf-8
"""
Interactions API 响应解析

只依赖 dict（REST JSON），不依赖 SDK 对象，方便用真实响应做单元测试 fixture。

响应形状（官方文档）：
    {
      "status": "completed",
      "steps": [{"type": "model_output", "content": [
          {"type": "text", "text": "...", "annotations": [
              {"type": "word_info", "text": "Hello", "speaker": "spk_1",
               "start_offset": "0.100s", "end_offset": "0.400s"}]}]}]
    }
SDK 的 interaction.output_text 是把 steps 里 text 拼起来的结果，REST 里可能没有，这里自己拼。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, List, Optional, Tuple


@dataclass
class WordInfo:
    text: str
    start: float
    end: float
    speaker: str = ''


@dataclass
class ParsedInteraction:
    text: str
    words: List[WordInfo] = field(default_factory=list)


_OFFSET_RE = re.compile(r'^\s*(-?\d+(?:\.\d+)?)\s*s?\s*$')


def parse_offset(value: Any) -> float:
    """'0.100s' / '1.5' / 0.1 / {'seconds': 1, 'nanos': 500000000} → 秒"""
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, dict):
        return float(value.get('seconds', 0) or 0) + float(value.get('nanos', 0) or 0) / 1e9
    m = _OFFSET_RE.match(str(value))
    if not m:
        raise ValueError(f'无法解析时间偏移：{value!r}')
    return float(m.group(1))


def parse_interaction(data: dict) -> ParsedInteraction:
    """从 Interactions 响应 dict 中取文本和词级信息"""
    parts: List[str] = []
    words: List[WordInfo] = []

    for step in data.get('steps') or []:
        for content in step.get('content') or []:
            text = content.get('text')
            if text:
                parts.append(text)
            for ann in content.get('annotations') or []:
                if ann.get('type') != 'word_info':
                    continue
                words.append(WordInfo(
                    text=ann.get('text', ''),
                    start=parse_offset(ann.get('start_offset')),
                    end=parse_offset(ann.get('end_offset')),
                    speaker=ann.get('speaker', '') or '',
                ))

    text = data.get('output_text')
    if not isinstance(text, str) or not text:
        text = ''.join(parts)
    return ParsedInteraction(text=text.strip(), words=words)


# ------------------------------------------------------------------
# 词 → tokens / timestamps（旧结构，供字幕生成使用）
# ------------------------------------------------------------------

def _is_latin_alnum(ch: str) -> bool:
    return ch.isascii() and ch.isalnum()


def tokenize_text(text: str) -> List[str]:
    """
    按字符类型切 token（与旧 token_sync._tokenize_replacement 一致）：
    ASCII 字母数字连续串 → 一个 token；中文等其他字母数字 → 单字；空格标点 → 单字符
    """
    tokens: List[str] = []
    buf: List[str] = []

    def flush() -> None:
        if buf:
            tokens.append(''.join(buf))
            buf.clear()

    for ch in text:
        if _is_latin_alnum(ch):
            buf.append(ch)
        else:
            flush()
            tokens.append(ch)
    flush()
    return tokens


def words_to_tokens(words: List[WordInfo], offset: float = 0.0) -> Tuple[List[str], List[float]]:
    """
    词级时间戳 → tokens + timestamps

    - 中文「词」可能是多字词，按字符数在 [start, end] 内线性插值，每个字一个 token
    - 英文词整词一个 token，取词起点；相邻两个拉丁词之间补一个空格 token
    - offset 为分块在整段音频里的起点（秒），用于文件转录分块合并
    """
    tokens: List[str] = []
    stamps: List[float] = []
    prev_last: Optional[str] = None

    for w in words:
        text = w.text
        if not text or not text.strip():
            continue
        text = text.strip()
        total = max(len(text), 1)
        span = max(w.end - w.start, 0.0)

        # 相邻拉丁词之间补空格
        if prev_last is not None and _is_latin_alnum(prev_last) and _is_latin_alnum(text[0]):
            tokens.append(' ')
            stamps.append(w.start + offset)

        pos = 0
        for tok in tokenize_text(text):
            tokens.append(tok)
            stamps.append(w.start + span * (pos / total) + offset)
            pos += len(tok)
        prev_last = text[-1]

    return tokens, stamps
