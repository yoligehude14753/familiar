# 应用对象建好之后的接线：给别的对象的属性赋值、attach / install / register_*。App.__init__ 只构造，最后调一次 wire(app)。
# 每组函数头写前置：需要哪些成员已经构造。
from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..app import App


def build_agent(app: "App"):
    from ..ingest import recognition
    from ..store.stream_v2 import StreamRegistry
    from ..turn.agent import Agent
    from ..turn.turn_tools import ToolExecutor

    app.streams = StreamRegistry(app.bus, app.db, lambda: app.epoch, lambda node: app.auth.device(node))  # 助手正文的内存流（stream v2）：回合写、网关读，所有会话共用
    executor = app.tool_executor = app._mk(ToolExecutor)
    return app._mk(Agent, executor=executor, streams=app.streams, wait_attachments=lambda message_id: recognition.wait_for_message(app, message_id))


def wire(app: "App") -> None:
    user_stop(app)
    build_proposals(app)
    design(app)
    bus(app)
    tools(app)
    sentinel(app)
    model_gate(app)
    done_and_output(app)
    redactor(app)
    jobs(app)
    notify(app)
    hooks(app)
    loops(app)


def user_stop(app: "App") -> None:
    """需要 nodes、agent。设备回 stopped（用户在 Mac 上点停止 / Esc）：和端上 chat.cancel 同一个收尾，同一轮的后续命令不再发出（Nodes.user_stopped）。"""
    app.nodes.on_user_stop = lambda sid: app.agent.cancel(sid, how="user")


def build_proposals(app: "App") -> None:
    """需要 loops（真开 loop 时用）。提议确认卡（proactive_exits）只经注册表找处理方法，三种提议在这里明确登记。"""
    from ..mem.agents_proposals import AgentsProposals
    from ..tasking.intents import StagedIntents
    from ..tasking.loop_proposals import LoopProposals
    from ..tasking.loop_start import LoopStart

    app.agents_proposals = app._mk(AgentsProposals)  # AGENTS.md 改动提议
    app.loop_start = app._mk(LoopStart, goals=app.goals, loops=app.loops, tasks=app.tasks, sessions=app.session_store)  # 真开目标 loop 的动作（goal 工具和提议确认共用）
    app.loop_proposals = app._mk(LoopProposals, loop_start=app.loop_start)  # 目标 loop 开启提议
    app.intents = app._mk(StagedIntents)  # 同意分级：不够级的 commit 动作暂存成提议（tools.stage），他点了才回放
    app.quiet_moment.agents_proposals = app.agents_proposals
    app.loops.starter, app.loops.proposals = app.loop_start, app.loop_proposals
    app.proactive_exits.proposal_handlers.register(app.agents_proposals)
    app.proactive_exits.proposal_handlers.register(app.loop_proposals)
    app.proactive_exits.proposal_handlers.register(app.intents)


def design(app: "App") -> None:
    from ..base import design as design_mod

    design_mod.configure(app.cfg.data_dir / "design", app.cfg.workspace, app.cfg.language)
    from ..initiative import proactive_settings

    proactive_settings.bind(app)  # 安静时段学到的作息按 design 目录区分实例：要在 design 配好之后登记（A5），不能放进 Triggers 构造里
    from ..ingest import recognition

    proactive = app.proactive  # 主动发现读附件识别进度与结果：经装配接入，主动单元不直接依赖采集单元的识别模块
    proactive.upload_pending = lambda upload: recognition.pending_upload(app, upload)
    proactive.upload_note = lambda upload: recognition.note(recognition.result_for(app, recognition.UPLOAD, upload["file_id"]), "zh")


def bus(app: "App") -> None:
    """需要 modules、bus。"""
    from ..initiative import push

    app.bus.gate = app.modules.event_ok
    app.bus.stamp = push.stamp(app)
    from ..chat import card_menu

    app.bus.enrich = card_menu.enricher(app)


def tools(app: "App") -> None:
    """需要 tools；全部工具的装配表在 tool_assembly.py（顺序即登记顺序），群聊工具在它后面。"""
    from ..groups import register_tools as register_group_tools
    from .tool_assembly import install

    executor = app.tool_executor

    async def execute(call_id, name, args, ctx, message_id):
        return await executor.exec_tool(call_id, name, args, ctx, message_id)

    app.tools.execute = execute
    install(app.tools, app, executor)
    register_group_tools(app.tools)


def sentinel(app: "App") -> None:
    """需要 sentinel、tasks。"""
    s = app.sentinel
    s.lang = app.cfg.language
    s.labeler = app._approval_labels
    from ..chat import card_menu

    s.menu_fn = card_menu.for_approval
    getattr(app, "proactive_exits").menu_fn = lambda it, mutable: card_menu.for_item(app, it, mutable)
    s.tz_fn = lambda: app.tasks.tz


def model_gate(app: "App") -> None:
    """需要 llm、agent。首屏生成这类撤下的等他这一轮说完再重做（runs.toml model.preempt_on_user）。"""
    if app.cfg.resource_leases:
        from ..model.resource_lease_peer import ResourceLeaseCoordinator

        app.resource_leases = ResourceLeaseCoordinator(
            app.cfg.data_dir,
            core_id=app.keys.host_id,
            private_key=app.keys.noise_priv,
            configs=app.cfg.resource_leases,
        )
    if (gate := getattr(app.llm, "gate", None)) is not None:
        gate.user_active = app.agent.user_turn_active
        if getattr(app, "resource_leases", None) is not None:
            gate.resource_leases = app.resource_leases


def done_and_output(app: "App") -> None:
    from ..feeds import feed_output
    from ..tasking import task_done
    task_done.attach(app)
    feed_output.install(app)


def redactor(app: "App") -> None:
    from ..tools.mcp import mcp_client

    app.redactor.add_secret_source(mcp_client.secret_files)


def jobs(app: "App") -> None:
    """需要 job_manager、background、proactive、proactive_work、model_sources。"""
    from .layer_wiring import plugin_boot_hooks
    from ..model import concurrency
    from ..phone import phone_use
    from ..jobs import registry as jobs_registry
    from ..runtime import vars as runtime_vars
    concurrency.attach(app)
    jobs_registry.set_wait_expire_source(lambda: runtime_vars.resolve("PAM_JOB_WAIT_EXPIRE_S"))  # 停在等人的任务统一截止（jobs/expiry.py）
    app.job_manager.boot_table.register("phone_use.boot", lambda c: phone_use.boot(c.app), "before_net", after=("sentinel.expire_stale",), before=("subagents.recover",))

    for hook in plugin_boot_hooks():
        kw = {}
        if hook.get("before"):
            kw["before"] = hook["before"]
        if hook.get("after"):
            kw["after"] = hook["after"]
        app.job_manager.boot_table.register(hook["id"], hook["callback"], hook["phase"], **kw)
    gate = app.job_manager.gate
    gate.on_free(app.background._hand_over, ("proactive_work", "loop"))
    gate.on_free(partial(app.proactive.kick, 0), ("proactive_judge",))

    def _ingest_free() -> None:
        s = getattr(app, "ingest_summarizer", None)
        if s is not None:
            s.on_slot_free()

    gate.on_free(_ingest_free, ("ingest",))
    gate.attach()
    gate.hooks["proactive_work"] = app.proactive_work.cancel_queued
    gate.hooks["proactive_judge"] = app.proactive.cancel_waiting
    gate.hooks["loop"] = app.loops.cancel_queued  # 目标圈那张票撤了：清掉唤醒、按 every 重算下次（不然下一拍用同一个 key 又排回来，取消等于没做）


def notify(app: "App") -> None:
    from ..datalife.data_controls import install_log_ring

    app.apns.attach()
    install_log_ring()


def hooks(app: "App") -> None:
    """所有服务就绪后监听事件（含 device.data）。"""
    from ..onboarding import state as onboarding_state

    app.hooks.attach()
    onboarding_state.suppress_prior_users_first_screen(app)


def loops(app: "App") -> None:
    """需要 loops、ingest、bus。"""
    from ..mem.history_loop import install as install_history_loop
    from ..ingest.summarize import install as install_ingest_summarizer
    from ..mem.last_step import install as install_last_step
    from ..mem.portrait_loop import install as install_portrait_loop

    app.ingest_summarizer = install_ingest_summarizer(app)
    install_portrait_loop(app)
    install_history_loop(app)
    install_last_step(app)
