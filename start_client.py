# coding: utf-8
"""
CapsWriter Online 入口

  CapsWriter-Online.exe / python start_client.py        打开图形界面（托盘常驻，按住 CapsLock / 鼠标侧键 X2 说话）
  ... --minimized                                       启动后直接最小化到托盘（开机自启用）
  ... a.mp4 b.mp3                                       打开界面并转录这些文件（也可以把文件拖到 exe 上）
  python start_client.py --no-gui [a.mp4 ...]           不开界面：控制台模式（麦克风听写，或转录文件）
  ... --quit                                            通知正在运行的那一份退出
"""

import multiprocessing
import os
import sys
import threading
import traceback
from pathlib import Path

# 打包后（PyInstaller）程序运行目录是 exe 所在的 runtime/ 目录：
# core/ 已编译进 _internal/；LLM/、config_client.py、hot.txt 放在 exe 旁边，方便直接编辑配置与角色
FROZEN = getattr(sys, 'frozen', False)
if FROZEN:
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent
os.chdir(BASE_DIR)
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

# 无控制台窗口的打包版里 sys.stdout / sys.stderr 是 None，任何 print / 日志流都会出错，先接到空设备
for _name in ('stdout', 'stderr'):
    if getattr(sys, _name) is None:
        setattr(sys, _name, open(os.devnull, 'w', encoding='utf-8'))
    else:
        try:        # 控制台是 GBK 时，音频设备名里的 ® 之类字符打印会抛 UnicodeEncodeError 拖垮启动，改成替换
            getattr(sys, _name).reconfigure(errors='replace')
        except Exception:
            pass


def parse_args(argv):
    flags = {a for a in argv if a.startswith('--')}
    files = [Path(a) for a in argv if not a.startswith('--') and os.path.exists(a)]
    return flags, files


def prepare() -> None:
    """读 Key（.env）、界面里保存的设置，开启用量记账"""
    from core.client.stt.env import load_env
    load_env()

    from core.client import settings
    settings.apply(settings.load(BASE_DIR / settings.SETTINGS_FILE))

    from core.client.usage import tracker
    tracker.configure(BASE_DIR / 'usage')


def preload_client() -> None:
    """
    在后台线程里预先导入客户端的重依赖（录音、快捷键、热词、识别……约 1.5~3 秒），和窗口的构建并行。

    窗口不依赖这些模块，所以原本是「窗口出来 → 再开始导入」；现在两件事同时做，界面出来时多半已经导入完了。
    出错不在这里报：真正用到时（界面启动客户端线程时）会再导入一次，错误照常显示给用户。
    """
    def work() -> None:
        try:
            from core.client import CapsWriterClient  # noqa: F401
        except BaseException:        # noqa: BLE001
            pass

    threading.Thread(target=work, name='PreloadClient', daemon=True).start()


def report_crash() -> None:
    """启动阶段的异常：写进 logs/crash.log，并弹窗告诉用户（窗口版没有控制台可看）"""
    text = traceback.format_exc()
    try:
        (BASE_DIR / 'logs').mkdir(exist_ok=True)
        with open(BASE_DIR / 'logs' / 'crash.log', 'a', encoding='utf-8') as f:
            f.write(text + '\n')
    except OSError:
        pass
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(
            None, f'CapsWriter Online 启动失败：\n\n{text.strip().splitlines()[-1]}\n\n详情见 logs\\crash.log',
            'CapsWriter Online', 0x10)
    except Exception:
        print(text, file=sys.stderr)


def main() -> int:
    flags, files = parse_args(sys.argv[1:])

    if '--quit' in flags:       # 让正在运行的那一份退出（升级 / 重装前用）
        from core.single_instance import SingleInstance
        return 0 if SingleInstance.notify_existing({'cmd': 'quit'}) else 1

    instance = None
    if '--no-gui' not in flags:
        # 先于加载客户端检查是否已有一份在运行：第二份几乎立刻退出，只是让第一份显示窗口 / 转录文件
        from core.single_instance import SingleInstance, files_message
        instance = SingleInstance()
        if not instance.acquire():
            SingleInstance.notify_existing(files_message(files))
            return 2

    prepare()

    if '--no-gui' in flags:
        from core.client import CapsWriterClient
        CapsWriterClient().start()
        return 0

    preload_client()
    from core.client.webui import run_webui
    try:
        return run_webui(BASE_DIR, files, minimized='--minimized' in flags, instance=instance)
    finally:
        if instance is not None:
            instance.close()


if __name__ == '__main__':
    multiprocessing.freeze_support()
    try:
        code = main()
    except BaseException:
        report_crash()
        code = 1
    exit_code = code if isinstance(code, int) else 0
    # 优雅退出：先刷盘 SQLite WAL 与日志，再走正常 sys.exit()（仅用 3 秒守护看门狗兜底防第三方非守护线程挂死）
    try:
        from core.client.history import HistoryStore
        HistoryStore.request_stop_all()
        HistoryStore.checkpoint_all()
    except Exception:
        pass
    try:
        import logging
        logging.shutdown()
    except Exception:
        pass
    _fallback_exit = threading.Timer(3.0, os._exit, args=(exit_code,))
    _fallback_exit.daemon = True
    _fallback_exit.start()
    sys.exit(exit_code)
