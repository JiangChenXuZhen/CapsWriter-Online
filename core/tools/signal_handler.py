import signal
import threading
import time


class SignalHandler:
    def __init__(self, callback):
        self.last_time = 0.0
        self.callback = callback
        self._triggered = False

    def __call__(self, signum, frame):
        now = time.time()
        if now - self.last_time > 1.0:
            self.last_time = now
            print(f"\n收到 {signal.Signals(signum).name}，1秒内再次按下将会退出...")
        else:
            print(f"\n收到 {signal.Signals(signum).name}，确认退出...\n")
            self.last_time = 0.0
            if not self._triggered:
                self._triggered = True
                # 不在操作系统信号处理器内直接执行带锁/I/O 的清理，改为独立线程异步触发避免死锁
                threading.Thread(target=self.callback, name='SignalStop', daemon=True).start()


def register_signal(callback):
    signal.signal(signal.SIGINT, SignalHandler(callback))
