// OTA（docs/design/ota-sync.md）：查 Core 的 GET /v1/app/manifest?platform=android&channel=cn|global；build 比本机 versionCode 大就后台下载 APK 并校验 sha256，
// 下载断了接着已下的部分续传（HTTP Range）并退避重试（ota/ApkDownload.kt）；下载中断和检查失败是两个状态（Check.DownloadFailed / Check.Failed）。
// 什么时候查：启动和回前台（MainActivity.onStart）、每次连上 Core（Graph：发版会重启 Core，手机在后台也会重连）、后台保活的 15 分钟一轮（KeepAliveWorker）；
// 后两种是 auto，1 分钟内只查一次。用流量时不自动下（Check.WaitingWifi），关于页点「现在下载」才用流量下；已下好的包换网也照样能装。
// 校验通过才进入 Ready（UpdateBadge 这时才出现）。点小标记 = install：没开“允许安装未知应用”先跳设置页，回到前台自动接着装；有权限就直接调起系统安装确认。
// 就绪后 UpdatePrompt（ota/UpdatePrompt.kt）主动弹窗「有新版本 x」+ notes；点「稍后」到下次回前台前不再弹，侧边栏小标记保留。
// 下好时 Familiar 不在前台：发一条系统通知（每个版本一条，点了直接到系统安装确认），这是 push.md「后台进展只在站内」的例外——不装就和其它设备不一致。
// 已经下好一版、又出了更新的一版：手上这一版照样能装，新的在后台接着下，下好再替换（不让人等）。下载进度、中断仍只在站内。
// 开始下载时应用里提示一次（announceOnce，MainScaffold 弹 snack）；关于页先列正在下载 / 待安装那一版的说明（incoming），再列已装这一版的。
// 签名固定 ~/.android/debug.keystore、applicationId 不变，覆盖安装保留运行时权限、通知、无障碍、默认助手等授权。
// 查清单这一趟单独限时（callTimeout 30 s / 读超时 15 s / 整体 35 s）：g.http 的 readTimeout 是 0（给 WS 用的），照它用会永久挂在加载中；
// 同一时刻只查一次（single-flight），启动 / 回前台 / 连上 Core / 后台 15 分钟一轮撞在一起时后到的等这一次的结果。
// 清单 404 + no_update_service = 这台 Familiar 没有更新服务（开源档 / 关掉了 ota），落 Check.Off，不算检查失败。
// 安装包直链不再只认国内下载口那条路径：绝对 https 直链（Cloudflare R2 / 魔搭 / GitHub）照样算 mirror，先走它、不带令牌。
package dev.yoli.pam.ota

import dev.yoli.pam.BuildConfig
import android.app.Activity
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.net.Uri
import android.provider.Settings
import androidx.core.content.FileProvider
import dev.yoli.pam.Graph
import dev.yoli.pam.net.AuthApi
import dev.yoli.pam.net.ApiError
import dev.yoli.pam.net.await
import dev.yoli.pam.proto.str
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.put
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.longOrNull
import okhttp3.Request
import okhttp3.Response
import java.io.File
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

object Updater {
    /** mirror：分发给的直链（Cloudflare R2 / 魔搭 / GitHub；旧式国内下载口也认），先从它下，不带令牌 */
    data class Release(val version: String, val build: Long, val url: String, val sha256: String, val notes: String = "", val size: Long = 0,
                       val mirror: String = "")

    /** 旧式国内下载口（cn 渠道，ops/public_cn_dl.sh）：/v1/app/i/<16 位内容寻址>/<文件名>.apk */
    private val MIRROR_RE = Regex("^https?://[^/@]+/v1/app/i/[0-9a-f]{16}/[A-Za-z0-9._-]+\\.apk$", RegexOption.IGNORE_CASE)

    /**
     * manifest 的 mirror → 下载直链。D4 分发切流后镜像不再只有国内 ECS 那一条内容寻址路径：
     * **绝对 https 直链一律认**（Cloudflare R2 `dl.familiar.yoliyoli.uk`、魔搭、GitHub Releases），内容寻址限制只留给旧式的明文 http 下载口；
     * 明文 http 直链不当镜像（安装包不走明文），也不是"随便什么绝对地址都认"——ftp / 带用户名密码 / 不是 .apk 的都返回空。
     */
    fun mirrorOf(raw: String?): String {
        val u = raw?.trim().orEmpty()
        return when {
            u.startsWith("https://", ignoreCase = true) -> u
            MIRROR_RE.matches(u) -> u
            else -> ""
        }
    }

    /**
     * 第 [stalls] 次（连续没进展的次数）从哪下：直链（R2 / 魔搭 / GitHub，或旧式国内下载口）排第一，其后是 Core 的各条大文件入口，
     * 没进展就轮到下一条。它们给的是同一个内容寻址文件，半截文件换源也能接着用 Range 续；校验不过整份重下时也会换到下一条。
     */
    fun sourceAt(rel: Release, bases: List<String>, stalls: Int): String {
        val all = listOfNotNull(rel.mirror.ifEmpty { null }) +
            if (rel.url.startsWith("http")) listOf(rel.url) else bases.map { it + rel.url }
        return all[stalls % all.size]
    }

    private val BULLET = Regex("^[-*·•]\\s*")
    /** 更新说明拆成条目：旧发版脚本用「；」拼，现在是按行的「- 」列表，两种都认（行首的列表符号去掉）；兜底的 "update" 不算说明 */
    fun noteItems(notes: String): List<String> = notes.split('；', ';', '\n', '\r')
        .map { it.trim().replace(BULLET, "").trim() }.filter { it.isNotEmpty() && it != "update" }

    /** 正在下载或已下好的新版（manifest 原样）：关于页据此先列新版改了什么（bugs-0.3.9.2 A1）；已是最新时为 null */
    private val _incoming = MutableStateFlow<Release?>(null)
    val incoming: StateFlow<Release?> = _incoming

    /** 关于页的一段更新说明：version 是哪一版，incoming = 正在下载 / 待安装的新版 */
    data class NoteSection(val version: String, val incoming: Boolean, val items: List<String>)

    /** 关于页列哪几段说明：新版（和已装的不是同一版、有说明）在前，已装这一版在后；没说明的段不列 */
    fun aboutNotes(installedVersion: String, installedNotes: String, incoming: Release?): List<NoteSection> {
        val inVer = incoming?.version?.substringBefore('+').orEmpty()
        val next = incoming?.takeIf { inVer.isNotEmpty() && inVer != installedVersion }
            ?.let { NoteSection(inVer, true, noteItems(it.notes)) }
        return listOfNotNull(next, NoteSection(installedVersion, false, noteItems(installedNotes))).filter { it.items.isNotEmpty() }
    }

    private val announced = mutableSetOf<String>()
    /** 开始下载新版时在应用里提示一次（bugs-0.3.9.2 A2：自己开始下、用户不知道）：每个版本每次运行只提示一次；不该提示返回 null */
    fun announceOnce(c: Check, seen: MutableSet<String> = announced): String? =
        (c as? Check.Downloading)?.version?.takeIf { it.isNotEmpty() && synchronized(seen) { seen.add(it) } }

    /** 弹窗点了「稍后」的 build：至少 [SNOOZE_MS] 内不再弹，之后回前台时再问（前台服务让进程一直活着，只按进程算就再也不提醒了）；更新的一版照弹。
     *  三端同一条（Mac UpdatePolicy.snoozeAtLeast、Windows update-remind.ts）：一天切回来几十次，每次都弹就成打扰了 */
    const val SNOOZE_MS = 30 * 60_000L
    private val _snoozed = MutableStateFlow(0L)
    val snoozed: StateFlow<Long> = _snoozed
    @Volatile private var snoozedAt = 0L
    fun snooze(build: Long, now: Long = android.os.SystemClock.elapsedRealtime()) { _snoozed.value = build; snoozedAt = now }
    /** 回前台时「稍后」过的那一版要不要再问：过了 [SNOOZE_MS]（时钟往回走也算过了） */
    fun remindAgain(now: Long, snoozedAt: Long): Boolean = now - snoozedAt >= SNOOZE_MS || now < snoozedAt
    /** MainActivity.onStart：回到前台 */
    fun onForeground(now: Long = android.os.SystemClock.elapsedRealtime()) { if (remindAgain(now, snoozedAt)) _snoozed.value = 0L }

    /** auto 检查（连上 Core、后台周期）的最短间隔：后台连接几分钟就重连一次，不必每次都问 */
    const val AUTO_GAP_MS = 60_000L
    /** 上次 auto 检查开始的时刻（elapsedRealtime）：**这次检查做完才记**，卡住的那一次不算"问过了"，否则一次超时会把后面一分钟的检查全吃掉 */
    @Volatile private var lastAuto = 0L
    /** 这次 auto 检查要不要跳过：距上次 auto 检查不到 [AUTO_GAP_MS] */
    fun autoThrottled(now: Long, last: Long): Boolean = now - last in 0 until AUTO_GAP_MS

    /** 查清单这一趟的时限：OkHttp 的整个 call 30 s、读超时 15 s，外面再兜 35 s（留 5 s 余量，别让两边同时超时说不清是谁的） */
    const val MANIFEST_CALL_MS = 30_000L
    const val MANIFEST_READ_MS = 15_000L
    const val MANIFEST_WAIT_MS = 35_000L
    /** 清单接口回的「这台 Familiar 没有更新服务」（404 + 这个码：开源档 / 关掉了 ota） */
    const val NO_UPDATE_SERVICE = "no_update_service"

    enum class Next(val wire: String) { NoVersion("no_version"), Unreachable("unreachable"), Latest("latest"), Ready("ready"), Download("download") }
    /** 更新判定（契约 OTA「更新判定」，三端同一条规则，用例 proto/vectors/ota-decide.json）：
     *  manifest = null 是清单读不到；ready = null 是手上没有下好的包；current ≤ 0 是本机 build 读不到（不升级）。
     *  清单读得到时它是唯一真相：手上的包只有正好是清单这一版、或比清单旧（新的核过之前先留着）才保留。 */
    fun decide(manifest: Long?, current: Long, ready: Long?): Pair<Next, Boolean> = when {
        current <= 0 -> Next.NoVersion to true
        manifest == null -> (if (ready != null) Next.Ready else Next.Unreachable) to true
        manifest <= current -> Next.Latest to false
        ready == manifest -> Next.Ready to true
        else -> Next.Download to (ready == null || ready < manifest)
    }

    /** 要不要现在下：用流量时不自动下（看「流量」用系统的计费网络判断，热点也算）；已下好的包只差校验，不算下载 */
    fun shouldDownload(metered: Boolean, allowMetered: Boolean, alreadyDownloaded: Boolean): Boolean = !metered || allowMetered || alreadyDownloaded

    /** 下好时发不发系统通知：Familiar 在前台（弹窗看得到）不发；同一版只发一次 */
    fun shouldNotify(foreground: Boolean, build: Long, notifiedBuild: Long): Boolean = !foreground && build != notifiedBuild

    sealed interface State {
        data object None : State
        /** 新版已下载并校验，等用户点小标记安装；一直保持到装上新版（versionCode 追上）。 */
        data class Ready(val rel: Release, val apk: File) : State
    }

    private val _state = MutableStateFlow<State>(State.None)
    val state: StateFlow<State> = _state

    /** 设置 → 关于的“检查更新”状态（settings-structure §6.3）；自动和手动检查共用。就绪看 [state]。 */
    sealed interface Check {
        data object Idle : Check
        data object Checking : Check
        data object Latest : Check
        /** percent：已下的百分比（manifest 没给大小时为 null）；resuming：下载断了，正在等退避后接着下 */
        data class Downloading(val version: String, val percent: Int? = null, val resuming: Boolean = false) : Check
        /** 查 manifest 失败（连不上、超时、返回不对） */
        data object Failed : Check
        /** 这台 Familiar 没有更新服务（清单 404 + no_update_service：开源档 / 关掉了 ota）：不是检查失败，也不用重试；reason 是 Core 给的原话 */
        data class Off(val reason: String) : Check
        /** 下载多次重试仍没进展：已下的部分留着，点按（或下次回前台）接着下 */
        data class DownloadFailed(val version: String, val percent: Int? = null) : Check
        /** 有新版，但现在用的是流量：等连上 Wi-Fi 再在后台下；size 是安装包字节数（manifest 没给为 0） */
        data class WaitingWifi(val version: String, val size: Long) : Check
        /** 手机上装的 versionCode 比服务器最新版还大（分支 / 开发包）：不能直接升级，关于页说清楚而不是装到一半失败 */
        data class NewerInstalled(val installed: String, val latest: String) : Check
        /** 系统安装器回执失败，reason 是关于页要说的原因 */
        data class InstallFailed(val reason: InstallError) : Check
    }

    /**
     * 会话安装被系统拒了、不是你点了取消：MIUI 12.5（Android 11）的安装器收到会话的确认请求后 0.1 秒内退出
     * （logcat「MIUIPI_InstallStart: blocked session install because sdk version too low」，我们的 targetSdk 是 36，说的不是安装包），回执是 ABORTED。
     * BLOCKED、没出过确认页就 ABORTED、确认页打开不到 [REJECT_WINDOW_MS] 就 ABORTED 都算；sinceConfirm = 打开确认页到现在（没打开过为 null）
     */
    const val REJECT_WINDOW_MS = 3_000L
    fun sessionRejected(status: Int, sinceConfirm: Long?): Boolean = status == PackageInstaller.STATUS_FAILURE_BLOCKED ||
        status == PackageInstaller.STATUS_FAILURE_ABORTED && (sinceConfirm == null || sinceConfirm in 0 until REJECT_WINDOW_MS)

    /** 直接走 ACTION_VIEW、不建会话：小米 Android 12 以下（MIUI 安装器拒会话），或这台手机在当前系统版本上拒过会话（升级系统后再试会话） */
    fun preferView(manufacturer: String, sdk: Int, refusedOnSdk: Int): Boolean =
        manufacturer.equals("Xiaomi", ignoreCase = true) && sdk < 31 || refusedOnSdk == sdk

    /** 浏览器下载安装包的地址：直链（R2 / 魔搭 / GitHub / 国内下载口），其次 manifest 给的绝对地址，再其次 Core 上的地址（安装包不鉴权）；都没有为 null */
    fun browserUrl(rel: Release, base: String?): String? = when {
        rel.mirror.isNotEmpty() -> rel.mirror
        rel.url.startsWith("http") -> rel.url
        rel.url.startsWith("/") && !base.isNullOrEmpty() -> base + rel.url
        else -> null
    }

    /** 安装失败的原因。Downgrade / Conflict 换个时间重试也装不上（retryable=false），这次运行里同一 build 不再自动重下 */
    enum class InstallError(val retryable: Boolean) { Downgrade(false), Conflict(false), Storage(true), Invalid(true), Blocked(true), Other(true) }

    /** 安装回执（PackageInstaller.EXTRA_STATUS + EXTRA_STATUS_MESSAGE）→ 原因 */
    fun installError(status: Int, message: String?): InstallError = when {
        isDowngradeFailure(message) -> InstallError.Downgrade
        status == PackageInstaller.STATUS_FAILURE_CONFLICT || status == PackageInstaller.STATUS_FAILURE_INCOMPATIBLE -> InstallError.Conflict
        status == PackageInstaller.STATUS_FAILURE_STORAGE -> InstallError.Storage
        status == PackageInstaller.STATUS_FAILURE_INVALID -> InstallError.Invalid
        status == PackageInstaller.STATUS_FAILURE_BLOCKED -> InstallError.Blocked
        else -> InstallError.Other
    }

    /** 关于页 / 失败轻提示说的原因文案 */
    fun installErrorRes(why: InstallError): Int = when (why) {
        InstallError.Downgrade -> dev.yoli.pam.R.string.update_install_downgrade
        InstallError.Conflict -> dev.yoli.pam.R.string.update_install_conflict
        InstallError.Storage -> dev.yoli.pam.R.string.update_install_storage
        InstallError.Invalid -> dev.yoli.pam.R.string.update_install_invalid
        InstallError.Blocked -> dev.yoli.pam.R.string.update_install_blocked
        InstallError.Other -> dev.yoli.pam.R.string.update_install_other
    }

    /** 服务器最新版比已装的旧：已装的是开发包或更新的分支包，不能直接升级 */
    fun newerInstalled(manifestBuild: Long, installedBuild: Long): Boolean = manifestBuild in 1 until installedBuild

    private val devName = Regex("""(^|-)dev(-|$)""")

    /** versionName 是开发包（构建时没给发版号：x.y.z-dev+n / dev+n；变体后缀在 dev 之后：x.y.z-dev-gov.1+n） */
    fun isDevName(versionName: String): Boolean = devName.containsMatchIn(versionName.substringBefore('+'))

    /** 安装回执失败是不是因为降级（INSTALL_FAILED_VERSION_DOWNGRADE） */
    fun isDowngradeFailure(message: String?): Boolean = message.orEmpty().contains("downgrade", ignoreCase = true)

    /** 装不上的那一版和原因（只记这次运行）：check 不再自动重下它，关于页一直说原因 */
    @Volatile private var failed: Pair<Long, InstallError>? = null

    /** InstallReceiver：安装失败。撤掉「可安装」（小标记、弹窗、关于页的安装按钮），原因交给关于页；包坏了顺手删掉，重试时重新下载 */
    fun installFailed(status: Int, message: String?) {
        val why = installError(status, message)
        (_state.value as? State.Ready)?.let { r ->
            if (why == InstallError.Invalid) r.apk.delete()
            if (!why.retryable) failed = r.rel.build to why
        }
        runCatching { prefs(dev.yoli.pam.App.graph).edit().remove("ready").apply() } // 别在下次检查时又从磁盘认回来当成可安装
        _state.value = State.None
        _check.value = Check.InstallFailed(why)
    }
    private val _check = MutableStateFlow<Check>(Check.Idle)
    val checkState: StateFlow<Check> = _check

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO) // 下载不跟 Activity 生命周期走
    private val downloading = AtomicBoolean(false)
    @Volatile private var installPending = false // 去开“安装未知应用”了，回前台后自动接着装
    /** 已交给系统安装器的那份 APK：安装器扫描期间还在读它，check / download 清理旧包时不能删（删了安装器报 open failed: ENOENT）。 */
    @Volatile private var handedOff: File? = null
    private fun clean(g: Graph, keep: File? = handedOff) { dir(g).listFiles()?.filter { it != keep }?.forEach { it.delete() } }

    /** 查更新 / 下载走哪台 Core；还没连过任何 Core 就是 null（不查，不对外发请求） */
    private fun baseOrNull(g: Graph) = (g.store.session()?.coreUrl ?: g.savedCoreUrl() ?: AuthApi.override() ?: AuthApi.DEFAULT_CORE_URL)?.trimEnd('/')
    private fun base(g: Graph) = baseOrNull(g) ?: throw java.io.IOException("no core")
    /** 公网入口下载安装包要访问令牌（局域网免登录时 Core 不看这个头）。 */
    private fun authed(g: Graph, url: String, bulk: String? = null): Request =
        Request.Builder().url(url).apply { g.store.session()?.let { header("Authorization", "Bearer ${it.accessToken}") }; bulk?.let { header(dev.yoli.pam.net.BulkRoute.HEADER, it) } }.build()
    private fun channel(g: Graph) = BuildConfig.OTA_CHANNEL
    private fun currentBuild(g: Graph): Long =
        runCatching { g.app.packageManager.getPackageInfo(g.app.packageName, 0).longVersionCode }.getOrDefault(0)
    private fun currentName(g: Graph): String =
        runCatching { g.app.packageManager.getPackageInfo(g.app.packageName, 0).versionName }.getOrNull().orEmpty()
    private fun dir(g: Graph) = File(g.app.cacheDir, "ota").apply { mkdirs() }

    private fun metered(g: Graph): Boolean =
        runCatching { g.app.getSystemService(android.net.ConnectivityManager::class.java)?.isActiveNetworkMetered }.getOrNull() ?: true
    private fun prefs(g: Graph) = g.app.getSharedPreferences("pam_ota", Context.MODE_PRIVATE)

    /** 同一份包（build 和 sha256 都一样；从磁盘认回来的没有 url / notes 之外的差别） */
    fun samePackage(a: Release?, b: Release): Boolean = a != null && a.build == b.build && a.sha256.equals(b.sha256, ignoreCase = true)

    /** 下好的那一版记到磁盘：进程被杀后（前台服务也会被系统收掉）还认得它，又出了更新的一版时不会当旧包删掉 */
    private fun rememberReady(g: Graph, rel: Release) = prefs(g).edit().putString("ready", buildJsonObject {
        put("version", rel.version); put("build", rel.build); put("sha256", rel.sha256); put("notes", rel.notes)
    }.toString()).apply()

    /** 进程重启后认回下好的那一版：文件还在、比已装的新、sha256 对得上才算 */
    private fun restoreReady(g: Graph): State.Ready? = runCatching {
        val o = Json.parseToJsonElement(prefs(g).getString("ready", null) ?: return null).jsonObject
        val rel = Release(o["version"]!!.jsonPrimitive.content, o["build"]!!.jsonPrimitive.longOrNull ?: 0, "", o["sha256"]!!.jsonPrimitive.content,
            o["notes"]?.jsonPrimitive?.content ?: "")
        val f = File(dir(g), "update-${rel.build}.apk")
        if (rel.build <= currentBuild(g) || !f.isFile || !ApkDownload.sha256(f).equals(rel.sha256, ignoreCase = true)) null
        else State.Ready(rel.copy(size = f.length()), f)
    }.getOrNull()

    /** 下好了：Familiar 不在前台就发一条系统通知（每个版本一条，落盘，进程重启也不重发） */
    private fun announceReady(g: Graph, rel: Release) {
        val p = prefs(g)
        if (!shouldNotify(g.isForeground(), rel.build, p.getLong("notified_build", 0L))) return
        if (g.notifier.updateReady(rel.version.substringBefore('+'))) p.edit().putLong("notified_build", rel.build).apply()
    }

    /** 清单接口说「这台 Familiar 没有更新服务」：404 + no_update_service（开源档 / 关掉了 ota），不是检查失败 */
    private class NoUpdateService(val reason: String) : Exception(NO_UPDATE_SERVICE)

    /**
     * 读 manifest 回应：非 2xx 一律当检查失败（IOException），其中 **404 + no_update_service** 是「这台 Familiar 没有更新服务」
     * （[NoUpdateService]：关于页说清原因，不再冒充网络问题、也不用一直重试）；解析不了同样算失败，绝不能据此判定「已是最新版」。
     */
    private fun manifest(r: Response): Release {
        val text = r.body?.string().orEmpty()
        if (!r.isSuccessful) {
            val code = ApiError.codeOfJson(text)
            if (r.code == 404 && code == NO_UPDATE_SERVICE) throw NoUpdateService(errorText(text) ?: NO_UPDATE_SERVICE)
            throw java.io.IOException("HTTP ${r.code}${code?.let { " $it" } ?: ""}")
        }
        val o = runCatching { Json.parseToJsonElement(text) as? kotlinx.serialization.json.JsonObject }.getOrNull()
            ?: throw java.io.IOException("manifest 不是 JSON")
        return Release(o["version"]?.jsonPrimitive?.content ?: "", o["build"]?.jsonPrimitive?.longOrNull ?: 0,
            o["url"]?.jsonPrimitive?.content ?: "", o["sha256"]?.jsonPrimitive?.content ?: "", o["notes"]?.jsonPrimitive?.content ?: "",
            o["size"]?.jsonPrimitive?.longOrNull ?: 0, mirrorOf(o["mirror"]?.jsonPrimitive?.content))
    }

    /** Core 错误体里的那句话（{error:{message}} 与平铺 {message} 都认）：只给 [Check.Off] 留个原因在状态里，不上屏原文 */
    private fun errorText(text: String): String? {
        val o = runCatching { Json.parseToJsonElement(text) as? kotlinx.serialization.json.JsonObject }.getOrNull() ?: return null
        return ((o["error"] as? kotlinx.serialization.json.JsonObject) ?: o).str("message")?.takeIf { it.isNotBlank() }
    }

    /** 正在进行的那一次检查：同时来的调用方等它，不再重复问一遍（只在 [inflightLock] 里改） */
    @Volatile private var inflight: Deferred<Unit>? = null
    private val inflightLock = Any()

    /**
     * 查一次 manifest，有新版就下。auto = 连上 Core / 后台周期触发的（1 分钟内只查一次、失败不改界面状态）；
     * allowMetered = 关于页点了「现在下载」，用流量也下。
     * **同一时刻只查一次**（single-flight）：启动、回前台、连上 Core、后台 15 分钟一轮会撞在一起，后到的等这一次的结果，
     * 不要几条 manifest 请求同时挂在半开连接上——以前各查各的，界面上的状态被几次结果来回盖，慢网下一次能卡住好几分钟。
     */
    suspend fun check(g: Graph, auto: Boolean = false, allowMetered: Boolean = false) {
        val d = synchronized(inflightLock) {
            inflight ?: scope.async<Unit>(start = CoroutineStart.LAZY) {
                try { runCheck(g, auto, allowMetered) }
                catch (e: kotlinx.coroutines.CancellationException) { throw e }
                catch (e: Exception) { android.util.Log.w("Updater", "检查更新失败", e) } // await 会把异常抛给每个等它的调用方（界面 / 后台工作），检查不许带崩它们
                finally { synchronized(inflightLock) { inflight = null } }
            }.also { inflight = it; it.start() }
        }
        d.await()
    }

    /** 这次检查的真身（[check] 只负责 single-flight） */
    private suspend fun runCheck(g: Graph, auto: Boolean, allowMetered: Boolean) = withContext(Dispatchers.IO) {
        _viewOnly.value = viewRoute(g.app)
        if (downloading.get() || baseOrNull(g) == null) return@withContext
        if (auto && autoThrottled(android.os.SystemClock.elapsedRealtime(), lastAuto)) return@withContext
        var readyNow = _state.value as? State.Ready ?: restoreReady(g)?.also { _state.value = it }
        var ready = readyNow != null
        if (!ready && !auto) _check.value = Check.Checking
        val req = authed(g, "${base(g)}/v1/app/manifest?platform=android&channel=${channel(g)}")
        // 查清单这一趟单独限时。g.http 的读超时是 0（给 WS 长连接用的），直接用它的话半开连接上会一直挂着、
        // 「检查更新」永远停在加载中；callTimeout + 读超时 + withTimeout 三层都设上，Call.await 还能让协程取消连带取消请求。
        // 没有本渠道清单（404）、连不上、超时或返回不对都走检查失败，不能据此判定已是最新版。
        val http = g.http.newBuilder()
            .callTimeout(MANIFEST_CALL_MS, TimeUnit.MILLISECONDS)
            .readTimeout(MANIFEST_READ_MS, TimeUnit.MILLISECONDS)
            .build()
        var off: String? = null
        val res: Result<Release> = try {
            Result.success(withTimeout(MANIFEST_WAIT_MS) { http.newCall(req).await { r -> manifest(r) } })
        } catch (e: NoUpdateService) {
            off = e.reason
            Result.failure(e)
        } catch (e: kotlinx.coroutines.CancellationException) {
            // withTimeout 撞出来的超时也是 CancellationException：那是这一次检查失败，不是整条协程被取消
            if (e !is kotlinx.coroutines.TimeoutCancellationException) throw e
            Result.failure(java.io.IOException("manifest timeout"))
        } catch (e: java.io.IOException) {
            Result.failure(e)
        }
        if (auto) lastAuto = android.os.SystemClock.elapsedRealtime() // 记在检查之后：卡住的那一次不算「问过了」
        off?.let { why ->
            // 这台 Familiar 没有更新服务（开源档 / 关掉了 ota）：说清「没有更新服务」而不是「检查失败」，也不是网络问题
            _incoming.value = null
            _check.value = Check.Off(why)
            return@withContext
        }
        if (res.isFailure) { if (!auto) _check.value = if (ready) Check.Idle else Check.Failed; return@withContext } // 已就绪的保持原状
        val rel = res.getOrNull()
        val cur = currentBuild(g)
        // 没写 sha256 / 没有包地址：当作清单就是本机这一版（CONTRACT「必须校验」）
        val usable = rel != null && rel.url.isNotBlank() && ApkDownload.verifiable(rel.sha256)
        val (next, keepReady) = decide(if (rel == null) null else if (usable) rel.build else cur, cur, readyNow?.rel?.build)
        val held = readyNow
        if (!keepReady && held != null) { // 清单撤回到比手上的包旧：手上这份不再是要装的那一版
            _state.value = State.None; held.apk.takeIf { it != handedOff }?.delete(); prefs(g).edit().remove("ready").apply()
            g.notifier.cancelUpdateReady(); readyNow = null; ready = false
        }
        if (rel == null || next == Next.NoVersion || next == Next.Latest) {
            // 已是新版、清单撤回或本机 build 读不到（不升级）：清掉旧预下载（.apk 和 .part）和「新版本准备好了」的通知
            if (rel != null && next == Next.Latest) { _state.value = State.None; clean(g); g.notifier.cancelUpdateReady(); prefs(g).edit().remove("ready").apply() }
            _incoming.value = null
            _check.value = if (rel != null && newerInstalled(rel.build, currentBuild(g)))
                Check.NewerInstalled(currentName(g), rel.version.substringBefore('+')) else Check.Latest
            return@withContext
        }
        failed?.takeIf { it.first == rel.build }?.let { _incoming.value = null; _check.value = Check.InstallFailed(it.second); return@withContext }
        _incoming.value = rel
        val kept = readyNow // 判定之后手上还留着的那一份（下面的协程也读它，不再改）
        if (kept != null && samePackage(kept.rel, rel)) {
            if (kept.rel != rel) _state.value = State.Ready(rel, kept.apk) // 从磁盘认回来的：换上 manifest 原样的说明
            _check.value = Check.Idle; announceReady(g, rel); return@withContext
        }
        val ver = rel.version.substringBefore('+')
        // 手上已有下好的旧一版：它照样可以装，新的在后台下好才替换（readyNow 一直保留到那时）
        if (!shouldDownload(metered(g), allowMetered, File(dir(g), "update-${rel.build}.apk").isFile)) {
            _check.value = if (ready) Check.Idle else Check.WaitingWifi(ver, rel.size)
            return@withContext
        }
        if (downloading.compareAndSet(false, true)) {
            _check.value = if (ready) Check.Idle else Check.Downloading(ver)
            scope.launch {
                try {
                    val apk = download(g, rel, keep = kept?.apk)
                    if (apk != null) {
                        kept?.apk?.takeIf { it != apk && it != handedOff }?.delete()
                        _state.value = State.Ready(rel, apk); _check.value = Check.Idle
                        rememberReady(g, rel)
                        announceReady(g, rel)
                    } else if (_state.value is State.Ready) _check.value = Check.Idle
                    else {
                        _check.value = Check.DownloadFailed(ver, (_check.value as? Check.Downloading)?.percent)
                    }
                } finally { downloading.set(false) }
            }
        }
    }

    /** 点小标记：有权限就调起系统安装确认；没有就先打开“安装未知应用”设置页，回来后 [resume] 自动接着装。 */
    fun install(activity: Activity) {
        val s = _state.value as? State.Ready ?: return
        // 校验 APK 文件真实存在：预下载的文件可能已被清理或不存在
        if (!s.apk.exists()) { _state.value = State.None; return }
        runCatching { dev.yoli.pam.App.graph.notifier.cancelUpdateReady() }
        if (!activity.packageManager.canRequestPackageInstalls()) {
            installPending = true
            // 先说一句为什么要跳去系统设置、回来会怎样，不然点「安装更新」直接蹦出系统页，不知道要干什么
            android.widget.Toast.makeText(activity, activity.getString(dev.yoli.pam.R.string.ota_need_permission), android.widget.Toast.LENGTH_LONG).show()
            activity.startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${activity.packageName}")))
            return
        }
        installPending = false
        val ctx = activity.applicationContext
        android.widget.Toast.makeText(ctx, ctx.getString(dev.yoli.pam.R.string.ota_installing), android.widget.Toast.LENGTH_SHORT).show()
        if (viewRoute(ctx)) { _viewOnly.value = true; viewInstall(ctx, s); return }
        scope.launch {
            // 首选 PackageInstaller 会话：APK 先整份写进系统会话再提交，安装器不回头读我们的文件，没有 ENOENT；
            // 建不了会话、或会话被系统拒了（[onSessionResult]）退回 ACTION_VIEW
            confirmAt = null
            runCatching { commitSession(ctx, s.apk) }.onFailure {
                android.util.Log.w("Updater", "PackageInstaller 会话失败，退回 ACTION_VIEW", it)
                withContext(Dispatchers.Main) { viewInstall(ctx, s) }
            }
        }
    }

    /** 这台手机走 ACTION_VIEW（[preferView]）；关于页据此常显「用浏览器下载安装包」 */
    private val _viewOnly = MutableStateFlow(false)
    val viewOnly: StateFlow<Boolean> = _viewOnly
    private fun viewRoute(ctx: Context): Boolean = preferView(android.os.Build.MANUFACTURER, android.os.Build.VERSION.SDK_INT,
        ctx.getSharedPreferences("pam_ota", Context.MODE_PRIVATE).getInt("session_refused_sdk", 0))

    /** 系统安装器连 ACTION_VIEW 也打不开的那一版：弹窗和关于页说原因、给浏览器下载；0 = 没有 */
    private val _rejected = MutableStateFlow(0L)
    val rejected: StateFlow<Long> = _rejected
    /** 弹窗里点过「知道了」的那一版：不再弹，关于页照样说 */
    private val _rejectedSeen = MutableStateFlow(0L)
    val rejectedSeen: StateFlow<Long> = _rejectedSeen
    fun ackRejected(build: Long) { _rejectedSeen.value = build }

    /** 把下好的包交给系统安装器（ACTION_VIEW + FileProvider）。安装器扫描期间还在读这份文件，记下它，清理旧包时跳过 */
    private fun viewInstall(ctx: Context, s: State.Ready) {
        handedOff = s.apk
        _rejected.value = 0L
        runCatching {
            val uri = FileProvider.getUriForFile(ctx, "${ctx.packageName}.fileprovider", s.apk)
            ctx.startActivity(Intent(Intent.ACTION_VIEW).setDataAndType(uri, "application/vnd.android.package-archive")
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK))
            viewPendingBuild = s.rel.build
            watchView(s)
        }.onFailure {
            android.util.Log.w("Updater", "系统安装器打不开安装包", it)
            _rejected.value = s.rel.build
        }
    }

    /** ACTION_VIEW 交出去后还没等到结果的那一版（0 = 没有）。装成功进程会被替换；没替换又回到 Familiar = 没装成 */
    @Volatile private var viewPendingBuild = 0L
    /** 交出去 [VIEW_WATCH_MS] 后 Familiar 还在前台 = 系统安装器根本没出现（一打开就退出，没有任何回执）：弹「没装成」 */
    const val VIEW_WATCH_MS = 2_500L
    private fun watchView(s: State.Ready) {
        scope.launch {
            kotlinx.coroutines.delay(VIEW_WATCH_MS)
            val still = viewPendingBuild == s.rel.build && (_state.value as? State.Ready)?.rel?.build == s.rel.build
            if (still && runCatching { dev.yoli.pam.App.graph.isForeground() }.getOrDefault(false)) {
                viewPendingBuild = 0L
                _rejected.value = s.rel.build; _rejectedSeen.value = 0L
            }
        }
    }
    /** MainActivity.onStart：从系统安装器回来、新版还没装上（你在安装页点了取消）：轻提示一句可以稍后再装 */
    fun backFromInstaller(ctx: Context) {
        val b = viewPendingBuild
        if (b == 0L) return
        viewPendingBuild = 0L
        if ((_state.value as? State.Ready)?.rel?.build == b && _rejected.value != b)
            android.widget.Toast.makeText(ctx, ctx.getString(dev.yoli.pam.R.string.ota_cancelled), android.widget.Toast.LENGTH_LONG).show()
    }

    /** 打开确认页的时刻（elapsedRealtime）：用来分辨「你点了取消」和「系统一打开就拒了」 */
    @Volatile private var confirmAt: Long? = null
    /** InstallReceiver：要用户确认、马上打开确认页 */
    fun confirmLaunched() { confirmAt = android.os.SystemClock.elapsedRealtime() }

    /** 会话回执怎么处理：退回 ACTION_VIEW / 你自己取消了（只提示可以稍后再装）/ 其余失败（说原因） */
    enum class SessionOutcome { FallbackView, Cancelled, Failed }
    fun sessionOutcome(status: Int, sinceConfirm: Long?, hasReady: Boolean): SessionOutcome = when {
        hasReady && sessionRejected(status, sinceConfirm) -> SessionOutcome.FallbackView
        status == PackageInstaller.STATUS_FAILURE_ABORTED && !sessionRejected(status, sinceConfirm) -> SessionOutcome.Cancelled
        else -> SessionOutcome.Failed
    }

    /** [handleSession] 的三个出口（真机：记下这台手机 + 走 ACTION_VIEW / 轻提示 / 关于页说原因；单测里换成假的） */
    interface SessionFx {
        fun fallbackToView(ready: State.Ready)
        fun cancelled()
        fun failed(status: Int, message: String?)
    }
    fun handleSession(status: Int, message: String?, sinceConfirm: Long?, ready: State.Ready?, fx: SessionFx): SessionOutcome =
        sessionOutcome(status, sinceConfirm, ready != null).also {
            when (it) {
                SessionOutcome.FallbackView -> fx.fallbackToView(ready!!)
                SessionOutcome.Cancelled -> fx.cancelled()
                SessionOutcome.Failed -> fx.failed(status, message)
            }
        }

    /** InstallReceiver：会话没装成。被系统拒了就记下这台手机（同一系统版本以后直接走 ACTION_VIEW），退回 ACTION_VIEW 再试一次，
     *  ACTION_VIEW 也没出安装页就弹「没装成」+「再试一次」「用浏览器下载」；你点了取消只轻轻说一句可以稍后再装；其余说原因 */
    fun onSessionResult(ctx: Context, status: Int, message: String?) {
        val since = confirmAt?.let { android.os.SystemClock.elapsedRealtime() - it }
        confirmAt = null
        handleSession(status, message, since, _state.value as? State.Ready, object : SessionFx {
            override fun fallbackToView(ready: State.Ready) {
                android.util.Log.w("Updater", "会话安装被系统拒了（status=$status），改用 ACTION_VIEW")
                ctx.getSharedPreferences("pam_ota", Context.MODE_PRIVATE).edit().putInt("session_refused_sdk", android.os.Build.VERSION.SDK_INT).apply()
                _viewOnly.value = true
                viewInstall(ctx, ready)
            }
            override fun cancelled() {
                android.widget.Toast.makeText(ctx, ctx.getString(dev.yoli.pam.R.string.ota_cancelled), android.widget.Toast.LENGTH_LONG).show()
            }
            override fun failed(status: Int, message: String?) {
                installFailed(status, message)
                // 关于页会一直说原因；这里再轻提示一次，不然点了「安装更新」后界面毫无反应
                android.widget.Toast.makeText(ctx, ctx.getString(installErrorRes(installError(status, message))), android.widget.Toast.LENGTH_LONG).show()
            }
        })
    }

    /** 用浏览器下载安装包（弹窗、关于页的按钮）：打不开浏览器就把地址复制下来 */
    fun openInBrowser(ctx: Context, rel: Release) {
        val url = browserUrl(rel, baseOrNull(dev.yoli.pam.App.graph)) ?: return
        runCatching { ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }.onFailure {
            ctx.getSystemService(android.content.ClipboardManager::class.java)?.setPrimaryClip(android.content.ClipData.newPlainText("apk", url))
            android.widget.Toast.makeText(ctx, dev.yoli.pam.tr(dev.yoli.pam.R.string.ota_link_copied), android.widget.Toast.LENGTH_LONG).show()
        }
    }
    fun browserUrlOf(rel: Release): String? = browserUrl(rel, runCatching { baseOrNull(dev.yoli.pam.App.graph) }.getOrNull())

    private fun commitSession(ctx: Context, apk: File) {
        val pi = ctx.packageManager.packageInstaller
        val params = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL).apply {
            setAppPackageName(ctx.packageName)
            setSize(apk.length())
        }
        val id = pi.createSession(params)
        try {
            pi.openSession(id).use { session ->
                session.openWrite("base.apk", 0, apk.length()).use { out ->
                    apk.inputStream().use { it.copyTo(out, 64 * 1024) }
                    session.fsync(out)
                }
                // 系统要往回执里填状态和确认页 Intent，PendingIntent 必须可变
                val pending = PendingIntent.getBroadcast(ctx, id, Intent(ctx, InstallReceiver::class.java),
                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_MUTABLE)
                session.commit(pending.intentSender)
            }
        } catch (e: Exception) {
            runCatching { pi.abandonSession(id) }
            throw e
        }
    }

    /** MainActivity.onStart：从“安装未知应用”设置页开了权限回来，直接接着装。 */
    fun resume(activity: Activity) {
        if (installPending && activity.packageManager.canRequestPackageInstalls()) install(activity)
    }

    /** 这一版的续传文件：名字带 build 和 sha256 前 8 位，manifest 换了包（哪怕 build 一样）就不会接着旧的半截下 */
    private fun partFile(d: File, rel: Release) =
        File(d, "update-${rel.build}-${rel.sha256.filter { it.isLetterOrDigit() }.take(8).lowercase().ifEmpty { "nosum" }}.apk.part")

    /**
     * 下到 update-<build>-<sha8>.apk.part，大小和 sha256 对上才改名为 update-<build>.apk；同 build 已下好且校验通过就直接复用。
     * 中途断了不删 .part：ApkDownload.run 退避后用 Range 接着下；多次没进展返回 null（.part 留着，下次检查接着下）。
     * [keep]：手上已下好、还能装的旧一版，新的下好之前不删。
     */
    private fun download(g: Graph, rel: Release, keep: File? = null): File? = runCatching {
        val d = dir(g)
        val out = File(d, "update-${rel.build}.apk")
        if (out.isFile && ApkDownload.verifiable(rel.sha256) && ApkDownload.sha256(out).equals(rel.sha256, ignoreCase = true)) return@runCatching out
        val part = partFile(d, rel)
        d.listFiles()?.filter { it != part && it != handedOff && it != keep }?.forEach { it.delete() } // 别的版本的旧包和半截文件
        val ver = rel.version.substringBefore('+')
        // 直连（没走 Noise 隧道）时 60 s 收不到数据算断，接着下；g.http 的读超时是 0（给 WS 用），不设的话半开连接会一直挂着
        val http = g.http.newBuilder().readTimeout(60, java.util.concurrent.TimeUnit.SECONDS).build()
        val ok = ApkDownload.run(http, { stalls ->
            // 安装包先走国内镜像，再走大文件入口（AuthApi.bulkBases：有 https 入口 / 局域网的走直连，不占聊天那条连接，没有的走隧道）；一条连续没进展就换下一条
            val routes = if (rel.url.startsWith("http")) emptyList() else AuthApi.bulkBases(base(g), rel.size)
            val url = sourceAt(rel, routes.map { it.url }, stalls)
            val mirrors = if (rel.mirror.isNotEmpty()) 1 else 0
            val bulk = if (routes.isNotEmpty() && stalls % (mirrors + routes.size) >= mirrors) routes[stalls % (mirrors + routes.size) - mirrors].header else null
            // 镜像、自装的 Core 转来的公开站点包：不带本机 Core 的令牌
            if (url == rel.mirror || rel.url.startsWith("http")) Request.Builder().url(url).build() else authed(g, url, bulk)
        }, part, rel.size, rel.sha256) { bytes, waiting ->
            val pct = ApkDownload.percent(bytes, rel.size)
            _check.value = Check.Downloading(ver, pct, waiting)
        }
        if (!ok) return@runCatching null
        check(part.renameTo(out)) { "rename failed" }
        out
    }.onFailure { android.util.Log.w("Updater", "下载安装包失败", it) }.getOrNull()
}
