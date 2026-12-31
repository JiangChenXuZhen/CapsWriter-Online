# coding: utf-8
"""
云端识别异常

每个异常都带一句可直接展示给用户的中文提示（user_message），
并标明是否值得重试（retryable）。
"""

from __future__ import annotations


class SttError(Exception):
    """云端识别通用异常"""
    retryable: bool = False
    user_message: str = '云端识别失败'
    short: str = '失败'              # 底部提示条上的极简提示（能一两个字就一两个字；完整说明仍写日志 / 概览页）

    def __init__(self, detail: str = '', *, user_message: str | None = None):
        super().__init__(detail or self.user_message)
        self.detail = detail
        if user_message:
            self.user_message = user_message


class SttConfigError(SttError):
    """参数冲突 / 配置错误（不重试）"""
    user_message = '识别参数配置有误'
    short = '配置错误'


class SttAuthError(SttError):
    """API Key 缺失或无效（不重试）"""
    user_message = 'API Key 缺失或无效，请在界面「设置」页更换（或检查 .env / 系统环境变量里的 Key）'
    short = 'Key 无效'


class SttNetworkError(SttError):
    """网络断开 / 连接失败（重试）"""
    retryable = True
    user_message = '网络连接失败，请检查网络'
    short = '断网'


class SttTimeoutError(SttError):
    """请求超时（重试）"""
    retryable = True
    user_message = '云端识别超时'
    short = '超时'


class SttRateLimitError(SttError):
    """429 速率限制（重试，退避更久）"""
    retryable = True
    user_message = '请求过于频繁（429），已超出速率限制或额度'
    short = '太频繁'


class SttServerError(SttError):
    """5xx 云端故障（重试）"""
    retryable = True
    user_message = '云端服务暂时故障（5xx）'
    short = '云端忙'


class SttSilentAudioError(SttError):
    """录到的是数字静音（麦克风被静音 / 隐私设置拦截），没必要发给云端"""
    user_message = ('录到的声音几乎是静音，已跳过识别。请检查麦克风是否被静音、'
                    'Windows 隐私设置里是否允许桌面应用使用麦克风')
    short = '静音'


class SttBadRequestError(SttError):
    """4xx 请求不合法（不重试）"""
    user_message = '云端拒绝了请求'
    short = '被拒'


_AUTH_HINTS = ('api key not valid', 'api_key_invalid', 'api key expired', 'permission_denied',
               'invalid api key', 'api key is invalid')


def looks_like_auth_error(text: str) -> bool:
    """云端对无效 Key 常返回 400 / WebSocket 1007 而不是 401，靠报错文字识别"""
    low = (text or '').lower()
    return any(h in low for h in _AUTH_HINTS)


def from_http_status(status: int, detail: str = '') -> SttError:
    """把 HTTP 状态码映射为对应异常"""
    if status in (401, 403) or looks_like_auth_error(detail):
        return SttAuthError(detail)
    if status == 429:
        return SttRateLimitError(detail)
    if status == 408:
        return SttTimeoutError(detail)
    if status >= 500:
        return SttServerError(detail)
    return SttBadRequestError(detail)
