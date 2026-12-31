# coding: utf-8
"""
识别结果数据类

云端识别后端（core/client/stt/）产出 RecognitionMessage，
下游的热词替换、LLM 角色、输出、日记、文件转录结果保存都吃这个结构。
"""

from __future__ import annotations
from dataclasses import dataclass, field, asdict
from typing import List


@dataclass
class RecognitionMessage:
    """
    识别结果消息

    Attributes:
        task_id: 任务唯一标识
        is_final: 是否为最终结果
        duration: 音频总时长（秒）
        time_start: 录音/音频开始时间戳
        time_submit: 请求发出时间戳（Live 模式为松手时刻）
        time_complete: 最终文本到手时间戳
        time_first_byte: 松手后收到的第一个响应字节/事件的时间戳（阶段打点，可选）
        backend: 产出结果的后端名称（'gemini-sync' / 'gemini-live' / 'fake'）
        fallback: 是否经过了「Live 失败回退到 Sync」

        text: 主要输出 - 识别出的整段文本
        text_accu: 精确输出 - 用于字幕生成的文本（文件转录时为多块合并去重后的结果）
        tokens: 字级 token 列表（与 timestamps 对应）
        timestamps: 字级时间戳列表（秒）
    """
    task_id: str
    is_final: bool
    duration: float
    time_start: float
    time_submit: float
    time_complete: float

    text: str

    text_accu: str = ''
    tokens: List[str] = field(default_factory=list)
    timestamps: List[float] = field(default_factory=list)

    time_first_byte: float = 0.0
    backend: str = ''
    fallback: bool = False

    def to_dict(self) -> dict:
        """转换为字典"""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> RecognitionMessage:
        """从字典创建实例"""
        return cls(
            task_id=data['task_id'],
            is_final=data['is_final'],
            duration=data['duration'],
            time_start=data['time_start'],
            time_submit=data['time_submit'],
            time_complete=data['time_complete'],
            text=data['text'],
            text_accu=data.get('text_accu', ''),
            tokens=data.get('tokens', []),
            timestamps=data.get('timestamps', []),
            time_first_byte=data.get('time_first_byte', 0.0),
            backend=data.get('backend', ''),
            fallback=data.get('fallback', False),
        )
