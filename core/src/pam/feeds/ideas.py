# Ideas 管线（逆向 E2，按 E0 骨架）：allocate(code) → gate（无新信号结束）→ 四条研究 lane(code) → plan（一信号一 brief，
# lane ∈ exploit/explore/stretch，可退役旧卡；briefs 的先后就是卡片的先后）→ 每 brief 一个 writer（执行契约）→ 独立 judge → 审稿要求改的（fix）修一次
# → 去重（judge 判重 + 标题一模一样的）→ persist。他对过去点子的反应（赞、踩、去做、划掉）原样列给选题那一步，不再算出场率。
# 用法：await app.ideas.generate(trigger="manual", force=True)；app.ideas.feedback(id, "like")；await app.ideas.do(id)
# 模型工具 idea（list/get/search/present/finish/share/list_starters）在 tools/idea 注册；finish 的结果记在 kv ideas.outcome:<id>。
from __future__ import annotations

import asyncio
import json
import logging
import functools
import re
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from ..base import design, locale as i18n
from .. import prompts
from ..chat import user_input
from ..store.db import dumps, new_id, now
from ..store.events import IDEAS_UPDATED
from ..jobs.pipeline import I15, S, StepError, Workflow, obj, fail_running
from ..guard.safety import weekday

log = logging.getLogger("pam.ideas")

if TYPE_CHECKING:
    from ..app import App
    from ..store.db import DB
    from ..store.events import EventBus

DOMAINS = ["career", "connect_devices", "creation_media", "entertainment", "family", "finance", "health_fitness",
           "learning_hobbies", "personal_productivity", "relationships", "shopping"]
LANES = ["exploit", "explore", "stretch"]
SOURCES = ["chat", "goal", "feed", "web"]
ITEM_KINDS = ["answer", "document", "reminder", "goal", "message", "browser", "device"]
ORDER_VERSION = "plan-order"  # generator 列：这张卡的先后来自选题那一步给的顺序，不是加权分（旧卡是 pam-v2）
# 可调参数都在 prompts/policies/ideas.toml，经 pol() 现取；下面只是文件缺键时的默认值
NO_EXPIRY = 4102444800.0  # 2100-01-01 UTC。expires_at 这一列 NOT NULL（改列要重建带 FTS 触发器的表，老 Core 回退也读不了 NULL）：没有时效的卡存这个明确的哨兵——
# 仍是能被 datetime / JS Date 格式化的真实时刻（以前存 9e12 秒 = 公元 287168 年，`pam ideas list` 一格式化就崩）。读取方一律用 has_expiry() 判断，不自己比数值；
# 端上的接口不下发 expires_at（只给 status），不用改。旧库里的 9e12 在打开库时迁移成这个值（store/db.py _migrate），迁移前读到的也按「无时效」认（>=）。
REACTIONS_MAX = 20  # 给选题看的「他对过去点子的反应」最多几条：只为控制篇幅


def pol(key: str, default):
    return design.policy("ideas").get(key, default)


def capabilities() -> str:
    """能力清单（单元 ideas.capabilities）：用户听得懂的说法，渲染进 plan 和 write。"""
    return design.prompt("ideas.capabilities").strip()


def r5(v) -> float:
    """1–5 自评 -> 0–1。"""
    try:
        return max(0.0, min(1.0, (float(v) - 1) / 4))
    except (TypeError, ValueError):
        return 0.0


def dedup_key(raw: str, title: str) -> str:
    s = (raw or title or "").strip().lower()
    s = re.sub(r"[^\w一-鿿]+", "-", s).strip("-")
    return s[:80] or new_id("idea")


@functools.lru_cache(maxsize=16384)
def trigrams(s: str) -> frozenset[str]:
    """字面三字组。两两比较的地方（画像、遗忘、去重）一条要和上千条比，记住算过的，别每对重算。"""
    s = re.sub(r"[\s\W_]+", "", (s or "").lower())
    return frozenset({s[i : i + 3] for i in range(max(0, len(s) - 2))} or ({s} if s else set()))


def similarity(a: str, b: str) -> float:
    x, y = trigrams(a), trigrams(b)
    return len(x & y) / len(x | y) if x and y else 0.0


REQ_STATUS = ["available", "check_at_activation", "needs_user"]
# 执行结尾交的 outcome（规格 §2、E16；Muse ideas_builder 同四值）→ (build_status, status)。needs_user 留在 in_progress，端上显示“等你确认 / 去确认”
OUTCOME_KV = "ideas.outcome:"  # ideas.outcome:<idea_id> = 这一轮执行交回的结果（idea.finish）
OUTCOMES = {"completed": ("complete", "done"), "partial": ("failed", "active"), "needs_user": ("in_progress", "active"), "failed": ("failed", "active")}
# 执行契约 v2（逆向 H4）：outcome、requirements[≤6]{what,status}、constraints[≤6]、success_criteria[1–4]、可选 standing；
# 旧字段 promised_outcome / prerequisites 仍接受（normalize_contract 统一）
ITEM = obj({"kind": {"type": "string", "enum": ITEM_KINDS}, "title": S, "summary": S}, ["title"])
CONNECTION = obj({"source": S, "why": S, "status": {"type": "string", "enum": ["available", "not_connected"]}}, ["source"])
# 卡片字段契约见 specs/agent-ideas-prompts.md §5；详情页四段（category_label、build_summary、items、prerequisite_notes）必填（F21），
# icon/data_connections/install_notes 不必填（icon 按 domain 兜底）。install_notes 存进旧的 action 列；旧写法只交 action 也接受。
CARD_SCHEMA = obj({
    "icon": S, "title": S, "summary": S, "category_label": S, "rationale": S, "build_summary": S,
    "items": {"type": "array", "maxItems": 3, "items": ITEM}, "data_connections": {"type": "array", "maxItems": 6, "items": CONNECTION},
    "install_notes": S, "action": S, "date_label": S, "catalog_id": S,
    "expires_at": S, "prerequisite_notes": S,
    "contract": obj({"version": {"type": "integer"}, "outcome": S, "promised_outcome": S,
                     "requirements": {"type": "array", "maxItems": 6, "items": {"type": ["object", "string"]}},
                     "prerequisites": {"type": "array", "items": S}, "constraints": {"type": "array", "maxItems": 6, "items": S},
                     "success_criteria": {"type": "array", "minItems": 1, "maxItems": 4, "items": S},
                     "standing": {"type": "object"}}, ["success_criteria"]),
    "self_ratings": obj({"feasibility": I15, "personalization": I15, "novelty": I15, "value": I15}),
}, ["title", "summary", "category_label", "rationale", "build_summary", "items", "prerequisite_notes", "contract"])
MULTI_SIGNAL = "编织了多个信号：只留 brief 里的那一个信号，删掉别的事"
BANNED_CONTRACT = re.compile(r"\b(TBD|TODO|placeholder)\b|待定|以后再填", re.I)

# ---------- 可见文案的硬检查（S09、§5；长度和禁词不靠模型自觉） ----------
EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿⬀-⯿️‍\U000E0020-\U000E007F]")
SINGLE_EMOJI = re.compile("^(?:[\U0001F1E6-\U0001F1FF]{2}|[\U0001F000-\U0001FAFF☀-➿⬀-⯿]"
                          "[️\U0001F3FB-\U0001F3FF]*(?:‍[\U0001F000-\U0001FAFF☀-➿][️]?)*)$")
# 句末：。！？!? 和后面跟空白或结尾的英文句点。分号不算句末（"…half; signup closes Nov 7." 是一句）；
# 缩写的句点不算（Nov. 3、Dr. Lee、a.m.、e.g.），后面紧跟小写字母或数字的句点也不算。
SENTENCE_END = re.compile(r"[。！？!?]|\.(?=\s|$)")
_ABBR = re.compile(r"(?:\b(?:jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec|mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun|mr|mrs|ms|dr|st|jr|sr|"
                   r"prof|mt|ave|rd|no|vs|etc|approx|dept|est|inc|ltd|co)|\b(?:[a-z]\.){1,3}[a-z]|\b[A-Z])\.(?=\s|$)", re.I)


def nchars(s: str) -> int:
    """字数：汉字、字母、数字、标点各算 1，空白不算。"""
    return len(re.sub(r"\s+", "", s or ""))


def sentences(s: str) -> int:
    s = (s or "").strip()
    if not s:
        return 0
    s = _ABBR.sub(lambda m: m.group(0)[:-1] + "\u2024", s)  # 缩写的点先换掉
    s = re.sub(r"\.(?=\s+[a-z0-9])", "\u2024", s)  # 句点后接小写或数字，不是句末
    return len([x for x in SENTENCE_END.split(s) if x.strip()])


def limits_text(lang: str) -> str:
    """把 policy.copy 的上限渲染成给模型看的一段（card_style 的 {{limits}}）。"""
    c = lambda k, d: pol(f"copy.{k}_max_{lang}", d)  # noqa: E731
    zh = lang == "zh"
    rows = [("title", c("title", 20 if zh else 60)), ("summary", c("summary", 40 if zh else 120)), ("category_label", c("category", 8 if zh else 24)),
            ("date_label", c("date", 10 if zh else 16)), ("rationale", c("rationale", 80 if zh else 200)),
            ("build_summary", c("build_summary", 60 if zh else 160)), ("items[].title", c("item_title", 16 if zh else 40)),
            ("items[].summary", c("item_summary", 20 if zh else 60)), ("data_connections[].source", c("source", 8 if zh else 24)),
            ("data_connections[].why", c("why", 20 if zh else 60)),
            ("install_notes", c("install_notes", 150 if zh else 400))]
    L = _L.get(lang) or _L["zh"]
    return "\n".join(f"- {k} ≤ {v}" for k, v in rows) + "\n- " + L["limits_sent"].format(
        n=pol("copy.summary_max_sentences", 1), a=pol("copy.items_min", 1), b=pol("copy.items_max", 3), p=pol("copy.prereq_max", 3))


def visible_fields(c: dict) -> list[tuple[str, str]]:
    out = [(k, str(c.get(k) or "")) for k in ("title", "summary", "category_label", "date_label", "rationale", "build_summary", "prerequisite_notes")]
    for i, it in enumerate(c.get("items") or []):
        out += [(f"items[{i}].title", str(it.get("title") or "")), (f"items[{i}].summary", str(it.get("summary") or ""))]
    for i, d in enumerate(c.get("data_connections") or []):
        out += [(f"data_connections[{i}].source", str(d.get("source") or "")), (f"data_connections[{i}].why", str(d.get("why") or ""))]
    return out


def _banned_hit(text: str, word: str) -> bool:
    if re.fullmatch(r"[A-Za-z][A-Za-z _-]*", word):
        return re.search(rf"(?<![A-Za-z]){re.escape(word)}(?![A-Za-z])", text, re.I) is not None
    return word.lower() in text.lower()


def copy_problems(c: dict, lang: str) -> list[str]:
    """可见字段的硬问题：字数、灰字句数、条目数、禁词、emoji、相对日期。空列表 = 通过。"""
    probs: list[str] = []
    zh = lang == "zh"
    caps = {"title": ("title", 20 if zh else 60), "summary": ("summary", 40 if zh else 120), "category_label": ("category", 8 if zh else 24),
            "date_label": ("date", 10 if zh else 16), "rationale": ("rationale", 80 if zh else 200), "build_summary": ("build_summary", 60 if zh else 160)}
    for f, (k, d) in caps.items():
        mx = pol(f"copy.{k}_max_{lang}", d)
        if nchars(c.get(f) or "") > mx:
            probs.append(f"{f} 超过 {mx} 字（现在 {nchars(c.get(f) or '')}）")
    if not (c.get("title") or "").strip():
        probs.append("title 为空")
    if not (c.get("summary") or "").strip():
        probs.append("summary 为空")
    ms = pol("copy.summary_max_sentences", 1)
    if sentences(c.get("summary") or "") > ms:
        probs.append(f"summary 只能写 {ms} 句")
    if not (c.get("build_summary") or "").strip():
        probs.append("build_summary 为空（详情页“我会怎么做”）")
    items = c.get("items") or []
    if not (pol("copy.items_min", 1) <= len(items) <= pol("copy.items_max", 3)):  # 漏交 items 也算（F21：详情页“包含什么”不能空）
        probs.append(f"items 要 {pol('copy.items_min', 1)}–{pol('copy.items_max', 3)} 条")
    for i, it in enumerate(items):
        for f, k, d in (("title", "item_title", 16 if zh else 40), ("summary", "item_summary", 20 if zh else 60)):
            mx = pol(f"copy.{k}_max_{lang}", d)
            if nchars(it.get(f) or "") > mx:
                probs.append(f"items[{i}].{f} 超过 {mx} 字")
    for i, dc in enumerate(c.get("data_connections") or []):
        mx = pol(f"copy.why_max_{lang}", 20 if zh else 60)
        if nchars(dc.get("why") or "") > mx:
            probs.append(f"data_connections[{i}].why 超过 {mx} 字")
        mx = pol(f"copy.source_max_{lang}", 8 if zh else 24)
        if nchars(dc.get("source") or "") > mx:
            probs.append(f"data_connections[{i}].source 超过 {mx} 字")
    pre = [ln for ln in (c.get("prerequisite_notes") or "").splitlines() if ln.strip()]
    if len(pre) > pol("copy.prereq_max", 3):
        probs.append(f"prerequisite_notes 最多 {pol('copy.prereq_max', 3)} 条（现在 {len(pre)}）")
    mx = pol(f"copy.install_notes_max_{lang}", 150 if zh else 400)
    if nchars(c.get("install_notes") or "") > mx:
        probs.append(f"install_notes 超过 {mx} 字")
    words = list(pol("banned.words", [])) + list(pol(f"banned.words_{lang}", []))
    for f, v in visible_fields(c):
        if not v:
            continue
        hits = [w for w in words if _banned_hit(v, w)]
        hits += [m.group(0) for pat in pol("banned.patterns", []) for m in [re.search(pat, v)] if m]
        if hits:
            probs.append(f"{f} 有内部词或套话：{'、'.join(hits)}")
        if pol("banned.emoji", True) and EMOJI.search(v):
            probs.append(f"{f} 有 emoji（只有 icon 能放）")
    dl = c.get("date_label") or ""
    rel = [w for w in pol("banned.relative_dates", []) if dl and _banned_hit(dl, w)]
    if rel:
        probs.append(f"date_label 用了相对说法：{'、'.join(rel)}，要写绝对日期")
    absolute = pol(f"banned.absolute_date_{lang}", "")
    if dl.strip() and absolute and not re.search(absolute, dl, re.I):  # 裸写“周五”“月底”“By Friday”：没有月日就是相对说法
        probs.append("date_label 要带具体月日（“11月7日前”“周六 11月1日”，英文 “By Nov 7”），没有期限就留空")
    return probs


_EMPTY = {"", "无", "没有", "暂无", "空", "否", "不是", "none", "null", "nil", "n/a", "na", "no", "nothing", "not applicable", "-", "/"}


def _empty(v) -> bool:
    """judge 的“无”有各种写法：None、N/A、(none)、（无）、没有。先去括号、标点、大小写再比。"""
    s = re.sub(r"^[\s(（\[【「\"'“”]+|[\s)）\]】」\"'“”。.，,]+$", "", str(v or "")).strip().lower()
    return s in _EMPTY


_NO_NOTES = re.compile(r"^(无|没有|暂无|并无|无需|不需要|没有需要|无前提|无需准备|none|none needed|nothing|nothing needed|n/?a|not needed|no prerequisites?)$", re.I)


def _no_notes(v: str) -> bool:
    """D08：prerequisite_notes 写的是“无”（含“无。”“暂无”“None needed.”等写法）时不显示“开始前需要你”。"""
    t = re.sub(r"^[\s(（\[【「\"'“”]+|[\s)）\]】」\"'“”。.，,!！]+$", "", str(v or "")).strip()
    return not t or bool(_NO_NOTES.match(t))


def pick_icon(icon: str, domain: str | None) -> str:
    s = (icon or "").strip()
    if SINGLE_EMOJI.match(s):
        return s
    return (pol(f"icons.{domain}", "") if domain else "") or pol("icons.default", "💡")


_RAW_REF = re.compile(r"[a-z][a-z0-9+.-]*://|www\.|(?<![A-Za-z])(?:msg|goal|unit|idea|run|task|session|memory):[A-Za-z0-9_/-]+|(?<![A-Za-z0-9])[a-z]+(?:_[a-z0-9]+)+(?![A-Za-z0-9])", re.I)
_CJK = re.compile(r"[\u3400-\u9fff]")


def _shown(text: str, lang: str) -> bool:
    """详情页来源 / 分类这类短标签能不能上屏（D09）：不露 URL、memory://、goal:<id>、snake_case 内部名；
    英文渠道不出中文。中文渠道里的英文专名（Gmail、Mac）照常显示。旧卡和写手漏网的在这里兜底，不改库。"""
    t = (text or "").strip()
    if not t:
        return True
    if _RAW_REF.search(t):
        return False
    return not (lang == "en" and _CJK.search(t))


def _writer_brief(b: dict) -> dict:
    """写手看的 brief 不带 lane、domain（F22：内部英文枚举会被照抄进卡片；排序和 icon 兜底由代码按原 brief 做）。"""
    return {k: v for k, v in b.items() if k not in ("lane", "domain")}


def pick_source(src: str | None) -> str:
    return src if src in SOURCES else "chat"


def rel_day(ts: float, tz, lang: str = "zh") -> str:
    """'10月26日（3天前）' / 'Oct 26 (3 days ago)'：研究材料每行的日期，plan 靠它判断事情过去了没有。"""
    d = datetime.fromtimestamp(ts, tz=tz)
    n = (datetime.now(tz).date() - d.date()).days
    if lang == "en":
        r = "today" if n == 0 else (f"{n} days ago" if n > 0 else f"in {-n} days")
        return f"{d.strftime('%b')} {d.day} ({r})"
    r = "今天" if n == 0 else (f"{n}天前" if n > 0 else f"{-n}天后")
    return f"{d.month}月{d.day}日（{r}）"


_L = {
    "zh": {"mem": "记忆", "chat": "聊天", "user": "用户：", "goal": "目标", "updated": "上次更新", "progress": "进度", "title": "标题：", "sep": "；",
           "recent": "近况：", "feed": "动态", "reacted": "你点了 ", "chat_react": "聊天表情", "created": "创建于 ", "research": "研究材料：", "no_react": "没有反应", "web": "网页",
           "h_mem": "记忆：", "h_user": "关于你（USER.md）：", "h_chat": "近期对话（用户）：", "none": "（无）", "no_goals": "（无活跃目标）",
           "search_failed": "（网页搜索失败，这次没有搜索结果）", "react_on": "，对：",
           "on_track": "正常", "at_risk": "有风险", "behind": "落后",
           "limits_sent": "summary 只写 {n} 句；items {a}–{b} 条；prerequisite_notes 最多 {p} 行"},
    "en": {"mem": "Memory", "chat": "Chat", "user": "User: ", "goal": "Goal", "updated": "updated", "progress": "progress", "title": "Title: ", "sep": "; ",
           "recent": "Recent: ", "feed": "Feed", "reacted": "you reacted ", "chat_react": "Chat reaction", "created": "created ", "research": "Research:", "no_react": "no reaction", "web": "Web",
           "h_mem": "Memory:", "h_user": "About you (USER.md):", "h_chat": "Recent chat (user):", "none": "(none)", "no_goals": "(no active goals)",
           "search_failed": "(web search failed, no results this time)", "react_on": " on: ",
           "on_track": "on track", "at_risk": "at risk", "behind": "behind",
           "limits_sent": "summary: {n} sentence only; items: {a}–{b}; prerequisite_notes: at most {p} lines"},
}


def _day_label(d: datetime, lang: str) -> str:
    return f"{d.strftime('%b')} {d.day}" if lang == "en" else f"{d.month}月{d.day}日"


def normalize_contract(c: dict) -> dict:
    reqs = []
    for r in (c.get("requirements") or []) + [{"what": p, "status": "needs_user"} for p in c.get("prerequisites") or []]:
        r = {"what": r, "status": "check_at_activation"} if isinstance(r, str) else dict(r)
        r["what"] = str(r.get("what") or r.get("requirement") or "").strip()
        if r.get("status") not in REQ_STATUS:
            r["status"] = "check_at_activation"
        if r["what"]:
            reqs.append({"what": r["what"], "status": r["status"]})
    out = {"version": 2, "outcome": c.get("outcome") or c.get("promised_outcome") or "", "requirements": reqs[:6],
           "constraints": list(c.get("constraints") or [])[:6], "success_criteria": list(c.get("success_criteria") or [])[:4]}
    if isinstance(c.get("standing"), dict) and c["standing"]:
        out["standing"] = c["standing"]
    return out


def contract_problems(c: dict) -> list[str]:
    probs = []
    if not c["outcome"]:
        probs.append("contract.outcome 为空")
    if not c["success_criteria"]:
        probs.append("success_criteria 至少一条")
    if BANNED_CONTRACT.search(json.dumps(c, ensure_ascii=False)):
        probs.append("契约里不能有 TBD/TODO/占位")
    return probs


def has_expiry(expires_at: float | None) -> bool:
    """这张卡有没有真实的到期时刻（NO_EXPIRY 哨兵、旧的 9e12、空值都是没有）。"""
    return bool(expires_at) and float(expires_at) < NO_EXPIRY


def expiry_text(expires_at: float | None) -> str:
    """给人看的到期时间（CLI）：无时效写「无时效」，不去格式化哨兵。"""
    from datetime import datetime

    return datetime.fromtimestamp(float(expires_at)).strftime("%m-%d %H:%M") if has_expiry(expires_at) else "无时效"


def expires_from(c: dict) -> float | None:
    """RFC3339 expires_at（事件本身的结束）；没写、无效或已过去返回 None = 这张卡不过期。"""
    s = (c.get("expires_at") or "").strip()
    if not s:
        return None
    try:
        t = datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None
    return t if t > now() else None


class IdeaUnavailable(Exception):
    """不可执行的点子（RPC 错误码 idea_unavailable）；关联包缺项时保留 readiness。"""

    def __init__(self, message: str = "", *, readiness: dict | None = None):
        super().__init__(message)
        self.readiness = readiness


class Ideas:
    def __init__(self, app: "App", db: "DB", bus: "EventBus"):
        self.app = app
        self.db, self.bus = db, bus

    @staticmethod
    def _catalog_id(i: dict) -> str | None:
        return (i.get("catalog_id") or None) if isinstance(i, dict) else None

    def _inspiration_enabled(self) -> bool:
        modules = getattr(self.app, "modules", None)
        return bool(modules and modules.enabled("inspiration") and modules.enabled("skills"))

    def _catalog_package(self, catalog_id: str) -> dict:
        inspiration = getattr(self.app, "inspiration", None)
        catalog = getattr(inspiration, "catalog", None)
        package = catalog.get(catalog_id) if catalog else None
        if not package or not isinstance(package, dict):
            raise ValueError(f"目录点子关联的发布包不可用：{catalog_id}")
        entry = package.get("entry") or {}
        if entry.get("id") != catalog_id or entry.get("publish_state") != "published" \
                or not isinstance(entry.get("version"), str) or not entry["version"] or not entry.get("skill_ref"):
            raise ValueError(f"目录点子只能关联真实发布包：{catalog_id}")
        return package

    def _catalog_duplicate(self, catalog_id: str) -> bool:
        return bool(self.db.one(
            "SELECT 1 AS x FROM ideas WHERE catalog_id=? AND (status IN ('active','in_progress','done','dismissed') "
            "OR build_status IN ('in_progress','complete')) LIMIT 1", (catalog_id,))) or bool(self.db.one(
            "SELECT 1 AS x FROM inspiration_feedback WHERE catalog_id=? AND kind='dismiss' LIMIT 1", (catalog_id,)))

    def _prepare_catalog(self, idea: dict, materials: dict | None = None) -> None:
        """领取和直接执行共用：先检查前置，再安装同一版本，任何缺项都不建会话。"""
        catalog_id = self._catalog_id(idea)
        if not catalog_id:
            return
        inspiration = getattr(self.app, "inspiration", None)
        if not inspiration or not self._inspiration_enabled():
            raise IdeaUnavailable("灵感库模块不可用")
        try:
            entry = self._catalog_package(catalog_id)["entry"]
        except (KeyError, ValueError) as e:
            raise IdeaUnavailable("目录发布包不可用") from e
        # 点子建好后目录升了版：照新版做（已添加的灵感也随目录升级，T-145），不再因版本变了就不能领
        readiness = inspiration.readiness(catalog_id, mode="user", materials=materials)
        if not isinstance(readiness, dict) or readiness.get("ready") is not True or readiness.get("blockers"):
            raise IdeaUnavailable("目录点子的前置条件未满足", readiness=readiness if isinstance(readiness, dict) else None)
        installed = inspiration.install(catalog_id)
        # 本地改过的那份（modified）不随目录升级，照常能用
        if not isinstance(installed, dict) or installed.get("package_status") != "installed" \
                or installed.get("skill_ref") != entry.get("skill_ref") \
                or (not installed.get("modified") and installed.get("version", entry["version"]) != entry["version"]):
            raise IdeaUnavailable("目录发布包未正确安装")

    def active(self) -> list[dict]:
        return self.db.all("SELECT * FROM ideas WHERE status='active' AND expires_at>? ORDER BY composite DESC, created_at DESC", (now(),))

    def sectioned(self) -> list[dict]:
        """列表顺序（K5）：排在最前的 hero_count 张标 hero，其余按 domain 归区；分区顺序照 policy sections.order，组内保持原来的先后。
        先后存在 composite 列：选题那一步把最值得先看的放前面，程序照它给的顺序存（见 _persist），不再拼分。"""
        rows = self.active()  # 已按先后排好
        n = int(pol("sections.hero_count", 4))
        order = list(pol("sections.order", ["hero", "shopping", "productivity", "finance", "health_fitness", "relationships", "more"]))
        for k, r in enumerate(rows):
            sec = "hero" if k < n else (pol(f"sections.{r.get('domain')}", "") if r.get("domain") else "") or pol("sections.default", "more")
            r["section"] = sec if sec in order else "more"
        return sorted(rows, key=lambda r: order.index(r["section"]) if r["section"] in order else len(order))  # sorted 稳定，组内保持先后

    def list(self, all_: bool = False) -> list[dict]:
        return self.db.all("SELECT * FROM ideas ORDER BY created_at DESC") if all_ else self.active()

    def get(self, idea_id: str) -> dict:
        r = self.db.one("SELECT * FROM ideas WHERE idea_id=?", (idea_id,))
        if not r:
            raise KeyError("点子不存在")  # 不带 id（K11）；端上按 code=not_found 显示本地化文案
        return r

    # ---------- 给端上的视图（ideas-detail C01/C02/C11；不下发 action、contract、signal、分数、lane、domain） ----------
    BUILD = ("not_started", "in_progress", "complete", "failed")

    def _view_status(self, i: dict) -> str:
        return "expired" if i["status"] == "active" and i["expires_at"] <= now() else i["status"]

    def _waiting(self, i: dict) -> bool:
        if not (i.get("session_id") and i.get("build_status") == "in_progress"):
            return False
        return self.db.kv_get(OUTCOME_KV + i["idea_id"]) == "needs_user" or bool(
            self.db.one("SELECT 1 AS x FROM approvals WHERE session_id=? AND status='pending' LIMIT 1", (i["session_id"],)))

    def brief(self, i: dict) -> dict:
        """列表与详情共有的字段。"""
        fb = {"feedback_up": "up", "feedback_down": "down"}.get(i.get("feedback") or "")
        return {"idea_id": i["idea_id"], "title": i["title"], "summary": i.get("summary") or "", "icon": pick_icon(i.get("icon") or "", i.get("domain")),
                "category_label": i.get("category_label") or "", "date_label": i.get("date_label") or "",
                "status": self._view_status(i), "build_status": i["build_status"] if i.get("build_status") in self.BUILD else "not_started",
                "waiting_approval": self._waiting(i), "session_id": i.get("session_id"), "feedback": fb,
                "catalog_id": i.get("catalog_id"), "catalog_version": i.get("catalog_version")}

    def detail(self, idea_id: str) -> dict:
        i = self.get(idea_id)
        items = [{"title": it.get("title", ""), "summary": it.get("summary", "")} for it in (json.loads(i["items"]) if i.get("items") else []) if it.get("title")]
        conns = [{"source": d.get("source", ""), "why": d.get("why", ""), "status": d.get("status") if d.get("status") in ("available", "not_connected") else "not_connected"}
                 for d in (json.loads(i["data_connections"]) if i.get("data_connections") else []) if d.get("source")]
        g = self.db.one("SELECT goal_id, title FROM goals WHERE goal_id=?", (i["goal_id"],)) if i.get("goal_id") else None
        arts, tasks, sess = [], [], None
        if i.get("session_id"):
            sess = self.db.one("SELECT session_id, title FROM sessions WHERE session_id=?", (i["session_id"],))
            arts = [dict(r) for r in self.db.all("SELECT artifact_id, title, kind, path FROM artifacts WHERE session_id=? AND deleted=0 ORDER BY created_at DESC LIMIT 10",
                                                 (i["session_id"],))]
            tasks = [dict(r) for r in self.db.all("SELECT job_id, title FROM tasks WHERE session_id=? ORDER BY created_at DESC LIMIT 10", (i["session_id"],))]
        lang = i18n.effective(self.app)
        conns = [d for d in conns if _shown(d["source"], lang)]
        for d in conns:
            if not _shown(d["why"], lang):
                d["why"] = ""
        cat = i.get("category_label") or ""
        build = i.get("build_summary") or ""
        # D07：旧卡没有 build_summary 和 items 时，给契约里的 outcome 一句（只这一句，契约其余字段不下发）
        outcome = "" if build or items else (normalize_contract(json.loads(i["contract"])) if i.get("contract") else {}).get("outcome", "")
        for a in arts:  # D14：产物行画文件卡同款类型色块
            a["ext"] = Path(a.pop("path") or "").suffix.lower().lstrip(".")
        notes = i.get("prerequisite_notes") or ""
        return {**self.brief(i), "category_label": cat if _shown(cat, lang) else "", "rationale": i.get("rationale") or "", "build_summary": build, "outcome": outcome,
                "items": items, "prerequisite_notes": "" if _no_notes(notes) else notes, "data_connections": conns,
                "goal": {"goal_id": g["goal_id"], "title": g["title"]} if g else None,
                "outputs": {"session": {"session_id": sess["session_id"], "title": sess["title"]} if sess else None, "artifacts": arts, "tasks": tasks}}

    def recover(self) -> int:
        """启动恢复（C05）：启动时不会有在跑的执行轮，停在 in_progress 的算没做成；交了 needs_user、在等他回话的不算。"""
        waiting = [r["key"][len("ideas.outcome:"):] for r in self.db.all("SELECT key FROM kv WHERE key LIKE 'ideas.outcome:%' AND value='needs_user'")]
        keep = " AND idea_id NOT IN (" + ",".join("?" * len(waiting)) + ")" if waiting else ""
        with self.db.write() as c:
            n = c.execute("UPDATE ideas SET build_status='failed' WHERE build_status='in_progress'" + keep, waiting).rowcount
        return n

    def for_session(self, session_id: str) -> dict | None:
        """idea 会话对应的点子（执行轮和之后的追问轮都用它找卡）。"""
        return self.db.one("SELECT * FROM ideas WHERE session_id=? ORDER BY created_at DESC LIMIT 1", (session_id,))

    def finish(self, idea_id: str, outcome: str) -> dict:
        """记下执行结果（E16）：completed → 做完离开列表；partial / failed → 可以“再试一次”，只补没做成的；needs_user → 等他回话。"""
        outcome = outcome if outcome in OUTCOMES else "failed"
        self.db.kv_set(OUTCOME_KV + idea_id, outcome)
        bs, st = OUTCOMES[outcome]
        from ..jobs import delegation

        delegation.on_idea_finished(self.app, idea_id, outcome)
        return self._set(idea_id, build_status=bs, status=st)

    def claim(self, idea_id: str, materials: dict | None = None) -> tuple[str, str | None, bool]:
        """execute 守卫（C03）：返回 (status, session_id, retry)。status=accepted 时调用方去跑 do；
        in_progress / complete 不重跑；dismissed / retired / 已过期抛 IdeaUnavailable。多端同时点只有一个抢到。"""
        i = self.get(idea_id)
        if i["build_status"] not in ("in_progress", "complete") and self._view_status(i) != "active":
            raise IdeaUnavailable()
        with self.db.write() as c:
            n = c.execute("UPDATE ideas SET build_status='in_progress' WHERE idea_id=? AND build_status IN ('not_started','failed')", (idea_id,)).rowcount
        if not n:
            return ("complete" if i["build_status"] == "complete" else "in_progress"), i.get("session_id"), False
        retry = i["build_status"] == "failed" and bool(i.get("session_id"))
        try:
            self._prepare_catalog(i, materials)
            sid = i["session_id"] if retry else self.open_session(idea_id)
            if self._catalog_id(i):
                context = self.app.session_store.session(sid)["context"]
                context["inspiration_materials"] = materials or {}
                self.app.session_store.session_patch(sid, context=dumps(context))
            self._set(idea_id, session_id=sid)
        except Exception:
            # 开会话或写 session_id 出错：退回原状态，不留“进行中却没有会话”的卡（详情页会卡在查看进度点不动）
            with self.db.write() as c:
                c.execute("UPDATE ideas SET build_status=? WHERE idea_id=? AND build_status='in_progress'", (i["build_status"], idea_id))
            raise
        if not retry:
            self._sync_suggestions(idea_id, "accept")
        return "accepted", sid, retry

    def _sync_suggestions(self, idea_id: str, decision: str) -> None:
        """C10：执行 → 该点子 pending 的目标建议 accepted；忽略 → dismissed（走 goals.decide_suggestion，留时间线）。"""
        for s in self.db.all("SELECT suggestion_id FROM goal_suggestions WHERE idea_id=? AND state='pending'", (idea_id,)):
            self.app.goals.decide_suggestion(s["suggestion_id"], decision)

    # ---------- 他对过去点子的反应（给选题那一步看的事实） ----------
    def reactions_text(self) -> str:
        """最近他动过的点子卡（赞、踩、让我去做、划掉），新的在前；条数只为控制篇幅。下一批往哪类事上押由选题那一步看着这些自己定。"""
        en = i18n.effective(self.app) == "en"
        rows = self.db.all("SELECT title, lane, domain, feedback, status, build_status FROM ideas WHERE feedback IS NOT NULL OR status IN ('dismissed','done')"
                           " OR build_status!='not_started' ORDER BY created_at DESC LIMIT ?", (REACTIONS_MAX,))
        out = []
        for r in rows:
            did = [("liked it" if en else "点了赞") if r["feedback"] == "feedback_up" else ("disliked it" if en else "点了踩") if r["feedback"] == "feedback_down" else "",
                   ("dismissed it" if en else "划掉了") if r["status"] == "dismissed" else "",
                   ("had me do it" if en else "让我去做了") if r["build_status"] != "not_started" else ""]
            out.append(f"- {r['title']} ({r['lane'] or '-'} / {r['domain'] or '-'}): {', '.join(x for x in did if x)}" if en else
                       f"- {r['title']}（{r['lane'] or '-'} / {r['domain'] or '-'}）：{'、'.join(x for x in did if x)}")
        return "\n".join(out) or (_L.get(i18n.effective(self.app)) or _L["zh"])["none"]

    # ---------- 生成 ----------
    def _signal_watermark(self) -> float:
        cands = [self.db.one("SELECT MAX(created_at) AS t FROM messages WHERE role='user'"
                         " AND meta NOT LIKE '%\"idea_anchor\":%true%' AND (meta NOT LIKE '%\"hidden\": true%' AND meta NOT LIKE '%\"hidden\":true%')")["t"],  # 点子执行的锚点和隐藏输入不算新信号
                 self.db.one("SELECT MAX(effective_at) AS t FROM goal_updates")["t"],
                 self.db.one("SELECT MAX(created_at) AS t FROM memory_claims")["t"],
                 self.db.one("SELECT MAX(seen_at) AS t FROM units WHERE reaction IS NOT NULL")["t"],
                 self.app.reactions.last_user_reaction_at()]  # 用户在聊天里点的表情也算新信号（B:react-core RC-TASTE-2）
        return max([c for c in cands if c] or [0])

    def capabilities(self) -> str:
        """能力清单 + 账号连接现状（C03）：写手据此填 data_connections.status，没连上的不写成 available。"""
        lang = i18n.effective(self.app)
        try:
            cs = [c for c in self.app.connectors.visible() if c.get("require_auth", True)]  # 模块关着的（邮箱、日历）不写进「没连上」
        except Exception as e:  # noqa: BLE001
            log.warning("ideas connectors list failed: %s", type(e).__name__)
            cs = []
        base = capabilities()
        if not cs:
            return base
        on = [c["name"] for c in cs if c["state"] == "connected"]
        off = [c["name"] for c in cs if c["state"] != "connected"]
        none = "None" if lang == "en" else "无"
        sep = ", " if lang == "en" else "、"
        if lang == "en":
            tail = f"\n\nAccounts right now:\n- Connected: {sep.join(on) or none}\n- Not connected: {sep.join(off) or none}"
        else:
            tail = f"\n\n账号连接现状：\n- 已连接：{sep.join(on) or none}\n- 没连上：{sep.join(off) or none}"
        return base + tail

    def today(self) -> str:
        """当前时间（本地时间、星期、时区），写法照 proactive._today()，渲染进 plan / write / repair 的 {{today}}。"""
        tz = self.app.tasks.tz
        d = datetime.now(tz)
        lang = i18n.effective(self.app)
        wd = weekday(d, "en" if lang == "en" else "zh")  # 星期表同 proactive._today 和时间标签（safety.weekday：周四 / Thu）
        zone = getattr(tz, "key", None) or d.tzname() or "local"
        return f"{d.strftime('%Y-%m-%d %H:%M')} {wd} ({zone})" if lang == "en" else f"{d.strftime('%Y-%m-%d %H:%M')} {wd}（{zone}）"

    def research(self) -> dict:
        """研究材料（§6.8 I01）：每行带 handle 和相对日期，plan 才能原样抄 grounding、判断事情过去了没有。
        标签和日期跟渠道语言走（英文渠道写 Oct 26 (3 days ago)），免得英文卡抄进中文日期。"""
        app, tz = self.app, self.app.tasks.tz
        lang = i18n.effective(app)
        L = _L.get(lang) or _L["zh"]
        mem_lines = [f"- [{L['mem']} MEMORY.md#L{n}] {ln.strip()}" for n, ln in enumerate(app.ws.read("MEMORY.md")[:pol("research.memory_chars", 4000)].splitlines(), 1)
                     if ln.strip() and not ln.lstrip().startswith("#")]
        user_lines = [f"- [USER] {ln.strip()}" for ln in app.ws.read("USER.md")[:pol("research.user_chars", 1500)].splitlines()
                      if ln.strip() and not ln.lstrip().startswith("#")]
        rows = self.db.all(
            "SELECT m.message_id, m.content, m.created_at FROM messages m JOIN sessions s ON s.session_id=m.session_id"
            " WHERE m.role='user' AND m.content!='' AND m.created_at>=? AND s.kind IN ('main','side','feed','idea','goal')"
            f" AND (m.meta NOT LIKE '%\"hidden\": true%' AND m.meta NOT LIKE '%\"hidden\":true%') AND m.meta NOT LIKE '%\"idea_anchor\":%true%' ORDER BY m.created_at DESC LIMIT ?",
            (now() - pol("research.chat_hours", 72) * 3600, pol("research.chat_limit", 30)))
        chat = [f"- [{L['chat']} msg:{r['message_id'][-6:]} · {rel_day(r['created_at'], tz, lang)}] {L['user']}{r['content'][:pol('research.chat_chars', 300)]}"
                for r in reversed(rows)]
        goals = []
        for g in app.goals.own("active"):
            goals.append(f"- [{L['goal']} goal:{g['goal_id']} · {L['updated']} {rel_day(g['updated_at'], tz, lang)} · {L['progress']} {L.get(g['momentum_status'], L['on_track'])}] {L['title']}{g['title']}"
                         + (f"{L['sep']}{g['summary']}" if g.get("summary") else "") + (f"{L['sep']}{L['recent']}{g['momentum']}" if g.get("momentum") else ""))
        feed = [f"- [{L['feed']} unit:{u['unit_id'][-6:]} · {rel_day(u['created_at'], tz, lang)} · {(L['reacted'] + u['reaction']) if u['reaction'] else L['no_react']}] {L['title']}{u['title']}"
                for u in self.db.all("SELECT unit_id, title, reaction, created_at FROM units WHERE deleted=0 ORDER BY created_at DESC LIMIT ?",
                                     (pol("research.feed_limit", 10),))]
        return {
            "research_user_context": L["h_mem"] + "\n" + ("\n".join(mem_lines) or L["none"]) + "\n\n" + L["h_user"] + "\n" + ("\n".join(user_lines) or L["none"])
            + "\n\n" + L["h_chat"] + "\n" + ("\n".join(chat) or L["none"]),
            "research_goals": "\n".join(goals) or L["no_goals"],
            "research_capabilities": self.capabilities(),
            "recent_feed": "\n".join(feed) or L["none"],
            # 用户在主聊天助手回复上点的表情（B:react-core RC-TASTE-2；policies/reactions.toml taste.*）
            "research_chat_reactions": "\n".join(f"- [{L['chat_react']} msg:{(x.get('message_id') or '')[-6:]} · {rel_day(x['at'], tz, lang)}] {L['reacted']}{x['emoji']}{L['react_on']}{x['excerpt']}"
                                                  for x in app.reactions.taste_evidence()) or L["none"]
            if design.policy("reactions").get("taste.include_in_ideas", True) else "",
        }

    async def generate(self, max_ideas: int | None = None, trigger: str = "manual", force: bool = False) -> dict:
        try:
            return await self._generate(max_ideas, trigger, force)
        except BaseException as e:
            fail_running(f"{type(e).__name__}: {e}", self.app)  # 这次 _generate 开的 Workflow 记失败、发 job.progress(failed)，端上收起进度条
            raise

    async def _generate(self, max_ideas: int | None, trigger: str, force: bool) -> dict:
        app = self.app
        max_ideas = max_ideas or app.cfg.ideas_max
        lang = i18n.effective(app)
        wf = Workflow(app, "ideas", trigger)
        existing = self.db.all("SELECT idea_id, title, dedup_key, created_at, lane, domain FROM ideas WHERE status IN ('active','done') AND expires_at>? ORDER BY created_at DESC LIMIT 30", (now(),))
        wf.code("allocate", {"domains": DOMAINS, "active": len(existing)})
        wm, last = self._signal_watermark(), float(self.db.kv_get("ideas.last_signal") or 0)
        if not force and wm <= last and existing:
            return {**wf.end("no_new_signal", "上次以来没有新信号"), "created": [], "deduped": 0}
        res = self.research()
        inspiration = getattr(app, "inspiration", None)
        if inspiration and self._inspiration_enabled():
            # recommendations 只读目录/用户状态；候选沿本轮 plan → writer → judge → 去重，不启动另一轮生成。
            try:
                entries = inspiration.recommendations(query="", limit=6).get("entries", [])
                entries = [e for e in entries if not self._catalog_duplicate(e["id"])]
                if entries:
                    instruction = ("Optional published inspiration packages. Choose one only when it fits a user signal; copy its id into brief.catalog_id. "
                                   "Do not invent ids or versions. Unrelated briefs omit catalog_id.\n" if lang == "en" else
                                   "可选的已发布灵感包：只在符合用户信号时采用，并把原始 id 填入 brief.catalog_id。不要编造 id 或版本；其他点子省略 catalog_id。\n")
                    res["research_inspiration"] = instruction + json.dumps(entries, ensure_ascii=False)
            except Exception as e:  # 目录推荐不可用不影响普通点子生成  # noqa: BLE001  既有异常边界，吞错数量由 ratchet_swallow 限制
                log.warning("ideas inspiration recommendations failed: %s", type(e).__name__)
        if app.cfg.ideas_web_discovery and app.goals.own("active"):
            try:
                from ..tools.web.backend import web_search

                g = app.goals.own("active")[0]
                day = datetime.now(app.tasks.tz)
                L = _L.get(lang) or _L["zh"]
                q = pol(f"research.web_query_{lang}", "{title} 最新 {year}" if lang == "zh" else "{title} latest {year}")
                r = await web_search(app.cfg, q.format(title=g["title"], year=day.year), pol("research.web_results", 5))
                res["research_web_discovery"] = "\n".join(f"- [{L['web']} {_day_label(day, lang)}] {x['title']} — {x['url']}" + (f"{L['sep']}{x['snippet'][:200]}" if x.get("snippet") else "") for x in r["results"])
            except Exception as e:  # noqa: BLE001
                log.warning("ideas web discovery failed: %s", type(e).__name__)
                res["research_web_discovery"] = (_L.get(lang) or _L["zh"])["search_failed"]
        for k, v in res.items():
            wf.code(k, v[:2000])
        caps = res.pop("research_capabilities", None) or self.capabilities()  # 能力清单单独渲染进 {{capabilities}}，研究材料里不再重复一份
        research = "\n\n".join(f"## {k}\n{v}" for k, v in res.items())
        today, L = self.today(), _L.get(lang) or _L["zh"]
        ex_txt = "\n".join(f"- [{e['idea_id']}] {e['title']} ({L['created']}{datetime.fromtimestamp(e['created_at'], app.tasks.tz).isoformat(timespec='minutes')})"
                           for e in existing) or L["none"]
        brief_schema = obj({"signal": S, "grounding": S, "source": {"type": "string", "enum": SOURCES},
                            "lane": {"type": "string", "enum": LANES}, "domain": {"type": "string", "enum": DOMAINS}, "angle": S, "payoff": S, "catalog_id": S},
                           ["signal", "grounding", "lane", "domain", "angle", "payoff"])
        max_ret = pol("plan.max_retirements", 3)
        plan = await wf.model("plan", role="ideas_writer", llm_kind="ideas.write", schema=obj({
            "briefs": {"type": "array", "items": brief_schema, "maxItems": max_ideas + pol("plan.extra_briefs", 3)},
            "retirements": {"type": "array", "maxItems": max_ret, "items": obj({
                "idea_id": S, "reason": {"type": "string", "enum": ["completed", "cancelled", "invalidated"]}, "evidence": S, "evidence_at": S})}}),
            task=prompts.render("steps/ideas_plan", capabilities=caps, max_ideas=max_ideas, max_retirements=max_ret, today=today,
                                reactions=self.reactions_text(), research=research, existing=ex_txt))
        retired = self._retire(plan.get("retirements", [])[:max_ret], {e["idea_id"]: e["created_at"] for e in existing})
        briefs, seen = [], set()
        for b in plan.get("briefs", []):
            key = re.sub(r"\s+", "", b["signal"])[:60]
            if key in seen:
                continue  # 两张卡不能站在同一个信号上
            seen.add(key)
            b["source"] = pick_source(b.get("source"))
            briefs.append(b)
        briefs = briefs[:max_ideas]
        wf.code("check_briefs", {"briefs": len(briefs), "retired": retired})
        self.db.kv_set("ideas.last_signal", str(wm))
        if not briefs:
            app.bus.emit(IDEAS_UPDATED, {"change": "generated", "created": [], "deduped": 0, "retired": retired})
            return {**wf.end("no_briefs", "编辑判断没有值得写的卡"), "created": [], "deduped": 0, "retired": retired}
        card_style = prompts.fill(design.prompt("ideas.card_style"), {"limits": limits_text(lang)})
        titles = "\n".join(f"- {e['title']}" for e in existing) or L["none"]
        wvars = {"capabilities": caps, "today": today, "card_style": card_style, "existing": titles,
                 "items_min": pol("copy.items_min", 1), "items_max": pol("copy.items_max", 3), "prereq_max": pol("copy.prereq_max", 3),
                 "min_poll_hours": pol("write.min_poll_hours", 24),
                 "research": (L["research"] + "\n" + research) if pol("write.full_research", False) else ""}
        no_change = 0

        async def write(i: int, b: dict):
            nonlocal no_change
            sib = "\n".join(f"- {x['angle']}" for j, x in enumerate(briefs) if j != i) or L["none"]
            try:
                c = await wf.model(f"draft_{i}", role="ideas_writer", llm_kind="ideas.write", schema=CARD_SCHEMA, allow_no_change=True,
                                   task=prompts.render("steps/ideas_write", brief=json.dumps(_writer_brief(b), ensure_ascii=False), siblings=sib, **wvars))
            except StepError:
                return None
            if c.get("outcome") == "no_change":
                no_change += 1
                return None
            return c

        cards = [(b, c) for b, c in zip(briefs, await asyncio.gather(*(write(i, b) for i, b in enumerate(briefs)))) if c]
        hard = [copy_problems(c, lang) for _, c in cards]
        # 独立 judge（要不要退回去修 + 判重），只看可见字段
        judged: dict[int, dict] = {}
        dropped_hard = 0
        if cards:
            jv = await wf.model("verify_ideas", role="ideas_judge", llm_kind="ideas.judge", kind="judge", schema=obj({"reviews": {"type": "array", "items": obj({
                "index": {"type": "integer"}, "single_signal": {"type": "boolean"}, "duplicate_of": S, "issues": {"type": "array", "items": S}, "fix": S},
                ["index", "single_signal"])}}),
                task=prompts.render("steps/ideas_judge", existing=ex_txt, card_style=card_style, capabilities=caps, cards="\n\n".join(
                    f"{i}. {json.dumps({**self._visible(c), 'signal': b['signal']}, ensure_ascii=False)}" for i, (b, c) in enumerate(cards))))
            judged = {r["index"]: r for r in jv.get("reviews", [])}
            for i, (b, c) in enumerate(cards):
                r = judged.get(i) or {}
                if r and r.get("single_signal") is False:  # J03/J04：编织多个信号算硬问题，修一次，修完还编织就丢卡
                    hard[i] = hard[i] + [MULTI_SIGNAL]
                if not hard[i] and _empty(r.get("fix")):  # 要不要退回去修由审稿定：它写了怎么改（fix）才修
                    continue
                cards[i], judged[i], hard[i] = await self._repair(wf, i, b, c, r, hard[i], ex_txt, card_style, today, lang)
        created, deduped, dropped = [], 0, 0
        seen_keys: set[str] = set()  # 是不是同一件事由写手（看得到现有标题）和审稿（duplicate_of）判断；程序只拦标题一模一样的
        seen_catalog_ids: set[str] = set()
        for i, pair in enumerate(cards):
            if pair is None:
                continue
            b, c = pair
            if hard[i] and pol("quality.drop_on_hard_issue", True):
                dropped_hard += 1
                continue
            r = judged.get(i, {})
            c["contract"] = normalize_contract(c.get("contract") or {})
            if contract_problems(c["contract"]):
                dropped += 1
                continue
            catalog_id = (b.get("catalog_id") or c.get("catalog_id") or "").strip() or None
            if catalog_id:
                if catalog_id in seen_catalog_ids or self._catalog_duplicate(catalog_id):
                    deduped += 1
                    continue
                try:
                    package = self._catalog_package(catalog_id)
                except (KeyError, ValueError):
                    dropped += 1
                    continue
                seen_catalog_ids.add(catalog_id)
            key = dedup_key("", c["title"])
            if not _empty(r.get("duplicate_of")) or key in seen_keys \
                    or (not catalog_id and self.db.one("SELECT 1 AS x FROM ideas WHERE dedup_key=? AND status IN ('active','done') AND expires_at>?", (key, now()))):
                deduped += 1
                continue
            seen_keys.add(key)
            created.append(self._persist(wf.run_id, b, c, r, key, rank=1 - briefs.index(b) / len(briefs)))
        wf.code("persist", {"created": created, "deduped": deduped, "dropped_contract": dropped, "dropped_hard": dropped_hard, "no_change": no_change})
        app.bus.emit(IDEAS_UPDATED, {"change": "generated", "created": created, "deduped": deduped, "dropped": dropped + dropped_hard, "retired": retired})
        out = wf.end("created" if created else "none_kept",
                     f"新卡 {len(created)}，去重 {deduped}，契约或目录不合格删 {dropped}，硬问题删 {dropped_hard}，退役 {len(retired)}")
        return {**out, "created": created, "deduped": deduped, "dropped": dropped, "dropped_hard": dropped_hard, "retired": retired}

    @staticmethod
    def _visible(c: dict) -> dict:
        """审稿只看用户看得见的字段（J01）。"""
        keys = ("title", "summary", "category_label", "date_label", "rationale", "build_summary", "items", "prerequisite_notes", "data_connections")
        return {k: c[k] for k in keys if k in c}

    async def _repair(self, wf: Workflow, i: int, b: dict, c: dict, r: dict, hard: list[str], ex_txt: str, card_style: str,
                      today: str, lang: str) -> tuple[tuple[dict, dict], dict, list[str]]:
        """修一次（R01–R02）。返回 (卡, 审稿, 剩下的硬问题)；硬问题非空的卡由调用方丢掉。
        修完审稿还要求改 → 发布原卡（Muse 做法）；原卡有硬问题而修好了 → 发布修过的卡；修完还有硬问题 → 丢。"""
        try:
            fixed = await wf.model(f"repair_{i}", role="ideas_writer", llm_kind="ideas.write", kind="repair", schema=CARD_SCHEMA,
                                   task=prompts.render("steps/ideas_repair", card=json.dumps(c, ensure_ascii=False), review=json.dumps(r, ensure_ascii=False),
                                                       hard_issues="\n".join(f"- {x}" for x in hard) or (_L.get(lang) or _L["zh"])["none"], today=today,
                                                       card_style=card_style))
        except StepError:
            return (b, c), r, hard
        for k in ("icon", "contract", "self_ratings"):  # 同一个 icon、同一份契约；自评不因修文案而变
            if k in c:
                fixed[k] = c[k]
        fhard = copy_problems(fixed, lang)
        if fhard:
            return ((b, c), r, []) if not hard else ((b, fixed), r, fhard)
        try:
            # 一次 re-check：修完审稿还要求改就发布原卡（H4：修复失败发布原卡，不是删卡）
            rc = await wf.model(f"recheck_{i}", role="ideas_judge", llm_kind="ideas.judge", kind="judge",
                                schema=obj({"single_signal": {"type": "boolean"}, "issues": {"type": "array", "items": S}, "fix": S}, ["single_signal"]),
                                task=prompts.render("steps/ideas_judge", existing=ex_txt, card_style=card_style, capabilities=self.capabilities(),
                                                    cards=f"0. {json.dumps({**self._visible(fixed), 'signal': b['signal']}, ensure_ascii=False)}")
                                + "\n\n这一轮只审这一张，直接交 single_signal、issues 和 fix。")
        except StepError:
            rc = {"fix": r.get("fix") or ""}
        if rc.get("single_signal") is False:  # 修完还编织多个信号：不发布
            return (b, fixed), r, [MULTI_SIGNAL]
        if _empty(rc.get("fix")) or hard:
            return (b, fixed), {**r, "fix": ""}, []
        return (b, c), r, []

    def _retire(self, items: list[dict], valid: dict[str, float]) -> list[str]:
        """只接受 evidence_at 晚于卡片 created_at 的退场（P05）；沉默、卡龄不算证据。"""
        done = []
        for r in items:
            iid = r.get("idea_id")
            if iid not in valid:
                continue
            at = self._parse_at(r.get("evidence_at") or "")
            if at is None or at <= valid[iid] or at > now() + pol("plan.evidence_future_slack_s", 300):  # 比卡新，且不能晚于现在
                continue
            with self.db.write() as c:
                c.execute("UPDATE ideas SET status='retired', retired_reason=? WHERE idea_id=?", (f"{r['reason']}: {r.get('evidence', '')}"[:300], iid))
            done.append(iid)
        return done

    def _parse_at(self, s: str) -> float | None:
        try:
            d = datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return (d if d.tzinfo else d.replace(tzinfo=self.app.tasks.tz)).timestamp()

    def _persist(self, run_id: str, b: dict, c: dict, review: dict, key: str, rank: float = 1.0) -> str:
        """rank：这张卡在这一批里的先后（选题那一步排的，第一份 = 1，往后递减），原样存进 composite 列给列表排序用；它只表示先后，不是分数。"""
        sr = c.get("self_ratings") or {}  # 旧写法带四项自评的照存，不再用它算什么
        sc = {k: (r5(sr[src]) if src in sr else None) for k, src in (("relevance", "personalization"), ("novelty", "novelty"), ("feasibility", "feasibility"), ("value", "value"))}
        exp = expires_from(c) or NO_EXPIRY  # 有时效的卡写手自己给到期时刻；没给就不过期，留到他处理或选题那一步凭证据让它退场
        goal_ids = {g["goal_id"]: g for g in self.app.goals.own("active")}
        ground = f"{b['signal']} {b.get('grounding') or ''}"
        gid = next((g for g in goal_ids if g in ground or goal_ids[g]["title"] in b["signal"]), None)
        items = [{"kind": it.get("kind") if it.get("kind") in ITEM_KINDS else "answer", "title": it.get("title", ""), "summary": it.get("summary", "")}
                 for it in (c.get("items") or [])[: pol("copy.items_max", 3)]]
        conns = [{"source": d.get("source", ""), "why": d.get("why", ""), "status": d.get("status") if d.get("status") in ("available", "not_connected") else "not_connected"}
                 for d in c.get("data_connections") or []]
        notes = c.get("install_notes") or c.get("action") or ""  # install_notes 存进旧 action 列（不下发给端上）
        catalog_id = (b.get("catalog_id") or c.get("catalog_id") or "").strip() or None
        catalog_version = None
        if catalog_id:
            if not self._inspiration_enabled():
                raise ValueError("灵感库模块不可用")
            catalog_version = self._catalog_package(catalog_id)["entry"]["version"]
            if self._catalog_duplicate(catalog_id):
                raise ValueError("目录点子已存在或已忽略")
        iid = new_id("idea")
        with self.db.write() as cx:
            cx.execute("INSERT INTO ideas(idea_id,title,summary,rationale,action,relevance,novelty,feasibility,value,composite,dedup_key,expires_at,generator,lane,"
                       "goal_id,domain,signal,self_ratings,contract,craft,date_label,run_id,created_at,"
                       "icon,source,category_label,build_summary,items,data_connections,prerequisite_notes,catalog_id,catalog_version)"
                       " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (iid, c["title"], c["summary"], c["rationale"], notes, sc["relevance"], sc["novelty"], sc["feasibility"], sc["value"],
                        round(rank, 4), key, exp, ORDER_VERSION, b["lane"], gid, b["domain"], b["signal"], dumps(sr) if sr else None,
                        dumps(c["contract"]), review.get("craft"), c.get("date_label", ""), run_id, now(),
                        pick_icon(c.get("icon", ""), b["domain"]), pick_source(b.get("source")), c.get("category_label", ""),
                        c.get("build_summary", ""), dumps(items), dumps(conns), c.get("prerequisite_notes", ""), catalog_id, catalog_version))
        if gid:
            self.app.goals.add_suggestion(gid, iid)
        return iid

    # ---------- 交互 ----------
    def _set(self, idea_id: str, **fields) -> dict:
        self.get(idea_id)
        sets = ", ".join(f"{k}=?" for k in fields)
        with self.db.write() as c:
            c.execute(f"UPDATE ideas SET {sets} WHERE idea_id=?", (*fields.values(), idea_id))
        self.bus.emit(IDEAS_UPDATED, {"idea_id": idea_id, "change": ",".join(fields)})
        if {"build_status", "status", "session_id"} & set(fields):  # 聊天里挂出的点子卡跟着变（cards-widgets §8.3）
            try:
                self.app.presentations.refresh_idea(idea_id)
            except Exception as e:  # noqa: BLE001  卡片刷新失败不影响点子本身
                log.warning("refresh idea card %s: %r", idea_id, e)
        return self.get(idea_id)

    def dismiss(self, idea_id: str) -> dict:
        """忽略（D16）：只对没在做、没做完的 active 卡生效。撤销计时期间另一端开始了执行，到点的忽略不再落库，
        只发一次 ideas.updated 让端上按实际状态重画（不会出现“查看进度 + 已忽略”的组合）。"""
        i = self.get(idea_id)
        with self.db.write() as c:
            n = c.execute("UPDATE ideas SET status='dismissed' WHERE idea_id=? AND status='active' AND build_status NOT IN ('in_progress','complete')",
                          (idea_id,)).rowcount
        if not n:
            self.bus.emit(IDEAS_UPDATED, {"idea_id": idea_id, "change": "noop"})
            return i
        out = self._set(idea_id, status="dismissed")
        self._sync_suggestions(idea_id, "dismiss")
        return out

    def feedback(self, idea_id: str, up: bool | str) -> dict:
        sig = up if isinstance(up, str) else ("like" if up else "dislike")
        if sig == "none":  # 取消赞踩（C06）：只清字段
            return self._set(idea_id, feedback=None)
        return self._set(idea_id, feedback="feedback_up" if sig == "like" else "feedback_down")

    # ---------- 模型工具（idea.search / share / list_starters，tools/idea） ----------
    def search(self, query: str, limit: int = 10, all_: bool = False) -> list[dict]:
        """按标题、依据、理由、信号找点子；默认只找还在列表里的，all_=True 连做完、忽略、过期的一起找。"""
        from ..mem.memory import query_terms

        terms = [t.lower() for t in query_terms(query or "")]
        if not terms:
            return []
        hit = []
        for i in self.list(all_):
            blob = f"{i['title']} {i['summary']} {i['rationale']} {i.get('signal') or ''} {i.get('category_label') or ''}".lower()
            n = sum(1 for t in terms if t in blob)
            if n:
                hit.append((n, i))
        hit.sort(key=lambda x: -x[0])
        return [i for _, i in hit[:limit]]

    def share_text(self, idea_id: str) -> dict:
        """可转发的文字版（不对外发送）：主张、依据、为什么提、包含什么，外加应用内链接（同 artifacts.share，不带令牌，打开的人要能进 Familiar）。"""
        d = self.detail(idea_id)
        lines = [f"{d['icon']} {d['title']}".strip()]
        lines += [x for x in (d["summary"], d["rationale"]) if x]
        lines += [f"- {it['title']}" + (f"：{it['summary']}" if it["summary"] else "") for it in d["items"]]
        path = f"/#/ideas?i={idea_id}"
        try:
            base = self.app.access.open_base()  # 同 artifacts.share：遵守「只局域网」
        except Exception:  # noqa: BLE001  拿不到地址只给路径
            base = ""
        url = base + path if base else ""  # 空 base 拼出来只是裸路径：不给 url，path 照旧
        return {"idea_id": idea_id, "title": d["title"], "text": "\n".join(lines), "url": url, "path": path}

    def starters(self, limit: int = 3) -> dict:
        """起步点子：点子库没有专门的起步卡，从当前能开始的卡里挑（没在做、没做完），exploit（贴着他已有的事）在前，
        同 lane 保持列表里的先后；一张都没有时给能力清单里“现在能做的事”当起步方向。"""
        rows = [i for i in self.active() if i["build_status"] not in ("in_progress", "complete")]
        rank = {"exploit": 0, "explore": 1, "stretch": 2}
        rows.sort(key=lambda i: rank.get(i.get("lane") or "", 3))  # sort 稳定：同 lane 保持先后
        if rows:
            return {"source": "current_ideas", "note": "从当前点子里挑的：贴着你已有的事的在前",
                    "starters": [{"idea_id": i["idea_id"], "title": i["title"], "summary": i["summary"]} for i in rows[:limit]]}
        caps = capabilities()
        can = caps.split("\n\n", 1)[0]
        items = [ln[2:].strip() for ln in can.splitlines() if ln.startswith("- ")]
        return {"source": "capabilities", "note": "现在没有可开始的点子卡；这些是能直接让我做的事（能力清单）",
                "starters": [{"title": x} for x in items[: max(limit, 1) * 2]]}

    def card(self, idea_id: str) -> dict:
        i = self.get(idea_id)
        b = self.brief(i)
        return {k: b[k] for k in ("idea_id", "title", "summary", "icon", "date_label", "build_status", "session_id", "waiting_approval", "catalog_id", "catalog_version")} | {"icon": pick_icon(i.get("icon") or "", i.get("domain")), "source": i.get("source") if i.get("source") in SOURCES else None,
            "status": b["status"], "show_do_it_button": b["status"] == "active" and b["build_status"] != "complete"}

    def open_session(self, idea_id: str) -> str:
        idea = self.get(idea_id)
        # 标题只存内容本身（sidechat S-17，不加“点子：”前缀）；用和锚点同一套改写，结果分区显示“对话：盯着半马报名截止”而不是助理的提议句
        title = session_title(idea["title"], i18n.effective(self.app))[:30]
        return self.app.session_store.new_session("idea", title=title, context={"idea_id": idea_id, "goal_id": idea["goal_id"]})

    def execute_text(self, idea: dict, retry: bool = False) -> str:
        """卡片与契约作为可见引用写进正文。"""
        lang = i18n.effective(self.app)
        contract = json.loads(idea["contract"]) if idea.get("contract") else {}
        items = json.loads(idea["items"]) if idea.get("items") else []
        card = prompts.render("idea_execute_card", title=idea["title"], summary=idea["summary"], rationale=idea["rationale"],
                              build_summary=idea.get("build_summary") or "（无）", prerequisite_notes=idea.get("prerequisite_notes") or "（无）",
                              items="\n".join(f"  - {it.get('title', '')}：{it.get('summary', '')}" for it in items) or "  （无）",
                              install_notes=idea["action"] or "（无）",
                              contract=json.dumps(contract, ensure_ascii=False, indent=1) if contract else "（无）")
        return user_input.untrusted(i18n.t("idea.card_label", lang), card, lang)

    async def do(self, idea_id: str, session_id: str | None = None, retry: bool = False,
                 materials: dict | None = None) -> dict:
        """点子执行直接跑（不审批）；session_id 可预先用 open_session 拿到（网关 ideas.execute 先回 session_id）。
        正文包含锚点句和卡片引用，执行流程放在系统提示。"""
        idea = self.get(idea_id)
        if self._catalog_id(idea) and session_id is None:
            if not self._inspiration_enabled():
                raise IdeaUnavailable("灵感库模块不可用")
            await self.app.inspiration.refresh_readiness(idea["catalog_id"], mode="user", materials=materials)
            status, session_id, retry = self.claim(idea_id, materials)
            if status != "accepted":
                return {"status": status, "session_id": session_id}
        try:
            materials = self.app.session_store.session(session_id)["context"].get("inspiration_materials") if session_id else None
            self._prepare_catalog(idea, materials)
        except Exception:
            if self._catalog_id(idea) and self.get(idea_id)["build_status"] == "in_progress":
                self._set(idea_id, build_status="failed")
            raise
        sid = session_id or self.open_session(idea_id)
        self.db.kv_set(OUTCOME_KV + idea_id, None)  # 这一轮的结果由 idea.finish 重新交
        self._set(idea_id, build_status="in_progress", session_id=sid)
        from ..jobs import delegation

        delegation.on_idea_started(self.app, idea_id, idea["title"], sid)  # 「就这么办」是交办：登记根 job（jobs.delegated.root 关着什么都不做）
        lang = i18n.effective(self.app)
        anchor = i18n.t("idea.retry_anchor", lang) if retry else anchor_text(idea["title"], lang)
        try:
            # 点「就这么办」= 用户本人发起：正文带锚点和卡片引用（来源 via=click）（user_input.run，同点卡）。
            # 通道仍是 idea（排交办档、点子页过滤用 idea_anchor）；会不会被当成用户本人看来源字段，不看通道名。
            meta = {"idea_anchor": True, **({"attachments": self.app.uploads.resolve(list(materials.values()))} if materials else {})}
            anchor += "\n\n" + self.execute_text(idea, retry)
            ref = {"idea": idea_id, **({"retry": True} if retry else {})}
            if self._catalog_id(idea):
                entry = self._catalog_package(idea["catalog_id"])["entry"]
                ref.update(skill=entry["skill_ref"], entry=entry["id"], version=str(idea["catalog_version"]))
            turn = await user_input.run(self.app, sid, anchor, via=user_input.CLICK, ref=ref,
                                        meta=meta,
                                        run={"origin": "idea", "idea_id": idea_id, "goal_id": idea["goal_id"]})
        except BaseException:
            self.finish(idea_id, self.db.kv_get(OUTCOME_KV + idea_id) or "failed")  # 已交过结果就按交的算
            raise
        reported = self.db.kv_get(OUTCOME_KV + idea_id)
        if not reported:  # 没交 outcome：正常结束算完成（有待批草稿就是在等他）；用满步数、出错、被停算没做成
            pending = self.db.one("SELECT 1 AS x FROM approvals WHERE session_id=? AND status='pending' LIMIT 1", (sid,))
            reported = ("needs_user" if pending else "completed") if turn["status"] == "done" else "failed"
        self.finish(idea_id, reported)
        return turn


async def _idea_finish(app, ctx, a):
    """idea.finish：执行会话（含之后的追问轮）交这一轮的结果。"""
    i = app.ideas.for_session(ctx.session_id)
    if not i:
        return {"error": "这个会话不是点子执行会话"}
    if a.get("outcome") not in OUTCOMES:
        return {"error": f"outcome 只能是 {' / '.join(OUTCOMES)}"}
    app.ideas.finish(i["idea_id"], a["outcome"])
    return {"ok": True}


def register_tools(reg) -> None:
    """已清空：idea.finish 搬进 tools/idea 的 idea 工具（action=finish）。"""


# 提议前缀（E13）。中文：可以带“你想/你要不要…让”这类问法，“我们”不当“我”拆（“让我们一起…”整段去掉，由锚点的“帮我”接上）。
_ZH_OFFER = re.compile(r"^(?:你(?:想|要|需要|想不想|要不要|希望|愿意)?(?:让|叫)?)?(?:要不要|需不需要|需要|让|想让|要)?"
                       r"(?:我们一起|我们来|我们|咱们一起|咱们|我(?!们)(?:可以|能|会|想|也|来|先|就|再|帮你|给你|替你|为你)*)")
_ZH_TAIL = re.compile(r"(?:吗|吧|呢|好吗|好不好|怎么样|如何|可以吗|行吗)$")
_EN_OFFER = re.compile(r"^(?:(?:do you )?want me to|would you like me to|shall i|should i|can i|could i|i can|i could|i'll|i will|i'd|i would|"
                       r"i'm happy to|happy to|let me|let's|shall we)\s+(?:help (?:you )?(?:to )?)?", re.I)
_EN_PRON = {"your": "my", "you": "me", "yours": "mine", "yourself": "myself"}
# 英文首词只在是常见祈使动词时改小写（Please track…）；Kyoto、Sarah、Amazon 这类专有名词保持原样
_EN_VERBS = set("""add arrange ask book build buy cancel check clean collect compare compile confirm create draft file find fix follow gather get
help keep list look make map monitor order organize pack pick plan prep prepare put read remind renew research reserve review save schedule
send set sort start summarize take track turn update watch write""".split())


def _split_topic(title: str) -> tuple[str, str]:
    """“京都旅行：要不要我排行程？”“Kyoto trip: want me to draft…?” 拆成（话题，提议）；没有冒号就是（""，原标题）。"""
    m = re.match(r"^([^:：]{1,30})[:：]\s*(.+)$", title.strip())
    return (m.group(1).strip(), m.group(2).strip()) if m else ("", title.strip())


def _anchor_title(title: str, lang: str) -> str:
    """点子标题改写成用户口吻的请求片段（E13）：卡片标题是助理的提议（"要不要我盯着…？""我可以帮你列…""Want me to track…?"），
    套进"帮我{title}。"/"Please {title}." 前先去掉提议前缀和问句尾巴，第二人称换成第一人称；去掉句末标点；英文首词是祈使动词才改小写。"""
    t = title.strip().rstrip("。.！!？?；;，, ")
    if lang == "en":
        t = _EN_OFFER.sub("", t)
        t = re.sub(r"^please\s+", "", t, flags=re.I)
        t = re.sub(r"\b(your|yours|yourself|you)\b", lambda m: _EN_PRON[m.group(1).lower()], t, flags=re.I)
        w = re.match(r"[A-Za-z]+", t)
        if w and w.group(0).lower() in _EN_VERBS and not w.group(0).isupper():
            t = t[0].lower() + t[1:]
        return t
    t = _ZH_TAIL.sub("", _ZH_OFFER.sub("", t)).rstrip("，, ")
    t = re.sub(r"^一起", "", t)
    t = t.replace("你的", "我的").replace("给你", "给我").replace("帮你", "帮我").replace("你", "我")
    return re.sub(r"^(?:帮我|替我|为我)+", "", t)  # 锚点自带“帮我”，开头再有就去掉，免得“帮我帮我…”


# 第一人称陈述（“我发现…”“I found…”）和英文名词短语改写不成请求，锚点改用“就这么办：{标题}”（规格 C09 原写法），不拼“帮我发现…”“Please I found…”
_ZH_STATEMENT = re.compile(r"^我(?:发现|注意到|看到|看了|查到|找到|留意到|记得|整理了|准备了|做了|写了|列了)")


def _requestable(title: str, lang: str) -> bool:
    t = title.strip()
    if lang == "en":
        if _EN_OFFER.match(t) or re.match(r"^please\s", t, re.I):
            return True
        w = re.match(r"[A-Za-z]+", t)
        return bool(w and w.group(0).lower() in _EN_VERBS)  # 名词短语（“Kyoto itinerary…”）、陈述句（“I found…”）都不硬拼 Please
    return not _ZH_STATEMENT.match(t)


def anchor_text(title: str, lang: str) -> str:
    """会话里看得见的第一句（E13 / F48）。"""
    topic, rest = _split_topic(title)
    if not _requestable(rest, lang):
        return i18n.t("idea.anchor_plain", lang, title=title.strip().rstrip("。.；;，, "))
    if topic:
        return i18n.t("idea.anchor_topic", lang, topic=topic, title=_anchor_title(rest, lang))
    return i18n.t("idea.anchor", lang, title=_anchor_title(title, lang))


def session_title(title: str, lang: str) -> str:
    """执行会话标题：能改写成请求就用请求片段（英文首字母大写），否则原标题去掉句末标点。"""
    topic, rest = _split_topic(title)
    if not _requestable(rest, lang):
        return title.strip().rstrip("。.！!？?；;，, ")
    t = _anchor_title(rest, lang)
    if topic:
        return f"{topic}: {t}" if lang == "en" else f"{topic}：{t}"
    return t[0].upper() + t[1:] if lang == "en" and t else t


def services() -> list:
    from ..base.lifecycle import Service

    return [Service("ideas.recover", "U20-feed-ideas", "recover", "ideas.recover", recover_only=True)]
