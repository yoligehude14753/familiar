# 文字规整的小函数（X32：各处一模一样的写法合成一份）。底座层：只 import 标准库。
from __future__ import annotations

import re
from typing import Any


def dquote(s: str) -> str:
    """加双引号并转义反斜杠和双引号（TOML 字符串、IMAP 搜索条件都是这个写法）。"""
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def key(s: Any) -> str:
    """去掉空白、符号、下划线并转小写：比较名字、规格用的键。"""
    return re.sub(r"[\s\W_]+", "", str(s or "")).lower()


def has_text(value: Any) -> bool:
    """非空白字符串判定（年报与灵感目录的必填文本校验共用）。"""
    return isinstance(value, str) and bool(value.strip())
