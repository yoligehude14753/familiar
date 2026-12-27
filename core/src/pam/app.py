# App：装配 Agent Core 全部服务（db、事件总线、工作区、记忆、模型、工具、审批、agent、子 agent、presentation、任务、Feed、Ideas、主动推送、Heartbeat、Goals、产物、节点、登录）。
# 用法：app = App.open(data_dir); app.init(); ... ; await app.shutdown()
from __future__ import annotations

import logging

from . import edition
from .base import assemble, lifecycle
from .base.outcome import best_effort
from .entry.app_wiring import build_agent, wire
from .mcp_tools import McpState
from .chat.persona import Persona
from .works.artifacts import Artifacts
from .identity.auth import Auth
from .mem.alignment import Alignment
from .tools.connectors.connectors import Connectors
from .conf.config import Config, load_config
from .store import retention
from .store.db import new_id
from .store.events import EventBus
from .feeds.feed import Feed
from .mem.forget import Forget
from .tasking.goals import Goals
from .feeds.ideas import Ideas
from .model.llm import LLMClient
from .mem.memory import Memory
from .mesh.nodes import Nodes
from .entry.agent_workers import AgentWorkers
from .chat.presentations import Presentations
from .turn.reactions import Reactions
from .runtime.procs import Procs
from .guard.safety import Redactor
from .mem.relationships import Relationships
from .tasking.sentinel import Sentinel
from .tools.skills.skill_audit import SkillAudit
from .tools.skills.skills import Skills
from .chat.soul import Soul
from .mem.studying import Studying
from .tasking.goals_bookkeeping import GoalsBookkeeping
from .mem.quiet_moment import QuietMoment
from .mem.diary import Diary
from .mem.memory_portrait import Portrait
from .mem.about_you import AboutYou
from .tools.subagent.subagents import Subagents
from .tasking.tasks import Tasks
from .tools import ToolRegistry
from .store.workspace import Workspace

_log = logging.getLogger("pam.app")
INGEST_DRAIN_TIMEOUT_S = 10.0  # 关停时等回合收尾入账落盘的上限（AR-07）；和 iteration/ingestion.DRAIN_TIMEOUT_S 同口径


log = logging.getLogger(__name__)


class App(assemble.Assembler):  # _mk：按构造参数名注入 app/db/cfg/ws/bus（assemble.py）
    def __init__(self, cfg: Config, llm=None, llm_factory=None):
        self.cfg, self.boot_id = cfg, new_id("boot")  # boot_id：这一次启动的编号，只在这里生成一次，进程登记（runtime.registry）和任务登记（jobs.registry）两本账都读它（M29 A2）
        self.edition = edition.current()  # 装的是标准版还是企业版（pam.edition，FAMILIAR_EDITION）：装配第一件事就定下来，写错在这里就报
        from .store import db_salvage

        self.db, self.salvaged = db_salvage.open_db(cfg.db_path)  # 库坏了：挪开坏文件、新建、把读得出的行抢救过去（db_salvage.py）
        self.agent_db, self.agent_salvaged = db_salvage.open_agent_db(cfg.agent_db_path)  # 其他 AI 工具会话拆库（agent_sessions.db）
        # 冷初始化事务：下面整段装配（二十来个模块各自 ensure 建表）+ wire(self) 合成一笔，最后一行 done() 才 COMMIT。
        # 原来这些各自是一笔：Windows（NTFS + Defender）每笔 COMMIT 0.5–2.5 s，冷启 STEP:db-init 86 s（db.ColdInit）。
        # 事务的开 / 合只能落在赋值语句上：__init__ 的语句形状被 core/tests/test_app_wiring.py 钉死（只许给 self 赋值 / import / 一次 wire(self)）。
        self._cold = self.db.cold_init().begin()
        self.bus = EventBus(self.db)
        from .runtime.loop_monitor import LoopMonitor

        # 事件循环卡顿探针 + 压力闸门（loop_monitor.py）：构造时就有，不依赖事件循环；serve() 只负责起 run()。[net] loop_lag_warn_ms = 0 只关告警日志和抓栈
        self.loop_monitor = LoopMonitor(cfg.loop_lag_warn_ms, stall_ms=cfg.loop_stall_stack_ms, hot=True, db_stats=lambda: retention.core_db_stats(self.db))
        from .store.ledger import Ledger

        self.ledger = self._mk(Ledger)  # 统一记账：usage 表是模型用量的唯一权威记录（ledger.py，docs/design/usage-accounting.md）
        from .hybrid.workspace import Workspace as LocalWorkspace

        self.ws = self._mk(LocalWorkspace) if cfg.desktop_runtime == "local" else Workspace(cfg.workspace, cfg.language)
        from .tasking.bg_paid import AppUsage
        from .model.model_sources import LazySources

        # 模型客户端构造时就带上来源策略和用量去向（端口调用时才去取 model_sources / bg_paid / background，不再事后赋值）；llm_factory 给测试换客户端类
        self.llm = llm or (llm_factory or LLMClient)(cfg, sources=LazySources(self), usage=AppUsage(self))
        from .modules import Modules

        self.modules = self._mk(Modules)  # 功能模块开关（pam.modules，docs/design/modules.md）：各处只问 self.modules
        self.tools = ToolRegistry(gate=self.modules.tool_ok, module_on=self.modules.enabled)
        from .tools.hooks import Hooks

        self.sentinel = Sentinel(self.db, self.bus, timeout_s=cfg.approval_timeout_s, tools=self.tools)
        self.nodes = Nodes(self.db, self.bus)
        from .runtime.freeze import Freeze

        self.freeze = self._mk(Freeze)  # 恢复 / 重置进行中冻结：不起新回合、后台和定时不跑（freeze.py）
        from .tasking.background import Background
        from .runtime.drain import Drain

        self.drain = self._mk(Drain)  # 计划内重启前的排空（T-294）：不开新回合、在途的做完这一步就停
        self.background = self._mk(Background)  # 后台的活过的同一个闸：前台让路、并发、共享算力限额、总暂停（pam.background）
        from .mem.memory_guard import MemoryGuard

        self.memory_guard = MemoryGuard(self.db, cfg.data_dir)  # 记忆写手的锁和用户改动代数（整理 / 复核 / 画像 / 关系 / 摘要写回前核对）
        self.memory = self._mk(Memory)
        self.forget = self._mk(Forget)  # 遗忘（B:memory-design）
        self.presentations = self._mk(Presentations)
        self.reactions = self._mk(Reactions)  # 表情回应与引用（B:react-core）
        self.redactor = self._mk(Redactor)  # S-PV-10：已知密钥值遮盖（policies/safety.toml [secrets]）；排队迁移改写正文前要先用它遮一遍
        self.agent = build_agent(self)
        self.persona = self._mk(Persona)
        self.soul = self._mk(Soul)  # soul 状态引擎：观察事件总线发 soul.state（pam.soul）
        self.agent_workers = self._mk(AgentWorkers)  # Agent Computer durable queue：Core 子任务 producer 与认证 worker RPC 共用 SQLite 协议
        self.subagents = self._mk(Subagents)
        from .ingest.inbox import Inbox

        self.inbox = self._mk(Inbox)  # 事件入口（主动链路第一层）：观察落库后统一发 event.in，重放 / 注入也走它
        from .initiative.proactive_triggers import Triggers

        self.proactive = self._mk(Triggers)  # 主动链路：触发 + 判断 + 工作单（旧 Proactive 已下线）
        from .initiative.proactive_exits import ProactiveExits

        self.proactive_exits = self._mk(ProactiveExits, session_store=self.session_store)  # 主动出口：做完的 / 差一步的 / 建议 + 一句话通知，主聊天统一一张 proactive_card（主动性设计 §3）
        self.tasks = self._mk(Tasks)
        self.hooks = self._mk(Hooks)  # 事件钩子（T23）：建好时自己挂到事件总线观察者上
        self.feed = self._mk(Feed)
        from .feeds.feed_stream import FeedStream  # 动态无限流（feed_stream 模块）
        self.feed_stream = self._mk(FeedStream)
        self.ideas = self._mk(Ideas)
        self.goals = self._mk(Goals)
        from .tasking.loops import Loops

        self.loops = self._mk(Loops)  # 目标的 loop：工作状态、三种推进方式、系统预设目标（pam.loops）；由 tasks.Scheduler 每拍推进
        from .turn.brief import Briefs

        self.briefs = self._mk(Briefs)  # 任务理解（docs/design/intent.md）
        self.artifacts = self._mk(Artifacts)
        from .chat.search import Search

        self.search = self._mk(Search)  # 应用内搜索（A1:app-search）
        from .ingest.uploads import Uploads

        self.uploads = self._mk(Uploads)  # 用户附件（POST /v1/files，chat.stream items）
        from .identity.keys import Keys

        self.keys = Keys(cfg.data_dir)  # Noise 静态密钥与 host_id（中继寻址、客户端钉公钥）
        self.auth = self._mk(Auth)
        from .identity.access import Access

        self.access = self._mk(Access)  # 联网方式（只局域网 / 局域网+公网）与新设备登录确认
        from .mesh.self_relay import SelfRelay

        self.self_relay = self._mk(SelfRelay)  # 本机核自助开中继（手机扫码经中继接入）
        self.skills = self._mk(Skills)
        from .feeds.inspiration import Inspiration

        self.inspiration = self._mk(Inspiration)
        self.connectors = self._mk(Connectors)
        self.procs = self._mk(Procs)
        from .runtime.env import RuntimeEnv

        self.runtime_env = self._mk(RuntimeEnv)  # 运行环境管理（docs/design/runtime-environment.md）：登记、对账、池子；开关全在 runtime.toml，默认关
        from .compute_share import free_compute
        from .model.model_sources import ModelSources
        from .chat.persona import user_call_name

        self.model_sources = ModelSources(self, free_view=free_compute.state, call_name=lambda: user_call_name(self.ws.read("USER.md")))  # 设置 › 模型：用户自己的 API + key（R24），合进 cfg.providers；Redactor 按 token_file 登记 key
        from .jobs import Jobs

        self.job_manager = self._mk(Jobs)  # LLM 任务管理器（docs/design/task-system.md）：登记表 / 镜像 / 对账 / 池；没有分步开关（M44 已删）

        from .tasking.bg_paid import BgPaid

        self.bg_paid = self._mk(BgPaid)  # 后台也用付费 key：开关、所有后台共用的每日上限、按来源的用量（T-066）
        self.relationships = self._mk(Relationships)
        self.alignment = self._mk(Alignment)
        self.studying = self._mk(Studying)
        from .initiative.proactive_work import ProactiveWork

        self.proactive_work = self._mk(ProactiveWork)  # 主动产出后台执行（C1'-2）：工作单 → 真实文件进 artifacts + 挂目标
        from .initiative.proactive_deliver import ProactiveDeliver

        self.proactive_deliver = self._mk(ProactiveDeliver)  # 交付规则：一次性直接交 / 多步自动转目标 + 子目标 + 目标旁聊（design §6.16）

        from .datalife.coldstart import Coldstart

        self.coldstart = self._mk(Coldstart)  # 冷启动：画像空时的每日两问、首次打开一屏（C1'-4）
        self.goals_bookkeeping = self._mk(GoalsBookkeeping)
        self.quiet_moment = self._mk(QuietMoment)
        self.diary = self._mk(Diary)
        self.portrait = self._mk(Portrait)  # 记忆页「我了解的你」（G5）
        self.about_you = self._mk(AboutYou, guard=self.memory_guard, portrait=self.portrait)  # 记忆页「关于你」AI 部分，每天一次（mem/about_you.py）
        from .mem.memory_review import MemoryReview

        self.memory_review = self._mk(MemoryReview)  # 长期论证与更新：证据、升降级、变化记录、闲时复核（docs/design/portrait.md §C）
        from .ingest import Ingest

        self.ingest = self._mk(Ingest)  # 数据摄取层（ingest 模块，C0）：数据源、观察记录、水位、摘要钩子、TTL、整源删除
        from .ingest.android import AndroidIngest

        self.ingest_android = self._mk(AndroidIngest)  # 手机（安卓 / iPhone）device.data → observations（C0-2，docs/design/ios-node.md），device.data.publish 同步调
        from .initiative.apns import Apns

        self.apns = self._mk(Apns)  # iPhone 站外通知：push 戳放行的经 APNs 发（docs/design/push.md「iPhone（APNs）」）
        from .initiative.im_patrol import ImPatrol

        self.im_patrol = self._mk(ImPatrol)  # 消息巡检（模块 im_patrol，docs/design/im-patrol.md）：巡检补看消息、通知不显示详情 / 免打扰的提示、手机读未读的安排
        from .chat.first_screen import FirstScreen

        self.first_screen = self._mk(FirstScreen)  # 装完首屏：各源读到多少条 + 固定几条推荐（MVP A3，home.first_screen）
        self.skill_audit = self._mk(SkillAudit)
        from .workflows import Workflows

        self.workflows = self._mk(Workflows)  # 工作流脚本编排（可选模块 workflows，docs/design/collab.md §4）
        from .compute_share import ComputeShare

        self.compute_share = self._mk(ComputeShare)  # 共享算力·分享方（可选模块 compute_share，默认关；CONTRACT「共享算力 v1」）
        from .agent_ingest import AgentIngest

        self.agent_ingest = self._mk(AgentIngest)  # 其他 agent 会话持续摄取 → observations（模块 agent_ingest，C0-4）
        from .comm import Comm

        self.comm = self._mk(Comm)  # 跨会话通信 session_comm（collab.md §2，默认关；开关见 comm.enabled）；工具 comm 在 misc_tools
        from .bots import Bots

        self.bots = self._mk(Bots)  # 多 Bot（可选模块 bots，collab.md §3.2）：关着时只剩主 Bot，拼提示不变
        from .groups import Groups

        self.groups = self._mk(Groups)  # 群聊（可选模块 groups，collab.md §3.3–3.6）
        self.ingestion = self._ingestion_pipeline()  # 采集管线（Group §2.2 抽象 3 / R-03）：主循环只发「这一轮结束了」
        self.mcp = McpState()
        from .tools.mcp.mcp_oauth import MCPOAuth

        self.mcp_oauth = MCPOAuth(self)  # 远程 MCP 服务的「登录」：令牌存数据目录 mcp_auth/，起服务时自动带上
        from .hybrid import DesktopHybrid

        self.hybrid = self._mk(DesktopHybrid, executor=self.tool_executor)  # 默认关闭；网关启动后才连接云端，不在构造时改运行环境
        self.enterprise_modules = self._assemble_enterprise()  # 企业版（Enterprise）治理平面：standard 下是 ()，一个 pam.enterprise.* 都不 import
        wire(self)
        self.cold_init_done = self._cold.done()  # 装配全部成功：整段在这里 COMMIT 一次（异常时由 App.open 兜底回滚）

    @classmethod
    def open(cls, data_dir=None, llm=None, recover: bool = True) -> "App":
        from .conf.config_check import ConfigError

        # 改名迁移必须排在这里，而且只有这一处：load_config 会往数据目录里写 config.toml，App 构造时立刻打开 pam.db。
        # 排在它们之后，数据目录接管会把本进程正开着的空壳库删在脚下（写进已 unlink 的 inode），这一轮的数据静默丢掉。
        # 第一次起来（还没有 familiar.env）跑全套（服务 / App 那两步只在这时才有意义），之后只跑合并 env 与接管数据目录这两步。
        from .conf import familiar_env, pre_rename_migration, profile_seed
        from .conf.config import resolve_data_dir

        root = resolve_data_dir(data_dir)
        # 顺序跟 STEPS 一致：先接管数据目录再合并配置（反过来 env 的产物会挡住接管判据）
        steps = ("data-dir", "env") if (root / familiar_env.NAME).exists() else None
        report = pre_rename_migration.migrate(root, profile_id=profile_seed.profile_id(), steps=steps)
        blocked = list(report.get("blocked_codes") or ())
        if any(code in pre_rename_migration.HARD_BLOCK_CODES for code in blocked):
            # 认领必须现在完成而没完成（快照做不出来 / 搬了一半 / 旧 Core 还在写这份库）：
            # 宁可不启动，也不拿一个马上要被替换（或被删在脚下）的库接着跑
            reason = "；".join(report["blocked"]) or "；".join(report["errors"]) or "原因见日志"
            raise ConfigError(
                f"数据目录还没法自动搬到新位置，这次启动停下了：{reason}。"
                f"按 {root.parent / pre_rename_migration.MARK_BLOCKED} 里的记录处理完再启动（处理不了就先把那个目录挪走）。")
        if blocked:
            # two-databases / foreign-files：这次不认领（两份库只能由人选；目录里有别的东西也不动别人的文件）。
            # 跳过接管、用当前库正常启动，别把 App 变成打不开的砖；这两条由 startup_notices（core.status → 壳）报给用户。
            log.warning("数据目录这次不接管（%s）：%s。跳过接管，用当前库启动，提示经 startup_notices 给用户",
                        ", ".join(blocked), "；".join(report["blocked"]))

        try:
            cfg = load_config(root)
        except ConfigError:
            raise
        except ValueError as e:  # load_config 里点名键的 ValueError：和 config_check 的一样当配置写错
            raise ConfigError(f"配置写错了：{e}") from e
        # 两段式构造：装配整段跑在一笔冷初始化事务里（见 __init__ 的 cold_init().begin()），
        # 中途抛错时手里还拿着 app.db，能把那一笔整体回滚再关库——不然半截建表会留在库里。
        app = cls.__new__(cls)
        try:
            app.__init__(cfg, llm=llm)
        except BaseException:
            db = getattr(app, "db", None)
            if db is not None:
                db.cold_init_abort()
                db.close()
            adb = getattr(app, "agent_db", None)
            if adb is not None:
                with best_effort("初始化失败收尾时关闭 agent_sessions.db 失败不掩盖原始异常", log):
                    adb.close()
            raise
        rolled = None
        if recover:  # 上次恢复 / 重置换库到一半被杀：先回到之前，再照常初始化（data_controls.py「换库后失败 / 被杀」）
            from .datalife import data_controls

            rolled = data_controls.recover_interrupted(app)
        app.init(recover=recover)
        if rolled:
            data_controls._rollback_note(app, rolled[0], rolled[1], "Familiar 中途停了")
        if app.agent_salvaged is not None:
            from .store import db_salvage as _ds

            _ds.record_agent_salvage(app, app.agent_salvaged)
        if app.salvaged is not None:
            from .datalife import data_controls
            from .store import db_salvage

            db_salvage.announce(app, app.salvaged, data_controls.list_backups)
        elif app.agent_salvaged is not None:
            from .datalife import data_controls
            from .store import db_salvage

            db_salvage.announce(app, app.agent_salvaged, data_controls.list_backups)
        return app

    def _assemble_enterprise(self) -> tuple[str, ...]:
        """企业版服务的装配口（规范 §2.2 契约 D / WP-01）：返回本进程装上的企业版模块 id 列表。

        standard 下 edition.load_enterprise() 直接返回 ()，pam.enterprise 连 import 都不发生 ——
        这就是「模块装配器硬门控」：不是先装上再挡住，而是根本不装（管理员域、审计链、只读巡检都没有对象可登记）。
        enterprise 下先 import 骨架包，再按 edition.enterprise_modules() 逐个装配（WP-09 起往里加）。"""
        loaded = edition.load_enterprise()
        if loaded:
            _log.info("企业版装配完成：%s", "、".join(loaded))
        return loaded

    def _ingestion_pipeline(self):
        """回合收尾的采集管线（Group §2.2 抽象 3 / R-03）：账本、归档、敏感闸、检查点、渲染都归它，主循环不写这些。
        依赖还没落地 / import 失败 / 构造失败都返回 None —— 启动照常，只是回合收尾不记账本
        （turn/agent.py 里 _ingest_turn 先看 app.ingestion 在不在，再查 app.modules.enabled("iteration")）。
        外面再叠一层 IngestingPipeline（iteration/ingestion.py，AR-07）：入账任务登记在它手里，
        关停时 App.shutdown 先 drain 等在途的落盘再走常规关停（fire-and-forget 的任务不会随事件循环一起被砍掉）。"""
        import logging

        from .conf import group_variant

        if group_variant.closed("iteration"):
            # 构建变体（PAM_GROUP=0，conf/group_variant.py）：iteration 这一组功能在装配层就没了，
            # 它带的后台活（归档 / 检查点 / 渲染 / 入账排队）也一概不装 —— 不装就不会被调度，不是装了再挡。
            logging.getLogger("pam.app").info("这一份构建没有 Group（PAM_GROUP=0）：回合收尾的采集管线不装配")
            return None
        try:
            from .iteration.ingestion import IngestingPipeline
            from .iteration.pipeline import IngestionPipeline

            return IngestingPipeline(self._mk(IngestionPipeline))
        except (ImportError, OSError, ValueError, TypeError):
            logging.getLogger("pam.app").exception("采集管线没装上：回合收尾不会记账本，其余功能不受影响")
            return None

    def init(self, recover: bool = True) -> None:
        """幂等：工作区 + git、主会话、内置心跳任务、记忆索引。
        recover：收拾上个进程留下的半截（回合、工作流、点子、灵感、主动工单）。只有拿到数据目录锁的 Core 进程（pam serve / daemon，core_lock.py）传 True；
        命令行的其余命令（Core 正在跑时经回环交给它，没跑时自己开 App）不做，免得把正在跑的当成上次留下的（T-086）。"""
        with self.db.cold_init():  # 各服务的恢复步骤（改回合状态、补主会话、建心跳任务、记忆索引）合成一笔，不再逐个 COMMIT
            lifecycle.run(self, ("recover",), recover=recover)

    async def _approval_labels(self, card: dict, slots: list[dict], session_id: str | None) -> dict[str, str]:
        """Sentinel.labeler：审批卡选项文字走普通选项卡同一个出选项入口（option_agent.label_approval）。给模型看的卡只带说明事的字段、长文截断。"""
        from .turn import option_agent

        return await option_agent.label_approval(self, option_agent.approval_view(card), slots, sid=session_id, card=card)

    @property
    def epoch(self) -> str:
        return self.db.kv_get("core.epoch") or ""

    @property
    def admission(self):
        """维护准入（store/admission.py）：数据操作换库时和各写属主之间的同一道短提交门。"""
        from .store import admission

        return admission.GATE

    async def _aclose_probes(self) -> None:
        """后台探测（平台槽位 / 分享预热）先取消并等收尾：它们不受 lifecycle 管，循环一关就成了没人 await 的孤儿协程。
        服务可能还没建起来（没接线 / 局部装配的 App）：那种情况下没有探测任务，跳过，别让 close 自己炸掉。"""
        ms = getattr(self, "model_sources", None)
        aclose = getattr(ms, "aclose", None)
        if callable(aclose):
            await aclose()

    async def shutdown(self, timeout_s: float = INGEST_DRAIN_TIMEOUT_S, *, close: bool = True) -> int:
        """停机序列（AR-07）：先把在途的采集入账排空，再走常规关停（close：lifecycle 各服务按登记表倒着停）。
        返回这一趟排空了几笔入账。

        排空有上限（timeout_s，默认 10 s）：到点还没落盘就**如实报错** —— 日志记等了几秒、还剩几个、任务名，
        再把 IngestDrainTimeout 抛给调用方（关停本身照常做完，不让库停在半截）。不静默吞、不假装等过：
        少记账本是查得出来的事实，比「关得很快」重要。
        ingestion 没装配（_ingestion_pipeline 返回 None 那条路）时只记一条警告，关停照走。

        顺序固定：先收后台探测（_aclose_probes），再排空采集，最后走常规关停。反过来的话，
        探测还在跑的时候排空会被新起的请求继续塞任务，drain 永远等不到 0。"""
        await self._aclose_probes()  # 探测不受 lifecycle 管，先取消并等收尾：否则它们会在排空期间继续写
        ingestion = getattr(self, "ingestion", None)
        drained, failed = 0, None
        if ingestion is None:
            from .conf import group_variant

            if not group_variant.closed("iteration"):  # 这一份构建本来就该没有它（PAM_GROUP=0）：不算异常，不喊
                _log.warning("关停：采集管线没装配（app.ingestion is None），在途入账无从排空，直接走常规关停")
        else:
            from .iteration.ingestion import IngestDrainTimeout

            try:
                drained = await ingestion.drain(timeout_s=timeout_s)
            except IngestDrainTimeout as e:
                failed = e
                _log.error("关停：采集入账没排空（等了 %.2fs，还剩 %d 个任务：%s；上限 %.2fs）",
                           e.elapsed_s, e.pending, "、".join(e.names) or "无", e.timeout_s)
            else:
                _log.info("关停：采集入账已排空 %d 笔", drained)
        if close:
            await self.close()
        if failed is not None:  # 关停做完了再把超时抛出去：调用方（serve / 测试）拿到的是事实，不是一句「已关闭」
            raise failed
        return drained

    async def close(self) -> None:
        await self._aclose_probes()
        await lifecycle.stop(self)
        from .store import admission

        admission.GATE.reset()  # 关掉的进程不该把「资源正在被替换」的门留给同一个进程里的下一个 App
        await self._aclose_probes()  # 关停过程里服务还会调一次 sync（每次模型调用前都调），可能又起了探测：再收一次，别把它留在正要关的循环里
        db = getattr(self, "db", None)
        if db is not None:
            with best_effort("关停时关闭 pam.db 失败不影响其余收尾", log):
                db.close()
        diary = getattr(self, "diary", None)
        diary_close = getattr(diary, "close", None)
        if callable(diary_close):
            with best_effort("关停时关闭 diary.db 失败不影响其余收尾", log):
                diary_close()
        adb = getattr(self, "agent_db", None)
        if adb is not None:
            with best_effort("关停时关闭 agent_sessions.db 失败不影响其余收尾", log):
                adb.close()
