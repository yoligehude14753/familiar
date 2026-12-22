# web 工具包：联网搜索与抓取。tool.py 是注册与参数，backend.py 是抓取实现，steps.py 是搜索步骤，search_providers/ 是各搜索源。（X36 搬家，行为不变）
# register 里再 import tool.py：tool.py 会用到浏览器包，包 __init__ 里直接 import 会和浏览器包互相等。
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .. import ToolRegistry


def register(reg: "ToolRegistry") -> None:
    from .tool import register as _register

    _register(reg)
