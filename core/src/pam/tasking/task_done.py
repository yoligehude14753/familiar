# 办成了就写回记忆（主动性场景 S1 / 缺口 G28）：手机任务做成了（付完款、下了单、发出去了），或 App 通知说他自己付了款 / 下了单，
# 记一条 kind=action 的「已办成：…」，再把还写着「还没办 / 要去办」的同一件事收掉（记忆标 superseded、还开着的差一步 / 建议卡标 expired）。
# 主动判断看得到已办成（Triggers.done_recent），不再靠「7 天内办过」的指纹兜底。
# 办没办成、哪几条是同一件事都交给模型（steps/memory_done，F-08）：手机任务和订单通知不再按「支付成功 / 只查 / 付款前停 / 还没 / 打算」这类词认，
# 来源只按事实筛（手机任务结局是 done、订单类通知），把看到的原文交给模型，它交 done=true 才记、才收。
# 模型不可用，或记忆里和 Familiar 手上都没有还开着的东西（没有可收的，不问）：程序自己确定办成了的（点了付款、他批过对外动作的浏览器任务）只记「已办成」，其余不记。
# 他在聊天里说「买好了」：不再按词表筛（UNIFY-SPEC 2026-11-16）。开着的卡 / 工作单 / 跟进 / 目标的摘要在主聊天本轮上下文里（reply_tools.open_items_text），
# 主模型听他说完自己判断，调 task.mark_done（reply_tools.mark_done → 这里的 mark_done）收掉。
# 用法：await task_done.record(app, what=…, where=…, detail=…, ref=…)；phone_use 收尾时调 from_phone；attach(app) 订阅订单事件；mark_done(app, what=…, ids=[…])。
from __future__ import annotations

import logging
import re
import sqlite3
from datetime import datetime
from typing import TYPE_CHECKING, Any

from .. import prompts
from ..store.db import new_id, now
from ..jobs import bg
from ..jobs.pipeline import S, Workflow, obj

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.task_done")

ORIGIN = "familiar_action"
KINDS = ("state", "commitment", "event", "fact", "action")
DONE = obj({"done": {"type": "boolean"}, "text": S, "close_ids": {"type": "array", "items": S}}, ["done", "text", "close_ids"])


def _fallback(what: str, where: str, lang: str) -> str:
    t = re.sub(r"\s+", " ", what).strip()[:80]
    if lang == "en":
        return f"Done: {t}" + (f" (in {where})" if where else "")
    return f"已办成：{t}" + (f"（在{where}）" if where else "")


def candidates(app: "App", days: float = 30, limit: int = 60) -> list[dict]:
    """可能被这件事收掉的：最近 days 天还有效的条目里最新的 limit 条（哪条说的是「还没办」由模型看，不按词筛，F-08），加 Familiar 为这类事开着的一切（T-210）：
    还开着的卡（没处理的、确认了还在做的）、排着 / 在做的工作单、Familiar 自己建的跟进和目标。他自己建的任务 / 目标不在里面。"""
    from ..mem.memory import ACTIVE

    since = now() - days * 86400
    rows = app.db.all(f"SELECT claim_id AS id, kind, text, created_at FROM memory_claims WHERE status IN ({','.join('?' * len(ACTIVE))})"
                      f" AND kind IN ({','.join('?' * len(KINDS))}) AND created_at>? ORDER BY created_at DESC LIMIT ?",
                      (*ACTIVE, *KINDS, since, limit))
    return [r for r in rows if r["text"]] + open_things(app, days)


def open_things(app: "App", days: float = 30) -> list[dict]:
    """Familiar 为他开着的一切（candidates 的后半）：还开着的卡、排着 / 在做的工作单、Familiar 自己建的跟进和目标。reply_tools 也用它列「开着的事」。"""
    from ..base.jsonx import loads_obj
    from ..initiative.proactive_exits import OPEN_SQL, SELF_GOALS

    since = now() - days * 86400
    out: list[dict] = []
    for sql, args, row in (
        (f"SELECT item_id, seen, did, created_at FROM proactive_exits WHERE exit!='notice' AND {OPEN_SQL} AND created_at>? ORDER BY created_at DESC LIMIT 10",
         (since,), lambda r: {"id": r["item_id"], "kind": "card", "text": f"{r['seen']} → {r['did']}"}),
        ("SELECT work_id, topic, created_at FROM proactive_work WHERE status IN ('queued','running') AND created_at>? ORDER BY created_at DESC LIMIT 6",
         (since,), lambda r: {"id": r["work_id"], "kind": "work", "text": f"后台在办：{r['topic']}"}),
        ("SELECT job_id, title, done_when, created_at FROM tasks WHERE kind='agent' AND created_by='assistant' AND enabled>=0 ORDER BY created_at DESC LIMIT 6",
         (), lambda r: {"id": r["job_id"], "kind": "follow", "text": f"在跟：{r['title']}" + (f"（{r['done_when']}为止）" if r["done_when"] else "")}),
    ):
        try:
            out += [{**row(r), "created_at": r["created_at"]} for r in app.db.all(sql, args)]
        except sqlite3.OperationalError:  # 表 / 列还没建（只用记忆的测试）
            log.debug("开着的事：这一类的表还没建", exc_info=True)
        except Exception:  # 别的错不能当成「没有开着的事」：那样办成了的事收不掉、又没有一行日志
            log.warning("开着的事：读 %s 出错", sql[:40], exc_info=True)
    ids = [x["goal_id"] for x in loads_obj(app.db.kv_get(SELF_GOALS), []) if isinstance(x, dict) and x.get("goal_id")]
    if ids:
        out += [{"id": r["goal_id"], "kind": "goal", "text": f"目标：{r['title']}", "created_at": r["created_at"]}
                for r in app.db.all(f"SELECT goal_id, title, created_at FROM goals WHERE status='active' AND goal_id IN ({','.join('?' * len(ids))})", tuple(ids))]
    return out


async def record(app: "App", *, what: str, where: str = "", detail: str = "", ref: str = "", cards: list[str] | None = None, sure: bool = False,
                 seen_as: str = "") -> dict:
    """把看到的原文交给模型判断是不是办成了（F-08）；办成了记「已办成」并收掉同一件事的「还没办」。ref：来源（phone:<run_id> / obs:<id>），同一个来源只记一次。
    cards：已经知道办的就是这几张卡（在挂着卡的旁聊里办成的），办成了不靠模型挑也一定收。
    seen_as：这段原文是什么（「交给手机去做的任务」「收到的一条订单通知」），只写进给模型的输入。
    sure：程序自己确定办成了（点了付款、他批过对外动作的任务做完了）——模型不可用、或没有任何还开着的东西可收（不问）时照记，不收别的；不确定的来源这两种情况都不记。"""
    what = (what or "").strip()
    if not what:
        return {"skipped": "empty"}
    if ref and app.db.one("SELECT claim_id FROM memory_claims WHERE source_ref=? AND origin=?", (ref, ORIGIN)):
        return {"skipped": "recorded"}
    lang = "en" if app.cfg.language == "en" else "zh"
    text, close = _fallback(what, where, lang), []
    cands = candidates(app)
    if cands:
        tz = app.memory.tz
        listing = "\n".join(f"- [{c['id']}] ({c['kind']}，{datetime.fromtimestamp(c['created_at'], tz).strftime('%m-%d %H:%M')}) {c['text'][:200]}" for c in cands)
        wf = Workflow(app, "memory", "task_done")
        try:
            res = await wf.model("done", role="memory_writer", llm_kind="memory.digest", schema=DONE,
                                 task=prompts.render("steps/memory_done", today=app.memory.today(), what=(f"{seen_as}：" if seen_as else "") + what[:500],
                                                     where=where[:60], detail=detail[:600], items=listing))
            if not res.get("done"):
                wf.end("ok", "not_done")
                return {"skipped": "not_done"}
            text = re.sub(r"\s+", " ", str(res.get("text") or "")).strip()[:300] or text
            ids = {c["id"] for c in cands}
            close = [x for x in dict.fromkeys(str(i) for i in res.get("close_ids") or []) if x in ids]
            wf.end("ok", text[:200])
        except Exception as e:  # noqa: BLE001 模型不可用（StepError / LLMError …）：确定办成了的只记已办成、不收别的；其余不记
            log.warning("办没办成没判出来：%s", e)
            wf.end("failed", str(e)[:200], status="failed")
            if not sure:
                return {"skipped": "unjudged"}
    elif not sure:  # 记忆里和 Familiar 手上都没有还开着的东西：没有可收的，不为它单问一次模型
        return {"skipped": "nothing_open"}
    return _write(app, text, list(dict.fromkeys([*(cards or []), *close])), ref)


def _write(app: "App", text: str, close: list[str], ref: str) -> dict:
    from ..store.events import MEMORY_UPDATED
    from ..mem.memory_files import claim_cols

    if ref and app.db.one("SELECT claim_id FROM memory_claims WHERE source_ref=? AND origin=?", (ref, ORIGIN)):
        return {"skipped": "recorded"}  # 同一个来源只记一次：record 开头查过，但中间要等模型，同一来源两路同时进来都能通过那一次检查；落笔前在这里再认一次（同步、无空隙）
    cid, t = new_id("clm"), now()
    claims = [x for x in close if x.startswith("clm_")]
    cols = claim_cols(app)
    vals: dict[str, Any] = {"claim_id": cid, "kind": "action", "text": text, "source": f"{ref or 'task'} {datetime.fromtimestamp(t, app.memory.tz).strftime('%m-%d %H:%M')}",
                            "status": "accepted", "created_at": t, "target": "memory", "confidence": 1.0, "first_seen": t, "reinforced_at": t,
                            "explicit": 0, "hypothesis": 0, "origin": ORIGIN, "source_ref": ref or None, "observed_at": t,
                            "supersedes_claim_id": claims[0] if claims else None}
    vals = {k: v for k, v in vals.items() if k in cols}
    with app.db.write() as c:
        app.memory.claim_add(vals, c=c)
        app.memory.claims_status(claims, "superseded", c=c)
    app.memory.reindex()
    app.bus.emit(MEMORY_UPDATED, {"noted": cid, "status": "accepted", "closed": claims})
    return {"claim_id": cid, "text": text, "closed": [*claims, *close_open(app, [x for x in close if not x.startswith("clm_")], text)]}


def close_open(app: "App", ids: list[str], text: str) -> list[str]:
    """这件事办成了，Familiar 为它开着的一并收掉（T-210）：卡写「已经办好了」、工作单取消、自己建的跟进结束、自己建的目标完成。
    收一张卡时连带它的工作单 / 跟进 / 目标。返回真的收掉了的 id。"""
    from ..base.jsonx import loads_obj
    from ..initiative.proactive_exits import SELF_GOALS

    ex = getattr(app, "proactive_exits", None)
    db = app.db
    todo, done = list(dict.fromkeys(ids)), []
    for x in todo:
        try:
            if x.startswith("pci_") and ex is not None:
                r = db.one("SELECT work_id, job_id, goal_id FROM proactive_exits WHERE item_id=?", (x,))
                if ex.close_done(x, text):
                    done.append(x)
                    todo += [y for y in (r["work_id"], r["job_id"], r["goal_id"]) if y and y not in todo]
            elif x.startswith("pwk_"):
                tr = getattr(app, "proactive", None)
                if tr is not None and tr.get_work(x)["status"] in ("queued", "running"):
                    tr.work_update(x, status="cancelled")
                    done.append(x)
            elif x.startswith("job_"):
                if app.tasks.finish_done(x, text[:120]):
                    done.append(x)
            elif x.startswith("goal_") and x in {g.get("goal_id") for g in loads_obj(db.kv_get(SELF_GOALS), []) if isinstance(g, dict)}:
                if db.one("SELECT 1 AS x FROM goals WHERE goal_id=? AND status='active'", (x,)):
                    app.goals.update(x, status="completed", celebrate=False)
                    done.append(x)
        except Exception:  # 收一件失败不挡别的
            log.exception("办成了收不掉 %s", x)
    return done


def phone_done(run: Any, res: dict) -> bool:
    """手机任务值不值得拿去问「办成了没有」，只看事实：结局是 done；最后停在收银台 / 确认页又没点付款的不问（钱还没付）。
    是不是只去看了一眼、是不是他交代了停在付款前，不再按任务里的词认（F-08），连同任务原话交给模型判断。"""
    if str(res.get("outcome") or "") != "done":
        return False
    return paid(res) or (res.get("page") or {}).get("kind") not in ("checkout", "pay", "cart")


def paid(res: dict) -> bool:
    """这次手机任务点了付款按钮，或付款后核实过。"""
    pay = res.get("payment") or {}
    return bool(pay.get("tapped") or pay.get("verify"))


def _record_bg(coro: Any, what: str) -> None:
    """后台写回「已办成」：同步路径（没有事件循环）不跑；出错由 bg 统一记一行日志。"""
    bg.spawn(coro, name=f"task_done.{what}", quiet=True)


def from_phone(app: "App", run: Any) -> None:
    """phone_use 收尾时调：办成了就在后台写回（不挡收尾）。"""
    res = getattr(run, "result", None) or {}
    if getattr(run, "stopping", None) or not phone_done(run, res):
        return
    zh = app.cfg.language != "en"
    detail = str(res.get("answer") or res.get("message") or "")
    if paid(res):
        detail = (("点了付款按钮。" if zh else "The pay button was tapped. ") + detail).strip()
    _record_bg(record(app, what=str(run.goal or ""), where=str(getattr(run, "app", None) or ""), detail=detail, ref=f"phone:{run.run_id}",
                      cards=_side(app, getattr(run, "session_id", None)), sure=paid(res),
                      seen_as="交给手机去做的任务，已经做完" if zh else "a task handed to the phone, now finished"), "phone")


def _side(app: "App", sid: str | None) -> list[str]:
    """在挂着卡的旁聊里（或它派出去的子会话里）办成的：那张卡。"""
    ex = getattr(app, "proactive_exits", None)
    iid = ex.side_card(sid) if ex is not None and sid else None
    return [iid] if iid else []


def from_browser(app: "App", task_id: str, title: str, report: dict, sid: str | None = None) -> None:
    """浏览器 / 云电脑里的任务做完、而且中间他批准过对外的动作（发出去、付了款）：算办成，后台写回。只是查看 / 没批过什么的不算。
    sid：派它的会话（在挂着卡的旁聊里派的，那张卡一定收）。"""
    if str(report.get("status") or "") != "completed":
        return
    if not app.db.one("SELECT 1 AS x FROM approvals WHERE turn_id=? AND status='approved' AND audit=0 LIMIT 1", (task_id,)):
        return
    zh = app.cfg.language != "en"
    _record_bg(record(app, what=title, where="浏览器" if zh else "browser", detail=str(report.get("summary") or ""), ref=f"browser:{task_id}",
                      cards=_side(app, sid), sure=True), "browser")


def mark_done(app: "App", *, what: str, ids: list[str], ref: str = "") -> dict:
    """他说这件事已经办好了（主模型听完他的话判断后，经 task.mark_done 调到这里；是不是办成了不再按词表筛）：
    记一条「已办成」，ids 里 Familiar 为这件事开着的卡 / 工作单 / 跟进 / 目标一起收（close_open）。ref 同一个来源只记一次。不调模型。"""
    what = (what or "").strip()
    if not what:
        return {"skipped": "empty"}
    if ref and app.db.one("SELECT claim_id FROM memory_claims WHERE source_ref=? AND origin=?", (ref, ORIGIN)):
        return {"skipped": "recorded"}
    return _write(app, _fallback(what, "", "en" if app.cfg.language == "en" else "zh"), list(dict.fromkeys(ids)), ref)


def attach(app: "App") -> None:
    """订阅事件入口：订单类通知的原文交给模型看是不是在说已付款 / 已下单（他自己在 App 里付的也算），是就写回；不再按「支付成功」这类词筛（F-08）。"""
    ib = getattr(app, "inbox", None)
    if ib is None:
        return

    def on_event(ev: dict) -> None:
        if ev.get("cls") != "order" or ev.get("replay") or ev.get("direction") == "out":
            return
        body = str(ev.get("body") or ev.get("text") or "")
        if not body.strip():
            return
        name = str(ev.get("conversation") or "")
        _record_bg(record(app, what=f"{name}：{body}" if name and name not in body else body, where=str(ev.get("app") or ""), ref=f"obs:{ev.get('obs_id')}",
                          seen_as="收到的一条订单通知" if app.cfg.language != "en" else "an order notification that came in"), "order")

    ib.on(on_event)
