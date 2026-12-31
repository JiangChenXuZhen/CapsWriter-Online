# coding: utf-8
"""子进程相关的小工具"""

import subprocess

# 无控制台窗口的打包版（windowed exe）里启动 ffmpeg 这类控制台程序时，系统会给它新开一个黑窗，加上这个标志就不会
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
