# coding: utf-8
"""
图形界面

  概览   运行状态、今日用量、最近识别
  额度   每分钟限额占用、用量与费用统计、近 14 天音频时长
  文件转录  添加音视频 → 字幕 / 文本
  设置   API Key、识别选项、额度与预算、开机自启
  日志   实时运行日志

界面在主线程（Tk），识别客户端在后台线程，两边通过 gui.controller 和 events.bus 交互。
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import List, Optional

from .. import logger

UI_STALL_SECONDS = 3.0


def deliver_message(window, msg: dict) -> None:
    """
    把第二份实例发来的消息交给界面线程处理（本函数跑在单实例监听线程里）

    界面线程平时每 40 毫秒取一次队列；超过 UI_STALL_SECONDS 没取走，说明界面线程卡住了，
    这时把所有线程的调用栈写进日志——监听线程是活的，所以界面线程卡死时也能留下证据。
    """
    from .window import thread_stacks
    taken = threading.Event()

    def run() -> None:
        taken.set()
        window.handle_message(msg)

    window.bridge.post(run)
    if not taken.wait(UI_STALL_SECONDS):
        logger.error(f"界面线程 {UI_STALL_SECONDS:g} 秒内没有处理消息 {msg.get('cmd')}，疑似卡住。各线程调用栈：\n{thread_stacks()}")


def run_gui(base_dir: Path, files: Optional[List[Path]] = None, minimized: bool = False,
            instance=None) -> int:
    """
    启动界面并阻塞到退出

    instance: 已经抢到单实例锁的 SingleInstance（入口脚本在加载客户端之前就检查过）；省略则这里自己检查。
    返回退出码：0 正常；2 已有另一份在运行（已通知它显示窗口 / 转录文件）。
    """
    from config_client import ClientConfig as Config
    from core.single_instance import SingleInstance, files_message
    from .window import MainWindow

    files = files or []
    if instance is None:
        instance = SingleInstance()
        if not instance.acquire():
            SingleInstance.notify_existing(files_message(files))
            return 2

    # 界面模式下托盘由界面自己管，客户端内置的（控制台版）托盘不要启用
    Config.enable_tray = False

    # 整个文件夹搬过家后，注册表里的开机自启还指着旧路径：顺手改成当前路径（失败不影响启动）
    try:
        from . import autostart
        if autostart.refresh():
            logger.info("开机自启命令已更新为当前程序路径")
    except Exception as e:      # noqa: BLE001 — 只是修正旧路径，出错不能让界面起不来
        logger.debug(f"检查开机自启命令失败: {e}")

    window = MainWindow(base_dir)
    instance.listen(lambda msg: deliver_message(window, msg))
    window.root.after(300, window.controller.start)       # 先让窗口画出来，再去加载录音 / 快捷键等重依赖
    if files:
        window.add_files(files)
    logger.info("界面已启动")
    window.run(minimized=minimized or (Config.gui_start_minimized and not files))
    return 0
