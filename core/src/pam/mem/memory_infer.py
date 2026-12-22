# 推断规则（C0 设计 §4.1 / §4.3）：claim 的来源大类 origin、置信度、hypothesis、材料≠意图、同主题冲突、纠正回写。
# 全部是代码规则，模型只提案；置信度和 hypothesis 只内部用（§10 #7），不进任何界面字段。
# - 材料≠意图：origin 不是 chat / user_said 的（文件、浏览器、设备、其他 agent、屏幕、导出）只能产生 fact / event / state 且 hypothesis=1，
#   不产生 commitment / preference；升级为确定偏好或计划要有聊天里的用户表述，或用户在记忆页确认（memory.claims.confirm）。
# - 置信度：user_said 1.0；聊天自述 0.8；单源推断 ≤0.6；多源一致 +0.2；同 origin 同主题被用户纠正过 → 上限 0.4 且 hypothesis。
# - 冲突（至少一边是推断）：同主题置信度差 <0.2 两条并存、都标 hypothesis；≥0.2 低者 superseded。user_said 不会被模型取代或丢掉。
# 参数：policies/memory.toml [inference]
from __future__ import annotations

import re
import unicodedata
from typing import TYPE_CHECKING

from ..base import design
from ..store.db import new_id, now

if TYPE_CHECKING:
    from ..store.db import DB

MATERIAL_PREFIXES = ("device", "file", "browser", "agent_runtime", "screen", "mail", "message", "import", "app", "connector")  # ingest-schema §1 origin_kind
_TOPIC_STRIP = re.compile(r"[\s\W_]+")


def pol(key: str, default):
    return design.policy("memory").get(f"inference.{key}", default)


def writer_rules(app=None) -> dict[str, str]:
    """写记忆的几个步骤共用的两段：记什么不记什么（steps/memory_standard）、材料不是他说的话（steps/memory_material）。
    渲染各自的步骤文件时当变量传进去（{{standard}}、{{material_rule}}），同一条标准只在这两个文件里写一遍。
    用的步骤：对话抽取、压缩前落盘、材料抽取、数据摘要（单条 / 合并）、读图；冷启动回话抽取只有一句密钥规则，不带这两段。
    app：标准里「他说过不要记的话题」那一处填记忆页「不再记的话题」的清单（forget.no_record），属不属于由那一步的模型判断；没有话题、没给 app 时这一句不出。"""
    from .. import prompts

    fg = getattr(app, "forget", None)
    std = prompts.fill(design.text("steps/memory_standard.md").strip(), {"no_record": fg.no_record() if fg is not None else ""})
    return {"standard": std, "material_rule": design.text("steps/memory_material.md").strip()}


def clean_material(text: str, lang: str = "zh") -> str:
    """外来材料（短信、通知、邮件、网页标题、文件名、读屏文字、图上取出的字）进写记忆的提示词前过一遍：材料里伪造的「外部内容」标记、<file> 标签、
    模型特殊 token（<|im_start|> 之类）换成替换词，其余原文不动。写记忆的步骤会把模型的输出长期存进记忆再喂回每一次对话，这是它们共用的入口。"""
    from ..guard import safety

    return safety.sanitize(text or "", lang)


def intent_origins() -> tuple[str, ...]:
    return tuple(pol("intent_origins", ["chat", "user_said"]))


def is_intent(origin: str | None) -> bool:
    """聊天里的用户表述或用户亲手确认的（旧数据 origin 为空 = 聊天）。"""
    return (origin or "chat") in intent_origins()


def material_kinds() -> tuple[str, ...]:
    return tuple(pol("material_kinds", ["fact", "event", "state"]))


def low_signal(origin: str | None) -> bool:
    """高频、信息少的材料来源（屏幕记录这类）：排在材料最后、一轮条数有上限（memory.toml inference.low_signal_origins）。"""
    return bool(origin) and str(origin).split(":", 1)[0] in pol("low_signal_origins", ["screen"])


def item_origin(it: dict) -> str:
    """memory_items 一行的来源大类。摄取摘要行（带 kind / source_ref，或 source 是 file / device:… / browser … 这类数据源）= 材料，
    origin 用 source（C0-1 ingest_sources.origin 的 <大类>:<源>；没写 source 时 import:<kind>）；
    其余（memory.append / CLI / 记忆页「导入记忆」粘贴的）是用户自己交来的文字，按聊天自述算。"""
    src = str(it.get("source") or "").strip()
    head = src.split(":", 1)[0]
    if it.get("kind") or it.get("source_ref") or (head in MATERIAL_PREFIXES and head != "import"):
        return src or f"import:{it.get('kind') or 'item'}"
    return "chat"


def topic_key(topic: str | None) -> str:
    return _TOPIC_STRIP.sub("", unicodedata.normalize("NFKC", topic or "").lower())


def base_confidence(origin: str | None, explicit: bool = False, proposed: float | None = None) -> float:
    if explicit or origin == "user_said":
        return float(pol("user_said", 1.0))
    if is_intent(origin):
        return float(pol("chat", 0.8))
    cap = float(pol("single_source_max", 0.6))
    return round(min(cap, proposed if isinstance(proposed, (int, float)) and proposed > 0 else cap), 4)


def multi_source(conf: float, origin: str | None) -> float:
    """另一个来源也说了同一件事：+multi_source_bonus；推断最多到 material_max（不超过聊天自述）。"""
    top = 1.0 if is_intent(origin) else float(pol("material_max", 0.8))
    return round(min(top, (conf or 0) + float(pol("multi_source_bonus", 0.2))), 4)


def gate(c: dict, origin: str) -> str | None:
    """材料≠意图的硬校验：返回丢掉的原因，None = 放行。放行的推断代码改成 target=memory、hypothesis=1、不认 supersedes / owed_by。"""
    if is_intent(origin):
        return None
    if c.get("kind") not in material_kinds():
        return "intent_from_material"
    c["target"], c["hypothesis"], c["owed_by"] = "memory", 1, None
    return None


def corrected(db: "DB", origin: str | None, topic: str | None, text: str, similarity) -> bool:
    """同 origin 同主题被用户在记忆页删过 / 改过：主题词相同，或（改写留下的）旧文字和这条相似度 ≥ correction_similarity。"""
    if not origin:
        return False
    rows = db.all("SELECT topic, text FROM memory_corrections WHERE origin=?", (origin,))
    tk, thr = topic_key(topic), float(pol("correction_similarity", 0.5))
    return any((tk and topic_key(r["topic"]) == tk) or (r["text"] and similarity(r["text"], text) >= thr) for r in rows)


def apply_cap(c: dict, origin: str, db: "DB", similarity) -> dict:
    """推断（非聊天、非确认）且这个 origin 的同主题被纠正过：confidence ≤ corrected_cap、hypothesis=1。"""
    if is_intent(origin) or not corrected(db, origin, c.get("topic"), c.get("text") or "", similarity):
        return c
    c["confidence"] = min(c.get("confidence") or 1.0, float(pol("corrected_cap", 0.4)))
    c["hypothesis"] = 1
    return c


def record_correction(cx, claim: dict, action: str) -> bool:
    """记忆页删（forget）/ 改（edit）一条推断：记 (origin, 主题) 降权规则；删除不留主题词和原文（只留空规则行，同一份材料不再推）。user_said 是用户自己的，不算推断。"""
    origin = claim.get("origin") or "chat"
    if origin == "user_said" or claim.get("explicit"):
        return False
    topic = (claim.get("topic") or "").strip() if action == "edit" else ""
    text = (claim.get("text") or "").strip() if action == "edit" else ""
    if not topic and not text and not (action == "forget" and claim.get("source_ref")):  # 删掉的推断没有主题词也留一条：同一份材料不再推（memory_review.blocked）
        return False
    cx.execute("INSERT INTO memory_corrections(rule_id,origin,topic,text,claim_id,action,created_at) VALUES(?,?,?,?,?,?,?)",
               (new_id("mcr"), origin, topic or None, text, claim.get("claim_id"), action, now()))
    return True


def resolve_conflict(new: dict, old: dict) -> str:
    """同主题新旧两条（至少一边是推断）的处理：coexist = 并存都标 hypothesis；supersede_old / supersede_new = 低者 superseded。
    old 是 user_said（或用户确认过）的不会被取代：新的更低就取代新的，否则并存（old 不标 hypothesis）。"""
    gap = round((new.get("confidence") or 0) - (old.get("confidence") or 0), 6)
    need = float(pol("conflict_gap", 0.2))
    protected = old.get("origin") == "user_said" or bool(old.get("explicit"))
    if abs(gap) < need:
        return "keep_both" if protected else "coexist"
    if gap < 0:
        return "supersede_new"
    return "keep_both" if protected else "supersede_old"
