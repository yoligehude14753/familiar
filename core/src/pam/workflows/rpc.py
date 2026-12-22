# 工作流的 RPC workflows.*（docs/design/collab.md §4.4，契约 proto/CONTRACT.md「工作流（workflows）」）：模块关着由框架（owns.rpc）回 module_disabled。
# 用法：Rpc.__init__ 里 register(routes(app))
from __future__ import annotations

import json

from ..base.rpc_base import Route
from . import Conflict, ScriptError


def routes(app) -> "list[Route]":
    from ..base.rpc_base import RpcError, need

    def gated(fn):
        async def call(p, conn):
            try:
                return await fn(p or {}, conn)
            except Conflict as e:
                raise RpcError("conflict", str(e)) from None
            except ScriptError as e:
                raise RpcError("bad_request", str(e)) from None
        return call

    w = app.workflows

    async def list_saved(p, conn):
        return {"workflows": w.list_saved()}

    async def runs(p, conn):
        return {"runs": w.runs(status=p.get("status") or None, limit=int(p.get("limit") or 30), session_id=p.get("session_id") or None)}

    async def run_detail(p, conn):
        need(p, "run_id")
        return w.detail(p["run_id"])

    async def start(p, conn):
        need(p, "name")
        return await w.start(p.get("session_id") or app.session_store.main_session_id(), name=p["name"], args=p.get("args"))

    async def stop(p, conn):
        need(p, "run_id")
        return {"run": w.stop(p["run_id"])}

    async def pause(p, conn):  # 暂停：已派出的步骤跑完，后面的 agent() 等 unpause；不在跑回 conflict
        need(p, "run_id")
        return {"run": w.pause(p["run_id"])}

    async def unpause(p, conn):  # 继续暂停的运行（workflows.resume 是「续跑 / 重跑」，另一回事）
        need(p, "run_id")
        return {"run": w.unpause(p["run_id"])}

    async def resume(p, conn):
        need(p, "run_id")
        old = app.db.one("SELECT * FROM wf_runs WHERE run_id=?", (p["run_id"],))
        if not old:
            raise KeyError("没有这次运行")
        if p.get("fresh"):  # 「重跑」：同一个脚本从头跑，不用上次的结果

            if old["saved"] and (app.ws.root / old["script_path"]).exists():
                return await w.start(old["session_id"], name=old["name"], args=p.get("args") or json.loads(old["args"] or "{}"))
            snap = w._snap(old["run_id"])
            if not snap.exists():
                raise KeyError("上次运行的脚本已经不在了")
            return await w.start(old["session_id"], script=snap.read_text(encoding="utf-8"), args=p.get("args") or json.loads(old["args"] or "{}"))
        return await w.start(old["session_id"], resume_from=p["run_id"], args=p.get("args"))

    async def delete_saved(p, conn):
        need(p, "name")
        return w.delete_saved(p["name"])

    return [
        Route("workflows.list_saved", gated(list_saved), owner="U16-artifacts-office", kind="read"),
        Route("workflows.runs", gated(runs), owner="U16-artifacts-office", kind="read"),
        Route("workflows.run_detail", gated(run_detail), owner="U16-artifacts-office", kind="read"),
        Route("workflows.start", gated(start), owner="U16-artifacts-office", kind="write"),
        Route("workflows.stop", gated(stop), owner="U16-artifacts-office", kind="write"),
        Route("workflows.pause", gated(pause), owner="U16-artifacts-office", kind="write", audience="internal"),
        Route("workflows.unpause", gated(unpause), owner="U16-artifacts-office", kind="write", audience="internal"),
        Route("workflows.resume", gated(resume), owner="U16-artifacts-office", kind="write"),
        Route("workflows.delete_saved", gated(delete_saved), owner="U16-artifacts-office", kind="write"),
    ]
