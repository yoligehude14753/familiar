// 合约 v1 原生传输桥（proto/shell_transport.json）：Graph/CoreClient 是进程内唯一连接（FGS、node.register、
// NodeExecutor、phone 自动化共用），这里把它适配成 React NativeTransport 的 transport.* / session.* 消息与推送。
// 零分叉：原生持有 refresh_token 并负责刷新/Noise 4401 回退；HTTP/WS 的 Authorization 只从原生内存取；
// 令牌永不出现在 URL；中继 / Noise 隧道 / 文件下载走原生同一条路。Android 侧测试见 NativeTransportBridgeTest。
package dev.yoli.pam.shell

import dev.yoli.pam.Graph
import dev.yoli.pam.data.Session
import dev.yoli.pam.net.AuthApi
import dev.yoli.pam.net.AuthException
import dev.yoli.pam.net.AuthZException
import dev.yoli.pam.net.AuthedUrl
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.DeviceRemovedException
import dev.yoli.pam.net.FileTransfer
import dev.yoli.pam.net.JoinLink
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.net.Tunnel
import dev.yoli.pam.net.WrongCoreException
import dev.yoli.pam.net.await
import dev.yoli.pam.net.authed
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.flow.collect
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import java.io.File
import java.io.IOException
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicLong
import dev.yoli.pam.proto.str as pStr

class HttpResult(val status: Int, val headers: Map<String, String>, val body: ByteArray)

internal fun actualTransportBase(connectedBase: String?, sessionCoreUrl: String?): String? =
    connectedBase?.takeIf { it.isNotBlank() } ?: sessionCoreUrl?.takeIf { it.isNotBlank() }

/** Graph 之外的测试替身也实现这个接口；生产路径是 GraphTransportHost。 */
interface TransportHost {
    val nodeId: String
    val displayName: String
    fun sessionSnapshot(): JsonObject?
    fun saveSession(session: JsonObject, customEntry: JsonObject?): JsonObject
    suspend fun clearSession(): JsonObject
    fun startTransport(session: JsonObject, lastSeq: Long?, role: String?): JsonObject
    fun stopTransport(reason: String): JsonObject
    fun statusSnapshot(): JsonObject
    /** Rebuild the current transport.hello payload when the host is connected. */
    fun currentHello(): JsonObject? = null
    suspend fun rpc(method: String, params: JsonObject, timeoutMs: Long?): JsonObject
    suspend fun httpRequest(method: String, path: String, headers: Map<String, String>, auth: String, body: ByteArray?, timeoutMs: Long?): HttpResult
    fun sendBinary(bytes: ByteArray): Boolean
    fun openWs(
        id: String,
        path: String,
        protocols: List<String>,
        onOpen: (String) -> Unit,
        onMessage: (String?, ByteArray?) -> Unit,
        onClose: (Int, String) -> Unit,
        onError: (String, String) -> Unit,
    ): Boolean
    fun wsSend(id: String, bytes: ByteArray?, text: Boolean): Boolean
    fun wsClose(id: String, code: Int?, reason: String?)
    suspend fun authLogin(base: String, nodeId: String?, displayName: String?, deviceFamily: String?, bound: String?): JsonObject
    suspend fun authDevice(secret: String, base: String?, nodeId: String?, displayName: String?, bound: String?): JsonObject
    suspend fun authRefresh(): JsonObject
    suspend fun authJoin(link: String, nodeId: String?, displayName: String?, platform: String?): JsonObject
    fun authCancel(id: String?)
    fun observe(
        scope: CoroutineScope,
        onEvent: (JsonObject) -> Unit,
        onState: (JsonObject) -> Unit,
        onHello: (JsonObject) -> Unit,
        onSession: (JsonObject?) -> Unit,
    )
    suspend fun mintFileTicket(path: String): String?
    suspend fun downloadFile(path: String, name: String, key: String, headers: Map<String, String>, onProgress: (Int) -> Unit): JsonObject
    /** 该绝对地址是否属于当前 Core（Core media / iframe 代理白名单；非 Core 主机一律不代理）。 */
    fun isCoreUrl(url: String): Boolean = false
}

/**
 * 合约 v1 的 transport.* / session.save / session.clear 实现。
 * [push] 收一条完整推送帧 JSON（{channel,data}），由 ShellWebHost 交给页面 __pamBridgePush。
 */
class NativeTransportBridge(
    private val host: TransportHost,
    private val scope: CoroutineScope,
    private val push: (String) -> Unit,
    private val bootCacheClearer: (suspend () -> Boolean)? = null,
) {
    private val jobs = ConcurrentHashMap<String, Job>()
    private val authJobs = ConcurrentHashMap<String, Job>()
    private val httpExchanges = ConcurrentHashMap<String, HttpExchange>()
    private val wsHandles = ConcurrentHashMap<String, WsHandle>()
    private val eventRing = ArrayDeque<JsonObject>()
    private val ringLock = Any()
    private val generation = AtomicLong(0)
    private val stateSeq = AtomicLong(0)
    private val httpSeq = AtomicLong(0)
    private val binaryLock = Any()
    @Volatile private var lastState: JsonObject? = null
    @Volatile private var lastHello: JsonObject? = null
    /** 会话变更 / 清空后让 ShellWebHost 重建 bootstrap，避免 logout reload 重新注入旧 access_token。 */
    @Volatile var onSessionChanged: (() -> Unit)? = null

    private data class HttpExchange(
        val method: String,
        val path: String,
        val headers: Map<String, String>,
        val auth: String,
        val timeoutMs: Long?,
        val body: java.io.ByteArrayOutputStream = java.io.ByteArrayOutputStream(),
        var acked: Long = 0,
        var job: Job? = null,
        var canceled: Boolean = false,
    )

    private data class WsHandle(val id: String)

    constructor(graph: Graph, scope: CoroutineScope, push: (String) -> Unit) :
        this(GraphTransportHost(graph), scope, push, null)

    init {
        host.observe(scope, ::onHostEvent, ::onHostState, ::onHostHello, ::onHostSession)
    }

    // ---- 公共入口：测试直接调，运行时由 ShellBridge / PamWebViewBridge 调 handleMessage ----

    fun handleMessage(msg: JsonObject, reply: (JsonObject) -> Unit) {
        val type = msg.jStr("type") ?: return reply(ShellContract.error("bad_request", "missing type"))
        when (type) {
            "transport.start" -> reply(start(msg.jObj("session") ?: JsonObject(emptyMap()), msg.jLong("last_seq"), msg.jStr("role")))
            "transport.stop" -> reply(stop(msg.jStr("reason") ?: "user"))
            "transport.status" -> reply(status())
            "transport.rpc" -> {
                val id = msg.jStr("id") ?: "r" + System.nanoTime()
                val method = msg.jStr("method") ?: return reply(ShellContract.error("bad_request", "method required"))
                val params = msg.jObj("params") ?: JsonObject(emptyMap())
                launchRpc(id, method, params, msg.jLong("timeout_ms"), reply)
            }
            "transport.cancel" -> { msg.jStr("id")?.let { cancel(it) }; reply(ShellContract.ok()) }
            "transport.http.open" -> {
                val id = msg.jStr("id") ?: return reply(ShellContract.error("bad_request", "id required"))
                val res = httpOpen(
                    id = id,
                    method = msg.jStr("method") ?: "GET",
                    path = msg.jStr("path") ?: "",
                    headers = jsonHeaders(msg.jObj("headers")),
                    auth = msg.jStr("auth") ?: "session",
                    bodyMode = msg.jStr("body_mode") ?: "none",
                    timeoutMs = msg.jLong("timeout_ms"),
                )
                reply(res)
            }
            "transport.http.chunk" -> {
                val id = msg.jStr("id") ?: return reply(ShellContract.error("bad_request", "id required"))
                reply(httpChunk(id, msg.jStr("data_base64") ?: ""))
            }
            "transport.http.end" -> {
                val id = msg.jStr("id") ?: return reply(ShellContract.error("bad_request", "id required"))
                reply(httpEnd(id))
            }
            "transport.http.ack" -> {
                msg.jStr("id")?.let { id -> httpExchanges[id]?.acked = msg.jLong("bytes") ?: 0 }
                reply(ShellContract.ok())
            }
            "transport.http.cancel" -> {
                msg.jStr("id")?.let { httpCancel(it) }
                reply(ShellContract.ok())
            }
            "transport.binary" -> reply(sendBinary(msg.jStr("data_base64") ?: ""))
            "transport.ws.open" -> {
                val id = msg.jStr("id") ?: return reply(ShellContract.error("bad_request", "id required"))
                val protocols = msg.jArr("protocols")?.jStrings() ?: emptyList()
                reply(wsOpen(id, msg.jStr("path") ?: "", protocols))
            }
            "transport.ws.send" -> {
                val id = msg.jStr("id") ?: return reply(ShellContract.error("bad_request", "id required"))
                reply(wsSend(id, msg.jStr("data_base64") ?: "", msg.jBool("text") == true))
            }
            "transport.ws.close" -> {
                val id = msg.jStr("id") ?: return reply(ShellContract.error("bad_request", "id required"))
                reply(wsClose(id, msg.jLong("code")?.toInt(), msg.jStr("reason")))
            }
            "transport.auth.login" -> authCall("login", msg, reply)
            "transport.auth.device" -> authCall("device", msg, reply)
            "transport.auth.refresh" -> authCall("refresh", msg, reply)
            "transport.auth.join" -> authCall("join", msg, reply)
            "transport.auth.cancel" -> { authCancel(msg.jStr("id")); reply(ShellContract.ok()) }
            "session.save" -> reply(sessionSave(msg))
            "session.clear" -> launchSessionClear(msg, reply)
            else -> reply(ShellContract.error("unsupported", "unknown transport message: $type"))
        }
    }

    private fun authCall(kind: String, msg: JsonObject, reply: (JsonObject) -> Unit) {
        val key = msg.jStr("id")?.takeIf { it.isNotBlank() } ?: ("auth-" + System.nanoTime())
        val job = scope.launch {
            val (raw, err) = shellTrySuspend {
                when (kind) {
                    "login" -> host.authLogin(msg.jStr("base") ?: "", msg.jStr("node_id"), msg.jStr("display_name"), msg.jStr("device_family"), msg.jStr("bound"))
                    "device" -> host.authDevice(msg.jStr("secret") ?: "", msg.jStr("base"), msg.jStr("node_id"), msg.jStr("display_name"), msg.jStr("bound"))
                    "refresh" -> host.authRefresh()
                    else -> host.authJoin(msg.jStr("link") ?: "", msg.jStr("node_id"), msg.jStr("display_name"), msg.jStr("platform"))
                }
            }
            try {
                if (err != null || raw == null) {
                    reply(err ?: ShellContract.error("invalid_session", "auth reply missing session"))
                    return@launch
                }
                // 候选登录（换 Familiar / 选新 Core）先暂存凭据，不在这里推给页面或覆盖当前绑定；session.save 确认后才提交。
                val pending = raw.jBool("__pending_auth") == true
                val session = if (pending) JsonObject(raw.filterKeys { it != "__pending_auth" }) else raw
                if (!pending) pushSession(session)
                reply(ShellContract.ok("session" to session))
            } finally {
                authJobs.remove(key)
            }
        }
        authJobs[key] = job
    }

    private fun authCancel(id: String?) {
        if (id != null) {
            authJobs.remove(id)?.cancel()
        } else {
            for ((_, j) in authJobs) j.cancel()
            authJobs.clear()
        }
    }

    fun start(session: JsonObject, lastSeq: Long?, role: String?): JsonObject = try {
        // 旧连接的 lastHello 只能在仍处于已连接时才可重放；断开 / 重连途中绝不能用它冒充已连上。
        val initial = host.statusSnapshot()
        if (!isConnectedState(initial)) lastHello = null
        val res = host.startTransport(session, lastSeq, role)
        if (res.jBool("ok") == false) res else {
            if (res.jBool("switched") == true) {
                // 切到另一台 Core：旧核的 lastHello / lastState / 事件环必须立即清空，绝不重放旧核快照。
                lastHello = null
                lastState = null
                synchronized(ringLock) { eventRing.clear() }
                val after = host.statusSnapshot()
                pushState(after)
                ShellContract.ok("generation" to JsonPrimitive(generation.get()))
            } else {
                val baseline = lastSeq ?: 0L
                val replay = synchronized(ringLock) { eventRing.filter { (it.jLong("seq") ?: 0L) > baseline } }
                replay.forEach { pushEvent(it) }
                val st = if (isConnectedState(initial)) lastState?.takeIf { isConnectedState(it) } ?: initial else initial
                pushState(st)
                if (isConnectedState(st)) lastHello?.let { pushHello(it) }
                ShellContract.ok("generation" to JsonPrimitive(generation.get()))
            }
        }
    } catch (e: RpcException) {
        ShellContract.errorOf(e)
    } catch (e: AuthException) {
        ShellContract.errorOf(e)
    } catch (e: AuthZException) {
        ShellContract.errorOf(e)
    } catch (e: WrongCoreException) {
        ShellContract.errorOf(e)
    } catch (e: DeviceRemovedException) {
        ShellContract.errorOf(e)
    } catch (e: IOException) {
        ShellContract.errorOf(e)
    } catch (e: RuntimeException) {
        ShellContract.errorOf(e)
    }

    fun stop(reason: String): JsonObject = try {
        cancelAll()
        clearHttpAndWs()
        clearEventRing()
        lastHello = null
        lastState = null
        host.stopTransport(reason)
        ShellContract.ok()
    } catch (e: RuntimeException) {
        ShellContract.errorOf(e)
    }

    fun status(): JsonObject = try {
        val st = host.statusSnapshot()
        val fields = st.toMutableMap()
        fields["transport_protocol"] = JsonPrimitive(ShellContract.PROTOCOL)
        fields["mode"] = JsonPrimitive("native")
        ShellContract.ok(fields)
    } catch (e: RuntimeException) {
        ShellContract.errorOf(e)
    }

    /** 测试 / 运行时的同步 RPC 辅助；handleMessage 会异步调用并回报。 */
    suspend fun rpc(method: String, params: JsonObject, timeoutMs: Long?): JsonObject =
        host.rpc(method, params, timeoutMs)

    fun launchRpc(id: String, method: String, params: JsonObject, timeoutMs: Long?, reply: (JsonObject) -> Unit) {
        jobs[id]?.cancel()
        val job = scope.launch {
            try {
                val (result, err) = shellTrySuspend { host.rpc(method, params, timeoutMs) }
                if (err != null || result == null) reply(err ?: ShellContract.error("unknown"))
                else reply(ShellContract.ok("result" to result))
            } finally {
                jobs.remove(id)
            }
        }
        jobs[id] = job
    }

    fun cancel(id: String) {
        jobs.remove(id)?.cancel()
        httpExchanges[id]?.let { it.canceled = true; it.job?.cancel() }
    }

    private fun cancelAll() {
        for ((id, j) in jobs) { j.cancel() }
        jobs.clear()
        for ((_, j) in authJobs) j.cancel()
        authJobs.clear()
    }

    private fun httpOpen(id: String, method: String, path: String, headers: Map<String, String>, auth: String, bodyMode: String, timeoutMs: Long?): JsonObject {
        val m = method.uppercase()
        if (m !in setOf("GET", "POST", "PUT", "DELETE", "HEAD")) return ShellContract.error("bad_request", "method not allowed")
        if (auth !in setOf("session", "none")) return ShellContract.error("bad_request", "bad auth mode")
        if (path.isBlank()) return ShellContract.error("bad_request", "path required")
        val cleanPath = ShellContract.sanitizePath(path) ?: return ShellContract.error("bad_request", "bad path")
        if (httpExchanges.containsKey(id)) return ShellContract.error("bad_request", "duplicate id")
        val ex = HttpExchange(m, cleanPath, headers, auth, timeoutMs)
        httpExchanges[id] = ex
        if (bodyMode == "chunks") return ShellContract.ok()
        // GET/HEAD/空 body：T1 不再发 http.end，收到 open 回执后就等推送 → 立即执行
        ex.job = scope.launch { runHttp(id, ex) }
        return ShellContract.ok()
    }

    private fun httpChunk(id: String, dataBase64: String): JsonObject {
        val ex = httpExchanges[id] ?: return ShellContract.error("bad_request", "unknown http exchange")
        val bytes = decodeBase64(dataBase64) ?: return ShellContract.error("bad_request", "invalid base64")
        synchronized(ex) { ex.body.write(bytes) }
        return ShellContract.ok()
    }

    private fun httpEnd(id: String): JsonObject {
        val ex = httpExchanges[id] ?: return ShellContract.error("bad_request", "unknown http exchange")
        if (ex.job == null) {
            ex.job = scope.launch { runHttp(id, ex) }
        }
        return ShellContract.ok()
    }

    private fun httpCancel(id: String) {
        httpExchanges.remove(id)?.let { ex -> ex.canceled = true; ex.job?.cancel() }
    }

    private fun clearHttpAndWs() {
        for ((_, ex) in httpExchanges) { ex.canceled = true; ex.job?.cancel() }
        httpExchanges.clear()
        for (id in wsHandles.keys.toList()) runCatching { host.wsClose(id, 1000, "stop") }
        wsHandles.clear()
    }

    private suspend fun runHttp(id: String, ex: HttpExchange) {
        fun pushHttpError(e: Throwable) {
            if (ex.canceled) return
            val err = ShellContract.errorOf(e)
            val errObj = err.jObj("error")
            pushJson("transport.http.error", buildJsonObject {
                put("type", "transport.http.error")
                put("id", id)
                put("code", errObj?.jStr("code") ?: "unknown")
                if (errObj?.jStr("message") != null) put("message", errObj.jStr("message")!!)
            })
        }
        try {
            val bodyBytes = synchronized(ex) { if (ex.body.size() == 0 && ex.method in setOf("GET", "HEAD")) null else ex.body.toByteArray() }
            val res = host.httpRequest(ex.method, ex.path, ex.headers, ex.auth, bodyBytes, ex.timeoutMs)
            if (ex.canceled || !httpExchanges.containsKey(id)) return
            var offset = 0
            var seq = 0L
            while (offset < res.body.size) {
                if (ex.canceled) return
                val end = minOf(offset + 64 * 1024, res.body.size)
                val part = res.body.copyOfRange(offset, end)
                pushJson("transport.http.data", buildJsonObject {
                    put("type", "transport.http.data")
                    put("id", id)
                    put("seq", seq++)
                    put("data_base64", encodeBase64(part))
                })
                offset = end
            }
            if (!ex.canceled) {
                pushJson("transport.http.end", buildJsonObject {
                    put("type", "transport.http.end")
                    put("id", id)
                    put("bytes", res.body.size)
                    put("status", res.status)
                    put("headers", buildJsonObject { for ((k, v) in res.headers) put(k, v) })
                })
            }
        } catch (e: CancellationException) {
            // 取消由页面发起，下面 finally 清理
        } catch (e: IOException) {
            pushHttpError(e)
        } catch (e: RpcException) {
            pushHttpError(e)
        } catch (e: AuthException) {
            pushHttpError(e)
        } catch (e: AuthZException) {
            pushHttpError(e)
        } catch (e: WrongCoreException) {
            pushHttpError(e)
        } catch (e: DeviceRemovedException) {
            pushHttpError(e)
        } catch (e: java.util.concurrent.TimeoutException) {
            pushHttpError(e)
        } catch (e: RuntimeException) {
            pushHttpError(e)
        } finally {
            httpExchanges.remove(id)
        }
    }

    private fun sendBinary(dataBase64: String): JsonObject {
        val bytes = decodeBase64(dataBase64) ?: return ShellContract.error("bad_request", "invalid base64")
        return ShellContract.ok("sent" to JsonPrimitive(sendBinaryBytes(bytes)))
    }

    private fun sendBinaryBytes(bytes: ByteArray): Boolean = synchronized(binaryLock) { host.sendBinary(bytes) }

    private fun wsOpen(id: String, path: String, protocols: List<String>): JsonObject {
        if (path.isBlank()) return ShellContract.error("bad_request", "path required")
        wsHandles[id] = WsHandle(id)
        val ok = host.openWs(id, path, protocols, onOpen = { protocol ->
            pushJson("transport.ws.open", buildJsonObject {
                put("type", "transport.ws.open")
                put("id", id)
                put("protocol", protocol)
            })
        }, onMessage = { text, bytes ->
            val raw = bytes ?: text?.toByteArray(Charsets.UTF_8) ?: ByteArray(0)
            pushJson("transport.ws.message", buildJsonObject {
                put("type", "transport.ws.message")
                put("id", id)
                put("data_base64", encodeBase64(raw))
                put("text", text != null)
            })
        }, onClose = { code, reason ->
            wsHandles.remove(id)
            pushJson("transport.ws.close", buildJsonObject {
                put("type", "transport.ws.close")
                put("id", id)
                put("code", code)
                put("reason", reason)
            })
        }, onError = { code, message ->
            wsHandles.remove(id)
            pushJson("transport.ws.error", buildJsonObject {
                put("type", "transport.ws.error")
                put("id", id)
                put("code", code)
                if (message.isNotBlank()) put("message", message)
            })
        })
        if (!ok) {
            wsHandles.remove(id)
            pushJson("transport.ws.error", buildJsonObject {
                put("type", "transport.ws.error")
                put("id", id)
                put("code", "offline")
                put("message", "ws open failed")
            })
            return ShellContract.error("offline", "ws open failed")
        }
        return ShellContract.ok()
    }

    private fun wsSend(id: String, dataBase64: String, text: Boolean): JsonObject {
        val bytes = decodeBase64(dataBase64) ?: return ShellContract.error("bad_request", "invalid base64")
        val sent = host.wsSend(id, bytes, text)
        return ShellContract.ok("sent" to JsonPrimitive(sent))
    }

    private fun wsClose(id: String, code: Int?, reason: String?): JsonObject {
        wsHandles.remove(id)
        host.wsClose(id, code ?: 1000, reason)
        return ShellContract.ok()
    }

    private fun sessionSave(msg: JsonObject): JsonObject {
        val session = msg.jObj("session") ?: return ShellContract.error("invalid_session", "session required")
        val custom = msg.jObj("custom_entry") ?: session.jObj("custom_entry")
        val before = host.sessionSnapshot()
        val beforeBase = before?.jStr("base")?.let { AuthApi.normalize(it) }.orEmpty()
        val beforeHost = before?.jStr("host_id").orEmpty()
        return try {
            val res = host.saveSession(session, custom)
            if (res.jBool("ok") == false) res else {
                val after = host.sessionSnapshot()
                val afterBase = after?.jStr("base")?.let { AuthApi.normalize(it) }.orEmpty()
                val afterHost = after?.jStr("host_id").orEmpty()
                if (beforeBase != afterBase || beforeHost != afterHost) {
                    clearEventRing()
                    lastHello = null
                    lastState = null
                }
                val gen = generation.incrementAndGet()
                onSessionChanged?.invoke()
                ShellContract.ok("generation" to JsonPrimitive(gen))
            }
        } catch (e: RpcException) {
            ShellContract.error("session_save_failed", e.message)
        } catch (e: AuthException) {
            ShellContract.error("session_save_failed", e.message)
        } catch (e: IOException) {
            ShellContract.error("session_save_failed", e.message)
        } catch (e: RuntimeException) {
            ShellContract.error("session_save_failed", e.message)
        }
    }

    private fun launchSessionClear(msg: JsonObject, reply: (JsonObject) -> Unit) {
        fun clearFailed(message: String?): JsonObject = buildJsonObject {
            put("ok", false)
            put("error", buildJsonObject {
                put("code", "clear_failed")
                if (!message.isNullOrBlank()) put("message", message)
            })
            put("retryable", true)
        }
        scope.launch {
            try {
                cancelAll()
                clearHttpAndWs()
                clearEventRing()
                lastHello = null
                lastState = null
                val clearBoot = msg.jBool("clear_boot_cache") != false
                val bootCleared = if (clearBoot) (bootCacheClearer?.invoke() ?: false) else false
                val flags = host.clearSession()
                val cleared = buildJsonObject {
                    put("transport", flags.jBool("transport") == true)
                    put("session", flags.jBool("session") == true)
                    put("device_secret", flags.jBool("device_secret") == true)
                    put("tunnel", flags.jBool("tunnel") == true)
                    put("boot_cache", bootCleared)
                }
                val ok = flags.jBool("transport") == true && flags.jBool("session") == true &&
                    flags.jBool("device_secret") == true && flags.jBool("tunnel") == true
                if (!ok) {
                    reply(clearFailed("clear_failed"))
                    return@launch
                }
                val gen = generation.incrementAndGet()
                onSessionChanged?.invoke()
                pushSession(null)
                reply(ShellContract.ok(
                    "cleared" to cleared,
                    "generation" to JsonPrimitive(gen),
                ))
            } catch (e: CancellationException) {
                reply(clearFailed("cancelled"))
            } catch (e: IOException) {
                reply(clearFailed(e.message))
            } catch (e: RpcException) {
                reply(clearFailed(e.message))
            } catch (e: AuthException) {
                reply(clearFailed(e.message))
            } catch (e: RuntimeException) {
                reply(clearFailed(e.message ?: "clear_failed"))
            }
        }
    }

    suspend fun sessionSaveAwait(session: JsonObject, customEntry: JsonObject? = null): JsonObject =
        sessionSave(buildJsonObject { put("session", session); if (customEntry != null) put("custom_entry", customEntry) })

    suspend fun sessionClearAwait(clearBootCache: Boolean = true): JsonObject {
        var result: JsonObject? = null
        val done = kotlinx.coroutines.CompletableDeferred<JsonObject>()
        launchSessionClear(buildJsonObject { put("type", "session.clear"); put("scope", "local"); put("clear_boot_cache", clearBootCache) }) { done.complete(it) }
        result = withTimeout(5_000) { done.await() }
        return result ?: ShellContract.error("clear_failed", "timeout")
    }

    suspend fun mintFileTicket(path: String): String? = host.mintFileTicket(path)
    suspend fun downloadFile(path: String, name: String, key: String, headers: Map<String, String>, onProgress: (Int) -> Unit): JsonObject =
        host.downloadFile(path, name, key, headers, onProgress)

    /** Core media / iframe 代理白名单：只代理当前 Core 的同源地址，绝不代理任意外部主机。 */
    fun isProxyableCoreUrl(url: String): Boolean = host.isCoreUrl(url)

    /** WebView shouldInterceptRequest 线程上的同步 Core 代理（走原生会话/隧道/鉴权）。 */
    fun proxyCoreRequest(method: String, url: String, headers: Map<String, String>): HttpResult? = runBlocking {
        if (method.uppercase() !in setOf("GET", "HEAD")) return@runBlocking null
        if (!host.isCoreUrl(url)) return@runBlocking null
        try {
            withTimeout(30_000) { host.httpRequest(method, url, headers, "session", null, 30_000) }
        } catch (e: TimeoutCancellationException) {
            null
        } catch (e: CancellationException) {
            null
        } catch (e: IOException) {
            null
        } catch (e: RpcException) {
            null
        } catch (e: AuthException) {
            null
        } catch (e: AuthZException) {
            null
        } catch (e: WrongCoreException) {
            null
        } catch (e: DeviceRemovedException) {
            null
        } catch (e: RuntimeException) {
            null
        }
    }

    // ---- 原生 → 页面推送 ----

    private fun pushJson(channel: String, data: JsonElement) {
        push(buildJsonObject {
            put("channel", channel)
            put("data", data)
        }.toString())
    }

    fun pushEvent(event: JsonObject) {
        val seq = event.jLong("seq")
        if (seq != null && seq > 0) synchronized(ringLock) {
            if (eventRing.none { it.jLong("seq") == seq }) {
                eventRing.addLast(event)
                while (eventRing.size > 512) eventRing.removeFirst()
            }
        }
        pushJson("transport.event", event)
    }

    fun pushState(state: JsonObject) {
        if (!isConnectedState(state)) lastHello = null
        pushJson("transport.state", state)
    }
    fun pushHello(hello: JsonObject) { pushJson("transport.hello", hello) }

    /** Replay the active connection to a newly ready page after pending pushes were cleared. */
    fun replayCurrentConnection() {
        val current = host.statusSnapshot()
        val st = if (isConnectedState(current)) lastState?.takeIf { isConnectedState(it) } ?: current else current
        lastState = st
        pushState(st)
        if (!isConnectedState(st)) return
        val hello = lastHello ?: host.currentHello()?.also { lastHello = it }
        if (hello != null) pushHello(hello)
    }

    fun pushSession(session: JsonObject?) {
        if (session == null) {
            clearEventRing()
            lastHello = null
            pushJson("transport.session", JsonNull)
            return
        }
        val clean = JsonObject(session.filterKeys { it != "refresh_token" && it != "device_secret" })
        pushJson("transport.session", clean)
    }

    private fun clearEventRing() {
        synchronized(ringLock) { eventRing.clear() }
    }

    private fun onHostEvent(event: JsonObject) = pushEvent(event)
    private fun onHostState(state: JsonObject) {
        lastState = state
        pushState(state)
    }
    private fun onHostHello(hello: JsonObject) {
        if (!isConnectedState(host.statusSnapshot())) {
            lastHello = null
            return
        }
        lastHello = hello
        pushHello(hello)
    }
    private fun isConnectedState(state: JsonObject?): Boolean = state?.jStr("state") == "connected"
    private fun onHostSession(session: JsonObject?) {
        pushSession(session)
        onSessionChanged?.invoke()
    }

    companion object {
        fun encodeBase64(bytes: ByteArray): String = java.util.Base64.getEncoder().encodeToString(bytes)
        fun decodeBase64(text: String): ByteArray? = try {
            if (text.isEmpty()) ByteArray(0) else java.util.Base64.getDecoder().decode(text)
        } catch (_: IllegalArgumentException) { null }

        fun jsonHeaders(obj: JsonObject?): Map<String, String> {
            if (obj == null) return emptyMap()
            return obj.mapNotNull { (k, v) -> (v as? JsonPrimitive)?.takeIf { it.isString }?.let { k to it.content } }.toMap()
        }
    }
}

/**
 * Graph 适配器：Graph.client 继续是 FGS / node.register / NodeExecutor / phone 自动化的唯一连接；
 * 这里只把它的 RPC、事件、状态、会话、HTTP（含 Noise 隧道）、文件与 auth 端点翻译成合约字段。
 */
class GraphTransportHost(private val graph: Graph) : TransportHost {
    override val nodeId: String get() = graph.nodeId
    override val displayName: String get() = graph.displayName

    private val stateSeq = AtomicLong(0)
    private val wsHandlers = ConcurrentHashMap<String, String>()
    /** 候选登录（换 Familiar / 选新 Core）暂存的完整会话（含 refresh_token/device_secret）；session.save 确认前绝不落盘或换票。 */
    @Volatile private var pendingAuth: JsonObject? = null

    override fun sessionSnapshot(): JsonObject? {
        val s = graph.store.session() ?: return null
        return nativeSessionOf(s)
    }

    private fun nativeSessionOf(s: Session): JsonObject {
        val custom = graph.store.customEntry()?.let { e ->
            buildJsonObject {
                put("url", e.url)
                put("host_id", e.hostId)
                put("core_pub", e.corePub)
                put("saved_at", 0L)
            }
        }
        val remaining = ((s.expiresAtMs - System.currentTimeMillis()) / 1000).coerceAtLeast(0)
        return ShellContract.nativeSessionJson(
            base = s.coreUrl,
            nodeId = graph.nodeId,
            accessToken = s.accessToken,
            ownerId = s.ownerId,
            expiresIn = remaining,
            roster = s.roster.map { it to s.rosterKinds[it] },
            corePub = s.corePub,
            hostId = s.hostId,
            customEntry = custom,
            savedAt = System.currentTimeMillis(),
        )
    }

    override fun saveSession(session: JsonObject, customEntry: JsonObject?): JsonObject {
        val existing = graph.store.session()
        val pending = pendingAuth
        val incomingBaseRaw = session.jStr("base") ?: session.jStr("core_url")
        val incomingNormalized = incomingBaseRaw?.takeIf { it.isNotBlank() }?.let { runCatching { AuthApi.normalize(it) }.getOrNull() }.orEmpty()
        val incomingHost = session.jStr("host_id").orEmpty()
        val usingPending = pending != null && pendingMatches(pending, incomingNormalized, incomingHost)
        val work = if (usingPending) JsonObject(pending!! + session) else session
        val base = (work.jStr("base") ?: work.jStr("core_url") ?: existing?.coreUrl)?.takeIf { it.isNotBlank() }
            ?: return ShellContract.error("invalid_session", "base required")
        val normalized = AuthApi.normalize(base)
        val uri = runCatching { java.net.URI(normalized) }.getOrNull()
        if (uri == null || uri.scheme !in setOf("http", "https") || uri.host.isNullOrBlank() || uri.rawUserInfo != null ||
            !uri.rawQuery.isNullOrEmpty() || !uri.rawFragment.isNullOrEmpty()) {
            return ShellContract.error("invalid_session", "bad base")
        }
        val access = (work.jStr("access_token") ?: existing?.accessToken)?.takeIf { it.isNotBlank() }
            ?: return ShellContract.error("invalid_session", "access_token required")
        val sameCore = existing != null && AuthApi.normalize(existing.coreUrl) == normalized
        val refreshIn = work.jStr("refresh_token")?.takeIf { it.isNotBlank() }
        val secretIn = work.jStr("device_secret")?.takeIf { it.isNotBlank() }
        val refresh = refreshIn ?: if (sameCore) existing?.refreshToken.orEmpty() else ""
        // 换 Core 时不沿用旧 Core 的在手票/设备凭据；只有新会话明确带来新凭据才记票。
        if (!sameCore) AuthApi.clearTicket()
        if (refreshIn != null || secretIn != null) {
            AuthApi.noteTicket(refreshIn, secretIn)
        } else if (!sameCore) {
            AuthApi.clearTicket()
            graph.store.deviceSecret = ""
        }
        val rosterJson = work.jArr("roster")
        val roster = if (rosterJson != null) {
            rosterJson.mapNotNull { el ->
                when (el) {
                    is JsonObject -> el.jStr("url")
                    is JsonPrimitive -> el.takeIf { it.isString }?.content
                    else -> null
                }
            }.map { AuthApi.normalize(it) }.filter { it.isNotBlank() }.distinct()
        } else if (sameCore) existing?.roster.orEmpty() else emptyList()
        val kinds = if (sameCore) existing?.rosterKinds.orEmpty().toMutableMap() else mutableMapOf()
        if (rosterJson != null) {
            rosterJson.forEach { el ->
                val o = el as? JsonObject ?: return@forEach
                val u = o.jStr("url")?.let { AuthApi.normalize(it) } ?: return@forEach
                o.jStr("kind")?.takeIf { it in AuthApi.ROUTE_KINDS }?.let { kinds[u] = it }
            }
        }
        val hostId = work.jStr("host_id")?.takeIf { it.isNotBlank() } ?: if (sameCore) existing?.hostId.orEmpty() else ""
        val ownerId = work.jStr("owner_id")?.takeIf { it.isNotBlank() } ?: if (sameCore) existing?.ownerId.orEmpty() else ""
        val corePub = work.jStr("core_pub")?.takeIf { it.isNotBlank() } ?: if (sameCore) existing?.corePub.orEmpty() else ""
        val coreChanged = existing != null && (!sameCore || existing.hostId != hostId)
        val expiresAt = work.jLong("expires_in")?.let { System.currentTimeMillis() + it * 1000 }
            ?: if (sameCore) existing?.expiresAtMs ?: (System.currentTimeMillis() + 3_600_000) else (System.currentTimeMillis() + 3_600_000)
        // custom_entry 先校验再提交，避免会话已写盘却回 invalid_session。
        var customUrl: String? = null
        if (customEntry != null) {
            val url = customEntry.jStr("url")
            if (url != null && url.isNotBlank()) {
                val u = AuthApi.normalize(url)
                val uri2 = runCatching { java.net.URI(u) }.getOrNull()
                if (uri2 == null || uri2.scheme !in setOf("http", "https") || uri2.host.isNullOrBlank() || uri2.rawUserInfo != null ||
                    !uri2.rawQuery.isNullOrEmpty() || !uri2.rawFragment.isNullOrEmpty()) {
                    return ShellContract.error("invalid_session", "bad custom_entry")
                }
                customUrl = u
            }
        }
        val next = Session(
            coreUrl = normalized,
            accessToken = access,
            refreshToken = refresh,
            expiresAtMs = expiresAt,
            ownerId = ownerId,
            roster = roster,
            corePub = corePub,
            rosterKinds = kinds,
            hostId = hostId,
        )
        graph.store.saveSession(next, rebind = hostId.isNotBlank())
        if (!sameCore && hostId.isBlank()) graph.store.boundHost = ""
        if (usingPending || pendingAuth != null) pendingAuth = null
        if (customEntry != null) {
            val url = customEntry.jStr("url")
            if (url == null) { /* 页面只给 custom_entry:saved_at 等无 url 字段时不动自选入口 */ }
            else if (url.isBlank()) graph.store.clearCustomEntry()
            else graph.store.saveCustomEntry(customUrl ?: url, customEntry.jStr("host_id").orEmpty(), customEntry.jStr("core_pub").orEmpty())
        }
        if (coreChanged) {
            // 换到另一台 Familiar：丢掉旧连接，立刻按新会话重连（不把旧 Core 的连接/隧道留给下一轮）。
            if (graph.client.state.value is ConnState.Connected) graph.client.stop()
            graph.client.reconnectNow(user = true)
        }
        return ShellContract.ok()
    }

    private fun pendingMatches(pending: JsonObject, base: String, hostId: String): Boolean {
        return GraphTransportHost.pendingMatches(pending, base, hostId)
    }

    override suspend fun clearSession(): JsonObject {
        // 先停连接与隧道（client.stop 会关闭 socket、fail 在途请求并清除自己的 Tunnel）；再清内存票据与落盘会话/设备凭据
        pendingAuth = null
        graph.store.pendingJoin = null
        graph.client.stop()
        Tunnel.set(null, null)
        AuthApi.clearTicket()
        graph.store.clearSession()
        graph.store.boundHost = ""
        graph.store.pendingShareCode = null
        graph.store.clearCustomEntry()
        graph.store.lastSeq = 0L
        graph.store.dataEpoch = null
        graph.viewCache.clear()
        graph.store.refreshSeedTrust()
        return buildJsonObject {
            put("transport", true)
            put("session", graph.store.session() == null)
            put("device_secret", graph.store.deviceSecret.isBlank())
            put("tunnel", Tunnel.current == null)
        }
    }

    override fun startTransport(session: JsonObject, lastSeq: Long?, role: String?): JsonObject {
        val existing = graph.store.session()
        val base = session.jStr("base")?.takeIf { it.isNotBlank() } ?: existing?.coreUrl
        val access = session.jStr("access_token")?.takeIf { it.isNotBlank() } ?: existing?.accessToken
        if (base.isNullOrBlank() || access.isNullOrBlank()) return ShellContract.error("invalid_session", "no native session")
        val changed = existing == null || existing.accessToken != access || AuthApi.normalize(existing.coreUrl) != AuthApi.normalize(base)
        if (changed) {
            val saved = saveSession(session, null)
            if (saved.jBool("ok") == false) return saved
        }
        if (lastSeq != null && lastSeq >= 0) graph.store.lastSeq = lastSeq
        graph.client.start()
        if (changed) {
            if (graph.client.state.value is ConnState.Connected) graph.client.forceReconnect() else graph.client.reconnectNow()
        }
        return ShellContract.ok("switched" to JsonPrimitive(changed))
    }

    override fun stopTransport(reason: String): JsonObject {
        graph.client.stop()
        Tunnel.set(null, null)
        return ShellContract.ok()
    }

    override fun statusSnapshot(): JsonObject {
        val s = graph.store.session()
        val st = graph.client.state.value
        val actualBase = actualTransportBase(graph.client.connectedBase, s?.coreUrl)
        val viaRelay = actualBase?.let { AuthApi.isRelay(it) } ?: false
        val httpBase = actualBase?.let { runCatching { AuthApi.httpBase(it) }.getOrNull() }.orEmpty()
        val state = when (st) {
            ConnState.Idle -> "idle"
            is ConnState.Connecting -> "connecting"
            is ConnState.Waiting -> if (graph.client.helloSeq > 0) "reconnecting" else "connecting"
            is ConnState.Connected -> "connected"
            is ConnState.AuthFailed, is ConnState.JoinRejected -> "idle"
            ConnState.Removed -> "idle"
            is ConnState.Outdated -> "idle"
            is ConnState.WrongCore -> "idle"
        }
        val error = when (st) {
            is ConnState.AuthFailed -> "auth"
            is ConnState.JoinRejected -> if (st.code == "node_taken") "needs_join" else "auth"
            ConnState.Removed -> "removed"
            is ConnState.Outdated -> if (st.side == "core") "core_too_old" else "client_too_old"
            is ConnState.WrongCore -> "wrong_core"
            is ConnState.Waiting -> if (st.reason == "lan_only") "lan_only" else "lost"
            else -> null
        }
        val restarting = when (graph.client.restarting.value) {
            dev.yoli.pam.net.Restart.Soon -> "soon"
            dev.yoli.pam.net.Restart.Now -> "now"
            null -> null
        }
        return buildJsonObject {
            put("state", state)
            (st as? ConnState.Connected)?.let { put("coreId", it.coreId) }
            actualBase?.let { put("via", it) }
            put("via_relay", viaRelay)
            put("uses_relay_http", viaRelay && Tunnel.current != null)
            put("http_base", httpBase)
            if (error != null) put("error", error)
            (st as? ConnState.Waiting)?.let { put("retryIn", it.delayMs); put("fails", it.attempt) }
            graph.client.namingAsked?.let { put("namingAsked", it) }
            graph.client.credentialMasking?.let { put("credentialMasking", it) }
            if (restarting != null) put("restarting", restarting)
            put("seq", stateSeq.incrementAndGet())
        }
    }

    override fun currentHello(): JsonObject? {
        val st = graph.client.state.value
        if (st !is ConnState.Connected) return null
        return helloFor(st)
    }

    private fun helloFor(st: ConnState.Connected): JsonObject {
        val raw = graph.client.lastHelloRaw
        val restarting = when (graph.client.restarting.value) {
            dev.yoli.pam.net.Restart.Soon -> "soon"
            dev.yoli.pam.net.Restart.Now -> "now"
            null -> null
        }
        return helloPayload(
            raw = raw,
            coreId = st.coreId,
            helloSeq = graph.client.helloSeq,
            lastSeq = graph.store.lastSeq,
            namingAsked = graph.client.namingAsked,
            credentialMasking = graph.client.credentialMasking,
            restarting = restarting,
            nowMs = System.currentTimeMillis(),
            platform = ShellContract.PLATFORM,
        )
    }

    private val authRefreshLock = Mutex()

    private fun isUnauthorizedCode(code: String?): Boolean =
        code.orEmpty().lowercase() in setOf("unauthorized", "token_invalid", "token_expired", "token_revoked", "invalid_token", "device_revoked")

    /** 401 / 令牌被拒后调原生刷新一次；并发 401 共用同一次刷新，已经换过令牌的请求直接重试。 */
    private suspend fun refreshAuthAfter401(failedToken: String?): Boolean = authRefreshLock.withLock {
        val current = graph.store.session() ?: return@withLock false
        if (failedToken != null && current.accessToken != failedToken) return@withLock true
        try {
            authRefresh()
            true
        } catch (e: DeviceRemovedException) {
            throw e
        } catch (e: WrongCoreException) {
            throw e
        } catch (e: AuthException) {
            false
        } catch (e: AuthZException) {
            false
        } catch (e: RpcException) {
            false
        } catch (e: IOException) {
            false
        } catch (e: IllegalArgumentException) {
            false
        } catch (e: java.util.concurrent.TimeoutException) {
            false
        }
    }

    override suspend fun rpc(method: String, params: JsonObject, timeoutMs: Long?): JsonObject {
        val total = (timeoutMs ?: 30_000L).coerceAtLeast(1)
        val before = graph.store.session()?.accessToken
        return try {
            graph.client.request(method, params, timeoutMs = total, waitConnectedMs = minOf(15_000L, total))
        } catch (e: RpcException) {
            if (!isUnauthorizedCode(e.code) || !refreshAuthAfter401(before)) throw e
            graph.client.request(method, params, timeoutMs = total, waitConnectedMs = minOf(15_000L, total))
        }
    }

    private fun sanitizedHeaders(headers: Map<String, String>, auth: String, token: String?): Map<String, String> {
        val out = LinkedHashMap<String, String>()
        val forbidden = setOf("authorization", "cookie", "x-pam-local", "x-pam-bulk", "host", "content-length", "connection", "transfer-encoding", "upgrade")
        for ((k, v) in headers) if (k.lowercase() !in forbidden && v.isNotBlank() && !v.contains('\n') && !v.contains('\r')) out[k] = v
        if (auth != "none" && token != null) out["Authorization"] = "Bearer $token"
        return out
    }

    private fun loopbackUrl(url: String): Boolean {
        val host = runCatching { java.net.URI(url).host?.lowercase()?.trim('[', ']') }.getOrNull()
        return host == "localhost" || host == "127.0.0.1" || host == "::1" || host?.startsWith("127.") == true
    }

    private val relayPathPrefix = Regex("^/h/[A-Za-z0-9_-]{8,}(?=/v1/)")
    private val relayUrlPrefix = Regex("^(https?://[^/]+)/h/[A-Za-z0-9_-]{8,}(?=/v1/)")

    private fun stripRelayPath(path: String): String = relayPathPrefix.replace(path, "")

    private fun stripRelayUrl(url: String): String {
        val m = relayUrlPrefix.find(url) ?: return url
        return m.groupValues[1] + url.substring(m.range.last + 1)
    }

    /** HTTP 走的实际 Core 入口：优先当前连接入口；中继只转 Noise，去掉 /h/<host_id> 才会被隧道拦截。 */
    private fun coreHttpBase(session: Session): String {
        val actual = actualTransportBase(graph.client.connectedBase, session.coreUrl) ?: session.coreUrl
        val base = runCatching { AuthApi.httpBase(actual) }.getOrNull()?.takeIf { it.isNotBlank() } ?: actual
        return (if (AuthApi.isRelay(base)) AuthApi.relayOrigin(base) else base).trimEnd('/')
    }

    private fun resolveHttpTarget(raw: String, session: Session): AuthedUrl.Target {
        val base = coreHttpBase(session)
        val clean = if (raw.startsWith("http://", true) || raw.startsWith("https://", true)) stripRelayUrl(raw) else stripRelayPath(raw)
        val origins = (listOf(session.coreUrl, base) + AuthApi.authBases(session.coreUrl))
            .mapNotNull { runCatching { AuthApi.normalize(it) }.getOrNull() }
            .filter { it.isNotBlank() }
        val t = AuthedUrl.resolve(clean, base, origins)
        return AuthedUrl.Target(stripRelayUrl(t.url), t.bearer)
    }

    override suspend fun httpRequest(method: String, path: String, headers: Map<String, String>, auth: String, body: ByteArray?, timeoutMs: Long?): HttpResult {
        val cleanPath = ShellContract.sanitizePath(path) ?: throw IllegalArgumentException("bad path")
        val timeout = (timeoutMs ?: 30_000L).coerceAtLeast(1)
        val client = if (timeout != 30_000L) graph.http.newBuilder().callTimeout(timeout, java.util.concurrent.TimeUnit.MILLISECONDS).build() else graph.http
        val m = method.uppercase()
        suspend fun send(session: Session, target: AuthedUrl.Target, tokenOverride: String?): HttpResult {
            val token = if (auth == "none" || !target.bearer) null else (tokenOverride ?: session.accessToken)
            val hdrs = sanitizedHeaders(headers, if (target.bearer) auth else "none", token)
            val builder = Request.Builder().url(target.url).apply { for ((k, v) in hdrs) header(k, v) }
            val request = when (m) {
                "GET", "HEAD" -> builder.method(m, null).build()
                else -> {
                    val media = hdrs.entries.firstOrNull { it.key.equals("Content-Type", true) }?.value?.toMediaType() ?: "application/octet-stream".toMediaType()
                    builder.method(m, (body ?: ByteArray(0)).toRequestBody(media)).build()
                }
            }
            return try {
                withTimeout(timeout + 1_000) {
                    client.newCall(request).await { r: Response ->
                        val bytes = if (m == "HEAD") ByteArray(0) else (r.body?.bytes() ?: ByteArray(0))
                        val hmap = LinkedHashMap<String, String>()
                        for (i in 0 until r.headers.size) hmap[r.headers.name(i)] = r.headers.value(i)
                        HttpResult(r.code, hmap, bytes)
                    }
                }
            } catch (e: TimeoutCancellationException) {
                throw java.util.concurrent.TimeoutException("timeout")
            }
        }
        var session = graph.store.session() ?: throw AuthException(401, "no session")
        var target = resolveHttpTarget(cleanPath, session)
        if (cleanPath.startsWith("http", ignoreCase = true) && !target.bearer) throw IllegalArgumentException("foreign host")
        val token = if (auth == "none") null else session.accessToken
        var res = send(session, target, token)
        if (res.status == 401 && auth == "session") {
            if (!refreshAuthAfter401(token)) throw AuthException(401, "unauthorized")
            session = graph.store.session() ?: throw AuthException(401, "no session")
            target = resolveHttpTarget(cleanPath, session)
            res = send(session, target, session.accessToken)
            if (res.status == 401) throw AuthException(401, "unauthorized")
        }
        return res
    }

    override fun sendBinary(bytes: ByteArray): Boolean = graph.client.sendBinary(bytes)

    override fun openWs(
        id: String,
        path: String,
        protocols: List<String>,
        onOpen: (String) -> Unit,
        onMessage: (String?, ByteArray?) -> Unit,
        onClose: (Int, String) -> Unit,
        onError: (String, String) -> Unit,
    ): Boolean {
        val cleanPath = ShellContract.sanitizePath(path) ?: return false
        val session = graph.store.session() ?: return false
        val tunnel = Tunnel.current
        if (tunnel != null && Regex("^/v1/(ws(\\?|$)|browser/(websockify|screencast)(\\?|$))").containsMatchIn(cleanPath)) {
            try {
                val handle = tunnel.openWs(cleanPath, protocols, object : Tunnel.WsSink {
                    override fun open(protocol: String) = onOpen(protocol)
                    override fun message(text: String?, bytes: ByteArray?) = onMessage(text, bytes)
                    override fun closed(code: Int) = if (code == 1000) onClose(code, "") else onError("network", "ws closed $code")
                })
                wsHandlers[id] = "tunnel"
                tunnelHandles[id] = handle
                return true
            } catch (_: RuntimeException) {
                // 隧道开不了时回落到直连
            }
        }
        val target = AuthedUrl.of(cleanPath, session.coreUrl)
        if (cleanPath.startsWith("http", true) && !target.bearer) return false
        val url = target.url.replaceFirst("^http://", "ws://").replaceFirst("^https://", "wss://")
        val req = Request.Builder().url(url).apply {
            if (target.bearer) header("Authorization", "Bearer ${session.accessToken}")
            if (protocols.isNotEmpty()) header("Sec-WebSocket-Protocol", protocols.joinToString(","))
        }.build()
        val client = graph.http.newBuilder().readTimeout(0, java.util.concurrent.TimeUnit.MILLISECONDS).build()
        val ws = client.newWebSocket(req, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                val proto = response.header("Sec-WebSocket-Protocol") ?: protocols.firstOrNull().orEmpty()
                onOpen(proto)
            }
            override fun onMessage(webSocket: WebSocket, text: String) = onMessage(text, null)
            override fun onMessage(webSocket: WebSocket, bytes: okio.ByteString) = onMessage(null, bytes.toByteArray())
            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(code, reason); onClose(code, reason)
            }
            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) = onClose(code, reason)
            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) = onError("network", t.message ?: "")
        })
        wsHandlers[id] = "direct"
        directWs[id] = ws
        return true
    }

    private val tunnelHandles = ConcurrentHashMap<String, Tunnel.WsHandle>()
    private val directWs = ConcurrentHashMap<String, WebSocket>()

    override fun wsSend(id: String, bytes: ByteArray?, text: Boolean): Boolean {
        tunnelHandles[id]?.let { h ->
            if (text) h.send(String(bytes ?: ByteArray(0), Charsets.UTF_8), null) else h.send(null, bytes ?: ByteArray(0))
            return true
        }
        directWs[id]?.let { ws ->
            return if (text) ws.send(String(bytes ?: ByteArray(0), Charsets.UTF_8)) else ws.send(okio.ByteString.Companion.of(*(bytes ?: ByteArray(0))))
        }
        return false
    }

    override fun wsClose(id: String, code: Int?, reason: String?) {
        tunnelHandles.remove(id)?.close()
        directWs.remove(id)?.close(code ?: 1000, reason)
        wsHandlers.remove(id)
    }

    override suspend fun authLogin(base: String, nodeId: String?, displayName: String?, deviceFamily: String?, bound: String?): JsonObject {
        val normalized = AuthApi.normalize(base)
        val auth = graph.auth.loginBridge(normalized, nodeId?.takeIf { it.isNotBlank() } ?: graph.nodeId,
            displayName?.takeIf { it.isNotBlank() } ?: graph.displayName, deviceFamily, bound)
        return acceptAuth(auth, rebind = true)
    }

    override suspend fun authDevice(secret: String, base: String?, nodeId: String?, displayName: String?, bound: String?): JsonObject {
        val coreBase = base?.takeIf { it.isNotBlank() }?.let { AuthApi.normalize(it) }
            ?: graph.savedCoreUrl() ?: AuthApi.override() ?: AuthApi.DEFAULT_CORE_URL
            ?: throw IllegalArgumentException("no core base")
        val auth = graph.auth.deviceBridge(coreBase, secret, nodeId?.takeIf { it.isNotBlank() } ?: graph.nodeId,
            displayName?.takeIf { it.isNotBlank() } ?: graph.displayName, bound)
        return acceptAuth(auth, rebind = auth.session.hostId.isNotBlank())
    }

    /** 与当前绑定同一台（或还没绑定）才立刻提交；候选登录只暂存完整凭据，等页面 session.save 确认。 */
    private fun acceptAuth(auth: dev.yoli.pam.net.BridgeAuth, rebind: Boolean): JsonObject {
        val s = auth.session
        val boundNow = graph.store.boundHost.ifBlank { graph.store.session()?.hostId.orEmpty() }
        val sameBinding = GraphTransportHost.authCommitsImmediately(boundNow, s.hostId)
        val public = nativeSessionOf(s)
        val full = JsonObject(public + ("refresh_token" to JsonPrimitive(auth.refreshToken)) + ("device_secret" to JsonPrimitive(auth.deviceSecret)))
        if (!sameBinding) {
            pendingAuth = full
            return JsonObject(public + ("__pending_auth" to JsonPrimitive(true)))
        }
        pendingAuth = null
        AuthApi.noteTicket(auth.refreshToken, auth.deviceSecret)
        graph.store.saveSession(s, rebind = rebind)
        graph.store.pendingJoin = null
        graph.joinError.value = null
        graph.joinErrorCode.value = null
        graph.joinProgress.value = dev.yoli.pam.net.JoinProgress.Idle
        graph.client.reconnectNow()
        return public
    }

    override suspend fun authRefresh(): JsonObject {
        val s = graph.store.session() ?: throw AuthException(401, "no session")
        if (s.refreshToken.isBlank()) throw AuthException(401, "no refresh token")
        val fresh = graph.auth.refresh(s.coreUrl, s.refreshToken, graph.nodeId)
        graph.store.saveSession(fresh)
        return nativeSessionOf(fresh)
    }

    override suspend fun authJoin(link: String, nodeId: String?, displayName: String?, platform: String?): JsonObject {
        if (JoinLink.parse(link) == null) throw IllegalArgumentException("bad join link")
        if (!graph.join(link)) throw IllegalArgumentException("bad join link")
        val deadline = System.currentTimeMillis() + 25_000
        var joined = false
        try {
            while (System.currentTimeMillis() < deadline) {
                val st = graph.client.state.value
                if (st is ConnState.Connected) {
                    graph.store.session()?.let { joined = true; return nativeSessionOf(it) }
                }
                if (st is ConnState.JoinRejected) throw RpcException(st.code, st.message)
                if (st is ConnState.Removed) throw dev.yoli.pam.net.DeviceRemovedException()
                if (st is ConnState.Outdated) throw RpcException(if (st.side == "core") "core_too_old" else "client_too_old")
                if (st is ConnState.WrongCore) throw dev.yoli.pam.net.WrongCoreException(st.hostId)
                val errCode = graph.joinErrorCode.value
                if (errCode != null && graph.joinProgress.value == dev.yoli.pam.net.JoinProgress.Unreachable) {
                    throw RpcException(errCode)
                }
                kotlinx.coroutines.delay(200)
            }
            throw RpcException("timeout", "join timeout")
        } finally {
            if (!joined) {
                graph.store.pendingJoin = null
                runCatching { graph.wakeJoinStoppedAndReconnect() }
            }
        }
    }

    override fun authCancel(id: String?) {}

    override fun observe(
        scope: CoroutineScope,
        onEvent: (JsonObject) -> Unit,
        onState: (JsonObject) -> Unit,
        onHello: (JsonObject) -> Unit,
        onSession: (JsonObject?) -> Unit,
    ) {
        graph.store.onSessionChanged = { s ->
            scope.launch { onSession(s?.let { nativeSessionOf(it) }) }
        }
        scope.launch {
            graph.client.events.collect { ev ->
                val frame = buildJsonObject {
                    put("event", ev.event)
                    put("payload", ev.payload)
                    put("seq", ev.seq ?: 0L)
                    put("ts_ms", ev.tsMs ?: System.currentTimeMillis())
                }
                onEvent(frame)
            }
        }
        scope.launch {
            graph.client.state.collect { st ->
                onState(statusSnapshot())
                if (st is ConnState.Connected) {
                    onHello(helloFor(st))
                }
            }
        }
    }

    override fun isCoreUrl(url: String): Boolean = runCatching {
        val text = url.trim()
        if (!text.startsWith("http://", true) && !text.startsWith("https://", true)) return@runCatching false
        val clean = ShellContract.sanitizePath(text) ?: return@runCatching false
        val s = graph.store.session() ?: return@runCatching false
        AuthApi.sendsTokenTo(s.coreUrl, clean)
    }.getOrDefault(false)

    companion object {
        /** 绑定为空 / 对方无 host_id / 同一台 Familiar 才立刻提交，否则暂存为候选登录。 */
        fun authCommitsImmediately(boundNow: String, hostId: String): Boolean {
            val b = boundNow.trim().lowercase()
            val h = hostId.trim().lowercase()
            return b.isBlank() || h.isBlank() || b == h
        }

        fun pendingMatches(pending: JsonObject, base: String, hostId: String): Boolean {
            val ph = pending.jStr("host_id").orEmpty()
            if (ph.isNotBlank() && hostId.isNotBlank() && !ph.equals(hostId, ignoreCase = true)) return false
            val pb = pending.jStr("base")?.let { runCatching { AuthApi.normalize(it) }.getOrNull() }.orEmpty()
            val nb = base.takeIf { it.isNotBlank() }?.let { runCatching { AuthApi.normalize(it) }.getOrNull() }.orEmpty()
            if (pb.isNotBlank() && nb.isNotBlank() && pb != nb) return false
            return true
        }

        /** hello_ok 交给页面前剔除的协议信封与原生独占凭据控制面；其余公开字段全部透传，不维护字段白名单。 */
        private val HELLO_PRIVATE_KEYS = setOf("type", "auth", "refresh_token", "device_secret", "access_token")

        /** transport.hello = 原始 hello_ok 全部公开字段（剔除 type 与原生凭据控制面）+ 合约要求的 coreId/seq/last_seq/平台/重启/命名等校正字段。 */
        fun helloPayload(
            raw: JsonObject?,
            coreId: String,
            helloSeq: Long,
            lastSeq: Long,
            namingAsked: Boolean?,
            credentialMasking: Boolean?,
            restarting: String?,
            nowMs: Long,
            platform: String,
        ): JsonObject = buildJsonObject {
            raw?.forEach { (k, v) -> if (k !in HELLO_PRIVATE_KEYS) put(k, v) }
            put("coreId", coreId.ifBlank { raw?.jStr("core_id").orEmpty() })
            put("seq", helloSeq)
            put("last_seq", lastSeq)
            if (raw?.get("resync") == null && raw?.jBool("reset") == true) put("resync", true)
            put("naming_asked", (namingAsked ?: raw?.jBool("naming_asked"))?.let { JsonPrimitive(it) } ?: JsonNull)
            put("credential_masking", (credentialMasking ?: raw?.jBool("credential_masking"))?.let { JsonPrimitive(it) } ?: JsonNull)
            if (raw?.containsKey("restarting") != true && restarting != null) put("restarting", restarting)
            put("now_ms", raw?.jLong("now_ms") ?: nowMs)
            put("platform", raw?.jStr("platform") ?: platform)
            raw?.jStr("host_id")?.takeIf { it.isNotBlank() }?.let { put("host_id", it) }
            raw?.jStr("role")?.takeIf { it.isNotBlank() }?.let { put("role", it) }
        }
    }

    override suspend fun mintFileTicket(path: String): String? = runCatching {
        graph.client.request("auth.url_ticket", buildJsonObject { put("path", path.substringBefore('?')) }, timeoutMs = 5_000, waitConnectedMs = 0).jStr("ticket")
    }.getOrNull()?.takeIf { it.isNotBlank() }

    private fun resolveCoreHttpUrl(path: String, session: Session): String {
        val base = coreHttpBase(session)
        val clean = if (path.startsWith("http://", true) || path.startsWith("https://", true)) stripRelayUrl(path) else stripRelayPath(path)
        return if (clean.startsWith("http://", true) || clean.startsWith("https://", true)) clean else base + clean
    }

    override suspend fun downloadFile(path: String, name: String, key: String, headers: Map<String, String>, onProgress: (Int) -> Unit): JsonObject {
        var session = graph.store.session() ?: return buildJsonObject { put("ok", false); put("reason", "auth") }
        val clean = ShellContract.filePathForOpen(path)
            ?: return buildJsonObject { put("ok", false); put("reason", "other") }
        val safeName = FileTransfer.safeName(name)
        val safeKey = FileTransfer.safeName(key)
        val outDir = File(graph.app.cacheDir, "shell-files/$safeKey").apply { mkdirs() }
        val out = File(outDir, safeName)
        val part = File(outDir, safeName + ".part")
        // 页面 headers 里的 Authorization / 令牌一概不转发；只留无凭据的业务头（Range 等）
        val forbidden = setOf("authorization", "cookie", "x-pam-local", "x-pam-bulk", "host", "content-length")
        val client = graph.http.newBuilder().callTimeout(10 * 60_000L, java.util.concurrent.TimeUnit.MILLISECONDS).build()
        class Attempt(val result: JsonObject?, val retryAuth: Boolean)
        suspend fun tryDownload(s: Session, ticket: String?): Attempt {
            val baseUrl = resolveCoreHttpUrl(clean, s)
            val url = if (ticket != null) ShellContract.appendTicket(baseUrl, ticket) else baseUrl
            if (listOf("access_token=", "refresh_token=", "device_secret=", "auth_token=", "pairing_token=", "password=")
                    .any { url.contains(it, ignoreCase = true) }) {
                return Attempt(buildJsonObject { put("ok", false); put("reason", "other") }, false)
            }
            val builder = Request.Builder().url(url)
            if (ticket == null) builder.header("Authorization", "Bearer ${s.accessToken}")
            for ((k, v) in headers) if (k.lowercase() !in forbidden && v.isNotBlank() && !v.contains('\n')) builder.header(k, v)
            return withTimeout(10 * 60_000L) {
                client.newCall(builder.build()).await { r: Response ->
                    val status = r.code
                    if (status != 200 && status != 206) {
                        r.close()
                        if (status == 401) return@await Attempt(null, true)
                        val reason = when (status) {
                            403 -> "auth"
                            404 -> "gone"
                            in 500..599 -> "network"
                            else -> "other"
                        }
                        return@await Attempt(buildJsonObject { put("ok", false); put("reason", reason) }, false)
                    }
                    val total = r.body?.contentLength() ?: -1L
                    r.body?.byteStream()?.use { input ->
                        part.parentFile?.mkdirs()
                        part.outputStream().use { output ->
                            val buf = ByteArray(64 * 1024)
                            var done = 0L
                            var lastPct = -1
                            while (true) {
                                val n = input.read(buf)
                                if (n <= 0) break
                                output.write(buf, 0, n)
                                done += n
                                val pct = if (total > 0) ((done * 100) / total).toInt().coerceIn(0, 100) else 0
                                if (pct != lastPct) { lastPct = pct; onProgress(pct) }
                            }
                        }
                    }
                    if (total > 0 && part.length() != total) {
                        part.delete()
                        return@await Attempt(buildJsonObject { put("ok", false); put("reason", "size") }, false)
                    }
                    out.delete()
                    if (!part.renameTo(out)) {
                        part.delete()
                        return@await Attempt(buildJsonObject { put("ok", false); put("reason", "other") }, false)
                    }
                    val ext = safeName.substringAfterLast('.', "").lowercase()
                    Attempt(buildJsonObject {
                        put("ok", true)
                        put("path", out.absolutePath)
                        put("mime", FileTransfer.mimeOf(ext))
                        put("size", out.length())
                    }, false)
                }
            }
        }
        var ticket = mintFileTicket(clean.substringBefore('?'))
        var attempt = 0
        return try {
            while (true) {
                val r = tryDownload(session, ticket)
                if (!r.retryAuth) return r.result ?: buildJsonObject { put("ok", false); put("reason", "other") }
                if (attempt >= 1) return buildJsonObject { put("ok", false); put("reason", "auth") }
                val failedToken = if (ticket == null) session.accessToken else null
                if (!refreshAuthAfter401(failedToken)) return buildJsonObject { put("ok", false); put("reason", "auth") }
                session = graph.store.session() ?: return buildJsonObject { put("ok", false); put("reason", "auth") }
                if (ticket != null) ticket = mintFileTicket(clean.substringBefore('?'))
                attempt++
            }
            @Suppress("UNREACHABLE_CODE") throw IllegalStateException("unreachable")
        } catch (e: CancellationException) {
            part.delete()
            throw e
        } catch (e: IOException) {
            part.delete()
            buildJsonObject { put("ok", false); put("reason", "network") }
        } catch (e: RpcException) {
            part.delete()
            buildJsonObject { put("ok", false); put("reason", ShellContract.fileReason(e.code)) }
        } catch (e: AuthException) {
            part.delete()
            buildJsonObject { put("ok", false); put("reason", "auth") }
        } catch (e: AuthZException) {
            part.delete()
            buildJsonObject { put("ok", false); put("reason", "auth") }
        } catch (e: DeviceRemovedException) {
            part.delete()
            buildJsonObject { put("ok", false); put("reason", "auth") }
        } catch (e: WrongCoreException) {
            part.delete()
            buildJsonObject { put("ok", false); put("reason", "auth") }
        } catch (e: java.util.concurrent.TimeoutException) {
            part.delete()
            buildJsonObject { put("ok", false); put("reason", "network") }
        } catch (e: RuntimeException) {
            part.delete()
            buildJsonObject { put("ok", false); put("reason", "network") }
        }
    }
}
