# 选项的形状把关（docs/design/options.md §3.1–3.2）：模型自己放的卡（tools.reply.create_options）和选项补全出的卡（option_agent.clean）共用这一份。
# 只数个数、量长度、去重：不改字、不补字，不认「不用 / 跳过」这类词，也不产生任何选项文字——哪句是肯定、哪句是收起，全是模型的事，
# 点了哪个就是他说了哪句（UNIFY-SPEC §1）。
# strict=True（模型自己调工具）：违规就返回 error 让它改了重试；strict=False（补全）：违规的项丢掉，整张不合格就不出卡。
from __future__ import annotations

from typing import Any, Iterable


def shape(items: Iterable[Any], *, cap: int, hi: int, lo: int, strict: bool, unit: str = "字") -> tuple[list[dict], str | None]:
    """items：字符串，或 {text}（别的字段一律不要）。返回 (选项列表 [{text}], 错误说明)；选项列表为空且没有错误 = 不出卡。"""
    clean: list[str] = []
    for o in items or []:
        text = (o if isinstance(o, str) else (o or {}).get("text") or "").strip()
        if text and text not in clean:
            clean.append(text)
    if strict and not max(1, lo) <= len(clean) <= hi:
        return [], f"需要 {max(1, lo)}–{hi} 个选项" if lo < hi else f"需要 {hi} 个选项"
    out: list[dict] = []
    for text in clean:
        if cap > 0 and len(text) > cap:
            if strict:
                return [], f"选项太长（每个最多 {cap} 个{unit}），改短后重试：{text}"
            continue  # 超长的丢掉，不截字
        out.append({"text": text})
    out = out[:hi]
    if len(out) < max(1, lo):
        return [], ("需要 {}–{} 个选项".format(max(1, lo), hi) if strict else None)
    return out, None
