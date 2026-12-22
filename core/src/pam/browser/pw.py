# 在工作线程里加载 playwright.async_api，不占事件循环。
# 为什么：第一次 `from playwright.async_api import …` 要读、编译一大批模块，同步做在事件循环里会把整个 Core 卡住一阵
# （11-15 sunny 在 Windows 本机核：loop_monitor 的栈停在 selfcheck.chromium_path 里的这一句 import，事件循环最长卡 3 秒，期间 HTTP / 推送都不动）。
# 放到线程里先 import 完，之后调用方再 `from playwright.async_api import …` 就只是查 sys.modules。
# 用法：pw_api = await load_api(); async with pw_api.async_playwright() as pw: …
from __future__ import annotations

import asyncio
import importlib
from types import ModuleType

_MODULE = "playwright.async_api"


async def load_api() -> ModuleType:
    return await asyncio.to_thread(importlib.import_module, _MODULE)
