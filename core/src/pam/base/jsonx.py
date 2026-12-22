# 库里存的 JSON 字段读坏时给默认值的公共小函数（X29 建，X32 把各处重复的 _j 换成它）。只 import 标准库。
# 和 pam.llm_json 不是一回事：llm_json 管「从模型回复里抽 JSON」，这里管「读自己存的 JSON 字段」，两者不合并。
from __future__ import annotations

import json
import re

# sql_meta 只接列名和 $.a.b 这种路径（不是用户输入，但仍然不外拼）：列可以是 m.meta 这种带别名、或 json_extract 的嵌套列
_COL = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$")
_PATH = re.compile(r"^\$(\.[A-Za-z_][A-Za-z0-9_]*)*$")


def loads_obj(s, default):
    """传入字符串就 json.loads；解析失败、或结果类型与 default 不同，返回 default。传入的已是对象（非字符串）直接当解析结果再按类型判断。"""
    try:
        v = json.loads(s) if isinstance(s, str) and s else s
    except ValueError:
        return default
    return v if isinstance(v, type(default)) else default


def sql_meta(col: str, path: str) -> str:
    """SQL 里读自己存的那几个 JSON 列（messages.meta / tool_calls 这种）时用它代替裸的 json_extract：
    库里那一行不是合法 JSON（被截断、空串、装的是纯文本）时按「这一行没有这个键」给 NULL，SQLite 不抛 sqlite3.OperationalError: malformed JSON。
    json_valid 为真时结果与 json_extract(col, path) 一样；col 是 NULL 时两种写法都给 NULL。
    2026-12-10 ds 线 V2-C03 / V2-C04 / V2-E07：world 种子把 messages.meta 砍在 80 / 150 字，裸 json_extract 撞上就抛，
    一路冒成 turn error 记成环境错误。"""
    if not _COL.match(col) or not _PATH.match(path):
        raise ValueError(f"sql_meta 只接「列名 + $.a.b 路径」：{col!r} {path!r}")
    return f"CASE WHEN json_valid({col}) THEN json_extract({col}, '{path}') END"


def sql_meta_num(col: str, path: str, default: str = "0") -> str:
    """同 sql_meta，读不出来的行按 default 算（COALESCE 的写法在调用处太长，单独给一个）。"""
    return f"COALESCE({sql_meta(col, path)}, {default})"
