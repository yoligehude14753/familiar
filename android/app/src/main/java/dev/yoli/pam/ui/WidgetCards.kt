// 聊天里的网页卡（html_widget）和图片选择卡（image_picker），由 ChatCards.kt 的 PresentationCard 分发；数据形状见 proto/CONTRACT.md。
// 网页卡：WebView 只开 JS，关文件 / content 访问、禁网络加载、不加 JS 桥、不跳转不弹窗（Core 另加了禁联网的 CSP）；高度按 data.height，没有就量页面高度（80–600dp，再高卡内滚）。
// 图片选择卡：两列（超过 4 张三列）网格，单选点一下就发，多选点完按「选好了」；调 chat.image_picker.select，选过后只显示已选、不能再选。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import android.annotation.SuppressLint
import android.content.Intent
import android.view.ViewGroup
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.arr
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.intOrNull

/** 两种卡的纯逻辑（同 web lib/widgetCards.ts） */
object WidgetCardLogic {
    const val START = 160
    const val AUTO_MAX = 600

    /** data.height（Core 已夹到 80–1200）优先；否则用量到的高度，夹到 80–600；都没有用占位 */
    fun height(given: Long?, measured: Int?): Int = when {
        given != null && given > 0 -> given.toInt().coerceIn(80, 1200)
        measured != null && measured > 0 -> measured.coerceIn(80, AUTO_MAX)
        else -> START
    }

    /** 服务端已选的编号（从 1 起） */
    fun picked(state: JsonObject?): List<Int> = state?.arr("selectedIndexes").orEmpty().mapNotNull { (it as? JsonPrimitive)?.intOrNull }

    fun cap(d: JsonObject): Int {
        val n = d.arr("images").size
        if (d.bool("multiple") != true) return 1
        val m = d.long("max_select")?.toInt()?.takeIf { it > 0 } ?: n
        return m.coerceIn(1, maxOf(1, n))
    }

    /** 多选点一张：已选的取消，没满就加上，满了不变 */
    fun toggle(cur: List<Int>, i: Int, cap: Int): List<Int> = when {
        i in cur -> cur - i
        cur.size >= cap -> cur
        else -> (cur + i).sorted()
    }

    /** 失败提示：already_selected 不提示（Core 已推最新状态）；断线、超时单独说；其余同选项卡 */
    fun error(e: Throwable): String? = when ((e as? RpcException)?.code) {
        "already_selected" -> null
        "offline" -> tr(R.string.wc_err_offline)
        "timeout" -> tr(R.string.wc_err_timeout)
        "busy" -> tr(R.string.card_err_busy)
        "not_found" -> tr(R.string.card_err_gone)
        else -> tr(R.string.card_err_retry)
    }
}

@Composable
fun HtmlWidgetCard(p: Presentation, onOpenArtifact: (String) -> Unit) {
    val graph = LocalGraph.current
    val d = p.data
    val html = d.str("html")?.takeIf { it.isNotBlank() } ?: return
    val title = d.str("title")?.takeIf { it.isNotBlank() } ?: tr(R.string.wc_web_card)
    val given = d.long("height")
    val annual = d.bool("annual_report") == true
    val artifactId = d.str("artifact_id")?.takeIf { it.isNotBlank() }
    var measured by remember(p.id) { mutableStateOf<Int?>(null) }
    var linkState by remember(p.id) { mutableStateOf(AnnualReportShare.LinkState.LOADING) }
    var linkUrl by remember(p.id) { mutableStateOf<String?>(null) }
    var shareOpen by remember(p.id) { mutableStateOf(false) }
    var attempt by remember(p.id) { mutableIntStateOf(0) }
    var createLink by remember(p.id) { mutableStateOf(true) }
    val visibleSha = d.str("artifact_sha256") ?: d.str("expected_sha256")
    if (annual && artifactId != null && shareOpen) {
        // 仅用户打开分享面板时取当前链接，并携带这张卡可见版本的 expected_sha256 / presentation_id。
        LaunchedEffect(p.id, attempt, shareOpen) {
            linkState = AnnualReportShare.LinkState.LOADING
            linkUrl = null
            // 初次显式打开分享才签发；过期/重试按钮只读复核当前已有分享，不重开已撤销的 token。
            val (state, url) = ArtifactShare.checkLink(graph, artifactId, p.id, visibleSha, create = createLink)
            linkState = state
            linkUrl = url
        }
        // 另一端撤销 / 重做或网络模式变化：立即清空打开的链接并禁用复制/系统分享/平台按钮，重新打开或重试再核对。
        LaunchedEffect(p.id, shareOpen, artifactId) {
            graph.client.events.collect { e ->
                val relevant = e.event == "network.updated" ||
                    (e.event == "artifacts.updated" && (e.payload.str("artifact_id") == null || e.payload.str("artifact_id") == artifactId))
                if (relevant) {
                    // 初次签发链接时 Core 也会广播 change=shared 给发起端；不能把当前面板的成功回包误判成内容已更新。
                    val change = e.payload.str("change")
                    if (e.event == "artifacts.updated" && change in setOf("shared", "created")) return@collect
                    linkUrl = null
                    linkState = AnnualReportShare.LinkState.STALE
                }
            }
        }
    }
    Column(Modifier.fillMaxWidth()) {
        Row(Modifier.fillMaxWidth().padding(bottom = 8.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(title, style = MuseType.cardTitle, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
            artifactId?.let { aid ->
                IconButton(onClick = { onOpenArtifact(aid) }, modifier = Modifier.size(32.dp)) {
                    Icon(FamiliarIcons.ext, tr(R.string.wc_open_full), tint = Muse.textTertiary, modifier = Modifier.size(16.dp))
                }
            }
            if (annual && artifactId != null) {
                IconButton(onClick = { createLink = true; shareOpen = true }, modifier = Modifier.size(32.dp)) {
                    Icon(FamiliarIcons.share, tr(R.string.annual_report_share), tint = Muse.textTertiary, modifier = Modifier.size(16.dp))
                }
            }
        }
        WidgetWebView(html, measure = given == null, onHeight = { measured = it },
            modifier = Modifier.fillMaxWidth().height(WidgetCardLogic.height(given, measured).dp).clip(RoundedCornerShape(12.dp)))
    }
    if (shareOpen && annual && artifactId != null) {
        AnnualReportShareDialog(
            title = title,
            state = linkState,
            url = linkUrl,
            onDismiss = { shareOpen = false },
            onRetry = { createLink = false; linkUrl = null; attempt++ },
            onOpenLatest = { shareOpen = false; onOpenArtifact(artifactId) },
            onFresh = {
                // 动作前只读复核已签发链接；已停止分享 / TTL 到期不回写新 token。
                val r = ArtifactShare.checkLink(graph, artifactId, p.id, visibleSha, create = false)
                linkState = r.first
                linkUrl = r.second
                r
            },
        )
    }
}

/**
 * 年报卡的三个动作（纯逻辑，单测直接测，不碰 Activity / 资源）：
 * 复制链接 = Core 的 share_url 原样；复制全文 = 当前渠道文案 + 换行 + 完整链接；
 * 系统分享 = ACTION_SEND + 纯文本交给系统选择器，发不发、发给谁由用户在目标 App 里点（没有自动发、没有「已发送」）。
 * 中文文案与 web/lib/annualReportShare.ts 的中文版一字不差；英文由 global 渠道资源提供。
 */
object AnnualReportShare {
    const val MESSAGE = "Hi，这是familiar帮我总结的我使用agent的一年。下载familiar 来帮你总结你的AI 2026吧"

    // Intent.ACTION_SEND / "text/plain" / Intent.EXTRA_* 的字面值：纯逻辑不依赖 android.jar 的桩，单测里也不用造 Intent
    const val ACTION = "android.intent.action.SEND"
    const val TYPE = "text/plain"
    const val EXTRA_SUBJECT = "android.intent.extra.SUBJECT"
    const val EXTRA_TEXT = "android.intent.extra.TEXT"

    /** Core works/artifacts.py 在「这台电脑还没有对外地址」时回的错误码（share() 的 error，也是 RpcException.code） */
    const val NO_PUBLIC_BASE = "no_public_base"

    enum class LinkState { LOADING, READY, UNAVAILABLE, STALE, FAILED }

    /** 复制全文：版本文案 + 换行 + 完整链接（链接原样，不截断、不加参数） */
    fun payload(url: String, message: String = MESSAGE): String = "$message\n$url"

    /** 两个复制动作各自给什么：「复制链接」只给链接，「复制全文」给文案 + 链接 */
    fun copyTextFor(url: String, message: String = MESSAGE, link: Boolean): String = if (link) url else payload(url, message)

    /** 能分享的链接必须是绝对 http(s) 地址：没给、空串、只有 /v1/shared/<tok> 这种裸路径都不算 */
    fun usableUrl(url: String?): String? = url?.trim()?.takeIf { Regex("""^https?://\S+$""").matches(it) }

    fun shareable(url: String?): Boolean = usableUrl(url) != null

    private val STALE_CODES = setOf(
        "stale", "conflict", "stale_artifact", "stale_report", "stale_version",
        "version_conflict", "artifact_conflict", "outdated", "outdated_version",
    )

    fun isStaleCode(code: String?): Boolean {
        val normalized = code?.lowercase() ?: return false
        return normalized in STALE_CODES
    }

    /** Core 的回执（或抛出来的错误码）→ 卡上状态 + 链接：冲突/stale 或非 ok 不得把任何链接字段变成成功。 */
    fun resolve(res: JsonObject? = null, failureCode: String? = null): Pair<LinkState, String?> {
        val error = res?.str("error") ?: failureCode
        if (res?.bool("stale") == true || res?.bool("conflict") == true || isStaleCode(error) || res?.str("unavailable") == "stale") {
            return LinkState.STALE to null
        }
        if (res?.bool("ok") == false) {
            return if (error == NO_PUBLIC_BASE || res?.bool("no_public_base") == true) {
                LinkState.UNAVAILABLE to null
            } else {
                LinkState.FAILED to null
            }
        }
        val unavailable = error == NO_PUBLIC_BASE || res?.bool("no_public_base") == true ||
            res?.str("unavailable") == NO_PUBLIC_BASE
        if (unavailable) return LinkState.UNAVAILABLE to null
        val url = usableUrl(res?.str("share_url")) ?: usableUrl(res?.str("visitor_url"))
        return if (url != null && res?.bool("available") != false && res?.bool("copyable") != false) {
            LinkState.READY to url
        } else {
            LinkState.FAILED to null
        }
    }

    fun staleTitle(english: Boolean): String = if (english) "This report has been updated" else "这份年报已经更新"

    fun staleHint(english: Boolean): String = if (english) {
        "Open the latest report before sharing. The previous version cannot be shared as the current report."
    } else {
        "请打开最新报告后再分享，旧报告的内容不能当作当前版本发出。"
    }

    fun openLatestLabel(english: Boolean): String = if (english) "Open latest report" else "打开最新报告"

    /**
     * 一次系统分享的规格（纯数据，单测直接查字段）：
     * action 只有 ACTION_SEND；extras 只许标题和全文两条，没有流 / URI / HTML 版；pkg 只是限定包名，不改变「谁按发送」。
     */
    data class SendSpec(val action: String, val type: String, val extras: Map<String, String>, val pkg: String? = null, val flags: Int = 0)

    fun sendSpec(title: String, url: String, pkg: String? = null, message: String = MESSAGE): SendSpec =
        SendSpec(ACTION, TYPE, mapOf(EXTRA_SUBJECT to title, EXTRA_TEXT to payload(url, message)), pkg)

    fun intent(spec: SendSpec): Intent {
        val i = Intent(spec.action).setType(spec.type)
        spec.extras.forEach { (k, v) -> i.putExtra(k, v) }
        if (spec.pkg != null) i.setPackage(spec.pkg)
        if (spec.flags != 0) i.addFlags(spec.flags)
        return i
    }

    /** 「系统分享」：交给系统选择器，用户自己选目标 App（这里不 setPackage） */
    fun chooser(title: String, url: String, chooserTitle: String, message: String = MESSAGE): Intent =
        Intent.createChooser(intent(sendSpec(title, url, message = message)), chooserTitle)

    /** 平台快捷入口：包名只用来限定「打开哪个 App」，点开后在那个 App 里由用户自己粘贴 / 选会话 / 按发送 */
    data class Target(val label: Int, val pkg: String)

    val TARGETS: List<Target> = listOf(
        Target(R.string.annual_report_platform_wechat, "com.tencent.mm"),
        Target(R.string.annual_report_platform_moments, "com.tencent.mm"),
        Target(R.string.annual_report_platform_xhs, "com.xingin.xhs"),
        Target(R.string.annual_report_platform_qq, "com.tencent.mobileqq"),
        Target(R.string.annual_report_platform_feishu, "com.ss.android.lark"),
    )
}

/** 只有用户点了分享按钮才出现链接、复制和平台跳转。 */
@Composable
private fun AnnualReportShareDialog(
    title: String,
    state: AnnualReportShare.LinkState,
    url: String?,
    onDismiss: () -> Unit,
    onRetry: () -> Unit,
    onOpenLatest: (() -> Unit)? = null,
    onFresh: suspend () -> Pair<AnnualReportShare.LinkState, String?> = { AnnualReportShare.LinkState.FAILED to null },
) {
    val ctx = LocalContext.current
    val snack = LocalSnack.current
    val dialogScope = rememberCoroutineScope()
    // 剪贴板回执：Android 13+ 系统自己弹一条，不再叠 snackbar（同 Artifacts.kt 的复制）
    fun copied(done: Int) {
        if (android.os.Build.VERSION.SDK_INT < android.os.Build.VERSION_CODES.TIRAMISU) snack.show(tr(done))
    }
    fun copy(value: String, done: Int) {
        runCatching { copyText(ctx, value) }.onSuccess { copied(done) }.onFailure { snack.show(tr(R.string.copy_failed)) }
    }
    fun open(pkg: String?, message: String) {
        if (AnnualReportShare.usableUrl(url) == null) return
        dialogScope.launch {
            // 每次复制 / 系统分享 / 平台动作前重新向 Core 核对可见版本；stale 不执行任何发送或剪贴板动作。
            val (freshState, freshUrl) = onFresh()
            val u = AnnualReportShare.usableUrl(freshUrl) ?: return@launch
            if (freshState != AnnualReportShare.LinkState.READY) return@launch
            val send = if (pkg != null) {
                val copied = runCatching { copyText(ctx, AnnualReportShare.copyTextFor(u, message, link = false)) }.isSuccess
                if (copied && android.os.Build.VERSION.SDK_INT < android.os.Build.VERSION_CODES.TIRAMISU) {
                    snack.show(tr(R.string.annual_report_share_copied_hint))
                } else if (!copied) {
                    snack.show(tr(R.string.copy_failed))
                }
                AnnualReportShare.intent(AnnualReportShare.sendSpec(title, u, pkg, message))
            } else {
                AnnualReportShare.chooser(title, u, tr(R.string.annual_report_share_choose), message)
            }
            runCatching { ctx.startActivity(send.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
                .onFailure {
                    runCatching { ctx.startActivity(AnnualReportShare.chooser(title, u, tr(R.string.annual_report_share_choose), message).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
                }
        }
    }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(tr(R.string.annual_report_share)) },
        text = {
            Column(
                Modifier.heightIn(max = 480.dp).verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                val readyUrl = AnnualReportShare.usableUrl(url)
                val english = tr(R.string.lang_code).startsWith("en")
                when (state) {
                    AnnualReportShare.LinkState.LOADING -> Text(tr(R.string.annual_report_share_preparing), style = MuseType.caption)
                    AnnualReportShare.LinkState.UNAVAILABLE -> Text(tr(R.string.annual_report_share_unavailable), style = MuseType.caption)
                    AnnualReportShare.LinkState.STALE -> {
                        Text(AnnualReportShare.staleTitle(english), style = MuseType.body)
                        Text(AnnualReportShare.staleHint(english), style = MuseType.caption)
                        onOpenLatest?.let { openLatest ->
                            TextButton(onClick = openLatest) { Text(AnnualReportShare.openLatestLabel(english)) }
                        }
                    }
                    AnnualReportShare.LinkState.FAILED -> {
                        Text(tr(R.string.annual_report_share_failed), style = MuseType.caption)
                        TextButton(onClick = onRetry) { Text(tr(R.string.annual_report_share_retry)) }
                    }
                    AnnualReportShare.LinkState.READY -> if (readyUrl != null) {
                        val message = tr(R.string.annual_report_share_message)
                        Text(message, style = MuseType.body)
                        androidx.compose.foundation.text.selection.SelectionContainer {
                            Text(readyUrl, style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.fillMaxWidth())
                        }
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(2.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                            val pad = PaddingValues(horizontal = 8.dp, vertical = 4.dp)
                            TextButton(onClick = { dialogScope.launch { val r = onFresh(); val u = AnnualReportShare.usableUrl(r.second); if (r.first == AnnualReportShare.LinkState.READY && u != null) copy(AnnualReportShare.copyTextFor(u, link = true), R.string.cp_link_copied) } }, contentPadding = pad) {
                                Text(tr(R.string.annual_report_copy_link))
                            }
                            TextButton(onClick = { dialogScope.launch { val r = onFresh(); val u = AnnualReportShare.usableUrl(r.second); if (r.first == AnnualReportShare.LinkState.READY && u != null) copy(AnnualReportShare.copyTextFor(u, message, link = false), R.string.copied_short) } }, contentPadding = pad) {
                                Text(tr(R.string.annual_report_copy_content))
                            }
                            TextButton(onClick = { open(null, message) }, contentPadding = pad) { Text(tr(R.string.annual_report_share_system)) }
                        }
                        Text(tr(R.string.annual_report_share_platforms), style = MuseType.caption.copy(color = Muse.textTertiary))
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            AnnualReportShare.TARGETS.forEach { t -> Pill(tr(t.label), { open(t.pkg, message) }, compact = true) }
                        }
                    }
                }
            }
        },
        confirmButton = { TextButton(onClick = onDismiss) { Text(tr(R.string.done)) } },
    )
}

@SuppressLint("SetJavaScriptEnabled")
@Composable
private fun WidgetWebView(html: String, measure: Boolean, onHeight: (Int) -> Unit, modifier: Modifier) {
    AndroidView(
        factory = { c ->
            WebView(c).apply {
                // Compose 已确定视口尺寸。WRAP_CONTENT 会让按视口高度布局的页面在 WebView 中量到 0。
                layoutParams = ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
                settings.apply {
                    javaScriptEnabled = true
                    allowFileAccess = false
                    allowContentAccess = false
                    domStorageEnabled = false
                    blockNetworkLoads = true
                    javaScriptCanOpenWindowsAutomatically = false
                    setSupportMultipleWindows(false)
                    setGeolocationEnabled(false)
                    mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
                }
                android.webkit.CookieManager.getInstance().setAcceptThirdPartyCookies(this, false)
                webViewClient = object : WebViewClient() {
                    override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest) = true // 卡内链接、跳转一律不走
                    override fun onPageFinished(view: WebView, url: String?) {
                        if (!measure) return
                        val js = "Math.ceil(Math.max(document.documentElement.getBoundingClientRect().height,document.body?document.body.scrollHeight:0))"
                        val read = { view.evaluateJavascript(js) { v -> v?.toDoubleOrNull()?.toInt()?.takeIf { it > 0 }?.let(onHeight) } }
                        read(); view.postDelayed(read, 400) // 页面脚本画完图表后再量一次
                    }
                }
                loadDataWithBaseURL(null, html, "text/html", "utf-8", null)
            }
        },
        onRelease = { it.destroy() },
        modifier = modifier,
    )
}

@Composable
fun ImagePickerCard(p: Presentation, vm: ChatViewModel) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val d = p.data
    val multiple = d.bool("multiple") == true
    val cap = WidgetCardLogic.cap(d)
    val shown = d.objs("images").mapIndexedNotNull { i, o -> ChatImage.of(o)?.let { Triple(i + 1, it, o.str("label")) } }
    if (shown.size < 2) return
    val busy = vm.state.collectAsState().value.turnActive
    val server = WidgetCardLogic.picked(p.state)
    var local by remember(p.id) { mutableStateOf<List<Int>>(emptyList()) } // Core 已接受、delta 还没到时的已选
    var cur by remember(p.id) { mutableStateOf<List<Int>>(emptyList()) }
    var sending by remember(p.id) { mutableStateOf(false) }
    val done = server.ifEmpty { local }
    val locked = done.isNotEmpty() || sending
    fun send(indices: List<Int>) {
        if (locked || busy || indices.isEmpty()) return
        sending = true; cur = indices
        scope.launch {
            runCatching { g.client.request("chat.image_picker.select", jsonOf("presentation_id" to p.id, "indices" to indices,
                "client_tz" to runCatching { java.util.TimeZone.getDefault().id }.getOrNull())) }
                .onSuccess { r -> local = WidgetCardLogic.picked(r.obj("state")).ifEmpty { indices } }
                .onFailure { e -> cur = if (multiple) indices else emptyList(); WidgetCardLogic.error(e)?.let { snack.show(it) } }
            sending = false
        }
    }
    val marked = done.ifEmpty { cur }
    val cols = if (shown.size > 4) 3 else 2
    val group = d.str("prompt")?.takeIf { it.isNotBlank() }
    Column(Modifier.fillMaxWidth().semantics { contentDescription = group ?: tr(R.string.wc_pick_group) }) {
        group?.let { Text(it, style = MuseType.cardTitle, modifier = Modifier.padding(bottom = 10.dp)) }
        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            shown.chunked(cols).forEach { row ->
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    row.forEach { (n, img, label) ->
                        val sel = n in marked
                        val full = multiple && !sel && cur.size >= cap
                        val off = (locked && !sel) || (!locked && (busy || full))
                        PickCell(img, n, label, sel, off, spin = sending && sel, modifier = Modifier.weight(1f)) {
                            if (locked || busy) return@PickCell
                            if (!multiple) send(listOf(n)) else cur = WidgetCardLogic.toggle(cur, n, cap)
                        }
                    }
                    repeat(cols - row.size) { Box(Modifier.weight(1f)) }
                }
            }
        }
        if (done.isNotEmpty()) Text(tr(R.string.wc_picked_n, done.size), style = MuseType.caption, modifier = Modifier.padding(top = 8.dp))
        else if (multiple) {
            Text(tr(R.string.wc_pick_max, cap), style = MuseType.caption, modifier = Modifier.padding(top = 8.dp))
            val ok = cur.isNotEmpty() && !sending && !busy
            Box(Modifier.padding(top = 8.dp).fillMaxWidth().heightIn(min = 44.dp).clip(RoundedCornerShape(22.dp)).background(Muse.surface)
                .clickable(enabled = ok, role = Role.Button) { send(cur) }.alpha(if (ok) 1f else 0.4f), contentAlignment = Alignment.Center) {
                Text(if (sending) tr(R.string.sending) else tr(R.string.wc_pick_done, cur.size, cap), style = MuseType.body)
            }
        }
    }
}

@Composable
private fun PickCell(img: ChatImage, n: Int, label: String?, sel: Boolean, off: Boolean, spin: Boolean, modifier: Modifier, onTap: () -> Unit) {
    var k by remember { mutableIntStateOf(0) }
    val r = rememberPic(img, ImageDecode.Spec.cell, k)
    val pic = r?.getOrNull()
    val name = label?.takeIf { it.isNotBlank() } ?: img.name.ifBlank { tr(R.string.wc_image_n, n) }
    val shape = RoundedCornerShape(12.dp)
    Column(modifier.alpha(if (off) 0.4f else 1f)) {
        Box(Modifier.fillMaxWidth().aspectRatio(1f).clip(shape).background(Muse.agentBubble)
            .then(if (sel) Modifier.border(3.dp, Muse.accent, shape) else Modifier.border(1.dp, Muse.divider, shape))
            .clickable(enabled = r != null && (pic == null || !off), role = Role.Button) { if (pic == null) k++ else onTap() }
            .semantics { contentDescription = name; selected = sel },
            contentAlignment = Alignment.Center) {
            when {
                r == null -> Box(Modifier.fillMaxSize().background(Muse.surface))
                pic == null -> Text(tr(R.string.image_failed_retry), style = MuseType.caption, textAlign = TextAlign.Center, modifier = Modifier.padding(8.dp))
                pic.bmp != null -> Image(pic.bmp, null, Modifier.fillMaxSize().padding(if (sel) 3.dp else 0.dp).clip(shape), contentScale = ContentScale.Crop)
                else -> Box(Modifier.fillMaxSize().background(Muse.surface)) // 动图在选择卡里不播，占位
            }
            if (sel) Box(Modifier.align(Alignment.TopEnd).padding(6.dp).size(24.dp).clip(CircleShape).background(Muse.accent), contentAlignment = Alignment.Center) {
                if (spin) CircularProgressIndicator(Modifier.size(14.dp), strokeWidth = 1.5.dp, color = androidx.compose.ui.graphics.Color.White)
                else Icon(FamiliarIcons.check, null, tint = androidx.compose.ui.graphics.Color.White, modifier = Modifier.size(16.dp))
            }
        }
        if (!label.isNullOrBlank()) Text(label, style = MuseType.caption, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(top = 4.dp))
    }
}
