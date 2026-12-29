// Android 原生壳 ↔ React WebView 的合约 v1（proto/shell_transport.json 的 Kotlin 镜像）。
// 页面 → 原生：window.webkit.messageHandlers.pam.postMessage 的 Promise shim（见 ShellWebHost）；
// 原生 → 页面：window.__pamBridgePush({channel,data}) → window.pamNative.on* 回调。
// 消息名 / 能力 / 结构化错误码 / session.clear 回执与 W5-T1 完全一致；令牌永不出现在 URL。
package dev.yoli.pam.shell

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put

/** 壳层边界调用的收口：只捕获已知的传输/鉴权/网络/参数/运行时异常，不让 Throwable/Exception 吞掉进程级错误。 */
internal suspend fun <T> shellTrySuspend(block: suspend () -> T): Pair<T?, JsonObject?> = try {
    block() to null
} catch (e: kotlinx.coroutines.TimeoutCancellationException) {
    null to ShellContract.errorOf(e)
} catch (e: kotlinx.coroutines.CancellationException) {
    null to ShellContract.error("cancelled")
} catch (e: java.io.IOException) {
    null to ShellContract.errorOf(e)
} catch (e: dev.yoli.pam.net.RpcException) {
    null to ShellContract.errorOf(e)
} catch (e: dev.yoli.pam.net.AuthException) {
    null to ShellContract.errorOf(e)
} catch (e: dev.yoli.pam.net.AuthZException) {
    null to ShellContract.errorOf(e)
} catch (e: dev.yoli.pam.net.WrongCoreException) {
    null to ShellContract.errorOf(e)
} catch (e: dev.yoli.pam.net.DeviceRemovedException) {
    null to ShellContract.errorOf(e)
} catch (e: java.util.concurrent.TimeoutException) {
    null to ShellContract.errorOf(e)
} catch (e: RuntimeException) {
    null to ShellContract.errorOf(e)
}

internal fun <T> shellTrySync(block: () -> T): Pair<T?, JsonObject?> = try {
    block() to null
} catch (e: java.io.IOException) {
    null to ShellContract.errorOf(e)
} catch (e: dev.yoli.pam.net.RpcException) {
    null to ShellContract.errorOf(e)
} catch (e: dev.yoli.pam.net.AuthException) {
    null to ShellContract.errorOf(e)
} catch (e: dev.yoli.pam.net.AuthZException) {
    null to ShellContract.errorOf(e)
} catch (e: dev.yoli.pam.net.WrongCoreException) {
    null to ShellContract.errorOf(e)
} catch (e: dev.yoli.pam.net.DeviceRemovedException) {
    null to ShellContract.errorOf(e)
} catch (e: java.util.concurrent.TimeoutException) {
    null to ShellContract.errorOf(e)
} catch (e: RuntimeException) {
    null to ShellContract.errorOf(e)
}

internal fun JsonObject.jStr(key: String): String? = (this[key] as? JsonPrimitive)?.takeIf { it.isString }?.content
internal fun JsonObject.jAnyStr(key: String): String? = (this[key] as? JsonPrimitive)?.takeIf { !it.isString || it.isString }?.content?.takeIf { it != "null" }
internal fun JsonObject.jLong(key: String): Long? = (this[key] as? JsonPrimitive)?.longOrNull
internal fun JsonObject.jBool(key: String): Boolean? = (this[key] as? JsonPrimitive)?.booleanOrNull
internal fun JsonObject.jObj(key: String): JsonObject? = this[key] as? JsonObject
internal fun JsonObject.jArr(key: String): JsonArray? = this[key] as? JsonArray
internal fun JsonArray.jStrings(): List<String> = mapNotNull { (it as? JsonPrimitive)?.takeIf { p -> p.isString }?.content }
internal fun JsonArray.jObjects(): List<JsonObject> = mapNotNull { it as? JsonObject }

/** 合约 v1 的常量与纯函数。所有桥接入口共享这一份，不各自拼字符串。 */
object ShellContract {
    const val PROTOCOL = 1
    const val PLATFORM = "android"
    const val BOOT_CACHE_KEY = "pam.boot.v1"

    /** 本壳声明的能力（proto/shell_transport.json shell 能力名）。 */
    val CAPABILITIES: List<String> = listOf(
        "native_transport", "node_projects", "files", "custom_entry", "share_code",
        "app_lock", "first_run", "own_machine_ssh", "device_verify", "native_notify", "mic",
    )

    /** 合约 v1 的页面 → 原生消息（T2 契约表）。 */
    val NATIVE_TYPES: Set<String> = setOf(
        "ready", "session.save", "session.clear",
        "transport.start", "transport.stop", "transport.status", "transport.rpc", "transport.cancel",
        "transport.http.open", "transport.http.chunk", "transport.http.end", "transport.http.ack", "transport.http.cancel",
        "transport.binary", "transport.ws.open", "transport.ws.send", "transport.ws.close",
        "transport.auth.login", "transport.auth.device", "transport.auth.refresh", "transport.auth.join", "transport.auth.cancel",
        "node.projects.get", "node.projects.add", "node.projects.remove",
        "ownmachine.ssh.status", "ownmachine.ssh.start", "ownmachine.ssh.cancel", "ownmachine.ssh.retry",
        "ownmachine.ssh.trust_host_key", "ownmachine.ssh.engine_plan", "ownmachine.ssh.engine_install",
        "ownmachine.ssh.engine_cancel", "ownmachine.ssh.engine_start", "ownmachine.ssh.engine_skip",
        "ownmachine.ssh.model_test", "ownmachine.ssh.finish", "ownmachine.ssh.forget_pending",
    )

    /** 统一 React 页面仍会用到的旧壳消息（app/update/permissions/files/ownmachine.open 等）。 */
    val LEGACY_TYPES: Set<String> = setOf(
        "app.get", "update.get", "update.check", "update.install", "update.connected",
        "permissions.get", "permissions.open", "window.show", "url.open",
        "share.pending.set", "share.pending.clear", "clipboard.share_code",
        "firstopen.entry", "firstopen", "firstopen.show", "firstopen.done", "session.retry", "reset",
        "file.open", "file.reveal", "file.drag", "file.evict",
        "entry.custom.set", "tab_order.set", "notify.prefs.set", "notify.auth.request",
        "exec_mode.confirmation.get", "exec_mode.confirmation.save",
        "app_lock.get", "app_lock.set", "app_lock.verify", "device.verify",
        "permissions.blocked.add", "permissions.remove", "permissions.blocked.remove",
        "permissions.blocked_apps.add", "permissions.blocked_apps.remove", "app.relaunch",
        "ownmachine.open", "ready",
    )

    val SUPPORTED_TYPES: Set<String> = NATIVE_TYPES + LEGACY_TYPES

    val ERROR_CODES: Set<String> = setOf(
        "timeout", "offline", "disconnected", "cancelled", "canceled", "bad_request",
        "unsupported", "not_supported", "unauthorized", "token_invalid", "token_expired",
        "device_revoked", "device_removed", "needs_join", "lan_only", "too_many",
        "wrong_core", "core_too_old", "client_too_old", "clear_failed", "session_save_failed",
        "bridge_rejected", "bridge_unavailable", "protocol_mismatch", "invalid_session",
        "pin_mismatch", "network", "too_large", "overloaded", "unknown",
    )

    fun parse(text: String): JsonObject? = runCatching { FrameJson.parseToJsonElement(text) as? JsonObject }.getOrNull()
    private val FrameJson = Json { ignoreUnknownKeys = true; encodeDefaults = true; explicitNulls = false }

    fun encode(value: JsonElement): String = value.toString()

    /** 成功回执：{ok:true} + 附加字段。 */
    fun ok(vararg fields: Pair<String, JsonElement>): JsonObject = buildJsonObject {
        put("ok", true)
        for ((k, v) in fields) put(k, v)
    }

    fun ok(fields: Map<String, JsonElement>): JsonObject = buildJsonObject {
        put("ok", true)
        for ((k, v) in fields) put(k, v)
    }

    /** 结构化错误：{ok:false, error:{code, message?, raw?, data?}}。 */
    fun error(code: String, message: String? = null, raw: String? = null, data: JsonObject? = null): JsonObject =
        buildJsonObject {
            put("ok", false)
            put("error", buildJsonObject {
                put("code", code)
                if (!message.isNullOrBlank()) put("message", message)
                if (!raw.isNullOrBlank()) put("raw", raw)
                if (data != null) put("data", data)
            })
        }

    fun errorJson(code: String, message: String? = null): JsonObject = error(code, message)

    fun errorOf(e: Throwable, fallback: String = "unknown"): JsonObject {
        val code = when (e) {
            is dev.yoli.pam.net.RpcException -> e.code.ifBlank { fallback }
            is dev.yoli.pam.net.AuthException -> when (e.status) {
                401 -> "unauthorized"
                403 -> "unauthorized"
                409 -> "wrong_core"
                429 -> "too_many"
                else -> fallback
            }
            is dev.yoli.pam.net.DeviceRemovedException -> "device_removed"
            is dev.yoli.pam.net.WrongCoreException -> "wrong_core"
            is java.util.concurrent.TimeoutException -> "timeout"
            is kotlinx.coroutines.TimeoutCancellationException -> "timeout"
            is kotlinx.coroutines.CancellationException -> "cancelled"
            is java.io.IOException -> "network"
            is IllegalArgumentException -> "bad_request"
            else -> fallback
        }
        val message = when (e) {
            is dev.yoli.pam.net.RpcException -> e.message
            is dev.yoli.pam.net.AuthException -> e.message
            is dev.yoli.pam.net.DeviceRemovedException -> "device_removed"
            is dev.yoli.pam.net.WrongCoreException -> "wrong_core"
            else -> e.message
        }
        val raw = (e as? dev.yoli.pam.net.RpcException)?.raw?.takeIf { it.isNotBlank() }
        return error(code, message, raw)
    }

    fun capabilitiesJson(): JsonArray = buildJsonArray { CAPABILITIES.forEach { add(JsonPrimitive(it)) } }

    fun transportDescriptor(): JsonObject = buildJsonObject {
        put("protocol", PROTOCOL)
        put("mode", "native")
        put("auth", buildJsonArray {
            listOf("login", "device", "refresh", "join").forEach { add(JsonPrimitive(it)) }
        })
        put("relay_tunnel", true)
        put("ws_tunnel", true)
    }

    /** 设备打开的路径白名单（同 mac FileOpen.swift）：只认 artifacts / files / exports，可带中继前缀 /h/<id>。 */
    private val FILE_PATH = Regex("^(?:/h/[A-Za-z0-9_-]{8,})?/v1/(?:artifacts/[^/]+/(?:file|member)|files/[^/]+(?:/member)?|exports/[^/]+)$")

    /**
     * file.open 的地址 → 规范 Core 相对路径（去 /h/<id>、去 access_token/refresh_token/device_secret 等查询参数、去 fragment）。
     * 任何带登录令牌的地址都不接受；只认白名单内的 /v1/... 路径。
     */
    fun filePathForOpen(raw: String): String? {
        val text = raw.trim()
        if (text.isEmpty()) return null
        val pathWithQuery = if (text.startsWith("http://", true) || text.startsWith("https://", true)) {
            val uri = runCatching { java.net.URI(text) }.getOrNull() ?: return null
            if (uri.rawUserInfo != null) return null
            (uri.rawPath ?: return null) + (uri.rawQuery?.let { "?$it" } ?: "")
        } else text.substringBefore('#')
        val pathPart = pathWithQuery.substringBefore('?')
        if (hasUnsafePathSegment(pathPart)) return null
        val corePath = pathPart.replace(Regex("^/h/[A-Za-z0-9_-]{8,}(?=/v1/)"), "")
        if (!FILE_PATH.matches(corePath)) return null
        val query = sanitizeQuery(pathWithQuery.substringAfter('?', ""))
        return if (query.isEmpty()) corePath else "$corePath?$query"
    }

    private val CREDENTIAL_PARAMS = setOf("access_token", "refresh_token", "auth_token", "device_secret", "pairing_token", "token", "password", "ticket", "join")

    /** 路径段含 ./..（含 %2e%2e 这类百分号编码）一律拒绝，防 OkHttp/Core 归一化后走错路径。 */
    fun hasUnsafePathSegment(path: String): Boolean {
        if (path.isEmpty()) return false
        val decoded = runCatching { java.net.URLDecoder.decode(path, "UTF-8") }.getOrDefault(path)
        return listOf(path, decoded).any { p ->
            p.split('/').any { seg -> seg == ".." || seg == "." }
        }
    }

    /** URL 的 query / fragment 里是否带登录凭据、旧票据或加入令牌（用于外部打开前的守卫）。 */
    fun carriesCredential(raw: String): Boolean {
        val text = raw.trim()
        if (text.isEmpty()) return false
        fun partHasCred(part: String): Boolean {
            if (part.isEmpty()) return false
            return part.split('&').any { pair ->
                val k = pair.substringBefore('=').lowercase()
                k in CREDENTIAL_PARAMS || k.contains("token") || k.contains("secret") || k == "ticket" || k == "join"
            }
        }
        val beforeHash = text.substringBefore('#')
        val query = beforeHash.substringAfter('?', "")
        val fragment = text.substringAfter('#', "")
        return partHasCred(query) || partHasCred(fragment)
    }

    /** 去掉查询串里的登录令牌 / 旧票据；保留 Range/版本等业务参数。 */
    fun sanitizeQuery(query: String): String {
        if (query.isEmpty()) return ""
        return query.split('&').filter { pair ->
            if (pair.isEmpty()) return@filter false
            val k = pair.substringBefore('=').lowercase()
            k !in CREDENTIAL_PARAMS && !k.contains("token") && !k.contains("secret") && !k.startsWith("ticket")
        }.joinToString("&")
    }


    /** 相对路径 / 同源绝对地址的净化：去 fragment、去查询串里的登录令牌（保留业务 query）。拒绝 // 与 .. 。 */
    fun sanitizePath(raw: String): String? {
        val text = raw.trim()
        if (text.isEmpty()) return null
        val noFrag = text.substringBefore('#')
        val qIdx = noFrag.indexOf('?')
        val pathPart = if (qIdx >= 0) noFrag.substring(0, qIdx) else noFrag
        val query = sanitizeQuery(if (qIdx >= 0) noFrag.substring(qIdx + 1) else "")
        val absolute = pathPart.startsWith("http://", true) || pathPart.startsWith("https://", true)
        if (absolute) {
            val uri = runCatching { java.net.URI(pathPart) }.getOrNull() ?: return null
            if (uri.rawUserInfo != null || uri.host.isNullOrBlank()) return null
            if (hasUnsafePathSegment(uri.rawPath ?: "")) return null
            val base = uri.scheme + "://" + uri.rawAuthority + (uri.rawPath ?: "")
            return if (query.isEmpty()) base else "$base?$query"
        }
        if (!pathPart.startsWith("/") || pathPart.startsWith("//") || hasUnsafePathSegment(pathPart)) return null
        return if (query.isEmpty()) pathPart else "$pathPart?$query"
    }

    /** 把一次性地址票据拼进 URL（保留原 query；绝不放 access_token）。ticket 为空时原样返回。 */
    fun appendTicket(rawUrl: String, ticket: String): String {
        if (ticket.isBlank()) return rawUrl
        val hashless = rawUrl.substringBefore('#')
        val base = hashless.substringBefore('?')
        val query = sanitizeQuery(hashless.substringAfter('?', ""))
        return base + "?" + (if (query.isEmpty()) "" else "$query&") + "ticket=" + java.net.URLEncoder.encode(ticket, "UTF-8")
    }

    /** 给页面注入的本次会话（NativeSession，不含 refresh_token；native 是唯一刷新者）。 */
    fun nativeSessionJson(
        base: String,
        nodeId: String,
        accessToken: String,
        ownerId: String = "",
        expiresIn: Long? = null,
        roster: List<Pair<String, String?>> = emptyList(),
        corePub: String = "",
        hostId: String = "",
        customEntry: JsonObject? = null,
        savedAt: Long = System.currentTimeMillis(),
    ): JsonObject = buildJsonObject {
        put("transport_protocol", PROTOCOL)
        put("base", base)
        put("node_id", nodeId)
        put("access_token", accessToken)
        if (ownerId.isNotBlank()) put("owner_id", ownerId)
        if (expiresIn != null) put("expires_in", expiresIn)
        put("roster", buildJsonArray {
            roster.forEachIndexed { i, (url, kind) ->
                add(buildJsonObject {
                    put("core_id", hostId.ifBlank { "" })
                    put("url", url)
                    put("priority", i)
                    if (!kind.isNullOrBlank()) put("kind", kind)
                })
            }
        })
        if (corePub.isNotBlank()) put("core_pub", corePub)
        if (hostId.isNotBlank()) put("host_id", hostId)
        if (customEntry != null) put("custom_entry", customEntry) else put("custom_entry", JsonNull)
        put("saved_at", savedAt)
    }

    /** file.open 的错误 reason（同 web fileFetch.ts）。 */
    fun fileReason(code: String): String = when (code) {
        "unauthorized", "token_expired", "token_invalid", "forbidden" -> "auth"
        "not_found", "gone" -> "gone"
        "timeout", "network", "offline" -> "network"
        else -> "other"
    }

    /** 页面里判断 bridge 是否就绪 / 一次请求的 id（未给时生成）。 */
    fun messageType(msg: JsonObject): String? = msg.jStr("type")
    fun messageId(msg: JsonObject): String? = msg.jStr("id")

    fun pack(vararg pairs: Pair<String, Any?>): JsonObject = buildJsonObject {
        for ((k, v) in pairs) when (v) {
            null -> put(k, JsonNull)
            is String -> put(k, v)
            is Boolean -> put(k, v)
            is Int -> put(k, v)
            is Long -> put(k, v)
            is Double -> put(k, v)
            is JsonElement -> put(k, v)
            else -> put(k, v.toString())
        }
    }
}
