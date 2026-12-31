# coding: utf-8
"""文件转录分块与跨块 token 合并"""

import numpy as np
import pytest

from core.client.transcribe.chunker import plan_chunks, quietest_point
from core.client.transcribe.token_merger import merge_tokens_by_sequence_matcher


def test_short_audio_single_chunk():
    chunks = plan_chunks(600, 1200, 4)
    assert [(c.start, c.end) for c in chunks] == [(0.0, 600)]


def test_just_over_seg_not_split():
    """略超过一块（<115%）不拆，避免最后一块太碎"""
    assert len(plan_chunks(1300, 1200, 4)) == 1


def test_empty_audio():
    assert plan_chunks(0, 1200, 4) == []


def test_chunks_cover_everything_with_overlap():
    total, seg, overlap = 45 * 60, 20 * 60, 4
    chunks = plan_chunks(total, seg, overlap)
    assert len(chunks) == 3
    assert chunks[0].start == 0 and chunks[-1].end == total
    for prev, cur in zip(chunks, chunks[1:]):
        assert cur.start == pytest.approx(prev.end - overlap)
        assert cur.start < prev.end
    assert all(c.end - c.start <= seg * 1.15 + overlap for c in chunks)


def test_find_cut_is_used_and_kept_monotonic():
    cuts_asked = []

    def fake(t):
        cuts_asked.append(t)
        return t + 7.5

    chunks = plan_chunks(3000, 1200, 4, find_cut=fake)
    assert chunks[0].end == pytest.approx(1207.5)
    assert cuts_asked[0] == 1200
    assert all(b.end > a.end for a, b in zip(chunks, chunks[1:]))


def test_find_cut_misbehaving_is_clamped():
    chunks = plan_chunks(3000, 1200, 4, find_cut=lambda t: 0.0)
    assert chunks[0].end >= 600          # 不会退回到块开头
    assert chunks[-1].end == 3000


def test_quietest_point_finds_the_gap():
    energy = np.ones(2000)
    energy[1200:1220] = 0.0              # 50ms 一帧 → 60s 处有 1s 静音
    t = quietest_point(energy, 0.05, win_start=100.0)
    assert 160.0 <= t <= 161.5


def test_quietest_point_empty():
    assert quietest_point(np.array([]), 0.05, 5.0) == 5.0


def test_merge_overlapping_chunks_dedups():
    text = '今天我们一起去公园玩然后回家吃饭晚上看电影睡觉'
    tokens = list(text)
    stamps = [float(i) for i in range(len(tokens))]

    a_end, b_start = 14, 10         # 两块重叠 4 个字
    prev_t, prev_s = tokens[:a_end], stamps[:a_end]
    new_t = tokens[b_start:]
    new_s = [s - b_start for s in stamps[b_start:]]       # 块内相对时间

    merged, merged_s = merge_tokens_by_sequence_matcher(
        prev_t, prev_s, new_t, new_s, offset=float(b_start), overlap=4.0)
    assert ''.join(merged) == text
    assert merged_s == sorted(merged_s)
    assert len(merged) == len(merged_s)


def test_merge_first_segment_applies_offset():
    merged, s = merge_tokens_by_sequence_matcher([], [], ['a', 'b'], [0.0, 1.0], offset=10.0, overlap=4.0,
                                                 is_first_segment=True)
    assert merged == ['a', 'b'] and s == [10.0, 11.0]


def test_merge_no_overlap_falls_back_to_timestamps():
    prev = list('今天天气很好')
    merged, s = merge_tokens_by_sequence_matcher(
        prev, [float(i) for i in range(6)], list('完全无关内容'), [0.0, 1.0, 2.0, 3.0, 4.0, 5.0],
        offset=3.0, overlap=1.0)
    assert len(merged) == len(s)
    assert s == sorted(s)


# ---- 时间戳整理 ----

from core.client.transcribe.timestamps import smooth_timestamps


def test_smooth_fixes_isolated_dip():
    assert smooth_timestamps([4.1, 4.3, 1.8, 4.8, 5.1]) == [4.1, 4.3, 4.3, 4.8, 5.1]


def test_smooth_fixes_isolated_spike():
    assert smooth_timestamps([1.0, 1.2, 40.0, 1.5, 1.7]) == [1.0, 1.2, 1.2, 1.5, 1.7]


def test_smooth_makes_monotonic_and_keeps_good_data():
    good = [0.1, 0.3, 0.3, 0.8, 1.0]
    assert smooth_timestamps(good) == good
    out = smooth_timestamps([3.0, 2.0, 1.0, 0.5])
    assert out == sorted(out)


def test_smooth_edge_cases():
    assert smooth_timestamps([]) == []
    assert smooth_timestamps([1.0]) == [1.0]
    assert smooth_timestamps([2.0, 1.0]) == [2.0, 2.0]


# ---- 字幕分行（中文逗号后不带空格也要能断行）----

from core.client.transcribe.result_handler import ResultHandler


def test_smart_split_breaks_on_chinese_comma_without_space():
    text = '今天我们来测试一下语音输入功能，大概有十五个热词需要识别。Please open the dashboard and check the job.'
    lines = ResultHandler.smart_split(text).split('\n')
    assert lines == ['今天我们来测试一下语音输入功能，', '大概有十五个热词需要识别。', 'Please open the dashboard and check the job.']


def test_smart_split_short_fragments_are_merged():
    assert ResultHandler.smart_split('好，我们走吧。').split('\n') == ['好，我们走吧。']


def test_smart_split_english_comma_needs_space_and_decimals_survive():
    lines = ResultHandler.smart_split('The value is 3.14, which is pi. Next sentence here.').split('\n')
    assert lines[0].startswith('The value is 3.14')
    assert 'which is pi.' in lines[0] or lines[1].startswith('which')
    assert not any(l.strip() in ('3', '14') for l in lines)


def test_smart_split_exclamation():
    assert ResultHandler.smart_split('太好了！我们开始吧。').split('\n') == ['太好了！', '我们开始吧。']
