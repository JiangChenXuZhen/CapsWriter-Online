
# coding: utf-8
"""
LLM 消息构建模块

负责组装 LLM 请求的完整上下文，包括：
1. System Prompt（系统提示词）
2. 对话历史
3. 热词列表（RAG 检索）
4. 用户输入
5. 图片数据（可选）
"""

from __future__ import annotations

import json
from typing import List, Dict, Optional, Tuple, Any

from .llm_role_config import RoleConfig
from .llm_constants import estimate_tokens
from . import logger


class MessageBuilder:
    """LLM 消息构建器"""

    def __init__(self, app):
        """
        初始化消息构建器
        """
        self.app = app

    def build_messages(
        self,
        role_config: RoleConfig,
        user_content: str,
        context_manager: Any = None,
        image_data: Optional[str] = None,
        hotwords: Optional[List[Tuple[str, float]]] = None,
        selection_text: str = ""
    ) -> List[Dict]:
        """
        构建 LLM 请求消息

        Args:
            role_config: 角色配置
            user_content: 用户输入内容
            context_manager: 上下文管理器（历史记录）
            image_data: 图片数据（base64 编码）
            hotwords: 匹配的热词列表 [(热词, 分数), ...]
            selection_text: 用户选中的文字

        Returns:
            完整的消息列表
        """
        messages = []

        # 1. System Prompt
        if role_config.system_prompt:
            messages.append({
                "role": "system",
                "content": role_config.system_prompt
            })

        # 2. 对话历史
        if context_manager:
            if hasattr(context_manager, 'history') and isinstance(context_manager.history, list):
                messages.extend(context_manager.history)
            elif isinstance(context_manager, list):
                messages.extend(context_manager)

        # 3. 用户内容构建 (集中式构建，方便管理格式)
        context_parts = []

        # 3.1 热词列表
        if role_config.enable_hotwords and hotwords:
            try:
                # hotwords 结构为 [(source, match, score), ...]
                words = [item[1] for item in hotwords]
                        
                if words:
                    context_parts.append(f"{role_config.prompt_prefix_hotwords}[{', '.join(words)}]")
                    logger.debug(f"[消息构建] 已添加热词列表")
            except Exception as e:
                logger.error(f"[ERROR] Failed to process hotwords: {e}")
                logger.error(f"[ERROR] hotwords details: {[(type(hw), hw) for hw in hotwords[:5]]}")
                raise

        # 3.2 选中文字
        if selection_text:
             context_parts.append(f"{role_config.prompt_prefix_selection}{selection_text}")
             logger.debug(f"[消息构建] 已添加选中文字")

        # 3.4 最终组装
        context_str = "\n\n".join(context_parts)
        context_str = context_str + "\n\n" if context_str else ""

        user_content = f"{context_str}{role_config.prompt_prefix_input}{user_content}"

        # 构建最终用户消息
        final_user_msg = {"role": "user", "content": user_content}

        # 处理图片数据（注意：有图片时会将 content 改为列表格式）
        if image_data:
             final_user_msg["content"] = [
                 {"type": "text", "text": user_content},
                 {"type": "image_url", "image_url": {"url": image_data}}
             ]

        messages.append(final_user_msg)

        # 打印脱敏后的统计日志（不将用户语音/选中文本明文写入 INFO 日志）
        self._debug_print_messages(
            role_config.name,
            role_config,
            messages,
            has_selection=bool(selection_text),
            selection_len=len(selection_text),
        )

        return messages

    @staticmethod
    def _extract_text_for_stats(content: Any) -> str:
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "\n".join(
                str(item.get('text', ''))
                for item in content
                if isinstance(item, dict) and item.get('type') == 'text'
            )
        return str(content or '')

    def _debug_print_messages(
        self,
        role_name: str,
        role_config: RoleConfig,
        messages: List[Dict],
        *,
        has_selection: bool = False,
        selection_len: int = 0,
    ):
        """打印脱敏后的上下文统计信息（严禁记录选中文本明文，内容不进 INFO 日志）"""
        try:
            # 计算上下文统计信息（兼容多模态 list content）
            total_tokens = sum(
                estimate_tokens(self._extract_text_for_stats(msg.get('content', '')))
                for msg in messages
            )
            history_count = len([m for m in messages if m.get('role') in ['user', 'assistant']])
            max_context = role_config.max_context_length
            usage_percent = (total_tokens / max_context * 100) if max_context > 0 else 0
            display_role = role_name if role_name else '默认'

            # INFO 级仅记录安全元数据（角色、消息数、估算 token、是否含选中文本），绝不记录正文或剪贴板选中内容
            logger.info(
                f"[LLM 请求] 角色: {display_role}, 消息数: {len(messages)}, "
                f"估算 tokens: {total_tokens}/{max_context}, 含选中文本: {has_selection}"
                + (f" ({selection_len} 字)" if has_selection else "")
            )

            debug_msg = [
                f"\n{'='*70}",
                f"[LLM 请求] 角色: {display_role}",
                f"  上下文统计:",
                f"    历史消息数: {history_count} 条",
                f"    总 Token 数: {total_tokens} / {max_context} ({usage_percent:.1f}%)",
                f"    剩余空间: {max_context - total_tokens} tokens",
                f"    清理阈值: 80% (约 {int(max_context * 0.8)} tokens)",
                f"    选中文本: {'<已脱敏, ' + str(selection_len) + ' 字>' if has_selection else '无'}",
            ]

            if usage_percent > 80:
                debug_msg.append(f"    ⚠️  警告: 上下文超过 80%，已触发自动清理")
            elif usage_percent > 60:
                debug_msg.append(f"    ⚡ 提示: 上下文使用超过 60%")

            debug_msg.append(f"{'='*70}")
            logger.debug("\n".join(debug_msg))

        except Exception as e:
            logger.error(f"消息日志输出失败: {e}")
