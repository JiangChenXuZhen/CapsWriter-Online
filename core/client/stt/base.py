# coding: utf-8
"""
云端识别后端接口

SttBackend  : 一个云端识别服务（同步整段 + 可选流式）
LiveSession : 一次按住说话对应的流式会话

后端只负责「音频 → 文本(+词级信息)」，返回 SttResult；
把 SttResult 包装成下游吃的 RecognitionMessage 由 DictationSession / FileTranscriber 完成。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, List, Optional, Protocol, runtime_checkable

from .options import SttOptions
from .parse import WordInfo


@dataclass
class SttResult:
    """后端原始输出"""
    text: str
    words: List[WordInfo] = field(default_factory=list)
    time_submit: float = 0.0        # 请求发出（Live：松手）时刻
    time_first_byte: float = 0.0    # 松手后第一个响应字节 / 事件的时刻
    time_complete: float = 0.0      # 最终文本到手时刻
    backend: str = ''
    input_tokens: int = 0           # 云端返回的真实 token 数（同步端点有；Live 没有则为 0）
    output_tokens: int = 0


@runtime_checkable
class LiveSession(Protocol):
    """一次按住说话的流式会话"""

    on_interim: Optional[Callable[[str], None]]     # 临时文本回调（会被后续结果覆盖）

    def push(self, pcm16: bytes) -> None:
        """推一块 16kHz/单声道/int16 PCM；非阻塞，会话尚未建立时先缓存"""

    async def finish(self) -> SttResult:
        """松手：通知音频结束，等定稿文本"""

    def abort(self) -> None:
        """放弃会话（短按取消 / 出错）"""


@runtime_checkable
class SttBackend(Protocol):
    """云端识别后端"""

    name: str

    async def transcribe(self, audio: bytes, mime: str, opts: SttOptions, *,
                         max_rate_limit_wait: float = 5.0, timeout: Optional[float] = None,
                         audio_seconds: float = 0.0) -> SttResult:
        """
        整段音频识别（同步端点）

        Args:
            max_rate_limit_wait: 遇到 429 最多愿意等多少秒（麦克风听写短，文件转录长）
            timeout: 单次请求超时（秒），None 用 stt_timeout
            audio_seconds: 这段音频的时长，仅用于用量统计
        """

    def open_live(self, opts: SttOptions) -> Optional[LiveSession]:
        """开一个流式会话；后端不支持流式时返回 None"""

    async def warmup(self) -> None:
        """预热连接（TLS 握手），同时验证 Key"""

    async def aclose(self) -> None:
        """释放连接"""
