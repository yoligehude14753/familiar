# 动态卡片上给用户看的那一层（docs/design/feed.md「两层」）：标题、一句结论、几条一行要点、一个类目词、一句为什么给他看。
# 全文、核对提示、来源、选题是后台层：界面不平铺，Familiar 在「讨论」和后续任务里读。
# 长度上限在 policies/feed.toml [card]（英文实例叠加 [card.en]），用到时现取，改了下一期就生效。模型交来超限的先交回重写一次
# （issues 给出意见，并进审稿后的那一次修改），还超的由 settle 在句子、分句的边界上收短；类目词不合长度就不显示，不截。
# 用法：spec(lang) 拼进写作提示；issues(u, lang) / settle(u, lang) 入库前；present(row, lang) 给端上
from __future__ import annotations

import json
import re

from ..base import design
from .. import prompts
from ..chat.user_text import clean, fit, measure

# 包内默认值（和 policies/feed.toml [card]、[card.en] 一致）：中文按字，英文实例按字符
ZH = {"title_max_chars": 24, "summary_max_chars": 40, "points_max": 3, "point_max_chars": 30, "tag_min_chars": 2, "tag_max_chars": 6,
      "why_max_chars": 50, "body_min_chars": 120, "body_max_chars": 300, "fallback_summary_max_chars": 60, "fallback_summary_max_sentences": 2}
EN = {"title_max_chars": 70, "summary_max_chars": 120, "points_max": 3, "point_max_chars": 80, "tag_min_chars": 3, "tag_max_chars": 16,
      "why_max_chars": 140, "body_min_chars": 500, "body_max_chars": 1500, "fallback_summary_max_chars": 160, "fallback_summary_max_sentences": 2}

# 交回模型的修改意见（进 steps/feed_repair 的「意见」），不给用户看
_NOTES = {"zh": {"over": "{name} 现在 {now} 字，上限 {max}，重写得更短", "no_summary": "缺 summary：补一句结论，不超过 {max} 字", "kicker": "kicker 要 {min}–{max} 字的类目词"},
          "en": {"over": "{name} is {now} characters, the limit is {max}; rewrite it shorter", "no_summary": "summary is missing: add one sentence, at most {max} characters",
                 "kicker": "kicker should be a category label of {min}–{max} characters"}}
_IMG = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_CITE = re.compile(r"[（(]\s*见\s*c\d+\s*材料\s*[）)]|(?:引用|来源|见|据)?\s*[\[【]\s*c\d+(?:\s*[,，、]\s*c\d+)*\s*[\]】]\s*(?:显示|指出|称|提到)?\s*")


def limits(lang: str = "zh") -> dict[str, int]:
    pol = design.policy("feed")
    out = {k: int(pol.get(f"card.{k}", v)) for k, v in ZH.items()}
    if lang == "en":
        out = {k: int(pol.get(f"card.en.{k}", EN[k])) for k in out}
    return out


def tpl(name: str, lang: str = "zh") -> str:
    """写卡片文字的几份提示词各有中文、英文两版（<name>.md / <name>_en.md，意思一致，tests/test_feed_card.py 比对变量）：
    长度单位和举的例词随语言不同，所以这几份不走「提示词不翻译、只加输出语言要求」的通用做法。"""
    return f"{name}_en" if lang == "en" else name


def spec(lang: str = "zh") -> str:
    """写作提示里「给用户看的」那一段（steps/card_layer）；数字都来自 limits。"""
    lim = limits(lang)
    return prompts.render(tpl("steps/card_layer", lang), **{k.removesuffix("_chars"): v for k, v in lim.items()}).strip()


def write_prompt(name: str, lang: str, **kw: object) -> str:
    """期刊和搜集卡都只写有依据的内容。填入用户指令和材料前移除旧模板的核验要求。"""
    template = re.sub(r"(?m)^- verify_hint\b.*$", "", prompts.load(tpl(name, lang)))
    rule = ("Omit unsupported claims from the title, summary, points and body. Do not add verification disclaimers."
            if lang == "en" else "标题、摘要、要点和正文都删去无法证实的说法，不附核验说明。")
    return prompts.fill(template, kw) + "\n" + rule


def strip_cites(s: str) -> str:
    """去掉模型漏写进来的候选编号（「引用 [c12] 显示…」）：那是写作时的内部编号，用户看不懂。"""
    return _CITE.sub("", s or "").strip()


def _text(v) -> str:
    return clean(strip_cites(_IMG.sub("", str(v or ""))))  # 图片整个去掉（替代文字不是正文），其余 Markdown 记号由 clean 去


def _title(u: dict) -> str:
    return _text(u.get("title")).rstrip("。.")  # 标题不带句号


def _points(u: dict) -> list[str]:
    return [p for p in (_text(x) for x in (u.get("points") if isinstance(u.get("points"), list) else [])) if p]


def issues(u: dict, lang: str = "zh") -> list[str]:
    """这一帖给用户看的那层哪里不合上限：每条一句意见，交回模型重写。没有问题返回 []。"""
    lim, say = limits(lang), _NOTES["en" if lang == "en" else "zh"]
    out = []

    def over(name: str, text: str, n: int) -> None:
        if measure(text, lang) > n:
            out.append(say["over"].format(name=name, now=measure(text, lang), max=n))

    over("title", _title(u), lim["title_max_chars"])
    summary = _text(u.get("summary"))
    if summary:
        over("summary", summary, lim["summary_max_chars"])
    else:
        out.append(say["no_summary"].format(max=lim["summary_max_chars"]))
    for i, p in enumerate(_points(u)[: lim["points_max"]], 1):
        over(f"points[{i}]", p, lim["point_max_chars"])
    if not tag_ok(u.get("kicker"), lang):
        out.append(say["kicker"].format(min=lim["tag_min_chars"], max=lim["tag_max_chars"]))
    over("why_did_i_see_this", _text(u.get("why_did_i_see_this")), lim["why_max_chars"])
    return out


def tag_ok(kicker, lang: str = "zh") -> bool:
    lim = limits(lang)
    return lim["tag_min_chars"] <= measure(str(kicker or "").strip(), lang) <= lim["tag_max_chars"]


def _finish_summary(text: str, lang: str, limit: int) -> str:
    # fit 会在分号后收短。新卡入库和旧卡展示都要在这里收句。
    text = text.rstrip()
    if not text.endswith(("；", ";", "、")):
        return text
    body = text.rstrip("；;、 \t\n")
    if not body or body.endswith(("。", ".", "！", "!", "？", "?", "…")) or measure(body, lang) >= limit:
        return body
    return body + ("." if lang == "en" else "。")


def settle(u: dict, lang: str = "zh") -> dict:
    """入库的值：去掉编号和记号，超限的按句子、分句边界收短。summary 为空表示模型没交这一层（端上按旧帖兜底）。"""
    lim = limits(lang)
    summary_max = lim["summary_max_chars"]
    return {"title": fit(_title(u), lim["title_max_chars"], lang) or str(u.get("title") or "").strip(),
            "summary": _finish_summary(fit(_text(u.get("summary")), summary_max, lang), lang, summary_max),
            "points": [x for x in (fit(p, lim["point_max_chars"], lang) for p in _points(u)[: lim["points_max"]]) if x],
            "why_did_i_see_this": fit(_text(u.get("why_did_i_see_this")), lim["why_max_chars"], lang)}


def present(row: dict, lang: str = "zh") -> dict:
    """给端上的展示字段（feed.list、feedstream.next 的每个 unit）：summary、points、tags、layer。
    layer="card"：这帖有给用户看的那层，卡片和详情只画标题、结论、要点、来源和一句为什么；
    layer="body"：旧帖或模型没交这一层，summary 现取全文开头的一两句（只在读的时候算，不回填），详情照旧显示全文。
    tags：类目词（kicker）合长度才给，最多一个；不合的不截，直接不给。"""
    kicker = str(row.get("kicker") or "").strip()
    tags = [kicker] if tag_ok(kicker, lang) else []
    lim = limits(lang)
    if row.get("summary"):
        try:
            points = json.loads(row.get("points") or "[]")
        except ValueError:
            points = []
        return {"summary": _finish_summary(row["summary"], lang, lim["summary_max_chars"]),
                "points": [str(p) for p in points if p] if isinstance(points, list) else [], "tags": tags, "layer": "card"}
    summary = fit(_text(row.get("body_md")), lim["fallback_summary_max_chars"], lang, lim["fallback_summary_max_sentences"])
    return {"summary": _finish_summary(summary, lang, lim["fallback_summary_max_chars"]),
            "points": [], "tags": tags, "layer": "body"}


def source_names(sources: list[dict] | None, clip: int = 16) -> list[str]:
    """来源一行摘要用的名字：有网址的取站点名（去掉 www.），没有网址的取标题（超过 clip 字截断加省略号），同名去重、保持原顺序。"""
    from urllib.parse import urlparse

    out: list[str] = []
    for s in sources or []:
        url, title = str(s.get("url") or ""), str(s.get("title") or "")
        name = (urlparse(url).hostname or url).removeprefix("www.") if url else (title if len(title) <= clip else title[: clip - 1] + "…")
        if name and name not in out:
            out.append(name)
    return out
