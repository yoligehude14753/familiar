# 记忆证据链（bugs-0.3.9.3 MC1）：编造的结果进了长期记忆——主动推送那轮模型把字面量 `$(date)` 写进文件、读回 `$(date)`，
# 回复却说文件里是「Tue Nov 10 22:04:36 CST 2026」，同一轮又用 memory.note 把这句当事实记下（来源消息是隐藏的推送草稿，不是他的话），
# 整理时 judge 照样留下。这里按记录办事，不经模型：
#   每条记忆带依据类别 basis 与依据引用 evidence：
#     user      他自己的话（真实的、非隐藏的用户消息；quote 能在里面找到，或正文和他那几句高度重合）
#     tool      这一轮工具的真实输出（不含记忆、聊天记录这类回想出来的旧内容）撑得起正文 / quote
#     external  外部数据（摄取的观察、联网搜到的页面）
#     model     只有模型自己说的：只有 Familiar 自己答应的事（commitment）可以记，其余一律不记
#   quote 在他某句真实的话里找得到（去掉空白和标点后包含；「…」截断的各段按顺序都在）就算他的原话——正文里顺带提到 Familiar 在做什么也一样
#   （T3：「…票和住宿由 Familiar 在查」带着他的原话当 quote 被拒）。没给 quote、只靠正文和他的话字面重合时，正文说到 Familiar 做了什么、
#   结果是什么（「助手补跑了…」）不走这条，只看工具输出；这一轮事后被判编造时，这类说到 Familiar 的条目即使依据是他的话也一并撤回。
#   turn_ref = 派生自哪一轮（那轮输入消息 id）：某轮被判编造（agent 的引用 / 交付 / 结果核对拦下过）时，retract_turn 连带撤回这一轮派生的记忆；
#   撤回保留正文（status=retracted + prev_status），restore 可恢复；MEMORY.md / USER.md / 日记里对应的行同时删掉，不再被检索读回。
# 用法：note_evidence(app, ctx, text, quote, kind) → ({basis, evidence, turn_ref} 或 None, 诊断)；judge_note 是它取结果那一半；
#       被拒时诊断里带 why（self_claim / quote_not_found / no_turn_output）和候选原文 candidates（模型回填 quote 就能记对）；
#       judge_extracted(app, claim, src, item)；
#       retract_turn(app, turn_ref, reason)；retract(app, ids, reason)；restore(app, claim_id)；source_view(app, row)（记忆页的出处）。
from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ..base import design, jsonx
from ..store import tables as tb
from ..store.db import dumps, new_id, now
from ..store.events import MEMORY_UPDATED
from . import memory_commit as mc
from ..turn.honest import EVIDENCE_TOOLS, RECALL_PREFIX, _content

log = logging.getLogger("pam.memory_source")

if TYPE_CHECKING:
    from ..app import App
    from ..base.tool_api import ToolContext

BASIS = ("user", "tool", "external", "model")
SELF_KINDS = ("commitment",)  # Familiar 自己答应的事：依据就是它说过的话
EXTERNAL_PREFIX = ("web_", "web.", "search", "browser")
RETRACTED = "retracted"
_MARK = "outcome_unknown"  # 同 outcome.MARK：这一轮助手消息不给记忆整理看
_INPUT_SKIP = ('"runtime"', '"reaction_note"', '"compaction"')  # 轮中途插的隐藏提示、压缩摘要：不是一轮的输入
# 正文在说 Familiar 做了什么 / 结果怎样：他的原话撑不起这部分，要工具输出
_SELF = re.compile(r"助手|助理|Familiar|(?<![A-Za-z])mili(?![A-Za-z])|(?<![其])我(?:已|已经|帮|给|为|替|把|在|刚|补|改|做|写|发|查|跑|撤|打开|生成)|为(?:你|用户|他|她)|assistant|\bI (?:have|did|ran|wrote|made|sent|opened)", re.I)
_SUBJECT = re.compile(r"助手|助理|Familiar|(?<![A-Za-z])mili(?![A-Za-z])|用户|他|她|你|我|the user|user|assistant", re.I)
_PUNCT = re.compile(r"[\s\W_]+", re.U)
_WIRE_HEAD = re.compile(r"^\[u[0-9a-f]{6}\]\s*(?:\[[^\]]+\]\s*)?\n")  # 发给模型时加的 [u……] [时间] 头（库里正文没有）


# ---------- 状态机（块 3）：memory_claims.status 的唯一迁移入口 ----------
# 修复前：7 处 INSERT 各给初值、十几处 UPDATE 各拼各的 WHERE——memory.note 那条（旧 memory.py:1224）没有状态前置条件，
# 撞上「他刚在记忆页撤回」就把 retracted 翻回 accepted + explicit=1（C3-03：撤回等于没撤，而且他撤不了第二次）。
# 现在：状态集合与合法转移只写在这里一张表里；任何改 status 的地方都调 transition() / transition_many()。
#   - retracted / forgotten 是终点：只有 restore()（via=RESTORE_VIA）能把它们带回活跃态，别的路径调 transition 一律不改；
#   - superseded 回到活跃态只有一条合法路径：撤回它自己那条后继（via=REVIVE_VIA），且要过取代链的「没有活跃后继」检查（见 retract）。
STATUSES = ("pending", "accepted", "queued", "retry", "stuck", "kept", "demoted", "superseded", "retracted", "dropped", "expired", "forgotten")
OPEN_STATUSES = ("pending", "accepted", "queued", "retry")  # 还没并进 MEMORY.md / USER.md 的
REMEMBERED_STATUSES = ("kept", "demoted")  # 在常用页 / 只在条目库
ACTIVE_STATUSES = OPEN_STATUSES + ("stuck",) + REMEMBERED_STATUSES  # 同 memory.ACTIVE（有效记忆）
TERMINAL_STATUSES = ("retracted", "forgotten")  # 终点：只允许 restore() 显式恢复
RESTORE_VIA = "restore"
REVIVE_VIA = "retract.revive"

_LEGAL_ACTIVE_OUT = frozenset({"stuck", "kept", "demoted", "superseded", "dropped", "expired"} | set(TERMINAL_STATUSES))
LEGAL_TRANSITIONS: dict[str, frozenset[str]] = {
    "pending": frozenset(_LEGAL_ACTIVE_OUT | {"accepted", "queued", "retry"}),
    "accepted": frozenset(_LEGAL_ACTIVE_OUT | {"queued", "retry"}),
    "queued": frozenset(_LEGAL_ACTIVE_OUT | {"retry"}),
    "retry": frozenset(_LEGAL_ACTIVE_OUT | {"queued"}),
    "stuck": frozenset(_LEGAL_ACTIVE_OUT | {"pending", "queued"}),
    "kept": frozenset(_LEGAL_ACTIVE_OUT - {"kept"} | {"demoted"}),
    "demoted": frozenset(_LEGAL_ACTIVE_OUT | {"queued"}),
    "superseded": frozenset({"accepted", "queued", "expired", "dropped"} | set(TERMINAL_STATUSES)),  # 回到活跃只许经 REVIVE_VIA
    "dropped": frozenset({"expired"} | set(TERMINAL_STATUSES)),
    "expired": frozenset(TERMINAL_STATUSES),
    "retracted": frozenset({"forgotten"}),  # + restore()（via=RESTORE_VIA）
    "forgotten": frozenset(),
}
assert set(LEGAL_TRANSITIONS) == set(STATUSES)


def _may(cur: str, to: str, via: str, frm: tuple[str, ...] | None) -> bool:
    """这次迁移合不合法：终点单向 + superseded 只经 revive 回来 + 合法转移表，三条一起看。"""
    if cur == "active":  # 历史遗留词（老库 / 老导入行）：等价于 accepted，只用于照旧读，新增写入不再产生
        cur = "accepted"
    if cur == to:  # 幂等（重复遗忘 / 重复标取代）：不改状态，允许顺带改别的列
        return True
    if frm is not None and cur not in frm:  # 调用方给的前态约束（「这期间被他删掉、忘掉的不改回来」）
        return False
    if cur in TERMINAL_STATUSES:  # 撤回 / 忘掉是终点：只有 restore() 能把它们带回活跃态；终点之间（含 superseded）不再参与检索，放行
        return to not in ACTIVE_STATUSES or via == RESTORE_VIA
    if cur == "superseded" and to in ACTIVE_STATUSES and via != REVIVE_VIA:  # 取代链：只由撤回后代的那条路径翻回
        return False
    return to in LEGAL_TRANSITIONS.get(cur, frozenset())


def _status_of(db, c, claim_id: str) -> str | None:
    sql, args = "SELECT status FROM memory_claims WHERE claim_id=?", (claim_id,)
    r = c.execute(sql, args).fetchone() if c is not None else db.one(sql, args)
    if not r:
        return None
    return r["status"] if hasattr(r, "keys") else r[0]


def _sets_sql(cols: dict) -> tuple[str, tuple]:
    ks = _cols(cols) if cols else []
    return ", ".join(["status=?"] + [f"{k}=?" for k in ks]), tuple(cols.values())


def transition(db, claim_id: str, to: str, *, c=None, frm: tuple[str, ...] | None = None, via: str = "", **cols) -> int:
    """改一条 claim 的状态（唯一入口）。返回改到的行数；0 = 没改（不在合法转移里 / 前态不对 / 行不在）。
    frm：允许的当前状态（不给就看合法转移表）。via：调用路径（restore / retract.revive 是两条特权路径）。
    其余关键字列跟着一起写（prev_status、retracted_at、last_error、merged_at …），和状态在同一个 UPDATE 里，
    状态条件写在 WHERE 上（CAS），所以两条线程同时改同一条时后到的那条不会盖掉先到的。"""
    if to not in STATUSES:
        raise ValueError(f"未知状态 {to!r}（mem/memory_source.py 的 STATUSES）")
    if "status" in cols:
        raise ValueError("status 由 transition 自己写，别放进 cols")
    sql_tail, args_extra = _sets_sql(cols)

    def run(cx) -> int:
        cur = _status_of(db, cx, claim_id)
        if cur is None:
            return 0
        if not _may(cur, to, via, frm):
            if frm is None or cur in frm:  # 前态过滤命中（「这期间被他删掉 / 忘掉的不改回来」）是正常分支，不吵；前态放行却仍不合法才是异常
                log.warning("记忆状态迁移不合法：%s %s → %s（via=%s），没改", claim_id, cur, to, via or "-")
            return 0
        return int(cx.execute(f"UPDATE memory_claims SET {sql_tail} WHERE claim_id=? AND status=?",
                              (to, *args_extra, claim_id, cur)).rowcount)

    if c is not None:
        return run(c)
    with db.write() as cx:
        return run(cx)


def transition_many(db, claim_ids, to: str, *, c=None, frm: tuple[str, ...] | None = None, via: str = "", **cols) -> int:
    """一批 claim 改成同一个状态（唯一入口）：不合法的那几条原地不动，其余照改。返回改到的行数。"""
    ids = list(dict.fromkeys(x for x in claim_ids or () if x))
    if not ids:
        return 0
    if to not in STATUSES:
        raise ValueError(f"未知状态 {to!r}（mem/memory_source.py 的 STATUSES）")
    sql_tail, args_extra = _sets_sql(cols)

    def run(cx) -> int:
        rows = cx.execute(f"SELECT claim_id, status FROM memory_claims WHERE claim_id IN ({','.join('?' * len(ids))})", tuple(ids)).fetchall()
        n = 0
        for r in rows:
            cid, cur = (r["claim_id"], r["status"]) if hasattr(r, "keys") else (r[0], r[1])
            if not _may(cur, to, via, frm):
                continue
            n += int(cx.execute(f"UPDATE memory_claims SET {sql_tail} WHERE claim_id=? AND status=?",
                                (to, *args_extra, cid, cur)).rowcount)
        return n

    if c is not None:
        return run(c)
    with db.write() as cx:
        return run(cx)


def pol(key: str, default):
    return design.policy("memory").get(key, default)


def _meta(m: Any) -> dict:
    if isinstance(m, dict):
        return m
    try:
        return json.loads(m or "{}") or {}
    except ValueError:
        return {}


def real_user(row: dict) -> bool:
    """他自己发的消息：role=user、不是隐藏的（主动推送草稿、后台交回、运行时提示都是隐藏的）。"""
    return row.get("role") == "user" and not _meta(row.get("meta")).get("hidden")


def _n(s: str) -> str:
    return re.sub(r"\s+", "", s or "").lower()


def strip_entry(line: str) -> str:
    """条目行 / claim 正文比较用：去列表符号、[kind]、出处括号、句末标点。"""
    from .memory import strip_markers

    return re.sub(r"[。.！!；;]+$", "", strip_markers(re.sub(r"^\s*[-*+]\s+", "", line or "")).strip())


def _key(s: str) -> str:
    """比 quote 用：去掉空白和标点、不分大小写。"""
    return _PUNCT.sub("", s or "").lower()


def quoted_in(quote: str, content: str) -> bool:
    """quote 是不是 content 里的原话：去掉空白和标点后包含；quote 中间用「…」/「...」截断的，各段按顺序都在。空的、只有标点的不算。"""
    parts = [k for k in (_key(p) for p in re.split(r"…+|\.{3,}", quote or "")) if k]
    body, at = _key(content), 0
    for k in parts:
        at = body.find(k, at)
        if at < 0:
            return False
        at += len(k)
    return bool(parts)


def _grams(s: str) -> set[str]:
    t = _PUNCT.sub("", _SUBJECT.sub("", (s or "").lower()))
    return {t[i:i + 2] for i in range(len(t) - 1)} if len(t) > 1 else ({t} if t else set())


def _nums(s: str) -> set[str]:
    return {x for x in re.findall(r"\d+", s or "") if len(x) >= 2}


def supported(text: str, pool: str, thr: float | None = None) -> bool:
    """正文 / quote 被 pool 撑得起：引的数字（时间、大小、个数）都在 pool 里，且字面二元组包含度 ≥ evidence.overlap。"""
    if not (text or "").strip() or not (pool or "").strip():
        return False
    if _n(text) in _n(pool):
        return True
    if not _nums(text) <= _nums(pool):
        return False  # 编出来的数字最常见（N1 的时间戳）
    g = _grams(text)
    if not g:
        return False
    have = _grams(pool)
    return len(g & have) / len(g) >= (pol("evidence.overlap", 0.5) if thr is None else thr)


def _kind_of_tool(name: str) -> str:
    return "external" if str(name or "").startswith(EXTERNAL_PREFIX) else "tool"


def calls_pool(calls: list[dict]) -> tuple[str, list[dict]]:
    """本轮成功的工具调用（不含记忆、聊天记录这类回想）：(结果和读写参数的全部文字, 依据引用)。"""
    pieces, refs = [], []
    for c in calls or []:
        name = str(c.get("name") or "")
        if c.get("status") != "ok" or name.startswith(RECALL_PREFIX):
            continue
        got = _content(c)
        a = c.get("args") or {}
        if name in EVIDENCE_TOOLS:
            got += [str(a[k]) for k in ("command", "content", "new_string", "text") if a.get(k)]
        got = [g for g in got if str(g).strip()]
        if got:
            pieces += got
            refs.append({"kind": _kind_of_tool(name), "tool": name, "call_id": c.get("id")})
    return "\n".join(pieces), refs


# ---------- 一轮的范围（库里的消息）----------
def _is_input(row: dict) -> bool:
    return row.get("role") == "user" and not any(k in (row.get("meta") or "") for k in _INPUT_SKIP)


def turn_input(app: "App", message_id: str) -> dict | None:
    """这条消息属于哪一轮：用户消息本身就是输入；助手 / 工具消息取 reply_to，没有就往前找最近一条输入（不含轮中途的隐藏提示）。"""
    m = app.db.one("SELECT * FROM messages WHERE message_id=?", (message_id,))
    if not m:
        return None
    if _is_input(m):
        return m
    if m.get("reply_to"):
        r = app.db.one("SELECT * FROM messages WHERE message_id=?", (m["reply_to"],))
        if r:
            return r
    for r in app.db.all("SELECT * FROM messages WHERE session_id=? AND created_at<=? AND role='user' ORDER BY created_at DESC LIMIT 40",
                        (m["session_id"], m["created_at"])):
        if _is_input(r):
            return r
    return None


def turn_rows(app: "App", input_id: str) -> list[dict]:
    """一轮的全部消息：输入那条起，到同一会话下一条输入之前。"""
    inp = app.db.one("SELECT * FROM messages WHERE message_id=?", (input_id,))
    if not inp:
        return []
    rows = app.db.all("SELECT * FROM messages WHERE session_id=? AND created_at>=? ORDER BY created_at LIMIT 400", (inp["session_id"], inp["created_at"]))
    out = []
    for r in rows:
        if out and _is_input(r):
            break
        out.append(r)
    return out


def turn_pool(app: "App", input_id: str) -> tuple[str, list[dict], bool]:
    """库里一轮的工具证据：(文字, 依据引用, 这一轮是否被判过对不上)。"""
    rows = turn_rows(app, input_id)
    guarded = any(r["role"] == "assistant" and _MARK in (r.get("meta") or "") for r in rows)
    names: dict[str, tuple[str, dict]] = {}
    for r in rows:
        if r["role"] == "assistant" and r.get("tool_calls"):
            for tc in json.loads(r["tool_calls"] or "[]"):
                fn = tc.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}") or {}
                except ValueError:
                    args = {}
                names[tc.get("id") or ""] = (fn.get("name") or "", args if isinstance(args, dict) else {})
    calls = []
    for r in rows:
        if r["role"] != "tool":
            continue
        _, args = names.get(r.get("tool_call_id") or "", ("", {}))
        calls.append({"id": r.get("tool_call_id"), "name": r.get("name") or "", "args": args, "content": r["content"],
                      "status": _meta(r.get("meta")).get("status", "ok"), "message_id": r["message_id"]})
    pool, refs = calls_pool(calls)
    by_call = {c["id"]: c["message_id"] for c in calls}
    for x in refs:
        x["message_id"] = by_call.get(x.pop("call_id", None))
    return pool, refs, guarded


def _user_rows(app: "App", session_id: str | None) -> list[dict]:
    if not session_id:
        return []
    # 隐藏的（后台交回、运行时提示、推送草稿）在库里就排掉：浏览器任务多的会话里它们会把他真正说的那几句挤出 LIMIT
    rows = app.db.all("SELECT message_id, role, content, meta, created_at FROM messages WHERE session_id=? AND role='user' AND content!=''"
                      f" AND COALESCE({jsonx.sql_meta('meta', '$.hidden')},0)=0"
                      " ORDER BY created_at DESC LIMIT ?", (session_id, pol("evidence.user_scan", 40)))
    from ..guard.safety import without_external

    return [{**r, "content": without_external(r["content"])} for r in rows if real_user(r)]


def _find_user(rows: list[dict], quote: str, text: str) -> dict | None:
    """给了 quote 就只认 quote 出现在他的某句话里（quoted_in；引的是工具输出时不能靠字面重合蹭成他的话）；
    没给 quote 才看正文和他最近几句的重合度——正文在说 Familiar 的结果时这条不走（他的话撑不起 Familiar 的结果）。"""
    if (quote or "").strip():
        # 本地模型常把 Core 在 wire 上加的 [u……] [时间] 头一起抄进 quote；那是展示装饰，不是他的话。
        raw = _WIRE_HEAD.sub("", quote, count=1)
        return next((r for r in rows if quoted_in(raw, r["content"])), None)
    if _SELF.search(text or ""):
        return None
    for r in rows[: pol("evidence.user_recent", 6)]:
        if supported(text, r["content"]):
            return r
    return None


# ---------- 判依据 ----------
_SENT = re.compile(r"[。！？!?；;\n]+")


def _why_not(quote: str, text: str, calls_text: str) -> str:
    """没记成的原因（给模型看的稳定码 self_claim / quote_not_found / no_turn_output）：
    他不然就是没给原话、正文又在说 Familiar 做了什么（self_claim），不然就是给的 quote 在他与工具输出里都找不到
    （编的、只抄了一半、只抄了标点：quote_not_found），剩下的是这一轮确实没有能撑起它的输出。"""
    if (quote or "").strip():
        return "quote_not_found"
    return "self_claim" if _SELF.search(text or "") else "no_turn_output"


_FIGURE = re.compile(r"\d[\d,，]*\d|\d{2,}")


def _figures(s: str) -> set[str]:
    """句子里的数字（去掉千分位）：3,500 与 3500 是同一个数。只给候选挑句子用，判定（supported / _nums）一个字不改。"""
    return {re.sub(r"[,，]", "", m.group(0)) for m in _FIGURE.finditer(s or "")}


def _span(content: str, text: str, span_max: int = 60) -> str:
    """他某句话里最能撑起 text 的那一段：按句切，挑和正文二元组重合最多、且数字都在的那句；太长就在数字附近取 span_max 字。
    只取原文片段，不改写——模型拿它当 quote 原样回填，下次判定就是 user 依据。"""
    want_g, want_n = _grams(text), _figures(text)
    best, best_key = "", (0, -1.0)
    for sent in (s.strip() for s in _SENT.split(content or "")):
        if not sent:
            continue
        g, n = _grams(sent), _figures(sent)
        if not g:
            continue
        score = len(want_g & g) / max(1, len(want_g))
        hits = len(want_n & n)
        if want_n and hits == 0:
            continue  # 正文里的数字（时间、金额）一个都不在：这句撑不起它，编数字是最常见的失真
        if (hits, score) > best_key:
            best, best_key = sent, (hits, score)
    if not best or best_key[1] <= 0:
        return ""
    if len(best) <= span_max:
        return best
    at = min((best.find(x) for x in sorted(want_n) if best.find(x) >= 0), default=0)
    start = max(0, min(at - span_max // 3, len(best) - span_max))
    return best[start:start + span_max].strip()


def _quote_candidates(text: str, rows: list[dict], limit: int = 2) -> list[dict]:
    """他最近几句里能当 quote 的原文片段（≤60 字，带数字校验）：被拒时递给模型，一次重试就能记对。
    判定一个字不改——真正该拒的（编的 quote、只有标点）仍然拒，这里只是把「哪句能当依据」也交出去。"""
    out: list[dict] = []
    for r in rows[: pol("evidence.user_recent", 6)]:
        span = _span(r["content"], text)
        if span and all(span != x["span"] for x in out):
            out.append({"message_id": r["message_id"], "span": span, "chars": len(span)})
        if len(out) >= limit:
            break
    return out


def note_evidence(app: "App", ctx: "ToolContext", text: str, quote: str, kind: str) -> tuple[dict | None, dict]:
    """模型在对话里记一笔（memory.note）的依据诊断：返回 (src, diag)。
    src = {basis, evidence, turn_ref}，和旧 judge_note 一样；src 为 None 时 diag 说明为什么
    （code=no_evidence、why=self_claim|quote_not_found|no_turn_output）并给出他能直接回填的原文候选 candidates。
    判定规则一个字不改，多出来的只是「哪句原文能撑起这条」——旧实现只说「他没这么说过」，模型无从改对。"""
    turn_ref = ctx.turn.get("input_id")
    calls_text, refs = calls_pool(ctx.turn.get("calls") or [])
    rows = _user_rows(app, ctx.session_id)
    hit = _find_user(rows, quote, text)
    if hit:
        return {"basis": "user", "evidence": [{"kind": "user", "message_id": hit["message_id"], **({"quote": quote} if quote else {})}], "turn_ref": turn_ref}, {}
    if calls_text:
        users = "\n".join(r["content"] for r in rows[: pol("evidence.user_recent", 6)])
        if (quote and _n(quote) in _n(calls_text)) or supported(text, calls_text + "\n" + users):
            basis = "external" if refs and all(x["kind"] == "external" for x in refs) else "tool"
            return {"basis": basis, "evidence": refs[-pol("evidence.max_refs", 6):], "turn_ref": turn_ref}, {}
    if kind in SELF_KINDS:
        return {"basis": "model", "evidence": [{"kind": "self", **({"message_id": turn_ref} if turn_ref else {})}], "turn_ref": turn_ref}, {}
    return None, {"code": "no_evidence", "why": _why_not(quote, text, calls_text), "candidates": _quote_candidates(text, rows)}


def judge_note(app: "App", ctx: "ToolContext", text: str, quote: str, kind: str) -> dict | None:
    """模型在对话里记一笔（memory.note）：返回 {basis, evidence, turn_ref}；None = 只有模型自己的说法，不记。
    他的原话（本会话最近的真实用户消息）→ user；本轮工具真实输出 → tool / external；Familiar 自己答应的事 → model；其余不记。
    只是 note_evidence 的取结果那一半：要「为什么没记 / 哪句原文能用」用 note_evidence。"""
    return note_evidence(app, ctx, text, quote, kind)[0]


def judge_extracted(app: "App", claim: dict, src: dict, item: bool = False) -> dict | None:
    """整理时抽出的一条（来源 mN / nN 已由调用方核过存在、quote 在原文里）：同上，按来源消息所在那一轮的记录判。"""
    text, quote = claim.get("text") or "", claim.get("quote") or ""
    if item:
        ext = ":" in str(src.get("source") or "")
        return {"basis": "external" if ext else "user", "evidence": [{"kind": "external" if ext else "user", "item": src.get("item_id"),
                                                                     **({"source_ref": src["source_ref"]} if src.get("source_ref") else {})}], "turn_ref": None}
    mid = src.get("message_id")
    inp = turn_input(app, mid) if mid else None
    turn_ref = inp["message_id"] if inp else mid
    if src.get("role") == "user" and not _SELF.search(text):
        return {"basis": "user", "evidence": [{"kind": "user", "message_id": mid, **({"quote": quote} if quote else {})}], "turn_ref": turn_ref}
    pool, refs, guarded = turn_pool(app, turn_ref) if turn_ref else ("", [], False)
    if guarded:
        return None
    users = src["content"] if src.get("role") == "user" else (inp["content"] if inp and real_user(inp) else "")
    claim_txt = quote if src.get("role") == "assistant" and quote else text
    if pool and supported(claim_txt, pool + "\n" + users) and supported(text, pool + "\n" + users, pol("evidence.text_overlap", 0.35)):
        basis = "external" if refs and all(x["kind"] == "external" for x in refs) else "tool"
        return {"basis": basis, "evidence": refs[-pol("evidence.max_refs", 6):], "turn_ref": turn_ref}
    if claim.get("kind") in SELF_KINDS:
        return {"basis": "model", "evidence": [{"kind": "self", "message_id": mid}], "turn_ref": turn_ref}
    return None


def infer_basis(app: "App", row: dict) -> str:
    """旧数据（basis 为空）：按来源推断。他明说的 / 记忆页亲手改的 = user；摄取的 = external；来源是助手消息、隐藏的推送草稿，
    或者来源是他的话但正文在说 Familiar 的结果 = model（记忆页标「未证实」）；找不到来源消息 = 空（不标）。"""
    if row.get("basis"):
        return row["basis"]
    if row.get("explicit") or row.get("run_id") == "memory_page":
        return "user"
    if row.get("origin"):
        return "external"
    mid = row.get("source_message_id")
    m = app.db.one("SELECT role, meta FROM messages WHERE message_id=?", (mid,)) if mid else None
    if not m:
        return ""
    if real_user(m) and not _SELF.search(row.get("text") or ""):
        return "user"
    return "model"


# ---------- 撤回 / 恢复 ----------
def derived(app: "App", turn_ref: str, keep_user: bool = True) -> list[str]:
    """从这一轮派生的记忆：turn_ref 是这一轮，或来源消息落在这一轮里。keep_user：他自己的话（basis=user）不算派生，照留；
    正文说到 Familiar 做了什么的除外——这一轮被判编造时，他的原话撑不起那部分。"""
    ids = [r["message_id"] for r in turn_rows(app, turn_ref)] or [turn_ref]
    rows = app.db.all(f"SELECT * FROM memory_claims WHERE status NOT IN ('forgotten', '{RETRACTED}') AND text!=''"
                      f" AND (turn_ref=? OR source_message_id IN ({','.join('?' * len(ids))}))", (turn_ref, *ids))
    return [r["claim_id"] for r in rows if not (keep_user and infer_basis(app, r) == "user" and not _SELF.search(r.get("text") or ""))]


def _scrub(app: "App", texts: list[str]) -> set[str]:
    """MEMORY.md / USER.md 里对应的行、日记里同一句：删掉（检索不再读回）。返回改过的文件。
    撤回是自动的，比手动删除严：每条只删字面相同的行；没有就只删最像的那一行（重合度 ≥ retract.overlap）。「他的猫叫团子」不能跟着「他的猫叫二饼」一起删。"""
    from ..base.textsim import overlap

    thr = pol("retract.overlap", 0.8)
    touched: set[str] = set()
    by: dict[str, set[int]] = {}
    lines = [(rel, i, strip_entry(ln)) for rel in ("MEMORY.md", "USER.md") for i, ln in enumerate(app.ws.read(rel).splitlines(), 1)
             if ln.strip() and not ln.lstrip().startswith(("#", "<!--"))]
    for t in texts:
        key = _n(strip_entry(t))
        same = [(rel, i) for rel, i, s in lines if _n(s) == key]
        if not same:
            score, best = max(((overlap(t, s), (rel, i)) for rel, i, s in lines), default=(0.0, None))
            same = [best] if best and score >= thr else []
        for rel, i in same:
            by.setdefault(rel, set()).add(i)
    for rel, nums in by.items():
        app.forget._scrub_file(rel, nums)
        touched.add(rel)
    d = app.ws.root / "memory"
    for p in sorted(d.glob("????-??-??.md")) if d.exists() else []:
        rd = f"memory/{p.name}"
        nums = {i for i, ln in enumerate(app.ws.read(rd).splitlines(), 1)
                if ln.startswith("- ") and any(_n(t) in _n(ln) or overlap(ln[2:], t) >= thr for t in texts)}
        if nums:
            app.forget._scrub_file(rd, nums)
    return touched


def _has_active_successor(db, c, claim_id: str) -> bool:
    """这条 claim 之后（任何跳）还有没有一条有效记忆取代它：A←B←C 时撤 B，A 仍被 C 取代着——
    修复前只看直接后继（B 已撤回就算没人取代 A），于是 A 被翻回 active，跟 C 同时有效（C3-04）。
    这里顺着取代链往上走到底（递归 CTE），链上任意一条仍是 ACTIVE 就算有活跃后继。"""
    sql = ("WITH RECURSIVE up(id) AS ("
           " SELECT claim_id FROM memory_claims WHERE supersedes_claim_id=?"
           " UNION SELECT m.claim_id FROM memory_claims m JOIN up ON m.supersedes_claim_id=up.id)"
           f" SELECT 1 AS x FROM memory_claims WHERE claim_id IN (SELECT id FROM up) AND status IN ({','.join('?' * len(ACTIVE_STATUSES))}) LIMIT 1")
    return c.execute(sql, (claim_id, *ACTIVE_STATUSES)).fetchone() is not None


def revive_predecessor(db, claim_id: str, c=None) -> int:
    """撤回之后把它取代过的旧条翻回待并入——只在「这条旧条之后没有任何跳的有效记忆取代它」时才翻。
    返回改到的行数（0 = 没翻：还被人取代着 / 本来就不是 superseded / 行不在）。"""
    def run(cx) -> int:
        if _has_active_successor(db, cx, claim_id):
            return 0
        row = cx.execute("SELECT explicit FROM memory_claims WHERE claim_id=? AND status='superseded'", (claim_id,)).fetchone()
        if row is None:
            return 0
        explicit = row["explicit"] if hasattr(row, "keys") else row[0]
        return transition(db, claim_id, "accepted" if explicit else "queued", c=cx, frm=("superseded",), via=REVIVE_VIA)

    if c is not None:
        return run(c)
    with db.write() as cx:
        return run(cx)


def retract(app: "App", ids: list[str], reason: str, revive: bool = True) -> int:
    """撤回：status=retracted（正文保留，可恢复）；它取代过的旧条在「没人再取代它」时恢复成待并入（revive=False 时不恢复）；
    文件与日记里对应的行删掉。返回撤回条数。状态迁移一律走 transition（retracted 是终点，别的路径改不回来）。"""
    ids = list(dict.fromkeys(i for i in ids if i))
    if not ids:
        return 0
    rows = app.db.all(f"SELECT * FROM memory_claims WHERE claim_id IN ({','.join('?' * len(ids))}) AND status NOT IN ('forgotten', '{RETRACTED}')", tuple(ids))
    if not rows:
        return 0
    t = now()
    with app.db.write() as c:
        for r in rows:
            transition(app.db, r["claim_id"], RETRACTED, c=c, via="retract",
                       prev_status=r["status"], retracted_at=t, retract_reason=reason)
            sup = r.get("supersedes_claim_id")
            if revive and sup and sup not in ids:
                revive_predecessor(app.db, sup, c=c)  # 撤回后把被它取代的旧条翻回来（唯一入口：有活着的后继就不翻）
    with mc.batch(app) as ver:  # 条目页和日记好几天的行一起删：一段攒完按字节记一版，段外不读盘
        touched = _scrub(app, [r["text"] for r in rows if r["text"]])
        _done(app, touched, {"retracted": len(rows), "reason": reason}, ver)
    return len(rows)


CLOSED = "closed"  # retract_reason：他说这件事不用再记着了（记忆页「不用记着了」、聊天里 memory.close）


def close(app: "App", ids: list[str]) -> int:
    """不用再记着了：这件事了结了、他不要了。和撤回同一套存法（正文留着、30 天内能在「已撤回」里恢复、文件和日记里对应的行删掉），
    但不把它取代过的旧条翻回来——事情是了结了，不是记错了。和忘掉不同：不进遗忘围栏、不记纠正，以后他再说起照常能记。返回关掉的条数。"""
    return retract(app, ids, CLOSED, revive=False)


def retract_turn(app: "App", turn_ref: str | None, reason: str) -> int:
    """这一轮被判编造 / 结果对不上：这一轮的助手消息不给整理看，从这一轮派生的记忆（他自己的话除外）撤回。"""
    if not turn_ref:
        return 0
    ids = [r["message_id"] for r in turn_rows(app, turn_ref) if r["role"] == "assistant"]
    if ids:
        app.session_store.message_meta_set(ids, {_MARK: 1})
    return retract(app, derived(app, turn_ref), reason)


def _file_row(app: "App", target: str, text: str) -> bool:
    """这条记忆的那一行现在还在不在它该在的文件里（MEMORY.md / USER.md）。恢复时用来判分层是否还对得上。"""
    rel = "USER.md" if target == "user" else "MEMORY.md"
    want = _n(strip_entry(text or ""))
    if not want:
        return False
    thr = pol("retract.overlap", 0.8)
    from ..base.textsim import overlap

    for ln in app.ws.read(rel).splitlines():
        s = strip_entry(ln)
        if not s.strip() or ln.lstrip().startswith(("#", "<!--")):
            continue
        if _n(s) == want or overlap(s, text) >= thr:
            return True
    return False


def restore(app: "App", claim_id: str) -> dict:
    """恢复撤回的一条：恢复到撤回前那个状态，但分层必须和文件对得上（C3-10）——
    撤回时记下的前态是 kept（文件里那行已删），恢复后不能还自称 kept：转 queued 并清掉 merged_at，让下一轮整理重新并一次；
    文件里那行还在（那次没删成）就照原样回 kept。原来就不在常用页的按原状态回（stuck / demoted / pending …）。"""
    r = app.db.one("SELECT * FROM memory_claims WHERE claim_id=?", (claim_id,))
    if not r or r["status"] != RETRACTED:
        raise KeyError(claim_id)
    prev = r.get("prev_status") or "queued"
    status = prev if prev in ACTIVE_STATUSES else "queued"
    in_file = status == "kept" and _file_row(app, r.get("target") or "memory", r.get("text") or "")
    merged_at = r.get("merged_at")
    if status == "kept" and not in_file:  # kept 的含义是「文件里有这一行」：撤回时删掉了就不能自称 kept，回待并入重新并一次
        status, merged_at = "queued", None
    elif status in OPEN_STATUSES or status == "stuck":  # 没并进文件的：merged_at 不能留着（「待并入」和「曾并入」不能同时真）
        merged_at = None
    with app.db.write() as c:
        transition(app.db, claim_id, status, c=c, via=RESTORE_VIA, frm=(RETRACTED,),
                   prev_status=None, retracted_at=None, retract_reason=None, basis=r.get("basis") or "user", retries=0, merged_at=merged_at)
    _done(app, set(), {"restored": claim_id})
    return {"claim_id": claim_id, "status": status, "in_file": in_file}


def _done(app: "App", touched: set[str], payload: dict, ver: "mc.Batch | None" = None) -> None:
    from .memory_files import files_changed

    if ver is not None:  # 和这一笔删掉的行凑一版（按字节，段外不读盘）
        ver.record("memory: retract")
    else:  # 只改了库、没动文件（恢复撤回 / 单条恢复）：没有正文要记，仍按老路记一版（没有改动时 git 那边什么都没有）
        app.ws.commit("memory: retract").result()
    app.memory.reindex()
    for rel in sorted(touched):
        files_changed(app, rel)
    app.bus.emit(MEMORY_UPDATED, payload)


# ---------- 整批丢弃「待整理」里某一类来源的条目 ----------
def discard_stuck(app: "App", origin: str, apply: bool = False, diary: bool = False) -> dict:
    """「待整理」里某一类来源（origin 冒号前的大类，如 agent_runtime）的条目整批丢弃：一次读进来的大批旧材料里没并进记忆页、他也不要了的那些。
    只把这些条目自己标成 dropped（正文留着；不再被检索读回、不上记忆页）。和忘掉、撤回不同：不进遗忘围栏、不记纠正（同样的事以后照常能记）、
    不连带别的条目、不恢复它取代过的旧条、不动 MEMORY.md / USER.md。动手前把这些行原样存一份到 <data_dir>/backups/（只有本人可读）。
    diary=True：当初记下这些条目时写进日记的那一行也删掉（只删整行就是那条条目的行，同一句话别的条目还记着的不删），删之前同样留底；默认不动日记。
    丢弃过的那批后来再带 diary 跑一次，也能把它们的日记行补删掉。
    apply=False 只数不改。可以重复跑：丢弃过的不再匹配，没有可丢、可删的不写留底。调用方先拿 memory_guard.hold（命令行：pam memory discard-stuck）。"""
    kind = origin.strip().rstrip(":")
    if not kind:
        raise ValueError("origin 不能为空")
    pre = kind + ":"
    mine = "(origin=? OR substr(origin, 1, ?)=?)"
    rows = app.db.all(f"SELECT * FROM memory_claims WHERE status='stuck' AND {mine} ORDER BY created_at, rowid", (kind, len(pre), pre))
    total = app.db.one("SELECT COUNT(*) AS n FROM memory_claims WHERE status='stuck'")["n"]
    out = {"origin": kind, "matched": len(rows), "stuck": total, "discarded": 0, "backup": ""}
    hits: dict[str, dict[int, str]] = {}
    if diary:  # 这次要丢的，加上以前用这个入口丢掉的同一类
        gone = rows + app.db.all(f"SELECT * FROM memory_claims WHERE status='dropped' AND prev_status='stuck' AND {mine}", (kind, len(pre), pre))
        hits = _diary_lines(app, gone)
        out |= {"diary_lines": sum(len(v) for v in hits.values()), "diary_removed": 0, "diary_backup": ""}
    if not apply or not (rows or hits):
        return out
    d = app.cfg.data_dir / "backups"
    d.mkdir(parents=True, exist_ok=True)
    stem = f"memory_stuck_{re.sub(r'[^A-Za-z0-9._-]', '_', kind)}_{time.strftime('%Y%m%d-%H%M%S')}"

    def keep(name: str, items: list[dict]) -> str:
        with os.fdopen(os.open(d / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
            f.writelines(dumps(x) + "\n" for x in items)
        return str(d / name)

    if rows:
        out["backup"] = keep(f"{stem}.jsonl", [dict(r) for r in rows])
        with app.db.write() as c:  # 状态走迁移机（stuck → dropped），前态一起记
            n = sum(transition(app.db, r["claim_id"], "dropped", c=c, frm=("stuck",), via="discard_stuck", prev_status="stuck") for r in rows)
        out |= {"discarded": n, "stuck": total - n}
    if hits:
        out["diary_backup"] = keep(f"{stem}_diary.jsonl", [{"file": rel, "line": i, "text": ln} for rel, nums in hits.items() for i, ln in nums.items()])
        intents = []
        for rel, nums in hits.items():
            want = {i: ln for i, ln in nums.items()}  # 段内按原文核行号（清单是锁外算的，行号挪过就不删）

            def drop(latest: str, want=want) -> str:
                lines = latest.splitlines()
                if any(i > len(lines) or lines[i - 1] != ln for i, ln in want.items()):
                    raise mc.Refused("snapshot_changed", "日记行号已变")
                return "\n".join(ln for i, ln in enumerate(lines, 1) if i not in want).rstrip() + "\n"

            intents.append(mc.FileIntent(rel, transform=drop))
        res = mc.commit(app, mc.Change(why="discard stuck diary", msg="memory: discard stuck diary lines", files=intents))
        if res.ok:
            mc.record(app, res, "memory: discard stuck diary lines")
            out["diary_removed"] = out["diary_lines"]
        else:  # 日记行没删掉（行号挪过 / 数据正在整份替换）：不报「删了 N 条」，把冲突如实说出来
            out |= {"diary_removed": 0, "diary_conflict": res.outcome}
    app.memory.reindex()
    app.bus.emit(MEMORY_UPDATED, {"discarded": out["discarded"]})
    return out


def _diary_lines(app: "App", gone: list[dict]) -> dict[str, dict[int, str]]:
    """日记里当初为这些条目写下的行 {文件: {行号: 原文}}：整行就是 memory 写日记时的那几种写法——「- 正文」、后面带它那句引文的、以它开头的更正行。
    别的还记着的条目说的是同一句话的不算。"""
    from .memory import ACTIVE, CORRECTION_LINE

    ids = {r["claim_id"] for r in gone}
    kept = {_n(r["text"]) for r in app.db.all(f"SELECT claim_id, text FROM memory_claims WHERE status IN ({','.join('?' * len(ACTIVE))})", ACTIVE)
            if r["claim_id"] not in ids}
    whole, fixes = set(), set()
    for r in gone:
        text, quote = (r["text"] or "").strip(), (r["quote"] or "").strip()
        if not text or _n(text) in kept:
            continue
        whole |= {_n(f"- {text}")} | ({_n(f"- {text}（“{quote}”）")} if quote else set())
        fixes |= {_n(fmt.split("{old}")[0].format(text=text)) for fmt in CORRECTION_LINE.values()}
    out: dict[str, dict[int, str]] = {}
    d = app.ws.root / "memory"
    for p in sorted(d.glob("????-??-??.md")) if d.exists() and whole else []:
        rel = f"memory/{p.name}"
        for i, ln in enumerate(app.ws.read(rel).splitlines(), 1):
            if ln.startswith("- ") and ((k := _n(ln)) in whole or any(k.startswith(f) for f in fixes)):
                out.setdefault(rel, {})[i] = ln
    return out


# ---------- 记忆页的出处 ----------
def source_view(app: "App", row: dict) -> dict:
    """{kind: user|tool|external|self|model|"", tools?, at?, session_id?, from?, images?}；端上按 kind 出本地化文案（「你说的」「Familiar 用工具确认过」「未证实」）。
    images：这条是从哪几张截图 / 照片读出来的 [{id, at, type, shot, available}]，端上点开走 GET /v1/ingest/image/{id}（ingest/images.py）。"""
    basis = infer_basis(app, row)
    ev = []
    try:
        ev = json.loads(row.get("evidence") or "[]") or []
    except ValueError:
        pass
    kind = "self" if basis == "model" and row.get("kind") in SELF_KINDS else basis
    out: dict = {"kind": kind}
    tools = list(dict.fromkeys(x["tool"] for x in ev if isinstance(x, dict) and x.get("tool")))
    if tools:
        out["tools"] = tools
    mid = next((x.get("message_id") for x in ev if isinstance(x, dict) and x.get("kind") == "user" and x.get("message_id")), None) or row.get("source_message_id")
    m = app.db.one("SELECT session_id, created_at FROM messages WHERE message_id=?", (mid,)) if mid else None
    if m:
        out["at"] = int(m["created_at"] * 1000)
        out["session_id"] = m["session_id"]
    name = origin_name(app, row.get("origin"))
    if name:  # 来自读到的数据（短信、浏览记录、文件…）：端上显示「来自 <名字>」，比「来自外部资料」说得清
        out["from"] = name
    if (row.get("origin") or "").startswith("image:") and getattr(app, "ingest", None) is not None:
        from ..ingest import images

        pics = images.view(app, [x[4:] for x in (row.get("source_ref") or "").split(",") if x.startswith("obs:")][:8])
        if pics:
            out["images"] = pics
            out.setdefault("at", pics[0]["at"])
    return out


ORIGIN_KIND_NAME = {"file": ("电脑上的文件", "files on your computer"), "browser": ("浏览记录", "browsing history"), "device": ("手机数据", "phone data"),
                    "screen": ("屏幕内容", "what was on screen"), "mail": ("邮件", "mail"), "message": ("消息与通知", "messages and notifications"),
                    "import": ("导入的记忆", "imported memories"), "agent_runtime": ("其他 AI 工具的会话", "sessions in other AI tools"),
                    "app": ("应用数据", "app data"), "connector": ("连接的服务", "connected services"), "image": ("截图和照片", "screenshots and photos")}


def origin_name(app: "App", origin: str | None) -> str:
    """claim.origin（<大类>:<数据源 id>，C0-1）→ 给人看的来源名：先用首屏那张数据源名称表，没有的按大类说。聊天 / 用户确认的返回空。"""
    kind, sep, source = (origin or "").partition(":")
    if not sep or kind not in ORIGIN_KIND_NAME:
        return ""
    en = app.memory.lang() == "en"
    fs = getattr(app, "first_screen", None)
    label = fs.label(source) if fs is not None and kind != "import" else source
    return label if label and label != source else ORIGIN_KIND_NAME[kind][1 if en else 0]


def forget(app: "App", scope, cx=None) -> dict[str, int]:
    """遗忘钩子（forget_run）：记忆条目、结论和它们的证据、变化记录、纠正规则里写到这件事的清掉。
    结论（memory_claims）：命中 / 在 scope.chain 里 / origin 对上的，status 记成 forgotten、正文和原话清空、保留行；它们的证据和变化记录删掉，
    别的条目变化原因里带着它原话的（「被 X 取代」「和 X 合并」）也删；来源消息在围栏里的证据删。条目（memory_items）命中的删（设备删除只删 plan 点名的、没整理过的）。
    scope.result 里留 claims / items 条数给调用方；返回的层只有 changes（证据和变化记录）。"""
    d = scope.conn(app, cx)
    chain, fence = set(scope.chain), set(scope.fence)
    changes = 0
    ids: set[str] = set()
    labels: list[str] = []
    if d.has("memory_claims") and (scope.matching or chain or scope.origin):
        have = d.cols("memory_claims")
        txt = [c for c in ("text", "quote", "topic", "target", "evidence", "basis", "last_error", "retract_reason") if c in have]
        sel = ", ".join(["claim_id", "status", *txt] + (["origin"] if "origin" in have else []))
        # 比对（大表在子进程里做，forget_scan）只出命中的行号；这里再按 id 取回这些行 + 链里的 / 同来源的，判「还剩原话」
        hit_ids = {r["claim_id"] for r in scope.hit_rows(d, "memory_claims", ("text", "quote"), extra=("claim_id",))} if scope.matching else set()
        cand: dict[str, dict] = {}
        for part in scope.chunks(sorted(hit_ids | chain)):
            for r in d.all(f"SELECT {sel} FROM memory_claims WHERE claim_id IN ({','.join('?' * len(part))})", part):
                cand[r["claim_id"]] = r
        if scope.origin is not None and "origin" in have:
            for r in d.all(f"SELECT {sel} FROM memory_claims WHERE origin=?", (scope.origin,)):
                cand[r["claim_id"]] = r
        for r in cand.values():
            if r["status"] != "forgotten" or any(r.get(c) for c in ("text", "quote") if c in r):
                ids.add(r["claim_id"])
        if scope.matching and "topic" in have:  # 已遗忘条目的主题标签（「求职面试」）也是原话
            labels = [r["claim_id"] for r in scope.hit_rows(d, "memory_claims", ("topic",), extra=("claim_id",), where="status='forgotten' AND topic IS NOT NULL AND topic<>''")
                      if r["claim_id"] not in ids]
        # 遗忘是终点（forgotten 在合法转移表里对所有状态都开着，反方向没有）：状态由迁移机写，正文清空另用一条同一事务里的 UPDATE
        sets = scope.blank_sets(d, "memory_claims", txt, {"text": "", "quote": ""})
        sql, args = scope.sql_sets(sets) if sets else ("1=1", ())
        for part in scope.chunks(sorted(ids)):
            with d.write() as c:
                transition_many(d, part, "forgotten", c=c, via="forget")
                c.execute(f"UPDATE memory_claims SET {sql} WHERE claim_id IN ({','.join('?' * len(part))})", (*args, *part))
        for part in scope.chunks(labels):
            with d.write() as c:
                c.execute(f"UPDATE memory_claims SET topic=NULL WHERE claim_id IN ({','.join('?' * len(part))})", part)
        scope.result["claims"] = len(ids)
        scope.result["labels"] = len(labels)
    if d.has("memory_changes"):
        gone = [r["change_id"] for r in d.all("SELECT change_id, claim_id, other_claim_id, text, reason FROM memory_changes")
                if r["claim_id"] in ids or r["other_claim_id"] in ids or r["claim_id"] in chain or r["other_claim_id"] in chain
                or scope.hit(scope.row_text(r, ("text", "reason")))]
        for part in scope.chunks(gone):
            with d.write() as c:
                c.execute(f"DELETE FROM memory_changes WHERE change_id IN ({','.join('?' * len(part))})", part)
        changes += len(gone)
    if d.has("memory_evidence"):
        both = ids | chain
        pairs = [(r["claim_id"], r["source_ref"]) for r in d.all("SELECT claim_id, source_ref FROM memory_evidence")
                 if r["claim_id"] in both or (fence and (r["source_ref"] or "").split(":", 1)[-1] in fence)]
        for part in scope.chunks(pairs):
            with d.write() as c:
                c.executemany("DELETE FROM memory_evidence WHERE claim_id=? AND source_ref IS ?", part)
        changes += len(pairs)
    if d.has("memory_items"):
        have = d.cols("memory_items")
        want = set(scope.keys.get("memory_items", ()))
        if scope.device:  # 设备删除：plan 点名的、没整理过的（整理过的已经并进记忆，另列出来问用户）
            for part in scope.chunks(sorted(want)):
                with d.write() as c:
                    scope.result["items"] = scope.result.get("items", 0) + (c.execute(
                        f"DELETE FROM memory_items WHERE consolidated=0 AND item_id IN ({','.join('?' * len(part))})", part).rowcount or 0)
                if scope.pause:
                    time.sleep(scope.pause)
        elif scope.matching or want or scope.origin:
            found: set[str] = {r["item_id"] for r in scope.hit_rows(d, "memory_items", ("text",), extra=("item_id",))} if scope.matching else set()  # 大库的比对在子进程里（forget_scan）
            for part in scope.chunks(sorted(want)):
                found |= {r["item_id"] for r in d.all(f"SELECT item_id FROM memory_items WHERE item_id IN ({','.join('?' * len(part))})", part)}
            if scope.origin is not None and "source" in have:
                found |= {r["item_id"] for r in d.all("SELECT item_id FROM memory_items WHERE source=?", (scope.origin,))}
            gone = sorted(found)
            for part in scope.chunks(gone):
                with d.write() as c:
                    c.execute(f"DELETE FROM memory_items WHERE item_id IN ({','.join('?' * len(part))})", part)
            scope.result["items"] = len(gone)
    if d.has("memory_corrections"):
        rows = scope.hit_rows(d, "memory_corrections", ("text", "topic"), extra=("claim_id",))
        if rows:
            sets = scope.blank_sets(d, "memory_corrections", ("text", "topic"))
            sql, args = scope.sql_sets(sets)
            for part in scope.chunks([r["_rid"] for r in rows]):
                with d.write() as c:
                    c.execute(f"UPDATE memory_corrections SET {sql} WHERE rowid IN ({','.join('?' * len(part))})", (*args, *part))
            changes += len(rows)
        # 按 ID 级联（清册里 memory_corrections.fk_cascade_col = claim_id）：被指向的结论忘掉了，纠正行跟着清——
        # 它的正文里可能一个字都不含那件事，光按说法扫是漏的（用户同意删什么 === 实际删什么）。
        fk = tb.face_of("memory_corrections").fk_cascade_col
        if fk and fk in d.cols("memory_corrections"):
            gone_ids = sorted({x for x in (ids | chain) if x})
            rids: list[int] = []
            for part in scope.chunks(gone_ids):
                rids += [r["_rid"] for r in d.all(f'SELECT rowid AS _rid FROM memory_corrections WHERE "{fk}" IN ({",".join("?" * len(part))})', part)]
            rids = [x for x in rids if x not in {r["_rid"] for r in rows}]
            if rids:
                sets = scope.blank_sets(d, "memory_corrections", ("text", "topic"))
                sql, args = scope.sql_sets(sets)
                for part in scope.chunks(rids):
                    with d.write() as c:
                        c.execute(f"UPDATE memory_corrections SET {sql} WHERE rowid IN ({','.join('?' * len(part))})", (*args, *part))
                changes += len(rids)
    return {"changes": changes} if changes else {}


# ---------- 记忆三张表（memory_claims / memory_items / memory_evidence）的薄写接口：别的模块不再自己写这几张表的 SQL ----------
# db：DB；c：调用方已经在写事务里的连接（不给就自己开一个短写事务）。列名只许小写字母数字下划线（防拼进 SQL 的是别的东西）。
_COL = re.compile(r"^[a-z_][a-z0-9_]*$")


def _cols(cols: dict) -> list[str]:
    bad = [k for k in cols if not _COL.match(k)]
    if bad or not cols:
        raise ValueError(f"列名不合法或没给列：{bad or '空'}")
    return list(cols)


def _exec(db, c, sql: str, args) -> int:
    if c is not None:
        return c.execute(sql, args).rowcount
    with db.write() as cx:
        return cx.execute(sql, args).rowcount


SECRET_COLS = ("text", "quote", "topic")  # 这两张表里能放正文的列（memory_claims / memory_items）


def _insert(db, c, insert_into: str, vals: dict) -> bool:
    """结论 / 条目的写入口。insert_into 是调用方写死的「INSERT INTO 表名」（表名不拼变量，表属主扫描认得出写的是哪张表）。
    不在这里挡被忘掉的话题：「不再记的话题」交给写记忆的那几步模型自己遵守（steps/memory_standard 的 {{no_record}}）。
    这里是密钥兜底的最后一层（M-08 登记表里的 memory_source.insert，funnel）：前面哪个写入面忘了过判定，这一条照样不落库——
    命中只记一条日志（不记原文）并返回 False（= 没写），调用方原有的「没写成」分支照旧。修好前面那一道才是根治，这里是防漏。"""
    from .memory_guard import secret_sweep

    if secret_sweep([str(vals[k]) for k in SECRET_COLS if vals.get(k)], surface="memory_source.insert", dry_run=False)["hit"]:
        log.warning("记忆写入兜底：%s 这条含疑似密钥 / 验证码 / 卡号，没落库（原文不进日志）", insert_into)
        return False
    ks = _cols(vals)
    _exec(db, c, f"{insert_into}({','.join(ks)}) VALUES({','.join('?' * len(ks))})", tuple(vals.values()))
    return True


def add_claim(db, vals: dict, c=None) -> bool:
    """插一条结论，列由 vals 给（没给的列取表默认值）。返回 True（写了）。
    provenance（CORE-ARCH-3）：调用方给了就用；没给在这里按来源补一态（mem/memory_provenance.classify）——这是所有写入面
    （聊天 note、抽取、材料、记忆页整份保存、回填）都过的那道口子。about 不是列，只用来分类（抽取那一步给的 self / other）。"""
    from .memory_provenance import classify, normalize_claim_fields

    vals = dict(vals)
    about, topic = normalize_claim_fields(vals.pop("about", None), vals.get("topic"), strict_about=True)
    if "topic" in vals or topic is not None:
        vals["topic"] = topic
    if not vals.get("provenance"):
        vals["provenance"] = classify(basis=vals.get("basis"), origin=vals.get("origin"), explicit=vals.get("explicit"),
                                      hypothesis=vals.get("hypothesis"), about=about, observed_at=vals.get("observed_at"))
    return _insert(db, c, "INSERT INTO memory_claims", vals)


def set_claim(db, claim_id: str, c=None, *, not_status: tuple[str, ...] = (), **cols) -> int:
    """改一条结论的列（confidence / text / origin …）。not_status：当前状态在里面的不动（如已遗忘、已撤回的不再被取代）。返回改到的行数。
    带 status 的调法照样收：拆出来交给 transition（状态只从迁移机过），别的列一起写。"""
    if "topic" in cols:
        from .memory_provenance import normalize_claim_fields

        cols["topic"] = normalize_claim_fields(None, cols["topic"])[1]
    if "status" in cols:
        return set_status(db, claim_id, cols.pop("status"), c, not_status=not_status, **cols)
    ks = _cols(cols)
    skip = f" AND status NOT IN ({','.join('?' * len(not_status))})" if not_status else ""
    return _exec(db, c, f"UPDATE memory_claims SET {', '.join(f'{k}=?' for k in ks)} WHERE claim_id=?{skip}", (*cols.values(), claim_id, *not_status))


def set_status(db, claim_id: str, status: str, c=None, *, not_status: tuple[str, ...] = (), via: str = "", **cols) -> int:
    """改一条结论的状态（可顺带改别的列）：转给 transition（唯一迁移入口），not_status 翻成「允许的前态」。"""
    frm = tuple(s for s in STATUSES if s not in not_status) if not_status else None
    return transition(db, claim_id, status, c=c, frm=frm, via=via or "set_status", **cols)


def set_status_many(db, claim_ids: list[str], status: str, c=None, *, not_status: tuple[str, ...] = (), via: str = "") -> None:
    """一批结论改成同一个状态（转给 transition_many）。"""
    frm = tuple(s for s in STATUSES if s not in not_status) if not_status else None
    transition_many(db, claim_ids, status, c=c, frm=frm, via=via or "set_status_many")


# ---------- ClaimRecord：一条 claim 的完整写入值（块 3）----------
# 记忆页「整份保存」原来自己拼 vals：只有文本、状态、run_id，来源 / 原话 / 依据 / 证据 / 轮次全空（C3-08）——
# 落库后记忆页显示「出处 None：None」，按轮撤回（retract_turn）也收不回它；
# 「改一条」原来抄旧条时只抄了 source / quote 这类，basis / evidence / turn_ref 三列丢掉了（C3-09）——
# 他亲手改过的记忆从此失去「工具确认过 / 没证实」的区别和截图出处。现在这两个写入面共用一个构造器：
# 依据链字段只有「继承旧条」或「由真实来源现填」两种来源，构造器不给空值留口子（file 写入面填 file:<rel> 这个真实来源）。
# provenance 不在这一份里：来源分级跟着依据链继承过一次就再也升不上去（A17-003，见 from_claim / from_page_line 各自定态）
_CHAIN = ("source", "quote", "source_message_id", "source_ref", "observed_at", "basis", "evidence", "turn_ref")
_ALSO = ("target", "first_seen", "sensitivity", "salience", "owed_by", "valid_until", "topic")


@dataclass(frozen=True)
class ClaimRecord:
    """一条 claim 的写入值。values() 按实际列过滤（老库缺列也不会炸），但依据链字段必须被显式给出来。"""
    claim_id: str
    kind: str
    text: str
    status: str
    vals: dict

    def values(self, cols: set[str] | None = None) -> dict:
        out = {"claim_id": self.claim_id, "kind": self.kind, "text": self.text, "status": self.status, **self.vals}
        return {k: v for k, v in out.items() if v is not None and (cols is None or k in cols)}

    @classmethod
    def from_claim(cls, old: dict, *, text: str, kind: str, status: str, claim_id: str | None = None, run_id: str = "memory_page",
                   supersedes: bool = True) -> "ClaimRecord":
        """记忆页改一条：新条继承旧条的整条依据链（C3-09），再盖上「他亲手改的算明说」。"""
        vals = {k: old.get(k) for k in _CHAIN + _ALSO if k in old}
        vals.pop("provenance", None)  # 来源分级不继承（A17-003）：这一条是他亲手改 / 确认过的，落库时由 add_claim 按 explicit=1 定成
        #                               user_explicit；抄旧条的 transient_third_party 会让确认过的记忆继续按「他人一次性」落 demoted + 短到期日
        vals.update(target=old.get("target") or "memory", supersedes_claim_id=old["claim_id"] if supersedes else None,
                    run_id=run_id, created_at=now(), reinforced_at=now(), explicit=1, confidence=1.0, origin="user_said", hypothesis=0)
        if kind == "boundary" or (old.get("provenance") == "transient_third_party" and kind not in ("event", "commitment")):
            # 边界不过期（同修复前）；从「他人 / 临时未证实」升格上来的长期说法也不带着那条短到期日（A17-003）——
            # 排期 / 答应过的事（event / commitment）的到期日是事实本身，留着
            vals["valid_until"] = None
        if not vals.get("basis"):  # 旧条没有依据类别：他在记忆页亲手写的算「他说的」（infer_basis 同一口径）
            vals["basis"] = "user"
        return cls(claim_id or new_id("clm"), kind, text, status, vals)

    @classmethod
    def from_page_line(cls, text: str, kind: str, rel: str, *, status: str = "kept", claim_id: str | None = None,
                       target: str | None = None, run_id: str = "memory_file") -> "ClaimRecord":
        """记忆页「整份编辑保存」里新加的一行：来源是那份文件本身（file:<rel>），依据是他亲手写的（user），
        证据指向文件与时间。source_ref / source / evidence 都填真实来源，不再是全空的一条（C3-08）。"""
        t = now()
        return cls(claim_id or new_id("clm"), kind, text, status,
                   {"run_id": run_id, "created_at": t, "target": target or ("user" if rel == "USER.md" else "memory"),
                    "source": f"{rel} {datetime.fromtimestamp(t).strftime('%Y-%m-%d %H:%M')}", "source_ref": f"file:{rel}",
                    "observed_at": t, "basis": "user", "evidence": dumps([{"kind": "memory_page", "rel": rel, "at": t}]),
                    "turn_ref": None, "origin": "user_said", "explicit": 1, "confidence": 1.0, "hypothesis": 0,
                    "first_seen": t, "reinforced_at": t, "merged_at": t, "sensitivity": "normal", "salience": 2})


def put_item(db, vals: dict, c=None) -> bool:
    """插一条记忆条目（memory_items），列由 vals 给。返回 True（写了）。"""
    return _insert(db, c, "INSERT INTO memory_items", vals)


def drop_evidence(db, claim_id: str, origin: str, c=None) -> int:
    """去掉某条结论上来自某个来源的印证。"""
    return _exec(db, c, "DELETE FROM memory_evidence WHERE claim_id=? AND origin=?", (claim_id, origin))


def insert_retracted(app: "App", texts: list[str], source: str, reason: str) -> int:
    """记成「已撤回」的事实（恢复后由整理并回记忆）：人物页上删掉的条目没有单独的记录，用这个留底。记忆表只在这个文件里写。
    走 add_claim（不是裸 INSERT）：密钥兜底的最后一层（memory_source.insert）对这条路同样生效，M-08 之前它绕过了所有判定。"""
    t = now()
    n = 0
    with app.db.write() as c:
        for text in texts:
            n += int(add_claim(app.db, {"claim_id": new_id("clm"), "kind": "fact", "text": text, "source": source, "status": "retracted",
                                        "created_at": t, "prev_status": "queued", "retracted_at": t, "retract_reason": reason}, c))
    return n
