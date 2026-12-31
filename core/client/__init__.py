# coding: utf-8
"""
客户端模块

提供 CapsWriter 客户端的所有功能模块。

模块架构：
- state: 客户端状态管理
- stt/: 云端识别（阿里云百炼 / Gemini：整段 / 流式 / 回退 / 预热）
- audio/: 音频相关（录制、流、文件管理）
- shortcut/: 快捷键处理（原 input/）
- output/: 结果处理和输出（原 processing/）
- udp/: UDP 控制
- transcribe/: 文件转录
- diary/: 日记写入
- ui/: 用户界面
"""

from config_client import ClientConfig as Config
from core.logger import get_logger, setup_logger

# 直接在这里配置主日志级别
setup_logger('client', level=Config.log_level)
logger = get_logger('client')

__all__ = [
    'CapsWriterClient',
]


def __getattr__(name):
    """
    门面类按需加载

    core.client.app 会引入录音、快捷键、热词、LLM 等一大串依赖，要几秒钟；界面、用量统计、设置这些
    模块只需要 core.client 包本身，所以不在这里提前加载，让窗口能先出来。
    """
    if name == 'CapsWriterClient':
        from core.client.app import CapsWriterClient
        return CapsWriterClient
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

