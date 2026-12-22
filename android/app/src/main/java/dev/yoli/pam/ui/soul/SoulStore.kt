// soul 形象的状态源（B:soul-avatar §5.1）：订阅 CoreClient 的 soul.state、delta.*（旧 Core 兼容）、design.updated；
// 连上后拉 soul.get（快照）、core.status（features.soul_state）、design.policy.get（avatar 参数）。按会话存槽，一次性动作和 emoji 作为 cue 发出。
// 输入框的本地 listening 由 ChatViewModel.typing / typingStop 报进来。reason 只留内存里最近 events.reason_log 条。
package dev.yoli.pam.ui.soul

import android.content.Context
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.CoreClient
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject

/** 开发者选项的形象状态记录（和 web store.ReasonLog 同字段） */
data class ReasonLog(val at: Long, val sessionId: String, val mood: String, val action: String?, val emoji: String?, val source: String?, val reason: String?)
data class Cue(val sid: String, val action: String?, val emoji: String?, val ttlMs: Long)
/** online：已连上；unavailable：真正连不上（E8 静帧变淡），连接中、重连中、退避等待两者都是 false */
data class SoulSnapshot(val slots: Map<String, Slot> = emptyMap(), val online: Boolean = false, val unavailable: Boolean = false, val typing: Map<String, Long> = emptyMap(), val ver: Long = 0)

object SoulStore {
    const val MAIN = "main"
    @Volatile var policy: SoulPolicy = SoulPolicy(JsonObject(emptyMap())); private set
    internal var bundled: SoulPolicy? = null; private set
    private val _state = MutableStateFlow(SoulSnapshot())
    val state: StateFlow<SoulSnapshot> = _state
    private val _cues = MutableSharedFlow<Cue>(extraBufferCapacity = 16)
    val cues: SharedFlow<Cue> = _cues
    private val _policyVer = MutableStateFlow(0)
    val policyVer: StateFlow<Int> = _policyVer
    val reasonLog = ArrayDeque<ReasonLog>()
    private var mainId: String? = null
    private var engine = false
    private var helloSeq = 0L
    @Volatile private var connAt = 0L       // 这次连接 hello_ok 的时间：soul.get 快照回来时，之后到的实时事件优先
    @Volatile private var helloSoul = false  // 这次连接的 hello_ok 已带快照：onConnected 不再拉 soul.get
    private var skew: Long? = null
    private var bound: CoreClient? = null
    private var scope: CoroutineScope? = null

    /** 形象 policy 是否已知：读到本机缓存、服务端返回过 values、或旧 Core 明确不支持 design.policy.get（用打包值）；网络失败不算 */
    @Volatile var policyKnown: Boolean = false; private set
    const val CACHE_KEY = "avatar_policy"
    private var kv: dev.yoli.pam.ui.PlainKv? = null

    fun loadBundled(ctx: Context) {
        if (bundled != null) return
        bundled = runCatching { SoulPolicy.parse(ctx.assets.open("soul_avatar.json").bufferedReader().use { it.readText() }) }.getOrElse { SoulPolicy(JsonObject(emptyMap())) }
        if (!policyKnown) policy = bundled!!
        _policyVer.value++
    }

    /** App 启动同步调（首帧前）：打包默认值 + 本机缓存的服务端 values 合并 */
    fun loadCached(ctx: Context) {
        loadBundled(ctx)
        loadCachedFrom(dev.yoli.pam.ui.PlainKv.of(ctx))
    }

    /** 纯逻辑部分（测试注入 PlainKv）：有缓存就合并并记为已知 */
    fun loadCachedFrom(store: dev.yoli.pam.ui.PlainKv) {
        kv = store
        val raw = runCatching { store.get(CACHE_KEY) }.getOrNull() ?: return
        val v = runCatching { kotlinx.serialization.json.Json.parseToJsonElement(raw) as? JsonObject }.getOrNull() ?: return
        policy = (bundled ?: SoulPolicy(JsonObject(emptyMap()))).merged(v)
        policyKnown = true
        _policyVer.value++
    }

    /** 服务端 design.policy.get 的 values 到了：覆盖缓存并热切换 */
    fun applyServer(v: JsonObject) {
        policy = (bundled ?: SoulPolicy(JsonObject(emptyMap()))).merged(v)
        policyKnown = true
        runCatching { kv?.put(CACHE_KEY, v.toString()) }
        _policyVer.value++
    }

    /** 旧 Core 回 unknown_method：用打包值，算已知（不写缓存） */
    fun markUnsupported() {
        policy = bundled ?: SoulPolicy(JsonObject(emptyMap()))
        policyKnown = true
        _policyVer.value++
    }

    fun setMainId(id: String?) { if (!id.isNullOrEmpty()) mainId = id }
    fun norm(sid: String?): String = if (sid.isNullOrEmpty() || sid == mainId) MAIN else sid

    private fun bump(f: (SoulSnapshot) -> SoulSnapshot) { _state.value = f(_state.value).let { it.copy(ver = it.ver + 1) } }

    fun bind(client: CoreClient, scope: CoroutineScope, ctx: Context) {
        loadBundled(ctx)
        if (bound === client) return
        bound = client
        this.scope = scope
        scope.launch {
            var recheck: kotlinx.coroutines.Job? = null
            client.state.collect { st ->
                val on = st is ConnState.Connected
                if (!on && _state.value.online) {
                    // 断线前的槽只算恢复状态：重连时 soul.get 回来之前不能用它们重播入场动作（E4）
                    bump { s -> s.copy(slots = s.slots.mapValues { (_, v) -> if (v.quiet) v else v.copy(quiet = true) }) }
                }
                recheck?.cancel()
                // 「等了多久」同连接条，从 CoreClient.downSince 算（回前台 / 网络恢复时重新起算）
                val un = unavailable(st, ctx, System.currentTimeMillis() - client.downSince.value)
                if (!on && !un) recheck = scope.launch {
                    // 状态没再变也要到点改判：每半秒按当前状态和已等时间再看一次
                    while (true) {
                        kotlinx.coroutines.delay(500)
                        val cur = client.state.value
                        if (cur is ConnState.Connected) return@launch
                        if (unavailable(cur, ctx, System.currentTimeMillis() - client.downSince.value)) { bump { it.copy(unavailable = true) }; return@launch }
                    }
                }
                if (on != _state.value.online || un != _state.value.unavailable) bump { it.copy(online = on, unavailable = un) }
                if (on) onConnected(client)
            }
        }
        scope.launch { client.events.collect { ev -> onEvent(ev.event, ev.payload, ev.seq, ev.tsMs) } }
    }

    /** E8 不可用：规则同顶部连接条（ConnBanner 的门槛）——没联网、鉴权失败、被移除、过了安静期且够得上「连不上」；连接中、重连中不算 */
    private fun unavailable(st: ConnState, ctx: Context, waited: Long): Boolean {
        if (st is ConnState.Connected) return false
        if (st is ConnState.AuthFailed || st is ConnState.Removed || st is ConnState.Outdated || st is ConnState.WrongCore) return true
        val cm = ctx.getSystemService(android.net.ConnectivityManager::class.java)
        val net = cm?.activeNetwork?.let { cm.getNetworkCapabilities(it)?.hasCapability(android.net.NetworkCapabilities.NET_CAPABILITY_INTERNET) } == true
        return !net || (waited >= dev.yoli.pam.ui.CONN_QUIET_MS && dev.yoli.pam.ui.connUnreachable(st, waited))   // 安静期内是正常重连，连接条也不出现
    }

    /** CoreClient 收到 hello_ok 时同步调（在 Connected 和之后的事件之前）：新开 / 重连都以 hello_ok.soul.states 为准，
     *  helloSeq 立即生效，之后的实时 soul.state 不会被误判成补推。旧 Core 没带 soul 时什么都不做，onConnected 退回 soul.get。 */
    fun onHello(soul: JsonObject?) {
        connAt = System.currentTimeMillis()
        if (soul == null || soul["states"] == null) {
            // 和 web 一致：新连接先清槽回 idle、helloSeq 归零（E4 reset），等 soul.get 快照；soul.get 失败就停在 idle，不沿用断线前的状态
            helloSoul = false; helloSeq = 0
            bump { it.copy(slots = emptyMap()) }
            return
        }
        snapshot(soul)
        helloSoul = true
        bump { it.copy(online = true, unavailable = false) }
    }

    /** keepLive：soul.get 晚于 hello 回来时，连接后已经收到实时事件的会话保留实时值，不被更旧的快照盖掉 */
    private fun snapshot(r: JsonObject, keepLive: Boolean = false) {
        helloSeq = r.long("seq") ?: 0
        val now = System.currentTimeMillis()
        val m = r.objs("states").associate { norm(it.str("session_id")) to SoulReducer.fromSnapshot(policy, it, now) }
        engine = true
        bump { s -> s.copy(slots = if (keepLive) m + s.slots.filterValues { it.at >= connAt } else m) }
    }

    private suspend fun onConnected(c: CoreClient) {
        if (!helloSoul) runCatching { c.request("soul.get", timeoutMs = 8_000) }.getOrNull()?.let { snapshot(it, keepLive = true) }
        helloSoul = false
        runCatching { c.request("core.status", timeoutMs = 8_000) }.getOrNull()?.let { s ->
            if (s.obj("features")?.get("soul_state")?.toString() == "true") engine = true
        }
        pullPolicy(c)
    }

    private suspend fun pullPolicy(c: CoreClient) = pullPolicyWith { c.request("design.policy.get", jsonOf("domain" to "avatar"), timeoutMs = 8_000) }

    /** 拉形象 policy 的判定（测试注入 req）：values → 覆盖缓存、已知；unknown_method（旧 Core）→ 打包值、已知；其他错误 / 超时 / 离线 → 不变 */
    suspend fun pullPolicyWith(req: suspend () -> JsonObject) {
        val r = try { req() }
        catch (e: dev.yoli.pam.net.RpcException) { if (e.code == "unknown_method") markUnsupported(); return } // 网络失败 / 超时不算已知
        catch (e: kotlinx.coroutines.CancellationException) { throw e }
        catch (e: Exception) { return }
        val v = r.obj("values") ?: return
        applyServer(v)
    }

    /** 纯逻辑入口（测试也走这里）：返回要播的 cue（补推 / 过期 / 离线时为 null） */
    fun onEvent(event: String, p: JsonObject, seq: Long?, ts: Long?, now: Long = System.currentTimeMillis()): Cue? {
        when (event) {
            "design.updated" -> { if (p.str("domain") == "avatar") bound?.let { c -> scope?.launch { pullPolicy(c) } }; return null }
            "soul.state" -> {
                engine = true
                if (ts != null) { val d = now - ts; skew = skew?.let { minOf(it, d) } ?: d }
                val age = if (ts != null && skew != null) now - ts - skew!! else 0
                val sid = norm(p.str("session_id"))
                val v = SoulReducer.validate(policy, p)
                val live = (_state.value.online || bound == null) && SoulReducer.playable(seq, helloSeq, age, policy)
                bump { it.copy(slots = it.slots + (sid to SoulReducer.apply(it.slots[sid], v, now, policy, quiet = !live))) }
                reasonLog.addLast(ReasonLog(now, sid, v.mood, v.action, v.emoji, p.str("source"), p.str("reason")))
                while (reasonLog.size > policy.d("events.reason_log", 20.0).toInt()) reasonLog.removeFirst()
                if (!live || (v.action == null && v.emoji == null)) return null
                return Cue(sid, v.action, v.emoji, v.ttlMs).also { _cues.tryEmit(it) }
            }
            else -> {
                if (engine) return null
                val (mood, action) = SoulReducer.compat(event) ?: return null
                val sid = norm(p.str("session_id"))
                val v = SoulReducer.validate(policy, jsonOf("mood" to mood, "action" to action, "intensity" to 0.5, "ttl_ms" to 0))
                val live = (_state.value.online || bound == null) && SoulReducer.playable(seq, helloSeq, 0, policy)
                bump { it.copy(slots = it.slots + (sid to SoulReducer.apply(it.slots[sid], v, now, policy, quiet = !live))) }
                return null
            }
        }
    }

    /** 输入框有字且在敲 → on；清空 / 失焦 / 发送 → off，events.listening_release_ms 后释放 */
    fun localTyping(sid: String?, on: Boolean, now: Long = System.currentTimeMillis()) {
        val k = norm(sid)
        val cur = _state.value.typing[k]
        if (on) { if (cur != Long.MAX_VALUE) bump { it.copy(typing = it.typing + (k to Long.MAX_VALUE)) } }
        else if (cur == Long.MAX_VALUE) bump { it.copy(typing = it.typing + (k to now + policy.d("events.listening_release_ms", 1500.0).toLong())) }
    }

    /** 测试用：清空 */
    fun resetForTest(p: SoulPolicy, store: dev.yoli.pam.ui.PlainKv? = null) { policy = p; bundled = p; policyKnown = false; kv = store; engine = false; helloSeq = 0; helloSoul = false; skew = null; bound = null; mainId = null; _state.value = SoulSnapshot(online = true) }
    fun setHelloSeqForTest(s: Long) { helloSeq = s }
}
