# 网关方法（proto/CONTRACT.md「云端浏览器」）：browser.* / browser_task.* / browser_stream.attach / computer.*，参数与返回照 Muse 前端（逆向 §1）。
# 任务 id 参数 browser_task_id 或 task_id 都收；状态机错误映射成 RpcError(code)。
# 用法：routes(app) -> [Route]，rpc.Rpc 构造时 register 进方法表
from __future__ import annotations

import json
from typing import Any

from ..base.rpc_base import Route
from .lease import LeaseError
from .runtime import ActionRefused
from .manager import get_manager


def routes(app) -> "list[Route]":
    from ..base.rpc_base import RpcError

    m = lambda: get_manager(app)  # noqa: E731

    def tid(p: dict) -> str:
        t = p.get("browser_task_id") or p.get("task_id")
        if not t:
            raise RpcError("bad_request", "缺少参数：browser_task_id")
        return str(t)

    def wrap(fn):
        async def call(p: dict, conn) -> Any:
            try:
                return await fn(p or {})
            except LeaseError as e:
                raise RpcError(e.code, str(e)) from e
            except ActionRefused as e:
                raise RpcError(e.reason, e.detail or str(e)) from e
        return call

    async def sessions(p):
        return {"sessions": m().sessions()}

    async def get(p):
        return m().get(tid(p))

    async def takeover(p):
        return await m().takeover(tid(p), p.get("viewer"))

    async def heartbeat(p):
        return await m().heartbeat(tid(p))

    async def release(p):
        return await m().release(tid(p), p.get("takeover_id"))

    async def stop(p):
        return await m().stop(tid(p))

    async def close(p):
        return await m().close(tid(p))

    async def end_and_release(p):
        return await m().end_and_release(tid(p))

    async def remove(p):
        return m().remove(tid(p))

    async def present(p):
        return await m().present(tid(p), p.get("viewer"))

    async def viewer(p):
        return await m().set_viewer(tid(p), p.get("viewer") or {})

    async def lease_info(p):
        return m().lease_info(tid(p))

    async def attach(p):
        return m().attach(tid(p))

    async def context(p):
        return m().context()

    async def subscribe(p):
        return {"subscribed": True, "event": "computer.updated"}

    async def steer(p):
        """用户在浏览器窗口上说的话（接管后插话）：走统一收话口（user_input.take，via=browser_steer），带着窗口 id 交主模型，由它用 browser.browse 接着做；
        不再直接塞进浏览器任务的指令队列（那样不过打码、不进聊天记录、主模型不知道）。"""
        from ..chat import user_input

        task = tid(p)
        e = m().entry(task)
        if (why := m().steer_refusal(e)) is not None:
            return why
        args = p.get("args")
        text = str(p.get("command") or "") + (f" {json.dumps(args, ensure_ascii=False)}" if args else "")  # args 是结构化参数，原样拼在话后面给模型看
        ack = user_input.take(app, e.parent_session_id, text, via=user_input.BROWSER_STEER, ref={"browser_task": task})
        return {"task_id": task, **ack, "steer": {"target": {"kind": "browser", "id": task}, "state": "queued"}}

    async def kill(p):
        return await m().kill(tid(p))

    async def clip_paste(p):
        return await m().clipboard_paste(tid(p), p.get("text"), p.get("takeover_id"), insert=p.get("insert", True) is not False)

    async def clip_copy(p):
        return await m().clipboard_copy(tid(p), p.get("takeover_id"))

    async def input_text(p):
        # 不走统一收话口：这是用户亲手握着控制权（我来操作）时，输入法上屏的字直接插到页面焦点处，和键盘按键同类（_user_runtime 要求用户在控制），
        # 不是对 Familiar 说的话；每次上屏都开一轮模型、还会打码，会把表单里的字打乱。要对 Familiar 说话走 browser_task.steer。
        return await m().input_text(tid(p), p.get("text"), p.get("takeover_id"))

    async def lease(p):
        return await m().lease_new(p.get("title"))

    async def set_files(p):
        ids = p.get("file_ids")
        if ids is not None and not isinstance(ids, list):
            raise RpcError("bad_request", "file_ids 必须是数组")
        return await m().set_files(tid(p), ids or [])

    async def set_upload_files(p):
        """用户在 Familiar 操作时出的选文件卡上点了一项：{browser_task_id, files: [{kind: upload, file_id} | {kind: artifact, artifact_id}], source?}。
        files 为空 = 不传。source = 被点的选项（artifact / upload / device），带文件时必填，用它找卡上那个选项的 label。
        这里只做不需要模型的校验，然后把这次点击作为一条来源是点击的用户输入交主模型（和打字同一条路）；文件由主模型调 browser give_files 填进网页。"""
        from ..chat import user_input

        files = p.get("files")
        if files is None:
            files = []
        e, files, label = m().pick_request(tid(p), files, p.get("source"))
        task = e.task.task_id
        # 忙时怎么处理交给同一个口：取设置 reply.busy_send（排队 / 并进这一轮 / 立即发送），这里不再硬编码成排队——
        # 硬编码那一份和聊天里的话不一致：设置成「插入」的用户，选完文件却排到了这一轮后面。
        ack = user_input.take(app, e.parent_session_id, label, via=user_input.CLICK, ref={"browser_task": task, "files": files})
        return {"task_id": task, **ack}

    async def file_candidates(p):
        r = m().file_candidates(tid(p), str(p.get("source") or ""), p.get("limit"), p.get("cursor"))
        return {"items": r["items"], "next_cursor": r["next_cursor"]}

    async def file_list(p):
        from pathlib import Path
        e = m().entry(tid(p))
        dl = e.runtime.downloads if e.runtime else []
        files = [{"name": d.get("name") or Path(d.get("workspace_path", "")).name,
                  "workspace_path": d["workspace_path"]}
                 for d in dl if d.get("artifact_id") and d.get("workspace_path")]
        return {"files": files}

    async def tab_list(p):
        return await m().tab_list(tid(p))

    async def tab_select(p):
        return await m().tab_select(tid(p), p.get("tab"))

    async def tab_close(p):
        return await m().tab_close(tid(p), p.get("tab"))

    return [
        Route("browser.sessions", wrap(sessions), owner="U18-browser", kind="read", audience="cli"),
        Route("browser.lease", wrap(lease), owner="U18-browser", kind="write"),
        Route("browser.file.list", wrap(file_list), owner="U18-browser", kind="read", audience="cli"),
        Route("browser_task.get", wrap(get), owner="U18-browser", kind="read", audience="cli"),
        Route("browser_task.takeover", wrap(takeover), owner="U18-browser", kind="write", audience="cli"),
        Route("browser_task.heartbeat", wrap(heartbeat), owner="U18-browser", kind="write", audience="cli"),
        Route("browser_task.release", wrap(release), owner="U18-browser", kind="write"),
        Route("browser_task.stop", wrap(stop), owner="U18-browser", kind="write"),
        Route("browser_task.close", wrap(close), owner="U18-browser", kind="write"),
        Route("browser_task.end_and_release", wrap(end_and_release), owner="U18-browser", kind="write"),
        Route("browser_task.remove", wrap(remove), owner="U18-browser", kind="write", audience="internal"),
        Route("browser_task.present", wrap(present), owner="U18-browser", kind="write"),
        Route("browser_task.viewer", wrap(viewer), owner="U18-browser", kind="write"),
        Route("browser_task.lease_info", wrap(lease_info), owner="U18-browser", kind="read", audience="cli"),
        Route("browser_task.steer", wrap(steer), owner="U18-browser", kind="write", audience="internal"),
        Route("browser_task.kill", wrap(kill), owner="U18-browser", kind="write", audience="internal"),
        Route("browser_task.set_files", wrap(set_files), owner="U18-browser", kind="write"),
        Route("browser.set_upload_files", wrap(set_upload_files), owner="U18-browser", kind="write"),
        Route("browser_task.file_candidates", wrap(file_candidates), owner="U18-browser", kind="read"),
        Route("browser_task.tab_list", wrap(tab_list), owner="U18-browser", kind="read", audience="cli"),
        Route("browser_task.tab_select", wrap(tab_select), owner="U18-browser", kind="write"),
        Route("browser_task.tab_close", wrap(tab_close), owner="U18-browser", kind="write"),
        Route("browser_task.clipboard.paste", wrap(clip_paste), owner="U18-browser", kind="write", audience="cli", timeout_s=10),
        Route("browser_task.clipboard.copy", wrap(clip_copy), owner="U18-browser", kind="write", audience="cli", timeout_s=10),
        Route("browser_task.input_text", wrap(input_text), owner="U18-browser", kind="write", audience="internal", timeout_s=10),
        Route("browser_stream.attach", wrap(attach), owner="U18-browser", kind="stream", audience="cli"),
        Route("computer.context", wrap(context), owner="U18-browser", kind="read"),
        Route("computer.subscribe", wrap(subscribe), owner="U18-browser", kind="write")]
