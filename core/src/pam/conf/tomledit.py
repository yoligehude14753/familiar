# 文本级改写 config.toml（保留注释与顺序）：deploy_config（部署脚本改配置）与 profile_seed（新数据目录按配置档写种子）共用。
# 依赖：标准库。
from __future__ import annotations

import json
import re
import tomllib


def is_header(line: str) -> bool:
    return line.lstrip().startswith("[")


def _assignment_comment(line: str) -> str:
    for marker in re.finditer("#", line):
        prefix = line[:marker.start()]
        try:
            tomllib.loads(prefix)
        except tomllib.TOMLDecodeError:
            continue  # A hash inside the value is not a comment.
        return line[len(prefix.rstrip()):]
    return ""


def set_table_value(text: str, table: str, key: str, value, *, if_missing: bool = False) -> str:
    """把 [table] 里的 key 设成 value（已有就替换那一行，没有就插到表头下，表不存在就追加）；if_missing=True：键已存在不动。结果必须仍是合法 TOML。"""
    if if_missing and key in _walk(tomllib.loads(text), table):
        return text
    lines = text.rstrip("\n").splitlines()
    assignment = f"{key} = {json.dumps(value, ensure_ascii=False)}"
    header = re.compile(rf"[ \t]*\[{re.escape(table)}\][ \t]*(?:#.*)?")
    head = next((index for index, line in enumerate(lines) if header.fullmatch(line)), None)
    if head is None:
        lines += ["", f"[{table}]", assignment]
    else:
        end = next((j for j in range(head + 1, len(lines)) if is_header(lines[j])), len(lines))
        hit = next((j for j in range(head + 1, end) if lines[j].split("=")[0].strip() == key), None)
        if hit is None:
            lines.insert(head + 1, assignment)
        else:
            lines[hit] = assignment + _assignment_comment(lines[hit])
    out = "\n".join(lines) + "\n"
    tomllib.loads(out)
    return out


def _walk(doc: dict, dotted: str) -> dict:
    cur = doc
    for part in dotted.split("."):
        cur = cur.get(part, {}) if isinstance(cur, dict) else {}
    return cur if isinstance(cur, dict) else {}
