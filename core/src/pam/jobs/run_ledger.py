# 定时任务的「做到哪了」和对外动作幂等账（docs/design/task-system.md；R-04）。
# 定时任务失败后重试是「接着做」，不是「从头做」：
#   ① 对外动作（发消息 / 邮件、付款这类要审批的）按 (重试链根运行, 工具, 参数) 派生一把幂等键，做成了就记一笔；
#      同一条重试链里更早的那次已经做成了同样的动作，这次再要做就不再执行、不再出审批卡，直接告诉模型「这一步上次已经做完了」。
#   ② 重试的那一轮开头把「上次做到哪」写给模型：上次已完成的对外动作、最近几步、上次为什么没做完。
# 重试链：计划运行（scheduled）算根，它的重试（retry）共用同一个根；手动运行、探测运行、下一次计划运行各是新的一条链（新的一天、新的一次不被旧账挡住）。
# 同一次运行里的重复动作不挡（那是模型这一轮自己的决定，已有的回合内去重管它）；只挡「更早那次运行」做成了的。
# 账放在 kv（键 idem:<hash>、idem.run:<根>），不建表（SCHEMA_VERSION 升了就回不去，同 docs/design/task-system.md）。
from __future__ import annotations

import hashlib
import json
import logging
import weakref
from typing import TYPE_CHECKING, Any

from ..base import steplabel
from ..base.outcome import OperationFailed, best_effort
from ..base.toolresult import failed
from ..store.db import now

if TYPE_CHECKING:
    from ..store.db import DB
    from ..base.tool_api import ToolContext

log = logging.getLogger("pam.run_ledger")
KEY, RUN = "idem:", "idem.run:"
KINDS = ("send", "payment")  # 幂等账只管这两类：对外发出去 / 付出去，做了收不回来；设备点按、删除重复做无害或本来就幂等
RUN_KEEP = 40  # 一条重试链最多记几笔（够用；防账无限长）
PRUNE_S = 14 * 86400  # 已结算动作保留两周；未决动作不按时间清理
PRUNE_BATCH = 32  # 每次清理每前缀最多取几条，避免持锁或一次扫完整张表
_CURSORS: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()  # DB 实例 -> 每个前缀上次扫到的键


def root_of(db: "DB", run_id: str | None) -> str | None:
    """只读运行记录里的链根，不从同任务的其他运行猜测。"""
    row = db.one("SELECT root_run_id FROM task_runs WHERE run_id=?", (run_id,)) if run_id else None
    return row["root_run_id"] if row else None


def chain_root(app: Any, ctx: "ToolContext") -> tuple[str, str] | None:
    """工具调用所在的 (重试链根, 本次运行 id)；不是定时任务运行 / 会话里没记（旧数据、批准后接着做的新会话）= None。"""
    if ctx.origin != "schedule" or not ctx.job_id:
        return None
    row = app.db.one("SELECT context FROM sessions WHERE session_id=?", (ctx.session_id,))
    try:
        c = json.loads((row or {}).get("context") or "{}")
    except ValueError:
        return None
    idem = c.get("idem") if isinstance(c, dict) else None
    return (str(idem["root"]), str(idem["run"])) if isinstance(idem, dict) and idem.get("root") and idem.get("run") else None


def key_of(root: str, cname: str, args: dict) -> str:
    return KEY + digest_of(root, cname, args)


def digest_of(root: str, cname: str, args: dict) -> str:
    raw = json.dumps([root, cname, args], ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def tracked(cname: str, approval: str, args: dict) -> bool:
    """这个动作进不进幂等账：有后果的对外发送 / 付款（stop_report.kind_of 同一把尺子）。"""
    from .stop_report import kind_of

    return kind_of(cname, approval, args or {}) in KINDS


def send_kind(cname: str, approval: str, args: dict) -> bool:
    """这个动作是不是对外发送（不含付款；approval 传已合并 policy 的 effective_approval）：发送失败要记「已尝试」，重试时不自动重发。"""
    from .stop_report import kind_of

    return kind_of(cname, approval, args or {}) == "send"


def _valid_record(rec: Any, *, digest: str | None = None, tool: str | None = None) -> bool:
    if not isinstance(rec, dict):
        return False
    if not all(isinstance(rec.get(k), str) and rec[k].strip() for k in ("run", "tool")):
        return False
    if tool is not None and rec["tool"] != tool:
        return False
    # 部分动作记录只将摘要写入存储键。若记录也带摘要，两者必须一致。
    if "digest" in rec and (not isinstance(rec["digest"], str) or not rec["digest"]
                            or (digest is not None and rec["digest"] != digest)):
        return False
    return isinstance(rec.get("pending", False), bool) and rec.get("state", "") in ("", "attempted", "unknown")


def _unresolved(rec: dict) -> bool:
    return bool(rec.get("pending")) or rec.get("state") == "unknown"


def _previous(db: "DB", digest: str, cname: str, run_id: str) -> dict | None:
    # kv_get 不区分 SQL NULL 与不存在的键。只有真正没有记录才能直接放行。
    row = db.one("SELECT value FROM kv WHERE key=?", (KEY + digest,))
    if row is None:
        return None
    try:
        rec = json.loads(row["value"])
    except (TypeError, ValueError, RecursionError):
        rec = None
    if not _valid_record(rec, digest=digest, tool=cname):
        # 不复制不可信内容，也不把坏账回写成新记录。由工具的 unknown 回放要求用户确认。
        return {"tool": cname, "state": "unknown", "pending": True}
    if _unresolved(rec):
        return {**rec, "state": "unknown"}
    return rec if rec["run"] != run_id else None


def seen(db: "DB", root: str, cname: str, args: dict, run_id: str) -> dict | None:
    """已结算的同次运行不挡；未决或无法核对的动作在任何运行中都不能自动重发。"""
    return _previous(db, digest_of(root, cname, args), cname, run_id)


def claim(db: "DB", root: str, run_id: str, cname: str, args: dict, label: str = "", state: str = "") -> dict | None:
    """动作前占位：同一 db.write 里再查一次账再写 pending。已有异 run 记录或 pending → 返回旧记录不覆盖；拿到占位返回 None。"""
    digest = digest_of(root, cname, args)
    try:
        with db.write():
            old = _previous(db, digest, cname, run_id)
            if old is not None:
                return old
            rec = {"run": run_id, "tool": cname, "label": label[:120], "at": now(), "digest": digest,
                   **({"state": state} if state else {}), "pending": True}
            _store(db, root, run_id, digest, rec)
    except Exception as error:
        raise OperationFailed("failed", "动作记账失败") from error
    return None


def record(db: "DB", root: str, run_id: str, cname: str, args: dict, label: str = "", state: str = "", *, pending: bool = False) -> None:
    """动作前以 unknown + pending 记待执行；完成后替换同一笔。写入失败必须停止。
    pending 留在账上时不能自动重试，交给已有 tool_unknown.replay 请用户确认。"""
    try:
        digest = digest_of(root, cname, args)
        rec = {"run": run_id, "tool": cname, "label": label[:120], "at": now(), "digest": digest,
               **({"state": state} if state else {}), **({"pending": True} if pending else {})}
        with db.write():
            _store(db, root, run_id, digest, rec)
    except Exception as error:
        raise OperationFailed("failed", "动作记账失败") from error
    with best_effort("清理过期账失败不影响本次已经持久化的动作账", log):
        _prune(db)


def _store(db: "DB", root: str, run_id: str, digest: str, rec: dict) -> None:
    db.kv_set(KEY + digest, json.dumps(rec, ensure_ascii=False))
    rows = [r for r in _chain(db, root) if not (r.get("digest") == digest and r.get("run") == run_id)]
    rows.append(rec)
    db.kv_set(RUN + root, json.dumps(rows[-RUN_KEEP:], ensure_ascii=False))


def _chain(db: "DB", root: str) -> list[dict]:
    try:
        v = json.loads(db.kv_get(RUN + root) or "[]")
    except ValueError:
        return []
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def _expired(key: str, raw: str | None, cut: float) -> bool:
    try:
        data = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return False
    item = key.startswith(KEY)
    rows = [data] if item else data
    if not isinstance(rows, list) or not rows:
        return False
    # 链摘要只在每一笔都已结算、过期时删除。直接比较避免损坏的超大整数转 float 溢出。
    for rec in rows:
        if not _valid_record(rec, digest=key[len(KEY):] if item else None) or _unresolved(rec):
            return False
        at = rec.get("at")
        if type(at) not in (int, float) or not 0 < at < cut:
            return False
    return True


def _prune(db: "DB") -> None:
    """只在结算后分批轮转。读和解析不占写锁，删除时还要核对原值，避免误删新占位。"""
    cut = now() - PRUNE_S
    cursors = _CURSORS.setdefault(db, {})
    expired = []
    for prefix in (KEY, RUN):
        rows = db.all("SELECT key,value FROM kv WHERE key>? AND key<? ORDER BY key LIMIT ?",
                      (cursors.get(prefix, prefix), prefix + "\U0010ffff", PRUNE_BATCH))
        expired.extend((r["key"], r["value"]) for r in rows if _expired(r["key"], r["value"], cut))
        cursors[prefix] = rows[-1]["key"] if len(rows) == PRUNE_BATCH else prefix
    if expired:
        with db.write():
            for key, raw in expired:
                db.kv_del_if(key, raw)


def last_steps(app: Any, sid: str, limit: int = 8) -> list[str]:
    """上一次运行那个会话里最近做过的工具步骤，一行一步（人话，同 steplabel；没做成的带「没成」）。"""
    out: list[tuple[str, str, dict]] = []  # (call_id, name, args)
    status: dict[str, str] = {}
    for r in app.db.all("SELECT role, content, tool_calls, tool_call_id FROM messages WHERE session_id=? AND role IN ('assistant','tool') ORDER BY created_at, rowid", (sid,)):
        if r["role"] == "tool":
            try:
                d = json.loads(r["content"] or "null")
            except ValueError:
                d = None
            status[str(r["tool_call_id"])] = "error" if failed(d) else "ok"
            continue
        try:
            calls = json.loads(r["tool_calls"] or "[]")
        except ValueError:
            continue
        for c in calls if isinstance(calls, list) else []:
            if not isinstance(c, dict):
                continue
            fn = c.get("function") or {}
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except ValueError:
                args = {}
            args = args if isinstance(args, dict) else {}
            name = app.tools.display(str(fn.get("name") or c.get("name") or ""), args)
            if name and not name.startswith(("tool_search", "pam.nothing_to_do")):
                out.append((str(c.get("id")), name, args))
    lines = []
    for cid, name, args in out[-limit:]:
        st = status.get(cid, "cancelled")  # 没拿到结果的：停在这一步
        lines.append("- " + steplabel.label(name, args, status=st, lang="zh"))
    return lines


def retry_brief(app: Any, task: dict, root: str | None, prev_sid: str | None, prev_error: str | None) -> str:
    """重试那一轮的开头说明：上次做到哪、哪些对外动作已经做成（不要再做）、上次为什么停。没有任何记录时为空（和第一次一样做）。"""
    from .. import prompts

    chain = _chain(app.db, root) if root else []
    done = [x for x in chain if not _unresolved(x) and x.get("state") != "attempted"]
    unsure = [x for x in chain if _unresolved(x)]
    tried = [x for x in chain if not _unresolved(x) and x.get("state") == "attempted"]
    steps = last_steps(app, prev_sid) if prev_sid else []
    if not (done or unsure or tried or steps or prev_error):
        return ""
    text = prompts.render("task_run_retry",
                          done="\n".join(f"- {x.get('label') or x.get('tool')}" for x in done) or "（没有）",
                          steps="\n".join(steps) or "（没有记录）",
                          error=(prev_error or "没记下原因")[:300]).strip()
    if unsure:  # 上次超时、结果不确定的对外动作：不重发，写进结果请用户确认（F-2）
        text += "\n上次超时、结果不确定的对外动作（可能已经做完，不要重发，在结果里写明请用户确认）：\n" + "\n".join(f"- {x.get('label') or x.get('tool')}" for x in unsure)
    if tried:  # 上次尝试发送但失败的：不自动重发，把失败原因如实告诉用户
        text += "\n上次已尝试发送但失败的动作（不要自动重发，在结果里如实写明失败，由用户决定是否重发）：\n" + "\n".join(f"- {x.get('label') or x.get('tool')}" for x in tried)
    return text
