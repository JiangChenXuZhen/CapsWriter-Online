# coding: utf-8
"""
识别结果处理模块

提供 ResultProcessor 类用于处理云端返回的识别结果。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import sqlite3
import time
from typing import TYPE_CHECKING, List, Optional

from config_client import ClientConfig as Config
from core.client.state import console
from core.protocol import RecognitionMessage

from core.client.output.text_output import TextOutput
from core.tools.window_detector import get_active_window_info
from core.tools.format_tools import adjust_space
import keyboard
from . import logger

from core.client.udp.udp_broadcaster import broadcast_output_udp
from core.tools.zhconv import convert as zhconv_convert
from core.client.audio.file_manager import AudioFileManager
from core.client.llm.llm_write_md import write_llm_md
from core.client import telemetry
from core.client.events import bus

if TYPE_CHECKING:
    from core.client.state import ClientState
    from core.client.app import CapsWriterClient
    from core.client.hotword.manager import HotwordManager
    from core.client.diary.diary_writer import DiaryWriter



@dataclass
class PostprocessResult:
    """共享文本后处理结果（供实时听写 ResultProcessor 与历史重试流程复用）"""
    text: str
    formatted_text: str
    matches: List = field(default_factory=list)
    similars: List = field(default_factory=list)
    hotword_elapsed: float = 0.0


def format_recognition_text(text: str) -> str:
    """云端文本的客户端基础格式化：中文数字 ITN（可选）+ 中英文间距调整"""
    if Config.format_num:
        try:
            from core.tools.chinese_itn import chinese_to_num
            text = chinese_to_num(text)
        except Exception as e:
            logger.warning(f"ITN 转换失败: {e}")
    if Config.format_spell:
        text = adjust_space(text)
    return text


def postprocess_recognition_text(raw_text: str, hotword=None) -> PostprocessResult:
    """
    云端识别文本共享后处理链路（ITN → 中英文间距 → 繁体转换 → 音素热词 → 去末尾标点 → 正则规则）。

    不触发 LLM 润色或自动输出，供 ResultProcessor 与历史页一键重新识别共用，确保两处行为完全一致。
    """
    formatted = format_recognition_text((raw_text or '').strip())
    if not formatted:
        return PostprocessResult(text='', formatted_text='')

    text = formatted

    # 繁体转换
    if Config.traditional_convert:
        try:
            text = zhconv_convert(text, Config.traditional_locale)
        except Exception as e:
            logger.warning(f"繁体转换失败: {e}")

    # 1. 音素检索，热词替换
    hotword_start = time.monotonic()
    matches: List = []
    similars: List = []
    if hotword is not None:
        phoneme = hotword.get_phoneme_corrector()
        correction_result = phoneme.correct(text, k=10)
        matches = list(getattr(correction_result, 'matches', []) or [])
        similars = list(getattr(correction_result, 'similars', []) or [])
        if Config.hot:
            text = correction_result.text

    # 2. 去掉末尾符号
    text = TextOutput.strip_punc(text)

    # 3. 正则替换
    if hotword is not None and getattr(Config, 'hot_rule', True):
        text = hotword.get_rule_corrector().substitute(text)

    hotword_elapsed = time.monotonic() - hotword_start
    return PostprocessResult(
        text=text,
        formatted_text=formatted,
        matches=matches,
        similars=similars,
        hotword_elapsed=hotword_elapsed,
    )


def _estimate_tokens(text: str) -> int:
    """估算文本的 token 数"""
    if not text:
        return 0
    chinese_chars = sum(1 for c in text if '\u4e00' <= c <= '\u9fff')
    other_chars = len(text) - chinese_chars
    return int(chinese_chars / 1.5 + other_chars / 4)


async def _auto_enter(delay: float) -> None:
    """延迟发送回车键"""
    await asyncio.sleep(delay)
    keyboard.press_and_release('enter')
    logger.debug(f"自动回车已发送 (延迟 {delay}s)")


class ResultProcessor:
    """
    识别结果处理器
    
    负责处理云端返回的识别结果：
    - 按松手顺序依次等待识别结果（queue_out 里是 Future）
    - 中文数字 ITN（可选）、中英文间距调整
    - 执行热词替换
    - 可选地调用 LLM 进行润色
    - 输出最终文本
    - 保存录音和日记
    """
    
    def __init__(self, app: CapsWriterClient):
        """
        初始化结果处理器

        Args:
            app: 客户端 App 实例
        """
        self.app = app
        self._exit_event = asyncio.Event()
        self._loop = asyncio.get_running_loop()  # 保存事件循环引用

    @property
    def state(self) -> ClientState:
        """快捷访问状态单例"""
        return self.app.state

    @property
    def hotword(self) -> HotwordManager:
        """快捷访问热词管理器"""
        return self.app.hotword

    @property
    def output(self) -> TextOutput:
        """快捷访问文本输出器"""
        return self.app.output

    @property
    def diary(self) -> DiaryWriter:
        """快捷访问日记写入器"""
        return self.app.diary

    def request_exit(self):
        """请求退出处理循环（线程安全）"""
        logger.info("收到退出请求，设置退出事件")

        # 线程安全地设置事件，并放一个哨兵唤醒正在等待结果队列的 start()
        def _wake() -> None:
            self._exit_event.set()
            self.state.queue_out.put_nowait(None)

        if self._loop.is_running():
            self._loop.call_soon_threadsafe(_wake)
            logger.debug("已通过 call_soon_threadsafe 设置退出事件")
        else:
            _wake()
            logger.debug("已直接设置退出事件")
    
    def _format_llm_result(self, llm_result) -> str:
        """格式化 LLM 结果输出"""
        polished_text = llm_result.result
        role_name = llm_result.role_name
        processed = llm_result.processed
        token_count = llm_result.token_count
        generation_time = llm_result.generation_time  # 使用生成时间（从第一个 token 开始）

        polished_text = polished_text.replace('\n', ' ').replace('\r', ' ')
        max_display_length = 50
        if len(polished_text) > max_display_length:
            polished_text = polished_text[:max_display_length] + '...'

        role_label = f'[{role_name}]' if role_name else ''
        result_text = f'[green]{polished_text}[/green]' if processed else polished_text

        if token_count == 0 and polished_text:
            token_count = _estimate_tokens(polished_text)

        # 使用生成时间计算速度（更准确）
        if processed and generation_time > 0:
            speed = token_count / generation_time if token_count > 0 else 0
            speed_label = f'    {speed:.1f} tokens/s' if speed > 0 else ''
        else:
            speed_label = ''

        return f'    模型结果{role_label}：{result_text}{speed_label}'
    
    def _log_modifier_key_state(self) -> None:
        """
        检测并记录当前按下的所有键
        
        用于调试按键卡住问题。
        """
        try:
            import keyboard
            
            # 获取所有当前按下的键
            pressed_keys = keyboard._pressed_events
            
            # if pressed_keys:
            key_names = list(pressed_keys.keys())
            logger.debug(f"当前按下的键: {key_names}")
                
        except Exception as e:
            logger.debug(f"检测按键状态失败: {e}")
    
    async def start(self) -> None:
        """开启工作循环：依次取出每次录音登记的结果 Future，等到后输出"""
        while not self._exit_event.is_set():
            future = await self.state.queue_out.get()
            if future is None:      # request_exit() 放进来的退出哨兵
                break

            try:
                message = await future
                await self._handle_message(message)
            except Exception as e:
                logger.error(f"处理识别结果出错: {e}", exc_info=True)
                console.print(f'[bold red]处理识别结果出错：{e}[/]')

    def _format_text(self, text: str) -> str:
        """云端文本的客户端后处理：中文数字 ITN（可选）+ 中英文间距调整"""
        return format_recognition_text(text)

    async def _handle_message(self, message: Optional[RecognitionMessage]) -> None:
        """处理一次识别结果；message 为 None 表示识别失败或没有声音（录音文件已另行保留）"""
        if message is None:
            return
        if not message.is_final:
            return
        t_receive = time.time()

        # 先保存云端原文，后续热词规则、LLM 或目标窗口出错也有可恢复的记录。
        history = getattr(self.diary, 'history', None)
        if history is not None:
            try:
                history.add(message.text, message.time_start, self.state.audio_files.get(message.task_id),
                            task_id=message.task_id, raw_text=message.text, status='processing',
                            backend=message.backend, duration=message.duration)
            except (OSError, sqlite3.Error) as e:
                logger.warning(f'原文索引暂时不可写，将继续尝试日记归档: {e}')

        # 复用共享后处理链路：ITN / 中英文间距 / 繁体 / 音素热词 / 去末尾标点 / 正则规则
        pp = postprocess_recognition_text(message.text, self.hotword)
        original_text = pp.formatted_text
        delay = message.time_complete - message.time_submit

        if not original_text:
            console.print('    云端没有识别出文字\n')
            logger.info(f"识别结果为空: {message.task_id}")
            await asyncio.to_thread(self._discard_audio, message)
            return

        # 只记前 50 个字、且只在 DEBUG 级别：默认 INFO 时日志里不出现用户说的内容
        logger.debug(f"收到最终识别结果: {original_text[:50]}{'…' if len(original_text) > 50 else ''}, 时延: {delay:.2f}s")

        text = pp.text
        hotword_elapsed = pp.hotword_elapsed

        # 保存最近一次识别结果
        self.state.last_recognition_text = text

        # 控制台输出：时延 + 热词时延合并到一行
        hotword_label = f'  热词时延: {hotword_elapsed:.2f}s' if Config.hot else ''
        console.print(f'    转录时延：{delay:.2f}s{hotword_label}')

        # 先显示原始识别结果
        original_text_stripped = TextOutput.strip_punc(original_text)
        console.print(f'    识别结果：[green]{original_text_stripped}')

        # 如果发生了热词替换，显示替换后的结果
        if original_text_stripped != text:
            console.print(f'    热词替换：[cyan]{text}')
            logger.debug(f"热词替换后: {text[:50]}{'...' if len(text) > 50 else ''}")

        # 热词匹配情况
        matched_hotwords = pp.matches
        potential_hotwords = pp.similars

        # 1. 显示完全匹配/已替换的热词
        if matched_hotwords and Config.hot:
            # 提取热词文本 (现为 (原词, 热词, 分数))
            replaced_info = [f"{origin}->[green4]{hw}[/]" for origin, hw, score in matched_hotwords]
            console.print(f'    完全匹配：{", ".join(replaced_info)}')

        # 2. 潜在热词记录到 log
        if potential_hotwords and Config.hot:
            replaced_set = {hw for origin, hw, score in matched_hotwords}
            potential_matches = [(origin, hw, score) for origin, hw, score in potential_hotwords if hw not in replaced_set]
            if potential_matches:
                log_str = "; ".join([f"{origin}->{hw}({score:.2f})" for origin, hw, score in potential_matches])
                logger.debug(f"潜在热词: {log_str}")

        # 窗口兼容性检测
        paste = Config.paste
        process_name = get_active_window_info().get('process_name', '')
        logger.debug(f"当前活动窗口: {process_name}")
        if any(app.lower() == process_name.lower() for app in Config.paste_apps):
            paste = True
            logger.debug(f"检测到兼容性应用: {process_name}，使用粘贴模式")

        # 自动回车检测
        for app, delay in Config.enter_apps:
            if app.lower() == process_name:
                asyncio.create_task(_auto_enter(delay))

        # LLM 处理和输出
        # 原文已存档；压缩校验和录音改名放到出字之后，避免增加听写延迟。
        file_audio = None
        file_path = self.state.pop_audio_file(message.task_id)
        llm_result = None
        output_text = ''
        try:
            if Config.llm_enabled:
                llm_result = await self.app.llm.process_and_output(
                    text, paste=paste, matched_hotwords=potential_hotwords)
            else:
                await self.output.output(text, paste=paste)
                self.state.set_output_text(text)
                broadcast_output_udp(text)
            # 直接取本次结果，避免 LLM 弹窗模式沿用上一句的全局输出状态。
            output_text = llm_result.result if llm_result is not None else text
            bus.emit('result', text=output_text, raw_text=original_text_stripped,
                     backend=message.backend, fallback=message.fallback, duration=message.duration,
                     latency=time.time() - message.time_submit, ts=time.time())
            try:
                telemetry.report(message, t_receive, time.time(),
                                 llm_used=bool(llm_result and llm_result.processed))
            except Exception as e:
                logger.debug(f"阶段耗时统计失败: {e}")
        finally:
            if file_path:
                file_manager = AudioFileManager()
                file_manager.file_path = file_path
                file_audio = await asyncio.to_thread(file_manager.rename, text, message.time_start)
            self.diary.write(text, message.time_start, file_audio, task_id=message.task_id,
                             raw_text=message.text, output_text=output_text, backend=message.backend,
                             duration=message.duration, status='ok' if output_text else 'output_failed')

        # LLM 结果显示和保存
        if Config.llm_enabled and llm_result and llm_result.processed:
            console.print(self._format_llm_result(llm_result))
            write_llm_md(
                llm_result.input_text,
                llm_result.result,
                llm_result.role_name,
                message.time_start,
                file_audio
            )

        # 检测修饰键状态（调试用）
        self._log_modifier_key_state()

        console.line()
    
    def _discard_audio(self, message: RecognitionMessage) -> None:
        """空结果同样保留录音和历史，方便稍后重试。"""
        file_audio = None
        file_path = self.state.pop_audio_file(message.task_id)
        if file_path:
            file_manager = AudioFileManager()
            file_manager.file_path = file_path
            file_audio = file_manager.rename('[空]', message.time_start)
        self.diary.write('[空结果]', message.time_start, file_audio, task_id=message.task_id,
                         raw_text=message.text, status='empty', duration=message.duration)
