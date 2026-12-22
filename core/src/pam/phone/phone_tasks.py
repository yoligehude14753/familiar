# 手机任务的账（docs/design/phone-tasks.md）：每件 phone.use 派出的手机任务记一行 phone_runs——谁发起的（哪个对话、什么来源）、在哪台手机、
# 做到第几步、怎么结束的。用途：
#   1. 归属：一个对话只能停自己发起的手机任务（phone_use.stop_own / guard_invoke）；
#   2. 重启找回：在途的连同凭证（token）和排队时的派发参数（params）记在这里，Core 重启后 phone_use.recover 凭它接回手机上还在跑的、
#      照旧排排着队的；找不回的记成 interrupted（told=0，交回发起的对话说一次），phone.use status 凭这一行告诉模型做到哪；
#   3. 给界面列「手机上正在做的事」。
# 表在 db.py SCHEMA；这里不调手机，只读写库。测试：core/tests/test_phone_tasks.py
from __future__ import annotations

from ..base.outcome import OperationFailed

import json
import logging
from typing import TYPE_CHECKING

from ..base import oscompat
from ..jobs import origins
from ..store.db import now

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.phone_tasks")

LIVE = ("queued", "running", "paused")
KEEP_ENDED_S = 30 * 86400  # 结束的手机任务账留 30 天（N-D35-06），之后删行
TOKEN_KEEP_S = 3 * 3600.0  # 没做完就中断的那条留着凭证，只为手机晚连回来能接回；晚到的接回只认这么久以内发起的（= phone_use.MAX_RUN_S），过了就置空（M-08）
RESTART = "Familiar 重启"  # interrupt_stale 记的中断原因
INTERRUPTED_NOTE = ("Familiar 重启时这件手机任务中断了，手机上那件已经由 Familiar 结束、后台屏已收（不从中间续跑：屏幕状态回不去）。{where}"
                    "要接着做就重新 phone.use run（goal 里写清从当前页面接着做到哪一步）；不要问用户手机上做到哪了，也不要让用户去退 App")


def background(origin: str | None) -> bool:
    """后台来源（定时任务、目标推进、主动产出、事件触发…，按 origins 发起方表）：遇到交办的手机任务（你让它去办的）让路，不弹选择（产品 11-11 §2.3）。"""
    return origins.background(origin)


def purchase_live(app: "App") -> bool:
    """现在有没有「买 / 付」正在进行：在途的手机任务（排队、在跑、暂停——含等批准、交给用户输验证码）里有建任务时标了 intent=buy、又不是只读的。
    只看账（phone_runs.params），不读 goal 文字；主动卡的静默（card_state.buying）认这一处。判不出来按没有，不拦主动卡。"""
    db = _db(app)
    if db is None:
        return False
    try:
        for r in db.all(f"SELECT params FROM phone_runs WHERE status IN ({','.join('?' * len(LIVE))}) AND params IS NOT NULL", LIVE):
            p = json.loads(r["params"] or "{}")
            if p.get("intent") == "buy" and p.get("readonly") is not True:
                return True
    except Exception:
        log.exception("买票进行中的判断失败")
    return False


def _db(app: "App"):
    return getattr(app, "db", None)


def record(app: "App", run_id: str, node_id: str, session_id: str, origin: str, goal: str, app_hint: str | None, status: str = "running",
           params: dict | None = None) -> None:
    db = _db(app)
    if db is None:
        raise OperationFailed("failed", "手机任务账不可用，未派发")
    try:
        t = now()
        prune(app)
        with db.write() as c:
            c.execute("INSERT OR REPLACE INTO phone_runs(run_id,node_id,session_id,origin,goal,app,status,started_at,updated_at,params) VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (run_id, node_id, session_id, origin or "chat", goal[:500], (app_hint or None), status, t, t,
                       json.dumps(params, ensure_ascii=False) if params else None))
    except Exception as error:
        raise OperationFailed("failed", "手机任务待执行记录未保存，未派发") from error


def update(app: "App", run_id: str, **cols) -> None:
    """改 status / reason_code / step / last / outcome / message；status 离开 LIVE 时补 ended_at。status 只写统一词（jobs/vocab.py）。"""
    db = _db(app)
    if db is None:
        raise OperationFailed("failed", "手机任务账不可用")
    if not cols:
        return
    cols = {k: v for k, v in cols.items() if k in ("status", "reason_code", "step", "last", "outcome", "message", "app", "token", "told", "node_id")}
    if "status" in cols and cols["status"] not in LIVE:
        cols["token"] = None  # 结束了凭证就没用了，不留在库里
    if "status" in cols and cols["status"] not in LIVE:
        cols["ended_at"] = now()
    cols["updated_at"] = now()
    try:
        with db.write() as c:
            changed = c.execute(f"UPDATE phone_runs SET {', '.join(k + '=?' for k in cols)} WHERE run_id=?", (*cols.values(), run_id))
            if changed.rowcount != 1:
                raise OperationFailed("failed", "手机任务待执行记录不存在")
    except Exception as error:
        raise OperationFailed("failed", "手机任务记账失败") from error


def lookup(app: "App", run_id: str) -> dict | None:
    db = _db(app)
    if db is None or not run_id:
        return None
    try:
        return db.one("SELECT * FROM phone_runs WHERE run_id=?", (run_id,))
    except Exception:  # noqa: BLE001
        return None


def update_runtime(app: "App", run_id: str, patch: dict) -> None:
    """只改账上 params["_runtime"] 里点名的几个键（Core 自己读、从不下发手机的重启接回元信息）。

    必须事务内**读回原 params** 再合并写回：run.params 被 _revive / _saved_tier pop 过 `_runtime` / `_tier` / `_context`
    （那三个键只为接回与排档存在，不下发手机），拿它整列覆写就把接回要读的元信息连同派它那一轮的档一起抹掉了——
    这正是「重启后接不回来、档位按来源重猜」的来路。行已删 / params 读不出 → 什么也不写（这件已经收尾，没人再来接回它）。

    写失败只记日志：这份元信息只给重启接回用，写不进去不该把手上这件任务弄停（口径同 prune / made_during_run）。"""
    db = _db(app)
    if db is None or not run_id or not patch:
        return
    try:
        with db.write() as c:
            row = c.execute("SELECT params FROM phone_runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                return
            try:
                params = json.loads(row["params"] or "{}")
            except ValueError:
                return
            if not isinstance(params, dict):
                return
            old = params.get("_runtime")
            params["_runtime"] = {**(old if isinstance(old, dict) else {}), **patch}
            c.execute("UPDATE phone_runs SET params=?, updated_at=? WHERE run_id=?",
                      (json.dumps(params, ensure_ascii=False), now(), run_id))
    except Exception:  # best-effort: 只影响重启后接着算预算，任务本身照跑
        log.exception("phone %s 的重启接回元信息没写进账（只影响重启后接着算预算）", run_id)


def dispatched(app: "App", session_id: str) -> bool:
    """这个会话派出过手机任务（定时运行超时 / 失败时据此不自动整件重做：手机上可能已经对外做出去了）。"""
    db = _db(app)
    if db is None or not session_id:
        return False
    try:
        return db.one("SELECT 1 AS x FROM phone_runs WHERE session_id=? LIMIT 1", (session_id,)) is not None
    except Exception:  # noqa: BLE001
        return False


def live(app: "App", node_id: str | None = None) -> list[dict]:
    """账上在途的（排队 / 在跑 / 让路中），按发起先后；可按手机筛。"""
    db = _db(app)
    if db is None:
        return []
    q = f"SELECT * FROM phone_runs WHERE status IN ({','.join('?' * len(LIVE))})" + (" AND node_id=?" if node_id else "") + " ORDER BY started_at"
    try:
        return db.all(q, (*LIVE, *([node_id] if node_id else [])))
    except Exception:  # noqa: BLE001
        return []


def made_during_run(app: "App", at: float | None, device_id: str | None = None) -> bool:
    """这个时刻出现的东西（截图、录屏、新文件）是不是手机任务进行中留下的：at 落在某件手机任务 [开始, 结束 + media_grace_s] 里
    （device_id 给了且账上也记了手机就要对得上；没给不筛）。任务过程里手机屏上的画面是 Familiar 自己在办的事，不是他本人新给的材料 / 新背景，
    不该因此触发主动卡（11-16 真机：一张带「点支付」口吻的无关卡）。at 为空不算。"""
    db = _db(app)
    if db is None or not at:
        return False
    from ..jobs import run_center

    grace = float(run_center.limit("phone.media_grace_s", 120))
    try:
        rows = db.all("SELECT node_id, started_at, ended_at, updated_at, status FROM phone_runs WHERE started_at<=? ORDER BY started_at DESC LIMIT 50", (float(at),))
    except Exception:  # noqa: BLE001
        return False
    for r in rows:
        if device_id and r["node_id"] and r["node_id"] != device_id:
            continue
        end = now() if r["status"] in LIVE else float(r["ended_at"] or r["updated_at"] or r["started_at"])
        if float(at) <= end + grace:
            return True
    return False


def prune(app: "App") -> int:
    """删结束超过 KEEP_ENDED_S 的账（在途的、中断了还没告诉发起对话的不删）；中断的那条超过 TOKEN_KEEP_S 的凭证置空（M-08）。派新任务和 Core 启动时顺手做。返回删掉的行数。"""
    db = _db(app)
    if db is None:
        return 0
    try:
        with db.write() as c:
            n = c.execute(f"DELETE FROM phone_runs WHERE status NOT IN ({','.join('?' * len(LIVE))}) AND told=1 AND COALESCE(ended_at, updated_at)<?",
                          (*LIVE, now() - KEEP_ENDED_S)).rowcount
            # 凭证本来 35 分钟就失效（llm_proxy.TTL_S）；这里按晚接回的窗口（restart_interrupted 的 since）算，没到点的还要留着
            cleared = c.execute(f"UPDATE phone_runs SET token=NULL WHERE token IS NOT NULL AND status NOT IN ({','.join('?' * len(LIVE))}) AND started_at<?",
                                (*LIVE, now() - TOKEN_KEEP_S)).rowcount
        if cleared:
            log.info("phone_runs 清掉 %d 条中断任务留着的凭证", cleared)
        return n
    except Exception:
        log.exception("phone_runs 清理失败")
        return 0


def interrupt_stale(app: "App", keep: set[str] | None = None) -> int:
    """上次进程留下的在途手机任务没人接回（手机没连回来、旧版手机接不回）：记成 interrupted，told=0 等着告诉发起的对话。
    keep：这次进程已经接回 / 照旧排上的，不动。"""
    db = _db(app)
    if db is None:
        return 0
    rows = [r for r in live(app) if r["run_id"] not in (keep or set())]
    if rows:
        t = now()
        with db.write() as c:
            # 在跑的凭证先留着：手机晚连上时还能凭它接回（phone_use._reclaim_late）；凭证只在 llm_proxy 里登记过才有效，留在库里不放权
            c.executemany("UPDATE phone_runs SET status='failed', reason_code='interrupted', outcome='interrupted', message=?, "
                          "token=CASE WHEN status='queued' THEN NULL ELSE token END, told=0, updated_at=?, ended_at=? WHERE run_id=?",
                          [(RESTART, t, t, r["run_id"]) for r in rows])
    return len(rows)


def clear_tokens(c) -> None:
    """在途手机任务调模型的凭证置空（原则 27）：导出包 / 备份里不带。c：要清的那个库的连接（导出快照是另一个库）。"""
    c.execute("UPDATE phone_runs SET token=NULL WHERE token IS NOT NULL")


def interrupt_restored(db, message: str, c=None) -> None:
    """从备份恢复后：包里在途的手机任务记中断（手机上那件早不是这次的了，凭证也没进包），不接回、不再告诉发起的对话。c：已经在写事务里的连接。"""
    t = now()
    sql = (f"UPDATE phone_runs SET status='failed', reason_code='interrupted', outcome='interrupted', message=?, token=NULL, told=1, updated_at=?, ended_at=? "
           f"WHERE status IN ({','.join('?' * len(LIVE))})")
    if c is not None:
        c.execute(sql, (message, t, t, *LIVE))
        return
    with db.write() as cx:
        cx.execute(sql, (message, t, t, *LIVE))


def restart_interrupted(app: "App", node_id: str, since: float) -> list[dict]:
    """since 之后发起、因为 Familiar 重启没被手机及时认领而记成中断的（还留着凭证）：手机晚连上时先认领这些。"""
    db = _db(app)
    if db is None:
        return []
    try:
        return db.all("SELECT * FROM phone_runs WHERE status='failed' AND reason_code='interrupted' AND message=? AND token IS NOT NULL AND node_id=? AND started_at>? ORDER BY started_at",
                      (RESTART, node_id, since))
    except Exception:  # noqa: BLE001
        return []


def untold(app: "App", session_id: str) -> list[dict]:
    """中断了、还没告诉发起它的对话的（Mika RunRecovery：按账本去重只说一次）。"""
    db = _db(app)
    if db is None:
        return []
    try:
        return db.all("SELECT * FROM phone_runs WHERE session_id=? AND status='failed' AND reason_code='interrupted' AND told=0 ORDER BY started_at", (session_id,))
    except Exception:  # noqa: BLE001
        return []


def untold_sessions(app: "App") -> list[str]:
    db = _db(app)
    if db is None:
        return []
    try:
        return [r["session_id"] for r in db.all("SELECT DISTINCT session_id FROM phone_runs WHERE status='failed' AND reason_code='interrupted' AND told=0")]
    except Exception:  # noqa: BLE001
        return []


def interrupted_view(row: dict) -> dict:
    """phone.use status 查到的是上次进程留下的任务：照实说做到哪，并说明已经收尾。"""
    step, last = int(row.get("step") or 0), str(row.get("last") or "")
    where = f"中断前做到第 {step} 步（{last}）。" if step and last else ("中断前做到第 %d 步。" % step if step else "")
    if not (row.get("status") == "failed" and row.get("reason_code") == "interrupted"):  # 账上已经结束（做完后 Core 才重启）：只有结局，没有详细结果
        return {"run_id": row["run_id"], "status": "finished", "outcome": row.get("outcome") or "failed", "steps": step,
                "message": (row.get("message") or "") + "（详细结果在 Familiar 重启前已交回，这里只留了结局）"}
    return {"run_id": row["run_id"], "status": "finished", "ok": False, "outcome": "interrupted", "steps": step,
            "last_step": {"step": step, "text": last} if step else None, "message": INTERRUPTED_NOTE.format(where=where)}


def session_label(app: "App", session_id: str) -> str:
    """给模型 / 用户看的「哪个对话」：主聊天、旁聊标题；后台来源的写它是什么。"""
    if session_id == "main":
        return "主聊天"
    db = _db(app)
    try:
        row = db.one("SELECT title, kind FROM sessions WHERE session_id=?", (session_id,)) if db is not None else None
    except Exception:  # noqa: BLE001
        row = None
    if row and row.get("title"):
        return f"「{str(row['title'])[:30]}」"
    return {"side": "一个旁聊", "goal": "一个目标的对话"}.get((row or {}).get("kind") or "", "另一个对话")


def forget(app: "App", scope, cx=None) -> dict[str, int]:
    """遗忘钩子（手机任务账）：「忘掉 X」命中的任务，原话清掉（目标换成占位）、过程文件（截图、轨迹）删掉；删会话时它发起的、已经结束的任务连账带文件一起删。
    删文件和告诉手机删它那份（phone.runs.deleted）放在提交之后；备份包副本里只动账。"""
    
    from ..datalife.cascade import phone_run_dir
    from ..store.events import PHONE_RUNS_DELETED

    d = scope.conn(app, cx)
    if not d.has("phone_runs"):
        return {}
    n = 0
    ids: list[str] = []
    have = d.cols("phone_runs")
    if scope.matching:
        rows = scope.hit_rows(d, "phone_runs", ("goal", "outcome", "last", "message", "params"), extra=("run_id",))
        sets = {**scope.blank_sets(d, "phone_runs", ("outcome", "last", "message", "params")), **({"goal": scope.placeholder} if "goal" in have else {})}
        sql, args = scope.sql_sets(sets)
        for part in scope.chunks([r["run_id"] for r in rows]):
            with d.write() as c:
                c.execute(f"UPDATE phone_runs SET {sql} WHERE run_id IN ({','.join('?' * len(part))})", (*args, *part))
        n += len(rows)
        ids += [r["run_id"] for r in rows]
    if scope.sessions:
        for part in scope.chunks(scope.sessions):
            q = ",".join("?" * len(part))
            gone = [r["run_id"] for r in d.all(f"SELECT run_id FROM phone_runs WHERE session_id IN ({q}) AND status NOT IN ('queued','running','paused')", part)]
            with d.write() as c:
                c.execute(f"DELETE FROM phone_runs WHERE session_id IN ({q}) AND status NOT IN ('queued','running','paused')", part)
            ids += gone
            n += len(gone)

    def _files() -> None:
        for rid in ids:
            try:
                oscompat.rmtree(phone_run_dir(app, rid), ignore_errors=True)
            except ValueError:
                pass
        if ids:
            app.bus.emit(PHONE_RUNS_DELETED, {"run_ids": ids})
    if not scope.archive:
        scope.after(_files)
    scope.result["phone_run_ids"] = ids
    return {"phone": n} if n else {}
