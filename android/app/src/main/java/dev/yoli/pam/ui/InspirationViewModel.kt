package dev.yoli.pam.ui

import android.content.Context
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import dev.yoli.pam.Graph
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.InspirationApi
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.net.inspirationAdded
import dev.yoli.pam.net.inspirationEnabled
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject
import java.util.UUID

class InspirationViewModel(private val graph: Graph) : ViewModel() {
    private val api = InspirationApi(graph.client)
    private val prefs = graph.app.getSharedPreferences("inspiration_runs", Context.MODE_PRIVATE)
    private fun key(id: String): String {
        val session = graph.store.session()
        return "${session?.corePub?.ifBlank { session.coreUrl }}:${session?.ownerId}:$id"
    }
    var entries by mutableStateOf<List<JsonObject>>(emptyList()); private set
    var loading by mutableStateOf(false); private set
    var error by mutableStateOf<String?>(null); private set
    var notice by mutableStateOf<String?>(null); private set
    var detailId by mutableStateOf<String?>(null); private set
    var detail by mutableStateOf<JsonObject?>(null); private set
    var preparation by mutableStateOf<JsonObject?>(null); private set
    var userReadiness by mutableStateOf<JsonObject?>(null); private set
    val materials = mutableStateMapOf<String, String>()
    var run by mutableStateOf<JsonObject?>(null); private set
    val busy = mutableStateMapOf<String, Boolean>()
    /** 必须在 init 之前声明：init 里收集连接状态，已连上时同步调 reload()，reload 读 gate；声明在后会是 null（0.4.0.1 冷启动崩溃）。
     *  顺序由 InitOrderTest 把关 */
    private val gate = ActionGate()
    /** 详情页「运行演示」只在 actions.run_demo 为 true 且就绪检查通过时出现；null = 还没查到 */
    var demoReady by mutableStateOf<Boolean?>(null); private set

    /** Core http 根（无尾斜杠）：资产路径拼成可直接 GET 的 URL；没登录时 null，卡片不出媒体 */
    private fun base(): String? = graph.store.session()?.coreUrl?.let { dev.yoli.pam.net.AuthApi.httpBase(it) }?.trimEnd('/')
    /** 卡片：intro / description / media.icon 等由 Core 给，这里只做解析和资产 URL 拼接 */
    val cards: List<InspirationCard> get() { val b = base(); return entries.map { it.toInspirationCard(b) } }
    /** 当前详情的卡片：优先 inspiration.get 的 entry（带顶层 prerequisites），没回来前用列表里那一项 */
    val detailCard: InspirationCard? get() {
        val id = detailId ?: return null
        val b = base()
        val got = detail?.obj("entry")?.toInspirationCard(b, detail?.objs("prerequisites").orEmpty())
        return got ?: entries.firstOrNull { it.str("id") == id }?.toInspirationCard(b)
    }

    init {
        viewModelScope.launch {
            graph.client.state.collect { if (it is ConnState.Connected) { reload(); detailId?.let(::open) } }
        }
        viewModelScope.launch {
            graph.client.events.collect { e ->
                when (e.event) {
                    "inspiration.updated" -> { reload(); detailId?.let(::open) }
                    "inspiration.run_updated" -> if (e.payload.str("catalog_id") == detailId) refreshRun(e.payload.str("run_id"))
                }
            }
        }
    }

    fun clearNotice() { notice = null }
    fun closeDetail() { detailId = null; detail = null; preparation = null; run = null; demoReady = null }
    /** coalesce = 读类动作：在途时又来请求（事件说数据变了）不丢，在途那次结束后补跑一次；写类动作在途时重复点直接忽略 */
    private fun action(name: String, coalesce: Boolean = false, block: suspend () -> Unit) {
        if (!gate.begin(name, coalesce)) return
        busy[name] = true
        viewModelScope.launch {
            try {
                do {
                    try { block() } catch (e: CancellationException) { throw e }
                    catch (e: Exception) { notice = inspirationError(e) }
                } while (gate.end(name))
            } finally { busy.remove(name) }
        }
    }

    fun reload() {
        if (!ModuleStore.state.value.inspirationOn || !gate.begin(RELOAD, coalesce = true)) return
        loading = true
        viewModelScope.launch {
            try {
                do {
                    try { entries = api.list(); error = null }
                    catch (e: CancellationException) { throw e }
                    catch (e: Exception) { error = inspirationError(e) }
                } while (gate.end(RELOAD))
            } finally { loading = false }
        }
    }

    fun open(id: String) {
        if (!ModuleStore.state.value.inspirationOn) return
        if (detailId != id) { detail = null; preparation = null; run = null; userReadiness = null; demoReady = null; materials.clear() }
        detailId = id
        action("demo-readiness:$id", coalesce = true) {
            val ready = api.readiness(id).bool("ready") == true
            if (detailId == id) demoReady = ready
        }
        action("get:$id", coalesce = true) {
            val result = api.get(id)
            if (detailId == id) {
                detail = result
                val previous = prefs.getString("run:${key(id)}", null)
                val recent = result.objs("runs").maxByOrNull { it.str("updated_at")?.toLongOrNull() ?: 0L }
                val rid = recent?.str("run_id") ?: previous
                if (rid != null) refreshRun(rid)
            }
        }
    }

    fun add(id: String) = action("adoption:$id") { api.add(id); reload(); if (detailId == id) open(id) }
    /** 「直接用」（列表卡片和详情页）：发消息时 Core 只认已添加且启用的灵感，没添加先添加、停用了先启用，成功后交给 onReady 开旁聊发出第一条 */
    fun useInChat(id: String, onReady: (name: String) -> Unit) = action("adoption:$id") {
        val entry = entries.firstOrNull { it.str("id") == id } ?: detail?.obj("entry")
        if (entry == null || !entry.inspirationAdded()) api.add(id)
        else if (!entry.inspirationEnabled()) api.enabled(id, true)
        onReady(entry?.str("name")?.takeIf { it.isNotBlank() && it != id } ?: dev.yoli.pam.tr(dev.yoli.pam.R.string.insp_title))
        reload()
    }
    /** 「移除」：可再添加，不弹确认；下架的移除后详情没了，回列表 */
    fun remove(id: String, delisted: Boolean) = action("adoption:$id") {
        val kept = api.remove(id).bool("kept_files") == true
        notice = dev.yoli.pam.tr(if (kept) dev.yoli.pam.R.string.insp_removed_kept else dev.yoli.pam.R.string.insp_removed)
        reload()
        if (detailId == id) { if (delisted) closeDetail() else open(id) }
    }
    fun enable(id: String, enabled: Boolean) = action("adoption:$id") { api.enabled(id, enabled); reload(); if (detailId == id) open(id) }
    /** 点「运行演示」就是同意：材料就绪直接开始，不再弹确认框；没就绪才把缺项交给界面显示（preparation） */
    fun prepare(id: String) = action("prepare:$id") {
        val result = api.prepare(id)
        if (result.obj("readiness")?.bool("ready") == true) start(id)
        else if (detailId == id) preparation = result
    }
    fun checkUser(id: String, uploaded: Map<String, String>) = action("readiness:$id") {
        val bindings = kotlinx.serialization.json.buildJsonObject { uploaded.forEach { (name, value) -> put(name, kotlinx.serialization.json.JsonPrimitive(value)) } }
        val result = api.readiness(id, "user", bindings)
        if (detailId == id) { materials.clear(); materials.putAll(uploaded); userReadiness = result }
    }
    fun clearPreparation() { preparation = null }

    private suspend fun start(id: String) {
        val prefKey = "request:${key(id)}"
        // Keep the same key after a lost response; only an explicit new attempt replaces it.
        val requestId = prefs.getString(prefKey, null) ?: UUID.randomUUID().toString().also {
            check(prefs.edit().putString(prefKey, it).commit())
        }
        val result = api.run(id, requestId)
        result.str("run_id")?.let { prefs.edit().putString("run:${key(id)}", it).apply() }
        if (detailId == id) { run = result; preparation = null }
    }

    fun newAttempt(id: String) {
        prefs.edit().remove("request:${key(id)}").remove("run:${key(id)}").apply()
        run = null
        prepare(id)
    }

    fun refreshRun(runId: String? = run?.str("run_id")) {
        val rid = runId ?: return
        action("refresh:$rid", coalesce = true) {
            val result = api.runGet(rid)
            if (result.str("catalog_id") == detailId) run = result
        }
    }

    fun cancel() {
        val sid = run?.str("session_id") ?: return
        action("cancel:$sid") { api.cancel(sid); refreshRun() }
    }
}

private const val RELOAD = "reload"

/**
 * 同名动作的在途账（InspirationViewModel.action / reload 用）。读类动作在途时又来了一次请求，多半是事件在说「数据刚变了」：
 * 在途那次读到的可能是变之前的，直接丢掉会让详情页的运行卡 / 列表停在旧状态直到下一个事件，所以记下「要补跑」，等它结束再跑一次。
 */
internal class ActionGate {
    private val running = mutableSetOf<String>()
    private val again = mutableSetOf<String>()
    /** true = 可以开跑；false = 已有在途（coalesce 时记下补跑） */
    fun begin(name: String, coalesce: Boolean): Boolean {
        if (name !in running) { running += name; return true }
        if (coalesce) again += name
        return false
    }
    /** 一次跑完：true = 期间又来过请求，要再跑一次（仍占着名字）；false = 释放 */
    fun end(name: String): Boolean {
        if (again.remove(name)) return true
        running -= name
        return false
    }
}

internal fun inspirationError(error: Throwable): String = when ((error as? RpcException)?.code) {
    "module_disabled" -> dev.yoli.pam.tr(dev.yoli.pam.R.string.insp_err_disabled)
    "not_found" -> dev.yoli.pam.tr(dev.yoli.pam.R.string.insp_err_not_found)
    "package_invalid", "package_conflict" -> dev.yoli.pam.tr(dev.yoli.pam.R.string.insp_err_package)
    "idempotency_conflict" -> dev.yoli.pam.tr(dev.yoli.pam.R.string.insp_err_idempotency)
    else -> dev.yoli.pam.tr(dev.yoli.pam.R.string.insp_err_generic)
}
