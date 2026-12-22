# 任务状态统一词表与各业务表的映射（M44；plan/tasks/M44.md 第 4 节「统一词表」）。
# 「运行」只有一个状态机——登记表（jobs/registry.py）的 13 个词：
#   在办  queued / starting / running / parked / waiting_compute / paused / awaiting_user / orphaned
#   终态  succeeded / failed / cancelled / expired / merged   （failed / cancelled / expired 必须带原因）
# 规则：① 业务表里表示「这件事运行到哪了」的列（下面 TABLES）只许写这 13 个词；业务阶段（手机任务做到哪一屏、工作流步骤的第几步……）另用别的列，不混进来。
#       ② failed / cancelled / expired 带结构化原因（reason_code 列；旧行没有就读 error / reason 文字）。
#       ③ 要新增词：先改 registry.py 和这张表，不许在业务表里自己发明（core/tests/test_status_vocab.py 按语法树扫描拦着）。
# 本文件是纯数据：`OLD_TO_NEW` 就是「第 0 步清点」的结果；一次性历史行迁移是 db.py `_migrate` 里的静态语句（按表属主的规矩不拼表名），用例逐个旧词核对两边一致。
from __future__ import annotations


# 不 import registry（registry → db，db 要在打开库时调 migrate_rows，会成环）；两边的一致性由 test_status_vocab 守着。
class R:  # 词的名字（同 registry.py）
    QUEUED, STARTING, RUNNING, PARKED, WAITING_COMPUTE, PAUSED, AWAITING_USER, ORPHANED = (
        "queued", "starting", "running", "parked", "waiting_compute", "paused", "awaiting_user", "orphaned")
    SUCCEEDED, FAILED, CANCELLED, EXPIRED, MERGED = "succeeded", "failed", "cancelled", "expired", "merged"


WORDS: frozenset[str] = frozenset({R.QUEUED, R.STARTING, R.RUNNING, R.PARKED, R.WAITING_COMPUTE, R.PAUSED, R.AWAITING_USER, R.ORPHANED,
                                   R.SUCCEEDED, R.FAILED, R.CANCELLED, R.EXPIRED, R.MERGED})

# 表 → 状态列名。每一张都是「运行状态」：值只许是 WORDS。
TABLES: dict[str, str] = {
    "task_runs": "status",          # 定时运行（tasks.py）
    "goal_loop_runs": "status",     # 目标一圈（loops.py）
    "subagents": "status",          # 子任务（subagents.py）
    "wf_runs": "status",            # 工作流运行（workflows/）
    "wf_steps": "status",           # 工作流步骤
    "workflow_runs": "status",      # 整理管线运行（pipeline.py；表保留，只收敛状态词）
    "workflow_steps": "status",     # 整理管线步骤
    "proactive_triggers": "status",  # 主动触发
    "proactive_work": "status",     # 主动工单（M31 已用这套词）
    "phone_runs": "status",         # 手机任务账（模型那一半；做到第几步另有 step 列）
    "bg_procs": "status",           # 后台命令（进程那本账）
    "hybrid_inputs": "status",      # 桌面混合执行：输入队列（不删，状态照同一张表）
    "hybrid_turns": "state",        # 桌面混合执行：回合
}

# 暂缓模块（会话协作单元，用户 11-17 14:56）：里面写 status 的地方不纳入，按文件白名单；只许变短，不许加。
DEFERRED_FILES: tuple[str, ...] = ("bots/", "groups/", "comm.py")

# 已经改成只写统一词的表（M44 按表分步收敛；迁移和静态用例只管这些）。收敛完成时 = TABLES 全部。
CONVERTED: set[str] = set(TABLES)  # M44-c 收敛完剩下的表：现在每张表都只写统一词

# (表, 旧词) → (新词, reason_code)。reason_code 空串 = 不需要（终态里 failed / cancelled / expired 一定有）。
# 不在这里的词 = 已经是统一词（running / succeeded / failed / cancelled / paused …），原样不动。
OLD_TO_NEW: dict[tuple[str, str], tuple[str, str]] = {
    # 主动工单（M31 已把执行器的词并进来：done → succeeded；skipped = 判断后决定不做 → 取消的一种）
    ("proactive_work", "done"): (R.SUCCEEDED, ""),
    ("proactive_work", "skipped"): (R.CANCELLED, "skipped"),
    # 定时运行：超时是失败的一种原因；「无事可报」是做完了、只是没有要发的东西
    ("task_runs", "timeout"): (R.FAILED, "timeout"),
    ("task_runs", "nothing_to_do"): (R.SUCCEEDED, "nothing_to_do"),
    # 目标一圈：partial = 步数 / 时间用完、状态已存、下一圈接着做——这一圈是做完了，「没做完」是业务（goals 自己记）
    ("goal_loop_runs", "partial"): (R.SUCCEEDED, "partial"),
    ("goal_loop_runs", "quiet"): (R.SUCCEEDED, "quiet"),  # 查过了、没有新东西：做完了，只是没有要发的东西
    ("goal_loop_runs", "timeout"): (R.FAILED, "timeout"),
    # 子任务：失联 = 进程已退出、没人交回结果
    ("subagents", "lost"): (R.FAILED, "lost"),
    # 工作流（工作流模块）
    ("wf_runs", "pending"): (R.QUEUED, ""),
    ("wf_runs", "done"): (R.SUCCEEDED, ""),
    ("wf_runs", "stopped"): (R.CANCELLED, "stopped"),
    ("wf_steps", "pending"): (R.QUEUED, ""),
    ("wf_steps", "done"): (R.SUCCEEDED, ""),
    ("wf_steps", "stopped"): (R.CANCELLED, "stopped"),
    # 整理管线：步骤记的是「这一步怎么样」，ok = 做完
    ("workflow_steps", "ok"): (R.SUCCEEDED, ""),
    ("workflow_steps", "no_change"): (R.SUCCEEDED, "no_change"),
    ("workflow_steps", "retry_fallback"): (R.FAILED, "retry_fallback"),  # 这一次没交对、换回退模型重做：这一行记的是被放弃的那次
    # 后台命令（进程那本账）
    ("bg_procs", "finished"): (R.SUCCEEDED, ""),
    ("bg_procs", "killed"): (R.FAILED, "killed"),
    ("bg_procs", "interrupted"): (R.FAILED, "interrupted"),
    # 手机任务账（finished 要看 outcome 才知道落在哪个词：见 phone_finished）
    ("phone_runs", "interrupted"): (R.FAILED, "interrupted"),
    # 桌面混合执行（hybrid_inputs 的 pending / running / delivered / dropped；hybrid_turns 的 running / done / interrupted）
    ("hybrid_inputs", "pending"): (R.QUEUED, ""),
    ("hybrid_inputs", "delivered"): (R.SUCCEEDED, ""),
    ("hybrid_inputs", "dropped"): (R.CANCELLED, "dropped"),
    ("hybrid_turns", "done"): (R.SUCCEEDED, ""),
    ("hybrid_turns", "interrupted"): (R.FAILED, "interrupted"),
    # 主动触发：new = 等判断（排队）；quiet = 判断后决定不出声（取消的一种，不新增词）；done = 做完；queued = 已交给工单（跟着工单的词）
    ("proactive_triggers", "new"): (R.QUEUED, ""),
    ("proactive_triggers", "quiet"): (R.CANCELLED, "quiet"),
    ("proactive_triggers", "done"): (R.SUCCEEDED, ""),
}


# 不在 OLD_TO_NEW 里、但同样已经没人写的旧词（棘轮 ops/ci/ratchet_stale_status.py 用；迁移不读这里）。
OLD_EXTRA: dict[str, frozenset[str]] = {
    "phone_runs": frozenset({"finished"}),  # 见 phone_finished：按 outcome 落到 succeeded / cancelled / failed
}
# 已退役、哪里都不该再出现的状态值字面量 → 现在的词。工作流启动结果 / 运行行的「等确认」是 queued（带 approval_id）。
RETIRED_ANYWHERE: dict[str, str] = {"pending_approval": "queued"}
# 端上要查的旧词：只属于运行状态表、别处没有别的含义的那几个（done / ok / pending / stopped 到处都有别的用法，端上不按词扫）。
CLIENT_OLD: tuple[str, ...] = ("lost", "timeout", "nothing_to_do", "quiet", "retry_fallback", "killed", "no_change", "dropped")


def convert(table: str, word: str) -> tuple[str, str]:
    """旧词 → (统一词, reason_code)。已经是统一词的原样返回、reason_code 为空。"""
    return OLD_TO_NEW.get((table, word), (word, ""))


def phone_finished(outcome: str | None) -> tuple[str, str]:
    """手机任务账里旧词 finished 的去向（结局词在 outcome 列）：做成 → succeeded；被停下 → cancelled + stopped；其余（没做成、结果不明、没批准……）→ failed + 结局词本身。"""
    oc = str(outcome or "").strip()
    if oc == "done":
        return R.SUCCEEDED, ""
    if oc == "stopped":
        return R.CANCELLED, "stopped"
    return R.FAILED, oc or "failed"
