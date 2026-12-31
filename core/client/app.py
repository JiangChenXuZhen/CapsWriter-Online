# coding: utf-8
"""
CapsWriter Online 客户端主程序门面类 (Facade)

采用外观模式统一管理音频流 (AudioStreamManager)、云端识别 (SttManager)、
识别结果处理 (ResultProcessor) 和快捷键管理 (ShortcutManager)。
"""

import os
import sys
import asyncio
import threading
from pathlib import Path

from .state import ClientState
from . import logger
from config_client import BASE_DIR, ClientConfig as Config, __version__
from core.tools.signal_handler import register_signal
from .state import console
from .stt import SttManager
from typing import TYPE_CHECKING, Optional
from .manager import (
    TrayManager,
    MicRunner, FileRunner
)
from .audio.stream import AudioStreamManager
from .audio.file_manager import AudioFileManager
from .history import HistoryStore
from .shortcut.shortcut_manager import ShortcutManager
from .shortcut.shortcut_config import Shortcut

from .udp.udp_control import UDPController

from .hotword.manager import HotwordManager
from .llm.llm_handler import LLMHandler
from .output.text_output import TextOutput
from .diary.diary_writer import DiaryWriter
from core.tools.empty_working_set import empty_current_working_set
from platform import system



class CapsWriterClient:
    """
    CapsWriter 客户端门面类
    
    管理的外部接口简洁：start()。
    """
    def __init__(self):
        # 确保正确的工作目录（打包后 core 编译在 _internal 下，运行目录以 BASE_DIR 为准）
        self.base_dir = Path(BASE_DIR).resolve()
        os.chdir(self.base_dir)
            
        # 初始化事件循环
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self._loop_thread_id: Optional[int] = None
        self._runner = None
        self._stop_lock = threading.Lock()
        self._stopping = False
        self._stopped_event = threading.Event()
            
        # 初始化状态容器
        self.state = ClientState(app=self)

        # 初始化热词管理器
        self.hotword = HotwordManager(
            hotword_files=None,
            threshold=Config.hot_thresh,
            similar_threshold=Config.hot_similar
        )

        # 4. 初始化 LLM 润色系统
        self.llm = LLMHandler(app=self)
        
        self.output = TextOutput()
        self.diary = DiaryWriter(base_path=self.base_dir)

        # 初始化各管理器
        self.stt = SttManager(self)
        self.tray = TrayManager(self)

        # 实例化硬件资源管理组件
        self.stream = AudioStreamManager(self)
        self.shortcut = ShortcutManager(self, [Shortcut(**sc) for sc in Config.shortcuts])
        self.udp = UDPController(self.shortcut)

        # 内存清理
        empty_current_working_set()

    def reload_shortcuts(self):
        """按当前 Config.shortcuts 重建快捷键监听（界面里改了快捷键或关闭 UDP 控制时均正确清理旧监听）"""
        logger.info("正在按新配置重建快捷键监听...")
        self.udp.stop()
        self.shortcut.stop()
        self.shortcut = ShortcutManager(self, [Shortcut(**sc) for sc in Config.shortcuts])
        self.shortcut.start()
        self.udp = UDPController(self.shortcut)
        if Config.udp_control:
            self.udp.start()

    def stop(self):
        """
        统一释放所有资源（幂等且线程安全；确保先完成异步 aclose 与 SQLite checkpoint 再停止事件循环）
        """
        with self._stop_lock:
            already_stopping = self._stopping
            self._stopping = True

        if already_stopping:
            # 另一线程正在执行停止流程，等待其收尾（若当前就是事件循环线程则直接返回避免死锁）
            if self._loop_thread_id != threading.get_ident():
                self._stopped_event.wait(timeout=3.5)
            return

        loop = self.loop
        if loop is not None and loop.is_running() and self._loop_thread_id != threading.get_ident():
            try:
                loop.call_soon_threadsafe(self._begin_stop_on_loop)
                self._stopped_event.wait(timeout=3.5)
                return
            except RuntimeError:
                pass

        self._begin_stop_on_loop()

    def _begin_stop_on_loop(self) -> None:
        """在事件循环线程（或循环未运行时在当前线程）执行资源释放"""
        logger.info("正在执行 CapsWriterClient 资源释放...")

        # 1. 停止硬件输入与监听组件（防止退出期间继续产生新任务）
        for comp in (self.udp, self.shortcut, self.stream, self.tray, self.hotword, self.llm):
            try:
                comp.stop()
            except Exception as e:
                logger.warning(f"停止组件 {type(comp).__name__} 时发生错误: {e}")

        # 2. 通知 ResultProcessor 与后台历史导入停止
        runner = self._runner
        processor = getattr(runner, 'processor', None) if runner is not None else None
        if processor is not None:
            try:
                processor.request_exit()
            except Exception as e:
                logger.debug(f"请求 ResultProcessor 退出失败: {e}")
        HistoryStore.request_stop_all()

        # 3. 若事件循环正在运行，先异步 await stt.aclose() 再停止循环，避免连接未关就被截断
        loop = self.loop
        if loop is not None and loop.is_running():
            asyncio.ensure_future(self._async_finalize_stop(), loop=loop)
            return

        # 事件循环未运行：同步收尾
        try:
            self.stt.stop()
        except Exception as e:
            logger.warning(f"关闭云端识别管理器时发生错误: {e}")
        self._finalize_sync_cleanup()
        self._stopped_event.set()

    async def _async_finalize_stop(self) -> None:
        """在事件循环内部完成云端连接关闭、编码子进程回收与 SQLite WAL checkpoint，最后停止循环"""
        try:
            await self.stt.aclose(timeout=2.0)
        except Exception as e:
            logger.warning(f"异步关闭云端连接时发生错误: {e}")
        finally:
            self._finalize_sync_cleanup()
            self._stopped_event.set()
            if self.loop is not None and self.loop.is_running():
                self.loop.stop()

    def _finalize_sync_cleanup(self) -> None:
        try:
            AudioFileManager.wait_or_cleanup_encoders(timeout=1.5)
        except Exception as e:
            logger.debug(f"清理编码子进程时发生错误: {e}")
        try:
            HistoryStore.checkpoint_all()
        except Exception as e:
            logger.debug(f"历史数据库 checkpoint 失败: {e}")
        try:
            self.state.reset()
        except Exception as e:
            logger.warning(f"重置状态时发生错误: {e}")
        logger.info("资源释放完成")
        console.print('[green4]再见！')


    def start(self, files=None):
        """
        启动客户端 (唯一入口)

        Args:
            files: 要转录的文件；None 时按命令行参数识别模式（有文件走文件模式，否则麦克风模式），
                   传 [] 则强制麦克风模式（界面在后台线程里跑客户端，文件由界面另行提交）。
        内部管理异步循环。
        """

        self._loop_thread_id = threading.get_ident()

        # 注册退出函数（Ctrl+C 只能在主线程注册；界面模式下客户端跑在后台线程，由界面负责退出）
        if threading.current_thread() is threading.main_thread():
            register_signal(self.stop)

        if files is None:
            files = [Path(f) for f in sys.argv[1:] if os.path.exists(f)]

        if files:
            # 文件转录模式
            runner = FileRunner(self, files)
        else:
            # 麦克风实时模式
            runner = MicRunner(self)
        self._runner = runner
        
        try:
            self.loop.run_until_complete(runner.run())
        except RuntimeError:
            ...
        finally:
            if not self.loop.is_closed() and not self.loop.is_running():
                try:
                    pending = [t for t in asyncio.all_tasks(self.loop) if not t.done()]
                    for task in pending:
                        task.cancel()
                    if pending:
                        self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                except Exception:
                    pass
                try:
                    self.loop.close()
                except Exception:
                    pass


