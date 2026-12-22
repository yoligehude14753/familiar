# 主动卡「点过之后事办得怎么样」的两个读口（不写业务，只认账上的真实状态）：
#   1. acted_state(row)：消息标签用——点过（status=acted）不等于办完，按卡上的 run_state / run_refs 取「在办 / 被停下 / 没办成 / 要你处理 / 已处理」。
#   2. reconcile(app)：对账——卡上还写着在办，对应的手机任务在账上早已终态（被停、中断、没做成）或查无此件，就把卡收成真实结果。
#      只扫「acted 且在办」的那几行，最多每 RECONCILE_EVERY_S 秒一次；有改动才写一行日志。
# 任务终态 → 卡状态的实时路径只有一个口：phone_use._card_ended / browser.manager._finish（都经 proactive_exits.run_ended_card）；
# 这里是它漏过之后（Core 重启、进程里没了这件任务、做这件事的那一轮没了）的兜底。测试：core/tests/test_card_state.py
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from ..base import card_result
from ..base.jsonx import loads_obj
from ..runtime import vars as vars_
from ..store.db import now

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.card_state")

RECONCILE_EVERY_S = 60.0  # 对账最短间隔：列卡片的入口很多，不让它们每次都扫库
ORPHAN_GRACE_S = 300.0  # 点卡后这么久账上还找不到手机任务才算查无此件（派任务和记账之间有空档）
_LAST = {"at": 0.0}


def acted_state(row: dict) -> str:
    """点过的卡在消息标签上的状态词（msg_label.STATUS 的键）：只有真办完（run_state=done / closed）或只是点开过（没有 run_state）才是「已处理」。"""
    st = row.get("run_state")
    if st in ("queued", "running"):
        refs = loads_obj(row.get("run_refs"), {})
        parts = [v for v in refs.values() if isinstance(v, dict)]
        if parts and not any(v.get("state") in ("queued", "running") for v in parts) and any(v.get("state") == "waiting" for v in parts):
            return "needs_you"
        return "doing"
    if st == "failed":
        return "stopped" if card_result.was_stopped(row.get("run_refs"), row.get("run_note")) else "failed"
    return "acted"


def phone_result(row: dict, t) -> tuple[str, str | None, str]:
    """账上一行终态的手机任务 → (卡状态, 一句原因, why 码)。t：中英文取一。和实时路径（phone_use.card_outcome）同一张表（base/card_result），
    差别只在批准类的细分（没批准 / 等批准超时 / 停在付款前）：那是跑着的那一刻才知道的，账上没有，这里不给。"""
    why = card_result.phone_why(row.get("outcome"), status=row.get("status"))
    return card_result.card(why, t, str(row.get("message") or t("手机上没做成", "It didn't work on the phone")))


def _abandoned(app: "App", ex) -> list[str]:
    """手机 / 浏览器任务停在「等你接手」的卡有期限（PAM_PROACTIVE_WAIT_CARD_S，默认 6 小时）：超过了没等到他，卡收成「没等到你，已放下」，主按钮可以再点一次。
    走 run_ended 这唯一的写口（和任务正常收尾同一条路）；任务本身不动，他之后还是能去手机上接着做。停下的时刻看 ref 的 at，老记录没有就退到点卡时间。"""
    limit, out = float(vars_.resolve("PAM_PROACTIVE_WAIT_CARD_S", None, app)), []
    for r in ex.db.all("SELECT item_id, acted_at, run_refs FROM proactive_exits WHERE status='acted' AND run_state IN ('queued','running') LIMIT 50"):  # 重读：上面刚收过尾的不再看旧值
        refs = loads_obj(r["run_refs"], {})
        for ref, v in refs.items():
            if ref == "_turn" or not isinstance(v, dict) or v.get("state") != "waiting":
                continue
            if any(x.get("state") in ("queued", "running") for k, x in refs.items() if k != "_turn" and isinstance(x, dict)):
                break  # 同一张卡上还有别的任务在跑：还没到「只剩等他」
            if now() - float(v.get("at") or r.get("acted_at") or 0) >= limit:
                ex.run_ended(r["item_id"], ref, "failed", ex._t("没等到你，已放下", "Waited for you and set it down"))
                out.append(f"{r['item_id']}/{ref}→abandoned")
    return out


def _orphans(app: "App", ex) -> list[str]:
    """卡上写着「在办」，却没有任何东西在办它（做这件事的那一轮随 Core 重启没了、用户选了「不用接着做」、排队那句不在了）→ 收成「中途中断了」，主按钮可以再点一次。
    在办的凭据只有四种：这一轮收过尾（_turn：等你回话也算）、派出去的手机 / 浏览器任务还没收尾、排队列表里还有点卡那一句、主聊天正在跑一轮。都没有、且点卡已过缓冲期才算。"""
    out: list[str] = []
    sid = app.session_store.main_session_id()
    busy = app.agent.busy(sid)
    for r in ex.db.all("SELECT item_id, acted_at, run_refs FROM proactive_exits WHERE status='acted' AND run_state IN ('queued','running') LIMIT 50"):
        refs = loads_obj(r["run_refs"], {})
        if "_turn" in refs or any(isinstance(v, dict) and v.get("state") in ("queued", "running", "waiting") for v in refs.values()):
            continue
        if time.time() - float(r.get("acted_at") or 0) < ORPHAN_GRACE_S or busy:
            continue
        if ex.db.one("SELECT 1 AS x FROM hybrid_inputs WHERE status='queued' AND json_extract(meta,'$.proactive_item')=? LIMIT 1", (r["item_id"],)):
            continue
        ex._set_run(r["item_id"], "failed", ex._t("中途中断了，没做完", "Interrupted before it finished"), refs={})
        out.append(f"{r['item_id']}/turn→failed")
    return out


def buying(app: "App") -> bool:
    """买票 / 付款正在进行（主动卡据此静默入队，proactive_exits._purchase_quiet）：手机任务账里有标了 intent=buy 的在途任务。"""
    from ..phone import phone_tasks

    return phone_tasks.purchase_live(app)


def reconcile(app: "App", force: bool = False) -> int:
    """卡上是在办、手机任务早已终态（或账上没有）→ 收成真实结果。返回改了几张卡的几项。限频：RECONCILE_EVERY_S 内再调直接返回 0（force 除外）。"""
    ex = getattr(app, "proactive_exits", None)
    t0 = time.monotonic()
    if ex is None or (not force and t0 - _LAST["at"] < RECONCILE_EVERY_S):
        return 0
    _LAST["at"] = t0
    from ..phone import phone_tasks

    fixed: list[str] = []
    try:
        rows = ex.db.all("SELECT item_id, acted_at, run_refs FROM proactive_exits WHERE status='acted' AND run_state IN ('queued','running') LIMIT 50")
        for r in rows:
            for ref, v in loads_obj(r["run_refs"], {}).items():
                if ref == "_turn" or not isinstance(v, dict) or v.get("kind") != "phone" or v.get("state") not in ("queued", "running"):
                    continue
                row = phone_tasks.lookup(app, ref)
                if row is None:
                    if time.time() - float(r.get("acted_at") or 0) < ORPHAN_GRACE_S:
                        continue
                    state, note, why = "failed", ex._t("手机任务已经不在了，没做成", "The phone task is gone; it didn't finish"), None
                elif row.get("status") in phone_tasks.LIVE:
                    continue
                else:
                    state, note, why = phone_result(row, ex._t)
                ex.run_ended(r["item_id"], ref, state, note, why)
                fixed.append(f"{r['item_id']}/{ref}→{state}")
        fixed += _abandoned(app, ex)
        fixed += _orphans(app, ex)
    except Exception:  # 对账出错不挡列卡
        log.exception("主动卡对账出错")
        return 0
    if fixed:
        log.info("主动卡对账：%d 项在办的卡其实手机任务已收尾，已收成真实结果：%s", len(fixed), "; ".join(fixed[:5]))
    return len(fixed)
