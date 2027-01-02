import os
import sys
from pathlib import Path

# 版本信息
__version__ = '1.1.1'

# 项目运行根目录（打包版以 exe 所在目录为准，源码版以本文件所在目录为准）
if getattr(sys, 'frozen', False):
    BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))


# 客户端配置
class ClientConfig:
    # ===== 云端识别服务商 =====
    stt_provider = 'aliyun'                 # 'aliyun'（阿里云百炼：Fun-ASR / Qwen-Audio 流式模型，默认）或 'gemini'（Google Gemini 3.5 Transcribe）

    # ===== 阿里云百炼（stt_provider = 'aliyun'）=====
    # 实时识别走 WebSocket；stt_backend 同样适用：'live' 边说边传，'sync' 松手后一次性发出
    aliyun_model = 'fun-asr-realtime'       # 模型 ID。可选 'fun-asr-realtime'（默认）、'qwen-audio-4-asr-streaming'（2026-12-30 新发布，国际站 $0.00005/秒、36000 秒免费额度）、'qwen-audio-3.1-asr-flash-streaming'
    aliyun_region = 'sg'                    # 'sg' 新加坡（国际站，dashscope-intl）或 'cn' 北京（国内站）；两个地域的 Key 不通用
    aliyun_workspace_id = ''                # 可选：业务空间 ID；填了就改用专属域名（也可用环境变量 DASHSCOPE_WORKSPACE_ID）
    aliyun_api_key_env = 'ALIYUN-APIKEY'    # API Key 环境变量名（界面里填的 Key 也写这个名字）
    aliyun_api_key_fallback_envs = ('DASHSCOPE_API_KEY',)   # 上面那个没有时，再依次找这些常见名字
    aliyun_max_sentence_silence = 0         # 断句静音阈值（毫秒，200~6000）；0 = 用服务端默认（Fun-ASR 1300）
    aliyun_price_per_second = 0.00009       # 估算单价（美元 / 音频秒；保留默认 0.00009 时自动按模型取价：qwen-audio-4-asr-streaming 为 $0.00005/秒；改了则按自定义值算）
    aliyun_free_seconds = 0                 # 你的免费额度（音频秒，qwen-audio-4-asr-streaming 通常为 36000）；> 0 时额度页显示剩余进度条，0 为不显示

    # ===== 云端识别（Gemini 3.5 Transcribe，stt_provider = 'gemini'）=====
    # 注意：免费层的数据可能被 Google 用于改进产品，听写个人内容建议在 AI Studio 绑定计费（Tier 1 起）
    stt_backend = 'live'                    # 'live'（边说边传，延迟更低）或 'sync'（松手后整段上传）；live 失败时自动回退 sync
    gemini_model_sync = 'gemini-3.5-transcribe'         # 整段 / 文件转录模型 ID（预览版，ID 可能变，不要硬编码到代码里）
    gemini_model_live = 'gemini-3.5-transcribe-live'    # 流式转录模型 ID
    api_key_env = 'GEMINI_API_KEY'          # API Key 只从环境变量 / .env 读取，不要写进代码
    stt_timeout = 30                        # 同步请求超时（秒）
    stt_retries = 2                         # 网络 / 5xx / 429 重试次数（指数退避）
    transcribe_mode = 'smart'               # 麦克风听写：'smart'（去语气词、数字格式化）或 'verbatim'（原样）；文件转录出字幕时强制 verbatim + 词级时间戳
    vocab_max_terms = 100                   # 从 hot.txt 取多少条做 custom_vocabulary（官方建议 ≤100）
    max_record_seconds = 540                # 单次按住最长秒数（Live 单会话上限 10 分钟，留余量）
    sync_audio_format = 'flac'              # 同步上传的音频格式：'flac'（体积更小）或 'wav'
    keepalive_interval = 240                # 闲置时每隔多少秒预热一次连接（TLS 冷启动），0 为关闭
    language = 'auto'                       # 识别语言：'auto'（自动检测，支持中英夹杂）、'chinese'、'english'、'japanese' 等，
                                            # 也可直接写 BCP-47 列表，如 ['cmn-Hans-CN', 'en-US']，见 docs/languages.md

    # ===== 额度与用量（界面「额度」页）=====
    # Google 没有按 Key 查询剩余额度的接口，这里是本机统计 + 你填写的限额；官方用量以 AI Studio 为准
    quota_rpm = 10                          # 同步端点每分钟请求数上限（Tier 1 实测 10；按你的层级在 AI Studio → Rate limits 查看后修改）
    quota_tpm = 10000                       # 同步端点每分钟输入 token 上限（Tier 1 实测 10000）
    price_per_minute_sync = 0.005           # 同步端点估算单价（美元 / 音频分钟，Standard，以官方为准）
    price_per_minute_live = 0.009           # Live 估算单价（美元 / 音频分钟，Standard，以官方为准）
    monthly_budget_usd = 0                  # 每月预算（美元）；> 0 时额度页显示预算进度条，0 为不设

    # ===== 界面 =====
    gui_theme = 'auto'                      # 界面风格：'auto' WinUI 3（Fluent 2）跟随系统深浅色（默认）/ 'winui3-light' / 'winui3-dark' / 'm3-auto' / 'm3-light' / 'm3-dark' Material 3 Expressive / 'native' 经典浅色 / 'dark' 经典暗色 / 'modern' Sun Valley
    caption_mode = 'status'                 # 按住说话时屏幕下方的提示条：'off' 不显示 / 'status' 显示「正在听… / 识别中…」/ 'live' 另外边说边显示实时字幕（Live 模式）
    gui_start_minimized = False             # 启动时直接最小化到托盘（开机自启会自动带 --minimized）
    gui_close_to_tray = True                # 点窗口右上角 × 时最小化到托盘而不是退出

    # 快捷键配置列表
    shortcuts = [
        {
            'key': 'caps_lock',     # 监听大写锁定键
            'type': 'keyboard',     # 是键盘快捷键
            'suppress': True,      # 阻塞按键（短按会补发）
            'hold_mode': True,      # 长按模式
            'enabled': True         # 启用此快捷键
        },
        {
            'key': 'x2',
            'type': 'mouse',
            'suppress': True,
            'hold_mode': True,
            'enabled': True
        },
    ]

    threshold    = 0.3          # 快捷键触发阈值（秒）

    paste        = True         # 默认以线程安全剪贴板粘贴上屏（整段瞬出且自动保护非文本剪贴板）；改为 False 则用批量 Unicode 模拟打字
    restore_clip = True         # 模拟粘贴后是否恢复剪贴板
    clipboard_restore_delay = 0.35  # 模拟粘贴后等待多久再恢复剪贴板（秒），防止慢应用误贴旧剪贴板内容
    paste_apps   = ['WeiXin.exe', 'Telegram.exe']  # 匹配时强制粘贴

    # 音频采集与蓝牙兼容
    mic_on_demand = False       # 按需开启麦克风（蓝牙耳机友好：空闲不常驻占用麦，避免强制锁在低音质 HFP 通话模式）
    mic_idle_close_seconds = 3.0  # 按需开麦模式下，松手后保留麦打开的宽限秒数（连续说话免重复开关）

    # 终端进程列表（LLM 开启读选中文本时跳过自动 Ctrl+C，避免误发 SIGINT 中断前台命令）
    selection_skip_terminals = True
    terminal_apps = [
        'cmd.exe', 'powershell.exe', 'pwsh.exe', 'WindowsTerminal.exe', 'conhost.exe',
        'mintty.exe', 'wezterm-gui.exe', 'alacritty.exe', 'kitty.exe',
        'Hyper.exe', 'ConEmu64.exe', 'ConEmu.exe', 'Cmder.exe', 'Tabby.exe', 'FluentTerminal.App.exe',
    ]

    enter_apps   = [('happ.exe', 0.5), ('hexin.exe', 0.5)]  # (应用名, 延迟秒数) 输出完成后自动回车，如同花顺，输入股票名后，需要回车才能切换

    save_audio = True           # 是否保存录音文件（识别失败时录音一定会保留，方便重试）
    audio_archive_format = 'opus'  # 新录音归档：opus（24 kbps 单声道语音）/ mp3（64 kbps）/ wav；不改动已有录音
    audio_name_len = 20         # 将录音识别结果的前多少个字存储到录音文件名中，建议不要超过200

    trash_punc = '，。,.'       # 识别结果要消除的末尾标点
    trash_punc_thresh = 8       # 识别结果的单词数量低于阈值时，强制去除末尾标点
    trash_punc_apps = ['WeiXin.exe', ]   # 对于指定的应用，强制去除末尾标点

    traditional_convert = False     # 是否将识别结果转换为繁体中文（Gemini 没有繁体中文的语言代码，靠 zhconv 转换）
    traditional_locale = 'zh-hant'  # 繁体地区：'zh-hant'（标准繁体）, 'zh-tw'（台湾繁体）, 'zh-hk'（香港繁体）

    format_num = False          # 是否将中文数字转为阿拉伯数字（smart 模式下模型已格式化数字，发现仍有「十五六个」这类残留再打开）
    format_spell = True         # 是否调整中英文之间的空格

    hot = True                 # 是否启用热词替换（统一 RAG 匹配）
    hot_thresh = 0.85           # RAG 替换热词阈值（高阈值，用于实际替换）
    hot_similar = 0.6           # RAG 相似热词阈值（低阈值，用于 LLM 上下文）
    hot_rule = True             # 是否启用自定义规则替换（基于正则表达式）

    llm_enabled = True          # 是否启用 LLM 润色功能，需要配置 LLM/ 目录下的角色文件
    llm_stop_key = 'esc'        # 中断 LLM 输出的快捷键

    enable_tray = True          # 客户端默认启用托盘图标功能

    # 日志配置
    log_level = 'INFO'           # 日志级别：'DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'（DEBUG 会记录更多细节，排错时再用）
    latency_report_threshold = 2.0  # 松手到上屏总耗时超过该秒数时，在控制台打印各阶段耗时拆解

    file_seg_duration = 1200    # 转录文件时分块长度（秒）。带词级时间戳时单次上限 30 分钟，建议 20 分钟
    file_seg_overlap = 4        # 转录文件时分块重叠（秒）
    file_concurrency = 2        # 转录文件时同时上传几块

    file_save_srt = True        # 转录文件时是否保存 srt 字幕
    file_save_txt = True        # 转录文件时是否保存 txt 文本（按标点切分后的）
    file_save_json = True       # 转录文件时是否保存 json 结果（含原始时间戳）
    file_save_merge = False      # 转录文件时是否保存 merge.txt（未切分的段落长文本）

    udp_broadcast = False               # 是否启用 UDP 广播输出结果
    udp_broadcast_targets = [           # UDP 广播目标地址列表，格式: (地址, 端口)
        ('127.255.255.255', 6017),      # 本地回环广播
        # ('192.168.1.255', 6017),      # 局域网广播（示例，按需启用）
    ]

    udp_control = False             # 是否启用 UDP 控制录音（外部程序发送 START/STOP 命令）
    udp_control_addr = '127.0.0.1'  # UDP 控制监听地址（非回环地址必须同时配置 udp_control_secret 或环境变量 CAPSWRITER_UDP_SECRET）
    udp_control_port = 6018         # UDP 控制监听端口
    udp_control_secret = ''         # UDP 控制共享密钥（HMAC-SHA256 鉴权；也可通过环境变量 CAPSWRITER_UDP_SECRET 提供）
    udp_control_replay_window = 30.0  # UDP 鉴权时间戳防重放窗口（秒）


# 快捷键配置说明
r"""
快捷键配置字段说明：
  key        - 按键名称（见下方可用按键列表）
  type       - 输入类型：'keyboard'（键盘）或 'mouse'（鼠标）
  suppress   - 是否阻塞按键（True=阻塞，False=不阻塞）
  hold_mode  - 长按模式（True=按下录音松开停止，False=单击开始再次单击停止）
  enabled    - 是否启用此快捷键

阻塞模式说明：
  - 阻塞模式  ：长按录音识别，短按（<0.3秒）则自动补发按键，不影响单击功能
  - 非阻塞模式：对于 CapsLock/NumLock/ScrollLock 这类切换键，松开时会自动补发，以恢复按键状态

可用按键名称：

  字母数字：a - z, 0 - 9（大键盘）

  符号键：, . / \ ` ' - = [ ] ; '


  功能键：f1 - f24

  控制键:
      ctrl_l,   ctrl_r,
      shift,  shift_r,
      alt_l,    alt_gr,
      cmd,    cmd_r

  特殊键：
      space, enter, tab, backspace, delete, insert, home, end
      page_up, page_down, esc, caps_lock, num_lock, scroll_lock
      print_screen, pause, menu

  方向键：up, down, left, right

  鼠标键：x1, x2

示例配置：
  {'key': 'caps_lock', 'type': 'keyboard', 'suppress': False, 'hold_mode': True, 'enabled': True}, 
  {'key': 'f12', 'type': 'keyboard', 'suppress': True, 'hold_mode': True, 'enabled': True}, 
  {'key': 'x2', 'type': 'mouse', 'suppress': True, 'hold_mode': True, 'enabled': True}, 
"""
