// 多 Bot 与群聊的状态（collab.md §3.2–3.7）：模块开关、Bot 列表、群列表、群里谁在输入；各页面经 LocalBots 取同一份。
// 开关只看功能模块表（ModuleStore，界面里用 LocalModules.current.isOn）；开着才拉 bots.list / groups.list。
// 连上时、模块表变了、收到 bots.updated / groups.updated / sessions.updated 时重拉。合并显示（抽屉一个「Bot 与群聊」区）是本机偏好，开关在开发者选项 › 功能模块。
package dev.yoli.pam.ui

import android.content.Context
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import dev.yoli.pam.Graph
import dev.yoli.pam.R
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject

data class BotsState(
    val flags: ModuleFlags = ModuleFlags(),
    val bots: List<Bot> = emptyList(),
    val archivedBots: List<Bot> = emptyList(),
    val groups: List<BotGroup> = emptyList(),
    val loaded: Boolean = false,
    /** group_id -> 正在输入的 bot_id（groups.typing 整份替换） */
    val typing: Map<String, List<String>> = emptyMap(),
    val merged: Boolean = false,
) {
    val mainBot get() = bots.firstOrNull { it.isMain }
    val otherBots get() = bots.filter { !it.isMain && !it.archived }
    fun groupBySession(sid: String?) = sid?.let { s -> groups.firstOrNull { it.sessionId == s } }
    fun botBySession(sid: String?) = sid?.let { s -> bots.firstOrNull { it.sessionId == s && !it.isMain } }
    fun bot(id: String?) = id?.let { i -> bots.firstOrNull { it.id == i } ?: archivedBots.firstOrNull { it.id == i } }
}

val LocalBots = androidx.compose.runtime.staticCompositionLocalOf<BotsViewModel?> { null }

class BotsViewModel(private val g: Graph) : ViewModel() {
    private val prefs = g.app.getSharedPreferences("bots", Context.MODE_PRIVATE)
    private val _s = MutableStateFlow(BotsState(merged = prefs.getBoolean(KEY_MERGED, false)))
    val state: StateFlow<BotsState> = _s
    private var reload: Job? = null
    private val loadToken = LatestToken() // 必须在 init 之前：init 里 collect 已连接时同步走到 load()
    private val lang get() = tr(R.string.lang_code).ifBlank { "zh" }

    init {
        viewModelScope.launch {
            g.client.state.collect { if (it is ConnState.Connected) refresh() }
        }
        viewModelScope.launch { ModuleStore.state.collect { refresh() } }
        viewModelScope.launch {
            g.client.events.collect { ev ->
                when (ev.event) {
                    "bots.updated", "groups.updated", "sessions.updated" -> {
                        // sessions.updated：群会话有新消息时 snippet / 未读跟着变（群不进 sessions.list）
                        if (ev.event == "sessions.updated" && _s.value.groups.none { it.sessionId == ev.payload.str("session_id") }) return@collect
                        reload?.cancel(); reload = viewModelScope.launch { delay(300); refresh() }
                    }
                    "groups.typing" -> {
                        val gid = ev.payload.str("group_id") ?: return@collect
                        val ids = (ev.payload["bot_ids"] as? kotlinx.serialization.json.JsonArray)?.mapNotNull { (it as? kotlinx.serialization.json.JsonPrimitive)?.content } ?: emptyList()
                        _s.update { it.copy(typing = it.typing + (gid to ids)) }
                    }
                }
            }
        }
    }

    fun setMerged(on: Boolean) { prefs.edit().putBoolean(KEY_MERGED, on).apply(); _s.update { it.copy(merged = on) } }

    /** 群聊用量提示（§3.6）：第一次进群显示，关掉后这台设备不再显示 */
    fun usageNoticeSeen() = prefs.getBoolean(KEY_USAGE, false)
    fun dismissUsageNotice() = prefs.edit().putBoolean(KEY_USAGE, true).apply()

    private suspend fun ok(method: String, p: JsonObject = jsonOf()): JsonObject? =
        runCatching { g.client.request(method, p, timeoutMs = 15_000) }.getOrNull()

    /** 模块表（hello_ok.modules / modules.updated）：groups 依赖 bots，Core 已把依赖算进 enabled */
    private fun flags(): ModuleFlags { val m = ModuleStore.state.value; return ModuleFlags(bots = m.isOn("bots"), groups = m.isOn("groups"), known = m.known) } // 表未知：不请求、入口先不显示（BotsLogic ModuleFlags.known）

    fun refresh() { viewModelScope.launch { load() } }

    suspend fun load() {
        val t = loadToken.next() // 并发重拉（事件 + 连上 + 模块表变）时先发的后回来，不能盖掉后发的新数据
        val f = flags()
        val bots = if (f.bots) ok("bots.list", jsonOf("include_archived" to true))?.let(BotsLogic::parseBots) else null
        val groups = if (f.groups) ok("groups.list")?.let { BotsLogic.parseGroups(it, lang) } else null
        if (!loadToken.isCurrent(t)) return
        _s.update { st ->
            st.copy(flags = f, loaded = true,
                bots = if (f.bots) bots?.filter { !it.archived } ?: st.bots else emptyList(),
                archivedBots = if (f.bots) bots?.filter { it.archived } ?: st.archivedBots else emptyList(),
                groups = if (f.groups) groups ?: st.groups else emptyList())
        }
    }

    /** 失败抛 RpcException，调用方按 code 出文案 */
    suspend fun call(method: String, p: JsonObject, timeoutMs: Long = 20_000): JsonObject {
        val r = g.client.request(method, p, timeoutMs = timeoutMs)
        load()
        return r
    }

    suspend fun createBot(name: String, purpose: String, label: String = ""): Bot? =
        call("bots.create", jsonOf("name" to name.trim(), "purpose" to purpose.trim(), "label" to label.trim())).obj("bot")?.let(BotsLogic::parseBot)

    suspend fun updateBot(id: String, fields: Map<String, Any?>): Bot? =
        call("bots.update", jsonOf("bot_id" to id, *fields.entries.map { it.key to it.value }.toTypedArray())).obj("bot")?.let(BotsLogic::parseBot)

    suspend fun archiveBot(id: String, archive: Boolean) { call(if (archive) "bots.archive" else "bots.unarchive", jsonOf("bot_id" to id)) }

    /** groups.create：timeoutMs 内没回音按「不确定」处理（RpcException timeout） */
    suspend fun createGroup(name: String, picked: List<Recipient>): BotGroup? {
        val (ids, news) = BotsLogic.createParams(name, picked)
        val r = call("groups.create", jsonOf("name" to name.trim(), "member_bot_ids" to ids,
            "new_bots" to kotlinx.serialization.json.JsonArray(news.map { jsonOf("name" to it) })), timeoutMs = 30_000)
        return r.obj("group")?.let { BotsLogic.parseGroup(it, lang) }
    }

    suspend fun groupCall(method: String, gid: String, extra: Map<String, Any?> = emptyMap()): BotGroup? =
        call(method, jsonOf("group_id" to gid, *extra.entries.map { it.key to it.value }.toTypedArray())).obj("group")?.let { BotsLogic.parseGroup(it, lang) }

    companion object {
        private const val KEY_MERGED = "merged"
        private const val KEY_USAGE = "group_usage_dismissed"
    }
}
