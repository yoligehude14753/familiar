// 「装到我的服务器」的网络部分：中继 /join /wait（relay/worker.js）、下载安装脚本、claim 首次登录（同 web lib/ownMachine.ts claimLogin / adopt）。
// claim 登录：钉 core_pub 握 Noise（<relay>/h/<host_id>/v1/noise），msg3 的 hello 不带 access_token、改带 claim → hello_ok.auth 拿令牌；
// 握手公钥不是 core_pub 时 NoiseWebSocket 不发 msg3，claim 不会落到别的公钥上。/wait 在 register 就返回、Core 的中继长连接可能还没起：
// closed / timeout 在 60 s 内隔 2 s 重试（同 web adopt）。成功后存会话（coreUrl = 中继入口，名册中继排第一）、登记入口、立刻重连。
package dev.yoli.pam.ownmachine

import dev.yoli.pam.Graph
import dev.yoli.pam.R
import dev.yoli.pam.data.Session
import dev.yoli.pam.net.AuthApi
import dev.yoli.pam.net.NoiseWebSocket
import dev.yoli.pam.net.NoiseXX
import dev.yoli.pam.proto.FrameCodec
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.coroutines.resume

class HttpRelayApi(http: OkHttpClient, override val baseUrl: String = OwnMachineInstaller.RELAY_URL) : RelayApi {
    private val http = http.newBuilder().readTimeout(40, TimeUnit.SECONDS).build()

    override suspend fun join(): String = withContext(Dispatchers.IO) {
        val req = Request.Builder().url("$baseUrl/join").post("".toRequestBody(null)).addHeader("X-Platform-Token", PLATFORM_TOKEN).build()
        http.newCall(req).execute().use { r ->
            val code = runCatching { (FrameCodec.json.parseToJsonElement(r.body?.string().orEmpty()) as JsonObject).str("code") }.getOrNull()
            if (r.code != 200 || code == null || !OwnMachineInstaller.validCode(code))
                throw InstallFailure.Relay(if (r.code == 429) tr(R.string.oms_msg_join_rate) else tr(R.string.oms_msg_join_fail_fmt, r.code))
            code
        }
    }

    override suspend fun wait(code: String): RelayWait = withContext(Dispatchers.IO) {
        val url = "$baseUrl/wait?code=" + java.net.URLEncoder.encode(code, "UTF-8")
        http.newCall(Request.Builder().url(url).build()).execute().use { r -> parseWait(r.code, r.body?.string().orEmpty()) }
    }

    companion object {
        val PLATFORM_TOKEN: String get() = dev.yoli.pam.Endpoints.joinToken()

        /** /wait 回包 → 结果（同 Mac HTTPOwnMachineRelay.wait + web waitReady：410 过期、404 没这个码、error 带脚本上报的原因） */
        fun parseWait(status: Int, body: String): RelayWait {
            if (status == 410) return RelayWait.Expired
            val o = runCatching { FrameCodec.json.parseToJsonElement(body) as JsonObject }.getOrNull()
            return when (o?.str("status")) {
                "ready" -> {
                    val h = o.str("host_id")?.takeIf { Regex("^[a-z2-7]{16}$").matches(it) } ?: throw InstallFailure.Relay(tr(R.string.oms_msg_wait_fail_fmt, status))
                    RelayWait.Ready(h, o.str("core_pub") ?: o.str("pubkey") ?: "")
                }
                "pending" -> RelayWait.Pending
                "expired" -> RelayWait.Expired
                "not_found" -> RelayWait.NotFound
                "error" -> RelayWait.Error(o.str("reason")?.takeIf { it.isNotBlank() } ?: tr(R.string.oms_msg_wait_fail_fmt, status))
                else -> if (status == 404) RelayWait.NotFound else throw InstallFailure.Relay(tr(R.string.oms_msg_wait_fail_fmt, status))
            }
        }
    }
}

/** 公网入口的 install_core.sh：手机下载再传上去（服务器不一定能直连这个地址；同 Mac bundledScript 的下载兜底） */
suspend fun downloadInstallScript(http: OkHttpClient, url: String = OwnMachineInstaller.INSTALL_URL): ByteArray = withContext(Dispatchers.IO) {
    try {
        http.newCall(Request.Builder().url(url).build()).execute().use { r ->
            val b = r.body?.bytes()
            if (r.code != 200 || b == null || b.size < 2 || b[0] != '#'.code.toByte() || b[1] != '!'.code.toByte()) throw InstallFailure.Script(tr(R.string.oms_msg_script_dl))
            b
        }
    } catch (e: java.io.IOException) { throw InstallFailure.Script(tr(R.string.oms_msg_script_dl)) }
}

object ClaimLogin {
    class ClaimError(val code: String) : Exception("claim_$code")

    /** hello_ok / error 帧 → 结果：auth 对象、错误码，或 null（不是这两种帧，接着等） */
    fun parseFrame(text: String, hostId: String, corePub: String): Result<JsonObject>? {
        val f = runCatching { FrameCodec.json.parseToJsonElement(text) as JsonObject }.getOrNull() ?: return null
        return when (f.str("type")) {
            "error" -> {
                val c = (f["error"] as? JsonObject)?.str("code") ?: f.str("code") ?: ""
                Result.failure(ClaimError(if (c == "bad_request") "bad_input" else if (Regex("unauthor|auth|claim", RegexOption.IGNORE_CASE).containsMatchIn(c)) "unauthorized" else "closed"))
            }
            "hello_ok" -> {
                val a = f["auth"] as? JsonObject
                when {
                    a?.str("access_token") == null || a.str("refresh_token") == null -> Result.failure(ClaimError("bad_reply"))
                    (a.str("core_pub")?.let { it != corePub } == true) || (a.str("host_id")?.let { it != hostId } == true) -> Result.failure(ClaimError("host_mismatch"))
                    else -> Result.success(a)
                }
            }
            else -> null
        }
    }

    fun hello(claim: String, nodeId: String, displayName: String): String = buildJsonObject {
        put("type", "hello"); put("claim", claim); put("node_id", nodeId); put("platform", "android")
        put("display_name", displayName); put("device_family", "phone"); put("last_seq", 0); put("route", "relay"); put("connection_role", "control")
    }.toString()

    /** 一次 claim 登录；成功返回 hello_ok.auth */
    suspend fun once(http: OkHttpClient, p: Pairing, nodeId: String, displayName: String, timeoutMs: Long = 20_000): JsonObject {
        if (!OwnMachineInstaller.verifyHostId(p.hostId, p.corePub)) throw ClaimError("host_mismatch")
        val pin = OwnMachineInstaller.decodeB64u(p.corePub)?.takeIf { it.size == 32 } ?: throw ClaimError("bad_input")
        val url = AuthApi.wsUrl(p.entryUrl, noise = true)
        val r = withTimeoutOrNull(timeoutMs) {
            suspendCancellableCoroutine<Result<JsonObject>> { cont ->
                val done = AtomicBoolean(false)
                var sock: NoiseWebSocket? = null
                fun finish(v: Result<JsonObject>) { if (done.compareAndSet(false, true)) { runCatching { sock?.close(1000, null) }; cont.resume(v) } }
                sock = NoiseWebSocket(http, url, pin, object : WebSocketListener() {
                    override fun onOpen(webSocket: WebSocket, response: Response) { if (!done.get()) webSocket.send(hello(p.claim, nodeId, displayName)) }
                    override fun onMessage(webSocket: WebSocket, text: String) { parseFrame(text, p.hostId, p.corePub)?.let(::finish) }
                    override fun onClosed(webSocket: WebSocket, code: Int, reason: String) =
                        finish(Result.failure(ClaimError(when (code) { NoiseXX.PIN_MISMATCH -> "pin_mismatch"; 4401 -> "unauthorized"; else -> "closed" })))
                    override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) = finish(Result.failure(ClaimError("closed")))
                })
                cont.invokeOnCancellation { runCatching { sock?.cancel() } }
            }
        } ?: throw ClaimError("timeout")
        return r.getOrThrow()
    }

    /** 新机器第一次登录 + 存会话 + 登记入口（同 web adopt）；失败抛 [InstallFailure.Claim] */
    suspend fun adopt(g: Graph, p: Pairing, retryForMs: Long = 60_000) {
        val deadline = System.currentTimeMillis() + retryForMs
        var auth: JsonObject? = null
        while (auth == null) {
            try { auth = once(g.http, p, g.nodeId, g.displayName) }
            catch (e: CancellationException) { throw e }
            catch (e: ClaimError) {
                if (e.code !in setOf("closed", "timeout") || System.currentTimeMillis() >= deadline) throw InstallFailure.Claim(claimText(e.code))
                delay(2_000)
            }
        }
        AuthApi.clearTicket() // 换主机：旧主机的 refresh_token / device_secret 不带到新主机
        g.store.saveSession(sessionOf(g.auth, p, auth), rebind = true) // 明确加入这台 Familiar：覆盖设备绑定
        g.adoptOwnMachine(p.hostId, p.corePub, p.relayUrl)
    }

    /** hello_ok.auth → 会话：coreUrl = 中继入口，名册里它排第一，钉 core_pub */
    fun sessionOf(api: AuthApi, p: Pairing, auth: JsonObject): Session {
        val s = api.parseSession(p.entryUrl, auth)
        return s.copy(roster = listOf(p.entryUrl) + s.roster.filter { it.trimEnd('/') != p.entryUrl }, corePub = p.corePub,
            rosterKinds = s.rosterKinds + (p.entryUrl to "relay"))
    }

    fun claimText(code: String): String = when (code) {
        "unauthorized" -> tr(R.string.oms_claim_unauthorized)
        "pin_mismatch", "host_mismatch" -> tr(R.string.oms_msg_host_id)
        else -> tr(R.string.oms_claim_failed_fmt, code)
    }
}
