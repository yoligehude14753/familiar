// 第二条加密连接（X41）：没有 https / 局域网直连入口的端（只连着中继或国内明文入口），大文件（≥ client_config.media.bulk_min_mb）不占聊天那条 Noise 连接。
// 流程：聊天连接上 bulk.ticket 取一张票（60 秒、只能用一次、绑身份和设备）→ 再开一条 Noise WebSocket（中继地址带 ?kind=bulk，中继按「传输连接」单独计数）
// → hello {mode:"bulk", ticket, node_id}→ Core 回 hello_ok{mode:"bulk"} 后只走隧道流（Tunnel(bulk = true)），不推事件、不收请求。
// 按需开：拦截器（Tunnel.interceptor，X-Pam-Bulk: conn）第一次要用时才开；没有在途流且空闲 [IDLE_MS]（Core 的 bulk.idle_s 同为 60 s）就关；
// 断了（网络、Core 重启、令牌失效）在途的流失败，上层续传会话按偏移接着传，下一次请求取新票重连。
// 取不到票（旧 Core 没有 bulk.ticket、聊天连接断了）、连不上：tunnel() 返回 null，拦截器退回聊天那条隧道（和以前一样）。
package dev.yoli.pam.net

import okhttp3.OkHttpClient
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import java.util.concurrent.CompletableFuture
import java.util.concurrent.TimeUnit

object BulkConn {
    const val IDLE_MS = 60_000L
    private const val HELLO_TIMEOUT_MS = 15_000L
    private const val SWEEP_MS = 5_000L

    /** 当前聊天连接的信息：怎么开第二条（地址、Core 公钥、设备 id）和怎么取票（在聊天连接上调 bulk.ticket；失败抛异常） */
    class Target(val http: OkHttpClient, val wsUrl: String, val pin: ByteArray, val nodeId: String, val ticket: () -> String)

    /** 空闲计时用的单调时钟（ms）；测试可替换，生产使用系统时钟。 */
    @Volatile internal var clock: () -> Long = System::currentTimeMillis

    private class Live(val ws: NoiseWebSocket, val tunnel: Tunnel) {
        @Volatile var lastUse: Long = BulkConn.clock()
        @Volatile var dead = false
    }

    private val lock = Any()
    /** 同一时刻只有一个人在取票 / 握手（不持 [lock]） */
    private val openLock = Any()
    /** 每次 [bind] 加一：开连接的人据此知道自己开的是不是还属于当前聊天连接 */
    private var gen = 0
    @Volatile private var target: Target? = null
    private var live: Live? = null
    @Volatile private var unsupported = false
    @Volatile private var sweeper: Thread? = null
    /** 测试用：空闲多久关 */
    @Volatile internal var idleMs = IDLE_MS
    /** 开过几次（测试和日志用） */
    @Volatile var opened = 0
        private set

    /** 中继地址（<relay>/h/<host_id>/v1/noise）加 ?kind=bulk：中继把它按「传输连接」计数，不占聊天那 64 个名额；其他入口（国内明文入口直连 Core）不用 */
    fun urlFor(wsUrl: String): String =
        if (Regex("/h/[a-z2-7]{16}/").containsMatchIn(wsUrl) && !wsUrl.contains("kind=")) wsUrl + (if ('?' in wsUrl) "&" else "?") + "kind=bulk" else wsUrl

    /** 聊天连接建好 / 断开时调：换了连接就关掉旧的第二条（它的票据和令牌是旧连接的），旧 Core 的「不支持」记号也清掉。
     *  只拿状态锁，不等正在进行的取票 / 握手（那一步最长 25 s）；在途的那次开连接做完发现目标已换，自己丢弃（[tunnel]） */
    fun bind(t: Target?) {
        synchronized(lock) { target = t; gen++; unsupported = false; closeLocked("rebind") }
    }

    /** 拦截器要用第二条连接：已开着就复用，没开就取票、连接、握手（阻塞，最多 [HELLO_TIMEOUT_MS]）；开不了返回 null（调用方退回聊天隧道）。
     *  取票和握手在状态锁之外做（只有开连接的人互相排队），不挡 [bind]（聊天连接断开时要立刻能解绑）、[touch]、[isOpen]、[sweep]。 */
    fun tunnel(): Tunnel? {
        synchronized(lock) { live?.let { if (!it.dead) return it.tunnel } }
        synchronized(openLock) {
            val t: Target
            val g: Int
            synchronized(lock) {
                live?.let { if (!it.dead) return it.tunnel }
                live = null
                t = target ?: return null
                if (unsupported) return null
                g = gen
            }
            val ticket = try { t.ticket() } catch (e: RpcException) {
                if (e.code == "unknown_method") synchronized(lock) { if (gen == g) unsupported = true } // 旧 Core：这条聊天连接上不再试
                dev.yoli.pam.diag.AppLog.w("Bulk", "取传输连接票据失败（${e.code}），大文件走聊天连接")
                return null
            } catch (e: Exception) {
                dev.yoli.pam.diag.AppLog.w("Bulk", "取传输连接票据失败（${e.javaClass.simpleName}），大文件走聊天连接")
                return null
            }
            val l = connect(t, ticket) ?: return null
            synchronized(lock) {
                if (gen != g) { // 取票 / 握手期间聊天连接已换：这条属于旧连接，丢掉
                    l.dead = true; l.tunnel.fail(); runCatching { l.ws.close(1000, "rebind") }
                    return null
                }
                live = l; opened++
            }
            startSweeper()
            return l.tunnel
        }
    }

    /** 这次请求用过 / 用完了：重新计空闲时间 */
    fun touch(t: Tunnel?) { synchronized(lock) { live?.takeIf { it.tunnel === t }?.lastUse = clock() } }

    fun isOpen(): Boolean = synchronized(lock) { live?.dead == false }

    private fun connect(t: Target, ticket: String): Live? {
        val ready = CompletableFuture<Boolean>()
        var holder: Live? = null
        val listener = object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                webSocket.send(dev.yoli.pam.proto.jsonOf("type" to "hello", "mode" to "bulk", "ticket" to ticket, "node_id" to t.nodeId).toString())
            }
            override fun onMessage(webSocket: WebSocket, text: String) {
                val o = runCatching { kotlinx.serialization.json.Json.parseToJsonElement(text) as kotlinx.serialization.json.JsonObject }.getOrNull() ?: return
                val type = (o["type"] as? kotlinx.serialization.json.JsonPrimitive)?.content
                if (type == "hello_ok") ready.complete(true)
                else if (type == "error") {
                    val code = ((o["error"] as? kotlinx.serialization.json.JsonObject)?.get("code") as? kotlinx.serialization.json.JsonPrimitive)?.content
                    dev.yoli.pam.diag.AppLog.w("Bulk", "传输连接被拒：$code")
                    ready.complete(false)
                }
            }
            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) { webSocket.close(code, null) } // 对端关了：回关，才会走到 onClosed
            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) { gone(holder, ready) }
            override fun onFailure(webSocket: WebSocket, t2: Throwable, response: Response?) { gone(holder, ready) }
        }
        val ws = NoiseWebSocket(t.http, urlFor(t.wsUrl), t.pin, listener)
        val tunnel = Tunnel(ws, bulk = true)
        ws.onStream = { f -> tunnel.onFrame(f) }
        val l = Live(ws, tunnel)
        holder = l
        val ok = try { ready.get(HELLO_TIMEOUT_MS, TimeUnit.MILLISECONDS) } catch (e: Exception) { false }
        if (!ok) { l.dead = true; ws.cancel(); tunnel.fail(); return null }
        return l
    }

    private fun gone(l: Live?, ready: CompletableFuture<Boolean>) {
        ready.complete(false)
        if (l == null) return
        l.dead = true
        l.tunnel.fail() // 在途的流失败：上传按偏移续、下载按已收字节续，下一次请求取新票重连
        synchronized(lock) { if (live === l) live = null }
    }

    private fun closeLocked(why: String) {
        val l = live ?: return
        live = null
        l.dead = true
        l.tunnel.fail()
        runCatching { l.ws.close(1000, why) }
    }

    /** 空闲检查：没有在途流、超过 [idleMs] 没用过就关 */
    internal fun sweep(now: Long = clock()) {
        synchronized(lock) {
            val l = live ?: return
            if (l.tunnel.streamCount() > 0) { l.lastUse = now; return }
            if (now - l.lastUse >= idleMs) closeLocked("idle")
        }
    }

    private fun startSweeper() {
        if (sweeper != null) return
        sweeper = Thread {
            try {
                while (true) { Thread.sleep(minOf(SWEEP_MS, maxOf(50L, idleMs / 4))); sweep() }
            } catch (_: InterruptedException) {}
        }.also { it.isDaemon = true; it.name = "bulk-conn-sweep"; it.start() }
    }
}
