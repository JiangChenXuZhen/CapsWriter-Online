# coding: utf-8
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from config_client import ClientConfig as Config
from . import logger


class TrayManager:
    """
    托盘管理器：负责系统托盘图标的初始化、菜单构建及回调处理。
    """
    def __init__(self, app):
        self.app = app

    @property
    def state(self):
        return self.app.state

    def start(self):
        """初始化系统托盘图标"""
        if not Config.enable_tray:
            return

        try:
            from ..ui import enable_min_to_tray
        except ImportError as e:
            logger.warning(f"托盘模块导入失败，跳过托盘功能: {e}")
            return

        # 获取图标路径
        icon_path = os.path.join(self.app.base_dir, 'assets', 'icon.ico')
        
        # 启用托盘
        enable_min_to_tray(
            'CapsWriter Online',
            icon_path,
            exit_callback=self.app.stop,
            more_options=[
                ('📋 复制结果', self._copy_last_result),
                ('📁 日记', self._open_diary),
                ('✨ 热词', self._add_hotword),
                ('🧹 清除记忆', self._clear_memory),
                ('♻️ 重开音频', self._restart_audio),
            ]
        )
        logger.info("托盘图标已启用")

    def stop(self):
        """停止托盘图标"""
        if not Config.enable_tray:
            return
            
        try:
            from ..ui import stop_tray
            stop_tray()
            logger.info("TrayManager: 托盘图标已卸载")
        except Exception as e:
            logger.debug(f"TrayManager: 卸载托盘时发生错误: {e}")

    def _restart_audio(self):
        """重启音频流回调（异步派发至后台线程，避免阻塞 TrayIcon 线程）"""
        stream = getattr(self.app, 'stream', None)
        if stream is not None:
            logger.info("用户请求重启音频")
            threading.Thread(target=stream.reopen, name='ReopenAudio', daemon=True).start()

    def _clear_memory(self):
        """清除 LLM 对话历史回调"""
        from ..ui import toast
        if self.app.llm:
            self.app.llm.clear_history()
            toast("清除成功：已清除所有角色的对话历史记录", duration=3000, bg="#075077")

    def _open_diary(self):
        """用系统默认方式打开当月日记文件夹回调"""
        base = self.app.diary.base_path
        folder = base / time.strftime('%Y') / time.strftime('%m')
        folder.mkdir(parents=True, exist_ok=True)
        if sys.platform == 'win32':
            os.startfile(folder)
        elif sys.platform == 'darwin':
            subprocess.Popen(['open', folder])
        else:
            subprocess.Popen(['xdg-open', folder])

    def _add_hotword(self):
        """用系统默认方式打开热词文件回调（锚定 app.base_dir，不依赖相对 CWD）"""
        hotword_mgr = getattr(self.app, 'hotword', None)
        hot_files = getattr(hotword_mgr, 'files', None) if hotword_mgr is not None else None
        if isinstance(hot_files, dict) and hot_files.get('hot'):
            target = Path(hot_files['hot'])
            if not target.is_absolute():
                target = Path(self.app.base_dir) / target
        else:
            target = Path(self.app.base_dir) / 'hot.txt'
        target = target.resolve()
        if sys.platform == 'win32':
            os.startfile(str(target))
        elif sys.platform == 'darwin':
            subprocess.Popen(['open', str(target)])
        else:
            subprocess.Popen(['xdg-open', str(target)])

    def _copy_last_result(self):
        """复制最后一次识别结果到剪贴板回调"""
        text = self.state.last_output_text
        if text:
            from ..llm.llm_clipboard import copy_to_clipboard
            copy_to_clipboard(text)

    def _request_exit(self, icon=None, item=None):
        """托盘图标引用的退出回调"""
        logger.info("托盘退出: 用户点击退出菜单，准备清理资源并退出")
        self.app.stop()
