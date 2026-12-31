# coding: utf-8
from __future__ import annotations
from pathlib import Path
from . import logger
from ..events import bus
from config_client import ClientConfig as Config, __version__

# 这些后缀按「文本 → 重新对齐字幕时间轴」处理，其余当作音视频走云端转录
TEXT_SUFFIXES = ('.txt', '.json', '.srt', '.vtt')


async def process_file(app, file: Path) -> bool:
    """
    处理一个文件（命令行文件模式与界面共用）

    进度通过 events.bus 的 'file' 事件发布。返回是否成功。
    """
    from ..transcribe import FileTranscriber, SrtAdjuster

    if file.suffix.lower() in TEXT_SUFFIXES:
        bus.emit('file', file=str(file), stage='extract')
        if SrtAdjuster().adjust(file):
            srt = file.with_suffix('.srt')
            bus.emit('file', file=str(file), stage='done', outputs=[str(srt)] if srt.exists() else [])
            return True
        bus.emit('file', file=str(file), stage='failed', message='字幕时间轴调整失败，详见日志')
        return False

    transcriber = FileTranscriber(app, file)
    if not await transcriber.check():
        bus.emit('file', file=str(file), stage='failed', message=transcriber.fail_reason or '转录条件检查未通过')
        return False
    return await transcriber.run() is not None


class FileRunner:
    """
    文件模式运行器：负责文件转录模式下的逻辑，包括音视频文件的 ASR 转录和字幕文件的时间轴调整。
    """
    def __init__(self, app, files: list[Path]):
        self.app = app
        self.files = files

    @property
    def state(self):
        return self.app.state

    async def run(self):
        """文件转录模式主循环 (Coroutine)"""
        from ..ui import TipsDisplay
        
        TipsDisplay.show_file_tips()
        
        logger.info(f"待处理文件: {[str(f) for f in self.files]}")
        
        
        # 加载热词资源
        self.app.hotword.start()

        try:
            for file in self.files:

                logger.info(f"正在处理文件: {file}")
                await process_file(self.app, file)
                logger.info(f"文件处理完成: {file}")
            
            logger.info("所有文件已处理完成")
            
            input('\n按回车退出\n')

        except Exception as e:
            logger.error(f"文件模式运行异常: {e}", exc_info=True)
            raise
        finally:
            self.app.hotword.stop()
