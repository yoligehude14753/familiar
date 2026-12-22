# 迭代记录域的接口（iterations.* / sessions.read）：Group §3.4 方法表。
# WP-02：会话可见性 RPC 已随单会话 Private 一起下线 —— 这个方法**不再登记**，
#        调用它走「没有这个方法」那条路（unknown_method），不是 denied / 403。
# 账本 `.familiar/iterations.jsonl` 是唯一追加写真相（红线 R-02），SQLite 的 iterations 表与 ITERATION.md 都是
# 纯函数派生的只读视图。所以这里的读走 ledger.read_events + fold（与渲染器、投影、体检同一份记录），
# 写只走 pipeline.commit_iteration（追加 → 投影 → 原子渲染 → 发事件），本文件不自己拼 MD、不自己拼 SQL 行。
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from ..base.rpc_base import Route, RpcError, need
from ..chat.session_store import resolve_session_visibility
from ..group_core.errors import GroupError
from ..group_core.principal import Action
from ..iteration import archiver, fork as fork_mod, ledger, pipeline, renderer
from ..project import service
from ..project.policy import FROZEN_CODE
from ..project.rpc import project_meta, project_row
from ..team.rpc import engine_of, fail, guard, translated

if TYPE_CHECKING:
    from ..app import App

PAGE_MAX = 200


def _at_ms(row: dict | None) -> int | None:
    created = (row or {}).get("created_at")
    return int(float(created) * 1000) if created else None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _records(row: dict) -> list[dict]:
    """账本 → 当前记录（新的在前）。坏行由 read_events 单独交回，不在这里吞。"""
    events, bad = ledger.read_events(service.ledger_path(str(row["root"])))
    return list(reversed(ledger.fold(events)))


def _iteration_payload(rec: dict, latest: dict | None = None) -> dict:
    review = rec.get("review") if isinstance(rec.get("review"), dict) else None
    if latest and latest.get("verdict"):
        review = {"id": latest.get("review_id"), "verdict": latest["verdict"], "score": latest.get("score")}
    return {"it_id": rec.get("it_id"), "project_id": rec.get("project_id"), "version": rec.get("version"),
            "parent": rec.get("parent"), "at": rec.get("at"), "by": rec.get("by"),
            "session_id": rec.get("session_id"), "summary": rec.get("summary") or "",
            "visibility": rec.get("visibility") or "team", "flags": rec.get("flags") or [],
            "changes": rec.get("changes") or [], "review": review,
            "origin_kind": rec.get("origin_kind"), "confidence": rec.get("confidence")}


def _frozen_block(app: "App", row: dict) -> None:
    """已冻结项目（fork 之后原项目只读）的写入口拦截点：对外码 project_frozen（FIX-10）。

    为什么在这里再拦一道：PolicyEngine.authorize 也会拒（同一份冻结位），但 guard 只认 §3.4 的契约码，
    遇到不认识的码会退回 not_found —— 端上就变成「找不到这个项目」，把「它被冻结了，去改派生线」这句人话吞掉。
    冻结位的真相是 project.json 的 frozen：内存表没记着（另一个进程冻的 / 刚重启）就以盘为准就地补进来。
    """
    pid = str(row.get("project_id") or "")
    engine = engine_of(app)
    record = engine.frozen_record(pid)
    if record is None:
        try:
            meta = service.load_project(str(row["root"]), strict=False) or {}
        except (GroupError, OSError, ValueError):
            meta = {}
        if meta.get("frozen") is True:
            record = engine.mark_frozen(pid, str(meta.get("frozen_reason") or "forked"), meta.get("forked_to"))
    if record is not None:
        where = record.get("forked_to") or "派生出来的新项目"
        raise RpcError(FROZEN_CODE,
                       f"这个项目已经冻结（{record.get('reason') or 'forked'}）：改动请到 {where} 那条线做，"
                       "原项目保持只读；想看两边差别用「两线对比」")


def routes(app: "App") -> "list[Route]":
    # 方法表照常登记（tests/test_modules.py 要按 owns.rpc 逐条核验），开关在 translated() 里判：
    # 模块关着时每个处理函数入口直接回 module_disabled，框架的 owns.rpc 拦截是第一道。

    async def iterations_list(p: dict, conn) -> dict:
        """{project_id, limit?, offset?} → {iterations:{items:[…],total,offset,limit}}，新的在前。"""
        need(p, "project_id")
        row = project_row(app, str(p["project_id"]))
        guard(app, conn, "iterations.list", project_id=str(row["project_id"]))
        lim = p.get("limit") if isinstance(p.get("limit"), int) and not isinstance(p.get("limit"), bool) else 20
        lim = max(1, min(int(lim), PAGE_MAX))
        off = p.get("offset") if isinstance(p.get("offset"), int) and not isinstance(p.get("offset"), bool) else 0
        off = max(0, int(off))
        recs = _records(row)
        reviews = pipeline.latest_reviews(str(row["root"]))
        items = [_iteration_payload(r, reviews.get(str(r["it_id"]))) for r in recs[off:off + lim]]
        return {"iterations": {"items": items, "total": len(recs), "offset": off, "limit": lim}}

    async def iterations_get(p: dict, conn) -> dict:
        """{project_id, it_id} → {iteration:{…}, checkpoint:{…}, lines:[…]}；lines 是 ITERATION.md 里那一段的渲染结果。"""
        need(p, "project_id", "it_id")
        row = project_row(app, str(p["project_id"]))
        guard(app, conn, "iterations.get", project_id=str(row["project_id"]))
        it_id = str(p["it_id"])
        rec = next((r for r in _records(row) if str(r.get("it_id")) == it_id), None)
        if rec is None:  # 账本里没有这条：按「没有」回，不当成项目不存在
            return {"iteration": None, "it_id": it_id}
        checkpoint = None
        try:
            from ..iteration import checkpoint as checkpoint_mod

            checkpoint = checkpoint_mod.load_checkpoint(str(row["root"]), it_id)
        except (GroupError, OSError, ValueError):  # 检查点是可选派生物：读不出来不影响看这一条
            checkpoint = None
        # 渲染期 Join：这一版的检视行来自检视任务流（最新一条 done），账本里没有检视字段。
        latest = pipeline.latest_reviews(str(row["root"])).get(it_id)
        return {"iteration": _iteration_payload(rec, latest), "checkpoint": checkpoint,
                "lines": renderer.render_block(rec, None, latest)}

    async def iterations_rebuild(p: dict, conn) -> dict:
        """{project_id} → {rebuilt:true, records, bad_lines, md, version_store}：按账本重建 ITERATION.md（手改过的会被还原），
        顺手把版本库补建一次（幂等）。

        为什么要在这里补（WP-07）：`iterations.rebuild` 是「这台机器上这个项目的账本 / 派生视图不对了」的维修入口，
        夹具导入的项目（`fixture_entry.run_fixture`，`build_changes(None, …)`）账本有行、版本库从来没建过；
        不补的话「从这一版重跑」只能一直回 not_implemented。补建只建库、不补历史提交（`first_commit=False`）：
        变更集口径与「从来没有库」时一致，下一笔真实迭代记的仍是根提交。补建失败不影响重建（结果里如实带回 error）。
        """
        need(p, "project_id")
        row = project_row(app, str(p["project_id"]))
        guard(app, conn, "iterations.rebuild", project_id=str(row["project_id"]))
        root = str(row["root"])
        events, bad = ledger.read_events(service.ledger_path(root))
        records = ledger.fold(events)
        # 重建也要带上检视（WP-03）：结论在检视任务流里，按 it_id 左连；账本里没有任何检视字段。
        # 版本库补建（WP-07）与这件事无关：只建库、不补历史提交，失败不影响重建。
        md = renderer.render_iteration_md(records, pipeline.latest_reviews(root), project_meta(row))
        path = renderer.write_md_atomic(service.iteration_md_path(root), md)
        renderer.ensure_root_symlink(root)
        store = service.ensure_version_store(root)
        return {"rebuilt": True, "records": len(records), "bad_lines": len(bad), "md": str(path),
                "version_store": store}

    async def iterations_record_manual(p: dict, conn) -> dict:
        """{project_id, summary, changes?, by?} → {iteration:{…}, receipt:{…}}：手动补记一条（D-05 的「手动补记」）。"""
        need(p, "project_id", "summary")
        row = project_row(app, str(p["project_id"]))
        _frozen_block(app, row)  # 冻结项目不许再补记（否则原项目的历史还能被就地改写）
        me = guard(app, conn, "iterations.record_manual", project_id=str(row["project_id"]))
        summary = str(p["summary"]).strip()
        if not summary:
            raise ValueError("摘要不能为空")
        changes = p.get("changes") or []
        if not isinstance(changes, list):
            raise ValueError("changes 要是数组")
        events, _bad = ledger.read_events(service.ledger_path(str(row["root"])))
        records = ledger.fold(events)
        adds = [r for r in records if r.get("op", "add") == "add"]
        it_id = pipeline.next_iteration_id(records)
        event = {
            "op": "add", "it_id": it_id, "project_id": str(row["project_id"]),
            "version": pipeline.next_version(records), "parent": (adds[-1]["it_id"] if adds else None),
            "at": _now_iso(), "by": str(p.get("by") or me.member_id or "mem_owner"),
            "session_id": None, "checkpoint": {}, "changes": [dict(c) for c in changes if isinstance(c, dict)],
            "summary": summary, "flags": ["manual"], "visibility": "team",
        }
        try:
            receipt = pipeline.commit_iteration(str(row["root"]), event, db=app.db,
                                                project_meta=project_meta(row))
        except ValueError as e:  # 账本行没通过 schema 校验（摘要超 200 字、changes 写错）：参数错
            raise ValueError(str(e)) from None
        app.bus.emit("iteration.recorded", {"project_id": str(row["project_id"]), "it_id": it_id,
                                           "version": event["version"], "at": event["at"],
                                           "summary": summary, "visibility": "team", "session_id": None})
        rec = next((r for r in _records(row) if str(r.get("it_id")) == it_id), None)
        return {"iteration": _iteration_payload(rec) if rec else None,
                "receipt": {k: receipt.get(k) for k in ("it_id", "lines", "records", "bad_lines", "md", "emitted")}}

    async def iterations_fork(p: dict, conn) -> dict:
        """{project_id, target_it_id, new_name?, input_mode?} → 从这一版重跑（FIX-10 §10）。

        返回派生结果（新项目 / 首条迭代 / 原项目冻结位 / 重跑预填 / missing）。做法在 iteration/fork.py：
        版本库在 → 按 sha 把这一版的文件树物化到 `<parent>/<name>#fork-<ver>-<n>/`（snapshot=commit）；
        版本库不在 → 按账本里这一版的文件清单 + 当前工作区构造（snapshot=ledger，取不到的文件进 missing[]）；
        新账本首行 parent 指向源迭代、version = "<ver>-r1"，然后把原项目冻成只读。
        连账本都没有 / 这一版没有文件清单才回 not_implemented + 一句人话（指向 iterations.rebuild），绝不静默成功。
        """
        need(p, "project_id", "target_it_id")
        row = project_row(app, str(p["project_id"]))
        pid = str(row["project_id"])
        # 先按读权限过 guard（私密 / 越界一律拒）。写权限在 fork_from_iteration 里判：
        # 冻结项目上的 PROJECT_WRITE 会被拦，而 fork 正是冻结项目的正当出口，不能在这里被自己挡住。
        me = guard(app, conn, "iterations.fork", action=Action.PROJECT_READ, project_id=pid)
        mode = p.get("input_mode") if isinstance(p.get("input_mode"), str) else fork_mod.DEFAULT_INPUT_MODE
        name = p.get("new_name") if isinstance(p.get("new_name"), str) else None
        try:
            result = fork_mod.fork_from_iteration(pid, str(p["target_it_id"]), me, name,
                                                 root=str(row["root"]), db=app.db, engine=engine_of(app),
                                                 input_mode=mode)
        except fork_mod.ForkRefused as e:  # not_found / not_implemented / bad_request：码与人话原样给端上
            raise RpcError(e.code, e.message) from None
        app.bus.emit("iteration.recorded", {"project_id": result.project_id, "it_id": result.it_id,
                                           "version": result.version, "at": result.at,
                                           "summary": f"从 {pid} 的 {result.target_it_id} 派生", "visibility": "team",
                                           "session_id": None})
        out = result.to_payload()
        return {"project_id": out["project_id"], "origin_project_id": out["origin_project_id"],
                "root": out["root"], "name": out["name"], "it_id": out["it_id"],
                "version": out["version"], "parent": out["parent"],
                "target_it_id": out["target_it_id"], "target_version": out["target_version"],
                "target_commit": out["target_commit"], "files": out["files"],
                "snapshot": out["snapshot"], "missing": out["missing"],
                "frozen": out["frozen"], "prefill": out["prefill"]}

    async def iterations_compare(p: dict, conn) -> dict:
        """{base_project_id, fork_project_id} → 两线对比（FIX-10 §10）：按迭代版本对齐 + 变更清单 + unified diff。

        差异取两条线都有的最新一版；非文本交付物跳过 diff 并标 binary: true。
        """
        need(p, "base_project_id", "fork_project_id")
        base = project_row(app, str(p["base_project_id"]))
        other = project_row(app, str(p["fork_project_id"]))
        guard(app, conn, "iterations.compare", project_id=str(base["project_id"]))  # project.read
        guard(app, conn, "iterations.compare", project_id=str(other["project_id"]))
        try:
            dto = fork_mod.compare_two_lines(str(base["project_id"]), str(other["project_id"]),
                                            base_root=str(base["root"]), fork_root=str(other["root"]),
                                            db=app.db)
        except fork_mod.ForkRefused as e:
            raise RpcError(e.code, e.message) from None
        out = dto.to_payload()
        return {"base": out["base"], "fork": out["fork"], "aligned_version": out["aligned_version"],
                "pairs": out["pairs"], "changes": out["changes"], "summary": out["summary"]}

    async def sessions_read(p: dict, conn) -> dict:
        """{project_id, session_id} → {session:{session_id,title,member_id,at}, messages:[{role,text,at,tool}], private:false}。
        正文来自归档（`.familiar/sessions/sess_<id>.jsonl`，工具参数已脱敏成 hsurr:）。

        WP-02（REV-03）：共享项目内 100% 全共享 —— `private` 字段保留为 `false`（端上契约不变，
        但已经不存在「本人可见」的会话）；老库里 visibility=private 的记录按全共享读（迁移日志一条）。"""
        need(p, "project_id", "session_id")
        row = project_row(app, str(p["project_id"]))
        sid = str(p["session_id"])
        srow = app.db.one("SELECT title, context, created_at FROM sessions WHERE session_id=?", (sid,))
        ctx: dict = {}
        if srow:
            try:
                got = json.loads(srow.get("context") or "{}")
            except ValueError:
                got = {}
            ctx = got if isinstance(got, dict) else {}
        index = archiver.read_index(str(row["root"]))
        entry = (index.get("sessions") or {}).get(sid) or {}
        # 可见性只在一处读（session_store.resolve_session_visibility）：旧 private 归一成全共享 + 迁移日志。
        resolve_session_visibility(ctx, sid=sid)
        guard(app, conn, "sessions.read", action=Action.SESSION_READ, project_id=str(row["project_id"]))
        if not entry:  # 没有归档：会话还没记进来（不是错误，端上显示「这段会话没有留下正文」）
            return {"session": {"session_id": sid, "title": (srow or {}).get("title") or "",
                                "member_id": ctx.get("member_id"), "at": _at_ms(srow)},
                    "messages": [], "private": False}
        path = archiver.archive_path(str(row["root"]), sid)
        records: list[dict] = []
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict):
                records.append(item)
        # 折叠规则只有一份（archiver.fold_messages）：老归档的 `t` 与新归档的 `kind` 都认，访客端点走同一份
        messages = archiver.fold_messages(records)
        return {"session": {"session_id": sid, "title": (srow or {}).get("title") or entry.get("summary") or "",
                            "member_id": ctx.get("member_id"), "at": _at_ms(srow)},
                "messages": messages, "private": False}

    return [
        Route("iterations.list", translated(iterations_list, app=app, module="iteration"), owner="U26-group-iteration", kind="read"),
        Route("iterations.get", translated(iterations_get, app=app, module="iteration"), owner="U26-group-iteration", kind="read"),
        Route("iterations.rebuild", translated(iterations_rebuild, app=app, module="iteration"), owner="U26-group-iteration", kind="write"),
        Route("iterations.record_manual", translated(iterations_record_manual, app=app, module="iteration"), owner="U26-group-iteration",
              kind="write"),
        Route("iterations.fork", translated(iterations_fork, app=app, module="iteration"), owner="U26-group-iteration", kind="write"),
        Route("iterations.compare", translated(iterations_compare, app=app, module="iteration"), owner="U26-group-iteration",
              kind="read"),
        Route("sessions.read", translated(sessions_read, app=app, module="iteration"), owner="U26-group-iteration",
              kind="read"),
    ]


__all__ = ["PAGE_MAX", "routes"]
