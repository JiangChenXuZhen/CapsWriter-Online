# coding: utf-8
"""
界面里能改的设置

界面「设置」页的修改保存在程序目录的 user_settings.json，启动时覆盖 config_client.py 里的同名项。
只保存与 config_client.py 默认值不同的项，所以没动过的项仍然以 config_client.py 为准；
删除 user_settings.json 即可恢复默认。

API Key 不在这里：它写在 .env（见 set_api_key），绝不进 user_settings.json。
"""

from __future__ import annotations

import copy
import json
import os
import re
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, Optional

from config_client import ClientConfig as Config

from . import logger

SETTINGS_FILE = 'user_settings.json'
_FILE_LOCK = threading.RLock()

# 键 → (类型, 校验)。校验不过的值直接忽略，不会让程序起不来
_CHOICES = {
    'stt_provider': ('aliyun', 'gemini'),
    'aliyun_region': ('sg', 'cn'),
    'stt_backend': ('live', 'sync'),
    'transcribe_mode': ('smart', 'verbatim'),
    'caption_mode': ('off', 'status', 'live'),
    'gui_theme': ('auto', 'winui3-light', 'winui3-dark', 'm3-auto', 'm3-light', 'm3-dark', 'native', 'dark', 'modern'),
    'audio_archive_format': ('opus', 'mp3', 'wav'),
    'log_level': ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'),      # 不放进界面，需要时改 user_settings.json
}
_BOOLS = ('hot', 'paste', 'save_audio', 'llm_enabled', 'format_num', 'traditional_convert',
          'gui_start_minimized', 'gui_close_to_tray', 'mic_on_demand', 'selection_skip_terminals')
_INTS = {'quota_rpm': (1, 100000), 'quota_tpm': (1, 100000000)}
_FLOATS = {
    'monthly_budget_usd': (0.0, 1000000.0),
    'aliyun_free_seconds': (0.0, 1e9),
    'clipboard_restore_delay': (0.05, 5.0),
    'mic_idle_close_seconds': (0.0, 60.0),
}
_STRINGS = ('language', 'aliyun_model')
_OPT_STRINGS = ('aliyun_workspace_id',)         # 可以是空串（表示不用）
_LISTS = ('shortcuts',)

KEYS = tuple(_CHOICES) + _BOOLS + tuple(_INTS) + tuple(_FLOATS) + _STRINGS + _OPT_STRINGS + _LISTS

# config_client.py 里的原始值，在任何覆盖发生前记下（列表深拷贝，免得被后面的修改带着变）
DEFAULTS: Dict[str, Any] = {k: copy.deepcopy(getattr(Config, k)) for k in KEYS if hasattr(Config, k)}


def _coerce_shortcuts(value: Any) -> Optional[list]:
    """快捷键列表：每项补全缺省字段；至少要有一个启用的，否则整个丢弃（不能让用户把自己锁在外面）"""
    if not isinstance(value, list) or not value:
        return None
    out = []
    for item in value:
        if not isinstance(item, dict):
            return None
        key = str(item.get('key', '')).strip()
        kind = item.get('type', 'keyboard')
        if not key or kind not in ('keyboard', 'mouse'):
            return None
        entry = {'key': key, 'type': kind, 'suppress': bool(item.get('suppress', False)),
                 'hold_mode': bool(item.get('hold_mode', True)), 'enabled': bool(item.get('enabled', True))}
        if item.get('threshold') is not None:
            try:
                entry['threshold'] = float(item['threshold'])
            except (TypeError, ValueError):
                return None
        out.append(entry)
    return out if any(e['enabled'] for e in out) else None


def _coerce(key: str, value: Any) -> Optional[Any]:
    """校验并转换；非法返回 None"""
    try:
        if key in _CHOICES:
            return value if value in _CHOICES[key] else None
        if key in _BOOLS:
            return value if isinstance(value, bool) else None
        if key in _INTS:
            lo, hi = _INTS[key]
            v = int(value)
            return v if lo <= v <= hi else None
        if key in _FLOATS:
            lo, hi = _FLOATS[key]
            v = float(value)
            return v if lo <= v <= hi else None
        if key in _STRINGS:
            v = str(value).strip()
            return v or None
        if key in _OPT_STRINGS:
            v = str(value).strip()
            return v if all(c.isalnum() or c in '-_' for c in v) else None
        if key == 'shortcuts':
            return _coerce_shortcuts(value)
    except (TypeError, ValueError):
        return None
    return None


def current() -> Dict[str, Any]:
    """当前生效的值"""
    return {k: copy.deepcopy(getattr(Config, k)) for k in KEYS if hasattr(Config, k)}


def load(path: Path) -> Dict[str, Any]:
    """读取 user_settings.json；不存在或损坏都返回空字典"""
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        logger.warning(f"读取 {Path(path).name} 失败，忽略: {e}")
        return {}


def _restrict_file_acl_windows(path: Path) -> None:
    """Windows 下尽量将敏感文件（如 .env）的 DACL 收紧为仅当前用户完全控制（失败不阻断保存）。"""
    if sys.platform != 'win32':
        return
    try:
        import ntsecuritycon as con
        import win32api
        import win32security

        user_name = win32api.GetUserNameEx(win32api.NameSamCompatible)
        user_sid, _, _ = win32security.LookupAccountName(None, user_name)
        dacl = win32security.ACL()
        dacl.AddAccessAllowedAce(win32security.ACL_REVISION, con.FILE_ALL_ACCESS, user_sid)
        win32security.SetNamedSecurityInfo(
            str(path),
            win32security.SE_FILE_OBJECT,
            win32security.DACL_SECURITY_INFORMATION | win32security.PROTECTED_DACL_SECURITY_INFORMATION,
            None,
            None,
            dacl,
            None,
        )
    except Exception as e:      # noqa: BLE001 — 某些受限沙盒/文件系统不支持 ACL 调整，降级跳过
        logger.debug(f"收紧 {path.name} 文件权限失败，已降级继续: {e}")


def _atomic_write_text(path: Path, content: str, *, restrict_acl: bool = False) -> None:
    """同目录唯一临时文件 + flush + fsync + os.replace() 原子写入，失败清理临时文件。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f'.{target.name}.', suffix='.tmp', dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        if restrict_acl:
            _restrict_file_acl_windows(tmp_path)
        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _validate_values(values: Dict[str, Any]) -> Dict[str, Any]:
    """仅校验并转换，不修改内存 Config。"""
    validated: Dict[str, Any] = {}
    for key, raw in values.items():
        if key not in KEYS:
            continue
        value = _coerce(key, raw)
        if value is None:
            logger.warning(f"设置项 {key}={raw!r} 不合法，已忽略")
            continue
        validated[key] = value
    return validated


def apply(values: Dict[str, Any]) -> Dict[str, Any]:
    """把值写进 Config；返回实际生效的项（非法 / 未知的键被忽略）"""
    applied = _validate_values(values)
    for key, value in applied.items():
        setattr(Config, key, value)
    return applied


def save(path: Path, values: Dict[str, Any]) -> Dict[str, Any]:
    """先校验并原子落盘，落盘成功后再提交内存 Config，避免写盘失败导致内存与磁盘状态脱节。"""
    with _FILE_LOCK:
        applied = _validate_values(values)
        candidate = current()
        candidate.update(applied)
        diff = {k: v for k, v in candidate.items() if k in DEFAULTS and v != DEFAULTS[k]}
        try:
            _atomic_write_text(Path(path), json.dumps(diff, ensure_ascii=False, indent=2))
        except OSError as e:
            logger.error(f"保存设置失败: {e}")
            raise
        for key, value in applied.items():
            setattr(Config, key, value)
        return applied


# ----------------------------------------------------------------------
# API Key（写 .env，立即生效）
# ----------------------------------------------------------------------

def set_api_key(env_path: Path, key: str, prov: Optional[str] = None) -> None:
    """
    把 Key 原子写入 .env 里当前服务商的变量（阿里云 ALIYUN-APIKEY / Gemini GEMINI_API_KEY），
    去重所有重复键行、保留文件里的其他行，并立即写入当前进程环境变量。

    Key 只出现在 .env 和进程环境里，不进日志。
    """
    key = key.strip()
    if not key or any(c.isspace() for c in key) or any(c in key for c in '"\'#'):
        raise ValueError('API Key 格式不对：不能为空，也不能含空白或引号')
    from .stt.env import key_env_name, register_secret
    name = key_env_name(prov)
    key_pattern = re.compile(rf'^\s*(?:export\s+)?{re.escape(name)}\s*=')
    new_line = f'{name}={key}'

    with _FILE_LOCK:
        lines = []
        try:
            lines = Path(env_path).read_text(encoding='utf-8').splitlines()
        except FileNotFoundError:
            pass

        out_lines = []
        replaced = False
        for line in lines:
            if key_pattern.match(line):
                if not replaced:
                    out_lines.append(new_line)
                    replaced = True
                # 丢弃后续同名重复行，避免 dotenv_values() 重启时读到尾部旧值
                continue
            out_lines.append(line)
        if not replaced:
            out_lines.append(new_line)

        _atomic_write_text(Path(env_path), '\n'.join(out_lines) + '\n', restrict_acl=True)
        os.environ[name] = key
        register_secret(key)


def has_api_key(prov: Optional[str] = None) -> bool:
    """当前（或指定）服务商是否已配置 Key（系统环境变量或 .env），不读出 Key 本身"""
    from .stt.env import find_api_key
    return bool(find_api_key(prov))
