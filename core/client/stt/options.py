# coding: utf-8
"""
识别选项与语言映射

SttOptions 描述一次识别请求；validate() 负责把官方文档里的互斥规则校验掉，
冲突时抛清晰的中文错误，绝不静默丢参数。

互斥关系（见 ONLINE_PORT_PLAN.md §2.2）：
    smart 模式          ⟂ 词级时间戳、⟂ 说话人区分
    custom_vocabulary   ⟂ 词级时间戳、⟂ 说话人区分
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Sequence, Union

from .errors import SttConfigError

# 旧配置里易读的语言名 → BCP-47
LANGUAGE_MAP = {
    'auto': [],
    'chinese': ['cmn-Hans-CN'],
    'cantonese': ['yue-Hant-HK'],
    'english': ['en-US'],
    'japanese': ['ja-JP'],
    'korean': ['ko-KR'],
    'german': ['de-DE'],
    'french': ['fr-FR'],
    'russian': ['ru-RU'],
    'spanish': ['es-419'],
    'portuguese': ['pt-BR'],
    'arabic': ['ar-EG'],
    'hindi': ['hi-IN'],
    'thai': ['th-TH'],
    'vietnamese': ['vi-VN'],
    'indonesian': ['id-ID'],
}

MODE_SMART = 'smart'
MODE_VERBATIM = 'verbatim'


def resolve_language(language: Union[str, Sequence[str], None]) -> List[str]:
    """
    把配置里的 language 转成 BCP-47 列表

    - 'auto' / '' / None  → []（自动检测，支持中英夹杂）
    - 'chinese' 等易读名  → 查 LANGUAGE_MAP
    - 'cmn-Hans-CN'       → 当作 BCP-47 原样使用
    - ['cmn-Hans-CN', 'en-US'] → 原样使用（允许多语言提示）
    """
    if language is None:
        return []
    if isinstance(language, (list, tuple)):
        return [str(c).strip() for c in language if str(c).strip()]
    name = str(language).strip()
    if not name:
        return []
    key = name.lower()
    if key in LANGUAGE_MAP:
        return list(LANGUAGE_MAP[key])
    # 形如 xx / xx-XX / xxx-Hans-CN 的认为已经是 BCP-47
    if '-' in name or (name.isalpha() and 2 <= len(name) <= 3):
        return [name]
    raise SttConfigError(
        f'不认识的识别语言：{language!r}。可用：{", ".join(LANGUAGE_MAP)}，或直接写 BCP-47 代码（如 "cmn-Hans-CN"）'
    )


@dataclass
class SttOptions:
    """一次识别请求的选项"""
    language_codes: List[str] = field(default_factory=list)   # 空 = 自动检测
    vocabulary: List[str] = field(default_factory=list)       # custom_vocabulary
    mode: str = MODE_SMART                                    # 'smart' | 'verbatim'
    word_timestamps: bool = False                             # 词级时间戳（仅同步端点）
    diarization: bool = False                                 # 说话人区分（仅同步端点，第一版保留接口）
    provider: str = 'gemini'                                  # 'gemini' | 'aliyun'；互斥规则只对 gemini 生效

    def validate(self, *, live: bool = False) -> None:
        """校验互斥规则，冲突时抛 SttConfigError"""
        if self.mode not in (MODE_SMART, MODE_VERBATIM):
            raise SttConfigError(f'识别模式只能是 "smart" 或 "verbatim"，收到 {self.mode!r}')

        if self.provider != 'gemini':
            # 阿里云：词级时间戳与热词可同时用；没有说话人区分（文件转录脚本 out/fun_asr_transcribe.py 才有）
            if self.diarization:
                raise SttConfigError('实时识别不支持说话人区分')
            if len(self.vocabulary) > 1000:
                raise SttConfigError(f'热词表最多 1000 条，当前 {len(self.vocabulary)} 条')
            return

        if live and (self.word_timestamps or self.diarization):
            raise SttConfigError('Live 流式端点不支持词级时间戳和说话人区分，请改用同步端点')

        if self.mode == MODE_SMART:
            if self.word_timestamps:
                raise SttConfigError('smart 模式与词级时间戳互斥，请改用 verbatim 模式')
            if self.diarization:
                raise SttConfigError('smart 模式与说话人区分互斥，请改用 verbatim 模式')

        if self.vocabulary:
            if self.word_timestamps:
                raise SttConfigError('自定义词表与词级时间戳互斥，请清空词表（出字幕时只靠客户端热词替换）')
            if self.diarization:
                raise SttConfigError('自定义词表与说话人区分互斥，请清空词表')

        if len(self.vocabulary) > 1000:
            raise SttConfigError(f'自定义词表最多 1000 条，当前 {len(self.vocabulary)} 条')

    def transcription_config(self) -> dict:
        """生成同步端点 generation_config.transcription_config（REST JSON）"""
        cfg: dict = {}
        if self.language_codes:
            cfg['language_codes'] = list(self.language_codes)
        if self.vocabulary:
            cfg['custom_vocabulary'] = list(self.vocabulary)
        if self.mode == MODE_SMART:
            cfg['mode'] = 'smart'
        else:
            verbatim: dict = {'type': 'verbatim'}
            if self.word_timestamps:
                verbatim['timestamp_granularities'] = ['word']
            if self.diarization:
                verbatim['diarization_mode'] = 'speaker'
            # 默认模式就是 verbatim，没有额外参数时可以省略，但显式写出更不易被默认值变动影响
            cfg['mode'] = verbatim
        return cfg
