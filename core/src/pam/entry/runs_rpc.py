# 运行中心的接口（runs.*）：从 rpc.py 搬来（X37 批 ⑤），行为与返回结构不变。
# 块 6：参数契约写在这里（未知键拒绝 / 类型强校 / 分页钳制 / 鉴权由 rpc.call_text 统一执行），
#       参数错误统一到 bad_request（不再有 invalid_params），runs.stop 先校 kind 再做幂等停机（同样的 kind+key 再停一次回同一个结果）。

from __future__ import annotations

from ..jobs import gate_of, delegated

from ..base.rpc_base import Field, Route, RpcError, Schema, need

PIN_KINDS = ("front", "back", "none")


def stop_kinds() -> tuple[str, ...]:
    """runs.stop 认得的 kind，从三张既有的表里拼出来，不另抄一份：
    登记过的交办种类（jobs.delegated.registered_kinds）+ 定时任务这一次（scheduled）+ 闸门票的 kind（jobs.admission.GATE_KIND）
    + 运行中心行上 stop 用的 kind（jobs.ui.STOP_KIND）+ 登记表的 kind（jobs.registry.KINDS）。
    契约层的 enum 就用它：拼错的 kind（goal、subagnet…）在任何停机动作之前就被拒。"""
    from ..jobs import registry as R
    from ..jobs.admission import GATE_KIND
    from ..jobs.ui import STOP_KIND

    return tuple(dict.fromkeys((*delegated.registered_kinds(), "scheduled", *GATE_KIND, *STOP_KIND.values(), *R.KINDS)))


def routes(app) -> "list[Route]":
    stop_schema = Schema(fields={"kind": Field("str", required=True, enum=stop_kinds()), "key": Field("str", required=True),
                                 "job_id": Field("str"), "queued": Field("bool")})

    async def runs_status(p: dict, conn) -> dict:
        """只读：正在跑 / 排队的运行（各自占的资源）、模型门各后端的名额与各档排队数、后台是否总暂停。"""
        from ..jobs import run_center

        return run_center.status(app)

    async def runs_stop(p: dict, conn) -> dict:
        """停一件派出去的事（运行中心那一行、「交办的事」那一行，T-021）：command 后台命令（含落到 Mac 的）/ subagent 子任务 /
        workflow 工作流 / browser 浏览器任务（窗口收回、记已停止）/ phone 手机任务 / scheduled 定时任务的这一次（任务本身照排程）。停了不再交回。
        scheduled 的 key 是这次运行自己的 run_id（不是任务 id，也不是闸门票的 key）：业务终态只由 Tasks 的取消入口写。
        幂等（Route.idempotent_on = kind + key + job_id + 那一张票）：同一次请求再来一遍由网关回上一次的结果，不再一个成功一个 not_found；
        同一个 kind + key 但 job_id 不同的是另一件，不会被上一件的结果吞掉；排队中的票换了一张就是另一件事（见 _ticket_scope）。"""
        # queued（默认 true）：排队中 / 等算力的那件先撤掉登记（登记表 + 闸门两条路）；false = 只停在跑的那件，排队的不动（CONTRACT）
        from ..jobs import control
        from ..jobs.admission import GATE_KIND

        kind, key = str(p["kind"]), str(p["key"])  # 契约已校过：kind 非空、在 stop_kinds() 里（拼错的在这里之前就拒了）
        if kind == "scheduled":  # owner 自己的入口：先提交持久取消（运行行进终态），再发停止信号；登记表 / 闸门只投影
            if not app.tasks.stop_run(key):
                row = app.db.one("SELECT status FROM task_runs WHERE run_id=?", (key,))
                if row is not None and row["status"] == "cancelled":  # 已经停过（重启后网关的重放表里没有）：回同一个终态
                    return {"status": "cancelled", "run_id": key, "executing": False}
                raise RpcError("not_found", f"没有在跑的这次运行 {key}")
            cur = app.db.one("SELECT finished_at FROM task_runs WHERE run_id=?", (key,))
            # executing：取消已经持久提交，但执行体还在退出（取消 ≠ 退出）；端上据此显示「正在停止」还是「已停止」
            return {"status": "cancelled", "run_id": key, "executing": bool(cur is not None and cur["finished_at"] is None)}
        if p.get("queued", True):  # 排队的那两条路（登记表 / 闸门）只在 queued=true 时走；false = 只停在跑的那件
            got = control.cancel_queued(app, kind, key, str(p.get("job_id") or ""))  # 登记表认得的排队中的事（含没有闸门票的排队卡片、排着的交办）：走 owner 的收尾，父取消级联到子（jobs.control，J27）
            if got is not None:
                return {"status": got["status"], "queued": True}
            gate = gate_of(app)
            gk = key if kind != "proactive_judge" or key.startswith("trg:") else f"trg:{key}"
            if gate.queued(kind, gk) and gate.cancel(gk):  # 等算力的（任务闸门登记的）：撤掉登记、那件事记成终态
                return {"status": "cancelled", "queued": True}
        if kind not in delegated.registered_kinds():  # 排队的那条路没接住、又不是派出去的这几种
            if kind in GATE_KIND:  # 闸门这类票：现在没有这张票了（刚停过 / 已经开工 / 主人自己收了）：终态再取消回 not_found（CONTRACT runs.stop）
                raise RpcError("not_found", f"没有在排队的 {kind}")
            raise RpcError("bad_request", f"运行中心还不能单停 {kind}", param="kind")
        try:
            return await delegated.stop(app, kind, key)
        except KeyError:
            raise RpcError("not_found", f"没有这件事 {key}") from None

    def _ticket_scope(p: dict) -> str:
        """这次停止落在哪一张票上（闸门里那张票的 kind + 进队时刻）。排队是一次性消费的：同一目标下一圈重新排上就是另一张票，
        不能让上一次「已取消」的结果把它吞掉（A20-001，反复点取消却停不掉）；两个端先后点同一张票，身份不变，照旧重放。"""
        gate = gate_of(app)
        key = str(p.get("key") or "")
        tickets = getattr(gate, "tickets", None) or {}  # 没接闸门（半个 App / 测试里的假闸门）：这次不补身份，照参数重放
        t = tickets.get(key) or tickets.get(f"trg:{key}")
        return f"{t.kind}@{t.enq}" if t is not None else ""

    async def runs_reorder(p: dict, conn) -> dict:
        """排队中 / 等模型的事：先做（front）/ 往后放（back）/ 恢复默认顺序（none）。只改队列里的先后，不改档位、不打断在做的、不绕过总数上限（docs/design/task-system.md）。
        参数 {pin, job_id} 或 {pin, kind, key}（同 runs.stop 的行）。错误：not_queued（这件不在排队）、bad_request（pin 不是三选一 / 两个都没给）。"""
        from ..jobs import pins

        need(p, "pin")
        if not (p.get("job_id") or (p.get("kind") and p.get("key"))):
            raise RpcError("bad_request", "要 job_id，或 kind + key", param="job_id")
        try:
            return pins.reorder(app, str(p["pin"]), kind=str(p.get("kind") or ""), key=str(p.get("key") or ""), job_id=str(p.get("job_id") or ""))
        except pins.NotQueued:
            raise RpcError("not_queued", "这件事现在不在排队，调不了顺序") from None
        except ValueError as e:
            raise RpcError("bad_request", str(e)) from None

    runs_stop.replay_scope = _ticket_scope  # 幂等键补一截「哪一张票」：票换了的取消要真做（A20-001）

    return [
        Route("runs.status", runs_status, owner="U25-entry-shell", kind="read",  # 运行中心：正在跑 / 排队的运行与模型门（pam.run_center）
              params_schema=Schema()),  # 无参数：多余的键是端上写错了，拒掉比静默忽略好
        Route("runs.reorder", runs_reorder, owner="U25-entry-shell", kind="write",  # 排队的事先做 / 往后放 / 恢复默认顺序（pam.jobs.pins）
              params_schema=Schema(fields={"pin": Field("str", required=True, enum=PIN_KINDS), "job_id": Field("str"),
                                           "kind": Field("str"), "key": Field("str")}),
              auth_policy="owner_device"),
        Route("runs.stop", runs_stop, owner="U25-entry-shell", kind="write",  # 运行中心 / 「交办的事」一行的停止（子任务、后台命令、工作流、浏览器任务、手机任务、定时任务这一次）
              params_schema=stop_schema, idempotent_on=("kind", "key", "job_id"),
              auth_policy="owner_device"),  # 停别人的活是写操作：只有你自己登录的设备能停（内部登录 / 混合模式对端不给）
    ]
