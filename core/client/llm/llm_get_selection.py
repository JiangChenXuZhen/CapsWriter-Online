"""
LLM 获取选中文字功能

功能：
1. 检测前台窗口，终端进程（cmd / powershell / WindowsTerminal 等）跳过自动 Ctrl+C 避免误发 SIGINT
2. 在全局剪贴板互斥锁下拍摄全格式快照（保留图片/文件/文本）
3. 模拟 Ctrl+C 复制选中的文字
4. 读取新文本并在 finally 中无损恢复原剪贴板
5. 判断内容是否变化，返回选中的文字
"""
import time
import keyboard
from config_client import ClientConfig as Config
from core.client.clipboard import (
    get_clipboard_lock,
    restore_clipboard_snapshot,
    safe_paste,
    snapshot_clipboard,
)
from core.tools.window_detector import get_active_window_info
from . import logger


# 默认已知终端进程集合（不区分大小写）
DEFAULT_TERMINAL_APPS = frozenset({
    'cmd.exe', 'powershell.exe', 'pwsh.exe', 'windowsterminal.exe', 'conhost.exe',
    'mintty.exe', 'wezterm-gui.exe', 'alacritty.exe', 'kitty.exe',
    'hyper.exe', 'conemu64.exe', 'conemu.exe', 'cmder.exe', 'tabby.exe', 'fluentterminal.app.exe',
})

# 全局变量：记录每个角色最后一次使用的选中文字
_last_selection_by_role = {}


def is_terminal_window(process_name: str) -> bool:
    """判断指定进程名是否属于常见终端进程（大小写不敏感）"""
    if not process_name:
        return False
    configured = getattr(Config, 'terminal_apps', None)
    terminals = {str(p).strip().lower() for p in configured} if configured else DEFAULT_TERMINAL_APPS
    return str(process_name).strip().lower() in terminals


def get_selected_text(role_config, state) -> str:
    """
    获取用户当前选中的文字（通过模拟 Ctrl+C）

    Args:
        role_config: 角色配置 RoleConfig 对象

    Returns:
        选中的文字，如果不应该使用则返回空字符串
    """
    global _last_selection_by_role

    # 检查是否启用获取选中文字
    if not role_config.enable_read_selection:
        return ""

    # 终端保护：焦点位于终端进程时跳过自动 Ctrl+C，避免发送 SIGINT 杀掉前台命令
    if getattr(Config, 'selection_skip_terminals', True):
        try:
            proc_name = get_active_window_info().get('process_name', '')
        except Exception:
            proc_name = ''
        if is_terminal_window(proc_name):
            logger.debug(f"当前活动窗口为终端进程 ({proc_name})，已跳过自动 Ctrl+C 获取选中文本")
            return ""

    role_name = role_config.name

    try:
        with get_clipboard_lock():
            # 在互斥锁下拍摄全格式快照（保护图片/文件/文本）
            original_snapshot = snapshot_clipboard()
            original_clipboard = original_snapshot.text if original_snapshot.text is not None else ""

            # 若原剪贴板为不可恢复的非文本对象（如裸 GDI 位图），不贸然用 Ctrl+C 覆盖用户剪贴板
            if original_snapshot.has_non_text and not original_snapshot.restorable:
                logger.debug("剪贴板含不可序列化的非文本内容，跳过自动 Ctrl+C 以防破坏原剪贴板")
                return ""

            try:
                # 模拟 Ctrl+C 复制选中的文字
                keyboard.press_and_release('ctrl+c')

                # 等待复制操作完成
                time.sleep(0.1)

                # 读取新的剪贴板内容
                selected_text = safe_paste()
            finally:
                # 无论复制成功还是异常，均在 finally 中恢复原剪贴板（绝不以空串覆盖非文本）
                restore_clipboard_snapshot(original_snapshot)

        # 如果内容没有变化，说明没有选中文字，返回空字符串
        if selected_text == original_clipboard or selected_text == state.last_output_text:
            return ""

        # 检查长度限制
        max_length = getattr(role_config, 'selection_max_length', 1000)
        if len(selected_text) > max_length:
            selected_text = selected_text[:max_length]

        # 如果开启了历史记录，检查选中文字是否与上一次使用的相同
        if role_config.enable_history:
            last_selection = _last_selection_by_role.get(role_name, "")
            if selected_text == last_selection:
                # 选中文字没有变化，且上一次已经使用过，不再加入上下文
                return ""

        # 检查是否只包含空白字符（空格、制表符、换行等）
        if not selected_text.strip():
            return ""

        return selected_text

    except Exception as e:
        logger.warning(f"获取选中文字失败: {e}")
        return ""


def record_selection_usage(role_config, selection_text: str):
    """
    记录角色使用的选中文字（用于下一轮判断是否重复）

    Args:
        role_config: 角色配置 RoleConfig 对象
        selection_text: 使用的选中文字（空字符串表示没有使用）
    """
    global _last_selection_by_role
    role_name = role_config.name
    _last_selection_by_role[role_name] = selection_text

