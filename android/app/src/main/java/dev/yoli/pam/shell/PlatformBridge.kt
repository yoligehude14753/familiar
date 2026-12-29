// Android 壳的 React 平台桥实现：应用信息 / 更新 / 权限 / 应用锁 / 文件落地 / 剪贴板 / 分享暂存 /
// 通知偏好 / 首次打开 / 重置。所有操作都复用现有 Graph / Updater / AppLock / FileTransfer / ShareCode，
// 不给 Kotlin 再加一套网络或状态机。纯逻辑（权限/更新状态映射、文件落地结果）见 ShellBridgeTest / WebShellHostTest。
package dev.yoli.pam.shell

import android.Manifest
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.core.app.ActivityCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import dev.yoli.pam.AppLock
import dev.yoli.pam.BuildConfig
import dev.yoli.pam.BuildStamp
import dev.yoli.pam.Graph
import dev.yoli.pam.R
import dev.yoli.pam.awaitClipboardFocus
import dev.yoli.pam.clipboardText
import dev.yoli.pam.data.Session
import dev.yoli.pam.net.AuthApi
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.FileTransfer
import dev.yoli.pam.net.Tunnel
import dev.yoli.pam.ota.Updater
import dev.yoli.pam.service.NotifyPrefs
import dev.yoli.pam.ui.ShareCode
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import java.io.File
import java.util.Locale
import kotlin.coroutines.resume

/** 壳的本地能力（不碰 transport 状态机）。测试可用 FakeShellRuntime 替换。 */
interface ShellRuntime {
    fun appInfo(): JsonObject
    fun updateReady(): JsonObject?
    suspend fun updateCheck(): JsonObject
    fun updateStatus(): JsonObject
    fun updateInstall(): JsonObject
    fun permissionsGet(): JsonObject
    fun permissionsOpen(kind: String?): JsonObject
    fun windowShow(): JsonObject
    fun urlOpen(url: String): JsonObject
    suspend fun fileDeliver(mode: String, path: String, name: String, mime: String): JsonObject
    fun fileReveal(path: String): Boolean
    fun fileEvict(ids: List<String>): Boolean
    suspend fun clipboardShareCode(): JsonObject
    fun sharePendingSet(code: String): JsonObject
    fun sharePendingClear(code: String?): JsonObject
    fun entryCustomSet(entry: JsonObject?): JsonObject
    fun notifyPrefsSet(prefs: JsonObject): JsonObject
    fun notifyAuthRequest(): JsonObject
    fun appLockGet(): JsonObject
    suspend fun appLockSet(enabled: Boolean?, afterS: Long?): JsonObject
    suspend fun appLockVerify(): JsonObject
    suspend fun deviceVerify(): JsonObject
    fun firstOpenEntry(base: String?): JsonObject
    fun firstOpenDone(): JsonObject
    fun showFirstOpen(): JsonObject = ShellContract.ok()
    fun resetDevice(): JsonObject
    fun sessionRetry(): JsonObject
    /** 启动注入字段：node_id/display_name/session/custom_entry/pending_share_code/notify_prefs/app_lock_on/core_base */
    fun bootstrapFields(firstOpen: Boolean): JsonObject
}

/** 可单测的纯映射。 */
object ShellPlatformLogic {
    fun updateStatus(check: Updater.Check, ready: Updater.State?): JsonObject = buildJsonObject {
        when (check) {
            Updater.Check.Idle -> {
                if (ready is Updater.State.Ready) {
                    put("state", "ready"); put("version", ready.rel.version)
                } else put("state", "idle")
            }
            Updater.Check.Checking -> put("state", "checking")
            Updater.Check.Latest -> put("state", "latest")
            is Updater.Check.Downloading -> { put("state", "downloading"); put("version", check.version) }
            is Updater.Check.DownloadFailed -> { put("state", "failed"); put("version", check.version) }
            Updater.Check.Failed -> put("state", "failed")
            is Updater.Check.Off -> { put("state", "off"); put("reason", check.reason) }
            is Updater.Check.WaitingWifi -> { put("state", "downloading"); put("version", check.version) }
            is Updater.Check.NewerInstalled -> {
                put("state", "newer_installed")
                put("installed", check.installed)
                put("latest", check.latest)
            }
            is Updater.Check.InstallFailed -> {
                put("state", "install_failed")
                put("reason", when (check.reason) {
                    Updater.InstallError.Downgrade -> "downgrade"
                    Updater.InstallError.Conflict -> "conflict"
                    Updater.InstallError.Storage -> "storage"
                    Updater.InstallError.Invalid -> "invalid"
                    Updater.InstallError.Blocked -> "blocked"
                    Updater.InstallError.Other -> "other"
                })
            }
        }
    }

    fun notificationState(ctx: Context): Pair<String, String> {
        val mgr = NotificationManagerCompat.from(ctx)
        val enabled = runCatching { mgr.areNotificationsEnabled() }.getOrDefault(true)
        if (enabled) return "granted" to "granted"
        return if (Build.VERSION.SDK_INT >= 33) {
            when (ContextCompat.checkSelfPermission(ctx, Manifest.permission.POST_NOTIFICATIONS)) {
                PackageManager.PERMISSION_DENIED -> "denied" to "not_determined"
                else -> "unknown" to "not_determined"
            }
        } else "denied" to "denied"
    }

    fun validEntryUrl(raw: String?): String? {
        val text = raw?.trim()?.trimEnd('/') ?: return null
        if (text.isEmpty()) return null
        val uri = runCatching { java.net.URI(text) }.getOrNull() ?: return null
        if (uri.scheme !in setOf("http", "https") || uri.host.isNullOrBlank() || uri.rawUserInfo != null ||
            uri.rawQuery != null || uri.rawFragment != null) return null
        return AuthApi.normalize(text)
    }
}

/** 生产实现：全部走现有单例 / Graph。 */
class AndroidShellRuntime(
    private val graph: Graph,
    private val activityProvider: () -> Activity?,
    private val onFirstOpenDone: () -> Unit,
    private val onShowFirstOpen: () -> Unit = {},
    private val onResetDevice: () -> Unit = {},
) : ShellRuntime {
    private val ctx: Context get() = graph.app
    private val savedPaths = java.util.Collections.synchronizedSet(HashSet<String>())

    override fun appInfo(): JsonObject {
        val pkg = graph.app.packageName
        val info = runCatching { graph.app.packageManager.getPackageInfo(pkg, 0) }.getOrNull()
        val fullName = info?.versionName ?: BuildConfigCompatVersion(fallback = BuildConfig.VERSION_NAME)
        val version = fullName.substringBefore('+')
        val build = BuildStamp.installedVersionCode.takeIf { it != BuildStamp.UNKNOWN }
            ?: runCatching { info?.longVersionCode?.toString() }.getOrNull()
            ?: BuildConfig.VERSION_CODE.toString()
        return buildJsonObject {
            put("version", version)
            put("build", build)
            put("notes", BuildConfig.RELEASE_NOTES)
        }
    }

    @Suppress("DEPRECATION")
    private fun BuildConfigCompatVersion(fallback: String): String = fallback

    override fun updateReady(): JsonObject? {
        val st = Updater.state.value as? Updater.State.Ready ?: return null
        return buildJsonObject {
            put("version", st.rel.version)
            put("build", st.rel.build)
        }
    }

    override suspend fun updateCheck(): JsonObject {
        runCatching { Updater.check(graph, allowMetered = true) }
        return updateStatus()
    }

    override fun updateStatus(): JsonObject = ShellPlatformLogic.updateStatus(Updater.checkState.value, Updater.state.value)

    override fun updateInstall(): JsonObject {
        val act = activityProvider() ?: return ShellContract.error("offline", "no activity")
        if (Updater.state.value !is Updater.State.Ready) return ShellContract.error("bad_request", "no update ready")
        runCatching { Updater.install(act) }
        return ShellContract.ok()
    }

    override fun permissionsGet(): JsonObject {
        val (flat, state) = ShellPlatformLogic.notificationState(ctx)
        return buildJsonObject {
            put("notifications", flat)
            put("notifications_state", state)
            put("actions", buildJsonObject {})
            put("system", buildJsonObject { put("notifications", state) })
        }
    }

    override fun permissionsOpen(kind: String?): JsonObject {
        runCatching {
            val intent = if (kind == "notifications") {
                if (Build.VERSION.SDK_INT >= 26) Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, ctx.packageName)
                else Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:${ctx.packageName}"))
            } else Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:${ctx.packageName}"))
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            ctx.startActivity(intent)
        }
        return ShellContract.ok()
    }

    override fun windowShow(): JsonObject {
        val act = activityProvider() ?: return ShellContract.ok()
        runCatching {
            act.startActivity(Intent(act, dev.yoli.pam.MainActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_REORDER_TO_FRONT or Intent.FLAG_ACTIVITY_SINGLE_TOP))
        }
        return ShellContract.ok()
    }

    override fun urlOpen(url: String): JsonObject {
        if (!ShellWebSecurity.isSafeExternalUrl(url)) return ShellContract.ok("opened" to JsonPrimitive(false))
        val uri = runCatching { Uri.parse(url) }.getOrNull() ?: return ShellContract.ok("opened" to JsonPrimitive(false))
        if (uri.scheme !in setOf("http", "https", "mailto")) return ShellContract.ok("opened" to JsonPrimitive(false))
        val ok = runCatching {
            ctx.startActivity(Intent(Intent.ACTION_VIEW, uri).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        }.isSuccess
        return ShellContract.ok("opened" to JsonPrimitive(ok))
    }

    override suspend fun fileDeliver(mode: String, path: String, name: String, mime: String): JsonObject {
        val file = File(path)
        if (!file.isFile) return buildJsonObject { put("ok", false); put("reason", "gone") }
        val safeMime = mime.ifBlank { FileTransfer.mimeOf(file.extension.lowercase()) }
        return when (mode) {
            "save", "reveal" -> {
                val saved = runCatching { FileTransfer.saveToDownloads(ctx, file, safeMime) }.getOrNull()
                if (saved == null) buildJsonObject { put("ok", false); put("reason", "other") }
                else {
                    savedPaths.add(saved)
                    buildJsonObject { put("ok", true); put("path", saved) }
                }
            }
            "share" -> {
                runCatching { FileTransfer.share(ctx, file, safeMime, "Familiar") }
                ShellContract.ok()
            }
            else -> {
                val opened = runCatching { FileTransfer.open(ctx, file, safeMime) }.getOrDefault(false)
                if (opened) ShellContract.ok() else buildJsonObject { put("ok", false); put("reason", "noapp") }
            }
        }
    }

    override fun fileReveal(path: String): Boolean = synchronized(savedPaths) { savedPaths.contains(path) && File(path).exists() }

    override fun fileEvict(ids: List<String>): Boolean {
        FileTransfer.evict(ctx, ids)
        return true
    }

    override suspend fun clipboardShareCode(): JsonObject {
        val text = activityProvider()?.let { activity ->
            activity.window.decorView.awaitClipboardFocus()
            activity.clipboardText()?.toString()
        }
        val code = ShareCode.find(text)?.takeIf { !ShareCode.dismissed(ctx, it) }
        val from = code?.let { ShareCode.findFrom(text) }
        return buildJsonObject {
            if (code != null) {
                put("code", code)
                if (from != null) put("from", from) else put("from", kotlinx.serialization.json.JsonNull)
            } else {
                put("code", kotlinx.serialization.json.JsonNull)
                put("from", kotlinx.serialization.json.JsonNull)
            }
        }
    }

    override fun sharePendingSet(code: String): JsonObject {
        val normalized = ShareCode.find(code) ?: ShareCode.fromLink(code) ?: return ShellContract.ok()
        graph.store.pendingShareCode = normalized
        return ShellContract.ok()
    }

    override fun sharePendingClear(code: String?): JsonObject {
        graph.store.pendingShareCode = null
        if (!code.isNullOrBlank()) {
            val normalized = ShareCode.find(code) ?: ShareCode.fromLink(code)
            if (normalized != null) runCatching { ShareCode.dismiss(ctx, normalized) }
        }
        return ShellContract.ok()
    }

    override fun entryCustomSet(entry: JsonObject?): JsonObject {
        if (entry == null || entry.jStr("url").isNullOrBlank()) {
            graph.store.clearCustomEntry()
            graph.client.reconnectNow()
            return ShellContract.ok()
        }
        val url = ShellPlatformLogic.validEntryUrl(entry.jStr("url")) ?: return ShellContract.error("bad_request", "bad_url")
        graph.store.saveCustomEntry(url, entry.jStr("host_id").orEmpty(), entry.jStr("core_pub").orEmpty())
        graph.client.reconnectNow()
        return ShellContract.ok()
    }

    override fun notifyPrefsSet(prefs: JsonObject): JsonObject {
        val enabled = prefs.jBool("enabled")
        if (enabled != null) {
            ctx.getSharedPreferences(NotifyPrefs.FILE, Context.MODE_PRIVATE).edit().putBoolean(NotifyPrefs.KEY_ENABLED, enabled).apply()
        }
        return ShellContract.ok()
    }

    override fun notifyAuthRequest(): JsonObject {
        val act = activityProvider()
        if (Build.VERSION.SDK_INT >= 33 && act != null) {
            runCatching { ActivityCompat.requestPermissions(act, arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1001) }
        }
        return permissionsGet()
    }

    override fun appLockGet(): JsonObject = buildJsonObject {
        put("enabled", AppLock.enabled)
        put("after_s", AppLock.afterMs / 1000)
        put("available", AppLock.blockerNow(ctx) == null)
        put("biometry", "none")
    }

    private suspend fun authenticate(purpose: AppLock.Purpose): Boolean {
        val act = activityProvider() ?: return false
        return suspendCancellableCoroutine { cont ->
            try {
                AppLock.authenticate(act, purpose) { r ->
                    if (cont.isActive) cont.resume(r == AppLock.Result.Success)
                }
            } catch (e: RuntimeException) {
                if (cont.isActive) cont.resume(false)
            }
        }
    }

    override suspend fun appLockSet(enabled: Boolean?, afterS: Long?): JsonObject {
        if (enabled != null || afterS != null) {
            if (!authenticate(AppLock.Purpose.Toggle)) return buildJsonObject { put("ok", false); put("reason", "cancelled") }
        }
        if (enabled != null) AppLock.setEnabled(enabled)
        if (afterS != null && afterS >= 0) AppLock.setAfter(afterS * 1000)
        return ShellContract.ok()
    }

    override suspend fun appLockVerify(): JsonObject {
        val locked = AppLock.locked.value
        if (!locked) return ShellContract.ok()
        val ok = authenticate(AppLock.Purpose.Unlock)
        return buildJsonObject { put("ok", ok) }
    }

    override suspend fun deviceVerify(): JsonObject {
        if (!AppLock.deviceSecure(ctx)) return ShellContract.ok()
        val ok = authenticate(AppLock.Purpose.Toggle)
        return buildJsonObject { put("ok", ok) }
    }

    override fun firstOpenEntry(base: String?): JsonObject {
        val url = ShellPlatformLogic.validEntryUrl(base) ?: return ShellContract.error("bad_request", "bad_url")
        graph.store.saveCustomEntry(url, "", "")
        graph.store.boundHost = ""
        graph.viewCache.clear()
        graph.client.reconnectNow(user = true)
        return ShellContract.ok("url" to JsonPrimitive(url))
    }

    override fun firstOpenDone(): JsonObject {
        if (graph.store.session() == null) return ShellContract.error("invalid_session", "no_session")
        onFirstOpenDone()
        return ShellContract.ok()
    }

    override fun showFirstOpen(): JsonObject {
        onShowFirstOpen()
        return ShellContract.ok()
    }

    override fun resetDevice(): JsonObject {
        graph.client.stop()
        Tunnel.set(null, null)
        AuthApi.clearTicket()
        graph.store.clearCustomEntry()
        graph.store.clearSession()
        graph.store.boundHost = ""
        graph.store.pendingJoin = null
        graph.store.pendingShareCode = null
        graph.store.lastSeq = 0
        graph.viewCache.clear()
        graph.store.refreshSeedTrust()
        graph.relogins.value += 1
        onResetDevice()
        return ShellContract.ok()
    }

    override fun sessionRetry(): JsonObject {
        graph.store.pendingJoin = null
        graph.wakeJoinStoppedAndReconnect()
        return ShellContract.ok()
    }

    override fun bootstrapFields(firstOpen: Boolean): JsonObject {
        val s = graph.store.session()
        val custom = graph.store.customEntry()
        return buildJsonObject {
            put("node_id", graph.nodeId)
            put("display_name", graph.displayName)
            if (s != null) {
                put("session", ShellContract.nativeSessionJson(
                    base = s.coreUrl,
                    nodeId = graph.nodeId,
                    accessToken = s.accessToken,
                    ownerId = s.ownerId,
                    expiresIn = ((s.expiresAtMs - System.currentTimeMillis()) / 1000).coerceAtLeast(0),
                    roster = s.roster.map { it to s.rosterKinds[it] },
                    corePub = s.corePub,
                    hostId = s.hostId,
                    customEntry = custom?.let { e ->
                        buildJsonObject {
                            put("url", e.url)
                            put("host_id", e.hostId)
                            put("core_pub", e.corePub)
                            put("saved_at", 0L)
                        }
                    },
                ))
            } else put("session", kotlinx.serialization.json.JsonNull)
            if (custom != null) {
                put("custom_entry", buildJsonObject {
                    put("url", custom.url)
                    put("host_id", custom.hostId)
                    put("core_pub", custom.corePub)
                    put("saved_at", 0L)
                })
            } else put("custom_entry", kotlinx.serialization.json.JsonNull)
            val code = graph.store.pendingShareCode
            if (code != null) put("pending_share_code", code) else put("pending_share_code", kotlinx.serialization.json.JsonNull)
            put("notify_prefs", buildJsonObject { put("enabled", NotifyPrefs.allowed(ctx)) })
            put("app_lock_on", AppLock.enabled)
            put("core_base", if (firstOpen) "" else (s?.coreUrl ?: graph.savedCoreUrl().orEmpty()))
        }
    }
}

/** 测试与运行时的 session 保存检查：只挡明显非法值。 */
internal fun sessionFromWire(session: JsonObject, existing: Session?): Session? {
    val base = (session.jStr("base") ?: existing?.coreUrl)?.takeIf { it.isNotBlank() } ?: return null
    val access = (session.jStr("access_token") ?: existing?.accessToken)?.takeIf { it.isNotBlank() } ?: return null
    return Session(
        coreUrl = AuthApi.normalize(base),
        accessToken = access,
        refreshToken = session.jStr("refresh_token")?.takeIf { it.isNotBlank() } ?: existing?.refreshToken.orEmpty(),
        expiresAtMs = session.jLong("expires_in")?.let { System.currentTimeMillis() + it * 1000 }
            ?: existing?.expiresAtMs ?: (System.currentTimeMillis() + 3_600_000),
        ownerId = session.jStr("owner_id") ?: existing?.ownerId.orEmpty(),
        roster = existing?.roster.orEmpty(),
        corePub = session.jStr("core_pub") ?: existing?.corePub.orEmpty(),
        rosterKinds = existing?.rosterKinds.orEmpty(),
        hostId = session.jStr("host_id") ?: existing?.hostId.orEmpty(),
    )
}
