# coding: utf-8
"""
文件转录分块

云端单次最长 30 分钟（词级时间戳时），长音频需要切块。这里：
  - 默认每块 file_seg_duration 秒（建议 20 分钟）
  - 块与块之间重叠几秒，交给 token_merger 去重
  - 切点尽量落在静音处（在理想切点前后一个窗口里找能量最低的位置），避免切在词中间
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, List, Optional

import numpy as np


@dataclass
class Chunk:
    index: int
    start: float    # 本块在整段音频里的起点（秒），含与上一块的重叠
    end: float


def quietest_point(energy: np.ndarray, frame_sec: float, win_start: float,
                   smooth_sec: float = 0.5) -> float:
    """
    在一段能量序列里找最安静的位置

    Args:
        energy: 每帧 RMS 能量
        frame_sec: 每帧时长
        win_start: 这段能量序列在整段音频里的起点（秒）
        smooth_sec: 平滑窗口，避免挑中一个孤立的低谷

    Returns:
        整段音频里的时间点（秒）
    """
    if energy.size == 0:
        return win_start
    n = max(1, int(round(smooth_sec / frame_sec)))
    if energy.size > n:
        kernel = np.ones(n) / n
        smoothed = np.convolve(energy, kernel, mode='valid')
        idx = int(np.argmin(smoothed)) + n // 2
    else:
        idx = int(np.argmin(energy))
    return win_start + (idx + 0.5) * frame_sec


def plan_chunks(total: float, seg: float, overlap: float,
                find_cut: Optional[Callable[[float], float]] = None) -> List[Chunk]:
    """
    规划分块

    Args:
        total: 音频总时长（秒）
        seg: 每块目标时长（秒）
        overlap: 相邻块重叠时长（秒）
        find_cut: 给定理想切点，返回调整后的切点（落在静音处）；None 则不调整
    """
    if total <= 0:
        return []
    # 最后一块不要太碎：剩余不足 15% 就并入上一块（上限仍在云端 30 分钟之内）
    if total <= seg * 1.15:
        return [Chunk(0, 0.0, total)]

    cuts: List[float] = []
    t = seg
    prev_cut = 0.0
    while t < total - seg * 0.15:
        cut = find_cut(t) if find_cut else t
        # 切点必须前进，且距离上一个切点至少 seg/2，距离结尾至少 overlap
        cut = min(max(cut, prev_cut + seg / 2), total - overlap)
        cuts.append(cut)
        prev_cut = cut
        t = cut + seg

    chunks: List[Chunk] = []
    start = 0.0
    for i, cut in enumerate(cuts):
        chunks.append(Chunk(i, start, cut))
        start = max(cut - overlap, 0.0)
    chunks.append(Chunk(len(cuts), start, total))
    return chunks
