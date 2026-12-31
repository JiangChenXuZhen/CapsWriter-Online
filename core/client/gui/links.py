# coding: utf-8
"""官方控制台 / 「创建 API Key」的链接

界面里所有「去配置」都从这里取地址，避免各页面各写一份、改地址时漏改。
（阿里云的国际站和国内站账号不通用，Key 也不通用，所以按地域分开。）
"""

AI_STUDIO_KEY_URL = 'https://aistudio.google.com/apikey'
AI_STUDIO_USAGE_URL = 'https://aistudio.google.com/usage'
ALIYUN_KEY_URLS = {
    'sg': 'https://modelstudio.console.alibabacloud.com/',
    'cn': 'https://bailian.console.aliyun.com/?tab=model#/api-key',
}
ALIYUN_CONSOLE_URLS = {
    'sg': 'https://modelstudio.console.alibabacloud.com/',
    'cn': 'https://bailian.console.aliyun.com/',
}


def key_page_url(provider: str, region: str = 'sg') -> str:
    """创建 / 查看 API Key 的页面"""
    if str(provider).lower() == 'gemini':
        return AI_STUDIO_KEY_URL
    return ALIYUN_KEY_URLS.get(str(region).lower(), ALIYUN_KEY_URLS['sg'])


def console_url(provider: str, region: str = 'sg') -> str:
    """官方控制台（看用量、账单、限额）"""
    if str(provider).lower() == 'gemini':
        return AI_STUDIO_USAGE_URL
    return ALIYUN_CONSOLE_URLS.get(str(region).lower(), ALIYUN_CONSOLE_URLS['sg'])
