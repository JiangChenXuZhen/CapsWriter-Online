# coding: utf-8
"""各页面共用的运行环境"""

from __future__ import annotations

import tkinter as tk
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .bridge import UiBridge
from .controller import ClientController
from .theme import Palette


@dataclass
class Ctx:
    root: tk.Tk
    palette: Palette
    bridge: UiBridge
    controller: ClientController
    base_dir: Path
    goto: Callable[[str], None] = field(default=lambda name: None)      # 切换标签页：'overview' / 'usage' / 'files' / 'settings' / 'logs'
    quit_app: Callable[[], None] = field(default=lambda: None)
    apply_theme: Callable[[str], None] = field(default=lambda mode: None)

    @property
    def settings_path(self) -> Path:
        from ..settings import SETTINGS_FILE
        return self.base_dir / SETTINGS_FILE

    @property
    def env_path(self) -> Path:
        return self.base_dir / '.env'
