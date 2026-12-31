# coding: utf-8
"""
词级时间戳整理

云端偶尔给个别词一个错乱的偏移（实测：一个「六」被标在 1.8s，而前后都在 4s 左右）。
字幕按「首词时间」「末词时间」定行起止，错乱值会让字幕时间倒退或重叠，所以先修一遍：
  1. 孤立的凹陷 / 尖峰：用前一个时间戳顶替
  2. 其余仍然倒退的：取累计最大值，保证单调不减
"""

from __future__ import annotations

from typing import List


def smooth_timestamps(stamps: List[float]) -> List[float]:
    out = list(stamps)
    n = len(out)
    for i in range(1, n - 1):
        prev, cur, nxt = out[i - 1], out[i], out[i + 1]
        if prev <= nxt and (cur < prev or cur > nxt):
            out[i] = prev
    for i in range(1, n):
        if out[i] < out[i - 1]:
            out[i] = out[i - 1]
    return out
