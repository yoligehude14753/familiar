// 运行中心的「正在停止」（CONTRACT runs.stop 的 executing）：定时任务的取消分两步 —— 取消已经持久提交，执行体还在退出（取消 ≠ 退出）。
// Core 在回执里给 {status:"cancelled", run_id, executing:true}，那一行就一直写「正在停止」，直到收到 run_finished
// （tasks.updated change=run_finished，带 job_id / run_id）或者下次拉取时那一行已经不在了（执行体退出，登记表收工）。
// executing:false / 老 Core 没有这个字段 = 已经停了，照原来的做法立刻刷新。
// 纯逻辑，单测直接喂回执和行状态。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.JsonObject

object RunStop {
    /** 登记表之外的终态词（万一哪天行留在列表里）：这些不再写「正在停止」 */
    val DONE = setOf("succeeded", "failed", "cancelled", "canceled", "expired", "merged", "done")

    /** runs.stop 的回执 → 还在退出的那次运行的 run_id；已经退出（executing=false）→ null。
     *  没带 executing（老 Core）：留着等 run_finished / 下次拉取（同 web lib/jobs stopStillRunning，不清得比数据早） */
    fun executing(o: JsonObject): String? {
        val rid = o.str("run_id")?.takeIf { it.isNotBlank() } ?: return null
        if (o.str("status") != "cancelled") return null
        return rid.takeIf { o.bool("executing") != false }
    }

    /** 刚点完停止：把这一行记成「正在停止」（jobId → 这次运行的 run_id） */
    fun mark(stopping: Map<String, String>, jobId: String, runId: String?): Map<String, String> =
        if (jobId.isBlank() || runId == null) stopping else stopping + (jobId to runId)

    /** 收到 run_finished：job_id 或 run_id 对得上就收掉（Core 的 run_id 是这次运行自己的编号，job_id 是那一行） */
    fun finished(stopping: Map<String, String>, jobId: String?, runId: String?): Map<String, String> =
        stopping.filter { (jid, rid) ->
            !((!jobId.isNullOrBlank() && jid == jobId) || (!runId.isNullOrBlank() && rid == runId))
        }

    /** 下一次拉取（runs.status）：行没了（执行体退出、登记表收工）或者已经是终态 → 不再写「正在停止」 */
    fun prune(stopping: Map<String, String>, rows: List<JobRow>): Map<String, String> {
        val live = rows.associateBy { it.jobId }
        return stopping.filter { (jid, _) -> live[jid]?.let { it.state !in DONE } == true }
    }

    /** 那一行的小字：正在停止时只写「正在停止」（原来的状态词 / 为什么在等都不再成立）；否则照旧用 Core 写好的那一句 */
    fun note(r: JobRow, stopping: Boolean): Pair<Int?, String?> =
        if (stopping) R.string.lp_stopping to null else null to r.note
}
