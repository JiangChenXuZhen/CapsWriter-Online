# coding: utf-8
"""
给界面截图（文档 / 回归检查用）

用假控制器和造好的演示数据渲染主窗口，逐页截图成 PNG。窗口以全透明方式放在屏幕内，
用 PrintWindow 抓内容，所以不会在你的屏幕上闪一下。

用法：
    python scripts/gui_screenshots.py [输出目录] [m3|m3-dark|modern|dark|modern-dark]
    # 默认输出到 docs/images，缩成 1000 像素宽；m3 / m3-dark 是 Material 3 Expressive 的浅色 / 深色，
    # modern 用 Sun Valley 风格，dark 是经典暗色，modern-dark 是 Sun Valley 的深色版；文件名带对应后缀（_m3 等）
"""

import ctypes
import os
import random
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
os.chdir(ROOT)
os.environ.setdefault('ALIYUN-APIKEY', 'demo-key-not-real')
os.environ.setdefault('GEMINI_API_KEY', 'demo-key-not-real')

MODES = ('m3', 'm3-dark', 'modern', 'dark', 'modern-dark')
_args = sys.argv[1:]
OUT = Path(_args[0]) if _args and _args[0] not in MODES else ROOT / 'docs' / 'images'
MODE = next((a for a in _args if a in MODES), 'native')
THEME_MODE = {'native': 'native', 'm3': 'm3-light', 'm3-dark': 'm3-dark', 'dark': 'dark', 'modern': 'modern',
              'modern-dark': 'modern'}[MODE]
DARK = MODE in ('dark', 'modern-dark', 'm3-dark')
SUFFIX = {'native': '', 'm3': '_m3', 'm3-dark': '_m3-dark', 'modern': '', 'dark': '_dark', 'modern-dark': '_modern-dark'}[MODE]
PAGES = ('overview', 'history', 'usage', 'files', 'settings', 'logs')


def main() -> None:
    from core.client.stt import env
    env._loaded = True      # 演示用假 Key，别让 .env 换成真的
    env._REGISTRY_FALLBACK = False
    from config_client import ClientConfig
    ClientConfig.aliyun_free_seconds = 36000        # 演示：让额度页显示「免费额度」进度条

    from core.client.events import bus
    from core.client.gui.window import MainWindow
    from core.client.usage import tracker
    from test_gui import FakeController

    OUT.mkdir(parents=True, exist_ok=True)
    now = time.time()
    tracker.configure(None)
    random.seed(3)
    for d in range(14, -1, -1):
        for _ in range(random.randint(0, 9)):
            ts = now - d * 86400 - random.randint(0, 40000)
            if random.random() < 0.7:
                tracker._add(ts, 'live', random.uniform(3, 25), 0, 0, True, False, remember=False)
            else:
                tracker._add(ts, 'sync', random.uniform(3, 25), 0, 0, True, False, remember=False)
    tracker.record('sync', audio_seconds=6.2)
    tracker.record('live', audio_seconds=12.0)

    win = MainWindow(Path(tempfile.mkdtemp()), FakeController(), use_tray=False, dark=DARK,
                     theme_mode=THEME_MODE)
    root = win.root
    # 全透明 + NOACTIVATE + 鼠标穿透，截图窗口不会抢走用户的输入焦点。
    hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
    style = ctypes.windll.user32.GetWindowLongW(hwnd, -20)
    ctypes.windll.user32.SetWindowLongW(hwnd, -20, style | 0x08000000 | 0x00000080 | 0x00000020)
    root.geometry('+60+40')
    root.attributes('-alpha', 0.0)
    root.deiconify()

    for i, text in enumerate(['今天下午三点开会，请大家准时参加。', 'Kubernetes 的 Pod 重启之后需要重新挂载卷。',
                              '把这个函数改成异步的，然后补一个单元测试。', '好的，我马上处理。']):
        bus.emit('result', text=text, raw_text=text, backend='aliyun-live' if i % 3 else 'aliyun-sync',
                 fallback=(i == 2), duration=3.2 + i, latency=0.5 + i * 0.1, ts=now - 600 + i * 60)
        win._pages['history'].store.add(text, now - 600 + i * 60, task_id=f'demo-{i}', raw_text=text)
    win._pages['history'].reload()
    bus.emit('file', file=r'D:\录音\周会.mp4', stage='chunks', done=2, total=3)
    bus.emit('file', file=r'D:\录音\访谈.m4a', stage='done', outputs=[r'D:\录音\访谈.srt', r'D:\录音\访谈.txt'])
    bus.emit('file', file=r'D:\录音\坏文件.mp3', stage='failed', message='ffmpeg 抽取音频失败：Invalid data')

    def pump(sec: float) -> None:
        end = time.time() + sec
        while time.time() < end:
            root.update()
            time.sleep(0.02)

    for name in PAGES:
        win.notebook.select(win._pages[name])
        root.geometry('+60+40')
        root.attributes('-alpha', 0.0)
        pump(0.9)
        shot(root, OUT / (name + SUFFIX + '.png'))
    win.notebook.select(win._pages['settings'])
    win._pages['settings']._canvas.yview_moveto(0.6)
    pump(0.4)
    shot(root, OUT / ('settings_storage' + SUFFIX + '.png'))
    win.close()


def shot(root, path: Path) -> None:
    import win32gui
    import win32ui
    from PIL import Image
    hwnd = int(root.frame(), 16)
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    w, h = right - left, bottom - top
    hdc = win32gui.GetWindowDC(hwnd)
    mfc = win32ui.CreateDCFromHandle(hdc)
    save = mfc.CreateCompatibleDC()
    bmp = win32ui.CreateBitmap()
    bmp.CreateCompatibleBitmap(mfc, w, h)
    save.SelectObject(bmp)
    ctypes.windll.user32.PrintWindow(hwnd, save.GetSafeHdc(), 2)
    info = bmp.GetInfo()
    img = Image.frombuffer('RGB', (info['bmWidth'], info['bmHeight']), bmp.GetBitmapBits(True), 'raw', 'BGRX', 0, 1)
    width = 1000
    img.resize((width, int(img.height * width / img.width)), Image.Resampling.LANCZOS).save(path, optimize=True)
    win32gui.DeleteObject(bmp.GetHandle())
    save.DeleteDC()
    mfc.DeleteDC()
    win32gui.ReleaseDC(hwnd, hdc)
    print('已保存', path)


if __name__ == '__main__':
    main()
