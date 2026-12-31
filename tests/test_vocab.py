# coding: utf-8
"""hot.txt → custom_vocabulary"""

from pathlib import Path

from core.client.stt.vocab import load_vocabulary, parse_vocabulary

SAMPLE = """# 注释
CapsWriter | Caps Rider
Claude Code | cloud code

Claude | 克劳德
Claude
18200006666 | 我的手机号
hello@example.com | 我的邮箱
上海市浦东新区张江高科技园区路一二三四五六七八九十号 | input my address
PyTorch
"""


def test_parse_takes_main_term_only():
    terms = parse_vocabulary(SAMPLE)
    assert terms == ['CapsWriter', 'Claude Code', 'Claude', 'PyTorch']


def test_parse_filters_phrases_numbers_emails():
    terms = parse_vocabulary(SAMPLE)
    assert '18200006666' not in terms
    assert all('@' not in t for t in terms)
    assert all(len(t) <= 24 for t in terms)


def test_parse_respects_max_terms():
    text = '\n'.join(f'term{i}' for i in range(300))
    assert len(parse_vocabulary(text, 100)) == 100
    assert parse_vocabulary(text, 3) == ['term0', 'term1', 'term2']


def test_parse_dedup():
    assert parse_vocabulary('A\nA | a\nB') == ['A', 'B']


def test_load_vocabulary_caches_by_mtime(tmp_path: Path):
    f = tmp_path / 'hot.txt'
    f.write_text('Alpha\nBeta\n', encoding='utf-8')
    assert load_vocabulary(f) == ['Alpha', 'Beta']
    f.write_text('Gamma\n', encoding='utf-8')
    import os
    os.utime(f, (f.stat().st_atime, f.stat().st_mtime + 5))
    assert load_vocabulary(f) == ['Gamma']


def test_load_vocabulary_missing_file(tmp_path: Path):
    assert load_vocabulary(tmp_path / 'nope.txt') == []


def test_real_hot_txt_loads():
    terms = load_vocabulary(Path('hot.txt'), 100)
    assert 'CapsWriter' in terms
    assert len(terms) <= 100
