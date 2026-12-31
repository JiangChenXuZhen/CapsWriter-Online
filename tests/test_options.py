# coding: utf-8
"""语言名 → BCP-47 映射、互斥规则校验、transcription_config 生成"""

import pytest

from core.client.stt.errors import SttConfigError
from core.client.stt.options import SttOptions, resolve_language


@pytest.mark.parametrize('lang, expected', [
    ('auto', []),
    ('', []),
    (None, []),
    ('chinese', ['cmn-Hans-CN']),
    ('Chinese', ['cmn-Hans-CN']),
    ('cantonese', ['yue-Hant-HK']),
    ('english', ['en-US']),
    ('japanese', ['ja-JP']),
    ('korean', ['ko-KR']),
    ('spanish', ['es-419']),
    ('portuguese', ['pt-BR']),
    ('arabic', ['ar-EG']),
    ('cmn-Hans-CN', ['cmn-Hans-CN']),
    ('en-GB', ['en-GB']),
    (['cmn-Hans-CN', 'en-US'], ['cmn-Hans-CN', 'en-US']),
])
def test_resolve_language(lang, expected):
    assert resolve_language(lang) == expected


def test_resolve_language_unknown():
    with pytest.raises(SttConfigError) as ei:
        resolve_language('klingon language')
    assert 'klingon' in str(ei.value)


def test_smart_conflicts_with_word_timestamps():
    with pytest.raises(SttConfigError, match='smart'):
        SttOptions(mode='smart', word_timestamps=True).validate()


def test_smart_conflicts_with_diarization():
    with pytest.raises(SttConfigError, match='smart'):
        SttOptions(mode='smart', diarization=True).validate()


def test_vocab_conflicts_with_word_timestamps():
    with pytest.raises(SttConfigError, match='词表'):
        SttOptions(mode='verbatim', vocabulary=['x'], word_timestamps=True).validate()


def test_live_rejects_word_timestamps():
    with pytest.raises(SttConfigError, match='Live'):
        SttOptions(mode='verbatim', word_timestamps=True).validate(live=True)


def test_vocab_limit():
    with pytest.raises(SttConfigError, match='1000'):
        SttOptions(vocabulary=[str(i) for i in range(1001)]).validate()


def test_bad_mode():
    with pytest.raises(SttConfigError):
        SttOptions(mode='loud').validate()


def test_valid_combinations_pass():
    SttOptions(mode='smart', vocabulary=['Kubernetes']).validate()
    SttOptions(mode='verbatim', word_timestamps=True).validate()
    SttOptions(mode='verbatim', word_timestamps=True, diarization=True).validate()
    SttOptions(mode='smart', vocabulary=['x']).validate(live=True)


def test_transcription_config_shapes():
    assert SttOptions(mode='smart').transcription_config() == {'mode': 'smart'}
    assert SttOptions(mode='smart', language_codes=['en-US'], vocabulary=['A']).transcription_config() == {
        'language_codes': ['en-US'], 'custom_vocabulary': ['A'], 'mode': 'smart'}
    assert SttOptions(mode='verbatim', word_timestamps=True).transcription_config() == {
        'mode': {'type': 'verbatim', 'timestamp_granularities': ['word']}}
    assert SttOptions(mode='verbatim', word_timestamps=True, diarization=True).transcription_config() == {
        'mode': {'type': 'verbatim', 'timestamp_granularities': ['word'], 'diarization_mode': 'speaker'}}
