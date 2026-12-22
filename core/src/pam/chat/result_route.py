# 结果路由（docs/design/cards.md 第 2 步）：模型交一份结果并说明它是什么（shape），程序按 policies/output.toml [route] 和产出偏好选卡。
# 旧的卡片工具（widget.letter / list / link / map / image / html）先按内容认出 shape 再走同一张表，同一类结果总出同一张卡。
from __future__ import annotations

from typing import TYPE_CHECKING

from . import cards
from ..base import design

if TYPE_CHECKING:
    from ..app import App


def pol():
    return design.policy("output")


def table() -> dict[str, dict]:
    return {k: v for k, v in (pol().get("route") or {}).items() if isinstance(v, dict)}


def shapes() -> list[str]:
    return list(table())


def card_for(shape: str, pref: str) -> str:
    row = table()[shape]
    return str(row.get(pref) or row[pol().get("default", "cards")])


def file_format() -> str:
    return str(pol().get("route.file_format", "docx"))


def shape_of_letter(a: dict) -> str:
    """旧入口没说 shape：按交来的结构认。带全文（body_md）是 report，带表是 compare，只有要点是 points；不数字数。"""
    if (a.get("body_md") or "").strip():
        return "report"
    return "compare" if a.get("table") else "points"


def shape_of_list(a: dict) -> str:
    items = [x for x in a.get("items") or [] if isinstance(x, dict)]
    return "links" if items and all(x.get("url") for x in items) else "checklist"


def describe(only: list[str] | None = None) -> str:
    return "；".join(f"{k}（{v.get('label', '')}）" for k, v in table().items() if only is None or k in only)


def as_markdown(a: dict) -> str:
    """要点、表格、正文、来源拼成一份 Markdown（文件卡的正文）。"""
    parts = []
    points = [str(x).strip() for x in a.get("points") or [] if str(x).strip()]
    if points:
        parts.append("\n".join(f"- {x}" for x in points))
    t = a.get("table")
    if isinstance(t, dict) and t.get("columns") and t.get("rows"):
        cell = lambda v: str(v if v is not None else "").replace("|", "\\|").replace("\n", " ")  # noqa: E731
        cols = [cell(c) for c in t["columns"]]
        rows = [[cell(c) for c in r] + [""] * (len(cols) - len(r)) for r in t["rows"] if isinstance(r, list)]
        parts.append("\n".join(["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)] + ["| " + " | ".join(r[:len(cols)]) + " |" for r in rows]))
    if (a.get("body_md") or "").strip():
        parts.append(a["body_md"].strip())
    src = [x if isinstance(x, dict) else {"title": str(x)} for x in a.get("sources") or []]
    if src:
        parts.append("\n".join(f"- [{x.get('title') or x.get('url')}]({x['url']})" if x.get("url") else f"- {x.get('title')}" for x in src))
    return "\n\n".join(parts)


def check() -> list[str]:
    """路由表里每个目标都要是登记过的结果卡（cards.py）；给测试和热改后自检用。"""
    bad = []
    for shape, row in table().items():
        for pref in pol().get("choices", ["cards", "documents"]):
            c = cards.get(card_for(shape, pref))
            if not c or c.category != "result" or c.trigger != "route":
                bad.append(f"{shape}/{pref}")
    return bad
