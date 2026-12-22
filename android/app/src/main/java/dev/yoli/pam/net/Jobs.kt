// 长任务进度（Core 事件 job.progress：feed / ideas / browser 分阶段，docs/archive/network-optimization.md §3.2）与动态预取（§3.3）。
// 按 job_id 记每次运行的最新一条，读取按 workflow 取在跑的那条（latestOf）；done / failed 4 s 后收起，5 分钟没更新也收起。连上 / feed.updated(edition_created) 时后台拉 feed.list 放进 feedCache，
// 打开动态页先显示缓存再刷新。由 Graph 持有，进程内一份。
package dev.yoli.pam.net

import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.longOrNull

data class JobProgress(
    val jobId: String, val workflow: String, val stage: String, val label: String,
    val done: Int, val total: Int, val etaMs: Long?, val status: String, val error: String?, val at: Long,
)

class Jobs(private val client: CoreClient, private val scope: CoroutineScope, private val cache: ViewCache? = null) {
    private val _jobs = MutableStateFlow<Map<String, JobProgress>>(emptyMap())
    val jobs: StateFlow<Map<String, JobProgress>> = _jobs

    /** 预取的 feed.list 回包（editions + days）；FeedScreen 首帧用它 */
    @Volatile var feedCache: JsonObject? = null

    companion object {
        const val LISTS_DELAY_MS = 3_000L
        const val LISTS_MIN_MS = 180_000L

        /** 某个 workflow 下要显示的那一条：在跑的优先，其次最近更新的；没有返回 null */
        fun latestOf(all: Map<String, JobProgress>, workflow: String): JobProgress? =
            all.values.filter { it.workflow == workflow }.maxWithOrNull(compareBy<JobProgress>({ it.status == "running" }, { it.at }))
    }

    fun start() {
        scope.launch {
            client.events.collect { e ->
                when (e.event) {
                    "job.progress" -> onProgress(e.payload)
                    "feed.updated" -> if (e.payload.str("change") == "edition_created") prefetch()
                }
            }
        }
        scope.launch {
            client.state.collect { if (it is ConnState.Connected) { _jobs.value = emptyMap(); prefetch(); prefetchLists() } }
        }
        scope.launch {
            while (true) {
                delay(30_000)
                val now = System.currentTimeMillis()
                _jobs.update { m -> m.filterValues { now - it.at < 300_000 } }
            }
        }
    }

    fun prefetch() {
        scope.launch {
            runCatching { client.request("feed.list", waitConnectedMs = 2_000) }.onSuccess { r ->
                feedCache = r
            }
        }
    }

    private var listsAt = 0L

    /** 目标页的三份列表（目标 / 项目 / 任务 / 系统目标）连上后在后台拉好放进首屏缓存：没进过目标页的新装机也不用骨架屏等，进过的下次先画旧的再换新的。
     *  等 3 秒再拉，让聊天首屏的请求先走；3 分钟内连上多次只拉一次（网络抖时一分钟连几次，不重复拉大列表）；拉失败静默，下次连上再来 */
    fun prefetchLists() {
        val c = cache ?: return
        val now = System.currentTimeMillis()
        if (now - listsAt < LISTS_MIN_MS) return
        listsAt = now
        scope.launch {
            delay(LISTS_DELAY_MS)
            val goals = runCatching { client.request("goals.list", GoalPages.params(), waitConnectedMs = 2_000) }.getOrNull()
            if (goals == null) { listsAt = 0; return@launch }
            c.put(ViewCache.GOALS_P1, goals.objs("goals").toJsonArray())
            c.put(ViewCache.GOAL_GROUPS, goals.objs("groups").toJsonArray())
            runCatching { client.request("tasks.list", waitConnectedMs = 2_000) }.getOrNull()?.let { c.put(ViewCache.TASKS, it.objs("tasks").toJsonArray()) }
            runCatching { client.request("goals.list", GoalPages.params(mapOf("source" to "system")), waitConnectedMs = 2_000) }.getOrNull()?.let { c.put(ViewCache.GOALS_SYSTEM, it.objs("goals").toJsonArray()) }
        }
    }

    private fun List<JsonObject>.toJsonArray() = kotlinx.serialization.json.JsonArray(this).toString()

    private fun onProgress(p: JsonObject) {
        val wf = p.str("workflow") ?: return
        val num = { k: String -> (p[k] as? JsonPrimitive)?.longOrNull }
        val j = JobProgress(
            jobId = p.str("job_id") ?: "", workflow = wf, stage = p.str("stage") ?: "", label = p.str("label") ?: p.str("stage") ?: "",
            done = num("done")?.toInt() ?: 0, total = num("total")?.toInt() ?: 0, etaMs = num("eta_ms"),
            status = p.str("status") ?: "running", error = p.str("error"), at = System.currentTimeMillis(),
        )
        // 按 job_id 存：同一 workflow 两次并发时各记各的，进度条不会被另一次覆盖得倒退
        val key = j.jobId.ifBlank { wf }
        _jobs.update { it + (key to j) }
        if (j.status != "running") scope.launch {
            delay(4_000)
            _jobs.update { m -> if (m[key]?.status != "running") m - key else m }
        }
    }
}
