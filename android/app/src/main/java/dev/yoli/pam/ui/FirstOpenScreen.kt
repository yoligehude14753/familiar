// 首屏（user journey 2.2 / 2.3 / 2.5，计划第二节「1 + N（Agent Computer）」）：手机自己跑不了 Familiar。
// 术语统一 1 + N：`1` = 跑着 Core 的那台**Agent Computer**（电脑或云主机），`N` = 任意终端（这台手机）。
// 只有两个动作：[ 扫码 ]（相机实时取景，扫到即加入）+ 万能粘贴框（同一段文字里认三种链接）：
//   · 加入链接 familiar://join#… 或 https://…#join=…（JoinLink 两种写法都认）→ Graph.join 直连，扫码/粘贴之后由连接循环进场；
//     载荷可选自带 `s`（算力链接码，CONTRACT-1plusn §3.1）：一次配对同时挂上算力，不再让用户贴第二条链接；
//   · Agent Computer 地址（局域网 / Tailscale 上的 Core 直连地址）→ 存成自选入口重连（局域网里 Core 免登录）；
//   · 算力链接 https://<站点>/s#FAMILIAR-… 或 familiar://share?code=… → 手机端**不消费、不暂存**，
//     改给 D1 的双出口：① 一键复制「下载页 + 算力链接」发给电脑（电脑装上就自动接上这份算力）；② 部署云主机（OwnMachinePage）。
// 四选一卡片、「朋友的分享先引导去电脑」那一页、没有服务器的长篇说明页都已物理删除。
// 底部极低调的一行是「部署到远程 / 云端主机 ›」（OwnMachinePage：填 SSH 把 Familiar 装到那台机器上，它就是你的 `1`）——
// 旧的「我有服务器」入口已删（计划 D1 / 术语对齐：`1` 统一叫 Agent Computer，不再按操作系统命名）。
// 冷启动要不要进这一屏仍由 needsFirstOpen 判：公开包、没自选入口、没调试覆盖地址、本机也没有登录会话。
package dev.yoli.pam.ui

import android.content.ClipboardManager
import android.content.Context
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.R
import dev.yoli.pam.diag.AppLog
import dev.yoli.pam.net.RouteTry
import dev.yoli.pam.tr
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** 解析用户输入的入口地址 → customEntry。
 * 支持：落地页格式 https://<站点>/h/<hostId>，以及任意 http/https 直连地址（术语不上屏，这里只是解析）。
 * 返回 null 表示格式不合法（不是 http/https 或空白）。 */
internal fun parseEntryInput(text: String): dev.yoli.pam.data.SecureStore.CustomEntry? {
    val url = text.trim().trimEnd('/').takeIf { it.isNotBlank() } ?: return null
    val uri = runCatching { java.net.URI(url) }.getOrNull() ?: return null
    if (uri.scheme !in setOf("http", "https") || uri.host.isNullOrBlank() || uri.rawUserInfo != null || uri.rawFragment != null) return null
    if (dev.yoli.pam.Endpoints.isSiteHost(uri.host) && uri.path in setOf("/s", "/s.html", "/download")) return null
    val hostId = Regex("/h/([a-z2-7]{16})$").find(url)?.groupValues?.get(1) ?: ""
    return dev.yoli.pam.data.SecureStore.CustomEntry(url = url, hostId = hostId, corePub = "")
}

/** 输入框里是不是粘了「添加这台设备」的加入链接（familiar://join#… / https://…#join=…，整条或夹在消息里）：是就返回链接 */
fun joinLinkIn(text: String): String? = dev.yoli.pam.net.JoinLink.find(text)?.takeIf { dev.yoli.pam.net.JoinLink.parse(it) != null }

/** 冷启动要不要进首屏：只有公开包（没有出厂入口、没有调试覆盖地址）、从未配置自选入口、本机也没有登录会话时才进。 */
fun needsFirstOpen(hasSession: Boolean, hasCustomEntry: Boolean, hasOverride: Boolean, hasBootstrap: Boolean): Boolean =
    !hasSession && !hasCustomEntry && !hasOverride && !hasBootstrap

/**
 * 后台保活引导（Android 11 及以下才有这一屏；12+ 由配对后的 shell 一把开）要不要显示。
 * 首屏永远排在它前面：先把设备接上，进主框架前再引导保活，不要一打开就先抛一串权限（K20 冒烟）。
 */
fun needsKeepAliveGuide(onboarded: Boolean, shellSupported: Boolean): Boolean = !onboarded && !shellSupported

/** OpenRequest.tab：进主框架后打开 设置 › 模型 › 添加来源（MainScaffold 认这个值） */
const val MODEL_SETUP_TAB = "settings:model-new"

/** 粘贴框里那段字是什么：加入链接 / 算力链接（手机不消费）/ 服务器地址 / 形状像加入链接但本版本不认 / 什么都不是。
 *  [JoinShaped] 是 P2-7 补的：旧包装出去的 scheme、别的渠道生成的链接、载荷被截断的链接都落在这里——
 *  以前它们和「随便一段字」一起归 [Bad]，界面一律说「剪贴板里没有加入链接」，用户以为剪贴板没粘上。 */
internal enum class PasteKind { Join, Compute, Entry, JoinShaped, Bad }

/**
 * D1（计划第五节「手机纯新/拿到算力链接无闭环」）：手机拿到算力链接时的双出口。
 * 手机上不兑换、不暂存算力链接（兑换发生在跑 Core 的那台 Agent Computer 上），所以给两条出路：
 *   ① 一键复制「下载页 + 算力链接」并发给电脑 —— 电脑装好 Familiar 首屏会自动接上这份算力（跨端续接）；
 *   ② 部署云主机 —— 没有自己的电脑可装时，把 Familiar 装到云主机上，那台就是 `1`。
 * 纯逻辑（拼装那段可直接发给电脑的文字），单测见 FirstOpenScreenTest。
 */
internal object ComputeHandoff {
    /** 发给电脑的那段文字：下载页一行 + 算力链接一行（电脑端复制到剪贴板就能认出来） */
    fun message(shareLink: String, downloadUrl: String): String = downloadUrl.trim() + "\n" + shareLink.trim()

    /** 系统分享的标题（ACTION_SEND 的 chooser 标题用，不上屏到正文里） */
    fun subject(): String = "Familiar"
}

internal fun pasteKind(text: String?): PasteKind {
    val s = text?.trim().orEmpty()
    if (s.isBlank()) return PasteKind.Bad
    if (joinLinkIn(s) != null) return PasteKind.Join
    // 认得是加入链接的形状（scheme + join），但载荷解析不了：形状对、内容坏了（截断 / 版本不对 / 公钥不是 32 字节）
    if (dev.yoli.pam.net.JoinLink.find(s) != null) return PasteKind.JoinShaped
    if (ShareCode.fromLink(s) != null) return PasteKind.Compute
    if (parseEntryInput(s) != null) return PasteKind.Entry
    // 契约 4 第 4 条（D11）：前三条都不中，才看「整个框里就是 16 位裸口令」（去分隔符恰 16 位、非纯数字、Crockford Base32）
    if (ShareCode.bare(s) != null) return PasteKind.Compute
    // 有链接形状、但不是本版本认的 scheme（旧包 / 另一个渠道）：仍然要单独说一句，不能说成剪贴板是空的
    if (dev.yoli.pam.net.JoinLink.looksLikeJoinLink(s)) return PasteKind.JoinShaped
    return PasteKind.Bad
}

/** [PasteKind.JoinShaped] 该说哪一句：载荷坏了（join_bad_link）与「不是本版本认的链接」（join_clip_not_ours）分开说 */
internal fun joinShapedNote(text: String?): String =
    if (dev.yoli.pam.net.JoinLink.find(text) != null) tr(R.string.join_bad_link) else tr(R.string.join_clip_not_ours)

/**
 * 首屏（L1 极简，P0-8）：只留一个主按钮 [ 扫码加入 ] + 一条轻量的「粘贴加入链接」+ 底部极弱化的「部署到远程 / 云端主机 ›」。
 * 大输入框 + 连接 + 粘贴三件套不再平铺在一级菜单上；相册入口只存在于扫码页里（ui/JoinScan.kt）；底层线路的术语不上屏。
 * 「粘贴加入链接」先直接尝读剪贴板：已经是一条合法加入链接就发起加入，剪贴板空 / 不是链接才展开一个轻输入框让人手贴。
 * 失败一律**看得见**（P0-3）：红色错误卡写明原因；node_taken 给「用新设备标识重试」；网络不通逐条列出每条线路的原因 + 「再试一次」。
 * [onDone] 在设备接上（加入成功 / 存下入口并连上）后回调，调用方切到 Route.Main；
 * [onOpenTab] 切到 Route.Main 并打开某个页（OpenRequest.tab），装服务器就绪页没有模型时用它去 设置 › 模型 › 添加来源。
 */
@Composable
fun FirstOpenScreen(onDone: () -> Unit, onOpenTab: (String) -> Unit = { onDone() }) {
    val ctx = LocalContext.current
    val g = LocalGraph.current
    var own by remember { mutableStateOf(false) } // 「部署到远程 / 云端主机 ›」
    var text by remember { mutableStateOf("") }
    var scanOpen by remember { mutableStateOf(false) }
    var entryOpen by remember { mutableStateOf(false) } // 「粘贴加入链接」展开的轻输入框（默认不占版面）
    var note by remember { mutableStateOf<String?>(null) }
    var bad by remember { mutableStateOf(false) }
    var checking by remember { mutableStateOf(false) }
    // D1：粘进来的是算力链接时，留在这张双出口卡上（手机不兑换、不暂存）
    var computeLink by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()

    // 扫码加入（本页按钮或 familiar://join 深链 / https://…#join= 粘贴）连上后已有会话：进主界面
    val conn by g.client.state.collectAsStateWithLifecycle()
    LaunchedEffect(conn) { if (conn is dev.yoli.pam.net.ConnState.Connected && g.store.session() != null) onDone() }
    val joinProgress by g.joinProgress.collectAsStateWithLifecycle()
    val joinError by g.joinError.collectAsStateWithLifecycle()
    val joinErrorCode by g.joinErrorCode.collectAsStateWithLifecycle()
    // 这一次加入里每条线路各自为什么没通（App.joinCredentials 汇总，纯数据）
    val joinDiag by g.joinDiag.collectAsStateWithLifecycle()
    val joinSkipped by g.joinSkipped.collectAsStateWithLifecycle()

    fun clipText(): String? =
        (ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager).primaryClip?.getItemAt(0)?.coerceToText(ctx)?.toString()

    /** 服务器地址：先摸一次 /v1/health 确认那头真是 Familiar（8 s 上限），再存入口重连 */
    fun useEntry(entry: dev.yoli.pam.data.SecureStore.CustomEntry) {
        val http = g.http.newBuilder().callTimeout(8, java.util.concurrent.TimeUnit.SECONDS).build()
        checking = true
        scope.launch {
            val ok = withContext(Dispatchers.IO) {
                runCatching {
                    http.newCall(okhttp3.Request.Builder().url(entry.url.trimEnd('/') + "/v1/health").build()).execute().use { r ->
                        val raw = if (r.isSuccessful) r.body?.string().orEmpty() else ""
                        raw.isNotBlank() && (kotlinx.serialization.json.Json.parseToJsonElement(raw) as? kotlinx.serialization.json.JsonObject)?.containsKey("core_id") == true
                    }
                }.getOrDefault(false)
            }
            checking = false
            if (!ok) { note = tr(R.string.fo_entry_unreachable); bad = true; return@launch }
            g.store.saveCustomEntry(entry.url, entry.hostId, entry.corePub)
            g.client.stop()
            g.client.start()
            onDone()
        }
    }

    val focus = LocalFocusManager.current
    fun collapseEntry() {
        focus.clearFocus()
        entryOpen = false
        note = null
        bad = false
    }
    BackHandler(enabled = !scanOpen && (own || (entryOpen && !checking))) {
        if (own) own = false else collapseEntry()
    }

    fun submit() {
        if (checking || text.isBlank()) return
        focus.clearFocus()
        val s = text.trim()
        when (pasteKind(s)) {
            // 算力链接：手机端不消费、不暂存（不弹确认框、不进已处理清单，免得这条链接在手机上被提前吃掉），给 D1 的双出口
            PasteKind.Compute -> {
                // 16 位裸本体在这里补上前缀：发给电脑的那段文字必须是电脑认得的完整算力链接
                val link = ShareCode.fromLink(s) ?: ShareCode.bare(s) ?: s
                AppLog.i("FirstOpen", "识别为算力口令，交给「发给电脑」卡（${link.length} 字符）")
                computeLink = link; note = null; bad = false
            }
            PasteKind.Join -> if (g.join(s)) { note = null; bad = false } else { note = tr(R.string.join_bad_link); bad = true }
            PasteKind.Entry -> {
                val e = parseEntryInput(s)!!
                if (dev.yoli.pam.net.AuthApi.isRelay(e.url)) { note = tr(R.string.fo_relay_join_need); bad = false } else useEntry(e)
            }
            // 形状像加入链接、但本版本不认：说清是「载荷坏了」还是「不是我们家的链接」（P2-7）
            PasteKind.JoinShaped -> { note = joinShapedNote(s); bad = true }
            PasteKind.Bad -> { note = tr(R.string.fo_entry_invalid); bad = true }
        }
    }

    /** 「粘贴加入链接」：先尝读剪贴板直接发起；剪贴板空 / 不是链接才展开轻输入框（不再平铺一个大输入框） */
    fun pasteOrExpand() {
        val clip = clipText()
        when (pasteKind(clip)) {
            PasteKind.Join, PasteKind.Entry, PasteKind.Compute -> { text = clip.orEmpty(); entryOpen = true; submit() }
            // 剪贴板里确实有「像加入链接」的东西，只是这一版不认：展开输入框让人自己看一眼，别只说「剪贴板里没有加入链接」
            PasteKind.JoinShaped -> { text = clip.orEmpty(); entryOpen = true; note = joinShapedNote(clip); bad = true }
            PasteKind.Bad -> { entryOpen = true; note = tr(R.string.join_clip_empty); bad = true }
        }
    }

    /** 首屏「再试一次」：这一次加入停在 wrong_core / *_too_old / device_removed 时不能只重放链接——
     *  要先按状态把连接循环从终态里叫醒（Removed 走 rejoin 登录、WrongCore 重新选绑定、Outdated 只认用户亲手点的重试，P1-4）。
     *  有链接（lastJoinLink）：重放同一条，g.join 自己会完成「按状态叫醒 + reconnectNow(user = true)」；
     *  没链接才单独叫醒。其余情况重放同一条链接，没有链接就展开输入框。 */
    fun retryJoinOrReconnect() {
        // joinErrorCode 是 String?：先按码集合过滤，避免对可空值直接 contains
        val stopCode = joinErrorCode?.takeIf { it in dev.yoli.pam.JOIN_STOP_CODES }
        if (stopCode != null) {
            // 先把这一次的失败状态清掉：卡片消失、连接遮罩回到「正在连接」，否则界面会停在红卡上不动
            g.joinError.value = null
            g.joinErrorCode.value = null
            g.joinProgress.value = dev.yoli.pam.net.JoinProgress.Connecting
            // P1：有链接就重放同一条（g.retryJoin → g.join 自己按状态叫醒 Removed / WrongCore，并 reconnectNow(user = true)）；
            // 没有链接（还没扫过、或链接没留下来）才按当前状态叫醒终态 + 让 Outdated 认这次用户动作。
            // 以前这里只 reconnectNow(user = true)：停在 WrongCore 的连接循环睡在 wrongCoreWake 上，这一下叫不醒，重试等于没点。
            if (!g.retryJoin()) g.wakeJoinStoppedAndReconnect()
        } else if (!g.retryJoin()) pasteOrExpand()
    }

    // 首屏在主框架之外：自己提供 LocalSnack（装服务器子页会读它），并给整屏让出状态栏 / 导航栏 / 键盘的位置
    ProvideSnack(Modifier.fillMaxSize().background(Muse.bg)) {
        Box(Modifier.fillMaxSize().statusBarsPadding().navigationBarsPadding().imePadding()) {
            if (own) {
                OwnMachinePage(onBack = { own = false }, onAdopted = onDone, onModelSetup = { onOpenTab(MODEL_SETUP_TAB) })
                return@Box
            }
            Column(
                Modifier.align(Alignment.TopCenter).widthIn(max = MuseType.CONTENT_MAX_DP.dp).fillMaxSize().padding(horizontal = 20.dp).verticalScroll(rememberScrollState()),
            ) {
                Spacer(Modifier.height(56.dp))
                Text(tr(R.string.fo_welcome_title), style = MuseType.pageTitle, modifier = Modifier.semantics { heading() })
                Spacer(Modifier.height(8.dp))
                Text(tr(R.string.fo_welcome_desc), style = MuseType.body.copy(color = Muse.textSecondary))
                Spacer(Modifier.height(28.dp))

                // L1 唯一的主动作：扫码（相机实时识别，扫到即加入；相册在这个扫码页里面）
                Pill(tr(R.string.fo_scan_btn), { scanOpen = true }, Modifier.fillMaxWidth(), kind = PillKind.Primary, enabled = !checking, large = true)
                Spacer(Modifier.height(4.dp))
                // 次级操作：一条轻量文字（不是第二个主按钮），点一下先读剪贴板
                Row(
                    Modifier.fillMaxWidth().heightIn(min = 48.dp).clickable(enabled = !checking, role = Role.Button, onClickLabel = tr(R.string.fo_paste_join)) { pasteOrExpand() },
                    horizontalArrangement = Arrangement.Center, verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(tr(R.string.fo_paste_join), style = MuseType.body.copy(color = Muse.textSecondary), modifier = Modifier.padding(vertical = 12.dp))
                }

                // 只有需要手贴时才展开的轻输入框（一个输入框 + 一个「连接」，没有三件套）
                if (entryOpen) {
                    OutlinedTextField(
                        value = text,
                        onValueChange = { text = it; bad = false; note = null },
                        modifier = Modifier.fillMaxWidth(),
                        label = { Text(tr(R.string.fo_entry_label)) },
                        placeholder = { Text(tr(R.string.fo_entry_placeholder)) },
                        singleLine = true,
                        enabled = !checking,
                        isError = bad,
                        keyboardOptions = KeyboardOptions(imeAction = ImeAction.Go),
                        keyboardActions = KeyboardActions(onGo = { submit() }),
                        colors = OutlinedTextFieldDefaults.colors(focusedBorderColor = Muse.accent, focusedLabelColor = Muse.accent, unfocusedBorderColor = Muse.divider),
                        shape = RoundedCornerShape(12.dp),
                    )
                    // D11 提示文案：整段就是 16 位算力口令时先说清它会被当成算力链接（手机不兑换，做成发给电脑的一段话）
                    if (ShareCode.bare(text) != null && ShareCode.find(text) == null) Text(
                        bilingual(
                            "认出来了：这是 16 位算力口令。点「连接」会把「下载页 + 算力链接」做成一段话，发给电脑用。",
                            "Got it: a 16-character compute code. Tap Connect and you get a copy-paste message for your computer.",
                        ),
                        style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.padding(top = 6.dp),
                    )
                    Spacer(Modifier.height(10.dp))
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                        Pill(tr(R.string.fo_entry_connect), { submit() }, Modifier.weight(1f), enabled = text.isNotBlank() && !checking)
                        Pill(tr(R.string.fo_entry_collapse), ::collapseEntry, Modifier.weight(1f), kind = PillKind.Ghost, enabled = !checking)
                    }
                }

                note?.let {
                    Text(it, style = MuseType.caption.copy(color = if (bad) Muse.destructive else Muse.textSecondary), modifier = Modifier.padding(top = 12.dp).semantics { liveRegion = LiveRegionMode.Polite })
                }
                // D1：算力链接的双出口（手机不兑换；发给电脑 / 部署云主机）
                computeLink?.let { link ->
                    ComputeHandoffCard(
                        onShare = {
                            val msg = ComputeHandoff.message(link, dev.yoli.pam.Endpoints.siteUrl("/download"))
                            (ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager)
                                .setPrimaryClip(android.content.ClipData.newPlainText(ComputeHandoff.subject(), msg))
                            note = tr(R.string.fo_compute_copied); bad = false
                            runCatching {
                                ctx.startActivity(
                                    android.content.Intent.createChooser(
                                        android.content.Intent(android.content.Intent.ACTION_SEND).setType("text/plain")
                                            .putExtra(android.content.Intent.EXTRA_TEXT, msg),
                                        tr(R.string.fo_compute_share_title),
                                    ).addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK),
                                )
                            }
                        },
                        onDeploy = { own = true },
                        onDismiss = { computeLink = null },
                    )
                }
                if (checking) ConnectingLine(tr(R.string.fo_entry_checking))
                // 加入链接：点「加入」后立刻显示「正在连接」，连不上才显示失败（不读连接循环里上一轮遗留的等待状态）
                if (joinError == null) when (joinProgress) {
                    dev.yoli.pam.net.JoinProgress.Connecting -> ConnectingLine(tr(R.string.join_connecting))
                    // 60 秒加入窗口内：把「正在试哪些线路、各自什么结果」也摊开，别让人干等一句「正在重试」
                    dev.yoli.pam.net.JoinProgress.Retrying -> Column {
                        ConnectingLine(tr(if (joinDiag.isEmpty() && joinSkipped.isNotEmpty()) R.string.fo_join_skipped_wait else R.string.join_retrying))
                        if (joinDiag.isNotEmpty()) {
                            Text(tr(R.string.fo_join_diag_title), style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.padding(top = 6.dp))
                            for (t in joinDiag) Text(routeLine(t), style = MuseType.caption.copy(color = Muse.textTertiary))
                        }
                        if (joinSkipped.isNotEmpty()) {
                            Text(tr(R.string.fo_join_skipped_title), style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.padding(top = 6.dp))
                            for (u in joinSkipped.map(dev.yoli.pam.net.AuthApi::normalize).distinct()) {
                                Text(skippedRouteLine(u), style = MuseType.caption.copy(color = Muse.textTertiary))
                            }
                        }
                    }
                    // 连不上：不只写一句「连不上」，把每条线路的原因摊开 + 给「再试一次」
                    dev.yoli.pam.net.JoinProgress.Unreachable -> JoinErrorCard(
                        message = tr(if (joinDiag.isEmpty() && joinSkipped.isNotEmpty()) R.string.fo_join_skipped_wait else R.string.join_unreachable), nodeTaken = false, diag = joinDiag, skipped = joinSkipped,
                        onNewNode = {}, onRetry = { retryJoinOrReconnect() },
                    )
                    dev.yoli.pam.net.JoinProgress.Idle -> {}
                }
                // 被 Core 明确拒了（node_taken / 链接失效 / 已用过）：红卡写明原因，按错误码给脱困按钮
                joinError?.let { err ->
                    val replace = g.lastJoinLink == null && joinProgress == dev.yoli.pam.net.JoinProgress.Idle
                    JoinErrorCard(
                        message = err, nodeTaken = joinErrorCode == dev.yoli.pam.JOIN_NODE_TAKEN, diag = joinDiag, skipped = joinSkipped,
                        onNewNode = { if (!g.retryJoinWithNewNode()) pasteOrExpand() },
                        replace = replace,
                        onRetry = {
                            if (replace) {
                                text = ""
                                note = null
                                bad = false
                                entryOpen = true
                                g.joinError.value = null
                                g.joinErrorCode.value = null
                            } else retryJoinOrReconnect()
                        },
                    )
                }
                Spacer(Modifier.height(24.dp))
                // 极低调的一条：想把这台电脑 / 云主机设成 Agent Computer 的人才需要（旧的「我有服务器」入口已删）
                Row(
                    Modifier.fillMaxWidth().heightIn(min = 48.dp).clickable(enabled = !checking, role = Role.Button, onClickLabel = tr(R.string.fo_deploy_remote)) { own = true }.padding(vertical = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(tr(R.string.fo_deploy_remote), style = MuseType.caption.copy(color = Muse.textTertiary), modifier = Modifier.weight(1f))
                    Text("›", style = MuseType.caption.copy(color = Muse.textTertiary))
                }
                Spacer(Modifier.height(32.dp))
            }
        }
    }
    // 扫码扫到算力口令：同样进上面那张「发给电脑」双出口卡（手机端不兑换、不暂存）
    if (scanOpen) JoinDialog(onCompute = { code ->
        AppLog.i("FirstOpen", "扫码得到算力口令，交给「发给电脑」卡")
        computeLink = code; note = null; bad = false; scanOpen = false
    }) { scanOpen = false }
}

/**
 * D1 的双出口卡：粘进来的是算力链接时出现在首屏上（手机端不兑换、不暂存，所以不弹「接受算力分享」确认框）。
 * ① 主按钮：一键把「下载页 + 算力链接」复制到剪贴板并拉系统分享，发给跑 Familiar 的那台 Agent Computer；
 * ② 次按钮：部署云主机（没有自己的电脑可装时，把这台云主机变成 `1`）——复用 OwnMachinePage，不新造页面。
 * 卡上写明「这台手机不兑换它」，避免用户以为粘贴没生效。
 */
@Composable
private fun ComputeHandoffCard(onShare: () -> Unit, onDeploy: () -> Unit, onDismiss: () -> Unit) {
    Column(
        Modifier.fillMaxWidth().padding(top = 12.dp).clip(RoundedCornerShape(16.dp))
            .background(Muse.accentSoft.copy(alpha = 0.55f)).padding(horizontal = 14.dp, vertical = 12.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text(tr(R.string.fo_compute_title), style = MuseType.cardTitle)
        Text(tr(R.string.fo_compute_body), style = MuseType.body.copy(color = Muse.textSecondary))
        Pill(tr(R.string.fo_compute_share), onShare, Modifier.fillMaxWidth(), kind = PillKind.Primary, large = true)
        Pill(tr(R.string.fo_deploy_remote), onDeploy, Modifier.fillMaxWidth(), kind = PillKind.Ghost, large = true)
        Text(
            tr(R.string.fo_compute_dismiss), style = MuseType.caption.copy(color = Muse.textTertiary),
            modifier = Modifier.heightIn(min = 44.dp).clickable(role = Role.Button, onClick = onDismiss).padding(vertical = 12.dp),
        )
    }
}

/**
 * 加入失败的红色错误卡（P0-3：不再静默吞错）。三件事说清楚：
 * 1) 原因（Core 给的文案，node_taken 与「链接已失效」是两句完全不同的话）；
 * 2) 逐条线路为什么没通（[diag] 来自 App.joinCredentials → AuthApi.probeReason，一行一条）；
 * 3) 能点的脱困按钮：node_taken → 「用新设备标识重试」（换 node_id 重放同一条链接），否则 → 「再试一次」。
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun JoinErrorCard(message: String, nodeTaken: Boolean, diag: List<RouteTry>, skipped: List<String> = emptyList(), onNewNode: () -> Unit, onRetry: () -> Unit, replace: Boolean = false) {
    Column(
        Modifier.fillMaxWidth().padding(top = 12.dp).clip(RoundedCornerShape(16.dp))
            .background(Muse.destructive.copy(alpha = 0.10f)).padding(horizontal = 14.dp, vertical = 12.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Text(message, style = MuseType.body.copy(color = Muse.destructive), modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
        if (diag.isNotEmpty()) {
            Text(tr(R.string.fo_join_diag_title), style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.padding(top = 2.dp))
            for (t in diag) Text(routeLine(t), style = MuseType.caption.copy(color = Muse.textTertiary))
        }
        if (skipped.isNotEmpty()) {
            Text(tr(R.string.fo_join_skipped_title), style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.padding(top = 2.dp))
            for (u in skipped.map(dev.yoli.pam.net.AuthApi::normalize).distinct()) {
                Text(skippedRouteLine(u), style = MuseType.caption.copy(color = Muse.textTertiary))
            }
        }
        FlowRow(Modifier.fillMaxWidth().padding(top = 4.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (nodeTaken) Pill(tr(R.string.fo_join_new_node), onNewNode, compact = true, kind = PillKind.Primary)
            Pill(tr(if (replace) R.string.join_replace_link else R.string.fo_join_retry), onRetry, compact = true, kind = if (nodeTaken) PillKind.Ghost else PillKind.Primary)
        }
    }
}

/** 「正在…」一行：小转圈 + 说明（连接 / 检查地址时用，让人知道在进行） */
@Composable
private fun ConnectingLine(text: String) {
    Row(Modifier.padding(top = 12.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        CircularProgressIndicator(Modifier.size(14.dp), strokeWidth = 1.5.dp, color = Muse.accent)
        Text(text, style = MuseType.caption, color = Muse.textSecondary)
    }
}
