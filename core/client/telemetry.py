# coding: utf-8
"""
录音到上屏的阶段耗时打点

阶段（按时间顺序）：
    press → first_audio → release → request_sent → first_byte → final → typed

    T1  快捷键按下 → 收到第一块麦克风音频（音频采集启动）
    T2  松开快捷键 → 请求发出（同步模式：编码 + 起传；Live 模式：松手即发出，约 0）
    T3a 请求发出 → 收到第一个响应字节/事件（网络往返 + 云端排队/推理）
    T3b 第一个响应 → 最终文本到手（下载 + 解析）
    T4  最终文本到手 → 文本输出完成（热词、LLM 润色、粘贴或模拟按键）

每句都写入日志；松手到上屏总耗时超过 latency_report_threshold 时在控制台打印拆解，并指出主要阻塞原因。
"""

from __future__ import annotations

from typing import Dict, Optional, TYPE_CHECKING

from config_client import ClientConfig as Config
from core.client.state import console
from . import logger

if TYPE_CHECKING:
    from core.protocol import RecognitionMessage

# 音频采集启动超过该值，认为发生了音频设备重连
AUDIO_START_THRESHOLD = 0.5

_marks: Dict[str, Dict[str, float]] = {}


def mark(task_id: str, key: str, t: float, overwrite: bool = True) -> None:
    """记录某个任务在某阶段的时间戳（press / first_audio / release）"""
    marks = _marks.setdefault(task_id, {})
    if overwrite or key not in marks:
        marks[key] = t


def discard(task_id: Optional[str]) -> None:
    """录音被取消时丢弃打点"""
    if task_id:
        _marks.pop(task_id, None)


def _ms(seconds: float) -> str:
    return f'{seconds * 1000:.0f}ms'


def report(message: RecognitionMessage, t_receive: float, t_output_done: float, llm_used: bool) -> None:
    """计算并输出阶段耗时拆解（仅针对麦克风录音任务，文件转录没有打点会直接跳过）"""
    marks = _marks.pop(message.task_id, None)
    if not marks or 'release' not in marks:
        return

    release = marks['release']
    stages = []     # (名称, 耗时秒, 阻塞原因)

    t1 = marks['first_audio'] - marks['press'] if 'first_audio' in marks and 'press' in marks else None
    first_byte = message.time_first_byte or message.time_complete

    stages.append(('T2 发出请求', max(message.time_submit - release, 0.0), '音频编码/上传起步'))
    stages.append(('T3a 云端响应', max(first_byte - message.time_submit, 0.0),
                   '网络往返 + 云端识别（若是首句可能含 TLS/连接冷启动）'))
    stages.append(('T3b 取回结果', max(message.time_complete - first_byte, 0.0), '结果下载/解析'))
    stages.append(('T4 输出', max(t_output_done - message.time_complete, 0.0),
                   'LLM 润色/文本输出' if llm_used else '热词/文本输出/模拟按键'))

    total = t_output_done - release
    parts = ', '.join(f'{name}={_ms(sec)}' for name, sec, _ in stages)
    t1_text = f'T1 采集启动={_ms(t1)}, ' if t1 is not None else ''
    tag = f'{message.backend or "?"}{"(回退)" if message.fallback else ""}'
    logger.info(f"阶段耗时: {message.task_id[:8]} [{tag}], {t1_text}{parts}, 松手到上屏={_ms(total)}")

    if total < Config.latency_report_threshold:
        return

    # 找出松手后最耗时的阶段作为主要阻塞原因；采集启动过慢单独标出（它发生在松手之前）
    name, sec, cause = max(stages, key=lambda s: s[1])
    causes = [f'{cause}（{name} {sec:.2f}s，占 {sec / total * 100:.0f}%）']
    if t1 is not None and t1 > AUDIO_START_THRESHOLD:
        causes.append(f'音频重连（T1 采集启动 {t1:.2f}s，按下后开头的语音可能丢失）')
    if message.fallback:
        causes.append('Live 失败后回退到整段识别')

    console.print(f'    [bold yellow]上屏耗时 {total:.2f}s，超过 {Config.latency_report_threshold:.1f}s，阶段拆解（{tag}）：')
    if t1 is not None:
        console.print(f'      T1 采集启动：{_ms(t1)}')
    for stage_name, stage_sec, _ in stages:
        console.print(f'      {stage_name}：{_ms(stage_sec)}')
    console.print(f'    [bold yellow]主要阻塞：{"；".join(causes)}')
    logger.warning(f"上屏耗时 {total:.2f}s 超过阈值，主要阻塞：{'；'.join(causes)}")
