# 运行环境管理的接口（runtime.*）：从 rpc.py 搬来（X37 批 ⑤），行为与返回结构不变。
# 另加三条评测沙箱专用入口（**注册**要 PAM_TEST_MODE=1 或 PAM_EVAL_SANDBOX=1，**执行**仍只认 PAM_TEST_MODE=1）：
#   test.reset_case（W2）：一例跑完把 Core 拉回刚起机的样子；
#   test.world_seed（W2 之二）：复位之后把「真实世界历史」从一份只读快照库灌回来（reset_case 清掉的是运行态，
#   跨周记忆 / 渠道沉淀 / 多跳推理这类评测用例复位后仍然要看得到真实的历史会话与真实记忆主张）。
#   test.set_clock：把冻结时钟推到另一个时刻（跨天 / 跨轮用例）。
# 注册闸与执行闸分开的理由（评审结论）：无条件注册时这三条在**产品进程**的方法表里也在（proto/methods.json 可见），
# 靠 handler 里查环境变量来挡——那等于对外承认「这个方法存在，只是你没权限」。现在不设开关就根本不登记，
# 调用走「没有方法」那条路（unknown_method），与 enterprise 版 / 无 Group 变体同一口径。

from __future__ import annotations

import asyncio
import os
import sqlite3
from datetime import datetime
from pathlib import Path

from ..base import jsonx
from ..base.clock import window_now
from ..base.rpc_base import Route, RpcError
from ..store.db import write_off_loop  # 「一整段同步写放工作线程」的产品入口（不自己起 to_thread）

# 评测沙箱的执行闸：只有 PAM_TEST_MODE=1（评测核 / 测试进程）允许 test.reset_case，别的进程一律 forbidden。
# 与 base/clock.py、phone.phone_use.test_sync() 认同一个变量，判断只写在下面 _test_mode() 这一处。
TEST_MODE_ENV = "PAM_TEST_MODE"
# 评测沙箱的注册闸（另一个变量，别混）：这个进程是「评测装置」（评测核 / 评测侧进程）时给 1，
# 三条 test.* 才进方法表。它与 PAM_TEST_MODE 分开是因为后者会连带冻结时钟、改能力表、摘掉 web 与出网工具——
# 评测侧有时候只想拿到这三条路由，不想把整个核切进测试模式。
# 只开它不开 PAM_TEST_MODE：路由在、调用回 forbidden（双闸的第二道仍然生效，语义没变）。
EVAL_SANDBOX_ENV = "PAM_EVAL_SANDBOX"

# 一例评测留下的「运行态」表（清了它们 = 下一例从干净状态开始）。名字取自 store/tables.py 的属主登记表，不另立概念：
#   会话与消息（sessions / messages，FTS 由触发器跟着清）、回合与队列（turns / hybrid_inputs / presentations / todos / compactions）、
#   审批与授权（approvals / grants 的会话级授权）、手机与付款（phone_runs / pay_consents / pay_orders）、
#   后台件与运行（bg_procs / hook_runs / subagents / outbox / wf_runs / wf_steps / workflow_runs / workflow_steps / task_runs / goal_loop_runs）、
#   主动消息与通知（proactive_* / push_log / tell_requests）、记忆写入台账（memory_changes / memory_claims / memory_evidence /
#   memory_corrections / memory_recall_log / memory_fts / message_reactions / events / usage / browser_windows）。
# 默认保留 kv（模块开关、本机设置、忘掉名单都在里面）、记忆本体（memory_items / work_* / people_*）、
# 用户攒下来的内容与配置（goals / tasks / ideas / units / editions / hooks / bots / groups / devices / auth_* / share_* / ingest 源）。
# grants 只清会话级的那部分（store/tables.py 里这张表的 session_where 写的就是这个条件）。
RUNTIME_TABLES: tuple[str, ...] = (
    "sessions", "messages", "turns", "hybrid_inputs", "presentations", "todos", "compactions", "message_reactions",
    "approvals", "grants",
    "phone_runs", "pay_consents", "pay_orders",
    "bg_procs", "hook_runs", "subagents", "outbox", "wf_runs", "wf_steps", "workflow_runs", "workflow_steps",
    "task_runs", "goal_loop_runs",
    "proactive_exits", "proactive_action_attempts", "proactive_action_requests", "proactive_log", "proactive_plans",
    "proactive_triggers", "proactive_work", "push_log", "tell_requests",
    "memory_changes", "memory_claims", "memory_evidence", "memory_corrections", "memory_recall_log",
    "memory_fts",
    "events", "usage", "browser_windows",
)

# 重建全文索引的预算（秒）：交给 store/db.py 的 scrub 走产品自己的重建入口（有后台线程就交后台，裸库就地重建）。
FTS_REBUILD_BUDGET_S = 30.0

# 留到最后再清的表：复位自己会往里写（模块开关一改就发 modules.updated，会话一重建就发 sessions.updated），
# 先清等于白清——所以放在最后一步，清完这一例的事件流也是空的。
LATE_TABLES: tuple[str, ...] = ("events",)


# 一例评测要灌回来的「世界历史」：只灌这些，运行态（events / turns / approvals / usage / kv / auth_* / devices）一律不碰——
# 事件流由评测自己 publish，模块开关和本机设置是这台机器的事，不从别的快照搬过来。
# 顺序即灌入顺序：sessions 先、messages 后（messages 的 FTS 触发器插一行写一段索引，按 created_at 升序进来的段才是时间线顺序，
# 不然同一段时间的检索会按插入的随机次序排）；其余表按外部引用的先后排（memory_evidence / memory_changes 指 claim，
# pay_orders / goals / tasks 指 session，正文在 observation_bodies）。
WORLD_TABLES: tuple[str, ...] = (
    "sessions", "messages",
    "memory_items", "memory_claims", "memory_evidence", "memory_changes",
    "people_seen", "people_same", "pay_orders", "goals", "tasks",
    "observations", "observation_bodies",
    # 注意：**不灌 `ingest_sources`**。灌进去的行带着线上库的 cursor / tally 状态，`sources.list`
    # 在评测核里会直接 RpcFail（v2 冒烟实测）；数据源改由评测侧用产品 API `sources.register` +
    # `sources.set` 现注册（见 eval/golden/world_bridge.ensure_sources），状态干净、可重复。
)

# 只有消息和观察裁掉窗口之前的历史，所有表都必须在冻结基准时已经可见。
WORLD_WINDOW_COL: dict[str, str] = {"messages": "created_at", "observations": "observed_at"}
# 这里只列记录形成或实际变更的时间。排期、有效期和日历开始时间可以晚于基准。
WORLD_VERSION_COLS = {
    "messages": ("updated_at",),
    "memory_claims": ("reinforced_at", "merged_at", "reviewed_at", "retracted_at"),
    "people_seen": ("last_at",),
    "people_same": ("updated_at",),
    "pay_orders": ("seen_at", "last_at"),
    "goals": ("updated_at",),
    "tasks": ("updated_at",),
}

WORLD_DEFAULT_DAYS = 21  # 窗口默认三周：跨周记忆类用例看得到上周，又不至于把整年的消息全搬进来

# clear_world=True 时连带清空 WORLD_TABLES 里不在 RUNTIME_TABLES 里的表。
# 为什么需要：复位只清运行态，世界历史是灌进来的；上一例注入的通知 / 观察 / 人物 / 目标 / 任务如果留着，
# 下一例开局就带着别人的脏数据（而 test.world_seed 是 INSERT OR IGNORE，脏行不会被快照覆盖）。
# 顺序 = 删除顺序：正文（子）先于观察（父），任务先于目标（tasks 指 goals）。
# 默认（clear_world=False）不动这些表。
WORLD_ONLY_TABLES: tuple[str, ...] = (
    "memory_items", "observation_bodies", "observations", "people_same", "people_seen", "tasks", "goals",
)
# 重新灌入相同 goal_id 时，不能继承上一例的更新、建议和学习进度。它们不属于导入清单。
WORLD_RESET_TABLES = ("goal_updates", "goal_suggestions", "goal_learning", *WORLD_ONLY_TABLES)


def _test_mode() -> bool:
    """评测沙箱开着没有：PAM_TEST_MODE=1。产品进程里没这个变量，所以 test.reset_case / test.world_seed 在生产上永远是 forbidden。"""
    return (os.environ.get(TEST_MODE_ENV) or "").strip() == "1"


def _sandbox_routes_on() -> bool:
    """三条 test.* 路由要不要**登记**进方法表：PAM_TEST_MODE=1 或 PAM_EVAL_SANDBOX=1，任一即可（判断只写在这一处）。

    产品进程两个变量都没有 → 一个都不登记，调用回 unknown_method（「方法不存在」），不是 forbidden。
    注册闸比执行闸宽：登记进来的三条在 handler 里仍各自查 _test_mode()，所以「只开注册闸」得到的是
    「方法在、调用 forbidden」——双闸语义不变，只是第一道从「永远在」变成了「按显式开关决定在不在」。"""
    return _test_mode() or (os.environ.get(EVAL_SANDBOX_ENV) or "").strip() == "1"


def _keep_modules(raw, app) -> list[str]:
    """入参 keep_modules：复位之后要重新打开的功能模块（默认空）。不认识的名字当场回 bad_request，不做事。"""
    if raw is None:
        return []
    if not isinstance(raw, list) or any(not isinstance(x, str) or not x for x in raw):
        raise RpcError("bad_request", "keep_modules 要是模块 id 的字符串数组")
    unknown = [x for x in raw if x not in app.modules.specs]
    if unknown:
        raise RpcError("bad_request", f"没有这些模块：{sorted(unknown)}")
    return list(raw)


def _clear_world(raw) -> bool:
    """入参 clear_world：世界模式下这一例开跑前要不要把「灌进来的世界历史」也清零（默认 False）。
    默认 False = 与历史行为逐字节一致（老调用方 / 产品侧一个键都不用改）；不是布尔的当场回 bad_request，不动表。"""
    if raw is None:
        return False
    if isinstance(raw, bool):
        return raw
    raise RpcError("bad_request", "clear_world 要是布尔（true / false，默认 false）")


def _check_world_privacy(c: sqlite3.Connection, have: set[str]) -> None:
    """干净的临时核和 world_seed 均不带隐私围栏。只查是否存在，不读出词条或改动隐私表。"""
    checks = (
        ("forget_block", "length(term) >= 2"),
        ("forget_tombstones", "(kind='term' AND length(term) >= 2) OR (kind='claim' AND claim_id <> '')"),
        ("forget_compensation", "state IN ('pending', 'failed')"),
    )
    for table, condition in checks:
        if table in have and c.execute(f'SELECT 1 FROM "{table}" WHERE {condition} LIMIT 1').fetchone():
            raise RpcError("eval_forget_state_changed", "评测核有遗忘状态，须换用全新临时核继续",
                           fresh_core_required=True)


def _reset_case(app, keep_modules: list[str], clear_world: bool = False) -> dict:
    """在 Core 进程内把一例的运行态原子地清掉（走产品自己的写入口，不外部删库、不撞 WAL 锁）：
    运行态表 → 重建 FTS → 模块回默认 → 重开 keep_modules → 清手机队列与待补发的强制停止 → 通知复位成「全读」→ 数残留。
    clear_world=True 时在同一个写事务里再清 WORLD_RESET_TABLES 和与历史关联的进度。
    返回 {ok, counts, residual, notifications_read}：
      counts      = {表: 这次 DELETE 删掉的行数}（诊断用，跑过数据的用例必然 >0）；
      residual    = {表: 清完之后还剩几行}（与删除同一条件数：grants 只数会话级；这台库没有的表不出现）。
                    这一项才是「清干净了没有」的判据：除 sessions 留 1 行按需重建的主会话外，其余必须是 0。
                    clear_world=True 时世界表也按同一口径数一遍（同样必须是 0）。
      notifications_read 是清完之后数出来的，不是写死的 true。"""
    from ..store import tables as tb
    from ..store.db import now

    # 这台库真有的表：老库 / 精简库少几张是正常的（不靠「删一下看抛不抛」来试，写失败不吞）
    have = {r["name"] for r in app.db.all("SELECT name FROM sqlite_master WHERE type='table'")}
    counts: dict[str, int] = {}
    with app.db.write() as c:  # 一个事务：要么这一例清干净，要么一行都不动
        if clear_world:
            _check_world_privacy(c, have)  # 先拒绝复用，再考虑清运行态。遗忘计划、审计和历史 forgotten 主张不参与判断。
        for name in RUNTIME_TABLES:
            if name in LATE_TABLES or name not in have:  # 复位自己会发事件（modules.updated / sessions.updated）：最后再清这张，清完不再发
                continue
            counts[name] = tb.clear_rows(app, name, c=c)  # 表名与 session_where 都取自登记表（store/tables.py 的 GENERIC 入口）
        if clear_world:  # 世界表跟着清，但必须是**同一个事务**：不能出现「运行态清了、世界还留着」的半截状态
            from ..mem import people_graph

            for name in WORLD_RESET_TABLES:
                if name not in have:  # 老库 / 精简库少这几张是正常的
                    continue
                counts[name] = tb.clear_rows(app, name, c=c)
            # 这些游标属于刚才删除的数据。保留设置、遗忘名单及所有未列出的键。
            for key in ("memory.watermark", "memory.overdue_day", people_graph.KV_OBS,
                        getattr(people_graph, "KV_OBS_AGENT", "people_graph.agent_obs_rowid"),
                        people_graph.KV_MSG, people_graph.KV_REDO):
                tb.delete_where(app, "kv", {"key": key}, c=c)

    if clear_world:
        from ..store import agent_sessions

        agent_sessions.clear_world(app)
        people_graph._bump(app)  # 使同一进程缓存的人物视图失效

    app.db.scrub(vacuum=False, fts_budget_s=FTS_REBUILD_BUDGET_S)  # 重建 FTS（store/db.py 的 scrub：被删行的词项不再留在索引段里）

    app.modules.reset()  # 功能模块回注册表 / config.toml 的默认值
    for mid in keep_modules:  # 评测要用的那些重新打开（运行态覆盖，不算用户选择：locked 的功能也要能开）
        app.modules.set(mid, True)

    from ..phone import phone_use
    from ..phone import query_cache as phone_queries
    from ..phone import session_state as phone_nav

    phone_use.RUNS.clear()  # 在途 / 排队的手机任务
    phone_use.CENTERS.clear()  # 每台手机的调度队列（Center.tasks）
    phone_use.PENDING_CANCELS.clear()  # 收掉了但还没等到手机确认的强制停止
    phone_nav.reset()  # 手机导航状态机（CORE-ARCH-2）：换一例后不能带着上一例的「这一屏点过」「卡住了」
    phone_queries.reset()  # 重复查询缓存（query_cache）：换一例后「这一条已经查过」不能跨例继承，否则新一例第一次查就被挡住
    sid = app.session_store.main_session_id()  # 主会话按需重建（session_store 自己保证只会有一行）
    app.session_store.session_seen(sid, now())  # seen_at 推到现在、手动未读清掉 = 通知开关回到 read_on

    with app.db.write() as c:  # 最后清上面这些步骤自己发出来的事件，清完这一例的事件流也是空的
        if clear_world:
            _check_world_privacy(c, have)  # 上一例异步遗忘可能在两个写事务之间完成
        for name in LATE_TABLES:
            if name in have:
                counts[name] = tb.clear_rows(app, name, c=c)

    residual: dict[str, int] = {}
    # clear_world 时世界表也进 residual（同一口径数：表级 = 全表）。
    for name in (*RUNTIME_TABLES, *(WORLD_RESET_TABLES if clear_world else ())):
        if name not in have:
            continue
        residual[name] = tb.count_rows(app, name)  # 同一口径（grants 只数会话级）

    left = app.db.one("SELECT COUNT(*) AS n FROM sessions WHERE manual_unread=1 OR seen_at IS NULL")
    notifications_read = int((left or {}).get("n") or 0) == 0
    return {"ok": True, "counts": counts, "residual": residual, "notifications_read": notifications_read}


def _seed_path(raw) -> Path:
    """入参 path：快照库的路径。不存在 / 打开不了 / 头 16 字节不是 sqlite 魔数 → 当场 bad_request，别等到 ATTACH 才炸。
    空文件也按「不是 sqlite」拒：它可能是被 touch 出来的占位，灌回去等于静默灌了个空世界。"""
    if not isinstance(raw, str) or not raw.strip():
        raise RpcError("bad_request", "path 要是快照库的路径（字符串）")
    p = Path(raw).expanduser().resolve()
    if not p.is_file():
        raise RpcError("bad_request", f"快照库不存在：{raw}")
    try:
        with p.open("rb") as f:
            head = f.read(16)
    except OSError as e:
        raise RpcError("bad_request", f"快照库打不开：{raw}（{e}）") from None
    if head != b"SQLite format 3\x00":
        raise RpcError("bad_request", f"不是 sqlite 库：{raw}")
    return p


def _seed_days(raw) -> int:
    """入参 days：消息 / 观察的时间窗口（天）。默认 21，给个非正数当场回错（0 天等于什么都没灌，肯定是调用方写错了）。"""
    if raw is None:
        return WORLD_DEFAULT_DAYS
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise RpcError("bad_request", "days 要是正整数（窗口天数，默认 21）")
    return int(raw)


def _seed_limit(raw) -> int | None:
    """入参 limit：{"messages": 60000} 这种按表给的上限（缺省 / 不给某个表 = 不限制）。现在只认 messages：
    几十万条消息是这个快照里唯一会撑爆内存和写事务的表，别的表整表灌没有意义去限。"""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise RpcError("bad_request", 'limit 要写成对象（{"messages": 60000}）')
    unknown = sorted(k for k in raw if k != "messages")
    if unknown:
        raise RpcError("bad_request", f"limit 只认 messages：{unknown}")
    n = raw.get("messages")
    if n is None:
        return None
    if isinstance(n, bool) or not isinstance(n, int) or n < 1:
        raise RpcError("bad_request", "limit.messages 要是正整数")
    return int(n)


def _seed_columns(c: sqlite3.Connection, table: str) -> list[str]:
    """快照与主库的列交集（按主库的列序）：同源同版本的库两张表一样，但老快照可能少几列 / 新库多几列，
    写死列名会在那种库上整条 SQL 报错。别用 SELECT *：列序不一致时会把值灌到别的列里（比报错难查得多）。"""
    main_cols = [r[1] for r in c.execute(f'PRAGMA main.table_info("{table}")')]
    world_cols = {r[1] for r in c.execute(f'PRAGMA world.table_info("{table}")')}
    return [col for col in main_cols if col in world_cols]


def _seed_statement(table: str, cols: list[str], cutoff: float, limit_msgs: int | None,
                    *, as_of: float) -> tuple[str, list]:
    """一张表的 INSERT … SELECT。全部 INSERT OR IGNORE：重复调用（评测每例都要复位重灌）不会插出第二套行，
    counts 报的是真插进去的行数，不是「扫了多少行」。"""
    def q(name: str) -> str:
        return '"' + name.replace('"', '""') + '"'

    col_list = ", ".join(q(col) for col in cols)
    if table == "observation_bodies":  # 正文跟着观察走：只灌这次真灌进来的那些观察的正文，否则窗口外的正文也留一份在库里
        sql = (f'INSERT OR IGNORE INTO main.{q(table)} ({col_list}) '
               f'SELECT {", ".join("b." + q(col) for col in cols)} FROM world.{q(table)} b '
               f'JOIN main."observations" o ON o.id = b."obs_id"')
        return sql, []

    args: list = []
    select = [q(col) for col in cols]
    if table == "sessions" and "updated_at" in cols:
        # 保留会话和历史消息。只留下来源标记，否则 session_tags 会把探针消息当成普通历史。
        origin = jsonx.sql_meta("context", "$.origin_kind")
        context = f"json_patch('{{}}', json_object('origin_kind', {origin}))"
        for col, fallback in (("title", "NULL"), ("summary", "''"), ("context", context), ("updated_at", '"created_at"')):
            if col in cols and "created_at" in cols:
                select[cols.index(col)] = f'CASE WHEN "updated_at" > ? THEN {fallback} ELSE {q(col)} END'
                args.append(as_of)
    if table == "memory_items" and "consolidated" in cols and "consolidation_state" not in cols:
        # 老快照的已整理条目不能在新库中全部变回 pending。
        col_list += ', "consolidation_state"'
        select.append("CASE WHEN consolidated = 1 THEN 'extracted' ELSE 'pending' END")
    sql = f'INSERT OR IGNORE INTO main.{q(table)} ({col_list}) SELECT {", ".join(select)} FROM world.{q(table)}'
    where: list[str] = []
    if table == "sessions" and "context" in cols:
        # 无法解析的来源不能按普通会话放行。关联消息走下方的孤儿统计。
        where.append('json_valid("context")')
    for col in ("created_at", *WORLD_VERSION_COLS.get(table, ())):
        if col in cols:
            where.append(f'({q(col)} IS NULL OR {q(col)} <= ?)')
            args.append(as_of)
    win = WORLD_WINDOW_COL.get(table)
    if win and win in cols:
        where.append(f'{q(win)} > ?')
        args.append(cutoff)
    if table == "observations" and "observed_at" in cols:
        # 手机把日历开始、下一闹钟等时间写到 observed_at。只有此时已入库的安排可提前看到。
        planned = (" OR source IN ('android.calendar','ios.calendar','android.alarms','ios.reminders')"
                   if {"source", "created_at"} <= set(cols) else "")
        where.append(f'("observed_at" <= ?{planned})')
        args.append(as_of)
    if table == "observations" and "source" in cols:
        where.append('"source" NOT GLOB \'agent.*\'')  # agent.* 观察灌进 agent_sessions.db（见下方 _seed_agent_world）
    if table in ("memory_evidence", "memory_changes") and "claim_id" in cols:
        where.append('"claim_id" IN (SELECT claim_id FROM main."memory_claims")')
    if table == "messages" and "session_id" in cols:
        # 外键语义自管：messages 没有真 FK，但会话不在主库里的消息灌进来就是孤儿（复位后 session_store 列会话会漏掉它们，
        # 会话页点进去是一条没有标题的会话）。sessions 已经先灌过了，这里按主库现有的会话过滤。
        where.append(f'"session_id" IN (SELECT session_id FROM main."sessions")')
    if where:
        sql += " WHERE " + " AND ".join(where)
    if table == "messages":
        sql += ' ORDER BY "created_at" ASC' if "created_at" in cols else ""
        if limit_msgs:  # 升序取窗口内最早的 N 条（时间线不断头）；要看更近的自己把 days 收窄
            sql += " LIMIT ?"
            args.append(limit_msgs)
    return sql, args


def _detach_world(app) -> None:
    """拆掉 world（单独一小段事务）：ATTACH 过的库会一直挂在这条连接上，拆晚了下一例再灌就是
    「database world is already in use」。而 DETACH 不能跟写入同事务——主库刚写过，事务里 DETACH 会撞「database world is locked」。"""
    try:
        with app.db.write() as c:
            c.execute("DETACH DATABASE world")
    except sqlite3.OperationalError as e:  # 「no such database: world」：这次 ATTACH 自己就失败了，没什么可拆
        if "no such database" not in str(e):
            raise


def _world_seed(app, path: Path, days: int, limit_msgs: int | None) -> dict:
    """在一个写事务里把快照库的「世界历史」灌回主库：ATTACH 快照 → 逐表 INSERT OR IGNORE … SELECT
    → 重建 memory_fts → 提交 → DETACH。
    只往 main 写，对 world 只发 SELECT（ATTACH 拿不到只读档：本仓库的 sqlite 连接没开 URI 文件名，
    `file:…?mode=ro` 这种 ATTACH 直接报「unable to open database」；只读靠「SQL 里一行写都没有」+ 调用方自己的快照纪律）。
    返回 {counts: {表: 真插进去的行数（memory_fts 是这次重建进去的条数，不是追加）}, skipped: [没灌的表 / 没灌的那部分]}；
    完整窗口内的行数与快照一致（session 不在主库的消息、快照缺的表都记进 skipped，不算失败——精简快照是合法的）。"""
    from ..mem import people_graph

    as_of = window_now()
    cutoff = as_of - days * 86400
    counts: dict[str, int] = {}
    skipped: list[str] = []
    try:
        with app.db.write() as c:  # 一个事务：要么这一例看到完整的历史，要么一行都没动
            try:
                c.execute("ATTACH DATABASE ? AS world", (str(path),))
            except sqlite3.DatabaseError as e:  # 魔数对但不是 sqlite（加密 / 截断）也在这里收
                raise RpcError("bad_request", f"快照库打不开：{path}（{e}）") from None
            world_tables = {r["name"] for r in c.execute("SELECT name FROM world.sqlite_master WHERE type='table'")}
            for table in WORLD_TABLES:
                if table not in world_tables:  # 精简快照少几张表是合法的：记一笔，继续灌别的
                    skipped.append(table)
                    continue
                cols = _seed_columns(c, table)
                if not cols:  # 同名的表但一列都不重合（快照是别的产品 / 别的世代）：当成这张表没有
                    skipped.append(table)
                    continue
                if table == "observation_bodies" and "obs_id" not in cols:  # 正文表靠 obs_id 跟观察对上，没有就对不上
                    skipped.append(table)
                    continue
                sql, args = _seed_statement(table, cols, cutoff, limit_msgs, as_of=as_of)
                counts[table] = c.execute(sql, args).rowcount
                if table == "messages" and {"session_id", "created_at"} <= set(cols):
                    edited = 'AND "updated_at" <= ? ' if "updated_at" in cols else ""
                    orphan = c.execute(
                        'SELECT COUNT(*) AS n FROM world."messages" '
                        f'WHERE "created_at" > ? AND "created_at" <= ? {edited}'
                        'AND "session_id" NOT IN (SELECT session_id FROM main."sessions")',
                        (cutoff, as_of, as_of) if edited else (cutoff, as_of)).fetchone()["n"]
                    if orphan:  # 没灌进去的那部分要报出来：调用方凭这个判断快照是不是配错了
                        skipped.append(f"messages:orphan={orphan}")
            if counts.get("people_seen"):
                # 已导入人物计数，从导入后的本地 rowid 往后增量统计，防止把历史消息算两次。
                for key, table in ((people_graph.KV_OBS, "observations"), (people_graph.KV_MSG, "messages")):
                    if counts.get(table):
                        last = c.execute(f'SELECT MAX(rowid) FROM main."{table}"').fetchone()[0]
                        app.db.kv_set_tx(c, key, str(last))
            # memory_fts 是**独立内容**的 fts5 表（没有触发器）：只灌 memory_claims 并不会让它可检索，
            # 复位又刚把它清空 → 记忆检索永远空，模型只能回「我这边没记着这件事」（v2 冒烟实测）。
            # 表是 mem.memory 的（store/tables.py 的属主登记），所以重建走它的入口 rebuild_index：
            # 先清空再灌 —— 这也是重复 seed 不会插出重复行的原因（memory_fts 没有唯一约束）。
            from ..mem.memory import rebuild_index

            main_tables = {r["name"] for r in c.execute("SELECT name FROM main.sqlite_master WHERE type='table'")}
            if "memory_fts" in main_tables:
                counts["memory_fts"] = rebuild_index(c)
    finally:
        _detach_world(app)  # 提交或回滚之后都要拆：留下挂着的 world，下一例的 ATTACH 直接失败
    try:
        from ..store import agent_sessions

        acounts = agent_sessions.seed_world(app, path, cutoff, as_of)
    except sqlite3.OperationalError as e:
        from ..store.db import missing_table
        if not missing_table(e):
            raise
        acounts = {}
    for k, v in acounts.items():
        if k in ("observations", "observation_bodies") and counts.get(k):
            counts[k] = int(counts[k]) + int(v)
        elif v or k not in counts:
            counts[k] = v
    if counts.get("people_seen") or counts.get("people_same"):
        people_graph._bump(app)
    # 事务外重建一次 FTS：触发器已经把这一批写入的索引段写好了，但批量插入会留下一堆小段，
    # 交给 store/db.py 的 scrub（有后台线程就交后台，裸库就地重建），与 reset_case 同款。
    app.db.scrub(vacuum=False, fts_budget_s=FTS_REBUILD_BUDGET_S)
    return {"counts": counts, "skipped": skipped}


def routes(app) -> "list[Route]":
    async def runtime_status(p: dict, conn) -> dict:
        """运行环境管理的当前状态：登记表、上次对账报告、环境事件、池、嵌套校验。只读。"""
        return await asyncio.to_thread(app.runtime_env.status)

    async def runtime_reconcile(p: dict, conn) -> dict:
        """现在做一次对账并返回报告（只报告孤儿和残留，不清理残留）。`reap:true` 且 runtime.toml reconcile.reap 开着（默认开）时，才会收登记过且起来时间对得上的。"""
        return {"enabled": True, **await asyncio.to_thread(app.runtime_env.reconcile, bool(p.get("reap")))}

    async def runtime_clean_residue(p: dict, conn) -> dict:
        """用户在运行中心点了「清理残留」：删登记里没有、够旧、像孤儿的临时目录 / 文件（浏览器临时档案、旧的显示套接字、密码文件）。不动任何进程。
        paths 给了就只清这几个（必须是这次重新查到的）。"""
        from ..runtime import ui as runtime_ui

        paths = p.get("paths")
        if paths is not None and not (isinstance(paths, list) and all(isinstance(x, str) for x in paths)):
            raise ValueError("paths 要是字符串数组")
        return {"enabled": True, **await asyncio.to_thread(runtime_ui.clean_residue, app.runtime_env, paths)}

    async def test_reset_case(p: dict, conn) -> dict:
        """**评测沙箱专用**（注册要 PAM_EVAL_SANDBOX=1 / PAM_TEST_MODE=1，执行只认 PAM_TEST_MODE=1，否则 forbidden）：
        把一例留下的运行态在进程内原子地清掉，
        入库走 app.db.write() 这一个写入口，不外部删 SQLite（不撞 WAL 锁、内存态也一起清）。
        keep_modules：复位之后要重新打开的功能模块 id（默认空）。
        clear_world：要不要连带清空灌进来的世界历史（observations / observation_bodies / goals / tasks /
        people_seen / people_same / memory_items 和目标子表及相关进度；默认 false = 只清运行态，与历史行为一致）。
        若 clear_world=true 且发现有效禁用、墓碑或待处理的遗忘补偿，返回 eval_forget_state_changed，必须换新临时核。
        返回 {ok, counts:{表: 删掉的行数}（诊断）, residual:{表: 清完还剩几行}（判据：除 sessions 的 1 行主会话外必须是 0；
        clear_world 时世界表也在里面且必须是 0）, notifications_read}。"""
        if not _test_mode():
            raise RpcError("forbidden", "test.reset_case 只在评测沙箱（PAM_TEST_MODE=1）里可用")
        keep = _keep_modules(p.get("keep_modules"), app)  # 参数先校验：不认识的名字直接回错，别清了一半才发现
        clear_world = _clear_world(p.get("clear_world"))
        # 一整段同步写（42 张表 DELETE + 世界表 + FTS 重建 + 会话重建）交给 store/db.py 既有的「完整同步写放工作线程」入口，
        # 不自己再起一个 to_thread（ops/ci/ratchet_misc.py 的 to_thread_calls 只减不增）。
        r = await write_off_loop(_reset_case, app, keep, clear_world)
        return {"ok": r["ok"], "counts": r["counts"], "residual": r["residual"], "notifications_read": r["notifications_read"]}

    async def test_set_clock(p: dict, conn) -> dict:
        """**评测沙箱专用**（PAM_TEST_MODE=1 才允许）：把冻结时钟推到另一个时刻。

        为什么需要：多轮/跨天用例（v2 的 memory/reference/persona 一共 40 条）要「第 3 轮是第二天」，
        而 `PAM_TEST_NOW` 只在起核时读一次。这里改的是进程内的环境变量 —— `pam.base.clock.frozen_now`
        每次调用都重读环境，所以下一次取「今天」就是新时刻；生产进程没有 PAM_TEST_MODE，永远进不来。
        返回 {ok, now, previous}。"""
        if not _test_mode():
            raise RpcError("forbidden", "test.set_clock 只在评测沙箱（PAM_TEST_MODE=1）里可用")
        raw = str(p.get("now") or "").strip()
        if not raw:
            raise RpcError("bad_request", "now 必填（ISO 8601）")
        try:
            datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            raise RpcError("bad_request", f"now 不是合法 ISO 8601：{raw[:40]}") from None
        previous = os.environ.get("PAM_TEST_NOW")
        os.environ["PAM_TEST_NOW"] = raw
        return {"ok": True, "now": raw, "previous": previous}

    async def test_world_seed(p: dict, conn) -> dict:
        """**评测沙箱专用**（PAM_TEST_MODE=1 才允许，否则 forbidden）：把一份只读快照库里的「真实世界历史」
        （真实历史会话与消息、真实记忆主张与证据、人 / 订单 / 目标 / 任务、观察）在进程内原子地灌回主库。
        与 test.reset_case 同一个写入口、同一个事务纪律：ATTACH 快照后只发 SELECT，写入全走 app.db.write()；
        每张表 INSERT OR IGNORE，所以「复位 → 灌历史」重复多少例都不会插出第二套行，counts 是这次真插进去的行数。
        memory_fts（独立内容的 fts5，没有触发器）在同一事务里按产品口径重建一次：counts["memory_fts"] 是这次重建进去的条数，
        重复调用不会翻倍（先清空再灌），记忆检索才拿得到灌回来的主张。
        path：快照库路径；days：消息 / 观察相对冻结时钟的窗口天数（默认 21）；limit：{"messages": N} 按表限行（缺省不限）。
        返回 {ok, counts:{表: 插入行数}, skipped:[没灌的表 / 没灌的那部分], path, days}。"""
        if not _test_mode():
            raise RpcError("forbidden", "test.world_seed 只在评测沙箱（PAM_TEST_MODE=1）里可用")
        path = _seed_path(p.get("path"))  # 参数先校验：路径 / 类型不对当场回错，别开了一半事务才发现
        days = _seed_days(p.get("days"))
        limit_msgs = _seed_limit(p.get("limit"))
        # 一整段同步写（ATTACH + 各表的 INSERT … SELECT + FTS 重建）交给 store/db.py 既有的「完整同步写放工作线程」入口，
        # 不自己再起 to_thread（ops/ci/ratchet_misc.py 的 to_thread_calls 只减不增）。
        r = await write_off_loop(_world_seed, app, path, days, limit_msgs)
        return {"ok": True, "counts": r["counts"], "skipped": r["skipped"], "path": str(path), "days": days}

    async def migration_resolve(p: dict, conn) -> dict:
        """改名迁移的软阻塞（two-databases 两份都有用户数据 / foreign-files 目录里有别人的文件）由人明确处置：
        action="takeover_old" = 用旧数据目录取代当前目录（当前目录先落只读快照、整目录挪到旁边的 .replaced-*，一个字节不删）；
        action="keep_current" = 就用当前库，以后不再自动接管旧目录。
        换过库时返回 restart=true：Core 要重开才用得到新的那份。没有软阻塞时什么都不动。"""
        from ..conf import pre_rename_migration

        action = str(p.get("action") or "")
        if action not in pre_rename_migration.RESOLVE_ACTIONS:
            raise ValueError("action 只能是 " + " 或 ".join(pre_rename_migration.RESOLVE_ACTIONS))
        def _resolve() -> dict:  # 目录改名 + 快照：慢活，登记线程（profile_id 是关键字参数，线程入口只接位置参数，包一层）
            return pre_rename_migration.resolve(app.cfg.data_dir, action, profile_id="")

        got = await app.job_manager.thread(_resolve, kind="migration")
        return {"action": got["action"], "pending": got["pending"], "changed": got["changed"], "restart": got["restart"],
                "replaced": got["replaced"], "backup": got["backup"], "blocked": got["blocked"], "errors": got["errors"],
                "ok": got["ok"]}

    out = [
        Route("runtime.status", runtime_status, owner="U25-entry-shell", kind="read", audience="internal"),
        Route("runtime.reconcile", runtime_reconcile, owner="U25-entry-shell", kind="write", audience="internal"),
        Route("runtime.clean_residue", runtime_clean_residue, owner="U25-entry-shell", kind="write"),
    ]
    if _sandbox_routes_on():
        # 评测沙箱专用三条：不设开关就一条都不登记（产品进程的方法表里也就没有它们）。
        # sandbox_only=True 让 proto/methods.json 的这几条带上同一标记：这张表是产品契约，
        # 读者要知道「这行只在沙箱装置里存在」，不能当成产品接口去调。
        out += [
            # 清一例的运行态。docstring 里写清 residual 是判据、counts 只是诊断。
            Route("test.reset_case", test_reset_case, owner="U25-entry-shell", kind="write", audience="internal",
                  sandbox_only=True),
            # 把真实世界历史从只读快照灌回来（复位之后调）。counts 是这次真插进去的行数，skipped 是没灌的那部分。
            Route("test.world_seed", test_world_seed, owner="U25-entry-shell", kind="write", audience="internal",
                  sandbox_only=True),
            # 推进冻结时钟（跨天/跨轮用例用）。只改进程内 env，生产进不来。
            Route("test.set_clock", test_set_clock, owner="U25-entry-shell", kind="write", audience="internal",
                  sandbox_only=True),
        ]
    out.append(Route("migration.resolve", migration_resolve, owner="U12-data-lifecycle", kind="write", max_inflight=1))
    return out
