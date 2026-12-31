"""
LLM 角色加载器

功能：
1. 自动加载 LLM/ 目录下的所有角色
2. 使用安全 AST 解析（严禁 __import__ / exec / eval）从 .py 角色文件中提取配置
3. 错误处理和验证
"""

from __future__ import annotations

import ast
import os
from dataclasses import fields
from pathlib import Path
from typing import Any, Dict, Optional, Set, Tuple

from . import logger
from .llm_role_config import RoleConfig

_ROLE_FIELD_NAMES = frozenset(f.name for f in fields(RoleConfig) if f.name != 'module_name')


class UnsafeRoleConfigError(ValueError):
    """角色脚本包含不被安全 AST 解析器允许的语句或表达式。"""


def _eval_safe_env_call(
    node: ast.Call,
    os_aliases: Set[str],
    environ_aliases: Set[str],
    getenv_aliases: Set[str],
    local_vars: Dict[str, Any],
) -> Any:
    """仅允许 os.environ.get(...) / os.getenv(...)（含受控 from os import 别名）。"""
    func = node.func
    allowed = False
    if isinstance(func, ast.Attribute) and func.attr == 'get':
        # os.environ.get(...)
        if (
            isinstance(func.value, ast.Attribute)
            and func.value.attr == 'environ'
            and isinstance(func.value.value, ast.Name)
            and func.value.value.id in os_aliases
        ):
            allowed = True
        # environ.get(...)
        elif isinstance(func.value, ast.Name) and func.value.id in environ_aliases:
            allowed = True
    elif isinstance(func, ast.Attribute) and func.attr == 'getenv':
        # os.getenv(...)
        if isinstance(func.value, ast.Name) and func.value.id in os_aliases:
            allowed = True
    elif isinstance(func, ast.Name) and func.id in getenv_aliases:
        allowed = True

    if not allowed:
        raise UnsafeRoleConfigError(f"第 {getattr(node, 'lineno', '?')} 行禁止执行非常量函数调用")

    if any(isinstance(a, ast.Starred) for a in node.args) or any(kw.arg is None for kw in node.keywords):
        raise UnsafeRoleConfigError(f"第 {getattr(node, 'lineno', '?')} 行禁止使用参数解包")

    args = [_eval_safe_expr(a, os_aliases, environ_aliases, getenv_aliases, local_vars) for a in node.args]
    kwargs = {
        kw.arg: _eval_safe_expr(kw.value, os_aliases, environ_aliases, getenv_aliases, local_vars)
        for kw in node.keywords
    }

    if set(kwargs) - {'key', 'default'}:
        raise UnsafeRoleConfigError(f"第 {getattr(node, 'lineno', '?')} 行环境变量读取参数不受支持")

    if len(args) > 2 or (len(args) >= 1 and 'key' in kwargs) or (len(args) == 2 and 'default' in kwargs):
        raise UnsafeRoleConfigError(f"第 {getattr(node, 'lineno', '?')} 行环境变量读取参数数量不合法")

    key = args[0] if len(args) >= 1 else kwargs.get('key')
    default = args[1] if len(args) >= 2 else kwargs.get('default', None)

    if not isinstance(key, str) or not key:
        raise UnsafeRoleConfigError(f"第 {getattr(node, 'lineno', '?')} 行环境变量名必须为非空字符串")
    if default is not None and not isinstance(default, str):
        raise UnsafeRoleConfigError(f"第 {getattr(node, 'lineno', '?')} 行环境变量默认值必须为字符串或 None")

    return os.environ.get(key, default)


def _eval_safe_expr(
    node: ast.AST,
    os_aliases: Set[str],
    environ_aliases: Set[str],
    getenv_aliases: Set[str],
    local_vars: Dict[str, Any],
) -> Any:
    """递归安全求值：仅支持字面量、容器、受限算术/字符串拼接与白名单环境变量读取。"""
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (str, int, float, bool)) or node.value is None:
            return node.value
        raise UnsafeRoleConfigError(f"第 {getattr(node, 'lineno', '?')} 行不支持的常量类型: {type(node.value).__name__}")

    if isinstance(node, ast.List):
        return [_eval_safe_expr(e, os_aliases, environ_aliases, getenv_aliases, local_vars) for e in node.elts]

    if isinstance(node, ast.Tuple):
        return tuple(_eval_safe_expr(e, os_aliases, environ_aliases, getenv_aliases, local_vars) for e in node.elts)

    if isinstance(node, ast.Set):
        return {_eval_safe_expr(e, os_aliases, environ_aliases, getenv_aliases, local_vars) for e in node.elts}

    if isinstance(node, ast.Dict):
        out = {}
        for k_node, v_node in zip(node.keys, node.values):
            if k_node is None:
                raise UnsafeRoleConfigError(f"第 {getattr(node, 'lineno', '?')} 行禁止字典解包")
            k = _eval_safe_expr(k_node, os_aliases, environ_aliases, getenv_aliases, local_vars)
            v = _eval_safe_expr(v_node, os_aliases, environ_aliases, getenv_aliases, local_vars)
            out[k] = v
        return out

    if isinstance(node, ast.UnaryOp):
        operand = _eval_safe_expr(node.operand, os_aliases, environ_aliases, getenv_aliases, local_vars)
        if isinstance(node.op, ast.UAdd) and isinstance(operand, (int, float)) and not isinstance(operand, bool):
            return +operand
        if isinstance(node.op, ast.USub) and isinstance(operand, (int, float)) and not isinstance(operand, bool):
            return -operand
        if isinstance(node.op, ast.Not) and isinstance(operand, bool):
            return not operand
        raise UnsafeRoleConfigError(f"第 {getattr(node, 'lineno', '?')} 行不支持的一元运算")

    if isinstance(node, ast.BinOp):
        left = _eval_safe_expr(node.left, os_aliases, environ_aliases, getenv_aliases, local_vars)
        right = _eval_safe_expr(node.right, os_aliases, environ_aliases, getenv_aliases, local_vars)
        if isinstance(node.op, ast.Add) and isinstance(left, str) and isinstance(right, str):
            return left + right
        if (
            isinstance(left, (int, float))
            and isinstance(right, (int, float))
            and not isinstance(left, bool)
            and not isinstance(right, bool)
        ):
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.Div):
                if right == 0:
                    raise UnsafeRoleConfigError(f"第 {getattr(node, 'lineno', '?')} 行除数不能为 0")
                return left / right
            if isinstance(node.op, ast.FloorDiv):
                if right == 0:
                    raise UnsafeRoleConfigError(f"第 {getattr(node, 'lineno', '?')} 行除数不能为 0")
                return left // right
        raise UnsafeRoleConfigError(f"第 {getattr(node, 'lineno', '?')} 行不支持的二元运算")

    if isinstance(node, ast.Name):
        if node.id in local_vars:
            return local_vars[node.id]
        raise UnsafeRoleConfigError(f"第 {getattr(node, 'lineno', '?')} 行引用了未定义变量: {node.id}")

    if isinstance(node, ast.Subscript):
        # 仅允许 os.environ['KEY'] 或 environ['KEY']
        is_os_environ = (
            isinstance(node.value, ast.Attribute)
            and node.value.attr == 'environ'
            and isinstance(node.value.value, ast.Name)
            and node.value.value.id in os_aliases
        )
        is_environ_alias = isinstance(node.value, ast.Name) and node.value.id in environ_aliases
        if is_os_environ or is_environ_alias:
            key = _eval_safe_expr(node.slice, os_aliases, environ_aliases, getenv_aliases, local_vars)
            if not isinstance(key, str) or not key:
                raise UnsafeRoleConfigError(f"第 {getattr(node, 'lineno', '?')} 行环境变量下标必须为非空字符串")
            return os.environ.get(key, '')
        raise UnsafeRoleConfigError(f"第 {getattr(node, 'lineno', '?')} 行禁止任意下标访问")

    if isinstance(node, ast.Call):
        return _eval_safe_env_call(node, os_aliases, environ_aliases, getenv_aliases, local_vars)

    raise UnsafeRoleConfigError(f"第 {getattr(node, 'lineno', '?')} 行不允许的表达式类型: {type(node).__name__}")


def parse_role_file_safely(file_path: Path) -> Dict[str, Any]:
    """使用 AST 安全解析角色配置文件，不执行任何 Python 字节码或动态 import。"""
    source = Path(file_path).read_text(encoding='utf-8-sig')
    tree = ast.parse(source, filename=str(file_path))

    os_aliases: Set[str] = set()
    environ_aliases: Set[str] = set()
    getenv_aliases: Set[str] = set()
    values: Dict[str, Any] = {}

    for stmt in tree.body:
        # 允许文档字符串与裸字符串注释、pass
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
            continue
        if isinstance(stmt, ast.Pass):
            continue

        # 仅允许声明式 `import os` / `from os import environ, getenv`（不执行真实 import）
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                if alias.name != 'os':
                    raise UnsafeRoleConfigError(f"第 {stmt.lineno} 行禁止导入模块: {alias.name}")
                os_aliases.add(alias.asname or 'os')
            continue

        if isinstance(stmt, ast.ImportFrom):
            if stmt.level != 0 or stmt.module != 'os':
                raise UnsafeRoleConfigError(f"第 {stmt.lineno} 行禁止从非 os 模块导入: {stmt.module}")
            for alias in stmt.names:
                if alias.name == 'environ':
                    environ_aliases.add(alias.asname or 'environ')
                elif alias.name == 'getenv':
                    getenv_aliases.add(alias.asname or 'getenv')
                else:
                    raise UnsafeRoleConfigError(f"第 {stmt.lineno} 行禁止从 os 导入: {alias.name}")
            continue

        if isinstance(stmt, ast.Assign):
            if len(stmt.targets) != 1 or not isinstance(stmt.targets[0], ast.Name):
                raise UnsafeRoleConfigError(f"第 {stmt.lineno} 行仅支持单变量名赋值")
            var_name = stmt.targets[0].id
            values[var_name] = _eval_safe_expr(stmt.value, os_aliases, environ_aliases, getenv_aliases, values)
            continue

        if isinstance(stmt, ast.AnnAssign):
            if not isinstance(stmt.target, ast.Name) or stmt.value is None:
                raise UnsafeRoleConfigError(f"第 {stmt.lineno} 行仅支持带初始值的简单变量赋值")
            var_name = stmt.target.id
            values[var_name] = _eval_safe_expr(stmt.value, os_aliases, environ_aliases, getenv_aliases, values)
            continue

        raise UnsafeRoleConfigError(f"第 {stmt.lineno} 行禁止的语句类型: {type(stmt).__name__}")

    return values


class RoleLoader:
    """角色加载器（基于安全 AST 解析，无动态代码执行）"""

    def __init__(self, llm_dir: Optional[Path] = None):
        self.roles_registry: Dict[str, RoleConfig] = {}
        if llm_dir is not None:
            self.llm_dir = Path(llm_dir)
        else:
            from config_client import BASE_DIR
            self.llm_dir = Path(BASE_DIR) / 'LLM'
        self.load_all_roles()

    def register_role(self, module_name: str, data: Any) -> str:
        """从安全解析出的字典（或兼容对象）注册角色

        Returns:
            角色名称
        """
        config: Dict[str, Any] = {'module_name': module_name}
        if isinstance(data, dict):
            for name in _ROLE_FIELD_NAMES:
                if name in data:
                    config[name] = data[name]
        else:
            for name in _ROLE_FIELD_NAMES:
                if hasattr(data, name):
                    config[name] = getattr(data, name)

        role_config = RoleConfig(**config)

        # 将角色配置里的非空 api_key 注册到全局日志脱敏表
        if role_config.api_key:
            try:
                from core.client.stt.env import register_secret
                register_secret(role_config.api_key)
            except Exception:
                pass

        # 空字符串和「默认」都表示默认角色
        role_name = role_config.display_name or RoleConfig.DEFAULT_ROLE_NAME
        self.roles_registry[role_name] = role_config
        return role_name

    def load_all_roles(self):
        """安全解析并加载 LLM 目录下的所有角色"""
        self.roles_registry.clear()
        errors = []

        if not self.llm_dir.is_dir():
            return errors

        for file_path in sorted(self.llm_dir.glob('*.py')):
            if file_path.name == '__init__.py':
                continue

            try:
                module_name = f"LLM.{file_path.stem}"
                parsed = parse_role_file_safely(file_path)

                if 'provider' not in parsed or 'model' not in parsed:
                    errors.append({
                        'file': file_path.name,
                        'error': '缺少必需字段',
                        'details': '缺少 provider 或 model'
                    })
                    continue

                self.register_role(module_name, parsed)

            except SyntaxError as e:
                logger.warning(f"角色文件语法错误 ({file_path.name}): 第 {e.lineno} 行: {e.msg}")
                errors.append({
                    'file': file_path.name,
                    'error': '语法错误',
                    'details': f"第 {e.lineno} 行: {e.msg}"
                })
            except UnsafeRoleConfigError as e:
                logger.warning(f"拒绝加载不安全的角色文件 ({file_path.name}): {e}")
                errors.append({
                    'file': file_path.name,
                    'error': '不安全脚本',
                    'details': str(e)
                })
            except Exception as e:
                logger.warning(f"加载角色文件失败 ({file_path.name}): {e}")
                errors.append({
                    'file': file_path.name,
                    'error': type(e).__name__,
                    'details': str(e)
                })

        return errors

    def reload_role(self, file_path: str | Path) -> Tuple[bool, Optional[str]]:
        """安全重新加载单个角色"""
        try:
            path = Path(file_path)

            if path.suffix != '.py' or path.name == '__init__.py':
                return False, "不是角色文件"

            module_name = f"LLM.{path.stem}"
            parsed = parse_role_file_safely(path)

            if 'provider' not in parsed or 'model' not in parsed:
                return False, "缺少必需字段"

            self.register_role(module_name, parsed)
            return True, None

        except SyntaxError as e:
            return False, f"语法错误 (第 {e.lineno} 行): {e.msg}"
        except UnsafeRoleConfigError as e:
            logger.warning(f"拒绝热重载不安全的角色文件 ({Path(file_path).name}): {e}")
            return False, f"不安全脚本: {e}"
        except Exception as e:
            return False, f"{type(e).__name__}: {str(e)}"

    def get_roles(self) -> Dict[str, RoleConfig]:
        """获取所有角色"""
        return self.roles_registry.copy()

    def get_default_role(self) -> RoleConfig:
        """获取默认角色"""
        return self.roles_registry.get(RoleConfig.DEFAULT_ROLE_NAME, RoleConfig(name=RoleConfig.DEFAULT_ROLE_NAME, module_name='', enabled=False))

    def get_role_by_name(self, name: str) -> RoleConfig:
        """根据名字获取角色"""
        return self.roles_registry.get(name, RoleConfig(name=RoleConfig.DEFAULT_ROLE_NAME, module_name='', enabled=False))
