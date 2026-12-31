# coding: utf-8
"""
音频格式转换工具

麦克风以 48kHz float32 采集，云端要的是 16kHz / 单声道 / 16-bit PCM 小端。
旧代码用 data[::3] 直接抽取，没有低通会混叠；这里用带状态的 FIR 低通 + 抽取。
滤波器设计和卷积都用 numpy 自己写（等价于 scipy.signal.firwin / lfilter，但不必为这两个函数加载整个 scipy，
那要多花约 1 秒启动时间）。
"""

from __future__ import annotations

import io
import wave
from typing import Optional

import numpy as np

TARGET_RATE = 16000


def design_lowpass(taps: int, cutoff: float) -> np.ndarray:
    """
    海明窗 FIR 低通，和 scipy.signal.firwin(taps, cutoff) 的默认结果一致

    cutoff 是相对奈奎斯特频率的归一化截止频率（0~1）；直流增益归一化为 1。
    """
    m = np.arange(taps) - 0.5 * (taps - 1)
    h = cutoff * np.sinc(cutoff * m) * np.hamming(taps)
    return h / h.sum()


class StreamingResampler:
    """
    流式重采样器（默认 48k → 16k，兼容任意常见输入采样率：8k/16k/22.05k/24k/44.1k/48k/96k）

    - 当 in_rate 是 out_rate 的整数倍（如 48k→16k、96k→16k）时，沿用带状态海明窗 FIR 低通 + 精确相位抽取；
    - 当为非整数倍比率（如 44.1k→16k、22.05k→16k、24k→16k、8k→16k）时，先在降采样场景执行带状态 FIR 抗混叠低通，
      再以跨块连续的浮点相位线性插值输出，确保任意分块大小下块边界连续无爆音。
    """

    def __init__(self, in_rate: int = 48000, out_rate: int = TARGET_RATE, taps: int = 97):
        in_rate = int(in_rate)
        out_rate = int(out_rate)
        if in_rate <= 0 or out_rate <= 0:
            raise ValueError(f'采样率必须为正整数：{in_rate} → {out_rate}')

        self.in_rate = in_rate
        self.out_rate = out_rate
        self._taps = int(taps)
        self._exact_integer = (in_rate % out_rate == 0)
        self.factor = (in_rate // out_rate) if self._exact_integer else 0
        self._step = in_rate / out_rate

        # 降采样时施加抗混叠低通（截止频率取目标奈奎斯特的 90%）；升采样或等采样率无需低通
        if in_rate > out_rate:
            cutoff = min(0.99, 0.9 * (out_rate / 2) / (in_rate / 2))
            self._b: Optional[np.ndarray] = design_lowpass(self._taps, cutoff)
            self._hist = np.zeros(self._taps - 1, dtype=np.float64)
        else:
            self._b = None
            self._hist = np.zeros(0, dtype=np.float64)

        # 整数倍抽取相位
        self._phase = 0
        # 任意比率插值状态（跨块保留上一块末尾样本与下一输出点相对位置）
        self._prev_y = 0.0
        self._has_prev = False
        self._frac_pos = 0.0

    def reset(self) -> None:
        self._hist = np.zeros_like(self._hist)
        self._phase = 0
        self._prev_y = 0.0
        self._has_prev = False
        self._frac_pos = 0.0

    def process(self, block: np.ndarray) -> np.ndarray:
        """
        Args:
            block: float32 数组，形状 (frames,) 或 (frames, channels)

        Returns:
            float32 单声道数组（重采样后）
        """
        x = np.asarray(block, dtype=np.float64)
        if x.ndim == 2:
            x = x.mean(axis=1)
        if x.size == 0:
            return np.zeros(0, dtype=np.float32)

        if self.in_rate == self.out_rate:
            return x.astype(np.float32)

        # 降采样抗混叠低通（带状态卷积）
        if self._b is not None:
            buf = np.concatenate((self._hist, x))
            y = np.convolve(buf, self._b, mode='valid')
            self._hist = buf[len(buf) - len(self._hist):]
        else:
            y = x

        # 整数倍降采样快速路径（与 scipy.signal.lfilter 逐点一致）
        if self._exact_integer:
            out = y[self._phase::self.factor]
            self._phase = (self._phase - x.size) % self.factor
            return out.astype(np.float32)

        # 任意有理数比率跨块连续插值（覆盖 44.1k→16k、22.05k→16k、24k→16k、8k→16k 等）
        if self._has_prev:
            work = np.empty(y.size + 1, dtype=np.float64)
            work[0] = self._prev_y
            work[1:] = y
            pos0 = self._frac_pos + 1.0
        else:
            work = y
            pos0 = self._frac_pos

        max_idx = work.size - 1
        if pos0 <= max_idx:
            count = int(np.floor((max_idx - pos0) / self._step)) + 1
            positions = pos0 + np.arange(count, dtype=np.float64) * self._step
            idx = np.floor(positions).astype(np.int64)
            frac = positions - idx
            idx_next = np.minimum(idx + 1, max_idx)
            out = work[idx] * (1.0 - frac) + work[idx_next] * frac
            next_pos = pos0 + count * self._step
        else:
            out = np.zeros(0, dtype=np.float64)
            next_pos = pos0

        self._frac_pos = next_pos - work.size
        self._prev_y = float(work[-1])
        self._has_prev = True
        return out.astype(np.float32)


def float_to_pcm16(x: np.ndarray) -> bytes:
    """float32 [-1, 1] → 16-bit PCM 小端字节"""
    return (np.clip(x, -1.0, 1.0) * 32767.0).astype('<i2').tobytes()


def pcm16_to_wav(pcm: bytes, rate: int = TARGET_RATE) -> bytes:
    """裸 PCM → WAV 字节"""
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def pcm16_to_flac(pcm: bytes, rate: int = TARGET_RATE) -> Optional[bytes]:
    """裸 PCM → FLAC 字节；soundfile 不可用时返回 None"""
    try:
        import soundfile as sf
    except Exception:
        return None
    data = np.frombuffer(pcm, dtype='<i2')
    buf = io.BytesIO()
    sf.write(buf, data, rate, format='FLAC', subtype='PCM_16')
    return buf.getvalue()


def encode_audio(pcm: bytes, fmt: str = 'flac', rate: int = TARGET_RATE) -> tuple[bytes, str]:
    """
    按配置编码音频

    Returns:
        (字节, mime_type)；flac 不可用时自动回退 wav
    """
    if fmt == 'flac':
        data = pcm16_to_flac(pcm, rate)
        if data is not None:
            return data, 'audio/flac'
    return pcm16_to_wav(pcm, rate), 'audio/wav'
