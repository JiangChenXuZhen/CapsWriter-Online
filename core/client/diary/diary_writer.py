# coding: utf-8
"""
日记写入模块

提供 DiaryWriter 类用于将识别结果写入 Markdown 日记文件。
"""

from __future__ import annotations

import time
import json
import sqlite3
import threading
import uuid
from os import makedirs
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from core.client.state import console
from . import logger
from core.client.history import HistoryStore


# MD 文件头部模板
HEADER_MD = r'''```txt
正则表达式 Tip

匹配到音频文件链接：\[(.+)\]\((.{10,})\)[\s]*
替换为 HTML 控件：<audio controls src="$2">$1</audio>\n\n

匹配 HTML 控件：<audio controls src="(.+)">(.+)</audio>\n\n
替换为文件链接：[$2]($1) 
```


'''


class DiaryWriter:
    """
    日记写入器
    
    负责将识别结果写入 Markdown 日记文件：
    - 根据日期创建文件夹结构
    - 链接音频文件
    """
    
    def __init__(self, base_path: Optional[Path] = None):
        """
        初始化日记写入器
        
        Args:
            base_path: 基础路径，默认为当前目录
        """
        self.base_path = base_path or Path()
        self.history = HistoryStore(self.base_path)
        self._lock = threading.RLock()
    
    def write(
        self,
        text: str,
        time_start: float,
        file_audio: Optional[Path] = None,
        **metadata
    ) -> Optional[Path]:
        """
        写入日记
        
        Args:
            text: 识别文本
            time_start: 录音开始时间戳
            file_audio: 音频文件路径（可选）
            
        Returns:
            写入的日记路径；只有索引写入成功时返回 None
        """
        metadata.setdefault('task_id', uuid.uuid4().hex)
        indexed = False
        try:
            self.history.add(text, time_start, file_audio, **metadata)
            indexed = True
        except (OSError, sqlite3.Error) as e:
            logger.warning(f'历史索引暂时不可写，继续保存日记原文: {e}')
        local_time = time.localtime(time_start)
        time_year = time.strftime('%Y', local_time)
        time_month = time.strftime('%m', local_time)
        time_day = time.strftime('%d', local_time)
        time_hms = time.strftime('%H:%M:%S', local_time)
        
        folder_path = self.base_path / time_year / time_month
        
        # 按日期归档
        file_md = folder_path / f'{time_day}.md'
        
        
        # 构建日记条目
        if file_audio:
            file_audio = Path(file_audio).resolve()
            try:
                path_rel = file_audio.relative_to(file_md.parent.resolve()).as_posix()
            except ValueError:
                path_rel = file_audio.as_posix()
            path_rel = quote(path_rel, safe='/:')
        else:
            path_rel = ""
        
        # 标记保存任务 ID 和原始时间，重新导入不会把同一秒内的真实重复听写合并或重复记账。
        marker = {'task_id': metadata['task_id'], 'ts': time_start,
                  'status': metadata.get('status', 'ok'), 'backend': metadata.get('backend', ''),
                  'raw_text': metadata.get('raw_text', ''), 'output_text': metadata.get('output_text', ''),
                  'duration': metadata.get('duration', 0)}
        entry = (f'[{time_hms}]({path_rel}) ' if path_rel else f'{time_hms} ') + text + '\n\n'
        try:
            with self._lock:
                makedirs(folder_path, exist_ok=True)
                if not file_md.exists():
                    self._create_md(file_md)
                with open(file_md, 'a', encoding='utf-8') as f:
                    f.write('<!-- capswriter-record:' + json.dumps(marker, ensure_ascii=True) + ' -->\n' + entry)
        except OSError as e:
            if not indexed:
                raise OSError(f'历史索引与日记都未写入成功，请检查磁盘空间与权限：{e}') from e
            logger.warning(f'日记文件暂时不可写，记录已保存在历史索引: {e}')
            return None
        
        logger.debug(f"写入日记: {file_md.name}")
        return file_md
    
    def _create_md(self, file_md: Path) -> None:
        """创建新的 MD 文件"""
        try:
            with open(file_md, 'x', encoding='utf-8') as f:
                f.write(HEADER_MD)
        except FileExistsError:
            return
        logger.debug(f"创建日记文件: {file_md}")
