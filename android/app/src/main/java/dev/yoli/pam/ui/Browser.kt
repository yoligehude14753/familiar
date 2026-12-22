// 浏览器（specs/browser-ui.md）：聊天里的任务卡 BrowserTaskCard（BU-02…BU-08）、多窗口列表 BrowserListScreen（BU-18）、
// 查看器 BrowserScreen（BU-09…BU-16：WebView 内嵌 Core vnc 页 embed=1，PamBrowserHost 收状态，evaluateJavascript 发 takeover/release/reconnect/keyboard）、
// 运行中横幅 BrowserBanner（BU-21）。数据：BrowserTasks（computer.subscribe + computer.context，computer.updated 整份替换）。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import android.annotation.SuppressLint
import android.content.ClipData
import android.content.ClipboardManager
import android.graphics.BitmapFactory
import android.view.inputmethod.InputMethodManager
import android.webkit.JavascriptInterface
import android.webkit.WebView
import androidx.activity.compose.BackHandler
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okio.source
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.ui.semantics.Role
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.layout.boundsInWindow
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.net.AuthApi
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.FileTransfer
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.net.Tunnel
import dev.yoli.pam.net.Uploads
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.proto.long
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.Request
import java.util.concurrent.TimeUnit

/**
 * 「这个页面可不可信」只有这一处判定（E3，对齐 macos/Sources/PamMac/ShellTrust.swift）：
 * WebView 的导航拦截和两个 @JavascriptInterface 桥（PamBrowserHost / PamTunnelWs）都只调它。
 *
 * 可信来源只有一种：页面来源（scheme + host + port）与授权 Core 入口的来源完全一致。按解析后的 URL 比，
 * 所以 `http://<core>@evil.example/` 这种把入口写进用户名的地址不算（host 是 evil.example）。
 * 入口还没定（没有会话、url 为 null）时一律不可信；`about:blank` 是壳自己的兜底页（没有来源），导航放行、桥不接。
 *
 * 以前导航一律放行、桥只看是不是主页面：主页面被带到别的网站后，那个网站能读 / 写设备剪贴板（PamBrowserHost.post 的
 * clipboard_write）、能经 PamTunnelWs 开隧道 WebSocket，等于把 Core 的加密通道借给它用。
 */
internal data class WebOrigin(val scheme: String, val host: String, val port: Int)

internal object BrowserTrust {
    /** 壳自己的页面：WebView 还没有地址时是空串，loadUrl("about:blank") 之后是 about:blank */
    fun isOwnPage(raw: String?): Boolean = raw.isNullOrBlank() || raw == "about:blank"

    /** 与页面里 location.origin 同一含义（scheme 小写、host 小写、默认端口归一）；非 http(s) 为 null */
    fun originOf(raw: String?): WebOrigin? {
        val u = raw?.trim()?.takeIf { it.isNotEmpty() }?.toHttpUrlOrNull() ?: return null
        return WebOrigin(u.scheme.lowercase(), u.host.lowercase(), u.port)
    }

    /** 页面来源 == 授权 Core 入口来源。about:blank / 空地址没有来源 → 不可信 */
    fun trusted(page: String?, entry: String?): Boolean {
        if (isOwnPage(page)) return false
        val p = originOf(page) ?: return false
        val e = originOf(entry) ?: return false
        return p == e
    }

    /** 能不能让 WebView 去这个地址：自己的兜底页可以，其余必须与 Core 入口同源 */
    fun navigationAllowed(target: String?, entry: String?): Boolean =
        if (isOwnPage(target)) true else trusted(target, entry)
}

/** proto/CONTRACT.md BrowserTaskRecord 的只读包装 */
data class BrowserTask(val j: JsonObject) {
    val id get() = j.str("browser_task_id") ?: ""
    val sessionId get() = j.str("session_id") ?: ""
    val title get() = j.str("title") ?: ""
    val ds get() = j.str("display_status") ?: ""
    val activity get() = j.str("activity_title")?.takeIf { it.isNotBlank() }
    val preview get() = j.bool("preview_available") == true
    /** 有没有实时画面；字段缺省按有（老记录） */
    val vnc get() = j.bool("vnc_available") != false
    val takeoverAllowed get() = j.bool("takeover_allowed") == true
    val controlOwner get() = j.str("control_owner") ?: "agent"
    val takeoverId get() = j.str("takeover_id")
    val userWindow get() = j.str("owner_kind") == "user"
    val domain get() = j.obj("current_site")?.str("domain")
    val shot get() = j.obj("latest_screenshot")?.str("url")
    /** 一个窗口的全部 tab（specs/browser-ui.md §1-8）：运行时每步刷新，没运行时为空。给查看器 tab 条用 */
    val tabs get() = j["tabs"]?.jsonArray?.mapNotNull { it.jsonObject } ?: emptyList()
    val updated get() = j.long("updated_at_ms") ?: 0L
    val fileChooser get() = j.obj("file_chooser")  // {multiple, accept}，接管时网页在等文件；Familiar 操作时多 agent_initiated 和 card（BrowserFileCard.kt）
    val downloads get() = j.objs("downloads")      // 云端已下载文件：[{name, workspace_path}]
    /** 窗口用不了的原因和建议：{reason: browser_unavailable|restarted, message, cause?, hint}，文案 Core 按语言给 */
    val unavailable get() = j.obj("unavailable")?.takeIf { !it.str("message").isNullOrBlank() }
    /** 三项缺一不渲染（BU-08） */
    val valid get() = id.isNotBlank() && sessionId.isNotBlank() && title.isNotBlank()
    fun patch(vararg kv: Pair<String, Any?>) = BrowserTask(JsonObject(j + jsonOf(*kv)))

    companion object {
        /** 能接管的显示态（同 Core manager.TAKEOVER_STATES、web LIVE）。含 completed：任务做完但窗口还开着时也给接管入口，Core 不允许时 takeover_allowed=false 照样不显示 */
        private val LIVE = setOf("working", "waiting", "needs_you", "paused", "failed", "completed")
        private val ACTIVE = setOf("queued", "starting", "working", "waiting", "needs_you", "paused")
        val BANNER = setOf("working", "waiting", "needs_you", "paused")
        fun active(ds: String) = ds in ACTIVE
        fun live(ds: String) = ds in LIVE
    }
}

/** 状态 caption（§3）：working 默认不显示（动作本身就是进行时）；手动窗口不显示；认不出的不显示 */
fun BrowserTask.caption(withWorking: Boolean = false): String? {
    if (userWindow) return null
    return when (ds) {
        "queued" -> tr(R.string.br_st_queued)
        "starting" -> tr(R.string.br_st_starting)
        "working" -> if (withWorking) tr(R.string.br_st_working) else null
        "waiting", "needs_you" -> tr(R.string.br_st_waiting)
        "paused" -> tr(R.string.br_st_paused)
        "completed" -> tr(R.string.br_st_completed)
        "failed" -> tr(if (unavailable?.str("kind") == "preparing") R.string.br_st_preparing else R.string.br_st_failed) // 浏览器还在下载：不是坏了
        "stopped" -> tr(R.string.br_st_stopped)
        else -> null
    }
}
fun BrowserTask.activityLine() = activity ?: title.ifBlank { tr(R.string.br_getting_ready) }
fun BrowserTask.needsYou() = ds == "waiting" || ds == "needs_you"
/** 和 web canTakeover 同一条件：没有实时画面（vnc_available=false）时没有输入通道，不给接管（BU-12） */
fun BrowserTask.canTakeover() = preview && takeoverAllowed && (BrowserTask.live(ds) || userWindow) && vnc && controlOwner != "user"
fun BrowserTask.canHandBack() = controlOwner == "user" && takeoverId != null
fun BrowserTask.canStop() = !userWindow && BrowserTask.active(ds)
/** 关闭浏览器 / 从列表移除：手动窗口或已结束的任务；窗口已关时文案是「从列表移除」，同样调 end_and_release */
fun BrowserTask.canCloseBrowser() = userWindow || !BrowserTask.active(ds)
fun BrowserTask.closeLabel() = tr(if (preview) R.string.br_close else R.string.br_remove)

/** 全部浏览器任务（进程内一份）：连上就 computer.subscribe + computer.context，之后 computer.updated 整份替换；按 updated_at_ms 倒序 */
object BrowserTasks {
    val list = MutableStateFlow<List<BrowserTask>?>(null)
    /** 本机能不能出实时画面（computer.context.vnc_available）；不能时不给「新浏览器」 */
    val vnc = MutableStateFlow(true)
    @Volatile private var started = false
    fun set(raw: List<JsonObject>) { list.value = raw.map(::BrowserTask).filter { it.valid }.sortedByDescending { it.updated } }
    fun patch(t: BrowserTask) { list.value = list.value?.map { if (it.id == t.id) t else it } }
    fun drop(id: String) { list.value = list.value?.filterNot { it.id == id } }
    fun start(g: dev.yoli.pam.Graph) {
        if (started) return
        started = true
        g.scope.launch { g.client.events.collect { e -> if (e.event == "computer.updated") { set(e.payload.objs("tasks")); e.payload.bool("vnc_available")?.let { vnc.value = it } } } }
        g.scope.launch {
            g.client.state.collect { s ->
                if (s !is ConnState.Connected) return@collect
                runCatching { g.client.request("computer.subscribe") }
                runCatching { g.client.request("computer.context").also { r -> set(r.objs("tasks")); vnc.value = r.bool("vnc_available") != false } }.onFailure { if (list.value == null) list.value = emptyList() }
            }
        }
    }
}

@Composable
fun rememberBrowserTasks(): List<BrowserTask>? {
    val g = LocalGraph.current
    LaunchedEffect(g) { BrowserTasks.start(g) }
    return BrowserTasks.list.collectAsStateWithLifecycle().value
}

/** 打开浏览器：taskId = null 进列表页，否则进查看器；takeover = 进去后自动发起接管（BU-07） */
val LocalOpenBrowser = staticCompositionLocalOf<(taskId: String?, takeover: Boolean) -> Unit> { { _, _ -> } }

/** 截图带令牌拉取（Authorization 头，不进 URL）；url 每步都变，所以天然刷新（BU-03） */
@Composable
fun rememberShot(url: String?): ImageBitmap? {
    val g = LocalGraph.current
    var img by remember { mutableStateOf<ImageBitmap?>(null) }
    LaunchedEffect(url) {
        if (url.isNullOrBlank()) return@LaunchedEffect
        val bmp = withContext(Dispatchers.IO) {
            runCatching {
                val s = g.store.session() ?: return@runCatching null
                val t = dev.yoli.pam.net.AuthedUrl.of(url, s.coreUrl)
                val req = Request.Builder().url(t.url).also { b -> if (t.bearer) b.header("Authorization", "Bearer " + s.accessToken) }.build()
                shotHttp(g).newCall(req).execute().use { r -> if (!r.isSuccessful) null else r.body?.bytes()?.let { BitmapFactory.decodeByteArray(it, 0, it.size) } }
            }.getOrNull()
        }
        if (bmp != null) img = bmp.asImageBitmap()
    }
    return img
}
private var shotClient: okhttp3.OkHttpClient? = null
private fun shotHttp(g: dev.yoli.pam.Graph) = shotClient ?: g.http.newBuilder().readTimeout(20, TimeUnit.SECONDS).build().also { shotClient = it }

private suspend fun stopTask(g: dev.yoli.pam.Graph, t: BrowserTask, patch: (BrowserTask) -> Unit, snack: Snack) {
    patch(t.patch("display_status" to "stopped", "status" to "stopped", "preview_available" to false)) // 照 Muse 先本地补丁（BU-05）
    runCatching { g.client.request("browser_task.stop", jsonOf("browser_task_id" to t.id)) }
        .onSuccess { snack.show(tr(R.string.br_stopped_ok)) }
        .onFailure { patch(t); snack.show(tr(R.string.br_error)) }
}
private suspend fun closeBrowser(g: dev.yoli.pam.Graph, t: BrowserTask): Boolean =
    runCatching { g.client.request("browser_task.end_and_release", jsonOf("browser_task_id" to t.id), timeoutMs = 120_000) }.isSuccess
private suspend fun handBack(g: dev.yoli.pam.Graph, t: BrowserTask, snack: Snack) {
    val r = runCatching { g.client.request("browser_task.release", jsonOf("browser_task_id" to t.id, "takeover_id" to t.takeoverId)) }.getOrNull()
    if (r?.obj("lease")?.str("control_owner") != "agent") snack.show(tr(R.string.br_release_fail))
}

/** 从云端浏览器工作区下载文件到本机「下载」文件夹。path 已在 Core 白名单里校验过。 */
private suspend fun downloadBrowserFile(g: dev.yoli.pam.Graph, ctx: android.content.Context, taskId: String, name: String, workspacePath: String, snack: Snack) {
    withContext(kotlinx.coroutines.Dispatchers.IO) {
        try {
            val s = g.store.session() ?: run { snack.show(tr(R.string.br_dl_failed)); return@withContext }
            val encoded = java.net.URLEncoder.encode(workspacePath, "UTF-8")
            val taskEnc = java.net.URLEncoder.encode(taskId, "UTF-8")
            val url = AuthApi.httpBase(s.coreUrl) + "/v1/browser/file?task=$taskEnc&path=$encoded"
            val part = java.io.File(ctx.cacheDir, "brdl_${workspacePath.substringAfterLast('/')}")
            g.http.newCall(okhttp3.Request.Builder().url(url).header("Authorization", "Bearer ${s.accessToken}").build()).execute().use { r ->
                if (!r.isSuccessful) { snack.show(tr(R.string.br_dl_failed)); return@withContext }
                part.outputStream().use { out -> r.body!!.byteStream().copyTo(out) }
            }
            val ext = name.substringAfterLast('.', "")
            val mime = FileTransfer.mimeOf(ext)
            val (savedName, _) = FileTransfer.saveToDownloadsUri(ctx, part, mime)
            part.delete()
            snack.show(tr(R.string.br_dl_saved_fmt, savedName))
        } catch (_: Exception) {
            snack.show(tr(R.string.br_dl_failed))
        }
    }
}

/** 切到某个 tab（查看器 tab 条）：返回的 task 补丁进列表 */
private suspend fun tabSelect(g: dev.yoli.pam.Graph, id: String, tab: String): BrowserTask? {
    val r = runCatching { g.client.request("browser_task.tab_select", jsonOf("browser_task_id" to id, "tab" to tab)) }.getOrNull() ?: return null
    return r.obj("task")?.let { BrowserTask(it) }
}
/** 关掉某个 tab：成功后用返回的 task 补丁 */
private suspend fun tabClose(g: dev.yoli.pam.Graph, id: String, tab: String): BrowserTask? {
    val r = runCatching { g.client.request("browser_task.tab_close", jsonOf("browser_task_id" to id, "tab" to tab)) }.getOrNull() ?: return null
    return r.obj("task")?.let { BrowserTask(it) }
}

/** 云浏览器传文件的一个待传项：uploadId 留着续传，fileId 传完才有 */
internal data class PendingFile(val uri: android.net.Uri, val name: String, val size: Long, val mime: String, var uploadId: String? = null, var fileId: String? = null)

internal fun pendingOf(g: dev.yoli.pam.Graph, uri: android.net.Uri): PendingFile {
    val cr = g.app.contentResolver
    val (name, size) = cr.query(uri, arrayOf(android.provider.OpenableColumns.DISPLAY_NAME, android.provider.OpenableColumns.SIZE), null, null, null)
        ?.use { c -> if (c.moveToFirst()) (c.getString(0) ?: "file") to (if (c.isNull(1)) -1L else c.getLong(1)) else "file" to -1L } ?: ("file" to -1L)
    return PendingFile(uri, name, size, cr.getType(uri) ?: "application/octet-stream")
}

/** 窗口用不了时的原因和建议（record.unavailable）：卡片、列表、查看器共用 */
@Composable
fun UnavailableNote(t: BrowserTask, modifier: Modifier = Modifier) {
    val u = t.unavailable ?: return
    Column(modifier.padding(top = 4.dp)) {
        val cause = u.str("cause")?.takeIf { it.isNotBlank() }
        Text((u.str("message") ?: "") + (cause?.let { tr(R.string.br_unavailable_cause, it) } ?: ""), style = MuseType.caption.copy(color = Muse.destructive))
        u.str("hint")?.takeIf { it.isNotBlank() }?.let { Text(it, style = MuseType.caption.copy(color = Muse.textSecondary)) }
    }
}

/** 聊天里哪些任务卡正在屏幕上（横幅只在卡片滚出可视区时出现，BU-21）：卡片上报，离开组合时移除 */
object BrowserCardSeen { val onScreen = mutableStateMapOf<String, Boolean>() }

/** 聊天里的浏览器任务卡（BU-02）：头部地球图标 +「浏览器」+ 当前动作 + 状态，右侧红色「停止任务」；中间截图；底部「打开浏览器」「接管」两枚胶囊 */
@Composable
fun BrowserTaskCard(raw: JsonObject) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val openBrowser = LocalOpenBrowser.current
    val scope = rememberCoroutineScope()
    val live = rememberBrowserTasks()
    var local by remember(raw) { mutableStateOf(BrowserTask(raw)) }
    // 推送里同一任务的新状态优先（computer.updated），本地补丁在推送到达前生效
    val t = live?.firstOrNull { it.id == local.id }?.takeIf { it.updated >= local.updated && local.ds != "stopped" } ?: local
    if (!t.valid) return
    var busy by remember { mutableStateOf(false) }
    val view = LocalView.current
    DisposableEffect(t.id) { onDispose { BrowserCardSeen.onScreen.remove(t.id) } }
    Column(Modifier.fillMaxWidth().onGloballyPositioned { c ->
        val b = c.boundsInWindow(); BrowserCardSeen.onScreen[t.id] = b.height > 0 && b.bottom > 0 && b.top < view.height
    }) {
        Row(verticalAlignment = Alignment.Top) {
            Box(Modifier.size(40.dp).clip(RoundedCornerShape(12.dp)).background(Muse.accentSoft), contentAlignment = Alignment.Center) {
                Icon(FamiliarIcons.globe, null, tint = Muse.accent, modifier = Modifier.size(20.dp))
            }
            Column(Modifier.padding(start = 12.dp).weight(1f)) {
                Text(tr(R.string.br_kind), style = MuseType.cardTitle, maxLines = 1)
                Text(t.activityLine(), style = MuseType.body.copy(color = Muse.textSecondary), maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(top = 2.dp))
                t.caption()?.let { Text(it, style = MuseType.caption, maxLines = 1, modifier = Modifier.padding(top = 2.dp)) }
                UnavailableNote(t)
            }
            if (t.canStop()) Text(
                tr(R.string.br_stop), style = MuseType.body.copy(color = Muse.destructive, fontWeight = FontWeight.Medium),
                modifier = Modifier.padding(start = 8.dp).heightIn(min = 48.dp).clip(RoundedCornerShape(12.dp))
                    .clickable(enabled = !busy, role = Role.Button, onClickLabel = tr(R.string.br_stop)) {
                        busy = true; scope.launch { stopTask(g, t, { local = it; BrowserTasks.patch(it) }, snack); busy = false }
                    }.padding(horizontal = 8.dp, vertical = 12.dp),
            )
        }
        val shot = rememberShot(t.shot)
        if (shot != null) Image(
            shot, null, contentScale = ContentScale.Fit,
            modifier = Modifier.padding(top = 12.dp).fillMaxWidth().aspectRatio(16f / 10f).clip(RoundedCornerShape(12.dp)).background(Muse.surface),
        )
        BrowserFileCard(t)
        val canOpen = t.preview || t.shot != null
        val take = t.canTakeover()
        val back = t.canHandBack()
        if (canOpen || take || back) Row(Modifier.fillMaxWidth().padding(top = 12.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (canOpen) Pill(tr(R.string.br_open), { openBrowser(t.id, false) }, Modifier.weight(1f))
            if (back) Pill(tr(R.string.br_hand_back), { busy = true; scope.launch { handBack(g, t, snack); busy = false } }, Modifier.weight(1f), enabled = !busy)
            else if (take) Pill(tr(R.string.br_take_over), { openBrowser(t.id, true) }, Modifier.weight(1f), kind = if (t.needsYou()) PillKind.Primary else PillKind.Secondary)
        }
    }
}

/** 聊天页运行中横幅（BU-21）：当前会话有进行中、可看的任务且它的卡片不在屏幕上时显示；多个任务进列表页 */
@Composable
fun BrowserBanner(same: (String) -> Boolean, modifier: Modifier = Modifier) {
    if (!LocalModules.current.isOn("browser")) return // 云电脑浏览器模块关着（docs/design/modules.md）
    val openBrowser = LocalOpenBrowser.current
    val all = rememberBrowserTasks() ?: return
    val list = all.filter { same(it.sessionId) && it.preview && it.ds in BrowserTask.BANNER }
    val show = list.filter { BrowserCardSeen.onScreen[it.id] != true }
    if (show.isEmpty()) return
    val one = show.first()
    val need = list.size == 1 && one.needsYou()
    val text = when { list.size > 1 -> tr(R.string.br_banner_many, list.size); need -> tr(R.string.br_banner_need); else -> tr(R.string.br_banner_one, one.activityLine()) }
    Row(
        modifier.padding(horizontal = 16.dp, vertical = 6.dp).fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(Muse.surface)
            .clickable { if (list.size > 1) openBrowser(null, false) else openBrowser(one.id, false) }.padding(horizontal = 12.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        val c = if (need) Muse.accent else Muse.textSecondary
        Icon(FamiliarIcons.globe, null, tint = c, modifier = Modifier.size(16.dp))
        Text(text, style = MuseType.body.copy(color = c), maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
        Icon(FamiliarIcons.chev, null, tint = Muse.textTertiary, modifier = Modifier.size(14.dp))
    }
}

/** 行尾 / 查看器顶栏的 ⋯：「停止任务」或「关闭浏览器」（BU-19），都不二次确认 */
@Composable
private fun TaskMenu(t: BrowserTask, onClosed: () -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    if (!t.canStop() && !t.canCloseBrowser()) return
    var open by remember { mutableStateOf(false) }
    Box {
        IconButton({ open = true }) { Icon(FamiliarIcons.more, tr(R.string.br_more), tint = Muse.text) }
        DropdownMenu(open, { open = false }, containerColor = Muse.surface) {
            if (t.canStop()) DropdownMenuItem({ Text(tr(R.string.br_stop), color = Muse.destructive) }, {
                open = false; scope.launch { stopTask(g, t, BrowserTasks::patch, snack) }
            })
            if (t.canCloseBrowser()) DropdownMenuItem({ Text(t.closeLabel(), color = Muse.destructive) }, {
                open = false; scope.launch { if (closeBrowser(g, t)) { BrowserTasks.drop(t.id); onClosed() } else snack.show(tr(R.string.br_error)) }
            })
        }
    }
}

/** 浏览器列表页（BU-18）：标题「浏览器」；每行缩略图 + 任务标题 + 当前动作 + 域名 · 状态；右上「新浏览器」 */
@Composable
fun BrowserListScreen(onBack: () -> Unit, onOpen: (String, Boolean) -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val tasks = rememberBrowserTasks()
    val vnc = BrowserTasks.vnc.collectAsStateWithLifecycle().value
    var busy by remember { mutableStateOf(false) }
    fun lease() {
        busy = true
        scope.launch {
            runCatching { g.client.request("browser.lease", jsonOf(), timeoutMs = 120_000) }
                .onSuccess { r -> (r.str("browser_task_id") ?: r.obj("task")?.str("browser_task_id"))?.let { onOpen(it, true) } }
                .onFailure { e -> snack.show((e as? dev.yoli.pam.net.RpcException)?.takeIf { it.code == "browser_unavailable" && it.raw.isNotBlank() }?.raw ?: tr(R.string.br_error)) }
            busy = false
        }
    }
    // 没有实时画面（macOS / headless）时手动窗口拿不到控制权，不给「新浏览器」（BU-12）
    val newBtn: @Composable () -> Unit = { if (vnc) Pill(if (busy) tr(R.string.br_st_starting) else tr(R.string.br_new), ::lease, kind = PillKind.Primary, enabled = !busy, compact = true) }
    Column(Modifier.fillMaxSize()) {
        Row(Modifier.fillMaxWidth().padding(horizontal = 6.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            IconButton(onBack) { Icon(FamiliarIcons.back, tr(R.string.back), tint = Muse.text) }
            Text(tr(R.string.br_kind), style = MuseType.pageTitle, maxLines = 1, modifier = Modifier.weight(1f).padding(start = 4.dp).semantics { heading() })
            if (!tasks.isNullOrEmpty() && vnc) Box(Modifier.padding(end = 10.dp)) { newBtn() }
        }
        // 浏览器任务在上，云电脑上的「项目与网页」（CloudProjects.kt，MVP T7-8）接在下面，同一个滚动列表
        LazyColumn(Modifier.fillMaxSize().navigationBarsPadding(), contentPadding = androidx.compose.foundation.layout.PaddingValues(horizontal = 10.dp, vertical = 4.dp)) {
            when {
                tasks == null -> item(key = "skel") { SkeletonCards(2) }
                tasks.isEmpty() -> item(key = "empty") {
                    Column(Modifier.fillMaxWidth().padding(horizontal = 10.dp, vertical = 28.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        Text(tr(R.string.br_empty_title), style = MuseType.cardTitle)
                        Text(tr(R.string.br_empty_body), style = MuseType.body.copy(color = Muse.textSecondary))
                        if (vnc) Box(Modifier.padding(top = 10.dp)) { newBtn() }
                    }
                }
                else -> items(tasks, key = { it.id }) { t ->
                    Row(
                        Modifier.fillMaxWidth().padding(horizontal = 10.dp, vertical = 4.dp).clip(RoundedCornerShape(16.dp))
                            .background(Muse.surface).border(1.dp, Muse.divider, RoundedCornerShape(16.dp))
                            .clickable(role = Role.Button) { onOpen(t.id, false) }.padding(start = 12.dp, top = 12.dp, bottom = 12.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Thumb(t)
                        Column(Modifier.padding(start = 12.dp).weight(1f)) {
                            Text(t.title, style = MuseType.cardTitle, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            Text(t.activityLine(), style = MuseType.body.copy(color = Muse.textSecondary), maxLines = 1, overflow = TextOverflow.Ellipsis)
                            listOfNotNull(t.domain, t.caption(withWorking = true)).joinToString(" · ").takeIf { it.isNotBlank() }?.let {
                                Text(it, style = MuseType.caption, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            }
                            UnavailableNote(t)
                        }
                        TaskMenu(t) {}
                    }
                }
            }
            item(key = "cloud-projects") { CloudProjectsSection() }
        }
    }
}

@Composable
private fun Thumb(t: BrowserTask) {
    val img = rememberShot(t.shot)
    Box(Modifier.size(64.dp, 44.dp).clip(RoundedCornerShape(8.dp)).background(Muse.fill), contentAlignment = Alignment.Center) {
        if (img != null) Image(img, null, contentScale = ContentScale.Crop, modifier = Modifier.fillMaxSize())
        else Icon(FamiliarIcons.globe, null, tint = Muse.textTertiary, modifier = Modifier.size(22.dp))
    }
}

/** vnc 页发来的状态（CONTRACT「vnc 页参数」） */
private data class HostState(val conn: String = "connecting", val owner: String? = null, val ds: String? = null, val title: String? = null, val domain: String? = null,
                             val live: Boolean? = null, val takeoverAllowed: Boolean? = null, val preview: Boolean? = null, val ended: Boolean = false,
                             val clipboard: Boolean = false, val reason: String? = null)

/** 查看器画面上方那行提示（vnc 页 conn / reason，CONTRACT「vnc 页参数」）；null = 不显示。
 *  conn 以第一帧画到画布为准：握手完成前后都是 connecting，8 s 没画面 slow（页里垫了截图），30 s 没画面 failed + reason=no_frame。
 *  failed 时宿主另给「重新连接」按钮；connecting / reconnecting / slow / failed 优先于任务本身的状态 */
fun viewerNote(conn: String, reason: String?, gone: Boolean, controlling: Boolean, ended: Boolean, live: Boolean?): Int? = when {
    // 接管着但实时画面断了：画面区只剩定时截图，点了也不会传到云端，要明说
    controlling && !gone && (conn == "failed" || live == false) -> R.string.br_shot_only
    conn == "connecting" -> R.string.br_connecting
    conn == "reconnecting" -> R.string.br_reconnecting
    conn == "slow" -> R.string.br_slow
    conn == "failed" -> if (reason == "no_frame") R.string.br_no_frame else R.string.br_disconnected
    gone -> R.string.br_gone
    controlling -> R.string.br_controlling
    ended -> R.string.br_ended
    live == false -> R.string.br_no_live
    else -> null
}

/** 查看器状态的一行日志（logcat tag PamBrowser）：conn / reason / live / 页面量到的画面区尺寸 view / 宿主给的尺寸 host。不带标题、域名、令牌 */
object BrowserViewerLog {
    fun line(o: JsonObject, host: String): String =
        "conn=${o.str("conn") ?: "-"} reason=${o.str("reason")?.takeIf { it.isNotEmpty() } ?: "-"} live=${o.bool("live")} ended=${o.bool("ended") == true} " +
            "ds=${o.str("display_status") ?: "-"} view=${o.str("view") ?: "-"} host=$host"
}

/** 接管时和云端互通剪贴板（vnc.html：宿主调 pamBrowser.paste(text) / copy()，页面回 {clipboard_write: 文字, written}） */
object BrowserClipboard {
    /** vnc 页消息里要写进设备剪贴板的文字；没有或空串 = null */
    fun toWrite(o: JsonObject): String? = o.str("clipboard_write")?.takeIf { it.isNotEmpty() }
    /** 设备剪贴板文字 → 调 vnc 页 paste 的 JS；用 JSON 字符串字面量转义，任意字符都安全 */
    fun pasteJs(text: String): String = "window.pamBrowser && window.pamBrowser.paste && window.pamBrowser.paste(" +
        kotlinx.serialization.json.JsonPrimitive(text).toString() + ")"
    const val COPY_JS = "window.pamBrowser && window.pamBrowser.copy && window.pamBrowser.copy()"
}

/** 「重新连接」（0.3.9.1 冒烟 A3）：先让 vnc 页自己重连；页里没有 pamBrowser（脚本没跑起来）、任务已结束或几秒内页面没回任何状态，就整页重新加载，重新走 attach */
object BrowserReconnect {
    /** 返回 true = 页里接住了 */
    const val JS = "(function(){var b=window.pamBrowser;if(!b||!b.reconnect)return false;b.reconnect();return true})()"
    const val WAIT_MS = 4_000L
    /** evaluateJavascript 回来的结果（JSON 字面量，页面没跑起来时是 "null"）→ 要不要整页重载 */
    fun needReload(answer: String?): Boolean = answer?.trim() != "true"
    /** 点了之后 WAIT_MS 内页面一条状态都没发来（lastPost 没变）→ 当作没接住 */
    fun stalled(clickedAt: Long, lastPostAt: Long): Boolean = lastPostAt < clickedAt
}

/** 查看器（BU-16）：顶栏返回 + 标题/域名·状态 +「接管」/「交还给 Familiar」+ ⋯；画面是 WebView 里的 Core vnc 页（embed=1）。
 *  进页 present，尺寸变化 viewer（节流 1 s），离开一律 close（BU-15）；控制中右下「键盘」弹出软键盘；双指缩放 1–3 倍由 vnc 页自己做（WebView 缩放关掉，免得和 noVNC 手势抢） */
@SuppressLint("SetJavaScriptEnabled", "JavascriptInterface")
@Composable
fun BrowserScreen(taskId: String, takeover: Boolean, onBack: () -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val ctx = androidx.compose.ui.platform.LocalContext.current
    val tasks = rememberBrowserTasks()
    val rec = tasks?.firstOrNull { it.id == taskId }
    var st by remember(taskId) { mutableStateOf(HostState()) }
    var lastPostAt by remember(taskId) { mutableLongStateOf(0L) }
    var reconnectAt by remember(taskId) { mutableLongStateOf(0L) }
    val notices = remember {
        mapOf("takeoverOk" to R.string.br_takeover_ok, "releaseFail" to R.string.br_release_fail, "conflict" to R.string.br_conflict, "lost" to R.string.br_lost, "error" to R.string.br_error,
            "pasted" to R.string.br_clip_pasted, "pasteFail" to R.string.br_clip_paste_fail, "copyEmpty" to R.string.br_clip_copy_empty, "copyFail" to R.string.br_clip_copy_fail)
    }
    // 经中继连着（按入口类型）：中继只转 Noise WS。页面 / noVNC / 截图在 WebView 里拦下来经 g.http 走 Noise 隧道（Tunnel.interceptor），
    // 页内两条 WebSocket 经 PamTunnelWs 桥走隧道的 WS 流（vnc 页 tunnel=1）；公网直连入口全断时也能看画面、接管
    val tunneled = remember(taskId) { g.store.session()?.let { AuthApi.isRelay(it.coreUrl) } == true && Tunnel.current != null }
    val url = remember(taskId) {
        g.store.session()?.let { s ->
            AuthApi.httpBase(s.coreUrl) + "/v1/browser/vnc?task=" + android.net.Uri.encode(taskId) + "&embed=1&lang=" + tr(R.string.browser_lang) +
                (if (takeover) "&takeover=1" else "") + (if (tunneled) "&tunnel=1" else "") + "#access_token=" + android.net.Uri.encode(s.accessToken) // 令牌放 # 后，不进请求日志
        }
    }
    val wsHandles = remember(taskId) { java.util.concurrent.ConcurrentHashMap<Int, Tunnel.WsHandle>() }
    // 画面区的真实尺寸（dp = 页面里的 CSS 像素），给 vnc 页的 PamBrowserHost.viewport()：页面自己量出来是 0 时按它铺开（JS 接口在别的线程读，所以不用 Compose 状态）
    val viewport = remember(taskId) { java.util.concurrent.atomic.AtomicReference("0x0") }
    // 当前主框架地址（JS 桥判来源用）：由 UI 线程的导航回调写，不在后台线程读 WebView.url —— WebView 不是线程安全的
    val pageUrl = remember(taskId) { java.util.concurrent.atomic.AtomicReference<String?>(null) }
    val web = remember(taskId) {
        val entry = url // 授权来源：Core 的 vnc 页入口（null = 还没有会话，桥一律不接）
        WebView(ctx).apply {
            // 显式 MATCH_PARENT：没有 layoutParams 时 Compose 按 wrap_content 量 WebView，页面里 100vh / 100% 都算成 0，画布高度 0（A7 黑屏）
            layoutParams = android.view.ViewGroup.LayoutParams(android.view.ViewGroup.LayoutParams.MATCH_PARENT, android.view.ViewGroup.LayoutParams.MATCH_PARENT)
            setBackgroundColor(android.graphics.Color.BLACK)
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.setSupportZoom(false); settings.builtInZoomControls = false
            // 导航拦截 + 桥的来源判定（E3）：以前只有 tunneled 时才装 WebViewClient，导航一律放行、桥不看来源
            webViewClient = object : android.webkit.WebViewClient() {
                /** 页面只许待在 Core 入口这一个来源里：跳去外站直接拦（返回 true = 这次导航不进行） */
                override fun shouldOverrideUrlLoading(view: WebView, request: android.webkit.WebResourceRequest): Boolean {
                    if (BrowserTrust.navigationAllowed(request.url?.toString(), entry)) return false
                    // 只记 host，不记标题 / 令牌（入口 URL 的 #access_token 不进日志）
                    android.util.Log.w("PamBrowser", "blocked navigation host=${request.url?.host ?: "-"}")
                    return true
                }
                override fun onPageStarted(view: WebView, url: String?, favicon: android.graphics.Bitmap?) { pageUrl.set(url) }
                override fun onPageFinished(view: WebView, url: String?) { pageUrl.set(url) }
                override fun doUpdateVisitedHistory(view: WebView, url: String?, isReload: Boolean) { pageUrl.set(url) }
                /** 经中继时页面 / noVNC / 截图由宿主代理：只替「可信来源的页面」代理 */
                override fun shouldInterceptRequest(view: WebView, req: android.webkit.WebResourceRequest): android.webkit.WebResourceResponse? {
                    if (!tunneled) return null
                    if (req.method != "GET" || req.url.path?.startsWith("/v1/browser/") != true) return null
                    // 主文档（首帧）先于 onPageStarted 到达，此时 pageUrl 还是 null：主帧用请求地址自身校验，
                    // 子资源才要求「页面来源 + 请求地址」都可信（否则经中继打开云浏览器第一帧直打中继 → 404）。
                    val trusted = if (req.isForMainFrame) BrowserTrust.trusted(req.url.toString(), entry)
                    else BrowserTrust.trusted(pageUrl.get(), entry) && BrowserTrust.trusted(req.url.toString(), entry)
                    if (!trusted) return null
                    return runCatching {
                        val r = g.http.newCall(okhttp3.Request.Builder().url(req.url.toString()).build()).execute()
                        val type = r.header("Content-Type")?.substringBefore(';')?.trim() ?: "application/octet-stream"
                        android.webkit.WebResourceResponse(type, "utf-8", r.code, r.message.ifBlank { "OK" },
                            r.headers.toMultimap().mapValues { it.value.joinToString(", ") }, r.body!!.byteStream())
                    }.getOrNull()
                }
            }
            addJavascriptInterface(object {
                @JavascriptInterface fun post(json: String) {
                    // 来源不对就整条丢掉：这条既会写系统剪贴板（clipboard_write），也会改界面状态
                    if (!BrowserTrust.trusted(pageUrl.get(), entry)) {
                        android.util.Log.w("PamBrowser", "bridge post refused (origin)")
                        return
                    }
                    val o = runCatching { Json.parseToJsonElement(json).jsonObject }.getOrNull() ?: return
                    post {
                        // 云端复制（vnc 页 copy() 的结果 {clipboard_write}）→ 写进系统剪贴板
                        BrowserClipboard.toWrite(o)?.let { text ->
                            (ctx.getSystemService(android.content.Context.CLIPBOARD_SERVICE) as ClipboardManager)
                                .setPrimaryClip(ClipData.newPlainText("Familiar", text))
                            snack.show(tr(R.string.br_clip_copied))
                        }
                        if (o.str("clipboard_write") != null) return@post // 这条只带剪贴板，不是状态
                        lastPostAt = System.currentTimeMillis()
                        // 黑屏排查用：连接状态变了记一行，view 是页面量到的画面区尺寸（0 高 = 页面没铺开），host 是这边给 WebView 的尺寸
                        if (o.str("conn") != st.conn || o.str("reason")?.takeIf { it.isNotEmpty() } != st.reason)
                            android.util.Log.i("PamBrowser", BrowserViewerLog.line(o, viewport.get()))
                        st = HostState(o.str("conn") ?: st.conn, o.str("control_owner"), o.str("display_status"), o.str("title"), o.str("domain"),
                            o.bool("live"), o.bool("takeover_allowed"), o.bool("preview_available"), o.bool("ended") == true, o.bool("clipboard") == true,
                            o.str("reason")?.takeIf { it.isNotEmpty() })
                        o.str("notice")?.let { n -> notices[n]?.let { snack.show(tr(it)) } }
                    }
                }
                /** 画面区尺寸 "宽x高"（CSS 像素）；还没量到是 "0x0" */
                @JavascriptInterface fun viewport(): String = if (BrowserTrust.trusted(pageUrl.get(), entry)) viewport.get() else "0x0"
            }, "PamBrowserHost")
            if (tunneled) {
                addJavascriptInterface(object {
                    fun post(id: Int, m: kotlinx.serialization.json.JsonObject) {
                        val js = "window.__pamWs && window.__pamWs($id, $m)"
                        this@apply.post { evaluateJavascript(js, null) }
                    }
                    @JavascriptInterface fun open(id: Int, path: String, protocols: String) {
                        // 来源不对就不开隧道 WS：PamTunnelWs 是 Noise 通道的入口，不能让外站借走
                        if (!BrowserTrust.trusted(pageUrl.get(), entry)) {
                            android.util.Log.w("PamBrowser", "ws open refused (origin)")
                            post(id, jsonOf("t" to "close", "code" to 1006)); return
                        }
                        val t = Tunnel.current
                        if (t == null || !Regex("^/v1/(ws(\\?|\$)|browser/(websockify|screencast)\\?)").containsMatchIn(path)) { post(id, jsonOf("t" to "close", "code" to 1006)); return }
                        val protos = runCatching { Json.parseToJsonElement(protocols).jsonArray.map { it.jsonPrimitive.content } }.getOrDefault(emptyList()).take(4)
                        wsHandles[id] = t.openWs(path, protos, object : Tunnel.WsSink {
                            override fun open(protocol: String) = post(id, jsonOf("t" to "open", "protocol" to protocol))
                            override fun message(text: String?, bytes: ByteArray?) = post(id,
                                if (text != null) jsonOf("t" to "msg", "data" to text) else jsonOf("t" to "msg", "b64" to android.util.Base64.encodeToString(bytes, android.util.Base64.NO_WRAP)))
                            override fun closed(code: Int) { wsHandles.remove(id); post(id, jsonOf("t" to "close", "code" to code)) }
                        })
                    }
                    @JavascriptInterface fun send(id: Int, data: String, text: Boolean) {
                        if (!BrowserTrust.trusted(pageUrl.get(), entry)) { wsHandles.remove(id)?.close(); return }
                        wsHandles[id]?.let { if (text) it.send(data, null) else it.send(null, android.util.Base64.decode(data, android.util.Base64.NO_WRAP)) }
                    }
                    @JavascriptInterface fun close(id: Int) {
                        if (!BrowserTrust.trusted(pageUrl.get(), entry)) { wsHandles.remove(id)?.close(); return }
                        wsHandles.remove(id)?.close()
                    }
                }, "PamTunnelWs")
            }
            url?.let { loadUrl(it) }
        }
    }
    fun cmd(name: String) = web.evaluateJavascript("window.pamBrowser && window.pamBrowser.$name()", null)
    fun reloadViewer() {
        wsHandles.values.forEach { it.close() }; wsHandles.clear()
        web.reload()
    }
    fun reconnect() {
        reconnectAt = System.currentTimeMillis()
        st = st.copy(conn = "reconnecting", reason = null) // 点下就有反应，不等页面回状态
        web.evaluateJavascript(BrowserReconnect.JS) { r -> if (BrowserReconnect.needReload(r)) reloadViewer() }
    }
    LaunchedEffect(reconnectAt) {
        val at = reconnectAt
        if (at == 0L) return@LaunchedEffect
        delay(BrowserReconnect.WAIT_MS)
        if (BrowserReconnect.stalled(at, lastPostAt)) reloadViewer()
    }
    fun pasteToCloud() {
        val cm = ctx.getSystemService(android.content.Context.CLIPBOARD_SERVICE) as ClipboardManager
        val text = cm.primaryClip?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.coerceToText(ctx)?.toString()
        if (text.isNullOrEmpty()) snack.show(tr(R.string.br_clip_empty)) else web.evaluateJavascript(BrowserClipboard.pasteJs(text), null)
    }
    val scope = rememberCoroutineScope()
    var size by remember { mutableStateOf(0 to 0) }
    var presented by remember(taskId) { mutableStateOf(false) }
    var tabBusy by remember(taskId) { mutableStateOf(false) }
    LaunchedEffect(size) {
        val (w, h) = size
        if (w == 0) return@LaunchedEffect
        web.evaluateJavascript("window.pamFit && window.pamFit()", null) // 页面先于布局加载完时，这里补一次尺寸兜底
        val v = jsonOf("width" to w, "height" to h)
        if (!presented) { presented = true; runCatching { g.client.request("browser_task.present", jsonOf("browser_task_id" to taskId, "viewer" to v)) } }
        else { delay(1000); runCatching { g.client.request("browser_task.viewer", jsonOf("browser_task_id" to taskId, "viewer" to v)) } }
    }
    DisposableEffect(taskId) {
        onDispose {
            g.scope.launch { runCatching { g.client.request("browser_task.close", jsonOf("browser_task_id" to taskId)) } }
            wsHandles.values.forEach { it.close() }; wsHandles.clear()
            web.removeJavascriptInterface("PamBrowserHost"); web.removeJavascriptInterface("PamTunnelWs"); web.destroy()
        }
    }
    BackHandler { onBack() }

    val controlling = st.owner == "user"
    // 文件选择框（接管时网页等文件）：弹系统选择器，分块续传到 Core（Uploads.resumable），再 browser_task.set_files 填进网页；取消也告诉 Core。
    // 传失败留着已选文件和各自的 uploadId：点「重试」从 Core 已收到的位置接着传，不从头来
    val fc = rec?.fileChooser?.takeIf { controlling }
    var pending by remember(taskId) { mutableStateOf<List<PendingFile>?>(null) }
    var progress by remember(taskId) { mutableStateOf<Float?>(null) }  // null = 没在传
    var failed by remember(taskId) { mutableStateOf(false) }
    suspend fun setFiles(ids: List<String>) = runCatching { g.client.request("browser_task.set_files", jsonOf("browser_task_id" to taskId, "file_ids" to ids)) }
    fun send(list: List<PendingFile>) {
        failed = false; progress = 0f
        g.scope.launch(kotlinx.coroutines.Dispatchers.IO) {
            val s = g.store.session() ?: run { failed = true; progress = null; return@launch }
            val total = list.sumOf { it.size.coerceAtLeast(0) }.coerceAtLeast(1).toFloat()
            var before = 0L
            for (p in list) {
                if (p.fileId == null) {
                    val r = runCatching {
                        Uploads.resumable(g, p.uri, p.name, p.size, p.mime, "file", s.accessToken, AuthApi.bulkBases(s.coreUrl, p.size), p.uploadId,
                            onUploadId = { p.uploadId = it }, onProgress = { f -> progress = (before + p.size.coerceAtLeast(0) * f) / total })
                    }
                    r.exceptionOrNull()?.let { e ->
                        if (e is Uploads.ResumableFailed) p.uploadId = e.uploadId
                        snack.show(Uploads.failText(e))
                        failed = e !is Uploads.TooLargeErr && e !is Uploads.DiskFullErr; progress = null; return@launch
                    }
                    p.fileId = r.getOrNull()?.fileId ?: run { failed = true; progress = null; return@launch }
                }
                before += p.size.coerceAtLeast(0)
            }
            if (setFiles(list.mapNotNull { it.fileId }).isFailure) { snack.show(tr(R.string.cc_upload_failed)); failed = true; progress = null; return@launch }
            pending = null; progress = null
        }
    }
    fun cancelPick() {
        val l = pending; pending = null; failed = false; progress = null
        g.scope.launch(kotlinx.coroutines.Dispatchers.IO) {
            val s = g.store.session()
            if (s != null) l?.mapNotNull { it.uploadId }?.forEach { u ->
                runCatching { g.http.newCall(okhttp3.Request.Builder().url(AuthApi.httpBase(s.coreUrl) + "/v1/uploads/$u").header("Authorization", "Bearer ${s.accessToken}").delete().build()).execute().close() }
            }
            setFiles(emptyList())
        }
    }
    // 网页文件框：文档选择器为主，没响应自动降级；两条都不通弹「系统文件选择器没响应」，关掉 = 取消（告诉 Core 清掉等待态）
    val pickFiles = rememberPicker(
        imageOnly = false, multiple = true, mime = arrayOf("*/*"),
        onPicked = { uris ->
            if (uris.isEmpty()) cancelPick() else {
                val list = (if (fc?.bool("multiple") == true) uris else uris.take(1)).map { pendingOf(g, it) }
                pending = list; send(list)
            }
        },
        onCancel = { cancelPick() },
        onNotice = { n -> n.show(snack) },
    )
    LaunchedEffect(fc != null) { if (fc != null && pending == null) pickFiles.launch() else if (fc == null) { pending = null; failed = false; progress = null } }

    val gone = st.conn == "gone"
    val ds = st.ds ?: rec?.ds ?: ""
    // vnc 页发来的是它最近一次拿到的状态，优先于列表里的记录；和卡片用同一套条件判断按钮（BU-06、BU-12）
    val shown = rec?.takeIf { !gone }?.let {
        it.patch("display_status" to ds, "control_owner" to (st.owner ?: it.controlOwner), "takeover_allowed" to (st.takeoverAllowed ?: it.takeoverAllowed),
            "preview_available" to (st.preview ?: it.preview), "vnc_available" to (if (st.live == false) false else it.vnc))
    }
    val status = if (controlling || shown == null) null else shown.caption()
    val title = st.title?.takeIf { it.isNotBlank() } ?: rec?.title ?: tr(R.string.br_kind)
    val domain = st.domain ?: rec?.domain
    val showTake = !controlling && shown?.canTakeover() == true
    Column(Modifier.fillMaxSize()) {
        Row(Modifier.fillMaxWidth().padding(horizontal = 6.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            IconButton(onBack) { Icon(FamiliarIcons.back, tr(R.string.back), tint = Muse.text) }
            Column(Modifier.weight(1f).padding(start = 4.dp)) {
                Text(title, style = MuseType.cardTitle, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.semantics { heading() })
                listOfNotNull(domain, status).joinToString(" · ").takeIf { it.isNotBlank() }?.let { Text(it, style = MuseType.caption, maxLines = 1, overflow = TextOverflow.Ellipsis) }
            }
            if (controlling) Pill(tr(R.string.br_hand_back), { cmd("release") }, compact = true)
            else if (showTake) Pill(tr(R.string.br_take_over), { cmd("takeover") }, compact = true, kind = if (shown?.needsYou() == true) PillKind.Primary else PillKind.Secondary)
            shown?.let { TaskMenu(it, onBack) }
        }
        val note = viewerNote(st.conn, st.reason, gone, controlling, st.ended, st.live)?.let { tr(it) }
        if (fc != null) Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            val p = progress
            Text(when { p != null -> tr(R.string.cc_uploading) + " ${(p * 100).toInt()}%"; failed -> tr(R.string.cc_upload_failed); else -> tr(R.string.br_file_waiting) },
                style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.weight(1f, fill = false).semantics { liveRegion = androidx.compose.ui.semantics.LiveRegionMode.Polite })
            if (failed) pending?.let { l -> Pill(tr(R.string.retry), { send(l) }, compact = true) }
            if (pending == null && p == null) Pill(tr(R.string.br_choose_file), { pickFiles.launch() }, compact = true)
            if (p == null) Pill(tr(R.string.cancel), { cancelPick() }, compact = true)
        }
        if (note != null) Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(note, style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.weight(1f, fill = false))
            if (st.conn == "failed") Pill(tr(R.string.br_reconnect), { reconnect() }, compact = true)
        }
        rec?.let { UnavailableNote(it, Modifier.padding(horizontal = 16.dp)) }
        val dls = rec?.downloads ?: emptyList()
        if (dls.isNotEmpty()) Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp).horizontalScroll(rememberScrollState()), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(tr(R.string.br_dl_label), style = MuseType.caption.copy(color = Muse.textSecondary))
            dls.forEach { dl ->
                val dlName = dl.str("name") ?: dl.str("workspace_path")?.substringAfterLast('/') ?: return@forEach
                val dlPath = dl.str("workspace_path") ?: return@forEach
                Pill(dlName, { scope.launch { downloadBrowserFile(g, ctx, taskId, dlName, dlPath, snack) } }, compact = true)
            }
        }
        // 查看器 tab 条（specs/browser-ui.md §1-8 一个窗口可多 tab）：横向滚动，点切、× 关。窗口有 tab 才显示
        val tabs = shown?.tabs ?: emptyList()
        if (tabs.isNotEmpty()) LazyRow(
            Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 2.dp),
            horizontalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            items(tabs, key = { it.str("tab") ?: it.toString() }) { tb ->
                val tabId = tb.str("tab") ?: return@items
                val active = tb.bool("active") == true
                val title = tb.str("title")?.takeIf { it.isNotBlank() }
                    ?: tb.str("url")?.let { runCatching { java.net.URL(it).host.removePrefix("www.") }.getOrNull() ?: it }
                    ?: tr(R.string.br_new_tab)
                Row(
                    Modifier.widthIn(max = 240.dp).clip(RoundedCornerShape(12.dp))
                        .background(if (active) Muse.accentSoft else Muse.surface),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Box(
                        Modifier.weight(1f, fill = false).heightIn(min = 48.dp).selectable(
                            selected = active, enabled = !tabBusy, role = Role.Tab,
                            onClick = {
                                if (!active) {
                                    tabBusy = true
                                    scope.launch {
                                        tabSelect(g, taskId, tabId)?.let { BrowserTasks.patch(it) } ?: snack.show(tr(R.string.br_error))
                                        tabBusy = false
                                    }
                                }
                            },
                        ).padding(start = 12.dp, end = 4.dp), contentAlignment = Alignment.CenterStart,
                    ) {
                        Text(title, style = MuseType.caption.copy(color = if (active) Muse.accent else Muse.textSecondary),
                            maxLines = 1, overflow = TextOverflow.Ellipsis)
                    }
                    IconButton(enabled = !tabBusy, onClick = {
                        tabBusy = true
                        scope.launch {
                            tabClose(g, taskId, tabId)?.let { BrowserTasks.patch(it) } ?: snack.show(tr(R.string.br_error))
                            tabBusy = false
                        }
                    }) {
                        Icon(FamiliarIcons.close, "${tr(R.string.br_close_tab)} · $title", tint = Muse.textTertiary, modifier = Modifier.size(18.dp))
                    }
                }
            }
        }
        Box(Modifier.weight(1f).fillMaxWidth().padding(start = 12.dp, end = 12.dp, top = 4.dp, bottom = 12.dp).navigationBarsPadding()
            .clip(RoundedCornerShape(16.dp)).background(Color.Black)) {
            AndroidView({ web }, Modifier.fillMaxSize().onGloballyPositioned { c ->
                val d = c.size; val dp = ctx.resources.displayMetrics.density
                val s = (d.width / dp).toInt() to (d.height / dp).toInt(); if (s != size) { viewport.set("${s.first}x${s.second}"); size = s }
            })
            if (controlling) Box(
                Modifier.align(Alignment.BottomEnd).padding(12.dp).size(48.dp).clip(CircleShape).background(Muse.surface)
                    .clickable(onClickLabel = tr(R.string.br_keyboard)) {
                        cmd("keyboard"); web.requestFocus()
                        (ctx.getSystemService(android.content.Context.INPUT_METHOD_SERVICE) as InputMethodManager).showSoftInput(web, 0)
                    }.semantics { contentDescription = tr(R.string.br_keyboard) },
                contentAlignment = Alignment.Center,
            ) { Icon(FamiliarIcons.keyboard, null, tint = Muse.text) }
            // 剪贴板（控制中且 Core 说能互通才有）：「粘贴到云端」读系统剪贴板交给 paste(text)；「复制到本机」取云端剪贴板，结果经 {clipboard_write} 回来
            if (controlling && st.clipboard) Row(Modifier.align(Alignment.BottomStart).padding(start = 12.dp, end = 68.dp, bottom = 12.dp).horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Pill(tr(R.string.br_clip_paste), { pasteToCloud() }, compact = true)
                Pill(tr(R.string.br_clip_copy), { web.evaluateJavascript(BrowserClipboard.COPY_JS, null) }, compact = true)
            }
        }
    }
}
