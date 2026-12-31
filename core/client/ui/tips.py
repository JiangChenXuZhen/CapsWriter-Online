# coding: utf-8
"""
提示信息显示模块

提供 TipsDisplay 类用于显示启动提示信息。
"""

from __future__ import annotations

import os

from rich.markdown import Markdown

from core.client.state import console
from core.client.stt.env import key_env_name, provider
from config_client import ClientConfig as Config, __version__
from . import logger



def _provider_name() -> str:
    return '阿里云百炼 Fun-ASR / Qwen-Audio' if provider() == 'aliyun' else 'Gemini 3.5 Transcribe'


def _model_name() -> str:
    if provider() == 'aliyun':
        return str(Config.aliyun_model)
    return str(Config.gemini_model_live if Config.stt_backend == 'live' else Config.gemini_model_sync)


def _privacy_note() -> str:
    if provider() == 'aliyun':
        return '你说的话会上传到阿里云百炼做识别；是否被用于改进产品请以阿里云的服务条款为准。'
    return '你说的话会上传到 Google。**免费层数据可能被用于改进产品**，听写个人内容请使用付费层（Tier 1 起）。'


def _format_shortcut_name(key: str) -> str:
    """
    格式化快捷键名称用于显示

    Args:
        key: 快捷键名称（如 'caps_lock', 'f12'）

    Returns:
        str: 格式化后的名称（如 'CapsLock', 'F12'）
    """
    # 将下划线替换为空格，然后标题化
    return key.replace('_', ' ').title()


def _get_shortcuts_display() -> str:
    """
    获取所有启用快捷键的显示字符串

    Returns:
        str: 格式化的快捷键列表，用逗号分隔
    """
    enabled_shortcuts = [sc for sc in Config.shortcuts if sc.get('enabled', True)]
    if not enabled_shortcuts:
        return '未配置快捷键'

    # 格式化每个快捷键名称
    formatted = [_format_shortcut_name(sc['key']) for sc in enabled_shortcuts]
    return '、'.join(formatted)


class TipsDisplay:
    """
    提示信息显示器
    
    显示客户端启动时的提示信息。
    """
    
    @staticmethod
    def show_mic_tips() -> None:
        """显示麦克风模式的启动提示"""
        shortcuts_display = _get_shortcuts_display()

        console.rule('[bold #d55252]CapsWriter Online Client[/]')
        console.print(f'\n版本：[bold green]{__version__}[/]')

        markdown = f'''

基于 [CapsWriter-Offline](https://github.com/HaujetZhao/CapsWriter-Offline) 改造的**纯在线**语音输入工具，
识别全部走云端（**{_provider_name()}**），本机不加载任何识别模型。

使用步骤：

1. 在项目根目录的 `.env` 里设置 `{key_env_name()}`（见 `.env.example`），或在系统环境变量里设置。
2. 按住快捷键（`{shortcuts_display}`）说话，松开即输入。
3. 将音视频文件拖动到 `start_client.bat` 上松开，可转录生成字幕。


特性：

1. **云端识别**：Live 模式边说边传，松手后约 0.5 秒出字；多语言自动检测，支持中英夹杂。
2. **热词系统**：`hot.txt` 既作为云端词表提示，也做音素级模糊匹配兜底替换。
3. **正则替换**：支持 `hot-rule.txt` 强制替换规则。
4. **LLM 助手**：支持调用大语言模型，用于润色、翻译、代码助手等角色，可配置读取选中文字。
5. **日记归档**：自动归档每日语音记录及其识别结果。
6. **托盘管理**：右键托盘图标可快速打开日记、热词，或清除 LLM 记忆。


注意事项：

1. 当前快捷键：`{shortcuts_display}`，可在 `config_client.py` 中修改。
2. 如需在管理员权限运行的程序（如任务管理器、游戏）中输入，请**以管理员权限运行客户端**。
3. 识别结果默认去除末尾逗句号。
4. {_privacy_note()}
5. 录音保存功能：默认用 Opus 高压缩语音保存，可在设置里换成 MP3 / WAV；无 FFmpeg 或压缩失败时保留 WAV。全部历史与录音可在「历史」页查看。
        '''

        console.print(Markdown(markdown), highlight=True)
        console.rule()
        console.print(f'\n当前基文件夹：[cyan underline]{os.getcwd()}[/]')
        console.print(f'\n识别后端：[cyan]{Config.stt_backend}[/]（{_model_name()}）')
        console.print(f'\n当前所用快捷键：[green4]{shortcuts_display}[/]')
        console.line()

        logger.debug("已显示麦克风模式启动提示")
    
    @staticmethod
    def show_file_tips() -> None:
        """显示文件转录模式的启动提示"""
        console.print(f'\n版本：[bold green]{__version__}[/]')

        markdown = '\n基于 [CapsWriter-Offline](https://github.com/HaujetZhao/CapsWriter-Offline) 改造的纯在线版'
        console.print(Markdown(markdown), highlight=True)
        console.print(f'当前基文件夹：[cyan underline]{os.getcwd()}[/]')
        console.print(f'识别模型：[cyan]{_model_name()}[/]（文件转录：词级时间戳）')
        
        logger.debug("已显示文件转录模式启动提示")
