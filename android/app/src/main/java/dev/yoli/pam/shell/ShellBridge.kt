// 页面 → 原生的统一分发：合约 v1 的 transport.* / session.* 交 NativeTransportBridge；
// ownmachine.ssh.* / node.projects.* 交各自桥；其余旧壳消息（app/update/permissions/file/app_lock/…）
// 走 ShellRuntime。所有回执都是 {ok:true,...} | {ok:false,error:{code,...}}，与 proto/shell_transport.json 一致。
package dev.yoli.pam.shell

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

class ShellBridge(
    private val runtime: ShellRuntime,
    private val transport: NativeTransportBridge,
    private val ownMachine: OwnMachineBridge?,
    private val projects: ProjectMappingBridge,
    private val scope: CoroutineScope,
    private val push: (String) -> Unit,
    private val onReady: () -> Unit = {},
) {
    private val jobs = java.util.concurrent.ConcurrentHashMap<String, Job>()

    /** 页面在加载前注入的 window.__PAM_NATIVE__。 */
    fun bootstrapJson(firstOpen: Boolean): JsonObject {
        val fields = runtime.bootstrapFields(firstOpen)
        val app = runtime.appInfo()
        val update = runtime.updateReady()
        val status = runCatching { dev.yoli.pam.BuildConfig.DEBUG }.getOrDefault(false)
        return buildJsonObject {
            put("platform", ShellContract.PLATFORM)
            fields.forEach { (k, v) -> if (k != "session") put(k, v) }
            put("session", fields["session"] ?: JsonNull)
            put("capabilities", ShellContract.capabilitiesJson())
            put("transport", ShellContract.transportDescriptor())
            put("firstOpen", firstOpen)
            put("session_pending", false)
            put("app", app)
            if (update != null) put("update", update) else put("update", JsonNull)
            put("update_status", runtime.updateStatus())
            put("permissions", runtime.permissionsGet())
            // 仅调试构建在本地测试开的时候读，避免生产注入无关字段
            if (status) put("debug", true)
        }
    }

    fun dispatch(requestId: String, json: String, reply: (JsonElement) -> Unit) {
        val msg = ShellContract.parse(json)
        if (msg == null) {
            reply(ShellContract.error("bad_request", "invalid json"))
            return
        }
        handleMessage(msg, reply)
    }

    fun handleMessage(msg: JsonObject, reply: (JsonElement) -> Unit) {
        val type = msg.jStr("type") ?: return reply(ShellContract.error("bad_request", "missing type"))
        when {
            type in TRANSPORT_DISPATCH -> transport.handleMessage(msg) { reply(it) }
            type.startsWith("ownmachine.") -> {
                val bridge = ownMachine
                if (bridge == null) reply(ShellContract.error("unsupported", "own_machine_ssh unavailable"))
                else bridge.handleMessage(msg) { reply(it) }
            }
            type.startsWith("node.projects.") -> projects.handleMessage(msg) { reply(it) }
            else -> legacy(msg, type, reply)
        }
    }

    private fun legacy(msg: JsonObject, type: String, reply: (JsonElement) -> Unit) {
        when (type) {
            "ready" -> { reply(ShellContract.ok()); onReady() }
            "app.get" -> reply(runtime.appInfo())
            "update.get" -> reply(runtime.updateReady() ?: JsonNull)
            "update.check" -> launchReply(reply) {
                val st = runtime.updateCheck()
                push(buildJsonObject { put("channel", "update_status"); put("data", st) }.toString())
                st
            }
            "update.install" -> reply(runtime.updateInstall())
            "update.connected" -> { scope.launch { runCatching { runtime.updateCheck() } }; reply(ShellContract.ok()) }
            "permissions.get" -> reply(runtime.permissionsGet())
            "permissions.open" -> reply(runtime.permissionsOpen(msg.jStr("kind") ?: msg.jStr("item")))
            "window.show" -> reply(runtime.windowShow())
            "url.open" -> reply(runtime.urlOpen(msg.jStr("url") ?: ""))
            "clipboard.share_code" -> launchReply(reply) { runtime.clipboardShareCode() }
            "share.pending.set" -> reply(runtime.sharePendingSet(msg.jStr("code") ?: ""))
            "share.pending.clear" -> reply(runtime.sharePendingClear(msg.jStr("code")))
            "entry.custom.set" -> reply(runtime.entryCustomSet(msg.jObj("entry")))
            "tab_order.set" -> reply(ShellContract.ok())
            "notify.prefs.set" -> reply(runtime.notifyPrefsSet(msg.jObj("prefs") ?: buildJsonObject {}))
            "notify.auth.request" -> {
                val perms = runtime.notifyAuthRequest()
                push(buildJsonObject { put("channel", "permissions"); put("data", perms) }.toString())
                reply(perms)
            }
            "firstopen.entry" -> reply(runtime.firstOpenEntry(msg.jStr("base") ?: msg.jStr("url")))
            "firstopen.done" -> reply(runtime.firstOpenDone())
            "firstopen.show", "firstopen" -> {
                val reset = msg.jBool("reset") == true
                if (reset) reply(runtime.resetDevice()) else reply(runtime.showFirstOpen())
            }
            "session.retry" -> reply(runtime.sessionRetry())
            "reset" -> reply(runtime.resetDevice())
            "app_lock.get" -> reply(runtime.appLockGet())
            "app_lock.set" -> launchReply(reply) { runtime.appLockSet(msg.jBool("enabled"), msg.jLong("after_s")) }
            "app_lock.verify" -> launchReply(reply) { runtime.appLockVerify() }
            "device.verify" -> launchReply(reply) { runtime.deviceVerify() }
            "file.open" -> fileOpen(msg, reply)
            "file.reveal" -> {
                val ok = runtime.fileReveal(msg.jStr("path") ?: "")
                reply(if (ok) ShellContract.ok() else buildJsonObject { put("ok", false); put("reason", "other") })
            }
            "file.drag" -> reply(buildJsonObject { put("ok", false); put("reason", "other") })
            "file.evict" -> {
                val ids = msg.jArr("ids")?.jStrings() ?: emptyList()
                runtime.fileEvict(ids)
                reply(ShellContract.ok())
            }
            "permissions.blocked.add", "permissions.blocked.remove", "permissions.blocked_apps.add", "permissions.blocked_apps.remove" ->
                reply(ShellContract.error("unsupported", "blocked folders are a desktop shell capability"))
            "app.relaunch" -> reply(ShellContract.ok())
            else -> reply(ShellContract.error("unsupported", "unknown message: $type"))
        }
    }

    /** file.open：先白名单校验 & 去掉 URL 里的任何登录令牌；下载由 NativeTransportBridge 走原生票据 + Authorization。 */
    private fun fileOpen(msg: JsonObject, reply: (JsonElement) -> Unit) {
        val mode = msg.jStr("mode") ?: "open"
        val raw = msg.jStr("url") ?: msg.jStr("path") ?: ""
        val name = msg.jStr("name")?.takeIf { it.isNotBlank() } ?: raw.substringAfterLast('/').ifBlank { "file" }
        val key = msg.jStr("key")?.takeIf { it.isNotBlank() } ?: raw
        if (mode == "reveal") {
            val ok = runtime.fileReveal(msg.jStr("path") ?: raw)
            reply(if (ok) ShellContract.ok() else buildJsonObject { put("ok", false); put("reason", "other") })
            return
        }
        val path = ShellContract.filePathForOpen(raw)
        if (path == null) {
            reply(buildJsonObject { put("ok", false); put("reason", "other") })
            return
        }
        // B8 / 零分叉：页面给的 headers 只保留无凭据业务头；Authorization / Cookie / X-Pam-Local 一律不转发
        val rawHeaders = NativeTransportBridge.jsonHeaders(msg.jObj("headers"))
        val headers = rawHeaders.filterKeys { k ->
            val lk = k.lowercase()
            lk != "authorization" && lk != "cookie" && lk != "x-pam-local" && lk != "x-pam-bulk"
        }
        val jobKey = "file:" + System.nanoTime()
        val job = scope.launch {
            try {
                val dl = transport.downloadFile(path, name, key, headers) { pct ->
                    pushFileEvent(key, "running", pct, null)
                }
                if (dl.jBool("ok") != true) {
                    val reason = dl.jStr("reason") ?: ShellContract.fileReason(dl.jStr("error_code") ?: "")
                    pushFileEvent(key, "failed", null, reason)
                    reply(buildJsonObject { put("ok", false); put("reason", reason) })
                    return@launch
                }
                val localPath = dl.jStr("path") ?: ""
                val mime = dl.jStr("mime") ?: ""
                val res = runtime.fileDeliver(mode, localPath, name, mime)
                if (res.jBool("ok") == true) pushFileEvent(key, if (mode == "save" || mode == "reveal") "saved" else "open", 100, null)
                else pushFileEvent(key, "failed", null, res.jStr("reason") ?: "other")
                reply(res)
            } catch (e: java.io.IOException) {
                val reason = "network"
                pushFileEvent(key, "failed", null, reason)
                reply(buildJsonObject { put("ok", false); put("reason", reason) })
            } catch (e: dev.yoli.pam.net.RpcException) {
                val reason = ShellContract.fileReason(e.code)
                pushFileEvent(key, "failed", null, reason)
                reply(buildJsonObject { put("ok", false); put("reason", reason) })
            } catch (e: dev.yoli.pam.net.AuthException) {
                val reason = "auth"
                pushFileEvent(key, "failed", null, reason)
                reply(buildJsonObject { put("ok", false); put("reason", reason) })
            } catch (e: dev.yoli.pam.net.AuthZException) {
                val reason = "auth"
                pushFileEvent(key, "failed", null, reason)
                reply(buildJsonObject { put("ok", false); put("reason", reason) })
            } catch (e: kotlinx.coroutines.CancellationException) {
                val reason = "other"
                pushFileEvent(key, "failed", null, reason)
                reply(buildJsonObject { put("ok", false); put("reason", reason) })
            } catch (e: RuntimeException) {
                val reason = "network"
                pushFileEvent(key, "failed", null, reason)
                reply(buildJsonObject { put("ok", false); put("reason", reason) })
            } finally {
                jobs.remove(jobKey)
            }
        }
        jobs[jobKey] = job
    }

    private fun pushFileEvent(key: String, state: String, percent: Int?, reason: String?) {
        push(buildJsonObject {
            put("channel", "file")
            put("data", buildJsonObject {
                put("key", key)
                put("state", state)
                if (percent != null) put("percent", percent)
                if (reason != null) put("reason", reason)
            })
        }.toString())
    }

    private fun launchReply(reply: (JsonElement) -> Unit, block: suspend () -> JsonElement) {
        val key = "legacy-" + System.nanoTime()
        val job = scope.launch {
            val (out, err) = shellTrySuspend { block() }
            if (err != null) reply(err) else reply(out ?: ShellContract.error("unknown"))
        }
        jobs[key] = job
        // Main.immediate 下已获焦的粘贴可能在 launch 返回前完成。
        job.invokeOnCompletion { jobs.remove(key) }
    }

    companion object {
        private val TRANSPORT_DISPATCH = ShellContract.NATIVE_TYPES - setOf(
            "ready", "node.projects.get", "node.projects.add", "node.projects.remove",
        ) - ShellContract.NATIVE_TYPES.filter { it.startsWith("ownmachine.") }.toSet()
    }
}
