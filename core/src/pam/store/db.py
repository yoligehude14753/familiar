# SQLite(WAL) 存储：建表 + 统一写作用域（BEGIN IMMEDIATE，异常即回滚）。
# 用法：db = DB(path); with db.write() as c: c.execute(...)；读用 db.all()/db.one()
# 说明：写作用域内不含 await，asyncio 取消不会落在写与 commit 之间（retro G8）。
# 建表 / 补列只有两个入口：本文件的 SCHEMA，或属主模块调 DB.ensure(ddl, columns)（建表语句留在属主文件，执行只走 ensure）。
#   加可空列、删表不升 SCHEMA_VERSION。
# 库版本（PRAGMA user_version = SCHEMA_VERSION，R3-27 / G-D35-11）：改了库结构且老版本 Core 打不开 / 读不对时（不是上面那两种）把 SCHEMA_VERSION 加一。
#   例外：老版本可以不认的可空列不加一（老 Core 照样能开这个库，回退不受影响）。条件是旧代码不读不写它也不出错，丢了只是退回旧的显示，
#   例如 units.summary / units.points（没有就按全文开头显示）。这种列在 SCHEMA 里注明，并在 tests/test_feed_card.py 那样带一条「没有这列的代码能开有这列的库」的用例。
#   打开比这个版本新的库（老 Core 打开新版写过的库）直接拒绝、不碰它；打开老库先在 <库所在目录>/backups/ 留一份升级前的副本（pre-upgrade-v<升级前版本>-<时间>.db，
#   留最近 PRE_UPGRADE_KEPT 份），再补表补列；补到一半出错就用这份换回去再报错，库保持升级前的样子，换回老版本 Core 照样能开。
from __future__ import annotations

import asyncio
import errno
import json
import logging
import queue
import re
import shutil
import sqlite3
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from itertools import islice
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from ..base import oscompat

SCHEMA_VERSION = 3  # 3：agent.* 观察 / 正文 / 来源与 agent_ingest_files 拆进 agent_sessions.db；messages.session_seq / sessions 序号列 / compactions 边界列 / memory_fts 五列
PRE_UPGRADE_KEPT = 2
PRE_UPGRADE_KEEP_DAYS = 7.0  # 升级前快照的保留期：7 天内不因为「只留最近 N 份」提前删还没到期的副本
PRE_UPGRADE_MARGIN = 256 * 1024 * 1024  # 留升级前副本时在库大小之外还要剩的空间（自定）
NO_PARAMS: tuple = ()
"""升级语句「不带参数」的显式写法（DB._run_optional 的默认值）。

用常量而不是裸 `()`：这类升级 UPDATE 带不带 ? 是语句自己的事，调用点照抄常量就是「这条语句确实没有参数」，
不是「忘了填参数就按空参数跑」——空参数跑一条带 ? 的语句 sqlite 会直接报错，那不该看起来像正常写法。"""
log = logging.getLogger("pam.db")
_write_worker = threading.local()

# 运行时双库单向锁序守卫（R7）：rank 1 = pam.db，rank 2 = agent_sessions.db。
# 只允许先拿 rank 1 再拿 rank 2；同一线程持有 agent_sessions 的锁时任何再去拿 pam.db 锁的调用
# 必须在等待锁之前立刻报错，避免 pam.db 与 agent_sessions.db 之间形成 ABBA 死锁。
_DB_LOCK_RANK_PAM = 1
_DB_LOCK_RANK_AGENT_SESSIONS = 2
_DUAL_DB_LOCK_ORDER_ERROR = "dual-db lock order violation: agent_sessions -> pam"
_dual_db_lock_state = threading.local()


def _dual_db_held_ranks() -> list[int]:
    ranks = getattr(_dual_db_lock_state, "ranks", None)
    if ranks is None:
        ranks = _dual_db_lock_state.ranks = []
    return ranks


def _dual_db_check_acquire(rank: int) -> None:
    """获取排在前面的 pam.db 锁前检查：本线程若正持有 agent_sessions.db 的锁、且尚未持有 pam.db 锁，立即抛出。
    已持有 pam.db 锁时的嵌套（pam -> agent -> pam）是可重入且不会等待的，放行；真正会等待的反序（agent -> pam）必拒。"""
    ranks = getattr(_dual_db_lock_state, "ranks", None)
    if (rank == _DB_LOCK_RANK_PAM and ranks and _DB_LOCK_RANK_AGENT_SESSIONS in ranks
            and _DB_LOCK_RANK_PAM not in ranks):
        raise RuntimeError(_DUAL_DB_LOCK_ORDER_ERROR)


def _dual_db_mark_acquired(rank: int) -> None:
    _dual_db_held_ranks().append(rank)


def _dual_db_mark_released(rank: int) -> None:
    ranks = getattr(_dual_db_lock_state, "ranks", None)
    if not ranks:
        return
    for i in range(len(ranks) - 1, -1, -1):
        if ranks[i] == rank:
            del ranks[i]
            return


class ControlReadBusy(sqlite3.OperationalError):
    """The control operation could not read a committed value within its budget."""


class _ControlReadCancelled(asyncio.CancelledError):
    """只在同步读回调内传播，避免被业务的 SQLite / Exception 处理器当成一项数据读取失败。"""


async def write_off_loop(write: Callable, /, *args, **kwargs):
    """在登记线程执行一次完整同步写。开工后的取消等到提交或回滚，票由写线程归还。"""
    from ..jobs import bg  # jobs.registry 落盘也经过这里，线程只在 bg 的内存账登记

    def run():
        _write_worker.active = True
        try:
            return write(*args, **kwargs)
        finally:
            del _write_worker.active

    return await bg.current().thread(run, kind="db_write", name="db.write", settle=True)


class SchemaTooNew(RuntimeError):
    """库是更新版本的 Familiar 写的（user_version > SCHEMA_VERSION）。不是 sqlite3.DatabaseError：不能走坏库抢救。"""

    def __init__(self, path: Path, found: int):
        self.path, self.found = Path(path), found
        backups = sorted((self.path.parent / "backups").glob(f"pre-upgrade-v{SCHEMA_VERSION}-*.db"))
        # 打开数据库时实例还没完成装配，从同一数据目录读取语言设置。
        from ..conf.config_check import read_section

        if read_section(self.path.parent, "locale").get("language") == "en":
            back = (f"To go back, replace {self.path.name} with the pre-upgrade copy {backups[-1]}." if backups
                    else "To go back, restore a backup in Settings › Backup & reset › Automatic backups.")
            super().__init__(f"A newer version of Familiar saved this data. Update Familiar to open it. {back}")
        else:
            back = (f"要退回这个版本，用升级前留的 {backups[-1]} 换回 {self.path.name}。" if backups
                    else "要退回这个版本，请到设置 › 备份与重置 › 自动备份恢复数据。")
            super().__init__(f"这份数据由更新版本的 Familiar 保存，请升级后再打开。{back}")


class PreUpgradeBackupError(RuntimeError):
    """升级前整库副本没做成或没通过校验：升级中止，原库保持不动。"""


SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, origin_core TEXT NOT NULL DEFAULT 'local',
  type TEXT NOT NULL, payload TEXT NOT NULL, ts REAL NOT NULL, session_id TEXT);
CREATE INDEX IF NOT EXISTS ix_events_type ON events(type);
CREATE INDEX IF NOT EXISTS ix_events_session_type ON events(session_id, type);
CREATE TABLE IF NOT EXISTS sessions (
  session_id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT, parent_id TEXT,
  context TEXT NOT NULL DEFAULT '{}', summary TEXT NOT NULL DEFAULT '',
  pinned INTEGER NOT NULL DEFAULT 0, archived INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL, updated_at REAL NOT NULL,
  depth INTEGER NOT NULL DEFAULT 0, seen_at REAL, manual_unread INTEGER NOT NULL DEFAULT 0, archived_at REAL, pinned_at REAL,
  next_message_seq INTEGER NOT NULL DEFAULT 1, settled_turn_seq INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS messages (
  message_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL,
  content TEXT NOT NULL DEFAULT '', tool_calls TEXT, tool_call_id TEXT, name TEXT,
  reply_to TEXT, meta TEXT NOT NULL DEFAULT '{}', compacted INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  reply_target TEXT, updated_at REAL NOT NULL DEFAULT 0,
  session_seq INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_messages_session ON messages(session_id, created_at);
CREATE INDEX IF NOT EXISTS ix_messages_active_session ON messages(session_id, created_at) WHERE compacted=0;
CREATE INDEX IF NOT EXISTS ix_messages_user_at ON messages(created_at) WHERE role='user';
CREATE INDEX IF NOT EXISTS ix_messages_session_seq ON messages(session_id, session_seq);
CREATE INDEX IF NOT EXISTS ix_messages_active_seq ON messages(session_id, session_seq) WHERE compacted=0;
CREATE TABLE IF NOT EXISTS usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, model TEXT,
  prompt_tokens INTEGER, completion_tokens INTEGER, ts REAL,
  source TEXT, source_id TEXT, origin TEXT, status TEXT, estimated INTEGER, redo_of INTEGER, tier INTEGER, bg INTEGER, run_ref TEXT, peer TEXT, run_id TEXT, kind TEXT, ttft_ms INTEGER, dur_ms INTEGER, continues INTEGER,
  cached_input_tokens INTEGER, cache_write_tokens INTEGER, usage_details_json TEXT);
CREATE TABLE IF NOT EXISTS goals (
  goal_id TEXT PRIMARY KEY, parent_id TEXT, title TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '',
  description TEXT NOT NULL DEFAULT '', momentum TEXT NOT NULL DEFAULT '',
  momentum_status TEXT NOT NULL DEFAULT 'on_track', source TEXT NOT NULL DEFAULT 'user_goal',
  status TEXT NOT NULL DEFAULT 'active', thread_session_id TEXT,
  acceptance_rules TEXT NOT NULL DEFAULT '[]', position INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL, updated_at REAL NOT NULL,
  category TEXT, completed_at REAL, momentum_at REAL, slug TEXT, loop TEXT, loop_cfg TEXT, loop_state TEXT, loop_next_at REAL, loop_wake_at REAL, loop_wake_why TEXT, loop_seen_at REAL, loop_fp TEXT, loop_stall INTEGER NOT NULL DEFAULT 0, loop_fails INTEGER NOT NULL DEFAULT 0, loop_reason TEXT, preset TEXT);
CREATE TABLE IF NOT EXISTS goal_updates (
  update_id TEXT PRIMARY KEY, goal_id TEXT NOT NULL, title TEXT NOT NULL,
  summary TEXT NOT NULL DEFAULT '', effective_at REAL NOT NULL,
  source TEXT NOT NULL DEFAULT '');
-- 目标 loop 的每一圈（docs/design/loop.md）：trigger = start / schedule / wake / continue / retry / resume / manual；
-- status = 统一词（jobs/vocab.py）：running / succeeded / failed / cancelled；reason_code 记细分：partial（步数或时间用完，状态已存，下一圈接着做）/ quiet（查过了没有新东西）/ timeout；note 这一圈做了什么
CREATE TABLE IF NOT EXISTS goal_loop_runs (
  run_id TEXT PRIMARY KEY, goal_id TEXT NOT NULL, trigger TEXT NOT NULL, status TEXT NOT NULL, segment TEXT,
  started_at REAL NOT NULL, finished_at REAL, note TEXT, error TEXT, tokens INTEGER NOT NULL DEFAULT 0, steps INTEGER,
  session_id TEXT, message_id TEXT, reason_code TEXT);
CREATE INDEX IF NOT EXISTS ix_goal_loop_runs ON goal_loop_runs(goal_id, started_at);
CREATE TABLE IF NOT EXISTS goal_suggestions (
  suggestion_id TEXT PRIMARY KEY, goal_id TEXT NOT NULL, idea_id TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'pending', created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS ideas (
  idea_id TEXT PRIMARY KEY, title TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '',
  rationale TEXT NOT NULL DEFAULT '', action TEXT NOT NULL DEFAULT '',
  relevance REAL, novelty REAL, feasibility REAL, value REAL, composite REAL,
  dedup_key TEXT NOT NULL, expires_at REAL NOT NULL, generator TEXT, lane TEXT,
  goal_id TEXT, status TEXT NOT NULL DEFAULT 'active', feedback TEXT,
  build_status TEXT NOT NULL DEFAULT 'not_started', session_id TEXT, created_at REAL NOT NULL,
  domain TEXT, signal TEXT, self_ratings TEXT, contract TEXT, craft REAL, date_label TEXT, retired_reason TEXT, run_id TEXT, icon TEXT, source TEXT, category_label TEXT, build_summary TEXT, items TEXT, data_connections TEXT, prerequisite_notes TEXT, catalog_id TEXT, catalog_version TEXT);
CREATE INDEX IF NOT EXISTS ix_ideas_dedup ON ideas(dedup_key);
CREATE TABLE IF NOT EXISTS inspiration_adoptions (
  catalog_id TEXT PRIMARY KEY, version TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
  skill_ref TEXT NOT NULL, installed_hash TEXT NOT NULL, added_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS inspiration_runs (
  run_id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, catalog_id TEXT NOT NULL,
  catalog_version TEXT NOT NULL, fixture_version TEXT NOT NULL, session_id TEXT,
  status TEXT NOT NULL, blockers TEXT NOT NULL DEFAULT '[]', error TEXT, acceptance_result TEXT, verified_at REAL,
  created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS ix_inspiration_runs_catalog ON inspiration_runs(catalog_id, created_at);
CREATE TABLE IF NOT EXISTS inspiration_feedback (
  catalog_id TEXT PRIMARY KEY, kind TEXT NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS tasks (
  job_id TEXT PRIMARY KEY, title TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'agent',
  prompt TEXT NOT NULL DEFAULT '', schedule_key TEXT NOT NULL, timezone TEXT,
  next_run_at REAL, enabled INTEGER NOT NULL DEFAULT 1, is_heartbeat INTEGER NOT NULL DEFAULT 0,
  goal_id TEXT, acceptance_rules TEXT NOT NULL DEFAULT '[]', session_id TEXT,
  retry_count INTEGER NOT NULL DEFAULT 0, pending_trigger TEXT,
  created_at REAL NOT NULL, updated_at REAL NOT NULL,
  paused_reason TEXT, done_when TEXT, until_at REAL, finish_requested TEXT, finished_reason TEXT, finished_at REAL, created_by TEXT, object_key TEXT, source TEXT, remind TEXT, streak_from REAL);
CREATE TABLE IF NOT EXISTS task_runs (
  run_id TEXT PRIMARY KEY, job_id TEXT NOT NULL, trigger TEXT NOT NULL, status TEXT NOT NULL,
  attempt INTEGER NOT NULL DEFAULT 1, scheduled_for REAL, started_at REAL, finished_at REAL,
  result TEXT, error TEXT, message_id TEXT, reason_code TEXT, continues_run_id TEXT, root_run_id TEXT, ready_at REAL, cancel_requested_at REAL);
CREATE INDEX IF NOT EXISTS ix_runs_job ON task_runs(job_id, started_at);
CREATE INDEX IF NOT EXISTS ix_runs_job_status ON task_runs(job_id, status);
CREATE TABLE IF NOT EXISTS feed_mentions (
  mention_id TEXT PRIMARY KEY, message_id TEXT, quote TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL, what TEXT NOT NULL,
  topic TEXT NOT NULL DEFAULT '', until REAL, confidence REAL, created_at REAL NOT NULL, deleted_at REAL);
CREATE TABLE IF NOT EXISTS harvest_items (
  item_id TEXT PRIMARY KEY, source TEXT NOT NULL, url TEXT NOT NULL UNIQUE, title TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '',
  format_hint TEXT, media TEXT, tags TEXT, card TEXT, use TEXT, reason TEXT, priority REAL,
  state TEXT NOT NULL DEFAULT 'new', unit_id TEXT, fetched_at REAL NOT NULL, delivered_at REAL,
  seed_kind TEXT, seed_angle TEXT, seed_state TEXT, dup_of TEXT);
CREATE INDEX IF NOT EXISTS ix_harvest_state ON harvest_items(state, fetched_at);
CREATE TABLE IF NOT EXISTS gen_cards (
  card_id TEXT PRIMARY KEY, kind TEXT NOT NULL, seed_id TEXT, card TEXT NOT NULL, refs TEXT NOT NULL DEFAULT '[]', chart TEXT,
  priority REAL, state TEXT NOT NULL DEFAULT 'ready', reason TEXT, unit_id TEXT, created_at REAL NOT NULL, delivered_at REAL);
CREATE INDEX IF NOT EXISTS ix_gen_state ON gen_cards(state, created_at);
CREATE TABLE IF NOT EXISTS feed_prompts (
  prompt_id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, prompt TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS editions (
  edition_id TEXT PRIMARY KEY, prompt_id TEXT NOT NULL, kind TEXT NOT NULL, day TEXT NOT NULL,
  title TEXT, trigger TEXT, generated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS units (
  unit_id TEXT PRIMARY KEY, edition_id TEXT NOT NULL, prompt_id TEXT NOT NULL, position INTEGER,
  kicker TEXT, title TEXT NOT NULL, body_md TEXT NOT NULL, sources TEXT NOT NULL DEFAULT '[]',
  why_did_i_see_this TEXT NOT NULL DEFAULT '', verify_hint TEXT NOT NULL DEFAULT '',
  category TEXT, origin TEXT NOT NULL DEFAULT 'generated', idea_id TEXT, reaction TEXT,
  seen_at REAL, dwell_ms INTEGER, discuss_count INTEGER NOT NULL DEFAULT 0,
  deleted INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL,
  beat TEXT, stake_type TEXT, act_by TEXT, run_id TEXT, reacted_at REAL, reaction_read TEXT, attachment TEXT, review TEXT, summary TEXT, points TEXT, artifact_id TEXT, source_session_id TEXT, source_message_id TEXT, source_presentation_id TEXT, output_source TEXT, card_kind TEXT);
CREATE TABLE IF NOT EXISTS approvals (
  approval_id TEXT PRIMARY KEY, tool TEXT NOT NULL, payload TEXT NOT NULL,
  scope TEXT NOT NULL DEFAULT '{}', origin TEXT NOT NULL DEFAULT 'chat', session_id TEXT,
  status TEXT NOT NULL DEFAULT 'pending', decision TEXT, edited_payload TEXT,
  reason TEXT, created_at REAL NOT NULL, decided_at REAL,
  card TEXT, message_id TEXT, job_id TEXT, idea_id TEXT, turn_id TEXT, audit INTEGER NOT NULL DEFAULT 0, decided_by TEXT, later TEXT, deleted_at REAL, outcome TEXT,
  source_session_id TEXT, source_message_id TEXT, owner_id TEXT, principal TEXT, invocation_id TEXT, executor TEXT,
  execution_tool TEXT, execution_payload TEXT, request_context TEXT, execution_state TEXT, consumed_at REAL, replaced_by TEXT, detached INTEGER NOT NULL DEFAULT 0);
-- 回合账本（块1，U13）：一轮回合的唯一权威状态。claim 写初始行（status=claimed），bind 补输入与来源（running），
-- finish 写终态与收尾时刻；停止来源 stop_how 由 cancel 在按下那一刻写（进程随后被杀也留得住，重启不再自动接着做）。
-- status 的活态只有 claimed / running（turn_registry.ACTIVE_STATUSES），其余都是终态（回合结局）。
CREATE TABLE IF NOT EXISTS turns (
  turn_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, run_id TEXT NOT NULL, input_message_id TEXT,
  origin TEXT NOT NULL DEFAULT 'chat', status TEXT NOT NULL DEFAULT 'claimed', stop_how TEXT,
  created_at REAL NOT NULL, settled_at REAL);
CREATE INDEX IF NOT EXISTS ix_turns_session ON turns(session_id, created_at);
CREATE INDEX IF NOT EXISTS ix_turns_active ON turns(session_id) WHERE status IN ('claimed','running');
CREATE TABLE IF NOT EXISTS grants (
  grant_id TEXT PRIMARY KEY, tool TEXT NOT NULL, effect TEXT NOT NULL, scope_kind TEXT NOT NULL,
  scope_value TEXT, lifetime TEXT NOT NULL, session_id TEXT, source_approval TEXT,
  created_at REAL NOT NULL,
  scope_type TEXT, scope_id TEXT, expires_at REAL);
CREATE TABLE IF NOT EXISTS outbox (
  outbox_id TEXT PRIMARY KEY, recipient TEXT NOT NULL, channel TEXT, subject TEXT, body TEXT NOT NULL,
  approval_id TEXT, status TEXT NOT NULL DEFAULT 'queued', created_at REAL NOT NULL,
  via TEXT, session_id TEXT, external_id TEXT, error TEXT, sent_at REAL, meta TEXT);
CREATE TABLE IF NOT EXISTS artifacts (
  artifact_id TEXT PRIMARY KEY, title TEXT NOT NULL, kind TEXT NOT NULL, path TEXT NOT NULL,
  session_id TEXT, pinned INTEGER NOT NULL DEFAULT 0, deleted INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  pinned_at REAL, meta TEXT, sha256 TEXT);
-- 条目的处置态 consolidation_state（块 3 / C3-06，属主 mem/memory.py 的 ITEM_STATES）：整理窗口只取 pending；
-- consolidated 是派生列（pending=0，其余=1），检索索引 / 摄入进度 / 设备删除这些按它读的地方口径不变。
-- 枚举写在 CHECK 里（SQLite 要字面量，两份由 core/tests/test_b3b_constraints.py 和 ITEM_STATES 逐项比对）；老库由 _migrate 补列并回填。
CREATE TABLE IF NOT EXISTS memory_items (
  item_id TEXT PRIMARY KEY, text TEXT NOT NULL, source TEXT, created_at REAL NOT NULL,
  consolidated INTEGER NOT NULL DEFAULT 0,
  source_ref TEXT, observed_at REAL, kind TEXT,
  consolidation_state TEXT NOT NULL DEFAULT 'pending' CONSTRAINT ck_memory_items_state
    CHECK (consolidation_state IN ('pending', 'extracted', 'dropped_judge', 'blocked_secret', 'skipped_no_quote')));
CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(ref, kind, text, topic, bigrams, tokenize='trigram');
-- 纠正回写（C0 §4.3）：用户在记忆页删 / 改了一条推断 → 同 origin 同主题的后续推断置信度封顶、标 hypothesis；
-- 删除（action=forget）只留主题词不留原文；改写（action=edit）留旧文字按字面比
CREATE TABLE IF NOT EXISTS memory_corrections (
  rule_id TEXT PRIMARY KEY, origin TEXT NOT NULL, topic TEXT, text TEXT NOT NULL DEFAULT '', claim_id TEXT, action TEXT NOT NULL, created_at REAL NOT NULL);
-- 长期论证（docs/design/portrait.md §C，memory_review.py）：一条结论的证据一份一份记（support 印证 / against 否定）；每次升级、降级、过期、合并留一条变化记录
CREATE TABLE IF NOT EXISTS memory_evidence (
  claim_id TEXT NOT NULL, source_ref TEXT NOT NULL, origin TEXT NOT NULL, observed_at REAL NOT NULL, stance TEXT NOT NULL DEFAULT 'support',
  created_at REAL NOT NULL, PRIMARY KEY (claim_id, source_ref));
CREATE TABLE IF NOT EXISTS memory_changes (
  change_id TEXT PRIMARY KEY, claim_id TEXT NOT NULL, action TEXT NOT NULL, text TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '',
  from_conf REAL, to_conf REAL, other_claim_id TEXT, created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS ix_memory_changes_at ON memory_changes(created_at);
-- 逆向 C4：用一段摘要替换一段连续历史（首末消息 id），summary 作为一条消息留在原位置
CREATE TABLE IF NOT EXISTS compactions (
  compaction_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, first_message_id TEXT, last_message_id TEXT,
  replaced INTEGER NOT NULL, summary_message_id TEXT, summary_text TEXT NOT NULL, flushed INTEGER NOT NULL DEFAULT 0,
  model TEXT, created_at REAL NOT NULL, first_seq INTEGER, last_seq INTEGER);
CREATE TABLE IF NOT EXISTS todos (session_id TEXT PRIMARY KEY, items TEXT NOT NULL DEFAULT '[]', updated_at REAL NOT NULL);
-- 手机上替用户付款（phone_pay.py）：pay_orders = 手机任务到过的确认订单 / 收银台页（用来核对「用户看过哪一单」）；
-- pay_consents = 对某一单的批准（source=card：付款卡上批的；source=message：用户在对话里说的，这里只为记下已经点过几次付款按钮）
CREATE TABLE IF NOT EXISTS pay_orders (
  order_id TEXT PRIMARY KEY, session_id TEXT, run_id TEXT NOT NULL, app TEXT NOT NULL, amount_minor INTEGER NOT NULL,
  facts TEXT NOT NULL, seen_at REAL NOT NULL, last_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS ix_pay_orders_session ON pay_orders(session_id, seen_at);
CREATE TABLE IF NOT EXISTS pay_consents (
  consent_id TEXT PRIMARY KEY, session_id TEXT, app TEXT NOT NULL, facts TEXT NOT NULL, source TEXT NOT NULL, source_id TEXT NOT NULL,
  created_at REAL NOT NULL, expires_at REAL NOT NULL, taps TEXT NOT NULL DEFAULT '[]', revoked_at REAL);
CREATE INDEX IF NOT EXISTS ix_pay_consents_session ON pay_consents(session_id, created_at);
-- 逆向 F：工具产出富卡片 -> embed token -> delta.presentation 挂到宿主消息
CREATE TABLE IF NOT EXISTS presentations (
  presentation_id TEXT PRIMARY KEY, kind TEXT NOT NULL, data TEXT NOT NULL, session_id TEXT, message_id TEXT,
  state TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL,
  updated_at REAL NOT NULL DEFAULT 0, state_seq INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_presentations_message ON presentations(message_id);
-- 云电脑窗口元数据（docs/cloudpc-usability-1107.md 问题 2）：Chromium / 租约本身在进程里，Core 重启就没了；这张表让重启后还能列出窗口、把卡片标成「已关闭」而不是凭空消失
CREATE TABLE IF NOT EXISTS browser_windows (
  task_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, worker_session_id TEXT, presentation_id TEXT, title TEXT NOT NULL,
  owner_kind TEXT NOT NULL DEFAULT 'main_agent', origin TEXT NOT NULL DEFAULT 'chat', profile TEXT NOT NULL DEFAULT 'default',
  target TEXT NOT NULL DEFAULT 'cloud', device_id TEXT, status TEXT NOT NULL, active_tab TEXT, last_step TEXT,
  created_at REAL NOT NULL, updated_at REAL NOT NULL, closed_at REAL, lost_at REAL, started_by TEXT, unattended INTEGER NOT NULL DEFAULT 0);
-- 逆向 C3：子 agent，depth 最多 2（root=0 -> coordinator=1 -> worker=2）
CREATE TABLE IF NOT EXISTS subagents (
  agent_id TEXT PRIMARY KEY, parent_session_id TEXT NOT NULL, session_id TEXT NOT NULL, depth INTEGER NOT NULL,
  title TEXT, task TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'running', result TEXT, error TEXT,
  delivered INTEGER NOT NULL DEFAULT 0, model TEXT, created_at REAL NOT NULL, finished_at REAL, reason_code TEXT);
-- 逆向 E0：后台管线 run 与 step 记录
CREATE TABLE IF NOT EXISTS workflow_runs (
  run_id TEXT PRIMARY KEY, workflow TEXT NOT NULL, trigger TEXT, status TEXT NOT NULL DEFAULT 'running', outcome TEXT,
  summary TEXT, started_at REAL NOT NULL, finished_at REAL, reason_code TEXT);
CREATE TABLE IF NOT EXISTS workflow_steps (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, step TEXT NOT NULL, kind TEXT NOT NULL, model TEXT,
  status TEXT NOT NULL, output TEXT, error TEXT, started_at REAL NOT NULL, finished_at REAL, reason_code TEXT);
-- 管线看板的两条读路径（BUG-05）：按工作流 + 状态取最近几跑、按运行号取它的一串 step。started_at DESC 跟着索引走，不再整表扫。
CREATE INDEX IF NOT EXISTS ix_workflow_runs_wf ON workflow_runs(workflow, status, started_at DESC);
CREATE INDEX IF NOT EXISTS ix_workflow_steps_run ON workflow_steps(run_id);
-- 结论的状态（块 3 / C3-03）：唯一迁移入口是 mem/memory_source.py 的 transition()（状态集合 STATUSES + 合法转移表 + CAS）。
-- 存储层再兜一道：status 的枚举写进 CHECK（字面量；由 core/tests/test_b3b_constraints.py 和 memory_source.STATUSES 逐项比对）。
-- 'rejected' 是历史遗留词（老版本写过；现在只有 memory_files.HIDDEN_STATUS / data_controls.CLAIM_STATUSES 还认得它，没有任何地方再写）：
-- 留在枚举里只为让旧库 / 旧导出里这类行在新库里还能读、还能被清理，新代码别用它。
-- 老库不动它：SQLite 不能给已有列加 CHECK，整表重建要在开库时搬一份用户记忆数据（没有库版本升级那份备份兜底），
-- 换来的只是「旧代码写错一个状态词时更早报错」；老库的状态由 transition 的 CAS + 下面 _migrate 建的触发器守。
CREATE TABLE IF NOT EXISTS memory_claims (
  claim_id TEXT PRIMARY KEY, kind TEXT NOT NULL, text TEXT NOT NULL, source TEXT, quote TEXT,
  status TEXT NOT NULL DEFAULT 'kept' CONSTRAINT ck_memory_claims_status
    CHECK (status IN ('pending', 'accepted', 'queued', 'retry', 'stuck', 'kept', 'demoted', 'superseded', 'retracted', 'dropped', 'expired', 'forgotten', 'rejected', 'active')),
  run_id TEXT, created_at REAL NOT NULL,
  supersedes_claim_id TEXT, target TEXT NOT NULL DEFAULT 'memory', source_message_id TEXT, owed_by TEXT, valid_until REAL, salience INTEGER NOT NULL DEFAULT 2, confidence REAL NOT NULL DEFAULT 0.8, sensitivity TEXT NOT NULL DEFAULT 'normal', first_seen REAL, reinforced_at REAL, retries INTEGER NOT NULL DEFAULT 0, last_error TEXT, merged_at REAL, explicit INTEGER NOT NULL DEFAULT 0, origin TEXT, source_ref TEXT, observed_at REAL, hypothesis INTEGER NOT NULL DEFAULT 0, reviewed_at REAL, basis TEXT, evidence TEXT, turn_ref TEXT, prev_status TEXT, retracted_at REAL, retract_reason TEXT, topic TEXT,
  -- 来源分级（CORE-ARCH-3，mem/memory_provenance.py）：user_explicit / device_observed / transient_third_party；老行为空，读侧不猜，不标签
  provenance TEXT);
-- 记忆注入留痕（mem/memory.py log_recall / recall_trace）：这一轮哪几条记忆进了 prompt、当时的 query 和排序位。
-- 只增不改；ref 是检索结果的 ref（这套注入全是 claim，所以 ref = claim_id；将来接检索侧可以记 MEMORY.md#3 / chat:<id>，那时 claim_id 为空）。
-- 不存记忆正文。query 是他的原话，所以算原文：忘掉命中删行（on_hit=delete），删会话跟着删（on_session=delete），30 天自动清（tables.py 的 Keep）。
CREATE TABLE IF NOT EXISTS memory_recall_log (
  id TEXT PRIMARY KEY, at REAL NOT NULL, session_id TEXT NOT NULL, turn_ref TEXT NOT NULL,
  query TEXT, ref TEXT NOT NULL, claim_id TEXT, score REAL, rank INTEGER, injected INTEGER NOT NULL DEFAULT 1);
CREATE INDEX IF NOT EXISTS ix_memory_recall_at ON memory_recall_log(at);
CREATE INDEX IF NOT EXISTS ix_memory_recall_ref ON memory_recall_log(ref);
CREATE INDEX IF NOT EXISTS ix_memory_recall_turn ON memory_recall_log(session_id, turn_ref);
-- 遗忘禁用表（mem/forget_block.py）：用户确认过要忘掉的说法（小写）。遗忘执行时按它删现有数据，并作为 {{no_record}} 交给写记忆的步骤和主聊天自己遵守；写入处不拦截。
-- label 是记忆页「不再记的话题」显示的那一条（空的只拿来挡）；exclude 是别人的更长名字（JSON 数组），匹配前先遮掉
CREATE TABLE IF NOT EXISTS forget_block (term TEXT PRIMARY KEY, label TEXT NOT NULL DEFAULT '', exclude TEXT NOT NULL DEFAULT '[]', created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS forget_tombstones(
  tombstone_id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  term TEXT NOT NULL DEFAULT '',
  claim_id TEXT,
  category TEXT NOT NULL DEFAULT '',
  label TEXT NOT NULL DEFAULT '',
  session_id TEXT,
  created_at REAL NOT NULL,
  audit_id TEXT,
  -- 解禁时刻（A17-001，mem/forget_run.py 的 release / unrelease）：他解除这一行话题时写上。空 = 墓碑还在屏蔽任何内容；
  -- 有值 = 只挡解禁之前记下的内容（created_at <= released_at），之后再记下的说法放行。删掉的 claim_id 不受它影响，始终排除。
  released_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_forget_tombstones_kind_term ON forget_tombstones(kind, term, COALESCE(claim_id, ''));
CREATE TABLE IF NOT EXISTS forget_compensation(
  job_id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  target TEXT NOT NULL,
  payload TEXT NOT NULL DEFAULT '{}',
  claim_id TEXT,
  attempt INTEGER NOT NULL DEFAULT 0,
  state TEXT NOT NULL DEFAULT 'pending',
  last_error TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_forget_compensation_state ON forget_compensation(state, created_at);
CREATE TABLE IF NOT EXISTS data_audit_log(
  audit_id TEXT PRIMARY KEY,
  at REAL NOT NULL,
  op TEXT NOT NULL,
  category TEXT NOT NULL DEFAULT '',
  items INTEGER NOT NULL DEFAULT 0,
  digest TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT '',
  session_id TEXT,
  prev TEXT NOT NULL DEFAULT '',
  chain TEXT NOT NULL DEFAULT ''
);
CREATE TRIGGER IF NOT EXISTS data_audit_log_append_only_update BEFORE UPDATE ON data_audit_log
BEGIN
  SELECT RAISE(ABORT, 'data_audit_log 只追加：不能改');
END;
-- 逆向 H5：Studying 的 learning state（每目标一行）
CREATE TABLE IF NOT EXISTS goal_learning (
  goal_id TEXT PRIMARY KEY, last_studied_at REAL, next_review_at REAL, studies INTEGER NOT NULL DEFAULT 0,
  briefs INTEGER NOT NULL DEFAULT 0, last_disposition TEXT, updated_at REAL);
CREATE TABLE IF NOT EXISTS proactive_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, item_key TEXT, outcome TEXT NOT NULL, priority TEXT,
  reason TEXT, message_id TEXT, revisit_at REAL, created_at REAL NOT NULL, feedback TEXT,
  category TEXT, fp TEXT, fp_text TEXT);
-- 表情回应（B:react-core RC-DATA-1）：每方每条消息最多一个，新替旧；撤销把 emoji/emoji_key 置空（不删行），noted_key/noted_emoji 是上次告诉模型的值
CREATE TABLE IF NOT EXISTS message_reactions (
  message_id TEXT NOT NULL, by TEXT NOT NULL, emoji TEXT, emoji_key TEXT, noted_key TEXT, noted_emoji TEXT,
  session_id TEXT NOT NULL, updated_at REAL NOT NULL, PRIMARY KEY(message_id, by));
CREATE INDEX IF NOT EXISTS ix_reactions_session ON message_reactions(session_id);
-- 网关（proto/CONTRACT.md）：设备节点登记、登录令牌（只存 sha256）
CREATE TABLE IF NOT EXISTS nodes (
  node_id TEXT PRIMARY KEY, display_name TEXT, platform TEXT, commands TEXT NOT NULL DEFAULT '{}',
  registered_at REAL NOT NULL, last_seen_at REAL, permissions TEXT);
CREATE TABLE IF NOT EXISTS uploads (
  file_id TEXT PRIMARY KEY, session_id TEXT, name TEXT NOT NULL, mime TEXT NOT NULL, size INTEGER NOT NULL,
  path TEXT NOT NULL, created_at REAL NOT NULL, scope TEXT);
-- 设备页（A4:settings-devices §8.1）：每台登录过的手机 / 电脑一行；custom_name 是用户改的名字，重连不覆盖；removed_at 非空 = 已移除
CREATE TABLE IF NOT EXISTS devices (
  node_id TEXT PRIMARY KEY, platform TEXT, device_family TEXT, display_name TEXT, custom_name TEXT,
  last_seen_at REAL, removed_at REAL, created_at REAL NOT NULL,
  build TEXT, route TEXT, seen_route TEXT, connected_at REAL, approved_by TEXT, approved_at REAL, approved_route TEXT);
CREATE TABLE IF NOT EXISTS auth_tokens (
  token_hash TEXT PRIMARY KEY, kind TEXT NOT NULL, node_id TEXT, platform TEXT, display_name TEXT,
  expires_at REAL NOT NULL, revoked INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL,
  internal INTEGER NOT NULL DEFAULT 0);
-- 登录事件（auth_security.py）：谁（设备名 / 平台）、怎么进来的（method）、走哪条路（route：只有类别，不存 IP）、何时。新表不升库版本（旧 Core 照常能开、忽略它）
CREATE TABLE IF NOT EXISTS login_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, kind TEXT NOT NULL, node_id TEXT, name TEXT, platform TEXT,
  method TEXT, route TEXT, by_node_id TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS ix_login_events_at ON login_events(at);
-- 口令限速计数落盘（auth_security.Throttle）：按来源（加盐哈希，不存 IP）、全局、改口令各一行；Core 重启不清零
CREATE TABLE IF NOT EXISTS auth_throttle (
  scope TEXT PRIMARY KEY, data TEXT NOT NULL, updated_at REAL NOT NULL);
-- 应用内搜索（A1:app-search C02）：外部内容 FTS5(trigram) + 触发器同步；首次建表后 search.Search 用 kv search_index_v1 回填一次
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(content, content='messages', content_rowid='rowid', tokenize='trigram');
CREATE TRIGGER IF NOT EXISTS messages_fts_ai AFTER INSERT ON messages BEGIN
  INSERT INTO messages_fts(rowid, content) VALUES (new.rowid, new.content); END;
CREATE TRIGGER IF NOT EXISTS messages_fts_ad AFTER DELETE ON messages BEGIN
  INSERT INTO messages_fts(messages_fts, rowid, content) VALUES ('delete', old.rowid, old.content); END;
CREATE TRIGGER IF NOT EXISTS messages_fts_au AFTER UPDATE OF content ON messages BEGIN
  INSERT INTO messages_fts(messages_fts, rowid, content) VALUES ('delete', old.rowid, old.content);
  INSERT INTO messages_fts(rowid, content) VALUES (new.rowid, new.content); END;
CREATE VIRTUAL TABLE IF NOT EXISTS units_fts USING fts5(title, body_md, content='units', content_rowid='rowid', tokenize='trigram');
CREATE TRIGGER IF NOT EXISTS units_fts_ai AFTER INSERT ON units BEGIN
  INSERT INTO units_fts(rowid, title, body_md) VALUES (new.rowid, new.title, new.body_md); END;
CREATE TRIGGER IF NOT EXISTS units_fts_ad AFTER DELETE ON units BEGIN
  INSERT INTO units_fts(units_fts, rowid, title, body_md) VALUES ('delete', old.rowid, old.title, old.body_md); END;
CREATE TRIGGER IF NOT EXISTS units_fts_au AFTER UPDATE OF title, body_md ON units BEGIN
  INSERT INTO units_fts(units_fts, rowid, title, body_md) VALUES ('delete', old.rowid, old.title, old.body_md);
  INSERT INTO units_fts(rowid, title, body_md) VALUES (new.rowid, new.title, new.body_md); END;
CREATE VIRTUAL TABLE IF NOT EXISTS ideas_fts USING fts5(title, summary, rationale, content='ideas', content_rowid='rowid', tokenize='trigram');
CREATE TRIGGER IF NOT EXISTS ideas_fts_ai AFTER INSERT ON ideas BEGIN
  INSERT INTO ideas_fts(rowid, title, summary, rationale) VALUES (new.rowid, new.title, new.summary, new.rationale); END;
CREATE TRIGGER IF NOT EXISTS ideas_fts_ad AFTER DELETE ON ideas BEGIN
  INSERT INTO ideas_fts(ideas_fts, rowid, title, summary, rationale) VALUES ('delete', old.rowid, old.title, old.summary, old.rationale); END;
CREATE TRIGGER IF NOT EXISTS ideas_fts_au AFTER UPDATE OF title, summary, rationale ON ideas BEGIN
  INSERT INTO ideas_fts(ideas_fts, rowid, title, summary, rationale) VALUES ('delete', old.rowid, old.title, old.summary, old.rationale);
  INSERT INTO ideas_fts(rowid, title, summary, rationale) VALUES (new.rowid, new.title, new.summary, new.rationale); END;
CREATE VIRTUAL TABLE IF NOT EXISTS goals_fts USING fts5(title, summary, description, content='goals', content_rowid='rowid', tokenize='trigram');
CREATE TRIGGER IF NOT EXISTS goals_fts_ai AFTER INSERT ON goals BEGIN
  INSERT INTO goals_fts(rowid, title, summary, description) VALUES (new.rowid, new.title, new.summary, new.description); END;
CREATE TRIGGER IF NOT EXISTS goals_fts_ad AFTER DELETE ON goals BEGIN
  INSERT INTO goals_fts(goals_fts, rowid, title, summary, description) VALUES ('delete', old.rowid, old.title, old.summary, old.description); END;
CREATE TRIGGER IF NOT EXISTS goals_fts_au AFTER UPDATE OF title, summary, description ON goals BEGIN
  INSERT INTO goals_fts(goals_fts, rowid, title, summary, description) VALUES ('delete', old.rowid, old.title, old.summary, old.description);
  INSERT INTO goals_fts(rowid, title, summary, description) VALUES (new.rowid, new.title, new.summary, new.description); END;
-- 跨会话通信 session_comm（collab.md §2.4）：一次投递一行；client_msg_id 去重；排队的消息正文和 meta 暂存在 text / meta，开轮时写进接收方 messages
CREATE TABLE IF NOT EXISTS comm_deliveries (
  delivery_id TEXT PRIMARY KEY, from_session TEXT NOT NULL, to_session TEXT NOT NULL, message_id TEXT,
  client_msg_id TEXT UNIQUE, hop INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL, created_at REAL NOT NULL,
  delivered_at REAL, error TEXT, text TEXT, meta TEXT, origin TEXT NOT NULL DEFAULT 'comm');
CREATE INDEX IF NOT EXISTS ix_comm_to ON comm_deliveries(to_session, status, created_at);
CREATE INDEX IF NOT EXISTS ix_comm_pair ON comm_deliveries(from_session, to_session, created_at);
-- 空闲通知订阅（§2.4-7）：watcher 订阅 target 下次空闲，一次性（fired_at 非空即用过）
CREATE TABLE IF NOT EXISTS comm_idle_subs (
  sub_id TEXT PRIMARY KEY, watcher TEXT NOT NULL, target TEXT NOT NULL, delivery_id TEXT, hop INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL, fired_at REAL);
-- 工作流模块（docs/design/collab.md §4.3）：脚本编排的一次运行与其中每个 agent() 步骤。workflow_runs / workflow_steps 是后台管线的，不混用
CREATE TABLE IF NOT EXISTS wf_runs (
  run_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, name TEXT NOT NULL, script_sha TEXT NOT NULL, script_path TEXT NOT NULL,
  args TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL DEFAULT 'queued', result TEXT, error TEXT, resumed_from TEXT,
  created_at REAL NOT NULL, started_at REAL, ended_at REAL, agents_total INTEGER NOT NULL DEFAULT 0, agents_done INTEGER NOT NULL DEFAULT 0,
  saved INTEGER NOT NULL DEFAULT 0, phase TEXT, meta TEXT NOT NULL DEFAULT '{}', agents_estimate INTEGER, approval_id TEXT, presentation_id TEXT, reason_code TEXT);
CREATE INDEX IF NOT EXISTS ix_wf_runs_created ON wf_runs(created_at);
CREATE TABLE IF NOT EXISTS wf_steps (
  step_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, seq INTEGER NOT NULL, phase TEXT, label TEXT, cache_key TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'queued', subagent_id TEXT, session_id TEXT, output TEXT, error TEXT, started_at REAL, ended_at REAL,
  cached INTEGER NOT NULL DEFAULT 0, reason_code TEXT);
CREATE INDEX IF NOT EXISTS ix_wf_steps_run ON wf_steps(run_id, seq);
-- 多 Bot（可选模块 bots，docs/design/collab.md §3.2）：主 Bot 一行 bot_main；人设文件在工作区 bots/<bot_id>/
CREATE TABLE IF NOT EXISTS bots (
  bot_id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, avatar TEXT NOT NULL DEFAULT '', label TEXT NOT NULL DEFAULT '', model TEXT,
  tools TEXT NOT NULL DEFAULT '[]', is_main INTEGER NOT NULL DEFAULT 0, session_id TEXT, created_at REAL NOT NULL, archived INTEGER NOT NULL DEFAULT 0);
-- 群聊（可选模块 groups，collab.md §3.3）：群就是一个 kind=group 的会话；用户自己总在群里，不入表
CREATE TABLE IF NOT EXISTS groups (
  group_id TEXT PRIMARY KEY, session_id TEXT NOT NULL UNIQUE, name TEXT NOT NULL DEFAULT '', avatar TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL, archived INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS group_members (
  group_id TEXT NOT NULL, bot_id TEXT NOT NULL, joined_at REAL NOT NULL, PRIMARY KEY(group_id, bot_id));
-- 群里的每次投递（comm.deliver 的 delivery_id → 这条属于哪条用户消息、哪个 Bot）：post 上限按 root 算；停止后还没开轮的标 dropped，开轮时取消
CREATE TABLE IF NOT EXISTS group_deliveries (
  delivery_id TEXT PRIMARY KEY, group_id TEXT NOT NULL, bot_id TEXT NOT NULL, root_message_id TEXT NOT NULL, trigger_message_id TEXT NOT NULL,
  hop INTEGER NOT NULL, created_at REAL NOT NULL, started_at REAL, dropped INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_group_deliveries_group ON group_deliveries(group_id, started_at);
-- C1' 主动产出（proactive_triggers.py，status/mvp/contracts/proactive-work.md）：确定性触发（key 唯一 = 幂等）→ worth_it → 工作单交后台执行
CREATE TABLE IF NOT EXISTS proactive_triggers (
  trigger_id TEXT PRIMARY KEY, kind TEXT NOT NULL, key TEXT NOT NULL UNIQUE, origin TEXT NOT NULL DEFAULT '', subtype TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '', detail TEXT NOT NULL DEFAULT '', refs TEXT NOT NULL DEFAULT '[]', claim_hints TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'queued', reason TEXT, work_id TEXT, attempts INTEGER NOT NULL DEFAULT 0, payload TEXT NOT NULL DEFAULT '{}',
  created_at REAL NOT NULL, handled_at REAL, reason_code TEXT);
CREATE INDEX IF NOT EXISTS ix_proactive_triggers_status ON proactive_triggers(status, created_at);
CREATE TABLE IF NOT EXISTS proactive_work (
  work_id TEXT PRIMARY KEY, trigger_id TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, origin TEXT NOT NULL DEFAULT '', topic TEXT NOT NULL DEFAULT '',
  fp TEXT, claim_ids TEXT NOT NULL DEFAULT '[]', brief TEXT NOT NULL DEFAULT '{}', commitment TEXT NOT NULL DEFAULT 'normal',
  status TEXT NOT NULL DEFAULT 'queued', artifact_ids TEXT NOT NULL DEFAULT '[]', goal_id TEXT, message_id TEXT,
  summary TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0, feedback TEXT,
  created_at REAL NOT NULL, updated_at REAL NOT NULL,
  -- 执行器直接读写这一张表（M31）：status 取 queued / running / succeeded / failed / cancelled（词表见 proactive_work.py），failed / cancelled 带 reason_code；
  -- trigger = 开工时规整过的触发快照、claims = 引用的背景快照（NULL = 还没开过工）；attempts = 开工次数；artifact_ids 里第一个是这张单做出来的那份
  trigger TEXT, claims TEXT, run_id TEXT, started_at REAL, finished_at REAL, reason_code TEXT);
CREATE INDEX IF NOT EXISTS ix_proactive_work_status ON proactive_work(status, created_at);
-- 数据摄取（ingest 模块，C0 设计 §3、status/mvp/contracts/ingest-schema.md）：解析后的观察记录，content_hash 去重，ttl_until 到期删；summarized_at 为空 = 待摘要
-- 热表只放列表 / 计数 / 分组 / 扫描要的列；正文在冷表 observation_bodies（同库、同事务改，docs/design/observation-cold-storage.md）
CREATE TABLE IF NOT EXISTS observations (
  id TEXT PRIMARY KEY, source TEXT NOT NULL, kind TEXT NOT NULL, observed_at REAL NOT NULL,
  entities TEXT NOT NULL DEFAULT '[]', raw_ref TEXT, device_id TEXT, content_hash TEXT NOT NULL UNIQUE,
  created_at REAL NOT NULL, ttl_until REAL, summarized_at REAL,
  event_class TEXT, event TEXT);
CREATE TABLE IF NOT EXISTS observation_bodies (obs_id TEXT PRIMARY KEY, text TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_observations_source ON observations(source, observed_at);
CREATE INDEX IF NOT EXISTS ix_observations_tally ON observations(source, device_id, summarized_at, observed_at);
CREATE INDEX IF NOT EXISTS ix_observations_session_ref ON observations(source, raw_ref COLLATE NOCASE) WHERE raw_ref IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_observations_pending ON observations(summarized_at);
CREATE INDEX IF NOT EXISTS ix_observations_ttl ON observations(ttl_until);
CREATE INDEX IF NOT EXISTS ix_observations_created ON observations(created_at);
CREATE INDEX IF NOT EXISTS ix_observations_visit_ref ON observations(source, raw_ref) WHERE kind='browser.visit';
-- 图片观察按 raw_ref 查（ingest/images.py by_content：重复上传的图，删之前问一句还有没有观察引用它）：没有它就是整表扫 observations（线上 2 GB+）；
-- 只索引图片行（几十万行里的一部分），建索引是一次性的，在打开库时做（此时还没有写入方）
CREATE INDEX IF NOT EXISTS ix_observations_image_ref ON observations(raw_ref) WHERE kind='image';
-- 每个数据源一行：origin = <origin_kind>:<source>（整源删除按它找 claim / item）、开关、权限、水位（cursor JSON，只在写入成功后推进）
CREATE TABLE IF NOT EXISTS ingest_sources (
  source TEXT PRIMARY KEY, platform TEXT NOT NULL, origin TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'idle',
  permission TEXT NOT NULL DEFAULT 'not_required', read_enabled INTEGER NOT NULL DEFAULT 1, sync_enabled INTEGER NOT NULL DEFAULT 1,
  cursor TEXT, last_synced_at REAL, items_count INTEGER NOT NULL DEFAULT 0, error TEXT,
  created_at REAL NOT NULL, updated_at REAL NOT NULL, deleted_at REAL);
-- 手机任务账（phone_tasks.py）：谁发起的、在哪台手机、做到第几步；Core 重启后凭它认出上次没做完的任务（status=interrupted）
CREATE TABLE IF NOT EXISTS phone_runs (
  run_id TEXT PRIMARY KEY, node_id TEXT NOT NULL, session_id TEXT NOT NULL, origin TEXT NOT NULL DEFAULT 'chat',
  goal TEXT NOT NULL, app TEXT, status TEXT NOT NULL DEFAULT 'running', outcome TEXT,
  step INTEGER NOT NULL DEFAULT 0, last TEXT, message TEXT,
  started_at REAL NOT NULL, updated_at REAL NOT NULL, ended_at REAL,
  token TEXT, params TEXT, told INTEGER NOT NULL DEFAULT 1, reason_code TEXT);
CREATE INDEX IF NOT EXISTS ix_phone_runs_status ON phone_runs(status);
-- 转到后台的 exec 命令（procs.py）：谁发起的、跑的什么、进程号、做完没交回没有；关停时进程收掉记 interrupted，下次启动交回发起的对话
CREATE TABLE IF NOT EXISTS bg_procs (
  proc_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, command TEXT NOT NULL, cwd TEXT, pid INTEGER,
  status TEXT NOT NULL DEFAULT 'running', exit_code INTEGER, result TEXT, delivered INTEGER NOT NULL DEFAULT 0,
  started_at REAL NOT NULL, finished_at REAL, reason_code TEXT);
CREATE INDEX IF NOT EXISTS ix_bg_procs_status ON bg_procs(status);
CREATE INDEX IF NOT EXISTS ix_events_session ON events(session_id) WHERE session_id IS NOT NULL;
"""

# 块 3b：memory_items.consolidation_state 补列用的声明（老库 _migrate 走它；枚举同上面建表语句里的 CHECK，属主是 mem/memory.py 的 ITEM_STATES）。
_ITEM_STATE_DECL = ("TEXT NOT NULL DEFAULT 'pending' CONSTRAINT ck_memory_items_state "
                    "CHECK (consolidation_state IN ('pending', 'extracted', 'dropped_judge', 'blocked_secret', 'skipped_no_quote'))")
# memory_source.ACTIVE_STATUSES 的字面量（老库的触发器用它判「回到活跃态」）：pending / accepted / queued / retry / stuck / kept / demoted
_ACTIVE_STATUSES_SQL = "'pending','accepted','queued','retry','stuck','kept','demoted'"


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def esc_like(t: str) -> str:
    """LIKE 模式里转义 \\、%、_（配 `ESCAPE '\\'` 用），免得用户输入的 % _ 被当通配符。"""
    return t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def now() -> float:
    return time.time()


def dumps(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False)


def journal_size_limit() -> int:
    """WAL 文件上限（字节，policies/retention.toml sqlite.journal_size_limit_mb）：checkpoint 之后 WAL 截回这么大，一次大事务以后不一直占着。"""
    from ..base import design

    return int(design.policy("retention").get("sqlite.journal_size_limit_mb", 64)) << 20


class FtsSegmentFull(sqlite3.OperationalError):
    """全文索引的段数顶到 FTS5 硬上限（2000），写聊天会返回和「磁盘满」同一个 SQLITE_FULL。继承 OperationalError：原有 except 照常接住；
    storage_failure 单独认它（index_full），给用户 / 日志说准原因，别把排查带去查磁盘。"""


def storage_failure(e: BaseException | None) -> str | None:
    """写库 / 写文件失败是不是存储本身的问题（磁盘满、只读、写不进去）：返回 full / index_full / readonly / failed，代码错误返回 None。"""
    if isinstance(e, FtsSegmentFull):
        return "index_full"
    if isinstance(e, OSError) and not isinstance(e, sqlite3.Error):
        return {errno.ENOSPC: "full", errno.EDQUOT: "full", errno.EROFS: "readonly"}.get(e.errno or 0)
    if not isinstance(e, sqlite3.OperationalError):
        return None
    msg = str(e).lower()
    if "full" in msg:
        return "full"
    if "readonly" in msg or "read-only" in msg:
        return "readonly"
    if any(k in msg for k in ("disk i/o", "unable to open", "locked")):
        return "failed"
    return None


def missing_table(e: BaseException | None) -> bool:
    """「表还没建」（模块没装、只用部分模块的测试）：只有这种可以当作「没有要做的事」，写失败不行（docs/design/errors.md）。"""
    return isinstance(e, sqlite3.OperationalError) and "no such table" in str(e).lower()


LOCK_WAIT_COUNT_MS = 50.0  # 等锁超过这么久才计一次
LOCK_WAIT_MIN_S = 0.001  # 等待不到 1 ms 的不记（不给每次读写加可感知的开销）
LOOP_READ_WARN_MS = 50.0  # one() / all() 在事件循环线程里跑超过这么久就报警（见 DB._note_loop_read）：几毫秒的点查不吵，整表扫 / 聚合才报
LOOP_READ_WARN_EVERY_S = 60.0  # 同一个调用点两次报警至少隔这么久
LOOP_READ_WARN_MAX_PER_HOUR = 30  # 全库每小时最多报几次
LOOP_READ_SITES_MAX = 256  # 记着多少个调用点的上次报警时间（防无界增长）
LOOP_READ_STACK = 6  # 报警里带调用方最内层几帧（只记文件:行 函数，不记 SQL 参数和数据）
SLOW_TX_MS = 200.0  # 最外层写事务（从要锁到提交完）超过这么久算慢事务：按类别计数，释放库锁后记一行分段日志
TX_SITES_MAX = 32  # 写事务按类别（发起模块）统计最多记这么多类，之后新出现的类别都并进 other
TX_SEGMENTS = ("lock", "fts", "begin", "body", "commit")  # 库锁等待、写前全文索引检查、BEGIN IMMEDIATE、业务体、COMMIT（出错时是 ROLLBACK）
_TX_SKIP_FILES = ("pam/store/db.py", "/contextlib.py")


def _tx_category() -> str:
    """发起写事务的模块名（去掉 pam. 前缀）：栈上第一帧不在 store/db.py / contextlib 里的那一帧。"""
    frame = sys._getframe(1)
    while frame is not None and frame.f_code.co_filename.replace("\\", "/").endswith(_TX_SKIP_FILES):
        frame = frame.f_back
    if frame is None:
        return "other"
    module_name = frame.f_globals.get("__name__", "other")
    return module_name.removeprefix("pam.")


def _loop_read_callers(frame) -> Iterator[tuple[str, int, str]]:
    """从内向外只取帧元数据，避免在事件循环里检查或读取源码文件。"""
    for _ in range(LOOP_READ_STACK + 7):  # 从 _note_loop_read 的上一帧开始
        if frame is None:
            return
        code = frame.f_code
        filename = code.co_filename.replace("\\", "/")
        if not filename.endswith("pam/store/db.py") and "/asyncio/" not in filename:
            yield filename, frame.f_lineno, code.co_name
        frame = frame.f_back


class _LockStats:
    """等库锁与写事务持锁的度量（只加计数，不改行为）；都在持着库锁时更新，读的人拿到的是拷贝。"""

    def __init__(self) -> None:
        self.wait_loop = 0  # 等锁超过 50 ms 的次数：事件循环线程
        self.wait_other = 0  # 其它线程
        self.wait_max_ms = 0.0
        self.hold_max_ms = 0.0
        self.tx_count = 0
        self.tx_slow_count = 0
        self.tx_sites: dict[str, dict] = {}  # 类别 -> {count, slow, max_<段>_ms…, max_total_ms}
        self.reader_wait_count = 0  # 借读连接等了超过 50 ms 的次数
        self.reader_wait_max_ms = 0.0
        self._reader_guard = threading.Lock()  # 读线程不持库锁：只在真等过（>= 1 ms）时拿它更新上面两个字段

    def tx_done(self, category: str, segment_ms: dict[str, float], slow_ms: float) -> bool:
        """记一次最外层写事务的分段耗时（持库锁时调）；返回是不是慢事务。"""
        total_ms = sum(segment_ms.values())
        is_slow = total_ms >= slow_ms
        self.tx_count += 1
        if category not in self.tx_sites and len(self.tx_sites) >= TX_SITES_MAX:
            category = "other"
        site = self.tx_sites.get(category)
        if site is None:
            site = {"count": 0, "slow": 0, **{f"max_{name}_ms": 0.0 for name in TX_SEGMENTS}, "max_total_ms": 0.0}
            self.tx_sites[category] = site
        site["count"] += 1
        if is_slow:
            site["slow"] += 1
            self.tx_slow_count += 1
        for name, ms in (*segment_ms.items(), ("total", total_ms)):
            if ms > site[f"max_{name}_ms"]:
                site[f"max_{name}_ms"] = ms
        return is_slow

    def reader_waited(self, secs: float) -> None:
        if secs < LOCK_WAIT_MIN_S:
            return
        ms = secs * 1000
        with self._reader_guard:
            if ms > self.reader_wait_max_ms:
                self.reader_wait_max_ms = ms
            if ms >= LOCK_WAIT_COUNT_MS:
                self.reader_wait_count += 1

    def waited(self, secs: float) -> None:
        if secs < LOCK_WAIT_MIN_S:
            return
        ms = secs * 1000
        if ms > self.wait_max_ms:
            self.wait_max_ms = ms
        if ms >= LOCK_WAIT_COUNT_MS:
            if asyncio._get_running_loop() is not None:  # 当前线程在跑事件循环
                self.wait_loop += 1
            else:
                self.wait_other += 1

    def held(self, secs: float) -> None:
        if secs < LOCK_WAIT_MIN_S:
            return
        ms = secs * 1000
        if ms > self.hold_max_ms:
            self.hold_max_ms = ms

    def as_dict(self) -> dict:
        return {"db_lock_wait_count": self.wait_loop + self.wait_other, "db_lock_wait_count_loop": self.wait_loop,
                "db_lock_wait_count_other": self.wait_other, "db_lock_wait_max_ms": round(self.wait_max_ms, 1),
                "db_write_hold_max_ms": round(self.hold_max_ms, 1),
                "db_tx_count": self.tx_count, "db_tx_slow_count": self.tx_slow_count,
                "db_tx_by_site": {category: {key: round(value, 1) if isinstance(value, float) else value for key, value in site.items()}
                                  for category, site in self.tx_sites.items()},
                "db_reader_wait_count": self.reader_wait_count, "db_reader_wait_max_ms": round(self.reader_wait_max_ms, 1)}


class _TimedLock:
    """库锁（RLock）：拿锁统一从这里过；拿得到就直接走，要等才计时，等够 1 ms 记进 _LockStats。
    同时登记线程本地双库锁层级（rank 1）：持有 agent_sessions.db 锁时再来拿 pam.db 锁，在等待之前立刻报错。"""

    __slots__ = ("_l", "_stats")

    def __init__(self, stats: _LockStats) -> None:
        self._l = threading.RLock()
        self._stats = stats

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        _dual_db_check_acquire(_DB_LOCK_RANK_PAM)
        lock = self._l
        if lock.acquire(False):
            _dual_db_mark_acquired(_DB_LOCK_RANK_PAM)
            return True
        if not blocking:
            return False
        t0 = time.perf_counter()
        got = lock.acquire(True, timeout)
        if got:
            _dual_db_mark_acquired(_DB_LOCK_RANK_PAM)
            self._stats.waited(time.perf_counter() - t0)
        return got

    def release(self) -> None:
        self._l.release()
        _dual_db_mark_released(_DB_LOCK_RANK_PAM)

    def __enter__(self) -> "_TimedLock":
        self.acquire()
        return self

    def __exit__(self, *exc) -> None:
        self.release()



# 已经没有读写方的旧键值（X18）：usage.sources:<日期>（旧的按来源累计）、主动「不要做的事」分开存的几处（现在都在 proactive.dont 一个键里）
# first_screen.*：首屏旧路（按已读数据拼示例、模型补写）删掉以后没有任何读写，线上库里还留着 issued（示例原文）/ refined（模型补写的示例）
DEAD_KV_PREFIXES = ("usage.sources:", "first_screen.")
FTS_PENDING_KV = "storage.fts_scrub_pending"  # 全文索引里被删行的词项还没清干净：值是「编号|表名,表名」（*=全部表；没有表名只有编号 = 全部表），清完才按原值条件清（见 DB.scrub / _fts_run）
FTS_CKPT_TRIES = 4  # 清盘后检查点被读连接占着时最多试几次（只重试检查点，不重做重建）
FTS_QUIET_S = 2.0  # 后台合并等遗忘安静下来这么久才开始（遗忘常连着跑一串：删一个目标会逐个删它的会话），免得和它抢库锁
# 全文索引段数护栏（见 DB._fts_need）。FTS5 的段有两个硬上限：一个索引最多 2000 个段、64 层。机理（本机与 daheng 副本复现，详见 plan/tasks/FTS段数根治.md、0.4.0.5-发版记录.md）：
# 把索引合成一个段（'merge' 负数步 / 'optimize'）时，成品落在「现有最高层 + 2」；而且只要合的时候还有新消息写进来，负数步合并永远「还有可合的」停不下来，几十秒内就把层数顶到第 64 层。
# 到顶以后新段再也合不进最高层，所有段停在第 63 层「合并中」状态，之后每写一条消息就多 2 个段，千条消息内撞 2000，所有写聊天的事务返回 SQLITE_FULL。
# 所以清盘（把已删行的词项赶出旧段）和段数异常的处理一律不再用合并，只用 rebuild（从正文表重建，层数回到 3 以内、已删行词项不留），且只处理有欠账的那张表；
# 后台线程每遍对每张表最多做一次，没有任何「合到完」的循环。
FTS_SEG_LIMIT = 2000  # FTS5_MAX_SEGMENT
FTS_SEG_OPTIMIZE = 300  # 正常使用段数在 30 以内；超过这个数就是异常，安静时刻重建
FTS_SEG_EMERGENCY = 1900  # 写之前发现这么多：立即唤起后台线程用独立连接 rebuild（前台不在持锁时重建）
FTS_LEVEL_HARD = 56  # 写之前看到层数到这里：同上，立即唤起后台重建
FTS_LEVEL_REBUILD = 40  # 最高有段的层数到这里就用 rebuild 代替下一次合并（rebuild 把层数重置到 3 以内），离 64 层上限留足余量
FTS_PRECHECK_S = 30.0  # 写之前的段数检查最多这么久做一次（读一行结构记录，很便宜）
# 有正文可重建的索引（外部内容的 messages_fts / units_fts / ideas_fts / goals_fts，以及自存正文的 memory_fts）开 FTS5 secure-delete：
# 删行当下就把词项从段里清掉，不用再记账、整表 rebuild（messages_fts 在 3.6GB 库上一次持写锁 17 s，事件循环上的写全卡住）。设置存在 <索引>_config 里，随库文件持久。
# 只对「开启之后」删的行有效，所以第一次开启时对已有数据的索引做一次性重建，清掉升级前已删行的残留。
FTS_SECURE_MIN_SQLITE = (3, 42, 0)
# 旧主动管线下线（M34）后没有任何读写的键：commitments 是旧管线从聊天里提炼的「答应过的事」台账（用户原文的派生物，线上库里有 25KB），其余是它的扫描 / 清扫时间戳
DEAD_KV_KEYS = ("proactive.event.declined", "proactive.work_cooldowns", "proactive.work_silence", "proactive.work_off", "proactive.cooldowns",
                "proactive.commitments", "proactive.commitment_scan_at", "proactive.sweep_at", "proactive.sweep_day",
                "proactive.work.suppress",  # 旧主动结果卡的「不相关 / 别再做这类」静默表（M61，随卡删除）
                "jobs.pools.report", "jobs.wait.report")  # M44：池影子 / 等待规则影子的报告（影子已删）


def _prefix_range(prefix: str) -> tuple[str, str]:
    """前缀对应的键区间 [lo, hi)：按字面比较，不用 LIKE（LIKE 里 % _ 是通配、ASCII 还不分大小写），主键索引也用得上。"""
    return prefix, prefix + "\U0010ffff"


_TRIGGER_TARGET_RE = re.compile(r"\b(?:FROM|INTO|UPDATE|JOIN)\s+(?:\"([^\"]+)\"|\[([^\]]+)\]|`([^`]+)`|([A-Za-z_][\w$]*))", re.I)
_TRIGGER_SQL_WORDS = frozenset({"on", "of", "set", "where", "when", "by", "values", "select", "new", "old", "excluded",
                                "into", "from", "join", "update", "insert", "delete", "table", "index", "trigger", "view"})


def _trigger_targets(sql: str | None) -> set[str]:
    """触发器正文里引用到的表名（FROM / INTO / UPDATE / JOIN 后面那个标识符，去掉引号）：用来判断触发器是不是引用了已删的表。
    关键字后面跟的是 SQL 自己的词（ON / OF / SET / WHERE …，例如头部 `AFTER UPDATE OF state ON presentations`）就不算表名，
    不然会把正常触发器当僵尸删掉；NEW./OLD. 这种列引用前面没有这几个关键字，不会命中。"""
    out: set[str] = set()
    for m in _TRIGGER_TARGET_RE.finditer(sql or ""):
        name = next((g for g in m.groups() if g), "")
        if name and name.lower() not in _TRIGGER_SQL_WORDS:
            out.add(name)
    return out


RESERVE_QUERY_SECONDS = 0.1
CONTROL_READ_SECONDS = 2.0
READ_POOL = 10  # 常规只读连接数，受控工作线程和事件循环各自的保留连接另计

WAL_AUTOCHECKPOINT_PAGES = 1000  # SQLite 默认的自动检查点阈值；冷初始化期间临时关掉（见 ColdInit），裸库用完恢复它


class _ReaderReserve(queue.Queue):
    """保留槽的查询预算随借出的槽走，换库清空 DB 上的引用后仍有效。"""

    def __init__(self, owner: str):
        super().__init__(maxsize=1)
        self.owner = owner


class _ColdAbort(BaseException):
    """ColdInit.abort() 用：把「回滚」这个动作交给 write() 的异常分支（不对外抛）。"""


class ColdInit:
    """冷初始化事务：把「建库 / 迁移 / 各子模块 ensure」整段合成一笔。

    为什么要它：SQLite 的 DDL 在 autocommit 下每条自己是一笔事务，冷启一次建几十张表 + 补列 + 建触发器 + 建索引
    = 80–100 次独立 COMMIT；Windows（NTFS + Defender 实时扫描）实测每笔 COMMIT 0.5–2.5 s，光 STEP:db-init 就 86 s。
    整段一笔之后只有一次 fsync。

    语义与 DB.write() 完全一致：整段成功才 COMMIT，异常整体 ROLLBACK（升级失败时调用方照旧换回 pre-upgrade 副本）；
    期间关掉 WAL 自动检查点，避免建表中途反复 checkpoint（进入 serving 后由检查点循环接管；裸库用完恢复默认）。
    可重入：同一线程里嵌套（App.__init__ 的装配里再套一层）并进同一笔，只最外层提交。
    只能走 DB.cold_init() 拿，别自己 new：开事务这件事必须和库锁、after_commit 派发绑在一起。"""

    def __init__(self, db: "DB") -> None:
        self._db = db
        self._cm = None
        self._rollback_only = False

    def begin(self) -> "ColdInit":
        db = self._db
        if db._cold_depth:
            db._cold_depth += 1
            return self
        cm = db.write()  # 拿库锁 + BEGIN IMMEDIATE + 登记 _tx_owner（别的线程的写等在这里，不会并进来）
        conn = cm.__enter__()
        conn.execute("PRAGMA wal_autocheckpoint=0")
        self._cm = cm
        self._rollback_only = False
        db._cold_depth = 1
        db._cold = self
        return self

    def done(self) -> None:
        db = self._db
        if not db._cold_depth:
            return
        db._cold_depth -= 1
        if db._cold_depth:
            return
        self._finish()

    def abort(self) -> None:
        db = self._db
        if not db._cold_depth:
            return
        db._cold._rollback_only = True
        if self is not db._cold:
            db._cold_depth -= 1
            return
        db._cold_depth = 0
        self._finish()

    def _finish(self) -> None:
        db = self._db
        cm, self._cm, db._cold = self._cm, None, None
        try:
            if self._rollback_only:
                cm.__exit__(_ColdAbort, _ColdAbort(), None)
            else:
                cm.__exit__(None, None, None)
        finally:
            if not db._checkpoint_delegated:
                with db._lock:
                    db.conn.execute(f"PRAGMA wal_autocheckpoint={WAL_AUTOCHECKPOINT_PAGES}")

    def __enter__(self) -> "ColdInit":
        return self.begin()

    def __exit__(self, exc_type, exc, tb) -> bool:
        if exc_type is None:
            self.done()
        else:
            self.abort()
        return False


class _DBShared:
    """DB 与 AgentSessionsDB 共用的轻量接口（提交后回调 / 独占区 / 表结构查看），避免两处各写一份同构实现。"""

    def after_commit(self, callback: Callable[[], None]) -> None:
        """在当前线程最外层写事务提交后执行；没有写事务时立即执行。"""
        if self.in_write():
            self._after_commit.append(callback)
        else:
            callback()

    @contextmanager
    def exclusive(self) -> Iterator[sqlite3.Connection]:
        """拿着库锁用写连接做整段操作（ATTACH 换库这类要独占写连接的）；别的线程的读不受影响。"""
        with self._lock:
            yield self.conn

    def table_defs(self) -> list[tuple[str, str]]:
        """[(表名, 建表语句)]，含虚表和内部表（修库用）。"""
        return [(r["name"], r["sql"]) for r in self.all("SELECT name, sql FROM sqlite_master WHERE type='table'")]

    def table_columns(self, table: str) -> list[str]:
        return [r["name"] for r in self.all(f'PRAGMA table_info("{table}")')]


class DB(_DBShared):
    """1 个写连接（线程锁）+ READ_POOL 个只读连接：写走 write()，读走 all() / one()，读不等写事务提交（WAL 快照读）。
    网关和调度器的控制读取经 control_read 在登记线程执行，排队与查询共用一个截止时间。"""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._stats = _LockStats()
        self._upgrade_skipped: list[str] = []  # 升级里被跳过的「可跳过」步骤（upgrade_skipped:<step>）：只记账，不回滚整轮升级（G-A5-3）
        self._fts_guard = threading.Lock()  # 只护下面几个字段；不在持有它时去拿库锁（库锁里可能调 _fts_debt）
        self._fts_thread: threading.Thread | None = None
        self._fts_starter: Callable[[Callable[[], None]], Any] | None = None  # 上层登记的起线程函数（set_thread_starter）
        self._fts_again = False
        self._fts_owed: set[str] | None = set()  # 内存里的欠账：哪些表（None = 全部）；持久标记是它的副本，进程退出后靠标记接着做
        self._fts_seq = 0
        self._fts_holds = 0
        self._fts_last = 0.0
        self._fts_stop = threading.Event()
        self._fts_check = False  # 要做一遍段数检查（开库 / 写前发现偏高 / 写失败）：后台线程见到就做
        self._fts_checked = 0.0
        self._closed = False
        self._close_done = False  # close() 幂等：lifecycle 的 db.close 跑过之后 App.close 再关一次直接返回
        self._lock = _TimedLock(self._stats)  # 写入口（write / exclusive / 事务里的读 / close）经它拿锁，等锁在这一处计时
        self._after_commit: list[Callable[[], None]] = []
        self._cold: ColdInit | None = None  # 正在进行的冷初始化事务（没有就是 None）
        self._cold_depth = 0  # 冷初始化事务嵌套层数（0 = 没在进行）
        self._checkpoint_delegated = False  # 服务启动检查点循环之后由它接管 WAL 检查点（delegate_checkpoints）
        self._tx_owner: int | None = None  # 正在最外层写事务里的线程；它自己的读要走写连接才读得到没提交的写
        self._readers: queue.Queue | None = None
        self._loop_reader: _ReaderReserve | None = None  # control_read / write_off_loop 可限时等待
        self._sync_loop_reader: _ReaderReserve | None = None  # 循环线程的同步读不能等工作线程归还快照
        self.loop_reader_fallbacks = 0
        self._readers_n = 0
        self._tl = threading.local()  # snapshot() 里借走的读连接
        self.loop_warn_ms = LOOP_READ_WARN_MS  # 在事件循环线程里查库超过这么久报警（测试里可改）
        self.slow_tx_ms = SLOW_TX_MS  # 慢写事务阈值（测试里可改）
        self.loop_reads = 0  # 在事件循环线程里跑的 one() / all() 次数（进程内累计，不加锁，只作量级参考）
        self.loop_slow_reads = 0  # 其中超过 loop_warn_ms 的
        self._loop_sites: dict[str, float] = {}
        self._loop_warned_at: list[float] = []
        from . import agent_sessions
        with agent_sessions._opening_db(self):
            self.conn = self._open_write_conn()
            found = self.conn.execute("PRAGMA user_version").fetchone()[0]
            if found > SCHEMA_VERSION:
                self.conn.close()
                raise SchemaTooNew(self.path, found)
            pre = None
            migration = None
            has_sessions = bool(self.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'").fetchone())
            has_tables = bool(self.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' LIMIT 1").fetchone())
            fresh = found == 0 and not has_tables
            upgrading = found < SCHEMA_VERSION and has_sessions
            # W3-T1：既有 pam.db 每次重开（包括已是 v3 的重开）都要过 agent_sessions.migrate——收尾残留 journal、
            # 复核外库还在且匹配，已结束迁移的主库不能因外库异常退回迁移前。
            if not fresh and self.path.name == "pam.db":
                try:
                    if upgrading and found < 2:  # v0/v1 沿用旧 pre-upgrade-v*.db（既有测试与旧流程），成对副本由 migrate 另外建立
                        pre = self._pre_upgrade_backup(found)
                    # 迁移 / 回滚可能直接换库文件：先关写连接，避免在打开的连接上替换主库 / WAL
                    self.conn.close()
                    self.conn = None
                    migration = agent_sessions.migrate(self.path.parent, pre_upgrade=pre)
                    self.conn = self._open_write_conn()
                    if found < SCHEMA_VERSION:
                        found = int(self.conn.execute("PRAGMA user_version").fetchone()[0])
                except BaseException:
                    if self.conn is not None:
                        try:
                            self.conn.close()
                        except (sqlite3.DatabaseError, OSError, AttributeError):
                            pass
                        self.conn = None
                    raise
            history: list[str] = []
            try:
                history = self._create_schema(found, upgrading)
            except BaseException as exc:
                if upgrading:
                    log.exception("库从版本 %s 升到 %s 失败，换回升级前副本", found, SCHEMA_VERSION)
                    if self.conn is not None:
                        self.conn.close()
                        self.conn = None
                    if migration and migration.get("pair"):
                        try:
                            agent_sessions._restore_pair_to_dir(Path(migration["pair"]), self.path.parent)
                        except (OSError, sqlite3.DatabaseError, RuntimeError, ValueError) as restore_error:
                            exc.add_note(f"未能恢复本次升级的成对快照：{restore_error}")
                elif fresh and str(self.path) != ":memory:":
                    # 第一步的新库没建成：删掉这次刚建出来的空壳（含旁路文件），下次打开仍按全新库重试。
                    if self.conn is not None:
                        try:
                            self.conn.close()
                        except (sqlite3.DatabaseError, OSError, AttributeError):
                            pass
                        self.conn = None
                    for suf in ("", "-wal", "-shm", "-journal"):
                        Path(str(self.path) + suf).unlink(missing_ok=True)
                raise
            if fresh and self.path.name == "pam.db":  # 真正新建的 pam.db 才配建空外库；既有 v3 缺外库由 migrate fail closed
                agent_path = self.path.parent / "agent_sessions.db"
                try:
                    if agent_sessions._regular_size(agent_path) is None:
                        agent_sessions.AgentSessionsDB(agent_path).close()
                except BaseException:
                    # 只撤掉本次新建的主库，不能误删先前留在外库路径的旁路文件。
                    if self.conn is not None:
                        try:
                            self.conn.close()
                        except (sqlite3.DatabaseError, OSError, AttributeError):
                            pass
                        self.conn = None
                    for suf in ("", "-wal", "-shm", "-journal"):
                        Path(str(self.path) + suf).unlink(missing_ok=True)
                    raise
        self._open_readers()
        if history:  # 这次才开 secure-delete 且索引里已有数据：记欠账、交后台重建（不在上面那笔事务里做，别拖长建库）
            self.fts_owe(history)
        self._fts_check = True  # 开库检查一遍段数（欠账标记之外的另一条路：段数异常不一定有标记）
        self._fts_start()  # 上次遗忘后的索引合并没做完（有标记）也在这里接着做（合并进度记在索引里，不用从头来）

    def _open_write_conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(str(self.path), isolation_level=None, check_same_thread=False, timeout=30)
        try:
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute(f"PRAGMA journal_size_limit={journal_size_limit()}")
            c.execute("PRAGMA busy_timeout=30000")
            c.execute("PRAGMA synchronous=NORMAL")
            c.execute("PRAGMA secure_delete=ON")
            return c
        except BaseException:
            c.close()
            raise

    def _create_schema(self, found: int, upgrading: bool) -> list[str]:
        """建表 + 迁移合成一笔：BEGIN IMMEDIATE → 逐条 SCHEMA → 迁移 → 写 user_version → 单次 COMMIT，异常整体 ROLLBACK。

        原来这里是 `self.conn.executescript(SCHEMA)`：sqlite3 的 executescript 在 autocommit 下让脚本里每条
        CREATE TABLE / CREATE INDEX 各成一笔事务（几十次 COMMIT），迁移里那几十条补列 / 建触发器 / 建索引同样每条一 submit，
        冷启光建库就 80–100 次 COMMIT（Windows + Defender 下 86 s）。改成显式单事务后整段只有一次 fsync，
        失败时的语义不变：调用方仍然换回升级前副本（_pre_upgrade_backup 的 pre-upgrade-v*.db）。
        返回「这次才开 secure-delete、且索引里已有数据」的 FTS 表名（提交后再记欠账）。"""
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            if upgrading:
                # 旧库残留的僵尸触发器会在任何 DML 准备阶段报 no such table；先按既有口径摘掉再迁 v3。
                self._drop_stale_triggers()
                self._migrate_observations_to_cold()
                # v3 的列 / memory_fts 五列 / 索引对非 pam.db 的旧库（测试夹具、单库升级路径）同样要补；
                # pam.db 已经由 agent_sessions.migrate 升到 v3 时（found==3）不再重复回填。
                if found < SCHEMA_VERSION:
                    from . import agent_sessions
                    agent_sessions._apply_v3_schema(self.conn)
            for stmt in self._statements(SCHEMA):
                self.conn.execute(stmt)
            self._migrate()
            history = self._fts_secure_delete_marks()
            if found != SCHEMA_VERSION:
                self.conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            self.conn.execute("COMMIT")
        except BaseException:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        return history

    def _open_readers(self) -> None:
        """WAL 初始化、建表迁移之后开只读连接。:memory: 库（每个连接各是一份库）和没有文件的路径不开，读写仍是同一个连接。"""
        if str(self.path) == ":memory:" or not self.path.exists():
            return
        pool: queue.Queue = queue.LifoQueue()
        reserve = _ReaderReserve("工作线程")
        sync_reserve = _ReaderReserve("事件循环")
        for target in [pool] * READ_POOL + [reserve, sync_reserve]:
            c = sqlite3.connect(str(self.path), isolation_level=None, check_same_thread=False, timeout=30 if target is pool else 0)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA query_only=1")
            c.execute("PRAGMA cache_size=-8000")
            c.execute("PRAGMA temp_store=MEMORY")
            target.put(c)
        self._loop_reader = reserve
        self._sync_loop_reader = sync_reserve
        self._readers_n = READ_POOL
        self._readers = pool

    _reader_wait_s = 30.0  # 换库 / 维护时收回读连接最多等多久；关停改成 3 s

    def _close_readers(self) -> None:
        pool, self._readers = self._readers, None  # 新来的读先走写连接
        reserve, self._loop_reader = self._loop_reader, None
        sync_reserve, self._sync_loop_reader = self._sync_loop_reader, None
        for slot in (reserve, sync_reserve):
            if slot is None:
                continue
            try:
                slot.get(timeout=self._reader_wait_s).close()
            except queue.Empty:
                log.warning("%s读连接未归还", slot.owner)
        if pool is None:
            return
        for _ in range(self._readers_n):  # 借出去的读完会还回来：等齐了再关；关停时不能无限等一条还在跑的长查询（进程退出时 SQLite 自己收尾）
            try:
                pool.get(timeout=self._reader_wait_s).close()
            except queue.Empty:
                log.warning("读连接 %.0f s 没还回来，不等了", self._reader_wait_s)
                break

    def reopen_readers(self) -> None:
        """换库文件 / 维护之后重开读连接：先收回并关掉现有的，再开新的。"""
        self._close_readers()
        self._open_readers()

    def _migrate_observations_to_cold(self) -> None:
        """v1 -> v2 的无损结构迁移：旧 observations.text 正文复制到冷表 observation_bodies，热表只去掉 text 列。
        观察行、计数、raw/ 下原件都不删（旧实现升级时清空整表与 raw 文件，会把用户数据毁掉）。"""
        if not self._has_table("observations"):
            return
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(observations)")}
        if "text" not in cols:
            return
        self._add_columns(self.conn, {"observations": {
            "entities": "TEXT NOT NULL DEFAULT '[]'", "raw_ref": "TEXT", "device_id": "TEXT",
            "ttl_until": "REAL", "summarized_at": "REAL", "event_class": "TEXT", "event": "TEXT"}})
        for stmt in self._statements(SCHEMA):
            if "observation_bodies" in stmt and stmt.lstrip().startswith("CREATE TABLE"):
                self.conn.execute(stmt)
                break
        self.conn.execute("INSERT OR IGNORE INTO observation_bodies(obs_id, text) "
                          "SELECT id, COALESCE(text, '') FROM observations")
        for idx in self.conn.execute("PRAGMA index_list(observations)").fetchall():
            if idx["origin"] != "c":
                continue
            used = {r["name"] for r in self.conn.execute(f'PRAGMA index_info("{idx["name"]}")')}
            if "text" in used:
                self.conn.execute(f'DROP INDEX IF EXISTS "{idx["name"]}"')
        self.conn.execute("ALTER TABLE observations DROP COLUMN text")

    def _pre_upgrade_backup(self, found: int) -> Path:
        """升级前的整库副本（sqlite backup，WAL 里没落盘的也带上）；只留最近 PRE_UPGRADE_KEPT 份。
        空间不够 / 写失败 / 校验不通过：抛 PreUpgradeBackupError 中止升级，绝不静默跳过副本。"""
        d = self.path.parent / "backups"
        need = sum(Path(str(self.path) + suf).stat().st_size for suf in ("", "-wal") if Path(str(self.path) + suf).exists())
        try:
            d.mkdir(parents=True, exist_ok=True)
            free = shutil.disk_usage(d).free
        except OSError as e:
            raise PreUpgradeBackupError(f"库从版本 {found} 升到 {SCHEMA_VERSION}：无法确认备份目录 / 磁盘空间（{e}），已中止升级") from e
        if free < need + PRE_UPGRADE_MARGIN:
            raise PreUpgradeBackupError(
                f"库从版本 {found} 升到 {SCHEMA_VERSION}：磁盘只剩 {free >> 20} MB，不够留升级前副本（要 {(need + PRE_UPGRADE_MARGIN) >> 20} MB），已中止升级")
        dst = d / f"pre-upgrade-v{found}-{time.strftime('%Y%m%d-%H%M%S')}.db"
        tmp = dst.with_suffix(".part")
        source = None
        try:
            out = sqlite3.connect(str(tmp))
            try:
                source = self._backup_source()
                source.backup(out)
            finally:
                out.close()
                if source is not None and source is not self.conn:
                    source.close()
            if not tmp.is_file() or tmp.stat().st_size == 0:
                raise PreUpgradeBackupError(f"库从版本 {found} 升到 {SCHEMA_VERSION}：升级前副本为空，已中止升级")
            check = sqlite3.connect(str(tmp))
            try:
                result = [tuple(r) for r in check.execute("PRAGMA quick_check").fetchall()]
            finally:
                check.close()
            if result != [("ok",)]:
                raise PreUpgradeBackupError(f"库从版本 {found} 升到 {SCHEMA_VERSION}：升级前副本校验失败（{result[:3]}），已中止升级")
            tmp.replace(dst)
        except PreUpgradeBackupError:
            tmp.unlink(missing_ok=True)
            raise
        except (OSError, sqlite3.Error) as e:
            tmp.unlink(missing_ok=True)
            raise PreUpgradeBackupError(f"库从版本 {found} 升到 {SCHEMA_VERSION}：升级前副本没写成，已中止升级（{e}）") from e
        cutoff = time.time() - PRE_UPGRADE_KEEP_DAYS * 86400
        for old in sorted(d.glob("pre-upgrade-v*.db"), key=lambda x: x.stat().st_mtime):
            try:
                if old.stat().st_mtime < cutoff:
                    old.unlink(missing_ok=True)
            except OSError:
                pass
        log.info("库从版本 %s 升到 %s，先留了一份 %s", found, SCHEMA_VERSION, dst.name)
        return dst

    def _backup_source(self) -> sqlite3.Connection:
        """sqlite backup 的数据源连接：写连接在事务里时不能拿它自己当源（backup 会在同一连接上一直等写事务结束）；
        另开一条只读连接，读已经提交到磁盘的快照，冷初始化里尚未提交的建表改动不进升级前副本。"""
        if not self.conn.in_transaction:
            return self.conn
        if str(self.path) == ":memory:" or not self.path.exists():
            raise PreUpgradeBackupError("升级前副本没写成：写事务进行中且库不是磁盘文件")
        source = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
        try:
            source.execute("PRAGMA query_only=1")
        except sqlite3.Error:
            source.close()
            raise
        return source

    def _migrate_memory_state(self) -> None:
        """块 3b：记忆的状态列（老库补列 + 回填 + 存储层的「忘掉是终点」）。
        ① memory_items.consolidation_state：老库没有这一列，补上并回填——consolidated=1 的老条目是当时真的抽取过的，
           不这么记它们会以默认的 pending 再进一次整理窗口（C3-06 的反面）。回填只在刚补列时做一次，之后各轮整理自己写这个列。
        ② 触发器 memory_claims_afterlife：forgotten 是终点，SQL 层直接把它改回活跃态就 abort。为什么只管 forgotten：
           SQLite 的触发器只看得到 OLD / NEW，看不到调用方给的 via，挡「retracted 回活跃态」就连唯一的合法路径 restore()
           （mem/memory_source.restore 的 frm=(RETRACTED,)）一起挡掉；retracted 回活跃态交给 transition 的 CAS
           （UPDATE … WHERE status=<读到的前态>，状态不对就 0 行）。这条取舍是块 3b 的既定口径。"""
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(memory_items)")}
        if "consolidation_state" not in cols:
            self._add_columns(self.conn, {"memory_items": {"consolidation_state": _ITEM_STATE_DECL}})
            self.conn.execute("UPDATE memory_items SET consolidation_state='extracted' WHERE consolidated=1")
        self.conn.execute("CREATE TRIGGER IF NOT EXISTS memory_claims_afterlife BEFORE UPDATE OF status ON memory_claims "
                          f"WHEN OLD.status='forgotten' AND NEW.status IN ({_ACTIVE_STATUSES_SQL}) BEGIN "
                          "SELECT RAISE(ABORT, 'memory_claims.status: forgotten 是终点（只有 restore() 能从 retracted 恢复）'); END")

    def _existing_tables(self) -> set[str]:
        return {r[0] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    def _has_table(self, name: str, have: set[str] | None = None) -> bool:
        return name in have if have is not None else bool(
            self.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())

    def _drop_stale_triggers(self) -> None:
        """删掉引用了已删表的触发器（G-A5-3）。12-10 的世界快照里 hybrid 的会话记录表（session_log_control / session_local_owner /
        session_log）已经没了，挂在九张业务表上的 27 个 session_capture_* 触发器却还留着（快照里一共 44 个触发器）：SQLite 在**准备**一条 DML 时就要解析
        触发器正文，于是 `UPDATE subagents …` 直接报 no such table: main.session_log_control（命中 0 行也一样），
        升级在第一步状态词收敛就断掉、pre-upgrade 副本把已成功的补列一起盖回去。
        这些触发器由 hybrid.sessions.ensure_schema() 在会话真用起来时连表一起重建（LOG_SCHEMA 建表 + 全量重建触发器），
        所以这里删是安全的，也顺带清掉别的模块留下的同类僵尸触发器：只看「正文引用的表在不在」，正常触发器不动。"""
        have = self._existing_tables()
        for name, sql in self.conn.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger'").fetchall():
            missing = sorted(t for t in _trigger_targets(sql) if not self._has_table(t, have))
            if not missing:
                continue
            self.conn.execute(f'DROP TRIGGER IF EXISTS "{name}"')
            self._upgrade_skipped.append(f"trigger:{name}")
            log.warning("升级跳过 upgrade_skipped:trigger:%s（正文引用的表已不存在：%s；删掉这个触发器，用到时会由属主模块连表重建）",
                        name, ",".join(missing))

    def _run_optional(self, step: str, table: str, sql: str, params: tuple | list = NO_PARAMS) -> bool:
        """跑一条「可跳过」的升级语句：目标表不存在 → 跳过；语句被僵尸触发器挡住（正文引用的表不存在，报 no such table）→ 跳过。
        跳过只记 upgrade_skipped:<step> 一行日志、返回 False，不回滚整轮升级；补列 / 建索引 / 建触发器这些「必须成功」的步骤
        不走这里，它们出错的旧口径（换回 pre-upgrade 副本再抛）保持不变。其它 sqlite3.Error（磁盘满、库损坏、SQL 写错）照旧抛。"""
        if not self._has_table(table):
            self._upgrade_skipped.append(step)
            log.warning("升级跳过 upgrade_skipped:%s（旧库里没有表 %s）", step, table)
            return False
        try:
            self.conn.execute(sql, params)
        except sqlite3.OperationalError as e:
            if "no such table" not in str(e):
                raise
            self._upgrade_skipped.append(step)
            log.warning("升级跳过 upgrade_skipped:%s（%s）", step, e)
            return False
        return True

    def _migrate(self) -> None:
        # 先清僵尸触发器：旧库里被删掉的表（hybrid 的 session_log_control 等）上的触发器会让下面每一条 DML 在准备阶段就报 no such table
        self._drop_stale_triggers()
        # 线上库（2026-11-17）的 usage 表还没有这四列：升级时补上，其余列线上都已有（tests/test_live_schema_open.py 用线上结构的夹具守着）
        fresh_run_id = "run_id" not in {r[1] for r in self.conn.execute("PRAGMA table_info(usage)")}
        self._migrate_memory_state()
        # usage.continues：半截续写那次请求指回被续写的那一行（旧 Core 不读不写，不升库版本）
        # grants.expires_at：危险命令「这一类以后不用问」到期重问（B10 / D-ASK-10）；旧行为空 = 不过期，不动
        # grants.uses / max_uses：会话级授权用一次扣一次、用完重问（W02 / C3）；旧行为空 = 不限次
        self._add_columns(self.conn, {"grants": {"expires_at": "REAL", "uses": "INTEGER NOT NULL DEFAULT 0", "max_uses": "INTEGER"},
                                      # usage 缓存证据：两列可空（NULL=未上报/未知，0=明确上报为零）；明细只存口径、来源字段和冲突，不存完整回包。
                                      # prompt_tokens 仍是源里的含缓存读总输入；旧行三列保持 NULL，不推断、不补零。
                                      "usage": {"run_id": "TEXT", "kind": "TEXT", "ttft_ms": "INTEGER", "dur_ms": "INTEGER", "continues": "INTEGER",
                                                "cached_input_tokens": "INTEGER", "cache_write_tokens": "INTEGER", "usage_details_json": "TEXT"},
                                      # 主动工作只留 proactive_work 一张表（M31）：执行器原先自己记在 proactive_work_runs 里的列并进来，全是可空列
                                      "proactive_work": {"trigger": "TEXT", "claims": "TEXT", "run_id": "TEXT", "started_at": "REAL", "finished_at": "REAL", "reason_code": "TEXT"},
                                      # 任务状态统一成一套词（M44，jobs/vocab.py）：failed / cancelled / expired 的结构化原因；旧词的细分（超时、失联、没改动……）记在这一列
                                      **{t: {"reason_code": "TEXT"} for t in ("subagents", "workflow_runs", "workflow_steps", "task_runs", "goal_loop_runs", "wf_runs", "wf_steps",
                                                                "proactive_triggers", "phone_runs", "bg_procs") if t != "task_runs"},
                                      # cancel_requested_at：用户停止这一次运行的持久事实，写在这一条接续链的根行上（pam.tasking.tasks.cancel_run）；
                                      # 领取、开跑资格、结束结果都读它，下一次计划执行的新根不继承
                                      "task_runs": {"reason_code": "TEXT", "continues_run_id": "TEXT", "root_run_id": "TEXT", "ready_at": "REAL",
                                                    "cancel_requested_at": "REAL"},
                                      "browser_windows": {"started_by": "TEXT", "unattended": "INTEGER NOT NULL DEFAULT 0"},
                                      # 整源删除的时间水位/代次（epoch）：比它早发生的条目再报上来不入库（ingest.forget_source 写、accept_observations 读）
                                      "ingest_sources": {"deleted_at": "REAL"},
                                      # uploads.scope：这次上传声明的归属（session = 聊天附件 / project = 项目工作区与交付物）。
                                      # 可空：老库与老端上传的行没有它，读的时候按 session（聊天附件）兜底，行为与之前一致。
                                      "uploads": {"scope": "TEXT"},
                                      # 记忆来源分级（CORE-ARCH-3）：老库补列，空 = 升级前的条目（读侧不给标签，写侧下次写时按来源分类）
                                      "memory_claims": {"provenance": "TEXT"},
                                      # 注入留痕的名次（fix/memory-rank）：老库补列，空 = 升级前记的那几行（那时只记了 score / 什么都没记）
                                      "memory_recall_log": {"rank": "INTEGER"},
                                      # 墓碑的解禁时刻（A17-001）：老库补列，空 = 这一条还在屏蔽（升级前的墓碑都没有解禁过，行为不变）
                                      "forget_tombstones": {"released_at": "REAL"}})
        request_upgrade = "invocation_id" not in {r[1] for r in self.conn.execute("PRAGMA table_info(approvals)")}
        self._add_columns(self.conn, {"approvals": {
            "source_session_id": "TEXT", "source_message_id": "TEXT", "owner_id": "TEXT", "principal": "TEXT",
            "invocation_id": "TEXT", "executor": "TEXT", "execution_tool": "TEXT",
            "execution_payload": "TEXT", "request_context": "TEXT", "execution_state": "TEXT", "consumed_at": "REAL", "replaced_by": "TEXT", "detached": "INTEGER NOT NULL DEFAULT 0"}})
        if request_upgrade:
            # 无调用身份的历史批准不能证明未执行；audit 永远只作历史。
            self._run_optional("approvals.historical", "approvals", "UPDATE approvals SET execution_state='historical'")
            for row in self.conn.execute("SELECT * FROM approvals WHERE audit=0 AND status='pending'").fetchall():
                later = json.loads(row["later"] or "{}")
                # later 明确保存了尚未执行的调用及来源；不按工具/对象反查相似调用。
                if later.get("sid") and later.get("payload") == row["payload"] and row["job_id"]:
                    self._run_optional("approvals.request_identity", "approvals",
                                       "UPDATE approvals SET source_session_id=?,owner_id=?,invocation_id=?,executor='core',principal='owner',"
                                       "execution_tool=tool,execution_payload=payload,execution_state='pending' WHERE approval_id=?",
                                       (later["sid"], row["turn_id"] or row["job_id"], row["approval_id"], row["approval_id"]))
                else:
                    self._run_optional("approvals.reconfirm", "approvals",
                                       "UPDATE approvals SET status='timed_out',decision='timed_out',execution_state='cancelled',"
                                       "reason='旧版请求需重新确认' WHERE approval_id=?", (row["approval_id"],))
            for row in self.conn.execute("SELECT approval_id,later FROM approvals WHERE later IS NOT NULL").fetchall():
                old = json.loads(row["later"])
                self._run_optional("approvals.later_slim", "approvals", "UPDATE approvals SET later=? WHERE approval_id=?",
                                   (dumps({k: old[k] for k in ("sid", "parked_at") if k in old}), row["approval_id"]))
            self.conn.execute("DELETE FROM grants WHERE expires_at IS NOT NULL OR lifetime='today' OR "
                              "source_approval IN (SELECT approval_id FROM approvals WHERE decision='allow_once')")
            self.conn.execute("DELETE FROM grants WHERE lifetime='session' AND scope_type IS NULL")
        # C3 存量收敛（W02 / P16）：老版本在危险命令卡上点一次「这一类以后不用问」就是**全局、永久、跨设备**的一条 durable 记录
        # （没有任何到期与次数）。这里一次性给它补上 8 小时寿命与 20 次上限：只收敛范围，不丢用户「这类别再问」的选择。
        # 幂等：收敛过的行 expires_at 已非空，第二次不会再命中；此后新建的危险命令授权都是 lifetime='session' 且自带到期与次数。
        self.conn.execute("UPDATE grants SET expires_at=strftime('%s','now')+28800, max_uses=20 "
                          "WHERE tool='exec.danger' AND lifetime='durable' AND expires_at IS NULL")
        self.conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ix_approval_invocation ON approvals(source_session_id,owner_id,invocation_id) "
                          "WHERE invocation_id IS NOT NULL AND execution_state!='historical'")
        if fresh_run_id:  # 管线的老行：run_ref 是 wf:<运行号>，运行号就是它的 run_id（只在刚加列时回填一次）
            self.conn.execute("UPDATE usage SET run_id=substr(run_ref,4) WHERE run_id IS NULL AND run_ref LIKE 'wf:%'")
        # 点子「无时效」的哨兵：以前存 9e12 秒（公元 287168 年，格式化即崩），统一成 feeds/ideas.NO_EXPIRY（2100-01-01）；幂等
        self.conn.execute("UPDATE ideas SET expires_at=4102444800.0 WHERE expires_at>4102444800.0")
        self.conn.execute("DROP TABLE IF EXISTS idea_bandit")  # 死表：没有任何读写
        # 08 遗忘：被忘内容只靠禁用表 forget_block 的写入检查挡，遗忘围栏和观察指纹围栏两张表不再读写
        self.conn.execute("DROP TABLE IF EXISTS memory_forget_fence")
        self.conn.execute("DROP TABLE IF EXISTS observation_fence")
        # 状态词统一（M31 / M44，映射表在 jobs/vocab.py 的 OLD_TO_NEW）：各业务表里旧状态词的历史行改成统一词，幂等；每收敛一张表加一组（用例 test_status_vocab 逐个旧词核对）
        # 这些是「可跳过」的步骤（G-A5-3）：旧库缺表、或僵尸触发器引用了已删的表，只记 upgrade_skipped:<step>，不回滚整轮升级
        # （跳过的只是旧词换新词这一层，补列 / 建索引 / 建触发器仍是必须成功的步骤）。
        for step, table, sql in (
            ("status_vocab.proactive_work.done", "proactive_work", "UPDATE proactive_work SET status='succeeded' WHERE status='done'"),
            ("status_vocab.proactive_work.skipped", "proactive_work", "UPDATE proactive_work SET status='cancelled', reason_code='skipped' WHERE status='skipped'"),
            ("status_vocab.subagents.lost", "subagents", "UPDATE subagents SET status='failed', reason_code='lost' WHERE status='lost'"),
            ("status_vocab.workflow_steps.ok", "workflow_steps", "UPDATE workflow_steps SET status='succeeded' WHERE status='ok'"),
            ("status_vocab.workflow_steps.no_change", "workflow_steps", "UPDATE workflow_steps SET status='succeeded', reason_code='no_change' WHERE status='no_change'"),
            ("status_vocab.workflow_steps.retry_fallback", "workflow_steps", "UPDATE workflow_steps SET status='failed', reason_code='retry_fallback' WHERE status='retry_fallback'"),
            # 其余各表（M44-c）：静态语句、不拼表名（按表属主的规矩）。主动触发：new（等判断）→ queued（没有 work_id 的 queued 就是还在等判断）；quiet → cancelled；done → succeeded
            ("status_vocab.task_runs.timeout", "task_runs", "UPDATE task_runs SET status='failed', reason_code='timeout' WHERE status='timeout'"),
            ("status_vocab.task_runs.nothing_to_do", "task_runs", "UPDATE task_runs SET status='succeeded', reason_code='nothing_to_do' WHERE status='nothing_to_do'"),
            ("status_vocab.goal_loop_runs.partial", "goal_loop_runs", "UPDATE goal_loop_runs SET status='succeeded', reason_code='partial' WHERE status='partial'"),
            ("status_vocab.goal_loop_runs.quiet", "goal_loop_runs", "UPDATE goal_loop_runs SET status='succeeded', reason_code='quiet' WHERE status='quiet'"),
            ("status_vocab.goal_loop_runs.timeout", "goal_loop_runs", "UPDATE goal_loop_runs SET status='failed', reason_code='timeout' WHERE status='timeout'"),
            ("status_vocab.wf_runs.pending", "wf_runs", "UPDATE wf_runs SET status='queued' WHERE status='pending'"),
            ("status_vocab.wf_runs.done", "wf_runs", "UPDATE wf_runs SET status='succeeded' WHERE status='done'"),
            ("status_vocab.wf_runs.stopped", "wf_runs", "UPDATE wf_runs SET status='cancelled', reason_code='stopped' WHERE status='stopped'"),
            ("status_vocab.wf_steps.pending", "wf_steps", "UPDATE wf_steps SET status='queued' WHERE status='pending'"),
            ("status_vocab.wf_steps.done", "wf_steps", "UPDATE wf_steps SET status='succeeded' WHERE status='done'"),
            ("status_vocab.wf_steps.stopped", "wf_steps", "UPDATE wf_steps SET status='cancelled', reason_code='stopped' WHERE status='stopped'"),
            ("status_vocab.bg_procs.finished", "bg_procs", "UPDATE bg_procs SET status='succeeded' WHERE status='finished'"),
            ("status_vocab.bg_procs.killed", "bg_procs", "UPDATE bg_procs SET status='failed', reason_code='killed' WHERE status='killed'"),
            ("status_vocab.bg_procs.interrupted", "bg_procs", "UPDATE bg_procs SET status='failed', reason_code='interrupted' WHERE status='interrupted'"),
            ("status_vocab.phone_runs.interrupted", "phone_runs", "UPDATE phone_runs SET status='failed', reason_code='interrupted' WHERE status='interrupted'"),
            ("status_vocab.phone_runs.done", "phone_runs", "UPDATE phone_runs SET status='succeeded' WHERE status='finished' AND outcome='done'"),
            ("status_vocab.phone_runs.stopped", "phone_runs", "UPDATE phone_runs SET status='cancelled', reason_code='stopped' WHERE status='finished' AND outcome='stopped'"),
            ("status_vocab.phone_runs.finished", "phone_runs", "UPDATE phone_runs SET status='failed', reason_code=COALESCE(NULLIF(outcome, ''), 'failed') WHERE status='finished'"),
            ("status_vocab.proactive_triggers.new", "proactive_triggers", "UPDATE proactive_triggers SET status='queued' WHERE status='new'"),
            ("status_vocab.proactive_triggers.quiet", "proactive_triggers", "UPDATE proactive_triggers SET status='cancelled', reason_code='quiet' WHERE status='quiet'"),
            ("status_vocab.proactive_triggers.done", "proactive_triggers", "UPDATE proactive_triggers SET status='succeeded' WHERE status='done'"),
            ("status_vocab.proactive_triggers.failed", "proactive_triggers", "UPDATE proactive_triggers SET reason_code='error' WHERE status='failed' AND reason_code IS NULL"),
        ):
            self._run_optional(step, table, sql)
        # 工作流运行卡（presentations kind=workflow_run）的 state.status 同步换词；已是新词的行不匹配，重复打开无副作用
        for old, new in (("pending", "queued"), ("done", "succeeded"), ("stopped", "cancelled")):
            self._run_optional(f"status_vocab.presentations.{old}", "presentations",
                               "UPDATE presentations SET state=json_set(state,'$.status',?) "
                               "WHERE kind='workflow_run' AND json_valid(state) AND json_extract(state,'$.status')=?", (new, old))
        # 旧管线下线（M34）：两张旧表直接删（不导出、不迁移；新库上是空操作）。proactive_work_runs 里在途的行本来重启后也没人接着跑
        self.conn.execute("DROP TABLE IF EXISTS proactive_work_runs")
        self.conn.execute("DROP TABLE IF EXISTS proactive_items")
        # 主备层已删除：以前开过主备的库里还留着复制触发器（ha_i_* / ha_u_* / ha_d_*）和 repl_log / ha_local，每次写都多记一行
        for (name,) in self.conn.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'ha\\_%' ESCAPE '\\'").fetchall():
            self.conn.execute(f'DROP TRIGGER IF EXISTS "{name}"')
        self.conn.execute("DROP TABLE IF EXISTS repl_log")
        # 消息频道整体删除：旧库里的两张渠道表连索引直接删（不导出、不迁移；新库上是空操作）
        self.conn.execute("DROP TABLE IF EXISTS channels_messages")
        self.conn.execute("DROP TABLE IF EXISTS channels_approvals")
        # 主动提议旧表（proactive_offers）：源码里已没有任何读写，但线上库里有它，存着提议原文（text/yes/no/said），登记表不认、遗忘也清不到：连索引一起删
        self.conn.execute("DROP TABLE IF EXISTS proactive_offers")
        # 旧主动结果卡（M61）：表、接口、卡种整套删除，与老版本互不认；旧条目不导出（新库上是空操作，连索引一起删）
        self.conn.execute("DROP TABLE IF EXISTS proactive_work_cards")
        # 老版本留下的键值：与老版本互不认，打开库时删一次（键不存在就什么都不做，不写标记）
        for prefix in DEAD_KV_PREFIXES:
            self.conn.execute("DELETE FROM kv WHERE key >= ? AND key < ?", _prefix_range(prefix))
        self.conn.executemany("DELETE FROM kv WHERE key=?", [(k,) for k in DEAD_KV_KEYS])
        # 新旧库都走这里。v2 升级先执行 SCHEMA，必须等上面补齐 ready_at 再建队列索引。
        self.conn.execute("CREATE INDEX IF NOT EXISTS ix_runs_queued_ready ON task_runs(ready_at, started_at) WHERE status='queued'")
        # 用量按时间 / 来源汇总（后台付费上限每次后台调用都查一遍今天的）：索引不影响老版本 Core 读写
        self.conn.execute("CREATE INDEX IF NOT EXISTS ix_usage_ts ON usage(ts)")
        self.conn.execute("CREATE INDEX IF NOT EXISTS ix_goals_active_loop ON goals(loop,created_at) WHERE status='active'")
        self.conn.execute("CREATE INDEX IF NOT EXISTS ix_messages_user_reply_target ON messages(reply_target) "
                          "WHERE role='user' AND reply_target IS NOT NULL")
        self.conn.execute("CREATE INDEX IF NOT EXISTS ix_usage_run ON usage(run_id) WHERE run_id IS NOT NULL")  # 按运行汇总（Ledger.run_usage）
        self.conn.execute("CREATE INDEX IF NOT EXISTS ix_usage_kind ON usage(kind, ts) WHERE kind IS NOT NULL")  # 按调用类别汇总
        self.conn.execute("DROP TABLE IF EXISTS ha_local")
        self.conn.execute("CREATE TRIGGER IF NOT EXISTS hybrid_messages_insert AFTER INSERT ON messages WHEN NEW.updated_at=0 BEGIN UPDATE messages SET updated_at=NEW.created_at WHERE rowid=NEW.rowid; END")
        self.conn.execute("CREATE TRIGGER IF NOT EXISTS hybrid_presentations_insert AFTER INSERT ON presentations WHEN NEW.updated_at=0 BEGIN UPDATE presentations SET updated_at=NEW.created_at WHERE rowid=NEW.rowid; END")
        self.conn.execute("CREATE TRIGGER IF NOT EXISTS hybrid_messages_updated AFTER UPDATE OF content,meta,compacted ON messages "
                          "WHEN NEW.updated_at=OLD.updated_at BEGIN UPDATE messages SET updated_at=(julianday('now')-2440587.5)*86400 "
                          "WHERE rowid=NEW.rowid; END")
        self.conn.execute("CREATE TRIGGER IF NOT EXISTS hybrid_presentations_updated AFTER UPDATE OF data,state,message_id ON presentations "
                          "WHEN NEW.updated_at=OLD.updated_at BEGIN UPDATE presentations SET updated_at=(julianday('now')-2440587.5)*86400 "
                          "WHERE rowid=NEW.rowid; END")
        self.conn.execute("CREATE TRIGGER IF NOT EXISTS hybrid_presentation_state AFTER UPDATE OF state ON presentations "
                          "WHEN NEW.state_seq=OLD.state_seq AND NEW.state!=OLD.state BEGIN UPDATE presentations "
                          "SET state_seq=OLD.state_seq+1 WHERE presentation_id=NEW.presentation_id; END")
        if self._upgrade_skipped:  # 跳过的都是可跳过的步骤：升级照样算成功，只是这几步的历史数据没收敛（每一步已经单独记过 upgrade_skipped:<step>）
            log.warning("库从版本 %s 升到 %s：跳过 %d 个可跳过的步骤（%s），升级照常完成",
                        self.conn.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION, len(self._upgrade_skipped),
                        ", ".join(self._upgrade_skipped))

    @staticmethod
    def _add_columns(c: sqlite3.Connection, columns: dict[str, dict[str, str]]) -> None:
        """按 {表: {列: 声明}} 补缺的列（已有的不动）；ensure 用。"""
        for table, cols in columns.items():
            have = {r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
            for col, decl in cols.items():
                if col not in have:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")

    @staticmethod
    def _statements(ddl: str | list[str]) -> list[str]:
        """把一段或几段 SQL 切成单条（按 sqlite3.complete_statement，注释和字符串里的分号不算分隔）。"""
        out: list[str] = []
        for chunk in ([ddl] if isinstance(ddl, str) else ddl):
            buf = ""
            for line in chunk.splitlines(keepends=True):
                buf += line
                if sqlite3.complete_statement(buf):
                    if buf.strip().strip(";").strip():
                        out.append(buf)
                    buf = ""
            if buf.strip().strip(";").strip():
                out.append(buf)
        return out

    def ensure(self, ddl: str | list[str], columns: dict[str, dict[str, str]] | None = None) -> None:
        """属主模块建表 / 建索引 / 补列的唯一入口：一个写事务里执行 ddl（可重复调用，语句要带 IF NOT EXISTS），再补 columns 里缺的列。"""
        with self.write() as c:
            for stmt in self._statements(ddl):
                c.execute(stmt)
            if columns:
                self._add_columns(c, columns)

    def lock_stats(self) -> dict:
        """等库锁与写事务持锁的度量（进程启动起累计，只加计数）：db_lock_wait_count（等锁超过 50 ms 的次数，= _loop + _other）、
        db_lock_wait_count_loop / _other（事件循环线程 / 其它线程）、db_lock_wait_max_ms、db_write_hold_max_ms（写事务持锁最长毫秒）。
        db_loop_reads：在事件循环线程里同步查库的次数；db_loop_slow_reads：其中超过 loop_warn_ms 的次数
        （#63 写路径已异步化，这两个值追踪剩余的慢读热点）。
        最外层写事务分段计时：db_tx_count / db_tx_slow_count（总时长超过 slow_tx_ms 的）、db_tx_by_site（按发起模块分类，最多 TX_SITES_MAX 类，
        每类 count / slow / max_lock_ms / max_fts_ms / max_begin_ms / max_body_ms / max_commit_ms / max_total_ms）；
        db_reader_wait_count（借读连接等超过 50 ms 的次数）/ db_reader_wait_max_ms。"""
        return {**self._stats.as_dict(), "db_loop_reads": self.loop_reads, "db_loop_slow_reads": self.loop_slow_reads}

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        requested_at = time.perf_counter()
        slow_tx: tuple[str, dict[str, float]] | None = None
        try:
            with self._lock:
                if self.conn.in_transaction:  # 同一线程里套在另一段 write 里：并进外层事务，一起提交或回滚
                    yield self.conn
                    return
                locked_at = time.perf_counter()
                category = _tx_category()
                fts_checked_at = begun_at = body_done_at = locked_at
                self._fts_prewrite()
                fts_checked_at = begun_at = body_done_at = time.perf_counter()
                try:
                    self.conn.execute("BEGIN IMMEDIATE")
                    begun_at = body_done_at = time.perf_counter()
                    self._tx_owner = threading.get_ident()
                    try:
                        yield self.conn
                    except BaseException as e:
                        body_done_at = time.perf_counter()
                        self.conn.execute("ROLLBACK")
                        if (blamed := self._fts_blame(e)) is not None:
                            raise blamed from e
                        raise
                    else:
                        body_done_at = time.perf_counter()
                        try:
                            self.conn.execute("COMMIT")
                        except sqlite3.Error as e:  # 磁盘满时 COMMIT 也会失败：不回滚的话事务一直开着，之后每次 BEGIN 都报错
                            if self.conn.in_transaction:
                                self.conn.execute("ROLLBACK")
                            if (blamed := self._fts_blame(e)) is not None:
                                raise blamed from e
                            raise
                finally:
                    callbacks, self._after_commit = self._after_commit, []
                    self._tx_owner = None
                    finished_at = time.perf_counter()
                    self._stats.held(finished_at - locked_at)
                    segment_ms = {"lock": (locked_at - requested_at) * 1000, "fts": (fts_checked_at - locked_at) * 1000,
                                  "begin": (begun_at - fts_checked_at) * 1000, "body": (body_done_at - begun_at) * 1000,
                                  "commit": (finished_at - body_done_at) * 1000}
                    if self._stats.tx_done(category, segment_ms, self.slow_tx_ms):
                        slow_tx = (category, segment_ms)
        finally:
            if slow_tx is not None:  # 已释放库锁：只记类别与各段毫秒，不记 SQL、参数和内容
                category, segment_ms = slow_tx
                log.warning("慢写事务 %.0f ms [%s]：等锁 %.1f / 索引检查 %.1f / BEGIN %.1f / 业务 %.1f / COMMIT %.1f ms",
                            sum(segment_ms.values()), category, *(segment_ms[name] for name in TX_SEGMENTS))
        # 仅最外层成功 COMMIT 才会到这里，派发时已释放写锁。
        for callback in callbacks:
            callback()

    def cold_init(self) -> ColdInit:
        """冷初始化事务（可重入，`with db.cold_init():` 或 begin()/done()）：建库 / 迁移 / 各模块 ensure 合成一笔，
        期间关掉 WAL 自动检查点。整段成功才 COMMIT，异常整体 ROLLBACK。见 ColdInit。"""
        return ColdInit(self)

    def cold_init_abort(self) -> None:
        """把还没提交的冷初始化事务整体回滚（构造 / 初始化抛出异常时由调用方兜住，DB.close 里也会兜一层）。"""
        if self._cold is not None:
            self._cold.abort()

    def delegate_checkpoints(self) -> None:
        """服务启动检查点循环后，由它负责本连接余生的 WAL 检查点。

        裸 DB 保留 SQLite 自动检查点；服务停止后不切回 COMMIT 路径，最终由 close 收尾。
        """
        with self._lock:
            self._checkpoint_delegated = True  # 冷初始化结束时不再把自动检查点调回默认（由检查点循环接管）
            self.conn.execute("PRAGMA wal_autocheckpoint=0")

    def in_write(self) -> bool:
        """当前线程是否正在写事务里（发事件的一方还在写事务里，要稍后再处理的地方用）。"""
        return self._tx_owner == threading.get_ident()

    async def control_read(self, read: Callable, /, *args, **kwargs):
        """只运行无副作用的同步读取。等候者可以离开，槽位和线程票由执行者归还。"""
        from ..jobs import bg

        until = time.monotonic() + CONTROL_READ_SECONDS
        stop = threading.Event()

        def perform():
            self._tl.control = (until, stop)
            try:
                self._check_control()
                result = read(*args, **kwargs)
                self._check_control()
                return result
            except _ControlReadCancelled as exc:
                # 整次读取已失效。只在工作线程出口转换，调用方仍按 ControlReadBusy 处理。
                raise ControlReadBusy("control read cancelled or expired") from exc
            finally:
                del self._tl.control

        try:
            async with asyncio.timeout(CONTROL_READ_SECONDS):
                return await bg.current().thread(perform, kind="control_read", name="db.control_read")
        except TimeoutError as exc:
            raise ControlReadBusy("control read deadline exceeded") from exc
        finally:
            stop.set()

    def _check_control(self) -> float:
        until, stop = self._tl.control
        remaining = until - time.monotonic()
        if stop.is_set() or remaining <= 0:
            raise _ControlReadCancelled
        return remaining

    def _acquire_control_lock(self) -> None:
        """控制读取回退到写连接时，拿库锁也受同一个截止时间 / 取消约束，不能无限期等写锁。"""
        while True:
            remaining = self._check_control()
            if self._lock.acquire(timeout=min(remaining, 0.025)):
                return

    def _borrow(self):
        """借一个读连接；池被收回（换库 / 关库）时返回 (None, None)，调用方走写连接。"""
        pool = self._readers
        control = getattr(self._tl, "control", None)
        if pool is not None and (control or getattr(_write_worker, "active", False)):
            # 写线程在事务外借读槽也要有界，不能占着写名额等空池。写锁等待不扣下一次借读的预算。
            until = time.monotonic() + CONTROL_READ_SECONDS
            while self._readers is pool:
                remaining = self._check_control() if control else until - time.monotonic()
                if remaining <= 0:
                    raise ControlReadBusy("writer waiting for a read slot timed out")
                try:
                    return pool, pool.get_nowait()
                except queue.Empty:
                    pass
                reserve = self._loop_reader
                if reserve is None:
                    break
                try:
                    reader = reserve.get(timeout=min(remaining, 0.025))
                except queue.Empty:
                    continue
                self.loop_reader_fallbacks += 1
                return reserve, reader
            raise ControlReadBusy("readers replaced")
        if pool is not None and asyncio._get_running_loop() is not None:
            try:
                return pool, pool.get_nowait()
            except queue.Empty:
                reserve = self._sync_loop_reader
                if reserve is not None and self._readers is pool:
                    try:
                        reader = reserve.get_nowait()
                    except queue.Empty:
                        pass
                    else:
                        self.loop_reader_fallbacks += 1
                        return reserve, reader
                raise ControlReadBusy("event loop reader unavailable") from None
        borrow_started_at = time.perf_counter()
        while pool is not None:
            try:
                reader = pool.get(timeout=0.2)
            except queue.Empty:
                if self._readers is not pool:
                    break
            else:
                self._stats.reader_waited(time.perf_counter() - borrow_started_at)
                return pool, reader
        return None, None

    def _read(self, sql: str, args, one: bool):
        if asyncio._get_running_loop() is None:  # 不在事件循环线程（线程池 / 后台线程）：照旧
            return self._read_raw(sql, args, one)
        t0 = time.perf_counter()
        try:
            return self._read_raw(sql, args, one)
        finally:
            self._note_loop_read(sql, (time.perf_counter() - t0) * 1000)

    def _note_loop_read(self, sql: str, ms: float) -> None:
        """one() / all() 是同步的：在事件循环线程里调，查多久循环就停多久（线上 2 GB 库上 0.5~24 s 的卡顿 35/36 栈都在这里）。
        这里只报警、不抛错、不改行为：跑超过 loop_warn_ms 才记一行 warning（带 SQL 开头和调用方最内层几帧），按调用点限频、全库每小时限次；
        计数 loop_reads / loop_slow_reads 照常加。要根治是把这次查询放线程（asyncio.to_thread / jobs.heavy）或改成走索引。"""
        self.loop_reads += 1
        if ms < self.loop_warn_ms:
            return
        self.loop_slow_reads += 1
        try:
            now = time.monotonic()
            self._loop_warned_at = [t for t in self._loop_warned_at if now - t < 3600]
            if len(self._loop_warned_at) >= LOOP_READ_WARN_MAX_PER_HOUR:
                return
            callers = _loop_read_callers(sys._getframe(1))
            caller = next(callers, None)
            site = f"{caller[0]}:{caller[1]}" if caller else sql[:60]
            last = self._loop_sites.get(site)
            if last is not None and now - last < LOOP_READ_WARN_EVERY_S:
                return
            if len(self._loop_sites) >= LOOP_READ_SITES_MAX:
                self._loop_sites.clear()
            self._loop_sites[site] = now
            self._loop_warned_at.append(now)
            frames = [caller, *islice(callers, LOOP_READ_STACK - 1)] if caller else []
            where = "".join(f"  {fn.rsplit('/src/', 1)[-1]}:{line} {name}\n" for fn, line, name in reversed(frames))
            log.warning("事件循环线程里同步查库 %d ms（该放进线程或改走索引）：%s\n%s", ms, " ".join(sql.split())[:120], where)
        except Exception:  # 诊断出错不能拖累读库
            log.debug("同步查库报警失败", exc_info=True)

    def _read_raw(self, sql: str, args, one: bool):
        c = getattr(self._tl, "snap", None)
        if c is None and self._readers is not None and self._tx_owner != threading.get_ident():
            pool, c = self._borrow()
            if c is not None:
                try:
                    if isinstance(pool, _ReaderReserve) or getattr(self._tl, "control", None):
                        return self._reserve_fetch(c, sql, args, one)
                    return self._fetch(c, sql, args, one)
                finally:
                    pool.put(c)
        if c is not None:  # snapshot() 里：同一个连接、同一份快照
            if self._tl.reserve_snapshot or getattr(self._tl, "control", None):
                return self._reserve_fetch(c, sql, args, one)
            return self._fetch(c, sql, args, one)
        if getattr(self._tl, "control", None):
            self._acquire_control_lock()
            try:
                self._check_control()
                return self._reserve_fetch(self.conn, sql, args, one)
            finally:
                self._lock.release()
        with self._lock:  # 在自己的写事务里读（要读到没提交的写）、:memory:、读池收回期间
            return self._fetch(self.conn, sql, args, one)

    def _reserve_fetch(self, reader, sql, args, one):
        control = getattr(self._tl, "control", None)
        changed_busy = False
        busy_before = None
        if control:
            self._check_control()
            deadline, stop = control
            busy_before = reader.execute("PRAGMA busy_timeout").fetchone()[0]
            remaining_ms = max(1, int((deadline - time.monotonic()) * 1000))
            if busy_before > remaining_ms:
                reader.execute(f"PRAGMA busy_timeout={remaining_ms}")
                changed_busy = True
        else:
            deadline, stop = time.monotonic() + RESERVE_QUERY_SECONDS, None
        reader.set_progress_handler(lambda: time.monotonic() >= deadline or (stop is not None and stop.is_set()), 1000)
        try:
            try:
                result = self._fetch(reader, sql, args, one)
            except sqlite3.OperationalError as exc:
                code = getattr(exc, "sqlite_errorcode", None)
                busy = ((code & 0xff) in (sqlite3.SQLITE_INTERRUPT, sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                        if code is not None else str(exc).lower() in (
                            "interrupted", "database is locked", "database is busy",
                            "database table is locked", "database schema is locked"))
                if control and busy:
                    self._check_control()  # 查询期间收到的取消也要结束整次回调
                    raise ControlReadBusy("control read interrupted") from exc
                raise
            if control:
                self._check_control()
            return result
        finally:
            reader.set_progress_handler(None, 0)
            if changed_busy:
                try:
                    reader.execute(f"PRAGMA busy_timeout={busy_before}")
                except sqlite3.Error:
                    pass

    @staticmethod
    def _fetch(c: sqlite3.Connection, sql: str, args, one: bool):
        cur = c.execute(sql, args)
        if one:
            r = cur.fetchone()
            return dict(r) if r else None
        return [dict(r) for r in cur.fetchall()]

    @contextmanager
    def snapshot(self) -> Iterator[None]:
        """块内本线程所有 all() / one() 读同一份快照（跨几张表读一致的数据用）。在自己的写事务里、没有读池时退回拿库锁。"""
        if getattr(self._tl, "snap", None) is not None:
            yield
            return
        pool, c = (None, None) if (self._readers is None or self._tx_owner == threading.get_ident()) else self._borrow()
        if c is None:
            if getattr(self._tl, "control", None):
                self._acquire_control_lock()
                try:
                    self._check_control()
                    yield
                finally:
                    self._lock.release()
                return
            with self._lock:
                yield
            return
        try:
            if getattr(self._tl, "control", None):
                self._check_control()
            c.execute("BEGIN")
            self._tl.snap = c
            self._tl.reserve_snapshot = isinstance(pool, _ReaderReserve)
            try:
                yield
            finally:
                self._tl.snap = None
                c.execute("ROLLBACK")
        finally:
            pool.put(c)

    def all(self, sql: str, args: tuple | list = ()) -> list[dict]:
        return self._read(sql, args, False)

    def one(self, sql: str, args: tuple | list = ()) -> dict | None:
        return self._read(sql, args, True)

    def kv_get(self, key: str, default: str | None = None) -> str | None:
        r = self.one("SELECT value FROM kv WHERE key=?", (key,))
        return r["value"] if r else default

    def ensure_epoch(self) -> None:
        if not self.kv_get("core.epoch"):  # 数据库新建（或重建）时生成；客户端看到 epoch 变了就全量重拉
            self.kv_set("core.epoch", new_id("ep"))

    @staticmethod
    def kv_set_tx(c, key: str, value: str) -> None:
        """在调用方自己的写事务里写一个键（提交段要把标记和业务变更放在同一笔里）。"""
        c.execute("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    @staticmethod
    def kv_del_tx(c, key: str) -> None:
        """在调用方自己的写事务里删一个键（键不存在也不报错）。"""
        c.execute("DELETE FROM kv WHERE key=?", (key,))

    def kv_get_or_set(self, key: str, value: str | Callable[[], str]) -> str:
        """原子读取或写入默认值：键已存在（非空）直接返回，否则在同一写事务里生成并写入。"""
        with self.write() as c:
            row = c.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
            if row is not None and row["value"] not in (None, ""):
                return str(row["value"])
            out = str(value() if callable(value) else value)
            self.kv_set_tx(c, key, out)
            return out

    def kv_set(self, key: str, value: str | None) -> None:
        if value is None:
            self.kv_del(key)
            return
        with self.write() as c:
            c.execute("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def kv_del(self, key: str) -> None:
        """删一个键；键不存在不报错，也不开写事务（每轮清「提醒过 / 停止标记」这类键几乎都不存在，先读一下比白白 BEGIN IMMEDIATE 便宜）。"""
        if self.one("SELECT 1 AS x FROM kv WHERE key=?", (key,)) is None:
            return
        with self.write() as c:
            c.execute("DELETE FROM kv WHERE key=?", (key,))

    def kv_del_if(self, key: str, value: str) -> bool:
        """键的值还是 value 才删（别人在这期间改过就留着）：持久标记「做完才清、做的过程中被重新标记的不清」用。"""
        with self.write() as c:
            return bool(c.execute("DELETE FROM kv WHERE key=? AND value=?", (key, value)).rowcount)

    def kv_del_prefix(self, prefix: str) -> int:
        """删某前缀下的全部键，返回删了几条。前缀里的 % 与 _ 按字面匹配。"""
        with self.write() as c:
            return c.execute("DELETE FROM kv WHERE key >= ? AND key < ?", _prefix_range(prefix)).rowcount

    # ---- 记忆提交段的意图标记（memory.commit.<op_id>）：键的拼装在 db 里，调用方只给 op_id ----
    COMMIT_MARKER = "memory.commit."

    def commit_marker_set_tx(self, c, op_id: str, value: str) -> None:
        self.kv_set_tx(c, self.COMMIT_MARKER + op_id, value)

    def commit_marker_get(self, op_id: str) -> str | None:
        return self.kv_get(self.COMMIT_MARKER + op_id)

    def commit_marker_del(self, op_id: str) -> None:
        self.kv_del(self.COMMIT_MARKER + op_id)

    def commit_markers(self) -> list[tuple[str, str]]:
        return self.kv_scan(self.COMMIT_MARKER)

    def kv_scan(self, prefix: str) -> list[tuple[str, str]]:
        """某前缀下的全部 (键, 值)，按键排序。前缀里的 % 与 _ 按字面匹配。"""
        return [(r["key"], r["value"]) for r in self.all("SELECT key, value FROM kv WHERE key >= ? AND key < ? ORDER BY key", _prefix_range(prefix))]

    def kv_incr(self, key: str, by: int = 1) -> int:
        """原子自增（一条语句里读改写）；键不存在或值不是整数按 0 起算，返回自增后的值。"""
        with self.write() as c:
            c.execute("INSERT INTO kv(key,value) VALUES(?,CAST(? AS TEXT)) ON CONFLICT(key) DO UPDATE SET value=CAST(CAST(value AS INTEGER) + ? AS TEXT)",
                      (key, by, by))
            return int(c.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()[0])

    def drop_upgrade_copies(self) -> int:
        """删升级前 / 迁移前整库副本（backups/pre-upgrade-v*.db* 与 backups/migration-v2-v3-* 目录，里面是升级那一刻的全部原文）。
        忘掉 / 删会话 / 重置之后留着它们，等于原文原样还在盘上：副本只是升级失败时回退用的，遗忘优先。
        备份包（bak_*.zip / exp_*.zip）不重写，恢复后按 forget_block 再删（forget_block.reapply）。"""
        n = 0
        for f in (self.path.parent / "backups").glob("pre-upgrade-v*.db*"):
            try:
                if f.is_dir() and not f.is_symlink():
                    oscompat.rmtree(f)
                else:
                    f.unlink()
                n += 1
            except OSError:
                log.warning("升级前副本 %s 删不掉", f.name, exc_info=True)
        for d in (self.path.parent / "backups").glob("migration-v2-v3-*"):
            try:
                if d.is_dir() and not d.is_symlink():
                    oscompat.rmtree(d)
                else:
                    d.unlink()
                n += 1
            except OSError:
                log.warning("迁移前快照 %s 删不掉", d.name, exc_info=True)
        return n

    def scrub(self, vacuum: bool = False, fts_budget_s: float = 0.0) -> bool:
        """把已删内容从磁盘上赶走。secure_delete 只清空闲页；还有两处会留着原文：
        ① 全文索引（FTS5）的段：删行只是追加删除标记，被删行的词项（三字组 + 位置，拼得回原文）还在旧段里，要把索引重建才真正消失。
           fts_budget_s>0 时先记一笔持久标记（FTS_PENDING_KV，全部表），交后台线程在安静时刻逐表 rebuild，重建完清标记；进程中途退出，下次打开库看到标记再接着做；
           没登记后台线程的裸库（脚本、单测）就地逐表重建。不再用「合并到一个段」：它会把层数只升不降地顶到 64 层（见 FTS_SEG_LIMIT 处的说明）。
           vacuum=True（重置）：表已清空，逐表重建（很快、顺带把层数归零）+ 整理库文件。
        ② WAL：里面还留着改前的页，检查点并截断。vacuum=True 时再重写整个库文件。
        尽力而为：别的连接占着库（后台重活子进程）就放弃，返回 False，不阻塞调用方；在事务里（套在别人的 write 里）不做同步部分，只记标记、交后台，返回 False。"""
        want_fts = vacuum or fts_budget_s > 0
        inline = vacuum or self._fts_starter is None
        token = self._fts_debt() if want_fts and not vacuum else None
        with self._lock:
            if self.conn.in_transaction:
                if token is not None:
                    self._fts_start()
                return False
            names = self._fts_names() if want_fts else []
        try:
            if inline:
                for name in names:
                    with self._lock:
                        self.conn.execute("PRAGMA busy_timeout=1000")
                        if self._fts_can_rebuild(name):
                            self._fts_rebuild_locked(name)
                        else:
                            self.conn.execute(f'INSERT INTO "{name}"("{name}") VALUES(\'optimize\')')
            with self._lock:
                if self.conn.in_transaction:
                    return False
                self.conn.execute("PRAGMA busy_timeout=1000")
                if vacuum:
                    self.conn.execute("VACUUM")
                row = self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                done = not row[0]
            if token is not None:
                if inline:
                    self._fts_clear(token)
                    with self._fts_guard:
                        if self._fts_owed is not None:
                            self._fts_owed = set()
                else:
                    self._fts_start()
            return done
        except sqlite3.Error:
            log.warning("清盘（索引重建 / 检查点 / 整理）没做成，已删内容可能还在索引段 / WAL / 空闲页里直到下一次", exc_info=True)
            if token is not None:
                self._fts_start()
            return False
        finally:
            with self._lock:
                try:
                    self.conn.execute("PRAGMA busy_timeout=30000")
                except sqlite3.Error:
                    pass

    # ---- 全文索引词项清盘：持久标记 + 后台接着合 ----
    def _fts_shape(self, name: str) -> tuple[int, int]:
        """索引现状：(段数, 最高有段的层号)。读结构记录（`<name>_data` 里 id=10 的一行：4 字节 cookie，varint 层数 / 段数 / 写计数，
        再逐层 [合并中段数, 段数, 每段 3 个 varint（V2 格式再多 5 个）]），不扫 `_idx` 大表。读不懂就退回数 `_idx` 里不同的段号（层号记 0）。调用方持库锁。"""
        try:
            blob = self.conn.execute(f'SELECT block FROM "{name}_data" WHERE id=10').fetchone()[0]

            def vint(i: int) -> tuple[int, int]:
                v = 0
                for k in range(9):
                    c = blob[i + k]
                    if k == 8:
                        return (v << 8) | c, i + 9
                    v = (v << 7) | (c & 0x7F)
                    if not c & 0x80:
                        return v, i + k + 1
                raise ValueError

            extra = 5 if bytes(blob[:4]) == b"\xff\x00\x00\x01" else 0
            levels, segs, i = 0, 0, 4
            levels, i = vint(i)
            segs, i = vint(i)
            _, i = vint(i)
            top = 0
            for lv in range(levels):
                _, i = vint(i)
                n, i = vint(i)
                for _ in range(n * (3 + extra)):
                    _, i = vint(i)
                if n:
                    top = lv
            return segs, top
        except (sqlite3.Error, TypeError, IndexError, ValueError):
            try:
                return self.conn.execute(f'SELECT count(DISTINCT segid) FROM "{name}_idx"').fetchone()[0], 0
            except sqlite3.Error:
                return 0, 0

    def _fts_need(self, name: str) -> str | None:
        """这张索引要不要处理：rebuild（段数异常偏多 / 层数到 FTS_LEVEL_REBUILD）；无内容表重建不了就 optimize 一次；否则 None。调用方持库锁。"""
        segs, top = self._fts_shape(name)
        if segs >= FTS_SEG_OPTIMIZE or top >= FTS_LEVEL_REBUILD:
            return "rebuild" if self._fts_can_rebuild(name) else "optimize"
        return None

    def _fts_can_rebuild(self, name: str) -> bool:
        row = self.conn.execute("SELECT sql FROM sqlite_master WHERE name=?", (name,)).fetchone()
        return bool(row) and "content=''" not in row[0].replace(" ", "").lower().replace('content=""', "content=''")  # 无内容表重建不了

    def _fts_secure(self, name: str) -> bool:
        """这张索引是不是已经开了 secure-delete（调用方持库锁）。"""
        try:
            row = self.conn.execute(f'SELECT v FROM "{name}_config" WHERE k=\'secure-delete\'').fetchone()
        except sqlite3.Error:
            return False
        return bool(row and row[0])

    def _fts_secure_delete_marks(self) -> list[str]:
        """给每张能从正文重建的索引（外部内容索引 + 自存正文的 memory_fts）开 secure-delete（幂等，SQLite 低于 3.42 不支持）。
        在 _create_schema 那一笔事务里跑：这几条 INSERT 和建表一起提交，不再各占一次 COMMIT。
        返回「这次才开启、且索引里已有数据」的表名 —— 升级前已经删掉的行，词项还留在旧段里，那几张要一次性清理
        （开启过的不会再进这里），由调用方在提交后记欠账交后台重建。"""
        if sqlite3.sqlite_version_info < FTS_SECURE_MIN_SQLITE:
            return []
        has_history: list[str] = []
        for name in self._fts_names():
            if not self._fts_can_rebuild(name) or self._fts_secure(name):
                continue
            self.conn.execute(f'INSERT INTO "{name}"("{name}", rank) VALUES(\'secure-delete\', 1)')
            sql = self.conn.execute("SELECT sql FROM sqlite_master WHERE name=?", (name,)).fetchone()[0]
            external = re.search(r"content\s*=\s*'(\w+)'", sql)
            content_table = external.group(1) if external else name
            if self.conn.execute(f'SELECT 1 FROM "{content_table}" LIMIT 1').fetchone():
                has_history.append(name)
        return has_history

    def _fts_rebuild_locked(self, name: str) -> None:
        """从正文表重建整个索引（外部内容表的数据都在正文表里，不丢）：段数回到个位、层数回到 3 以内；顺带把已删行的词项彻底赶走。
        用独立连接执行 rebuild，不占用 self.conn，事件循环的写操作不受阻塞。"""
        with self._lock:
            before = self._fts_shape(name)
        t0 = time.monotonic()
        # 独立连接执行耗时 rebuild：self.conn 保持可用，事件循环继续写库
        rebuild_conn = sqlite3.connect(str(self.path), isolation_level=None, check_same_thread=False, timeout=60)
        try:
            rebuild_conn.execute("PRAGMA journal_mode=WAL")
            rebuild_conn.execute("PRAGMA busy_timeout=60000")
            rebuild_conn.execute(f'INSERT INTO "{name}"("{name}") VALUES(\'rebuild\')')
        finally:
            rebuild_conn.close()
        with self._lock:
            after = self._fts_shape(name)
        log.warning("全文索引 %s 重建完成：%d 段 / 最高第 %d 层 → %s，用时 %.1f s", name, before[0], before[1], after, time.monotonic() - t0)

    def _fts_prewrite(self) -> None:
        """写之前（持库锁）：最多每 FTS_PRECHECK_S 查一次，只读结构记录、只做标记。段数到 FTS_SEG_EMERGENCY 或层数到 FTS_LEVEL_HARD 时立即唤起后台线程，
        由它用独立连接 rebuild；前台不在持锁时重建，事务保持最小。偏高的同样交后台。异常段数的增长是「写一条涨两个段」，所以靠写驱动的检查就够，不另起定时器。查不了不影响写。"""
        now_m = time.monotonic()
        if now_m - self._fts_checked < FTS_PRECHECK_S or self.conn.in_transaction:
            return
        self._fts_checked = now_m
        try:
            for name in self._fts_names():
                segs, top = self._fts_shape(name)
                if segs >= FTS_SEG_EMERGENCY or top >= FTS_LEVEL_HARD:
                    log.error("全文索引 %s 已有 %d 段 / 第 %d 层（上限 %d 段 / 64 层），交后台立即重建", name, segs, top, FTS_SEG_LIMIT)
                    self._fts_check = True
                    self._fts_start()
                elif segs >= FTS_SEG_OPTIMIZE or top >= FTS_LEVEL_REBUILD:
                    self._fts_check = True
                    self._fts_start()
        except sqlite3.Error:
            log.warning("写之前的全文索引检查没做成", exc_info=True)
        return None

    def _fts_blame(self, e: BaseException) -> "FtsSegmentFull | None":
        """写失败的是不是全文索引段数顶到上限引起的（SQLITE_FULL 和磁盘满同一个文案）：是就换成 FtsSegmentFull，并让后台马上处理。持库锁。"""
        if not isinstance(e, sqlite3.OperationalError) or isinstance(e, FtsSegmentFull) or "full" not in str(e).lower():
            return None
        try:
            for name in self._fts_names():
                segs, _top = self._fts_shape(name)
                if segs >= FTS_SEG_LIMIT - 10:
                    self._fts_check = True
                    self._fts_start()
                    log.error("写库失败不是磁盘满：全文索引 %s 的段数 %d 已到 FTS5 上限 %d，后台正在重建", name, segs, FTS_SEG_LIMIT)
                    return FtsSegmentFull(f"{e}（全文索引 {name} 的段数 {segs} 到了上限 {FTS_SEG_LIMIT}，不是磁盘满）")
        except sqlite3.Error:
            pass
        return None

    def _fts_tend(self, name: str, purge: bool) -> None:
        """后台处理一张索引，一遍最多一个动作、没有循环：欠账（purge：这张表删过行）或段数 / 层数异常就 rebuild（已删行的词项不留、层数回到 3 以内）；
        重建不了的无内容表 optimize 一次。rebuild 只在必要时持锁，16 秒重建期间事件循环可正常写库。"""
        with self._lock:
            if self.conn.in_transaction:
                raise sqlite3.OperationalError("库正在事务里，稍后再清盘")
            need = self._fts_need(name)
            if purge and need is None:
                need = "rebuild" if self._fts_can_rebuild(name) else "optimize"
            should_rebuild = need == "rebuild"
            should_optimize = need == "optimize"
        
        if should_rebuild:
            self._fts_rebuild_locked(name)
        elif should_optimize:
            with self._lock:
                self.conn.execute("PRAGMA busy_timeout=30000")
                self.conn.execute(f'INSERT INTO "{name}"("{name}") VALUES(\'optimize\')')

    def _fts_names(self) -> list[str]:
        return [r[0] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND sql LIKE 'CREATE VIRTUAL TABLE%USING fts5(%'").fetchall()]

    @staticmethod
    def _fts_owed_of(raw: str | None) -> "set[str] | None":
        """欠账标记的值 →（表名集合，None = 全部表）。只有编号（没有「|」）= 全部表。"""
        if not raw or "|" not in raw:
            return None
        names = {x for x in raw.split("|", 1)[1].split(",") if x}
        return None if "*" in names or not names else names

    def _fts_debt(self, tables: "Iterable[str] | None" = None) -> str:
        """记一笔「这些表里有被删行的词项可能还在索引段里」（tables=None 是全部表）：写持久标记（值是「编号|表名,…」，同一时刻的欠账并集）。套在别人的事务里就并进它一起提交。"""
        with self._fts_guard:
            self._fts_seq += 1
            token = f"{time.time():.6f}-{self._fts_seq}"
            if tables is None or self._fts_owed is None:
                self._fts_owed = None
            else:
                self._fts_owed |= set(tables)
            value = f"{token}|{'*' if self._fts_owed is None else ','.join(sorted(self._fts_owed))}"
            self._fts_again = True
            self._fts_last = time.monotonic()
        self.kv_set(FTS_PENDING_KV, value)
        return value

    def _fts_clear(self, token: str) -> None:
        """只清这一笔（按原值）：清盘过程中又来了新的一笔（值变了）就留着它。"""
        self.kv_del_if(FTS_PENDING_KV, token)

    def fts_owe(self, tables: "Iterable[str] | None" = None) -> None:
        """删了全文索引 / 带全文索引的表里的行（遗忘）：记账（持久标记）并交后台重建这几张表（tables=None 是全部）——不等、不占调用方的时间。
        后台线程等遗忘（fts_hold）结束并安静 FTS_QUIET_S 之后才开始；进程中途退出，下次打开库看到标记接着做。"""
        self._fts_debt(tables)
        self._fts_start()

    def fts_tables_for(self, touched: "Iterable[str]") -> list[str]:
        """删过行的表名 → 要清盘的全文索引表名（外部内容索引跟着它的内容表；索引表自己被删也算）。和全文索引无关的表名忽略；
        已开 secure-delete 的索引删行时就清干净了，不用再重建，不列进来。"""
        names = set(touched)
        with self._lock:
            ddl = {n: self.conn.execute("SELECT sql FROM sqlite_master WHERE name=?", (n,)).fetchone()[0] for n in self._fts_names()}
            secure = {n for n in ddl if self._fts_secure(n)}
        out = []
        for f, sql in ddl.items():
            m = re.search(r"content\s*=\s*'(\w+)'", sql)
            if f not in secure and (f in names or (m and m.group(1) in names)):
                out.append(f)
        return out

    @contextmanager
    def fts_hold(self) -> Iterator[None]:
        """遗忘进行中：后台合并先不动，免得和它抢库锁（离开后再安静一会儿才开始）。可嵌套。"""
        with self._fts_guard:
            self._fts_holds += 1
        try:
            yield
        finally:
            with self._fts_guard:
                self._fts_holds -= 1
                self._fts_last = time.monotonic()

    def _fts_wait_quiet(self) -> bool:
        """等到没有遗忘在进行、且离上一笔账 / 上一次遗忘结束已过 FTS_QUIET_S；库在关就返回 False。"""
        while True:
            with self._fts_guard:
                holds, last = self._fts_holds, self._fts_last
            if self._cold_depth > 0 or self._tx_owner is not None:
                wait = 0.05
            else:
                wait = 0.25 if holds > 0 else last + FTS_QUIET_S - time.monotonic()
            if wait <= 0:
                return True
            if self._fts_stop.wait(min(wait, 0.25)):
                return False

    def set_thread_starter(self, starter: "Callable[[Callable[[], None]], Any] | None") -> None:
        """后台合并线程由上层登记：db 是最底层，不能向上 import 作业账（jobs.bg）。App 装配时传进来 starter(fn)（起一条登记过的守护线程跑 fn），
        没传（脚本、单测里的裸库）就不起后台线程，欠账只留在持久标记里。登记时若已有欠账（开库时看到标记、或遗忘刚记过账），当场补起。"""
        self._fts_starter = starter
        if starter is not None and (self._fts_again or self.kv_get(FTS_PENDING_KV)):
            self._fts_start()

    def _fts_start(self) -> None:
        with self._fts_guard:
            self._fts_again = True
            starter = self._fts_starter
            if self._closed or starter is None or (self._fts_thread is not None and self._fts_thread.is_alive()):
                return
            self._fts_thread = starter(self._fts_run)

    def _fts_run(self) -> None:
        """后台清盘：每一遍读欠账（持久标记 ∪ 内存）→ 逐表处理（欠账的表 / 段数层数异常的表各 rebuild 一次，没有循环）→ 检查点 → 按原值清标记；
        这一遍期间又来了新的一笔就再来一遍。库被别的连接占着（SQLite 忙）就退避重试，退避用完放弃（标记还在，下次打开库接着做）。"""
        failures = 0
        tended: set[str] = set()  # 这笔欠账（同一个 seq）里已经 rebuild 过的表：失败重试不再重做
        tended_seq = -1
        while not self._closed:
            if not self._fts_wait_quiet():
                break
            with self._fts_guard:
                self._fts_again = False
                seq0 = self._fts_seq
                mem = None if self._fts_owed is None else set(self._fts_owed)
            if seq0 != tended_seq:  # 来了新的一笔账：之前重建过的表要为它再重建
                tended, tended_seq = set(), seq0
            raw = self.kv_get(FTS_PENDING_KV)
            disk = self._fts_owed_of(raw) if raw else set()
            owed = None if (mem is None or disk is None) else mem | disk
            check, self._fts_check = self._fts_check, False
            try:
                in_debt = bool(raw or owed is None or owed)
                if in_debt or check:
                    for name in self._fts_names_locked():
                        if name in tended:
                            continue
                        if not self._fts_wait_quiet():
                            break
                        self._fts_tend(name, purge=in_debt and (owed is None or name in owed))
                        tended.add(name)
                        if self._closed:
                            break
                    if self._closed:
                        break
                if in_debt:  # 重建成功就销账，不等检查点：检查点只是把 WAL 里的旧页赶走，失败不能让 rebuild 再来一遍
                    if raw:
                        self._fts_clear(raw)
                    with self._fts_guard:
                        if self._fts_seq == seq0:
                            self._fts_owed = set()
                    tended = set()
                    self._fts_checkpoint_retry()
                failures = 0
            except sqlite3.Error:
                if self._closed:
                    break
                failures += 1
                self._fts_check = self._fts_check or check  # 这遍没做成：下一遍再查
                if failures > 20:
                    log.warning("索引词项清盘一直没做成，放弃本次（标记还在，下次打开库接着做）", exc_info=True)
                    break
                if self._fts_stop.wait(min(10.0, 0.5 * failures)):
                    break
                with self._fts_guard:
                    self._fts_again = True
            with self._fts_guard:
                if not self._fts_again:
                    break
        with self._fts_guard:
            if self._fts_thread is threading.current_thread():
                self._fts_thread = None

    def _fts_checkpoint_retry(self) -> bool:
        """检查点只重试检查点：读连接占着（busy）就退避再试，最多 FTS_CKPT_TRIES 次，退避 1、2、4 s；用完放弃（WAL 会被之后的自动检查点 / 关库时并回），绝不回头重建索引。
        返回是否做成。不抛库错误：检查点做不成不算清盘失败。"""
        for i in range(FTS_CKPT_TRIES):
            try:
                if not self._fts_checkpoint():
                    return True
            except sqlite3.Error:
                pass
            if i + 1 < FTS_CKPT_TRIES and self._fts_stop.wait(float(2**i)):
                return False
        log.warning("索引清盘后的检查点 %d 次都被读连接占着，先放弃（索引已重建并销账，WAL 稍后自动并回）", FTS_CKPT_TRIES)
        return False

    def _fts_checkpoint(self) -> int:
        """合完后把 WAL 里的旧页赶走。用单独的短连接做、不占库锁：大 WAL 的拷贝要几百毫秒，占着库锁的话期间所有写都在 Python 锁上干等（实测探针写等到 0.9 s）；
        SQLite 自己只在收尾（重置 / 截断 WAL）那一下才挡写，且有 busy_timeout 兜底。返回 busy 标志（读连接占着没赶完）。"""
        cx = sqlite3.connect(str(self.path), isolation_level=None, timeout=1)
        try:
            return cx.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        finally:
            cx.close()

    def _fts_names_locked(self) -> list[str]:
        with self._lock:
            return self._fts_names()

    def fts_settle(self, timeout: float = 30.0) -> bool:
        """等后台索引清盘做完（测试和关库前用）；超时返回 False。"""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with self._fts_guard:
                t = self._fts_thread
            if t is None or not t.is_alive():
                return self._fts_starter is not None or not self.kv_get(FTS_PENDING_KV)  # 没人登记起线程：欠账还在就是没清完
            t.join(0.05)
        return False

    def close(self) -> None:
        if self._close_done:
            return
        self._closed = True
        self._fts_stop.set()
        with self._fts_guard:
            t = self._fts_thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(5)  # 后台清盘每步都很短，见 _closed 就停
        self._reader_wait_s = 3.0
        self._close_readers()
        if not self._lock.acquire(timeout=3.0):  # 有写事务占着不放：不强关这条连接（别的线程正在用它）；已提交的在 WAL 里，下次打开自动回放
            log.warning("关库：写锁 3 s 没拿到，跳过 checkpoint 和关闭")
            return
        try:
            t0 = time.monotonic()
            if self.conn.in_transaction:  # 冷初始化事务没走完（构造 / 初始化中途抛错）：先整体回滚，别把半截建表留给下一个进程
                log.warning("关库：冷初始化事务还没提交，整体回滚")
                self._cold_depth = 0
                self.conn.execute("ROLLBACK")
            try:  # 关库前把 WAL 并回主库：下次启动不用回放，-wal 文件也不留；busy_timeout 压到 1 s，读者没走完就留给 SQLite 关连接时的自动收尾
                self.conn.execute("PRAGMA busy_timeout=1000")
                busy, pages, done = self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                log.info("关停步骤 db.checkpoint %d ms（busy=%s，WAL %s 页，已并回 %s 页）", int((time.monotonic() - t0) * 1000), busy, pages, done)
            except sqlite3.Error as e:
                log.warning("关库前 checkpoint 失败（%s）：%s", int((time.monotonic() - t0) * 1000), e)
            self.conn.close()
            if self._lease is not None:
                self._lease.close()
            self._close_done = True
        finally:
            self._lock.release()
