# 统一记账（docs/design/usage-accounting.md）：`usage` 表是模型用量的唯一权威记录，每次模型调用（按「实际已经消耗」）一行。
# 所有写入都经 Ledger.record 这一个入口：
#   · LLMClient.chat 的每次上游尝试（成功 / 流中断 / 取消 / 被撤下重做 / 失败）经 bg_paid.record → Ledger.record（llm.py `_account`）；
#     摄入管线、主动判断、投递回合、子 agent、定时任务、目标循环、朋友代跑、读图 / 转写 / 摘要都走 llm.chat，所以都在这里，不用各处自己记；
#   · 分享方：compute_share.store.add_usage 结算朋友额度时同事务写一行 source=share_out（金额和 share_usage 同一份，所以两边对得上）；
#   · 调用点不再自己记账：要给这一段模型调用补会话 / 运行归属，用 with ledger.scope(session_id=…, origin=…, run_ref=…)，写入只有 insert 一处；
#     不经 llm.chat 的路径（假模型、非 llm.chat 来源）自己调 app.ledger.record。
# 按来源汇总从 usage 表算（Ledger.day_usage）；老版本的 kv `usage.sources:<日期>` 不再读，库打开时一次性清掉（db._migrate）。
# 对账：Ledger.reconcile（RPC usage.reconcile，只读）；统计：Ledger.stats（RPC usage.stats，只读）。
# 用法：app.ledger.record(role=…, model=…, prompt=…, completion=…, source=…)；with ledger.scope(origin="pipeline", run_ref=…): …
from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Iterator
from ..base.rpc_base import Route

from ..base.turn_context import CURRENT_SESSION, PRIORITY

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.ledger")

STATUSES = ("ok", "cancelled", "failed", "preempted")
INTERRUPTED = ("cancelled", "failed", "preempted")  # 没完整跑完的调用：用户停止 / 流到一半出错 / 被前台撤下。照实记账、计入总量，给用户看时标「已中断」
_INTERRUPTED_SQL = "status IN ('cancelled','failed','preempted')"
SOURCES = ("platform", "own", "paid", "share_in", "share_out")
CN_TZ = timezone(timedelta(hours=8))  # 分享通道的 share_usage.day 按 Asia/Shanghai 自然日
# 算力类型（compute_kind）和来源的对应：share → share_in；platform / own 都算「自己的」
KIND_OF_SOURCE = {"platform": "own", "own": "own", "paid": "paid", "share_in": "share", "share_out": "share"}

# 调用方告诉记账入口的上下文（在自己的 task 里 / with 块里设）：origin 请求发起类型、run_ref 管线 / 工作流运行号、session_id 显式会话、
# kind 这一段的模型调用属于哪一类（llm_kinds 的 kind）；run_id 这一段属于哪一次运行（任务运行 / 目标一圈 / 工作流，同运行中心的 run_id；F-8）：一次运行里的所有模型调用（含重试、回退）同一个 run_id
CTX: contextvars.ContextVar[dict | None] = contextvars.ContextVar("pam_usage_ctx", default=None)


@contextlib.contextmanager
def scope(**fields: Any) -> Iterator[None]:
    """这一段里的模型调用按 fields（origin / run_ref / session_id）记账；嵌套时内层覆盖外层。"""
    tok = CTX.set({**(CTX.get() or {}), **{k: v for k, v in fields.items() if v is not None}})
    try:
        yield
    finally:
        CTX.reset(tok)


def enter(**fields: Any) -> contextvars.Token:
    """同 scope，但不用 with：在一轮自己的 task 里设（Agent._loop），自己 CTX.reset(token)。"""
    return CTX.set({**(CTX.get() or {}), **{k: v for k, v in fields.items() if v is not None}})


def source_of(source_id: str | None, kind: str | None) -> str:
    """LLMClient 报来的 (来源 id, 算力类型) → usage.source。"""
    if kind == "share":
        return "share_in"
    if kind == "paid":
        return "paid"
    return "platform" if not source_id or source_id == "platform" or source_id.startswith("platform:") else "own"


def _num(v: Any) -> int:
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


def _r(v: Any) -> int | None:
    return None if v is None else int(round(v))


def _nullable_count(value: Any) -> int | None:
    """可空非负计数（缓存证据落库与年报 Familiar 行共用，见 usage_parsers）：只落可确认的非负整数，
    NULL/布尔/负数/浮点/数字字符串/其它类型保持未知。"""
    return value if type(value) is int and value >= 0 else None


def kind_usage(db, since: float) -> dict[str, dict]:
    """自 since 起按 kind 的 {calls, failed, cut}（一条 GROUP BY，走 ix_usage_kind；llm.kinds.list 的 usage_7d 用）。"""
    rows = db.all(f"SELECT kind, COUNT(*) AS calls, COALESCE(SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END),0) AS failed, "
                  f"COALESCE(SUM(CASE WHEN {_INTERRUPTED_SQL} THEN 1 ELSE 0 END),0) AS cut FROM usage WHERE ts>=? AND kind IS NOT NULL GROUP BY kind", (since,))
    return {r["kind"]: {"calls": r["calls"], "failed": r["failed"], "cut": r["cut"]} for r in rows}


def import_row(c, row: dict) -> None:
    """混合模式对端 / 快照里来的一行用量原样记进 usage（列由 row 给，id 列由调用方先去掉）。c：已经在写事务里的连接。"""
    ks = list(row)
    c.execute("INSERT INTO usage(" + ",".join(f'"{k}"' for k in ks) + ") VALUES(" + ",".join("?" for _ in ks) + ")", list(row.values()))


def run_of_ref(ref: Any) -> str | None:
    """旧的 run_ref（管线 / 工作流写成 wf:<运行号>）→ 运行号（run_id）；别的写法原样当运行号。"""
    r = str(ref or "")
    return (r[3:] if r.startswith("wf:") else r) or None


def insert(db, *, role: str | None, model: str | None, prompt: Any = 0, completion: Any = 0, session_id: str | None = None,
           source: str | None = None, source_id: str | None = None, origin: str | None = None, status: str = "ok",
           estimated: bool = False, redo_of: int | None = None, tier: int | None = None, bg: bool | None = None,
           run_ref: str | None = None, peer: str | None = None, at: float | None = None, run_id: str | None = None,
           kind: str | None = None, ttft_ms: int | None = None, dur_ms: int | None = None, continues: int | None = None,
           cached_input_tokens: Any = None, cache_write_tokens: Any = None, usage_details_json: Any = None) -> int:
    """usage 表唯一的 INSERT（Ledger.record、分享方结算 compute_share.store.add_usage 都经这里；后者在自己的事务里调，和 share_usage 同进同退）。
    prompt / completion 是上游给的（estimated=False）或按文字估的（estimated=True）。
    cached_input_tokens / cache_write_tokens 是可空缓存计数：None=未知，明确的 0 原样保存；usage_details_json
    只记规范化口径与字段来源（不含回包正文）。prompt 保持原值（含缓存读时仍是总输入），扣读量由年报转换接口做一次。
    没传的 session_id / origin / run_ref / run_id 取调用方用 scope() / Agent 一轮里设的；会话里没有的（管线）会话列留空。
    run_id：显式 > scope 里设的 > 从 run_ref（wf:<运行号>）取运行号；都没有 = NULL（聊天里的普通一轮不属于哪次「运行」）。
    kind：显式 > scope 里设的 > NULL；ttft_ms / dur_ms：首字用时 / 总用时（毫秒），没有就是 NULL（本函数只备好列，谁来传见 M37 / M38）。"""
    if status not in STATUSES:
        raise ValueError(f"status 只能是 {'/'.join(STATUSES)}")
    if source is not None and source not in SOURCES:
        raise ValueError(f"source 只能是 {'/'.join(SOURCES)}")
    ctx = CTX.get() or {}
    sid = (session_id if session_id is not None else ctx.get("session_id") or _current_session()) or None  # session_id="" = 明确没有会话
    ref = run_ref if run_ref is not None else ctx.get("run_ref")
    org = origin if origin is not None else ctx.get("origin")
    if sid and str(sid).startswith("wf:"):  # 管线的运行号以前被当成会话号写进来（线上约 77% 的行指向不存在的会话）：它不是会话
        ref, sid = ref or sid, None
        org = org or "pipeline"
    if tier is None:
        tier = PRIORITY.get()
    rid = run_id if run_id is not None else ctx.get("run_id") or run_of_ref(ref)
    knd = kind if kind is not None else ctx.get("kind")
    with db.write() as c:
        details = usage_details_json if isinstance(usage_details_json, str) and usage_details_json.strip() else None
        cur = c.execute(
            "INSERT INTO usage(session_id,role,model,prompt_tokens,completion_tokens,ts,source,source_id,origin,status,estimated,redo_of,tier,bg,run_ref,peer,run_id,kind,ttft_ms,dur_ms,continues,"
            "cached_input_tokens,cache_write_tokens,usage_details_json)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (sid, role, model, _num(prompt), _num(completion), at if at is not None else time.time(), source, source_id, org, status,
             1 if estimated else 0, redo_of, tier, None if bg is None else (1 if bg else 0), ref, peer, rid or None, knd or None, None if ttft_ms is None else _num(ttft_ms), None if dur_ms is None else _num(dur_ms),
             continues, _nullable_count(cached_input_tokens), _nullable_count(cache_write_tokens), details))
        return int(cur.lastrowid)


class Ledger:
    def __init__(self, app: "App", db):
        self.app, self.db = app, db

    # ---------- 唯一的写入口 ----------
    def record(self, **fields: Any) -> int:
        """记一次模型调用实际消耗的 token，返回 usage 行号（字段见 insert）。"""
        return insert(self.db, **fields)

    # ---------- 按天汇总（后台付费上限、来源用量） ----------
    def _tz(self):
        tasks = getattr(self.app, "tasks", None)
        return getattr(tasks, "tz", None)

    def day_range(self, at: float | None = None) -> tuple[str, float, float]:
        """（本地日期, 当天 0 点, 次日 0 点）；日界线按用户时区（同 bg_paid.day）。"""
        d = datetime.fromtimestamp(at or time.time(), tz=self._tz())
        start = d.replace(hour=0, minute=0, second=0, microsecond=0)
        end = (start + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        return start.strftime("%Y-%m-%d"), start.timestamp(), end.timestamp()

    def day_usage(self, at: float | None = None) -> dict:
        """当天按来源的用量：{"<来源 id>|bg" / "<来源 id>|fg": {kind, model, prompt, completion, calls, preempted}}（形状同老的 kv，bg_paid 沿用）。
        usage 表里有来源 id 的行。取消、失败、被撤下的也算（按实际消耗）。"""
        day, lo, hi = self.day_range(at)
        out: dict[str, dict] = {}
        rows = self.db.all(
            "SELECT source_id, COALESCE(bg,0) AS bg, source, MAX(model) AS model, SUM(prompt_tokens) AS p, SUM(completion_tokens) AS c, COUNT(*) AS n, "
            "SUM(CASE WHEN status='preempted' THEN 1 ELSE 0 END) AS pre FROM usage WHERE ts>=? AND ts<? AND source_id IS NOT NULL AND source IS NOT NULL "
            "AND source!='share_out' GROUP BY source_id, COALESCE(bg,0), source", (lo, hi))
        for r in rows:
            # 模型设置仍按整个平台组展示，逐笔来源只保留在账本中。
            sid = "platform" if r["source"] == "platform" else r["source_id"]
            k = f"{sid}|{'bg' if r['bg'] else 'fg'}"
            cur = out.get(k) or {"kind": KIND_OF_SOURCE.get(r["source"], "own"), "model": r["model"] or "", "prompt": 0, "completion": 0, "calls": 0, "preempted": 0}
            cur["kind"], cur["model"] = KIND_OF_SOURCE.get(r["source"], cur.get("kind") or "own"), r["model"] or cur.get("model") or ""
            cur["prompt"] = int(cur.get("prompt") or 0) + int(r["p"] or 0)
            cur["completion"] = int(cur.get("completion") or 0) + int(r["c"] or 0)
            cur["calls"] = int(cur.get("calls") or 0) + int(r["n"] or 0)
            cur["preempted"] = int(cur.get("preempted") or 0) + int(r["pre"] or 0)
            out[k] = cur
        return out

    def paid_bg_tokens(self, at: float | None = None) -> int:
        """今天后台在付费 key 上一共用了多少（上限按它算）：含取消、失败、被撤下那几次。"""
        day, lo, hi = self.day_range(at)
        n = self.db.one("SELECT COALESCE(SUM(prompt_tokens+completion_tokens),0) AS n FROM usage WHERE ts>=? AND ts<? AND source='paid' AND bg=1", (lo, hi))["n"]
        return int(n or 0)

    # ---------- 统计 ----------
    def stats(self, since: float | None = None, until: float | None = None, by: str = "origin", limit: int = 200) -> dict:
        """按 origin / source / role / session / status / day / run / kind 聚合（只读；kind 为空的老行归 ""）。老行 origin 是 NULL：管线的老行（会话号以 wf: 开头）归 pipeline，其余按 role。"""
        until = until if until is not None else time.time() + 1
        since = since if since is not None else until - 7 * 86400
        keys = {
            "origin": "COALESCE(origin, CASE WHEN session_id LIKE 'wf:%' THEN 'pipeline' END, 'unknown:' || COALESCE(role,''))",
            "source": "COALESCE(source,'unknown')", "role": "COALESCE(role,'')", "status": "COALESCE(status,'unknown')",
            "session": "COALESCE(CASE WHEN session_id LIKE 'wf:%' THEN NULL ELSE session_id END, '')",
            "day": "strftime('%Y-%m-%d', ts, 'unixepoch', '+8 hours')",
            "run": "COALESCE(run_id, '')", "kind": "COALESCE(kind, '')",
        }
        if by not in keys:
            raise ValueError(f"by 只能是 {'/'.join(keys)}")
        rows = self.db.all(
            f"SELECT {keys[by]} AS k, COUNT(*) AS calls, COALESCE(SUM(prompt_tokens),0) AS prompt, COALESCE(SUM(completion_tokens),0) AS completion, "
            f"COALESCE(SUM(estimated),0) AS estimated, COALESCE(SUM(CASE WHEN {_INTERRUPTED_SQL} THEN 1 ELSE 0 END),0) AS cut, "
            f"COALESCE(SUM(CASE WHEN {_INTERRUPTED_SQL} THEN prompt_tokens+completion_tokens ELSE 0 END),0) AS cut_total, "
            "COALESCE(SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END),0) AS failed, "
            "AVG(dur_ms) AS dur_avg, MAX(dur_ms) AS dur_max, AVG(ttft_ms) AS ttft_avg "
            "FROM usage WHERE ts>=? AND ts<? GROUP BY k ORDER BY prompt+completion DESC LIMIT ?",
            (since, until, max(1, int(limit))))
        out_rows = [{"key": r["k"], "calls": r["calls"], "prompt": r["prompt"], "completion": r["completion"], "total": r["prompt"] + r["completion"],
                     "estimated_calls": r["estimated"], "interrupted_calls": r["cut"], "interrupted_total": r["cut_total"],
                     "failed_calls": r["failed"], "avg_dur_ms": _r(r["dur_avg"]), "max_dur_ms": r["dur_max"], "avg_ttft_ms": _r(r["ttft_avg"])} for r in rows]
        if by == "status":  # 给界面直接显示的名字（已中断的几种分开写原因）；total 里本来就含中断的那几行
            from ..base import locale as i18n

            lang = i18n.effective(self.app)
            for r in out_rows:
                key = "usage.status." + r["key"]
                r["label"] = i18n.t(key, lang) if key in i18n.STRINGS else r["key"]
        return {"since": since, "until": until, "by": by, "rows": out_rows}

    def run_usage(self, run_id: str) -> dict:
        """一次运行（运行中心 / 任务运行记录里的 run_id）一共花了多少（只读，F-8）：次数、输入、输出、总量，按状态分的次数和量，
        以及其中白烧的（取消 / 失败 / 被撤下的尝试：重试、回退多出来的那部分，已含在总量里，不另加）、涉及的模型。没有这个运行 = 全 0。
        会话被删时 usage 行保留、session_id 置空（M25，用量总数要和上游账单对得上），这里的合计不变。"""
        rid = str(run_id or "")
        rows = self.db.all("SELECT COALESCE(status,'ok') AS st, COUNT(*) AS n, COALESCE(SUM(prompt_tokens),0) AS p, COALESCE(SUM(completion_tokens),0) AS c, "
                           "MIN(ts) AS t0, MAX(ts) AS t1 FROM usage WHERE run_id=? GROUP BY st", (rid,)) if rid else []
        by_status = {r["st"]: {"calls": r["n"], "total": r["p"] + r["c"]} for r in rows}
        p, c = sum(r["p"] for r in rows), sum(r["c"] for r in rows)
        cut = [by_status[s] for s in INTERRUPTED if s in by_status]
        models = [r["model"] for r in self.db.all("SELECT DISTINCT model FROM usage WHERE run_id=? AND model IS NOT NULL ORDER BY model", (rid,))] if rid else []
        return {"run_id": rid, "calls": sum(r["n"] for r in rows), "prompt": p, "completion": c, "total": p + c, "by_status": by_status,
                "wasted_calls": sum(x["calls"] for x in cut), "wasted_total": sum(x["total"] for x in cut), "models": models,
                "first_at": min((r["t0"] for r in rows), default=None), "last_at": max((r["t1"] for r in rows), default=None)}

    def summary(self, session_id: str | None = None) -> dict:
        """一段对话（或全部）的用量合计：次数、输入、输出、总量，以及其中中断的次数和量（已含在总量里，不另加）。给 /usage 用。"""
        where, args = ("WHERE session_id=?", (session_id,)) if session_id is not None else ("", ())
        r = self.db.one(
            "SELECT COUNT(*) AS calls, COALESCE(SUM(prompt_tokens),0) AS p, COALESCE(SUM(completion_tokens),0) AS c, "
            f"COALESCE(SUM(CASE WHEN {_INTERRUPTED_SQL} THEN 1 ELSE 0 END),0) AS cut, "
            f"COALESCE(SUM(CASE WHEN {_INTERRUPTED_SQL} THEN prompt_tokens+completion_tokens ELSE 0 END),0) AS cut_total FROM usage {where}", args)
        return {"calls": r["calls"], "prompt": r["p"], "completion": r["c"], "total": r["p"] + r["c"],
                "interrupted_calls": r["cut"], "interrupted_total": r["cut_total"]}

    # ---------- 对账 ----------
    def reconcile(self, since: float | None = None, until: float | None = None) -> dict:
        """只读：同一时间窗里，usage 表（按来源汇总）和分享通道侧的计数对比，输出差异。
        · share_out（朋友代跑）：usage 表 source=share_out 的行 vs share_usage（分享方的计数），按北京时间自然日逐天比次数 / 输入 / 输出；
          窗口展开到整天；升级前的天（usage 表还没有 share_out 行）、升级当天只列出来不算差异。
        · share_in（朋友额度）：usage 表 source=share_in 的今天合计 vs 分享通道回的「这台设备」的额度用量（device_usage，只比较、不算差异，两边估算口径不同）。
        · share_relay（分享方 ↔ 中继）：分享方的账（share_usage）为准，中继的计数被校正过的差额列表（见 compute_share.on_usage_diff），不影响 ok。
        ok = share_out 没有差异。"""
        until = until if until is not None else time.time()
        since = since if since is not None else until - 7 * 86400
        out: dict[str, Any] = {"since": since, "until": until}
        by_src = self.db.all(
            "SELECT COALESCE(source,'unknown') AS s, COALESCE(status,'unknown') AS st, COUNT(*) AS n, COALESCE(SUM(prompt_tokens),0) AS p, "
            "COALESCE(SUM(completion_tokens),0) AS c, COALESCE(SUM(estimated),0) AS e FROM usage WHERE ts>=? AND ts<? GROUP BY s, st", (since, until))
        srcs: dict[str, dict] = {}
        for r in by_src:
            d = srcs.setdefault(r["s"], {"calls": 0, "prompt": 0, "completion": 0, "estimated_calls": 0, "interrupted_calls": 0, "by_status": {}})
            d["calls"] += r["n"]
            if r["st"] in INTERRUPTED:  # 中断的几种照实记、已含在上面的总量里；这里只单列次数
                d["interrupted_calls"] += r["n"]
            d["prompt"] += r["p"]
            d["completion"] += r["c"]
            d["estimated_calls"] += r["e"]
            d["by_status"][r["st"]] = r["n"]
        out["by_source"] = srcs
        out["total"] = {"calls": sum(d["calls"] for d in srcs.values()), "prompt": sum(d["prompt"] for d in srcs.values()),
                        "completion": sum(d["completion"] for d in srcs.values()),
                        "interrupted_calls": sum(d["interrupted_calls"] for d in srcs.values())}
        out["no_source_rows"] = (self.db.one("SELECT COUNT(*) AS n FROM usage WHERE ts>=? AND ts<? AND source IS NULL", (since, until)) or {"n": 0})["n"]
        out["share_out"] = self._reconcile_share_out(since, until)
        out["share_in"] = self._reconcile_share_in(since, until)
        out["share_relay"] = self._reconcile_share_relay()
        out["diffs"] = out["share_out"]["diffs"]
        out["ok"] = not out["diffs"]
        return out

    def _cn_day(self, ts: float) -> str:
        return datetime.fromtimestamp(ts, tz=CN_TZ).strftime("%Y-%m-%d")

    def _first_ledger_ts(self) -> float | None:
        r = self.db.one("SELECT MIN(ts) AS t FROM usage WHERE source='share_out'")
        return r["t"] if r else None

    def _reconcile_share_out(self, since: float, until: float) -> dict:
        d0 = datetime.strptime(self._cn_day(since), "%Y-%m-%d").replace(tzinfo=CN_TZ)
        d1 = datetime.strptime(self._cn_day(max(since, until - 1e-6)), "%Y-%m-%d").replace(tzinfo=CN_TZ) + timedelta(days=1)
        lo, hi = d0.timestamp(), d1.timestamp()
        first = self._first_ledger_ts()
        first_day = self._cn_day(first) if first is not None else None
        ledger = {r["day"]: r for r in self.db.all(
            "SELECT strftime('%Y-%m-%d', ts, 'unixepoch', '+8 hours') AS day, COUNT(*) AS n, COALESCE(SUM(prompt_tokens),0) AS p, "
            "COALESCE(SUM(completion_tokens),0) AS c FROM usage WHERE source='share_out' AND ts>=? AND ts<? GROUP BY day", (lo, hi))}
        try:
            channel = {r["day"]: r for r in self.db.all(
                "SELECT day, COALESCE(SUM(requests),0) AS n, COALESCE(SUM(prompt_tokens),0) AS p, COALESCE(SUM(completion_tokens),0) AS c FROM share_usage "
                "WHERE day>=? AND day<? GROUP BY day", (d0.strftime("%Y-%m-%d"), d1.strftime("%Y-%m-%d")))}
        except Exception:  # noqa: BLE001  分享模块没建表：通道侧没有计数
            channel = {}
        days, diffs, legacy = [], [], []
        for day in sorted(set(ledger) | set(channel)):
            a, b = ledger.get(day) or {"n": 0, "p": 0, "c": 0}, channel.get(day) or {"n": 0, "p": 0, "c": 0}
            row = {"day": day, "ledger": {"calls": a["n"], "prompt": a["p"], "completion": a["c"]},
                   "channel": {"requests": b["n"], "prompt": b["p"], "completion": b["c"]},
                   "diff": {"calls": a["n"] - b["n"], "prompt": a["p"] - b["p"], "completion": a["c"] - b["c"]}}
            if first_day is None or day <= first_day:  # 升级前 / 升级当天：usage 表还没有（或只有后半天的）share_out 行，不是漏记
                row["legacy"] = True
                legacy.append(day)
            elif any(row["diff"].values()):
                diffs.append({"kind": "share_out", **row})
            days.append(row)
        return {"days": days, "legacy_days": legacy, "diffs": diffs}

    def _reconcile_share_in(self, since: float, until: float) -> dict:
        led = self.db.one("SELECT COUNT(*) AS n, COALESCE(SUM(prompt_tokens),0) AS p, COALESCE(SUM(completion_tokens),0) AS c FROM usage "
                          "WHERE source='share_in' AND ts>=? AND ts<?", (since, until))
        out: dict[str, Any] = {"ledger": {"calls": led["n"], "prompt": led["p"], "completion": led["c"]}, "relay_reported": []}
        ms = getattr(self.app, "model_sources", None)
        if ms is None:
            return out
        try:
            items = [x for x in ms._load().get("items", []) if x.get("type") == "share"]
        except Exception:  # noqa: BLE001
            items = []
        today_lo = datetime.strptime(self._cn_day(time.time()), "%Y-%m-%d").replace(tzinfo=CN_TZ).timestamp()
        for it in items:
            q = it.get("quota") or {}
            u = q.get("usage") or {}
            mine = self.db.one("SELECT COALESCE(SUM(prompt_tokens+completion_tokens),0) AS n FROM usage WHERE source='share_in' AND source_id=? AND ts>=?",
                               (it.get("id"), today_lo))["n"]
            dv = q.get("device_usage") or {}  # 这台设备自己的用量；usage 是整份分享所有人合计，不能和我这边的账比
            out["relay_reported"].append({"source_id": it.get("id"), "today": u.get("today"), "total": u.get("total"), "at": q.get("at"),
                                          "device_today": dv.get("today"), "device_total": dv.get("total"),
                                          "ledger_today": mine, "diff_today": None if dv.get("today") is None else int(dv["today"]) - int(mine)})
        return out

    def _reconcile_share_relay(self) -> dict:
        """分享方：自己的账（share_usage，权威）和中继 Durable Object 里的额度计数对账。
        分享方每 30 秒（有变化时）把各分享的用量发给中继，中继不一致就按分享方校正并回报差额（usage.diff）；这里列出每份分享最近一次校正的差额。
        diff = 分享方 − 中继（正数 = 中继少算了）。校正后两边一致，所以这一段只是「发生过什么」，不影响 ok。"""
        svc = getattr(self.app, "compute_share", None)
        if svc is None:
            return {"connected": False, "corrected": []}
        rows = [{"share_id": sid, **d} for sid, d in sorted(getattr(svc, "relay_diff", {}).items())]
        return {"connected": bool(getattr(getattr(svc, "link", None), "connected", False)), "corrected": rows,
                "note": "额度以分享方这边为准；通道那一侧的计数不一致时已被校正（diff = 分享方 − 通道）"}


def _current_session() -> str | None:
    return CURRENT_SESSION.get()


def routes(app) -> "list[Route]":
    """usage.reconcile / usage.stats：只读，开发者面板和排查用（不改任何数据）。"""

    def _window(p: dict) -> tuple[float | None, float | None]:
        from ..base.rpc_base import RpcError

        out = []
        for k in ("since", "until"):
            v = p.get(k)
            if v is None:
                out.append(None)
                continue
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise RpcError("bad_request", f"{k} 是秒级时间戳")
            out.append(float(v))
        if out[0] is not None and out[1] is not None and out[0] >= out[1]:
            raise RpcError("bad_request", "since 要早于 until")
        return out[0], out[1]

    async def reconcile(p, conn):
        since, until = _window(p)
        return app.ledger.reconcile(since, until)

    async def stats(p, conn):
        from ..base.rpc_base import RpcError

        since, until = _window(p)
        try:
            return app.ledger.stats(since, until, str(p.get("by") or "origin"), int(p.get("limit") or 200))
        except ValueError as e:
            raise RpcError("bad_request", str(e)) from e

    return [
        Route("usage.reconcile", reconcile, owner="U03-store", kind="read", audience="internal", category="ops"),
        Route("usage.stats", stats, owner="U03-store", kind="read", audience="internal", category="ops")]
