# coding: utf-8
import asyncio
from . import logger
from ..ui import TipsDisplay
from config_client import ClientConfig as Config, __version__


class MicRunner:
    """
    麦克风模式运行器：负责麦克风模式下的资源初始化、识别处理器循环及生命周期监控。
    """
    def __init__(self, app):
        self.app = app
        self.processor = None

    @property
    def state(self):
        return self.app.state

    @property
    def tray_manager(self):
        return self.app.tray

    def start_resources(self):
        """初始化麦克风模式特有资源 (音频硬件、快捷键、UI 托盘)"""
        # 1. 托盘
        self.tray_manager.start()

        # 2. UI 提示
        TipsDisplay.show_mic_tips()

        # 3. 开启运行组件 (音频流、快捷键监听)
        self.app.stream.start()
        self.app.shortcut.start()
        
        # 4. 开启 UDP 控制 (如果启用)
        if Config.udp_control:
            self.app.udp.start()

        # 5. 开启后台服务 (热词、LLM)
        self.app.hotword.start()
        self.app.llm.start()

    async def run(self):
        """麦克风模式主入口"""
        
        logger.info("=" * 50)
        logger.info(f"CapsWriter Online Client {__version__} (麦克风模式)")
        logger.info(f"日志级别: {Config.log_level}")
        
        # 1. 先发起云端预热（验证 Key、避免首句 TLS 冷启动，并定时保活）：网络握手在事件循环里进行，
        #    同时把阻塞的本地初始化（打开麦克风约 0.5 秒、挂键盘鼠标监听……）放到线程里做，两边互不等待，
        #    「就绪」比先后串行快约半秒。这些组件都不碰事件循环，在线程里启动是安全的。
        self.app.stt.start_keepalive()
        await asyncio.get_running_loop().run_in_executor(None, self.start_resources)

        # 3. 启动核心处理器 (按松手顺序等待并输出识别结果)
        from ..output import ResultProcessor
        self.processor = ResultProcessor(self.app)
        await self.processor.start()
            

