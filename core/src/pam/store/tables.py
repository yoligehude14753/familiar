"""表与键值的属主登记表（底座 U03）。只放数据，不 import 任何业务模块。

每张表、每个键值前缀在这里有唯一属主（单元 + 属主模块），并写明：属于哪一类数据（导出 / 重置怎么处理）、存不存原文、
现在「忘掉」「删会话」「删消息」会不会清它。扫描脚本 core/scripts/table_owners.py 和 core/tests/test_table_owners.py
据此检查「新表 / 新键不登记就过不了 CI，非属主写入只减不增」；数据控制（data_controls）的分类也从这里算出来。
新表新键怎么登记见 docs/design/storage.md「表与键的属主登记」。

镜像写入口 upsert_row(app, table, row) 也在这里：按行写入桌面混合对端传来的行，有属主入口的转给属主，其余按白名单列写。

这一步只登记、不改行为：on_hit / on_session / on_message 按代码现状填，现在没清的填 none（该不该清是后面遗忘钩子那一包的事）。
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass, replace
from typing import Any

def columns_of(db: Any, table: str) -> set[str]:
    """表有哪些列；没有库 / 表还没落地 / 库打不开 → 空集（投影表的属主会补，不在这里炸）。
    InterfaceError 是调用方写错 API，不在这里吞。"""
    if db is None:
        return set()
    try:
        return {str(r.get("name")) for r in db.all(f"PRAGMA table_info({table})")}
    except (sqlite3.DatabaseError, AttributeError, TypeError):
        return set()


# blank_vals 里以 "=" 开头的值是 SQL 表达式：只许字面量（'…'）、列名、数字和 ||。执行器（mem.forget_run.sql_sets）用的是同一个正则，
# 登记时（Table 构造）就按它校验，不合格的规则在 import 阶段失败，不等遗忘运行时才抛 ValueError；更复杂的清法写成属主钩子。
SAFE_BLANK_EXPR = re.compile(r"^(?:'[^']*'|[A-Za-z_][A-Za-z0-9_]*|\d+|\|\||\s)+$")

# 《数据面清册》里可写的遗忘处置（块4）。none = 不参与遗忘；keep = 参与清册但有意保留（要在 why 里写清为什么）。
FORGET_MODES = ("delete", "blank", "hook", "keep", "none")

# units.deleted 这一列的两个状态（数据面的口径，读路径与遗忘执行器共用）：1 = 系统收掉（产物或消息删了、被「忘掉这个话题」清空），
# 产物从回收站恢复时放回；2 = 用户亲手删的（不放回、同题不再写）。清原文照清，但 2 不能被改写成 1，否则会被恢复路径放回来。
SYSTEM_DELETED, USER_DELETED = 1, 2


@dataclass(frozen=True)
class Keep:
    """一张只增不减的表留多久（store.retention.prune_tables 按它定期清，批量分段、不挡写）。天数 0 = 不清；默认值写在这里，
    配置表（config_table.json）里同名的 PAM_KEEP_* 变量可以在 familiar.env 里改。账务 / 审计性质的表不要登记在这里，要先问用户。"""
    col: str                             # 按哪一列的时间（秒）算老
    delete_days: int = 0                 # 老过这么多天的行整行删
    delete_var: str = ""                 # 覆盖 delete_days 的配置表变量
    blank_days: int = 0                  # 老过这么多天的行只清正文（text_cols，清成 blank_vals 或空值），行留着
    blank_var: str = ""
    latest: str = ""                     # 非空：每个这一列取值里最新的一行永远留（它是「上一次怎样」的依据，如每个任务的最近一次运行）
    guard: str = ""                      # 额外的 SQL 条件（可用 :now），满足才清；如待复看的行不删


@dataclass(frozen=True)
class Table:
    owner: str                           # 属主单元，如 "U14"（core/UNITS.toml 的单元号）
    module: str                          # 属主模块；它所在单元里的模块都算属主
    data: str                            # user / keep / login / privacy / share / source / other：导出、导入、重置怎么处理
    text_cols: tuple[str, ...] = ()      # 存原文的列；空 = 不存原文
    on_hit: str = "none"                 # 「忘掉 X」命中时：none / delete / blank / hook / keep
    session_col: str | None = None       # 指向会话的列
    related_cols: tuple[str, ...] = ()    # 同一行还引用会话的其它列（如 comm_deliveries.to_session）：删会话时一起查
    on_session: str = "none"             # 删会话时：none / delete / null / hook / keep
    message_col: str | None = None
    on_message: str = "none"             # 删消息时：none / delete / blank（按 message_col 找到的行只清 text_cols，行留着）/ hook
    device_col: str | None = None        # 删一台设备的数据时按它删
    on_device: str = "none"              # 删一台设备的数据时：none / delete（按 device_col）/ hook
    session_where: str = ""              # on_session 的附加条件（只清符合的行），如 grants 只清 lifetime='session' 的
    blank_vals: tuple[tuple[str, str | None], ...] = ()  # on_hit="blank" 时某些列清成什么（默认：可空列置 NULL，非空列用默认值，没有默认值用空串）；"=" 开头是 SQL 表达式
    hook: str | None = None              # "pam.mem.work_graph:forget"；on_* 为 hook 时填
    why: str = ""                        # on_hit="keep"，或存原文却没清时写原因；将删清单里写删除原因
    mirror_cols: tuple[str, ...] = ()    # 混合模式镜像到对端的列白名单（原 hybrid.sessions.COLUMNS 搬到这里，是唯一来源）
    upsert: str = ""                     # 属主的镜像写入口，"属性路径"（从 app 起，如 "session_store.message_upsert_row"）；空 = 走 upsert_row 的通用实现
    created_in: str = ""                 # 建表语句不在属主模块、而是登记在这里写的模块（属主单元知情，建表棘轮不算「建在别人家」）
    append_only: bool = False            # 混合镜像里的追加表：没有跨端主键（各端自己的自增号不上线），一行的身份是（来源 Core、会话、lseq）回执；只镜像 INSERT，云端入账时另给本地号
    keep: Keep | None = None             # 保留期：登记了就由 store.retention 定期清；没登记 = 不清（有的是审计 / 账务，有的是还没定）
    host: bool = False                   # 混合模式本机的同步 / 远程调用状态（data 为 keep；重置不删、导出不带、导入不动）
    # ---- 《数据面清册》的四项（块4）：每张表在用户数据面上的位置，只在下面的 FACE 里声明一次 ----
    user_visible: bool = False           # 算不算用户可见的数据面：遗忘预览的条数、执行、核验都按它算（内部索引 / 镜像 / 审计不算）
    user_category: str = "background"    # 清册类别（mem.forget.LABELS 的键）：用户看到的「清掉了哪几类」就是这一个词
    forget_mode: str = ""                # 遗忘怎么处置：delete / blank / hook / keep / none；空 = 按 on_hit 推（见 mode）
    fk_cascade_col: str | None = None    # 按 ID 级联的列：被它指向的主键（结论 / 条目）删掉时，这些行跟着清

    def __post_init__(self) -> None:
        for column, value in self.blank_vals:
            if isinstance(value, str) and value.startswith("=") and not SAFE_BLANK_EXPR.match(value[1:]):
                raise ValueError(f"blank_vals 的 SQL 表达式执行器不接受（{column}: {value!r}）：只许字面量、列名、数字和 ||，更复杂的清法改走 hook")
        if self.forget_mode and self.forget_mode not in FORGET_MODES:
            raise ValueError(f"{self.forget_mode!r} 不是 forget_mode：只能是 {FORGET_MODES}")

    @property
    def mode(self) -> str:
        """遗忘处置的唯一口径：清册写了就用清的，没写按 on_hit 推（两者都不是第二份数据）。"""
        return self.forget_mode or self.on_hit


@dataclass(frozen=True)
class KvPrefix:
    owner: str                           # 属主单元
    module: str                          # 属主模块
    data: str                            # setting / keep / privacy / source / drop / state（取代 data_controls 的五组 *_KV；state = 都不是）
    per_session: bool = False            # 键形如 <前缀><会话号>
    holds_text: bool = False             # 值里有原文
    hook: str | None = None
    readers: tuple[str, ...] = ()        # 允许读它的其它模块（跨单元读要点名）
    deferred: bool = False                 # 属主单元暂缓（U22）或将删：不参与「只减不增」的收紧
    why: str = ""                        # 将删清单里写删除原因


# 允许按登记表通用处理任意表的模块：展开不出表名的写入只许出现在这里（和 db.py）
GENERIC = ("datalife.data_controls", "store.db_salvage", "store.db_maint", "store.retention", "mem.forget_run", "store.tables", "store.agent_sessions")

_SESSION_MIRROR = {  # 固定列白名单：已部署版本没有的迁移列不接收，不凭请求扩充表结构（原 hybrid.sessions.COLUMNS，X19 搬进来）
    "sessions": "session_id kind title parent_id context summary pinned archived created_at updated_at depth seen_at manual_unread archived_at pinned_at next_message_seq settled_turn_seq",
    "messages": "message_id session_id role content tool_calls tool_call_id name reply_to meta compacted created_at reply_target updated_at session_seq",
    "compactions": "compaction_id session_id first_message_id last_message_id replaced summary_message_id summary_text flushed model created_at first_seq last_seq",
    "todos": "session_id items updated_at",
    "presentations": "presentation_id kind data session_id message_id state created_at updated_at state_seq",
    "approvals": "approval_id tool payload scope origin session_id status decision edited_payload reason created_at decided_at card message_id job_id idea_id turn_id audit",
    "message_reactions": "message_id by emoji emoji_key noted_key noted_emoji session_id updated_at",
    "uploads": "file_id session_id name mime size path created_at",
    "subagents": "agent_id parent_session_id session_id depth title task status result error delivered model created_at finished_at",
    "usage": "session_id role model prompt_tokens completion_tokens ts",
}


def _mirror(t: str) -> tuple[str, ...]:
    return tuple(_SESSION_MIRROR[t].split())


_CHAT_KEPT = "消息行不删；正文、工具参数和 meta（含 reasoning）命中的行由 chat.sessions.forget 钩子按行删（forget.CHAT_KEPT），压缩摘要也在那里清"
_FOLLOWUP = "命中只列为「后续事项」交还用户，不改（forget.FOLLOWUP_NOTE）"
_HOST = {
    "session_owner": "云端：每个会话现在谁有写权、到第几个 epoch。删了 epoch 从头数，Mac 上旧 epoch 的迟到写入会被当成新的接受",
    "session_push_receipts": "云端：Mac 推过来的每批行的回执（按来源 Core、会话、lseq 去重）。删了 Mac 重推时会把重置前的旧行再写回来",
    "remote_calls": "云端：替 Mac 执行的工具调用，同一个 rc_id 不重跑。删了 Mac 重连续传时会把发消息、付款这类调用再做一遍",
    "remote_outbox": "云端：发给 Mac、Mac 还没确认收到的私有帧（tools.resume 靠它补发）",
    "remote_approvals": "云端：远程调用的审批决定，按 approval_id 幂等",
    "session_log": "Mac：本机持有的会话里还没上送云端的变更。属于云端那边的会话，本机重置不该吞掉",
    "session_local_owner": "Mac：本机拿到的会话租约（每次进程启动清空重领），只对这一对 Core 有意义",
    "session_log_ack": "Mac：上送进度",
    "session_log_control": "Mac：触发器开关单行（applying）。被删了 (SELECT applying …)=0 恒为假，之后的会话变更全都不再记，上送悄悄停掉",
    "pending_remote_calls": "Mac：发给云端还没拿到结果的调用，重连后按 rc_id 接着要结果",
    "remote_approval_links": "Mac：本机审批卡 ↔ 云端 rc_id 的对应、决定发出去没有",
    "hybrid_turns": "本机正在跑的回合状态。包里带过来的 running 会让恢复后的会话一直显示「正在回复」",
}


def _host(owner_module: str, name: str, **kw) -> Table:
    return Table("U07", owner_module, "keep", why=_HOST[name], host=True, **kw)


# ======================================================================== 表（正式登记）
TABLES: dict[str, Table] = {
    # ---- U03 存储底座
    "kv": Table("U03", "store.db", "other", why="键值表：按前缀分属主，见下面的 KV；导出 / 重置按 KV 的 data 分类"),
    "events": Table("U03", "store.events", "other", text_cols=("payload",), on_hit="delete", session_col="session_id", on_session="hook", on_message="hook",
                    hook="pam.store.events:forget", why="事件日志：不导出，导入 / 重置清空。忘掉 X 删命中的行；删会话 / 删消息走 events.forget（sessions.updated 留着）"),
    # ---- U05 跨 Core 模型资源租约（独立租约库 resource_leases.db，不在 pam.db）
    "resource_capacities": Table("U05", "model.resource_lease_store", "other",
                                 why="跨 Core 模型资源容量声明：独立租约库进程协调状态，不存对话原文"),
    "resource_leases": Table("U05", "model.resource_lease_store", "other",
                             why="跨 Core 模型资源租约台账：独立租约库进程协调状态，不存对话原文"),
    "resource_peer_nonces": Table("U05", "model.resource_lease_store", "other",
                                  why="跨 Core 租约签名防重放 nonce 窗口：独立租约库短暂防重放状态，不存对话原文"),
    # ---- U25 远程 Agent Worker 登记与持久任务队列
    "agent_worker_nodes": Table("U25", "entry.agent_workers", "keep",
                                why="已登记 Agent Worker 能力与并发上限：本机节点登记，同 devices 不导出、重置保留"),
    "agent_worker_tasks": Table("U25", "entry.agent_workers", "login",
                                text_cols=("payload", "progress_json", "result_json", "error"),
                                on_hit="blank", blank_vals=(("payload", "{}"), ("progress_json", "null")),
                                session_col="parent_session_id", on_session="delete",
                                why="Agent Worker 持久任务队列与租约状态：本机运行时调度账本，不导出、导入不覆盖、重置清空"),
    # ---- U05 模型 / 作业运行账（usage 的属主模块 ledger 现在登记在 U03，随模块搬家对齐）
    "usage": Table("U05", "store.ledger", "user", session_col="session_id", on_session="null", mirror_cols=_mirror("usage"), append_only=True,
                   why="用量账不存原文；删会话时行保留、会话号置空，用量总数才和上游账单对得上"),
    "workflow_runs": Table("U09", "jobs.pipeline", "user", text_cols=("summary", "outcome"), on_hit="blank",
                           keep=Keep("started_at", 180, "PAM_KEEP_WORKFLOW_RUNS_DAYS", latest="workflow")),
    "workflow_steps": Table("U09", "jobs.pipeline", "user", text_cols=("output", "error"), on_hit="blank", blank_vals=(("output", '{"removed": true}'), ("error", None)),
                            keep=Keep("started_at", 180, "PAM_KEEP_WORKFLOW_STEPS_DAYS", 30, "PAM_KEEP_WORKFLOW_STEPS_TEXT_DAYS")),
    # ---- U06 身份与访问
    "auth_tokens": Table("U06", "identity.auth", "keep"),
    "auth_throttle": Table("U06", "identity.auth_security", "keep", why="登录限速计数，属登录态：重置保留、不导出"),
    "devices": Table("U06", "identity.auth", "keep"),
    # ---- U26 Familiar Group（团队核，B1 / T-110）：五个域模块的 15 张表一次登记完，属主单元统一是 U26
    # （UNITS.toml 里 group_core / team / project / iteration / review / share_sync 都登记在「U26 Familiar Group（团队核）」下）。
    # module 记真正的写入口模块；created_in 记 DDL 真正落在哪个模块（只在该模块不是属主模块时才写）：
    #   teams / members / audit_events —— DDL 与写入口都在 team/store.py（module 与 created_in 同值）；
    #   projects / project_members —— DDL 在 project/service.py（WP-02：路径级 ACL 表已下线，不再登记）；
    #   iterations / checkpoints / it_sessions（iteration.pipeline）、reviews*（review.rpc）、bundles / sync_jobs（share_sync.rpc）、
    #   share_links（share_sync.links）—— 各域自己的 store 还没落地，DDL 暂时由 team/store.py 的 _GROUP_DDL 建，
    #   所以 created_in 写 team.store。各域 store 落地后把建表语句搬过去、只改这一行的 created_in，表结构与 data 分类不动。
    "teams": Table("U26", "team.store", "user", created_in="team.store",
                   why="团队的归属与名字（team_id / name / kind）。没有会话列、不存原文；导出随用户数据"),
    "members": Table("U26", "team.store", "user", created_in="team.store",
                     why="成员身份：显示名、角色、状态、邀请哈希、口令哈希。口令与恢复码只存哈希、不存原文；"
                         "邀请哈希是链接的 sha256（明文只在生成时回给用户一次）；导出随用户数据"),
    "audit_events": Table("U26", "team.store", "user", created_in="team.store",
                          why="只追加的团队审计：动作名、成员号、设备号、目标号、结果码，meta_json 是键值元数据（不含正文）。"
                              "audit(db, …) 是唯一写入口；追责依据，「忘掉 X」与删会话都不清它（没有会话列）"),
    "participant_invites": Table("U26", "team.participant", "other", session_col="session_id", on_session="delete",
                                 why="单会话参与者邀请（只存 token_sha、owner_core/session_id 绑定、有效期与使用/撤销时间；"
                                     "邀请明文只在创建响应返回一次，不存原文）"),
    "participants": Table("U26", "team.participant", "other", session_col="session_id", on_session="delete",
                          why="单会话参与者（只存 credential_sha、owner_core/session_id、显示名、状态与时间；"
                              "凭据明文只在兑换响应返回一次，不存原文，重连凭据持续到 Owner 撤销）"),
    "iterations": Table("U26", "iteration.pipeline", "share", created_in="team.store",
                        why="iterations.jsonl 的只读投影（账本是唯一真相，这张表可随时 rebuild）：摘要与检查点都是账本行的副本，"
                            "由 iteration 模块重建，不做行级遗忘；按项目级导出"),
    "checkpoints": Table("U26", "iteration.pipeline", "share", created_in="team.store",
                         why="迭代检查点快照（首轮指令、输入文件、模型、工具白名单）：账本行的副本，随项目导出、可重建"),
    "it_sessions": Table("U26", "iteration.pipeline", "share", created_in="team.store",
                         why="迭代 ↔ 会话归档的对应（visibility / 归档路径 / 大小），不存会话正文；private 的正文在归档里按 404 语义保护"),
    "reviews": Table("U26", "review.rpc", "share", created_in="team.store",
                     why="检视报告投影（review.json 的副本：结论、分数、成本、限制）：报告本身是文件，这张表只给列表与筛选用，可重建"),
    "review_findings": Table("U26", "review.rpc", "share", created_in="team.store",
                             why="检视结论的逐条问题（轴、严重度、证据引用）：review.json 的副本，随项目导出"),
    "review_feedback": Table("U26", "review.rpc", "share", created_in="team.store",
                             why="成员对检视结论的反馈（谁、什么结论、一句备注）：随项目导出，可删除"),
    "bundles": Table("U26", "share_sync.rpc", "other", created_in="team.store",
                     why="同步包的元数据（bundle.json 的副本：ledger_upto、sha、签名、对象清单）：同步中间物，不进用户导出、不进账本"),
    "sync_jobs": Table("U26", "share_sync.rpc", "other", created_in="team.store",
                       why="断点续传的进度（偏移、总量、状态）：本机传输状态，不进用户导出、重置清空即可重传"),
    "share_links": Table("U26", "share_sync.links", "other", created_in="team.store",
                         why="访客只读链接（token 的 sha256、范围、撤销时间）：能力凭据，不进用户导出；撤销靠 revoked_at"),
    "projects": Table("U26", "project.service", "share", created_in="project.service",
                      why="项目身份与策略投影（project.json 是唯一真相，这张表是只读投影，可随时重建）：名字、根目录、属主、可见性、quota"),
    "project_members": Table("U26", "project.service", "share", created_in="project.service",
                             why="项目成员与角色（member_id / role）：project.json 的副本，按项目级导出、可重建"),
    "login_events": Table("U06", "identity.auth_security", "keep", why="登录事件，属登录态：重置保留、不导出"),
    # ---- U07 设备网络与中继（桌面混合 desk_hybrid 的 14 张表已移到下面的 PENDING_DROP_TABLES；hybrid_inputs 是回合排队，不属混合模式，归回合单元 U13）
    "nodes": Table("U07", "mesh.nodes", "keep"),
    # ---- U08 运行环境
    "bg_procs": Table("U08", "runtime.procs", "user", text_cols=("command", "result"), on_hit="hook", session_col="session_id", on_session="hook", hook="pam.runtime.procs:forget"),
    # ---- U10 记忆与遗忘
    "goal_learning": Table("U10", "mem.studying", "user", why="briefs 是次数（INTEGER），表里不存原文"),
    "history_candidates": Table("U10", "mem.history_loop", "user", text_cols=("name", "items", "progress"), on_hit="blank", device_col="device", on_device="delete"),
    "history_projects": Table("U10", "mem.history_loop", "user", text_cols=("name", "goal", "progress", "blocker", "next", "open"), on_hit="hook",
                              device_col="device", on_device="delete", hook="pam.mem.history_loop:forget"),
    "memory_changes": Table("U10", "mem.memory_review", "user", text_cols=("text", "reason"), on_hit="hook", hook="pam.mem.memory_source:forget"),
    "memory_claims": Table("U10", "mem.memory", "user", text_cols=("text", "quote", "topic", "target", "evidence", "basis", "last_error", "retract_reason"),
                           on_hit="hook", hook="pam.mem.memory_source:forget"),
    "memory_corrections": Table("U10", "mem.memory_infer", "user", text_cols=("text", "topic"), on_hit="hook", hook="pam.mem.memory_source:forget"),
    "memory_evidence": Table("U10", "mem.memory_review", "user", on_hit="hook", hook="pam.mem.memory_source:forget", why="不存原文；随它指向的结论、来源消息删"),
    "forget_block": Table("U10", "mem.forget_block", "privacy", text_cols=("term", "label", "exclude"), on_hit="keep",
                          why="遗忘禁用表：用户确认过要忘掉的说法，写记忆前都查它；删了它忘掉的东西会被记回来"),
    "memory_items": Table("U10", "mem.memory", "user", text_cols=("text",), on_hit="hook", on_device="hook", hook="pam.mem.memory_source:forget"),
    "memory_recall_log": Table("U10", "mem.memory", "other", text_cols=("query",), on_hit="delete", session_col="session_id", on_session="delete",
                               keep=Keep("at", 30, "PAM_KEEP_MEMORY_RECALL_DAYS"),
                               why="注入留痕：哪一轮把哪条记忆带进了 prompt。不存记忆正文（ref 是编号）；query 是他的原话，算原文，所以忘掉命中删行、删会话跟着删"),
    # 放在 memory_items 之后：钩子要在条目删完以后，把源已经没了的索引行一起清（索引里存的是整段原文，不等 reindex）
    "memory_fts": Table("U10", "mem.forget_run", "other", text_cols=("text", "topic"), on_hit="hook", hook="pam.mem.memory:forget",
                        why="全文索引：存着条目 / 结论 / 文件分块的整段原文（topic / bigrams 是检索投影）。遗忘当下由钩子删命中的行和源已没了的行（不等 reindex），再按持久标记重建；导出 / 重置不单独处理"),
    "people_same": Table("U10", "mem.people_graph", "user", text_cols=("a", "b", "reason", "page", "extra"), on_hit="hook", hook="pam.mem.people_graph:forget"),
    "people_seen": Table("U10", "mem.people_graph", "user", text_cols=("name", "place"), on_hit="hook", hook="pam.mem.people_graph:forget"),
    "work_links": Table("U10", "mem.work_graph", "user", text_cols=("evidence",), on_hit="hook", on_device="hook", hook="pam.mem.work_graph:forget"),
    "work_nodes": Table("U10", "mem.work_graph", "user", text_cols=("name", "aliases", "what"), on_hit="hook", hook="pam.mem.work_graph:forget"),
    # 块4：遗忘的不可逆墓碑 / 文件清理的补偿队列 / 只追加的删除审计。三张表由 forget_run 自己建（db.ensure），
    # 遗忘、reindex 回放、恢复备份、会话 / 目标 / 任务删除都读它。
    "forget_tombstones": Table("U10", "mem.forget_run", "privacy", text_cols=("term",), on_hit="keep",
                               why="遗忘墓碑：删过一次的说法（≥2 字）和结论编号。删了它，重建索引和恢复旧备份会把忘掉的内容写回来；"
                                   "隐私表，换库时和包里的取并集、重置不删", created_in="store.db"),
    "forget_compensation": Table("U10", "mem.forget_run", "keep", on_hit="keep",
                                 why="文件清理失败的持久补偿队列（只记路径、行号和摘要哈希，不存原文）：本机待办，不导出、不随包覆盖，"
                                     "重置也留着等下一次清；墓碑还在，所以队列没跑完之前索引和备份都不会把内容带回来", created_in="store.db"),
    "data_audit_log": Table("U10", "mem.forget_run", "keep", on_hit="keep",
                            why="只追加的删除审计（时间 / 类别 / 条数 / 摘要哈希，不含原文）：触发器禁止 UPDATE 和 DELETE，"
                                "遗忘清单里它是 keep，所以自己也不清它", created_in="store.db"),
    # ---- U11 摄入
    # agent_sessions.db（v3 拆库）：其他 AI 工具会话的观察 / 正文 / 来源水位 / 文件水位；属主 U11，建表语句在 store.agent_sessions
    "agent_observations": Table("U11", "ingest", "user", text_cols=("entities", "event", "raw_ref"), on_hit="hook", on_device="hook", device_col="device_id",
                                hook="pam.ingest:forget", created_in="store.agent_sessions",
                                why="agent.* 观察热表（agent_sessions.db）：正文在 agent_observation_bodies；和 pam.db 的 observations 同一个属主规则"),
    "agent_observation_bodies": Table("U11", "ingest", "user", text_cols=("text",), on_hit="hook", on_device="hook",
                                      hook="pam.ingest:forget", created_in="store.agent_sessions",
                                      why="agent.* 观察正文冷表（agent_sessions.db）：和 agent_observations 同事务删 / 改"),
    "agent_ingest_files": Table("U11", "agent_ingest.scanner", "source", text_cols=("state",), on_hit="hook", on_device="delete", hook="pam.ingest:forget",
                                created_in="store.agent_sessions",
                                why="其他 AI 工具会话文件的读取进度（agent_sessions.db）；state 里的标题、改过的文件也是读到的内容"),
    "agent_ingest_sources": Table("U11", "ingest", "source", on_hit="none", created_in="store.agent_sessions",
                                  why="agent.* 数据源的读取进度（agent_sessions.db）：拆库后的 ingest_sources 对应表，整源删除 / 设备删除由 ingest.forget 与 forget 引擎处理"),
    "ingest_sources": Table("U11", "ingest", "source", why="手机 / 电脑上数据源的读取进度"),
    "observations": Table("U11", "ingest", "user", text_cols=("entities", "event"), on_hit="hook", on_device="hook", device_col="device_id",
                          hook="pam.ingest:forget", why="热表：正文在 observation_bodies（docs/design/observation-cold-storage.md）"),
    "observation_bodies": Table("U11", "ingest", "user", text_cols=("text",), on_hit="hook", on_device="hook", hook="pam.ingest:forget",
                                why="观察正文冷表：和 observations 同库同事务删 / 改，遗忘、按设备删、整源删、TTL 都由 ingest.forget / purge_expired 一起处理；导出 / 导入 / 重置同 observations"),
    "uploads": Table("U11", "ingest.uploads", "user", session_col="session_id", on_session="hook", on_message="hook",
                     hook="pam.ingest.uploads:forget", mirror_cols=_mirror("uploads"),
                     why="文件名和路径不算原文；删会话 / 消息后没人用的附件（文件和登记）由 uploads.forget 删"),
    "media_results": Table("U11", "ingest.recognition", "user", text_cols=("text", "caption"), on_hit="blank",
                           blank_vals=(("text", ""), ("caption", "")),
                           why="媒体识别结果（按内容 sha256 一份）：主题遗忘清空文字，状态不变（同一内容再提交不重新识别）；删会话 / 删消息 / 删设备 / 删观察由属主钩子放掉引用后清"),
    "media_refs": Table("U11", "ingest.recognition", "user", text_cols=("meta",), on_hit="delete", device_col="device_id", on_device="delete",
                        why="谁引用了哪份识别结果；meta 里有设备录音视频的名字和画面上的字，命中遗忘整行删"),
    "media_origins": Table("U11", "ingest.recognition", "user", on_hit="delete", device_col="device_id", on_device="delete",
                           why="长录音 / 长视频按原件分段投递的「一段录音」头：来源、设备、总时长、分段数。不存正文（正文在 media_parts 引用的 sha256 文件里），"
                               "按设备删 / 命中遗忘整行删；media_parts 指向它的分段行一起清（ingest.recognition 的 purge 处理）"),
    "media_parts": Table("U11", "ingest.recognition", "user", on_hit="delete", on_device="none",
                         why="分段表的每一段：时间区间、字节数、sha256、状态。不存正文；随 media_origins 一起删（按 origin_key 级联），"
                             "按设备删与命中级联都由属主 ingest.recognition 先删 origins、再按 origin_key 清 parts；这张表本身没有设备列"),
    # ---- U13 回合主循环
    "compactions": Table("U14", "chat.session_store", "user", text_cols=("summary_text",), on_hit="hook", hook="pam.chat.sessions:forget", session_col="session_id",
                         on_session="delete", mirror_cols=_mirror("compactions")),
    "hybrid_inputs": Table("U13", "turn.turn_queue", "user", text_cols=("text",), on_hit="hook", session_col="session_id", on_session="hook", message_col="message_id",
                           on_message="hook", hook="pam.turn.turn_queue:forget",
                           why="回合进行中又发来的消息的队列，所有会话共用；写入口在 turn_queue（claim / release / annotate / drop），建表也在 turn_queue（DB.ensure）"),
    # 回合账本（块1）：一轮回合的唯一权威状态，重启恢复只读它。只记元数据（turn_id / 会话 / 运行 / 输入消息 / 来源 / 状态 / 停止来源），不存原文
    "turns": Table("U13", "turn.turn_registry", "keep", session_col="session_id", on_session="delete",
                   why="只记元数据（turn_id / 会话 / 运行 / 输入消息 / 来源 / 状态 / 停止来源），不存原文；删会话时一起删"),
    "message_reactions": Table("U13", "turn.reactions", "user", session_col="session_id", on_session="delete", message_col="message_id", on_message="delete",
                               mirror_cols=_mirror("message_reactions")),
    # ---- U14 会话与人设
    "messages": Table("U14", "chat.sessions", "user", text_cols=("content", "tool_calls", "meta"), on_hit="hook", hook="pam.chat.sessions:forget",
                      why=_CHAT_KEPT, session_col="session_id", on_session="delete", message_col="message_id", on_message="delete",
                      mirror_cols=_mirror("messages"), upsert="session_store.message_upsert_row"),
    "messages_fts": Table("U14", "chat.search", "other", text_cols=("content",), on_hit="keep", why="全文索引：触发器随 messages 同步，导出 / 重置不单独处理"),
    "presentations": Table("U14", "chat.presentations", "user", text_cols=("data", "state"), on_hit="blank", blank_vals=(("data", "{}"), ("state", "{}")),
                           session_col="session_id", on_session="delete", message_col="message_id", on_message="delete", mirror_cols=_mirror("presentations"), upsert="presentations.upsert_row"),
    # 标题 / 摘要是他的东西被召回的另一张脸（聊天列表、侧栏）：遗忘时由会话表的属主钩子 sessions.session_text 按行删（清册里是 hook，不是 keep）
    "sessions": Table("U14", "turn.turn_registry", "user", text_cols=("title", "summary"), on_hit="hook", hook="pam.chat.sessions:session_text",
                      session_col="session_id", on_session="delete", mirror_cols=_mirror("sessions"), upsert="session_store.session_upsert_row",
                      why="会话的标题和摘要会带着那件事出现在聊天列表上：遗忘时按行删，删空了留占位；context 是本机的来源标记（origin_kind / goal_id / unit_id），不存原文"),
    "todos": Table("U14", "chat.sessions", "user", text_cols=("items",), on_hit="hook", hook="pam.chat.sessions:forget", session_col="session_id", on_session="delete",
                   mirror_cols=_mirror("todos"), upsert="session_store.todos_upsert_row"),
    # ---- U15 工具框架
    "hook_runs": Table("U15", "tools.hooks", "user", text_cols=("result", "error"), on_hit="blank"),
    "hooks": Table("U15", "tools.hooks", "user", text_cols=("prompt", "filter"), on_hit="blank", session_col="session_id", on_session="delete"),
    "subagents": Table("U15", "tools.subagent.subagents", "user", text_cols=("title", "task", "result", "error"), on_hit="blank", session_col="session_id", on_session="delete",
                       mirror_cols=_mirror("subagents")),
    # ---- U16 产物与工作流
    "artifacts": Table("U16", "works.artifacts", "user", text_cols=("title",), on_hit="keep", session_col="session_id", on_session="null",
                       why="产物是用户的成果文件，标题是文件名；命中不改，删会话时产物保留、会话号置空"),
    "outbox": Table("U16", "tools.outward", "user", text_cols=("subject", "body", "error", "recipient", "meta"), on_hit="blank", session_col="session_id", on_session="delete"),
    "wf_runs": Table("U16", "workflows", "user", text_cols=("args", "result", "error", "meta"), on_hit="blank", session_col="session_id", on_session="delete"),
    "wf_steps": Table("U16", "workflows", "user", text_cols=("output", "error", "label"), on_hit="blank", session_col="session_id", on_session="delete"),
    # ---- U17 手机
    "pay_consents": Table("U17", "phone.phone_pay", "user", text_cols=("facts",), on_hit="blank", blank_vals=(("facts", "{}"),), session_col="session_id", on_session="delete"),
    "pay_orders": Table("U17", "phone.phone_pay", "user", text_cols=("facts",), on_hit="blank", blank_vals=(("facts", "{}"),), session_col="session_id", on_session="delete"),
    "phone_runs": Table("U17", "phone.phone_tasks", "user", text_cols=("goal", "outcome", "last", "message", "params"), on_hit="hook", session_col="session_id",
                        on_session="hook", hook="pam.phone.phone_tasks:forget"),
    # ---- U18 云浏览器
    "browser_windows": Table("U18", "browser.manager", "user", text_cols=("title", "last_step", "target"), on_hit="blank", session_col="session_id", on_session="delete"),
    "browser_credentials": Table("U18", "browser", "login",
                                 why="早期云浏览器存网站登录的表：源码里已没有建表语句（老库里才有），留在分类里让「删登录数据」认得；老库残留交 M63"),
    # ---- U19 主动管线
    "apns_live_tokens": Table("U19", "initiative.apns", "keep", why="iPhone 实时活动令牌，跟设备走"),
    "apns_tokens": Table("U19", "initiative.apns", "keep", why="iPhone 推送令牌，跟设备走（设备移除时一并删）"),
    "proactive_exits": Table("U19", "initiative.proactive_exits", "user",
                             text_cols=("seen", "did", "why", "topic", "do", "said", "payload", "button_label", "dismiss_label", "held_reason", "run_note", "run_refs", "action_snapshot"),
                             on_hit="hook", session_col="side_session_id", on_session="hook", hook="pam.initiative.proactive_exits:forget"),
    "proactive_action_attempts": Table("U19", "initiative.proactive_exits", "user",
                                       text_cols=("snapshot", "refs", "reason_code"),
                                       on_hit="blank", blank_vals=(("snapshot", "{}"), ("refs", "{}")), session_col="session_id",
                                       on_session="hook", hook="pam.initiative.proactive_exits:forget"),
    "proactive_action_requests": Table("U19", "initiative.proactive_exits", "user",
                                       text_cols=("ack",), on_hit="hook", hook="pam.initiative.proactive_exits:forget",
                                       why="请求回执 ack 是 JSON：去掉早先版本嵌入的整张卡 item，剩下的仍命中就收成只留 accepted；逻辑在属主钩子里用参数化 SQL 做"),
    "proactive_log": Table("U19", "initiative.proactive_ledger", "user", text_cols=("item_key", "reason", "fp_text"), on_hit="blank",
                           keep=Keep("created_at", 90, "PAM_KEEP_PROACTIVE_LOG_DAYS", latest="item_key", guard="(revisit_at IS NULL OR revisit_at<:now)")),
    "proactive_plans": Table("U19", "initiative.proactive_deliver", "user", text_cols=("steps",), on_hit="blank", session_col="session_id", on_session="delete"),
    "proactive_triggers": Table("U19", "initiative.proactive_triggers", "user", text_cols=("title", "detail", "payload", "claim_hints", "reason"), on_hit="hook",
                                hook="pam.initiative.proactive_triggers:forget"),
    "proactive_work": Table("U19", "initiative.proactive_triggers", "user", text_cols=("brief", "summary", "topic", "error", "trigger", "claims", "reason_code"), on_hit="hook",
                            hook="pam.initiative.proactive_triggers:forget"),
    "push_log": Table("U19", "initiative.push", "user", session_col="session_id", on_session="delete", why="alert 是推送类别号（INTEGER），不存原文"),
    "tell_requests": Table("U19", "initiative.push", "user", session_col="session_id", on_session="delete"),
    # ---- U20 动态与灵感
    "editions": Table("U20", "feeds.feed", "user", text_cols=("title",), on_hit="blank"),
    "feed_mentions": Table("U20", "feeds.feed", "user", text_cols=("quote", "what", "topic"), on_hit="hook", hook="pam.feeds.feed:forget", message_col="message_id"),
    "feed_prompts": Table("U20", "feeds.feed", "user", text_cols=("prompt",), on_hit="keep", why="用户自己设的动态提示词，不是读到的内容"),
    "gen_cards": Table("U20", "feeds.feed_gen", "user", text_cols=("card", "reason", "refs", "chart"), on_hit="blank"),
    "harvest_items": Table("U20", "feeds.feed_gen", "user", text_cols=("title", "summary", "card", "reason", "url", "tags", "use"), on_hit="blank",
                                blank_vals=(("url", "='forgotten:'||item_id"),),
                                why="url 有唯一约束：清掉原文的行用 forgotten:<条目号> 占位，保证不撞唯一键"),
    "ideas": Table("U20", "feeds.ideas", "user", text_cols=("title", "summary", "rationale", "action"), on_hit="keep", why=_FOLLOWUP,
                   session_col="session_id", on_session="null"),
    "ideas_fts": Table("U14", "chat.search", "other", text_cols=("title", "summary", "rationale"), on_hit="keep", why="全文索引：触发器随 ideas 同步"),
    "inspiration_adoptions": Table("U20", "feeds.inspiration", "user"),
    "inspiration_feedback": Table("U20", "feeds.inspiration", "user"),
    "inspiration_runs": Table("U20", "feeds.inspiration", "user", text_cols=("blockers", "error", "acceptance_result"), on_hit="blank", session_col="session_id",
                              on_session="delete"),
    # attachment 也必须留在 text_cols 里：图 / alt / 图表数据都是内容，「忘掉这个话题」要连图一起清；
    # deleted=1（系统收掉）是清空之后的补充——否则动态页会留一张标题、正文、图全空的空白幽灵卡（台账 A4）。
    "units": Table("U20", "feeds.feed", "user", text_cols=("title", "body_md", "summary", "points", "kicker", "sources", "why_did_i_see_this", "verify_hint", "attachment", "review"), on_hit="blank",
                  blank_vals=(("deleted", SYSTEM_DELETED),), session_col="source_session_id", on_session="delete"),
    "units_fts": Table("U14", "chat.search", "other", text_cols=("title", "body_md"), on_hit="keep", why="全文索引：触发器随 units 同步"),
    # ---- U21 目标·任务·审批
    "approvals": Table("U21", "tasking.sentinel", "user", text_cols=("payload", "edited_payload", "reason", "card", "scope", "outcome", "execution_payload", "request_context"), on_hit="blank",
                       blank_vals=(("payload", "{}"), ("turn.outcome", None), ("edited_payload", None), ("card", None)), session_col="session_id", on_session="delete",
                       message_col="message_id", mirror_cols=_mirror("approvals")),
    "goal_loop_runs": Table("U21", "tasking.loops", "user", text_cols=("note", "error"), on_hit="blank", session_col="session_id", on_session="delete"),
    "goal_suggestions": Table("U21", "tasking.goals", "user"),
    "goal_updates": Table("U21", "tasking.goals", "user", text_cols=("title", "summary"), on_hit="keep", why=_FOLLOWUP),
    "goals": Table("U21", "tasking.goals", "user", text_cols=("title", "summary", "description", "acceptance_rules"), on_hit="keep", why=_FOLLOWUP,
                   session_col="thread_session_id", on_session="null"),
    "goals_fts": Table("U14", "chat.search", "other", text_cols=("title", "summary", "description"), on_hit="keep", why="全文索引：触发器随 goals 同步"),
    "grants": Table("U21", "tasking.sentinel", "keep", session_col="session_id", on_session="delete", session_where="lifetime='session'", why="记住的授权是本机设置；按会话记的随会话删"),
    "task_runs": Table("U21", "tasking.tasks", "user", text_cols=("result", "error"), on_hit="blank",
                       keep=Keep("started_at", 180, "PAM_KEEP_TASK_RUNS_DAYS", 30, "PAM_KEEP_TASK_RUNS_TEXT_DAYS", latest="job_id")),
    "tasks": Table("U21", "tasking.tasks", "user", text_cols=("title", "prompt", "done_when"), on_hit="keep", why=_FOLLOWUP, session_col="session_id", on_session="null"),
    # ---- U22 会话协作（暂缓：登记、不治理，规则按现状填）
    "bots": Table("U22", "bots", "user", session_col="session_id", on_session="delete", why="暂缓单元：只登记规则；Bot 的名字、标签是设置不是读到的原文"),
    "comm_deliveries": Table("U22", "comm", "user", text_cols=("text", "error", "meta"), on_hit="blank", session_col="from_session",
                             on_session="delete", related_cols=("to_session",)),
    "comm_idle_subs": Table("U22", "comm", "user"),
    "group_deliveries": Table("U22", "groups", "user"),
    "group_members": Table("U22", "groups", "user"),
    "groups": Table("U22", "groups", "user", session_col="session_id", on_session="delete", why="暂缓单元：只登记规则；群名是设置不是读到的原文"),
    # ---- U23 共享算力
    "share_members": Table("U23", "compute_share.store", "share"),
    "share_shares": Table("U23", "compute_share.store", "share"),
    "share_usage": Table("U23", "compute_share.store", "share"),
}

# ======================================================================== 《数据面清册》（块4）
# 每张表在用户数据面上的位置只在这里声明一次：类别（用户看到的「清掉了哪几类」）、遗忘怎么处置、按哪个外键列级联。
# forget.plan 报的条数、forget.confirm / topic 删的行、verified_clean 核验的面，三处都从这一份算，口径不会再分家。
# 没写的表 = 不在用户可见数据面（内部索引、镜像、审计），它的 forget_mode 仍按 on_hit 推（Table.mode）。
FACE: dict[str, tuple] = {   # 表名 -> (类别, 遗忘方式[, 级联列])
    "events": ("background", "delete"),
    "workflow_runs": ("background", "blank"),
    "workflow_steps": ("background", "blank"),
    "bg_procs": ("background", "hook"),
    "history_candidates": ("projects", "blank"),
    "history_projects": ("projects", "hook"),
    "memory_changes": ("background", "hook", "claim_id"),
    "memory_claims": ("memory", "hook"),
    "memory_corrections": ("background", "hook", "claim_id"),
    "memory_evidence": ("background", "hook", "claim_id"),
    "memory_items": ("memory", "hook"),
    "forget_block": ("background", "keep"),
    "forget_tombstones": ("background", "keep"),
    "forget_compensation": ("background", "keep"),
    "data_audit_log": ("background", "keep"),
    "people_same": ("people", "hook"),
    "people_seen": ("people", "hook"),
    "work_links": ("background", "hook"),
    "work_nodes": ("background", "hook"),
    "agent_observations": ("background", "hook"),
    "agent_observation_bodies": ("background", "hook"),
    "agent_ingest_files": ("background", "hook"),
    "agent_ingest_sources": ("background", "none"),
    "observations": ("background", "hook"),
    "observation_bodies": ("background", "hook"),
    "uploads": ("background", "hook"),
    "media_results": ("background", "blank"),
    "media_refs": ("background", "delete"),
    "compactions": ("summaries", "hook"),
    "hybrid_inputs": ("background", "hook"),
    "message_reactions": ("chats", "delete"),
    "messages": ("chats", "keep"),
    "presentations": ("chats", "blank"),
    "sessions": ("chats", "hook"),
    "todos": ("todos", "hook"),
    "hook_runs": ("background", "blank"),
    "hooks": ("background", "blank"),
    "subagents": ("background", "blank"),
    "artifacts": ("background", "keep"),
    "outbox": ("background", "blank"),
    "wf_runs": ("background", "blank"),
    "wf_steps": ("background", "blank"),
    "pay_consents": ("background", "blank"),
    "pay_orders": ("background", "blank"),
    "phone_runs": ("background", "hook"),
    "browser_windows": ("background", "blank"),
    "proactive_exits": ("background", "hook"),
    "proactive_action_attempts": ("background", "blank"),
    "proactive_action_requests": ("background", "hook"),
    "proactive_log": ("background", "blank"),
    "proactive_plans": ("background", "blank"),
    "proactive_triggers": ("background", "hook"),
    "proactive_work": ("background", "hook"),
    "push_log": ("background", "delete"),
    "tell_requests": ("background", "delete"),
    "editions": ("background", "blank"),
    "feed_mentions": ("background", "hook"),
    "feed_prompts": ("background", "keep"),
    "gen_cards": ("background", "blank"),
    "harvest_items": ("background", "blank"),
    "ideas": ("followups", "keep"),
    "inspiration_runs": ("background", "blank"),
    "units": ("background", "blank"),
    "approvals": ("background", "blank"),
    "goal_loop_runs": ("background", "delete"),
    "goal_updates": ("followups", "keep"),
    "goals": ("followups", "keep"),
    "grants": ("background", "delete"),
    "task_runs": ("background", "blank"),
    "tasks": ("followups", "keep"),
    "bots": ("background", "delete"),
    "comm_deliveries": ("background", "blank"),
    "groups": ("background", "delete"),
}


def _faced(name: str, t: Table) -> Table:
    spec = FACE.get(name)
    if spec is None:
        return t
    return replace(t, user_visible=True, user_category=spec[0], forget_mode=spec[1],
                   fk_cascade_col=spec[2] if len(spec) > 2 else None)


TABLES = {n: _faced(n, t) for n, t in TABLES.items()}  # 清册只声明一次，字段落在登记上（别处不再抄一遍）


@dataclass(frozen=True)
class Surface:
    """清册里的一类文件（工作区 / 数据目录里的纯文本）：和表同口径声明类别、遗忘怎么删、在哪些路径上。
    遗忘的文件清单由它展开（forget._files），plan 的条数、confirm 的行、verified_clean 的核验读的是同一份。"""
    user_category: str                   # 同 Table.user_category
    forget_mode: str                     # lines（命中的整行删）/ rows（JSONL 逐行删）/ keep
    paths: tuple[str, ...]               # 相对根目录的 glob（** 可用）
    exclude: tuple[str, ...] = ()        # 不算的：相对路径或文件名
    root: str = "ws"                     # ws = 工作区；data = 配置的数据目录
    user_visible: bool = True
    why: str = ""

    def __post_init__(self) -> None:
        if self.forget_mode not in ("lines", "rows", "keep"):
            raise ValueError(f"{self.forget_mode!r} 不是文件的 forget_mode：只能是 lines / rows / keep")


# 说一次就够：遗忘的文件清单只从这里来（原来硬写在 forget._files 里，和条目计数两处维护）
FILE_SURFACES: tuple[Surface, ...] = (
    Surface("memory", "lines", ("MEMORY.md",)),
    Surface("profile", "lines", ("USER.md",)),
    Surface("persona", "lines", ("SOUL.md", "IDENTITY.md", "HEARTBEAT.md", "AGENTS.md", "TOOLS.md")),
    Surface("diary", "lines", ("memory/????-??-??.md",)),
    Surface("people", "lines", ("memory/people/*.md", "memory/groups/*.md"), exclude=("INDEX.md",),
            why="人物 / 圈子页；INDEX.md 是重渲出来的索引，不按行删"),
    Surface("alignment", "lines", ("dreams/**/*.md",),
            why="相处总结和它下面的笔记（ALIGNMENT_SYNTHESIS.md 在内）：按行删；alignment 的修复线索另走它自己的清单"),
    Surface("promises", "rows", ("promises.jsonl",), root="data", why="答应过的事：一行一条 JSON，命中整行删"),
)


def face_of(name: str) -> Table:
    """登记表里的这一张（含将删除的）；没登记就报错。"""
    t = all_tables().get(name)
    if t is None:
        raise KeyError(f"未登记的表：{name}")
    return t


def category(name: str) -> str:
    """这张表清掉的行算用户看到的哪一类（清册里写的那个词；没写的算后台记录）。"""
    return face_of(name).user_category


def file_surfaces() -> tuple[Surface, ...]:
    return tuple(s for s in FILE_SURFACES if s.user_visible)


def inventory_digest() -> str:
    """清册摘要（表 × 类别 × 处置 × 级联列 + 文件面）：plan 里记一份、审计里记一份，口径变了看得见。"""
    rows = [f"{n}|{t.user_category}|{t.mode}|{t.fk_cascade_col or ''}" for n, t in sorted(all_tables().items()) if t.user_visible]
    rows += [f"{s.user_category}|{s.forget_mode}|{','.join(s.paths)}" for s in file_surfaces()]
    return hashlib.sha256("\n".join(rows).encode("utf-8")).hexdigest()[:16]


# ======================================================================== 将删除（只减不增）：不算正式登记，N04 整体删渠道时清空
def _pending(t: Table) -> Table:
    """将 DROP 的表：why 前面加上是哪个包删。"""
    return replace(t, why=f"{_DESK_HYBRID_WHY}{('；' + t.why) if t.why else ''}")


_DESK_HYBRID_WHY = "N20：桌面混合 desk_hybrid 整体删除（决策 D-SCP-03，默认关、正式版不发）。本版只把表挪进待删清单、行为不变，表与线上已有数据都保留；下个版本才 DROP（先发一版是为了退回早先版本时不丢数据）"
PENDING_DROP_TABLES: dict[str, Table] = {n: _pending(t) for n, t in {
    "hybrid_tokens": Table("U07", "hybrid.identity", "keep"),
    "hybrid_turns": _host("hybrid", "hybrid_turns", session_col="session_id", on_session="delete"),
    "remote_calls": _host("hybrid.remote", "remote_calls", text_cols=("result_json",), on_hit="blank", session_col="session_id", on_session="delete",
                          message_col="result_message_id", on_message="blank"),
    "remote_outbox": _host("hybrid.remote", "remote_outbox", text_cols=("payload",), on_hit="blank", blank_vals=(("payload", "{}"),)),
    "remote_approvals": _host("hybrid.remote", "remote_approvals", text_cols=("row_json", "edited_payload", "grant_json"), on_hit="blank", blank_vals=(("row_json", "{}"),)),
    "remote_approval_links": _host("hybrid.remote", "remote_approval_links"),
    "pending_remote_calls": _host("hybrid", "pending_remote_calls", text_cols=("args", "result_json"), on_hit="blank", blank_vals=(("args", "{}"),), session_col="session_id", on_session="delete",
                                  message_col="result_message_id", on_message="blank"),
    "session_owner": _host("hybrid.sessions", "session_owner", session_col="session_id", on_session="delete"),
    "session_push_receipts": _host("hybrid.sessions", "session_push_receipts", session_col="session_id", on_session="delete"),
    "session_log": _host("hybrid.sessions", "session_log", text_cols=("row_json",), on_hit="blank", blank_vals=(("row_json", "{}"),),
                         session_col="session_id", on_session="delete", on_message="hook", hook="pam.hybrid.sessions:forget"),
    "session_local_owner": _host("hybrid.sessions", "session_local_owner", session_col="session_id", on_session="delete"),
    "session_log_ack": _host("hybrid.sessions", "session_log_ack", session_col="session_id", on_session="delete"),
    "session_log_control": _host("hybrid.sessions", "session_log_control"),
    "session_conflicts": Table("U07", "hybrid.sessions", "login", text_cols=("row_json",), on_hit="blank", blank_vals=(("row_json", "{}"),),
                               session_col="session_id", on_session="delete",
                               why="云端隔离下来的 Mac 迟到写入：只对配对的 Core 有意义、不导出，但存的是聊天原文，重置照删"),
}.items()}
# ======================================================================== 键值前缀
# 键按「最长匹配的登记前缀」找属主。读者栏只列「单元外」允许读它的模块；跨单元写别人的键按基线记账（X18 改调属主函数）。
# 没有 pam.db 的表、存的东西在别处（内存消息流、技能文件、日记模块自己的 diary.db、工作区里的修复线索文件、人物 / 圈子页）：「忘掉 X」时 forget_run 按这个清单调钩子，签名同表钩子
STORE_HOOKS: tuple[str, ...] = ("pam.store.events:forget", "pam.tools.skills.skills:forget", "pam.mem.diary:forget", "pam.mem.alignment:forget", "pam.mem.relationships:forget")


def _p(owner: str, module: str, data: str = "state", **kw) -> KvPrefix:
    return KvPrefix(owner, module, data, **kw)


KV: dict[str, KvPrefix] = {
    "device.secret.": _p("U04", "identity.auth", "keep"),  # 设备凭据 pds_… 的哈希，每台设备最多 5 张
    # ---- U01 / U02
    "disk.full_notified": _p("U01", "base.disk"),
    "location.": _p("U01", "base.location"),
    "modules.": _p("U02", "modules", "setting"),
    "familiar_env.join_token_migrated": _p("U02", "conf.familiar_env", "keep"),
    "familiar_env.": _p("U02", "conf.familiar_env"),
    "share.relay_url": _p("U02", "conf.familiar_env", "setting", readers=("compute_share",)),
    # ---- U03 存储底座
    "storage.": _p("U03", "store.retention"),
    "data.": _p("U03", "store.db_salvage"),
    "search_index_v1": _p("U14", "chat.search"),  # 清掉它的 db_salvage / data_controls 属 GENERIC
    "core.epoch": _p("U03", "store.db", "keep", readers=("datalife.data_controls",)),
    # ---- U04 安全
    "secrets.": _p("U04", "guard.safety"),
    # ---- U05 模型
    "models.": _p("U05", "model.model_sources", "keep", readers=("model.vision_route", "annual_report.local_hardware")),
    "vision.skip:": _p("U05", "model.vision_route", per_session=True),
    # ---- U06 身份
    "owner.": _p("U06", "identity.auth", "keep"),
    "devices.": _p("U06", "identity.auth", "keep"),
    "network.": _p("U06", "identity.access", "keep"),
    # Familiar Group（团队核）：团队策略 / 检视档 / 上传暂停位，都是团队级设置，写属主就是各自的 rpc 入口
    "group.team_policy": _p("U26", "team.rpc"),
    "group.review_profiles": _p("U26", "review.rpc"),
    "group.review_settings": _p("U26", "review.rpc"),  # WP-05：全局检视设置（默认检视模型 / allowCloudReview）
    "group.review_settings.project:": _p("U26", "review.rpc"),  # + project_id：项目级检视设置
    "group.sync_paused": _p("U26", "share_sync.rpc"),
    "project.worker_nodes:": _p("U26", "project.rpc", "setting",
                                why="Owner Core 本地的项目 Agent Worker 授权，不随 project.json / 项目共享同步"),
    # ---- U07 设备网络与中继
    "hybrid.": _p("U07", "hybrid.identity", "keep"),
    "desktop.": _p("U07", "hybrid"),
    "desktop.dirty:": _p("U07", "hybrid.workspace", per_session=True),
    "desktop.recovered:": _p("U07", "hybrid", per_session=True),
    "relay.custom_url": _p("U02", "conf.familiar_env", "keep", why="早先版本设置页存的中继地址：迁移入口（conf.familiar_env）迁进 familiar.env 后清掉"),
    "relay.custom_key": _p("U02", "conf.familiar_env", "keep", why="早先版本设置页存的中继口令：迁移入口（conf.familiar_env）迁进 familiar.env 后清掉"),
    "relay.": _p("U07", "mesh.self_relay", "keep"),
    "connector.": _p("U07", "tools.connectors.connectors", "keep"),
    # ---- U08 运行环境
    "runtime.": _p("U08", "runtime.registry"),
    # ---- U09 作业
    "reconcile.report": _p("U09", "jobs.report"),  # 启动对账报告（最近几次启动各一份），jobs/report.py 写（M47）
    "jobs.": _p("U09", "jobs.registry"),
    "task_gate.": _p("U09", "jobs.admission"),
    "consent.intents": _p("U21", "tasking.intents", holds_text=True),  # 待同意的提议（工具+参数原文），点卡才回放
    "idem:": _p("U09", "jobs.run_ledger"),
    "idem.run:": _p("U09", "jobs.run_ledger"),
    # ---- U10 记忆
    "memory.": _p("U10", "mem.memory", readers=("mem.memory_guard", "mem.memory_commit")),
    "memory.commit.": _p("U10", "mem.memory_commit"),  # 提交段的两阶段意图标记（memory_commit.py）
    "forget.": _p("U10", "mem.forget", readers=("turn.reply_tools",)),
    "forget.archive_": _p("U10", "mem.forget", "drop"),  # 旧版备份重写队列的残留键：不再写
    "forget.blocked_topics": _p("U10", "mem.forget", "privacy", holds_text=True),
    "forget.plan:": _p("U10", "tasking.forget_card", readers=("turn.reply_tools",), holds_text=True),
    "forget.snap:": _p("U10", "mem.forget", holds_text=True),  # 计划那一次的命中快照（用户同意删什么 === 实际删什么 === 核验什么）
    "forget.audit_head": _p("U10", "mem.forget_run"),  # 只追加审计的链头：删掉最后一行也看得出来  # 计划那一次的命中快照（用户同意删什么 === 实际删什么 === 核验什么）
    "people_graph.": _p("U10", "mem.people_graph"),
    "relationships.": _p("U10", "mem.relationships"),
    "quiet_moment.": _p("U10", "mem.quiet_moment"),
    "review.": _p("U10", "mem.memory_review"),
    "studying.": _p("U10", "mem.studying", holds_text=True, hook="pam.mem.studying:forget"),  # topics 缓存的主题理由 / 引的画像条目，leads_dismissed 是他说不要的线索标题
    "history_loop.": _p("U10", "mem.history_loop"),
    "agents_md.proposals": _p("U10", "mem.agents_proposals", holds_text=True),  # 模型想补进 AGENTS.md 的做事规矩（待用户采纳的提议原文，Q13）
    # ---- U11 摄入
    "ingest.": _p("U11", "ingest", readers=("annual_report.familiar_context",)),
    "agent_ingest.": _p("U11", "agent_ingest", readers=("datalife.install_hint",)),
    "agent_ingest.data_revision": _p("U11", "agent_ingest", "state",
                                     readers=("annual_report.census", "annual_report.parsers.familiar")),
    "agent_ingest.identity.": _p("U11", "agent_ingest.aggregate", "keep"),
    "agent_ingest.aggregate.": _p("U11", "agent_ingest.aggregate", "state", readers=("annual_report.census",)),
    "device_data.seq:": _p("U11", "ingest.device_data", "source"),
    "media_results.error_done_requeued": _p("U11", "ingest.recognition"),
    "media_text.": _p("U11", "ingest.media_text"),
    "images.cloud": _p("U11", "ingest.images", "setting"),
    "source_health": _p("U11", "ingest.source_health"),
    # ---- U12 数据生命周期
    "coldstart.": _p("U12", "datalife.coldstart"),
    "selfupdate.": _p("U12", "datalife.selfupdate"),
    "install_hint.": _p("U12", "datalife.install_hint"),
    "share.left_behind": _p("U12", "datalife.data_controls", readers=("compute_share",)),
    # ---- U13 回合主循环（按会话的键）
    "resume:": _p("U13", "turn.agent", per_session=True),
    "compacted:": _p("U13", "turn.agent", per_session=True),
    "compaction_failed_at:": _p("U13", "turn.turn_compaction", per_session=True),
    "stuck:": _p("U13", "turn.agent", per_session=True),
    "bg_turn:": _p("U13", "turn.agent", per_session=True),
    "todo_nudged:": _p("U13", "turn.agent", per_session=True),
    "stop:": _p("U13", "turn.agent", per_session=True),
    "brief:": _p("U13", "turn.brief", per_session=True, holds_text=True),
    # ---- U14 会话与人设
    "archive_told:": _p("U14", "chat.archive_return", per_session=True),
    "persona_snap:": _p("U14", "chat.persona", per_session=True, holds_text=True),
    "persona_snap_index": _p("U14", "chat.persona"),
    "identity_hash": _p("U14", "chat.persona"),
    "wardrobe.bot_main": _p("U14", "chat.avatar"),
    "persona_change_mention": _p("U14", "chat.persona"),
    "persona_soul_mention": _p("U14", "chat.persona"),
    "intro.": _p("U14", "chat.intro", holds_text=True),
    "naming_asked": _p("U14", "chat.naming"),
    "onboarding.": _p("U14", "onboarding.state"),  # 首次打开引导：answered（答过哪几屏）/ completed_at（收尾时刻，非空即 completed）
    "nav.bar": _p("U14", "chat.nav_bar"),
    "output.pref": _p("U14", "chat.output_prefs"),
    "migration.single_content.v1": _p("U13", "turn.turn_queue"),
    "reply.busy_send": _p("U13", "turn.reply_prefs"),
    # ---- U15 工具框架
    "tools.loaded:": _p("U15", "tools", per_session=True, readers=("turn.agent",)),
    "skills.": _p("U15", "tools.skills.skills"),
    "skill_audit.": _p("U15", "tools.skills.skill_audit"),
    "subagent.restart_resume:": _p("U15", "tools.subagent.subagents", per_session=True),
    # ---- U16 产物
    "artifacts.": _p("U16", "works.artifacts"),
    "sites.": _p("U16", "works.builders"),
    # ---- U19 主动管线
    "proactive.": _p("U19", "initiative.proactive_ledger", readers=("tasking.task_done",)),
    "proactive_work.": _p("U19", "initiative.proactive_work"),
    "push.": _p("U19", "initiative.push"),
    "heartbeat.": _p("U19", "initiative.proactive_ledger"),
    "im_patrol.": _p("U19", "initiative.im_patrol"),
    # ---- U20 动态与灵感
    "feed.": _p("U20", "feeds.feed", readers=("feeds.feed_stream",)),
    "feed_stream.": _p("U20", "feeds.feed_stream"),
    "ideas.": _p("U20", "feeds.ideas"),
    "inspiration.": _p("U20", "feeds.inspiration", readers=("tools.skills.skills",)),
    "output.feed_sync": _p("U20", "feeds.feed_output"),
    # ---- U21 目标·任务·审批
    "loop.": _p("U21", "tasking.loops", readers=("mem.last_step",), holds_text=True, hook="pam.tasking.loops:forget"),  # last_told / held / handoff_projects 里是对他说过的话
    "goals_bookkeeping.": _p("U21", "tasking.goals_bookkeeping"),
    "goal_loop.proposals": _p("U21", "tasking.loop_proposals", holds_text=True),  # 模型想开的目标后台推进（待用户点「开始」的提议）
    "migrate:": _p("U21", "tasking.goals"),
    "tasks.": _p("U21", "tasking.tasks"),
    "daemon.heartbeat_at": _p("U21", "tasking.tasks", readers=("cli",)),
    "background.": _p("U21", "tasking.background"),
    "models.bg_paid": _p("U21", "tasking.bg_paid", "keep"),
    # ---- U24 语音与硬件
    "voice.model_consent": _p("U24", "voice.asr_dist", "setting"),
    # ---- U25 接口层
    "rendering:": _p("U25", "entry.rpc"),
    "data_sources:": _p("U25", "entry.rpc"),
    # ---- U28 年报任务，键后缀为任务号和订阅会话号
    "annual_report.accepted:": _p("U28", "annual_report.runner"),
    "annual_report.pending:": _p("U28", "annual_report.runner"),
    "annual_report.delivered:": _p("U28", "annual_report.runner"),
    # ---- 没有任何读写、只在数据分类里出现的老前缀（主备）：属主暂填 U03
    "ha.": _p("U03", "store.db", "keep", why="全仓库没有读写，只在 data_controls 的保留名单里；老主备的键"),
}

# ======================================================================== 将删除的键（只减不增）：N04 整体删渠道时清空
PENDING_DROP_KV: dict[str, KvPrefix] = {}


# ======================================================================== 给 data_controls 用的导出
def all_tables() -> dict[str, Table]:
    """正式登记 + 将删除：分类按这个全集算（将删的表在删掉之前行为不变）。"""
    return {**TABLES, **PENDING_DROP_TABLES}


def all_kv() -> dict[str, KvPrefix]:
    return {**KV, **PENDING_DROP_KV}


def tables_where(*data: str) -> tuple[str, ...]:
    return tuple(t for t, r in all_tables().items() if r.data in data)


def kv_where(*data: str) -> tuple[str, ...]:
    return tuple(p for p, r in all_kv().items() if r.data in data)


def kv_key(key: str) -> str:
    """登记过的完整键（给 data_controls 里单个键的常量用）：没登记就在 import 时报错。"""
    if not any(key.startswith(p) for p in all_kv()):
        raise KeyError(f"键值 {key!r} 没有登记（core/src/pam/store/tables.py 的 KV）")
    return key


# 混合模式镜像的表 → 列白名单（hybrid.sessions 的快照 / 触发器 / 校验都只认这份）
MIRROR_COLS: dict[str, frozenset[str]] = {n: frozenset(t.mirror_cols) for n, t in TABLES.items() if t.mirror_cols}
MIRROR_TABLES = frozenset(MIRROR_COLS)
MIRROR_APPEND = frozenset(n for n, t in TABLES.items() if t.mirror_cols and t.append_only)


def upsert_row(app, table: str, row: dict, *, c=None) -> None:
    """桌面混合镜像 / 工具副作用带来的整行写入（INSERT OR REPLACE）。
    表登记了 upsert（从 app 起的属性路径，如 "session_store.message_upsert_row"）就交给属主入口写；没登记的按白名单（mirror_cols，没有就是表里实有的列）写。
    row 里白名单之外的列丢弃，不凭对端的请求扩充表结构。c：调用方已开着的写事务。"""
    t = TABLES.get(table)
    if t is None:
        raise ValueError(f"未登记的表：{table}")
    if t.upsert:
        fn = app
        for part in t.upsert.split("."):
            fn = getattr(fn, part)
        fn(row, c=c)
        return

    def go(cx) -> None:
        have = [r[1] for r in cx.execute(f'PRAGMA table_info("{table}")')]
        allowed = set(t.mirror_cols) if t.mirror_cols else set(have)
        keys = [k for k in have if k in row and k in allowed]
        if keys:
            cx.execute(f'INSERT OR REPLACE INTO "{table}"({",".join(chr(34) + k + chr(34) for k in keys)}) VALUES({",".join("?" for _ in keys)})', [row[k] for k in keys])

    if c is not None:
        go(c)
    else:
        with app.db.write() as cx:
            go(cx)


def clear_rows(app, table: str, *, where: str = "", c=None) -> int:
    """按登记表清空一张表（默认带登记表的 session_where：只清属于某个会话的行），返回删掉几行。
    运行时态复位（entry/runtime_rpc 的 test.reset_case）这类「按登记表批量清表」的地方都走这里：
    表名与条件都从本登记表取，不在调用方的模块里拼 DELETE（X20：非属主模块不直接写表）。"""
    t = TABLES.get(table)
    if t is None:
        raise ValueError(f"未登记的表：{table}")
    cond = where or t.session_where

    def go(cx) -> int:
        return cx.execute(f'DELETE FROM "{table}"' + (f" WHERE {cond}" if cond else "")).rowcount or 0

    if c is not None:
        return go(c)
    with app.db.write() as cx:
        return go(cx)


def count_rows(app, table: str, *, where: str = "") -> int:
    """按登记表数一张表里还剩几行（默认带 session_where，与 clear_rows 同一口径：数的是「该清而没清掉的」）。"""
    if table not in TABLES:
        raise ValueError(f"未登记的表：{table}")
    cond = where or TABLES[table].session_where
    return int((app.db.one(f'SELECT COUNT(*) AS n FROM "{table}"' + (f" WHERE {cond}" if cond else "")) or {}).get("n") or 0)


def delete_where(app, table: str, where: dict, *, c=None) -> int:
    """按列值删某张登记表的行（桌面混合对端删行 / 快照替换整个会话时清旧行）；where 的列必须是表里实有的列。返回删掉几行。"""
    if table not in TABLES:
        raise ValueError(f"未登记的表：{table}")
    if not where:
        raise ValueError("delete_where 必须带条件")

    def go(cx) -> int:
        have = {r[1] for r in cx.execute(f'PRAGMA table_info("{table}")')}
        if not set(where) <= have:
            raise ValueError(f"{table} 没有列：{sorted(set(where) - have)}")
        return cx.execute(f'DELETE FROM "{table}" WHERE ' + " AND ".join(f'"{k}"=?' for k in where), list(where.values())).rowcount or 0

    if c is not None:
        return go(c)
    with app.db.write() as cx:
        return go(cx)
