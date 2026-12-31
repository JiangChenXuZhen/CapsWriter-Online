# coding: utf-8
"""重采样与音频编码"""

import io
import wave

import numpy as np
import pytest

from core.client.stt.audio_utils import (
    StreamingResampler, design_lowpass, encode_audio, float_to_pcm16, pcm16_to_wav,
)


def _sine(freq, seconds, rate=48000):
    t = np.arange(int(seconds * rate)) / rate
    return (0.5 * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def test_output_length():
    r = StreamingResampler()
    out = r.process(_sine(440, 1.0))
    assert abs(len(out) - 16000) <= 1


def test_block_processing_equals_whole():
    """分块（含奇怪的块大小）处理与整段处理的结果一致"""
    x = _sine(1000, 1.0) + _sine(3000, 1.0) * 0.3
    whole = StreamingResampler().process(x)

    r = StreamingResampler()
    parts, i = [], 0
    for size in [2400, 1, 2, 799, 5, 2401, 3333, 7]:
        parts.append(r.process(x[i:i + size]))
        i += size
    while i < len(x):
        parts.append(r.process(x[i:i + 2400]))
        i += 2400
    blocks = np.concatenate(parts)
    assert len(blocks) == len(whole)
    np.testing.assert_allclose(blocks, whole, atol=1e-6)


def test_passband_preserved():
    out = StreamingResampler().process(_sine(1000, 1.0))
    core = out[2000:-2000]
    assert np.abs(core).max() == pytest.approx(0.5, abs=0.03)


def test_aliasing_suppressed():
    """20kHz 超出 16k 目标奈奎斯特（8kHz）：直接抽取会混叠成 4kHz，带低通则被抑制"""
    x = _sine(20000, 1.0)
    out = StreamingResampler().process(x)[2000:-2000]
    naive = x[::3][2000:-2000]
    assert np.abs(out).max() < 0.02
    assert np.abs(naive).max() > 0.4      # 对照：直接抽取确实混叠严重


def test_stereo_is_averaged_to_mono():
    left, right = _sine(500, 0.5), -_sine(500, 0.5)
    out = StreamingResampler().process(np.stack([left, right], axis=1))
    assert np.abs(out).max() < 1e-6


def test_empty_block():
    assert StreamingResampler().process(np.zeros((0, 2), dtype=np.float32)).size == 0


def test_design_lowpass_matches_scipy():
    """自己写的滤波器设计和 scipy.signal.firwin 的默认结果一致"""
    signal = pytest.importorskip('scipy.signal')
    for taps, cutoff in [(97, 0.3), (97, 0.25), (63, 0.4), (31, 0.5)]:
        np.testing.assert_allclose(design_lowpass(taps, cutoff), signal.firwin(taps, cutoff), atol=1e-12)


def test_resampler_matches_scipy_lfilter():
    """numpy 卷积实现和 scipy 的 lfilter 版本逐点一致（整段、以及分块带状态）"""
    signal = pytest.importorskip('scipy.signal')
    rng = np.random.default_rng(7)
    x = (rng.standard_normal(48000) * 0.1 + _sine(700, 1.0) * 0.4).astype(np.float32)

    b = signal.firwin(97, 0.9 * 8000 / 24000)
    ref, _ = signal.lfilter(b, 1.0, x.astype(np.float64), zi=np.zeros(96))
    ref = ref[::3].astype(np.float32)

    np.testing.assert_allclose(StreamingResampler().process(x), ref, atol=1e-6)

    r, parts, i = StreamingResampler(), [], 0
    for size in [2400, 1, 95, 96, 97, 4800, 3, 2401]:
        parts.append(r.process(x[i:i + size]))
        i += size
    parts.append(r.process(x[i:]))
    np.testing.assert_allclose(np.concatenate(parts), ref, atol=1e-6)


def test_resampler_reset():
    r = StreamingResampler()
    x = _sine(500, 0.3)
    first = r.process(x)
    r.reset()
    np.testing.assert_array_equal(r.process(x), first)


def test_float_to_pcm16_clips():
    pcm = np.frombuffer(float_to_pcm16(np.array([0.0, 0.5, 1.5, -2.0], dtype=np.float32)), dtype='<i2')
    assert list(pcm) == [0, 16383, 32767, -32767]


def test_wav_roundtrip():
    pcm = float_to_pcm16(_sine(440, 0.2, 16000))
    with wave.open(io.BytesIO(pcm16_to_wav(pcm)), 'rb') as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2)
        assert w.readframes(w.getnframes()) == pcm


def test_encode_audio_flac_and_fallback():
    pcm = float_to_pcm16(_sine(440, 0.5, 16000))
    data, mime = encode_audio(pcm, 'flac')
    assert mime == 'audio/flac' and data[:4] == b'fLaC' and len(data) < len(pcm)
    data, mime = encode_audio(pcm, 'wav')
    assert mime == 'audio/wav' and data[:4] == b'RIFF'
