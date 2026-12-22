# Tool-Trace Grounding Check（CORE-ARCH-4 动作执行与卡片生命周期契约的后置自检）：
#   回复里说了「已经做了」，这一轮的工具记录里却没有对应的成功调用 → 记一条结构化告警 unverified_completion_claim。
#   主动触达回合在安静时段 / 已经结束的事上照样挂了卡 → 记一条 unwarranted_proactive_card（Tier 3 出卡边界）。
#
# 红线（和 blocks/shared/action_policy.md 同一份口径）：
#   * 只告警：不改写模型输出、不删句、不拦执行、不在回复里加任何提示。告警只写进这一轮最后一条助手消息的 meta，
#     复盘 / 评测按记录读同一份事实（和 _keep_turn_end 的 end_reason 同一个位置、同一种写法）。
#   * 不写死用例关键词：词表在 policies/action_policy.toml，只放通用动作词；一次声称要「完成说法 + 对象」同句命中、
#     且前面没有口头否定才算，宁可漏报。
#   * 不暴露内部工具名：告警里的 expected 是工具 id，只进 meta 与日志，永远不进给用户看的正文。
#
# 为什么不再由模型自己核一遍就够：chat.vet 是模型自查（会漏、会被说服），这里是确定性对账——说的是哪一族事，
# 就在本轮 tool_calls 里找那一族的成功记录（带 job_id / stored 这类必备字段），找不到就是没有记录撑着。
from __future__ import annotations

import json
import re

from ..base import design
from ..store.db import now
from . import honest

WARNING = "unverified_completion_claim"
CARD_WARNING = "unwarranted_proactive_card"

# 动作族 → 算「做成了」的工具 id（工具登记名；旧别名一起认）+ 结果里必须出现的字段。
# tier 与 blocks/shared/action_policy.md 的分级表一致：1 = 低风险内部写入（直接做），2 = 高风险外部副作用（出卡等确认）。
FAMILIES: dict[str, dict] = {
    "schedule": {"tier": 1, "tools": ("cron.add", "cron.update"), "require": ("job_id",)},
    "todo": {"tier": 1, "tools": ("todo.write",), "require": ()},
    "goal": {"tier": 1, "tools": ("goal.create", "goal.update", "tracking.create", "tracking.update", "goal.loop_start"), "require": ()},
    # forget 排在 memory 前面：一句话里既有「清空」又有「记忆」时算遗忘（改不回来的那种，Tier 2），不算记下了一条
    "forget": {"tier": 2, "tools": ("forget.confirm",), "require": ()},
    "memory": {"tier": 1, "tools": ("memory.note",), "require": (), "true": ("stored",)},
    "send": {"tier": 2, "tools": ("message.use", "message.send", "mail.send", "mail.use", "feishu.send"), "require": ()},
}

_NEG = ("没", "未", "不", "别", "无", "not ", "n't")  # 口头否定：完成说法前面出现这些就不算「声称完成」
_NEG_BACK = 4  # 往前看几个字（「还没设好」「没有建好」「不用记了」）
_SENT = re.compile(r"[^。！？!?；;\n]+")


def lexicon() -> tuple[list[str], dict[str, list[str]]]:
    """(完成说法, {族: [对象词]})：全部来自 policies/action_policy.toml（包内默认 + 运行时覆盖）。"""
    p = design.policy("action_policy")
    done = [str(x).lower() for x in p.get("claim.done", []) or [] if str(x).strip()]
    objs = {fam: [str(x).lower() for x in p.get(f"claim.{fam}.object", []) or [] if str(x).strip()] for fam in FAMILIES}
    return done, objs


def _negated(low: str, at: int) -> bool:
    return any(t in low[max(0, at - _NEG_BACK):at] for t in _NEG)


def _markers(low: str, done: list[str]) -> list[str]:
    """这一句里没有否定掉的完成说法。"""
    out = []
    for m in done:
        i = low.find(m)
        while i >= 0:
            if not _negated(low, i):
                out.append(m)
                break
            i = low.find(m, i + 1)
    return out


def claims(text: str) -> list[dict]:
    """回复里「声称做成了某事」的句子，一条一族：{family, tier, marker, object, sentence}。
    同一句里完成说法与对象词同时出现才算；一句只认一个族（按 FAMILIES 的顺序取最具体的那个），一个族一轮只记一次。"""
    done, objs = lexicon()
    if not done:
        return []
    out: list[dict] = []
    seen: set[str] = set()
    for sent in _SENT.findall(text or ""):
        low = sent.lower()
        marks = _markers(low, done)
        if not marks:
            continue
        for fam, words in objs.items():
            if fam in seen:
                continue
            obj = next((w for w in words if w in low), "")
            if obj:
                seen.add(fam)
                out.append({"family": fam, "tier": int(FAMILIES[fam]["tier"]), "marker": marks[0], "object": obj, "sentence": sent.strip()[:120]})
                break
    return out


def _body(call: dict) -> dict:
    try:
        body = json.loads(str(call.get("content") or ""))
    except (TypeError, ValueError):
        return {}
    return body if isinstance(body, dict) else {}


def ok_calls(calls: list[dict]) -> list[dict]:
    """本轮成功、且结果里没有写着没做成的调用：{name, body}。成败只由 status + honest.call_failed 判（和 vet 同一处口径）。"""
    out = []
    for c in calls or ():
        if not isinstance(c, dict) or c.get("status") != "ok":
            continue
        if honest.call_failed(c):
            continue
        out.append({"name": str(c.get("name") or ""), "body": _body(c)})
    return out


def evidenced(family: str, calls: list[dict]) -> list[str]:
    """这一轮有哪些调用算这个族的证据（工具 id 列表）。带 require 的族要结果里有那个键（如 cron.add 的 job_id）。"""
    spec = FAMILIES[family]
    hits = []
    for c in ok_calls(calls):
        if c["name"] not in spec["tools"]:
            continue
        body = c["body"]
        if body.get("error"):
            continue
        if any((body.get(k) in (None, False, "")) for k in spec.get("require", ())):
            continue
        if any(body.get(k) is False for k in spec.get("true", ())):
            continue
        hits.append(c["name"])
    return hits


def card_due(*, hard_node: bool = False, blocked: bool = False, quiet: bool = False, dnd: bool = False, closed: bool = False) -> dict:
    """Tier 3 出卡边界：只回答「这一轮该不该给主动卡」，返回 {card, reason}。调用方按它记告警，不拿它当写期硬拦截。
    - 安静时段 / 免打扰：一律不出（reason=quiet）；已经结束的事（散会、已签收、已办完）：不出（reason=closed）。
    - 只有硬时间节点（hard_node）或等他拍板才能往下走的阻塞项（blocked）才出。
    - 其余（闲聊、情绪安抚、随口一提）：不出（reason=no_trigger）。"""
    if quiet or dnd:
        return {"card": False, "reason": "quiet"}
    if closed:
        return {"card": False, "reason": "closed"}
    if hard_node:
        return {"card": True, "reason": "hard_node"}
    if blocked:
        return {"card": True, "reason": "blocked_decision"}
    return {"card": False, "reason": "no_trigger"}


def check(state: dict, *, audience: str = "chat", hard_node: bool = False, blocked: bool = False,
          quiet: bool = False, dnd: bool = False, closed: bool = False) -> list[dict]:
    """这一轮的结构化告警（空 = 没有）。只读 state，不改任何东西：调用方决定记到哪。"""
    if str(state.get("status") or "") not in ("done", "max_steps"):
        return []  # 被停下 / 出错的回合本来就没说完，不按「声称完成」算
    calls = list(state.get("tool_calls") or ())
    text = "\n\n".join(t for _, t in (state.get("segments") or ()) if str(t or "").strip()) or str(state.get("text") or "")
    out: list[dict] = []
    for c in claims(text):
        if evidenced(c["family"], calls):
            continue
        out.append({"kind": WARNING, "tier": c["tier"], "family": c["family"], "claim": c["sentence"],
                    "matched": [c["marker"], c["object"]], "expected": list(FAMILIES[c["family"]]["tools"]),
                    "trace": {"calls": len(calls), "ok": len(ok_calls(calls))}, "at": now()})
    if audience == "delivery" and state.get("presentations"):
        due = card_due(hard_node=hard_node, blocked=blocked, quiet=quiet, dnd=dnd, closed=closed)
        # 只报代码握得住的确定性事实：安静时段、免打扰、已经结束。no_trigger 要判「这一轮到底有没有该说的事」，
        # 那份事实在后台的选材里（cand / opp），不在这一层——不拿它冒充结论，宁可少报（红线：宁可漏报，不要错报）。
        if due["reason"] in ("quiet", "closed"):
            out.append({"kind": CARD_WARNING, "tier": 3, "reason": due["reason"], "at": now()})
    return out
