# coding: utf-8
"""界面设置项枚举与显示文案常量（纯 Python，零 Tk 依赖）"""

from __future__ import annotations

PROVIDERS = {
    'aliyun': '阿里云百炼（Fun-ASR / Qwen-Audio，推荐）',
    'gemini': 'Google Gemini 3.5 Transcribe',
}

ALIYUN_MODELS = (
    'fun-asr-realtime',
    'qwen-audio-4-asr-streaming',
    'qwen-audio-3.1-asr-flash-streaming',
)

REGIONS = {
    'sg': '新加坡（国际站，dashscope-intl）',
    'cn': '北京（国内站，dashscope）',
}

LANGUAGE_NAMES = {
    'auto': '自动检测（支持中英夹杂）',
    'chinese': '中文（普通话）',
    'cantonese': '粤语',
    'english': '英语',
    'japanese': '日语',
    'korean': '韩语',
    'german': '德语',
    'french': '法语',
    'russian': '俄语',
    'spanish': '西班牙语',
    'portuguese': '葡萄牙语',
    'arabic': '阿拉伯语',
    'hindi': '印地语',
    'thai': '泰语',
    'vietnamese': '越南语',
    'indonesian': '印尼语',
}

SHORTCUT_PRESETS = (
    ('caps_lock', 'keyboard', 'CapsLock（短按仍是切换大小写，长按说话）'),
    ('x2', 'mouse', '鼠标侧键 X2（前进键）'),
    ('x1', 'mouse', '鼠标侧键 X1（后退键）'),
)

NO_EXTRA = '（不另加）'
EXTRA_KEYS = {
    NO_EXTRA: None,
    'F8': 'f8',
    'F9': 'f9',
    'F10': 'f10',
    'F11': 'f11',
    'F12': 'f12',
    '右 Ctrl': 'ctrl_r',
    '右 Alt': 'alt_gr',
    'Scroll Lock': 'scroll_lock',
    'Pause': 'pause',
}

# 修改这些项时需要重建云端识别后端并重新预热
BACKEND_KEYS = ('stt_provider', 'stt_backend', 'aliyun_model', 'aliyun_region', 'aliyun_workspace_id')

BACKENDS = {
    'live': 'Live 流式（边说边传，延迟最低，推荐）',
    'sync': '整段识别（松手后整段上传）',
}

CAPTIONS = {
    'off': '不显示',
    'status': '显示状态（● 正在听… / 识别中…）',
    'live': '显示状态，并边说边显示实时字幕（仅 Live 模式）',
}

THEMES = {
    'auto': 'WinUI 3（Fluent 2）· 跟随系统深浅色（推荐）',
    'winui3-light': 'WinUI 3（Fluent 2）· 浅色',
    'winui3-dark': 'WinUI 3（Fluent 2）· 深色',
    'm3-auto': 'Material 3 Expressive · 跟随系统深浅色',
    'm3-light': 'Material 3 Expressive · 浅色',
    'm3-dark': 'Material 3 Expressive · 深色',
    'native': 'WinUI 3 · 浅色（兼容旧设置）',
    'dark': 'WinUI 3 · 深色（兼容旧设置）',
    'modern': 'WinUI 3 · 跟随系统（兼容旧设置）',
}

MODES = {
    'smart': '智能整理（去语气词、规范数字）',
    'verbatim': '逐字转写（原样保留）',
}

ARCHIVE_FORMATS = {
    'opus': 'Opus · 高压缩语音（24 kbps，推荐）',
    'mp3': 'MP3 · 兼容旧播放器（64 kbps）',
    'wav': 'WAV · 不压缩',
}
