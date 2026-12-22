# computer 工具包：电脑操作（tool.py）和剪贴板（clipboard.py）。（X36 搬家，行为不变）
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .. import ToolRegistry


def register(reg: "ToolRegistry") -> None:
    from .clipboard import register_clipboard
    from .tool import register_computer

    register_computer(reg)  # 电脑操作（Mac 节点）
    register_clipboard(reg)  # 剪贴板
