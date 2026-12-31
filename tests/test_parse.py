# coding: utf-8
"""响应解析（用阶段 0 保存的真实响应做 fixture）与词 → tokens 转换"""

import json
from pathlib import Path

import pytest

from core.client.stt.parse import (
    WordInfo, parse_interaction, parse_offset, tokenize_text, words_to_tokens,
)

FIXTURE = Path(__file__).parent / 'fixtures' / 'sync_word_ts.json'


@pytest.mark.parametrize('raw, expected', [
    ('0.100s', 0.1), ('1s', 1.0), ('10.300s', 10.3), ('2', 2.0), (0.5, 0.5), (3, 3.0), (None, 0.0),
    ({'seconds': 1, 'nanos': 500000000}, 1.5),
])
def test_parse_offset(raw, expected):
    assert parse_offset(raw) == pytest.approx(expected)


def test_parse_offset_garbage():
    with pytest.raises(ValueError):
        parse_offset('soon')


def test_parse_real_fixture():
    data = json.loads(FIXTURE.read_text(encoding='utf-8'))
    parsed = parse_interaction(data)
    assert parsed.text
    assert 'Please open the' in parsed.text
    assert len(parsed.words) > 30
    first = parsed.words[0]
    assert first.start == pytest.approx(0.1)
    assert first.end == pytest.approx(0.2)
    # 时间戳单调不减
    starts = [w.start for w in parsed.words]
    assert starts == sorted(starts)


def test_parse_plain_text_only():
    data = {'steps': [{'type': 'model_output', 'content': [{'type': 'text', 'text': ' 你好 '}]}]}
    parsed = parse_interaction(data)
    assert parsed.text == '你好'
    assert parsed.words == []


def test_parse_prefers_output_text():
    data = {'output_text': 'A', 'steps': [{'content': [{'text': 'B'}]}]}
    assert parse_interaction(data).text == 'A'


def test_parse_empty():
    assert parse_interaction({}).text == ''


def test_tokenize_text():
    assert tokenize_text('你好hello,world') == ['你', '好', 'hello', ',', 'world']
    assert tokenize_text('GPT4 ok') == ['GPT4', ' ', 'ok']


def test_words_to_tokens_chinese_multichar_interpolated():
    words = [WordInfo('今天', 1.0, 1.4)]
    tokens, stamps = words_to_tokens(words)
    assert tokens == ['今', '天']
    assert stamps == pytest.approx([1.0, 1.2])


def test_words_to_tokens_english_spacing_and_punct():
    words = [WordInfo('Please', 7.5, 7.8), WordInfo('open', 7.8, 8.0), WordInfo('status.', 10.9, 11.5)]
    tokens, stamps = words_to_tokens(words)
    assert tokens == ['Please', ' ', 'open', ' ', 'status', '.']
    assert len(tokens) == len(stamps)
    assert stamps[0] == 7.5 and stamps[2] == 7.8


def test_words_to_tokens_mixed_no_space_between_cjk_and_latin():
    words = [WordInfo('需要', 0.0, 0.4), WordInfo('Kubernetes', 0.4, 1.0), WordInfo('集群', 1.0, 1.4)]
    tokens, _ = words_to_tokens(words)
    assert ''.join(tokens) == '需要Kubernetes集群'


def test_words_to_tokens_offset_and_blank_words():
    words = [WordInfo('  ', 0.0, 0.1), WordInfo('好', 2.0, 2.2)]
    tokens, stamps = words_to_tokens(words, offset=100.0)
    assert tokens == ['好']
    assert stamps == [102.0]


def test_real_fixture_to_tokens_roundtrip():
    data = json.loads(FIXTURE.read_text(encoding='utf-8'))
    parsed = parse_interaction(data)
    tokens, stamps = words_to_tokens(parsed.words)
    assert len(tokens) == len(stamps) and tokens
    assert stamps == sorted(stamps)
    joined = ''.join(tokens)
    assert 'Please' in joined and 'dashboard' in joined
