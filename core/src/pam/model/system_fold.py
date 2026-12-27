# 系统提示并入首条用户消息：有的中转 / 网关（实测 www.xxhhai.pro 的 deepseek-v4.1-flash-1017：role=system 被整条丢掉，prompt_tokens 与系统提示长度无关）
# 不认 role=system，人设、规则、输出格式要求全丢，模型只看到用户那句话。设置 › 模型 里给该来源打开「系统提示并入用户消息」（models.prefs.set system_fold）后，
# LLMClient 发请求前经 fold() 把所有 system 消息的文字拼到第一条 user 消息最前面（带标记，模型当规则看）；没有 user 消息就补一条。默认不开，其它来源原样发送。
# 用法：messages = system_fold.fold(messages)（返回新列表，不改入参；没有 system 消息原样返回）
from __future__ import annotations

from typing import Any

HEAD = "【系统指令，必须遵守】\n"
MID = "\n\n【用户消息】\n"


def _text(c: Any) -> str:
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "\n".join(str(p.get("text") or "") for p in c if isinstance(p, dict) and p.get("type") == "text")
    return ""


def fold(messages: list[dict]) -> list[dict]:
    """把所有 system（兼容旧网关可能塞进来的 developer）指令并进第一条 user 消息；
    行内剩余角色 / 顺序 / `<turn-context>` 等标签与用户原文逐字保留。没有指令消息时原样返回同一对象。"""
    sys_txt = "\n\n".join(t for m in messages if m.get("role") in ("system", "developer") and (t := _text(m.get("content")).strip()))
    if not any(m.get("role") in ("system", "developer") for m in messages):
        return messages
    rest = [m for m in messages if m.get("role") not in ("system", "developer")]
    if not sys_txt:
        return rest
    prefix = HEAD + sys_txt + MID
    for i, m in enumerate(rest):
        if m.get("role") != "user":
            continue
        c = m.get("content")
        if isinstance(c, list):
            parts = list(c)
            k = next((j for j, p in enumerate(parts) if isinstance(p, dict) and p.get("type") == "text"), None)
            if k is None:
                parts.insert(0, {"type": "text", "text": prefix.rstrip()})
            else:
                parts[k] = {**parts[k], "text": prefix + str(parts[k].get("text") or "")}
            return [*rest[:i], {**m, "content": parts}, *rest[i + 1:]]
        return [*rest[:i], {**m, "content": prefix + (c or "")}, *rest[i + 1:]]
    return [{"role": "user", "content": prefix.rstrip()}, *rest]
