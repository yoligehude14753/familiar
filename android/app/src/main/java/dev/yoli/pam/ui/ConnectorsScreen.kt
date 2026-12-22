// 设置 > 服务（specs/settings-connectors.md + D9 / D10 服务卡片市场）：列表页 ConnectorsScreen、详情页 ConnectorDetailScreen。
// 列表按 Core 给的 category 分成「联网搜索」「出行查价」「抓取与效率」三组卡片，每张卡一句话简介 + 认证方式（免 Key / OAuth / API Key）+ 状态点；
// 旧 Core 不给 category 就整列不分组，行为和以前一样。用户可见文案只说「服务」（旧叫法不出现，文件名 / 类名保留）。
// 免 Key 的（Fli、RouteAnyDay 这类机票 / 查价服务）Core 默认就开着，页面只负责开 / 关；OAuth 的沿用浏览器授权（McpOAuthLogin）；
// API Key 的（Tavily / Brave / Exa / SearXNG 等）在详情页按 Core 清单的 fields 出表单 → connectors.configure（Core 探活通过才写进 familiar.env），
// 「去哪拿 Key」给官方页面外链；Grok Search 被本机脚本（PAM_SEARCH_SCRIPT）接管时是只读态（managed_by），不给填 Key、不给断开。
// 列表与详情仍用 Core connectors.list / get(check) / connect / disconnect；远程 MCP 服务的浏览器授权在手机上做（McpOAuthLogin），结果交 connectors.login_save，退出走 logout。
// 凭据没填的（内置邮箱、日历）显示「未设置」。
// 列表末尾的「本机 › 设备通知」入口进 DeviceNotificationsScreen（设备通知是本机服务，不在 connectors.list 里）。
package dev.yoli.pam.ui

import dev.yoli.pam.L
import dev.yoli.pam.R
import dev.yoli.pam.tr
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.proto.bool
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.platform.LocalContext
import android.content.Context
import android.content.Intent
import android.net.Uri
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.put

/** D9 / D10 新增文案。本仓库的惯例是新增文案先写在代码里，strings.xml 的键与英文由 WP-7 统一落盘（见交接清单）。 */
private object SvcText {
    const val SEARCH = "联网搜索"
    const val TRAVEL = "出行查价"
    const val WORKSPACE = "抓取与效率"
    const val FREE = "免 Key"
    const val API_KEY = "API Key"
    const val GET_KEY = "去哪拿 Key"
    const val SAVE = "测试并保存"
    const val SAVING = "正在测试…"
    const val SAVED = "已保存，已连上"
    const val TEST_FAILED = "测试没通过，先没有保存"
    const val SAVE_FAILED = "没能保存，请检查后再试"
    const val FORM_HINT = "测通了才会保存到这台电脑上的 Familiar。"
    const val TAKEN_OVER = "这个服务已由这台电脑上的搜索脚本接管，Key 在这里不用填。"
    const val LINK_FAILED = "没能打开浏览器，请稍后再试"
}

/** Core 下发的服务（CONTRACT connectors.*）；status ∈ connected / disconnected / not_configured */
/** aliases 只给本地搜索匹配，不显示；caps 是能做什么（远程服务另给 login / logout）；loggedIn = 存着可用令牌 */
data class Connector(val id: String, val name: String, val summary: String, val icon: String, val status: String, val aliases: List<String> = emptyList(),
    val issues: List<ConnectorIssue> = emptyList(), val setup: String? = null,
    val caps: Map<String, Boolean> = emptyMap(), val auth: String = "", val loggedIn: Boolean = false,
    /** Core 说「连上了但只差一次登录」（connectors.list 的 needs_login）：页面据此把「连接」一步接着做完 */
    val needsLogin: Boolean = false,
    /** 远程 OAuth 服务的 MCP 地址：手机从它开始做授权发现（McpOAuthLogin） */
    val url: String = "",
    /** 卡片市场分组（connectors.list 的 category ∈ search / travel / workspace）；旧 Core 不给就不分组 */
    val category: String = "",
    /** API Key 表单（清单条目的 fields）：键名 + 按语言取好的标签；secret 的按密码样式输入 */
    val fields: List<ConnectorField> = emptyList(),
    /** 「去哪拿 Key」的一句话说明与官方页面（清单条目的 key_guide，Core 给 {zh, en, url}） */
    val keyGuide: String = "", val keyGuideUrl: String = "",
    /** 谁在管这个服务：local_script = 本机脚本接管（Grok Search 配了 PAM_SEARCH_SCRIPT），只读，页面不写不关 */
    val managedBy: String = "")

/** API Key 表单的一格：key 是提交给 connectors.configure 的 values 键名，标签由 Core 清单按语言给好 */
data class ConnectorField(val key: String, val label: String, val placeholder: String = "", val secret: Boolean = false)

/** 清单里的两段文案（{zh, en}）按本包语言取一段；Core 直接给一句话就原样用 */
private fun loc(v: JsonElement?): String {
    val o = v as? JsonObject ?: return (v as? JsonPrimitive)?.contentOrNull.orEmpty()
    val en = if (L.locale().language == "en") o.str("en") else null
    return en ?: o.str("zh") ?: ""
}

/** 清单条目的 fields → 表单：没有键名的条目跳过（Core 那边不给键名就不知道该写到哪） */
private fun fieldsOf(v: JsonElement?): List<ConnectorField> = (v as? JsonArray).orEmpty().mapNotNull { e ->
    val o = e as? JsonObject ?: return@mapNotNull null
    val k = o.str("key")?.takeIf { it.isNotBlank() } ?: return@mapNotNull null
    ConnectorField(k, loc(o["label"]).ifBlank { k }, loc(o["placeholder"]), o.bool("secret") == true)
}

private fun JsonObject.toConnector(): Connector {
    val caps = obj("capabilities")?.let { c -> c.keys.associateWith { k -> c.bool(k) == true } } ?: emptyMap()
    val guide = obj("key_guide")
    return Connector(str("id") ?: "", str("name")?.takeIf { it.isNotBlank() } ?: tr(R.string.sr_untitled), str("summary") ?: "", str("icon") ?: "connector", str("status") ?: "not_configured",
        (this["aliases"] as? kotlinx.serialization.json.JsonArray)?.mapNotNull { (it as? JsonPrimitive)?.contentOrNull } ?: emptyList(),
        ConnectorIssues.parse(this["issues"] as? kotlinx.serialization.json.JsonArray), str("setup"),
        caps, str("auth") ?: "", bool("logged_in") == true, bool("needs_login") == true, str("url") ?: "",
        str("category") ?: "", fieldsOf(this["fields"]), loc(guide), guide?.str("url") ?: "", str("managed_by") ?: "")
}

/** 卡片市场的三组：Core 的 category → 组标题；认不出 / 旧 Core 没有 → 不分组 */
private val CATEGORIES = listOf("search", "travel", "workspace")
private fun categoryTitle(cat: String): String? = when (cat) {
    "search" -> SvcText.SEARCH
    "travel" -> SvcText.TRAVEL
    "workspace" -> SvcText.WORKSPACE
    else -> null
}

/** 认证方式标签：免 Key / OAuth / API Key；旧 Core 只给 oauth 或空，空的就不显示 */
private fun authTag(c: Connector): String? = when (c.auth) {
    "none" -> SvcText.FREE
    "oauth" -> "OAuth"
    "api_key" -> SvcText.API_KEY
    else -> null
}

/** 本机脚本接管的服务（managed_by 非空）：页面只读，不填 Key、不断开 */
private fun takenOver(c: Connector): Boolean = c.managedBy.isNotEmpty()

/** 能不能做某件事：Core 给了就按它，没给（旧 Core）按老规矩——MCP 服务不给手动开关，其余都给 */
private fun cap(c: Connector, action: String): Boolean = c.caps[action] ?: (action != "login" && action != "logout" && !c.id.startsWith("mcp:"))

/** MCP 服务的问题合成的一句话，没有问题为 null */
private fun issueText(c: Connector): String? = ConnectorIssues.line(c.issues)?.let { tr(it.res, *it.args.toTypedArray()) }

/** Core 给的 icon 是图标集里的概念名（清单条目自带）：认识的就这么用；不认识、或老 Core 只给 connector，都退回插头。
 *  不用品牌 logo（这些服务背后是哪家我们不完全掌握，也不用第三方素材）；概念名取自 design/icons/manifest.tsv。与 web 的 ICONS 一一对应。 */
private fun iconOf(c: Connector): ImageVector = when (c.icon) {
    "mail" -> FamiliarIcons.letter
    "calendar" -> FamiliarIcons.calendar
    "discuss" -> FamiliarIcons.discuss
    "file" -> FamiliarIcons.file
    "list" -> FamiliarIcons.list
    "table" -> FamiliarIcons.table
    "warn" -> FamiliarIcons.warn
    "wallet" -> FamiliarIcons.wallet
    "palette" -> FamiliarIcons.palette
    "code" -> FamiliarIcons.code
    "globe" -> FamiliarIcons.globe
    "clock" -> FamiliarIcons.clock
    "sparkle" -> FamiliarIcons.sparkle
    "search" -> FamiliarIcons.search
    else -> FamiliarIcons.plug
}

private fun statusLabel(s: String) = when (s) { "connected" -> tr(R.string.cn_connected); "disconnected" -> tr(R.string.cn_not_connected); else -> tr(R.string.cn_not_set_up) }

@Composable
private fun Tile(c: Connector, big: Boolean = false) {
    val s = if (big) 40.dp else 32.dp
    val shape = RoundedCornerShape(if (big) 10.dp else 8.dp)
    // 白底 + 浅边方块（ios-04 多色 logo 的底）；线性图标，不用品牌 logo（规格 §5.6）
    Box(Modifier.size(s).clip(shape).background(Muse.surface).border(1.dp, Muse.divider, shape), contentAlignment = Alignment.Center) {
        Icon(iconOf(c), null, Modifier.size(if (big) 22.dp else 18.dp), tint = Muse.textSecondary)
    }
}

/** 连接 / 断开：成功返回新状态，失败轻提示（不显示原始错误） */
private suspend fun toggle(g: dev.yoli.pam.Graph, snack: Snack, c: Connector, on: Boolean): Connector? = try {
    g.client.request(if (on) "connectors.connect" else "connectors.disconnect", buildJsonObject { put("id", c.id) }).obj("connector")?.toConnector()
} catch (e: CancellationException) {
    throw e
} catch (e: Exception) {
    snack.show(tr(if (on) R.string.cn_connect_failed else R.string.cn_disconnect_failed)); null
}

/** 连接之后是不是只差一次登录：Core 起服务回 401 时把原因放在 needs_login（旧 Core 靠 issues 里的 reason）。 */
private fun needsLogin(c: Connector): Boolean =
    cap(c, "login") && (c.needsLogin || c.issues.any { it.code == "start_failed" && it.reason == "needs_login" })

/** 一次浏览器登录（列表页「连接」与详情页共用，同 web 的 runLoginFlow）：手机本机 127.0.0.1 临时监听 /callback、拉起系统浏览器、
 *  换到令牌（McpOAuthLogin），再把结果交 Core 保管（connectors.login_save），之后的续期由 Core 做。
 *  成功回 null；失败回原因（McpOAuthLogin 的 reason，交 Core 失败为 "save"）。 */
private suspend fun runLogin(g: dev.yoli.pam.Graph, ctx: android.content.Context, c: Connector): String? {
    if (c.url.isEmpty()) return "other"
    val login = when (val outcome = McpOAuthLogin.run(ctx, g.http, c.url)) {
        is McpOAuthLogin.Outcome.Failed -> return outcome.reason
        is McpOAuthLogin.Outcome.Success -> outcome.login
    }
    return try {
        g.client.request("connectors.login_save", buildJsonObject { put("id", c.id); put("login", login) }, timeoutMs = 70_000)
        null
    } catch (e: CancellationException) {
        throw e
    } catch (e: Exception) {
        "save"
    }
}

/** 登录失败的原因换成一句人话 */
private fun loginFailureText(reason: String): String = tr(when (reason) {
    "registration" -> R.string.cn_login_needs_app
    "unsupported" -> R.string.cn_login_unsupported
    "unreachable" -> R.string.cn_login_unreachable
    "timeout" -> R.string.cn_login_expired
    else -> R.string.cn_login_failed
})

@Composable
fun ConnectorsScreen(onBack: () -> Unit, onOpen: (String) -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val l = rememberLoader { g.client.request("connectors.list").objs("connectors").map { it.toConnector() } }
    var q by rememberSaveable { mutableStateOf("") }
    var busy by remember { mutableStateOf(emptySet<String>()) }
    val all = l.data ?: emptyList()
    val key = q.trim().lowercase()
    val shown = if (key.isEmpty()) all else all.filter { (listOf(it.name, it.summary) + it.aliases).joinToString("\n").lowercase().contains(key) }
    // 点「连接」（卡片右侧那个）：用回写那一刻的列表，别用点击时的旧快照（并发开关会互相覆盖）；
    // 连上只是缺登录就直接把人送去浏览器授权（同 web），其他失败不动——卡上的说明本来就写着原因。
    val connect: (Connector) -> Unit = { c ->
        busy += c.id
        scope.launch {
            val r = toggle(g, snack, c, true)
            if (r != null) {
                l.data = l.data?.withConnector(r)
                if (needsLogin(r)) {
                    val failure = runLogin(g, ctx, r)
                    if (failure == null) l.reload() else snack.show(loginFailureText(failure))
                }
            }
            busy -= c.id
        }
    }
    Column(Modifier.fillMaxSize().background(Muse.bg)) {
        SubHead(tr(R.string.cn_title), onBack)
        Box(Modifier.fillMaxWidth().navigationBarsPadding().imePadding().padding(horizontal = 20.dp), contentAlignment = Alignment.TopCenter) {
            LazyColumn(Modifier.widthIn(max = MuseType.CONTENT_MAX_DP.dp).fillMaxSize(), contentPadding = PaddingValues(top = 8.dp, bottom = 80.dp)) {
                item {
                    FamiliarSearchField(q, { q = it }, tr(R.string.cn_search_hint),
                        modifier = Modifier.padding(bottom = 16.dp), clearLabel = tr(R.string.clear_search))
                }
                val d = l.data
                when {
                    d == null && l.error != null -> item { Box(Modifier.fillParentMaxSize()) { PageState(PageKind.LoadFailed, onAction = l::reload) } } // 剩余高度里居中
                    d == null -> item { MuseCard(padding = PaddingValues(0.dp)) { repeat(2) { SkelRow() } } }
                    all.isEmpty() -> item { Text(tr(R.string.cn_empty), style = MuseType.caption, modifier = Modifier.padding(vertical = 8.dp)) }
                    shown.isEmpty() -> item { StateBlock(tr(R.string.cn_no_results), tr(R.string.cn_clear_search)) { q = "" } }
                    // 卡片市场（D9）：Core 给了 category 就按「联网搜索 / 出行查价 / 抓取与效率」摊开，旧 Core 没有就整列不分组
                    else -> {
                        val groups = CATEGORIES.map { cat -> cat to shown.filter { it.category == cat } }.filter { it.second.isNotEmpty() }
                        for ((cat, items) in groups) {
                            categoryTitle(cat)?.let { title -> item(key = "cat:$cat") { GroupTitle(title) } }
                            serviceCards(items, busy, onOpen, connect)
                        }
                        // 认不出分类的服务（用户自己写的 MCP、内置飞书等）接在三组后面，不再另起标题
                        serviceCards(shown.filter { it.category !in CATEGORIES }, busy, onOpen, connect)
                    }
                }
                // 本机 › 设备通知（本机服务，不在 connectors.list 里）
                item(key = "device_notifications") { DeviceNotificationsRows(key, onOpen) }
                // browser-ui BU-20：浏览器列表页的常驻入口（Muse 在「设置 > 服务」里有 Browser 一项）；搜索时不显示；
                // 只在列表加载成功且不为空时出现，不和「还没有服务」同屏（同 web）
                if (key.isEmpty() && all.isNotEmpty() && ModuleStore.state.value.isOn("browser")) item(key = "builtin") { // 云电脑浏览器模块关着：不显示
                    val openBrowser = LocalOpenBrowser.current
                    Text(tr(R.string.br_builtin), style = MuseType.section, modifier = Modifier.padding(start = 16.dp, end = 16.dp, top = 12.dp, bottom = 8.dp))
                    MuseCard(padding = PaddingValues(0.dp)) {
                        Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).clickable { openBrowser(null, false) }.padding(horizontal = 16.dp),
                            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                            Box(Modifier.size(32.dp).clip(RoundedCornerShape(8.dp)).background(Muse.surface).border(1.dp, Muse.divider, RoundedCornerShape(8.dp)), contentAlignment = Alignment.Center) {
                                Icon(FamiliarIcons.globe, null, Modifier.size(18.dp), tint = Muse.textSecondary)
                            }
                            Text(tr(R.string.br_kind), style = MuseType.body, modifier = Modifier.weight(1f))
                            Icon(FamiliarIcons.chev, null, tint = Muse.textTertiary, modifier = Modifier.size(16.dp))
                        }
                    }
                }
            }
        }
    }
}

/** 一组服务的标题（联网搜索 / 出行查价 / 抓取与效率）：和卡片左缘对齐，卡片之间留 8dp */
@Composable
private fun GroupTitle(text: String) {
    Text(text, style = MuseType.section, modifier = Modifier.padding(start = 4.dp, top = 16.dp, bottom = 8.dp))
}

/** 一列服务卡（卡片市场的一格一个服务）：每张卡自己带简介、认证方式与状态，点开进详情页配置 */
private fun LazyListScope.serviceCards(cs: List<Connector>, busy: Set<String>, onOpen: (String) -> Unit, onConnect: (Connector) -> Unit) {
    cs.forEach { c ->
        item(key = "svc:${c.id}") {
            ServiceCard(c, c.id in busy, onOpen = { onOpen(c.id) }, onConnect = { onConnect(c) })
            Spacer(Modifier.size(8.dp))
        }
    }
}

@Composable
private fun ServiceCard(c: Connector, busy: Boolean, onOpen: () -> Unit, onConnect: () -> Unit) {
    // 还没连上的整张卡压暗（名字、图标），「连接」仍用 accent 保持可点——和 web 的 .cn-row.cn-idle 一致
    val idle = c.status != "connected"
    val nameColor = if (idle) Muse.textSecondary else Muse.text
    MuseCard(padding = PaddingValues(0.dp)) {
        Row(Modifier.fillMaxWidth().heightIn(min = 64.dp), verticalAlignment = Alignment.CenterVertically) {
            Row(
                Modifier.weight(1f).heightIn(min = 64.dp).clickable(enabled = !busy, role = Role.Button, onClick = onOpen)
                    .semantics { contentDescription = tr(R.string.cn_row_desc, c.name, issueText(c) ?: statusLabel(c.status)) }
                    .padding(horizontal = 16.dp, vertical = 12.dp),
                verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Tile(c)
                Column(Modifier.weight(1f)) {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(c.name, style = MuseType.list, color = nameColor, maxLines = 1, overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.weight(1f, fill = false))
                        authTag(c)?.let { Chip(it) }
                    }
                    // 第二行：出问题时先说出问题（比简介更要紧），没出问题就是一句简介；都没有就说状态
                    Text(issueText(c) ?: c.summary.ifBlank { c.setup ?: statusLabel(c.status) }, style = MuseType.caption,
                        color = Muse.textSecondary, maxLines = 2, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(top = 2.dp))
                }
            }
            when {
                // 已连接：一个绿点，不再抢注意力（状态在这里只是个点，明细在详情页）
                c.status == "connected" -> Box(Modifier.padding(horizontal = 16.dp)) {
                    Box(Modifier.size(8.dp).clip(CircleShape).background(Muse.success))
                }
                // 未连接（清单里还没配的都在这一档）：右边给「连接」，点了才写配置、起服务。
                // 要 API Key 的卡没有这一步——Key 得在详情页里填，这里只给箭头把人送进去
                c.status == "disconnected" && c.auth != "api_key" -> Box(Modifier.heightIn(min = 64.dp).clickable(enabled = !busy, role = Role.Button,
                    onClickLabel = tr(R.string.cn_connect_fmt, c.name), onClick = onConnect)
                    .semantics { contentDescription = tr(R.string.cn_connect_fmt, c.name) }
                    .padding(horizontal = 16.dp), contentAlignment = Alignment.Center) {
                    Box(contentAlignment = Alignment.Center) {
                        Text(tr(R.string.cn_connect), style = MuseType.list, color = if (busy) androidx.compose.ui.graphics.Color.Transparent else Muse.accent)
                        if (busy) PulseDots()
                    }
                }
                else -> Icon(FamiliarIcons.chev, null, Modifier.size(20.dp), tint = Muse.textTertiary)
            }
        }
    }
}


@Composable
private fun SkelRow() {
    Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).padding(horizontal = 16.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
        Box(Modifier.size(32.dp).clip(RoundedCornerShape(8.dp)).background(Muse.skeleton))
        Box(Modifier.size(width = 120.dp, height = 12.dp).clip(RoundedCornerShape(6.dp)).background(Muse.skeleton))
    }
}

@Composable
private fun StateBlock(text: String, action: String, onAction: () -> Unit) {
    Column(Modifier.fillMaxWidth().padding(vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(text, style = MuseType.body)
        Pill(action, onAction, compact = true)
    }
}

@Composable
fun ConnectorDetailScreen(id: String, onBack: () -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var x by remember { mutableStateOf<Connector?>(null) }
    var failed by remember { mutableStateOf<String?>(null) }  // "gone"：connectors.get 回 not_found；"error"：其他失败
    var check by remember { mutableStateOf<JsonObject?>(null) }
    var checking by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var tick by remember { mutableIntStateOf(0) }
    var pin by remember { mutableStateOf(false) }  // 用户点「检查连接」：这次检查按现在的程序记哈希
    LaunchedEffect(id, tick) {
        failed = null
        var err = "error"
        val c = try { g.client.request("connectors.get", buildJsonObject { put("id", id) }).obj("connector")?.toConnector() } catch (e: CancellationException) { throw e } catch (e: Exception) {
            if ((e as? dev.yoli.pam.net.RpcException)?.code == "not_found") err = "gone"; null
        }
        if (c == null) { if (x == null) failed = err; return@LaunchedEffect }
        x = c; check = null
        if (c.status != "connected") return@LaunchedEffect
        checking = true
        check = try {
            g.client.request("connectors.get", buildJsonObject { put("id", id); put("check", JsonPrimitive(true)); if (pin) put("pin", JsonPrimitive(true)) }, timeoutMs = 30_000).obj("connector")?.obj("check")
        } catch (e: CancellationException) { throw e } catch (e: Exception) { null }
        checking = false; pin = false
    }
    val c = x
    // 连接 / 断开（详情页两处入口共用）：成功后把新状态换进页面并重查；
    // 连上后只是缺登录就直接发起浏览器授权，省掉中间那次「登录」点击（同 web）
    fun flip(s: Connector, on: Boolean) {
        busy = true
        scope.launch {
            val r = toggle(g, snack, s, on)
            if (r != null) {
                x = r
                check = null
                if (on) {
                    checking = r.status == "connected"
                    tick++
                    if (needsLogin(r)) {
                        val failure = runLogin(g, ctx, r)
                        if (failure == null) tick++ else snack.show(loginFailureText(failure))
                    }
                }
            }
            busy = false
        }
    }
    Column(Modifier.fillMaxSize().background(Muse.bg)) {
        SubHead(c?.name ?: "", onBack)
        // 整页失败 / 已删除：居中 PageState，不进内容列
        if (c == null && failed != null) {
            Box(Modifier.weight(1f).fillMaxWidth()) {
                if (failed == "gone") PageState(PageKind.Info, tr(R.string.cn_gone), action = tr(R.string.cn_back_to_list), onAction = onBack)
                else PageState(PageKind.LoadFailed, onAction = { tick++ })
            }
            return@Column
        }
        Box(Modifier.fillMaxWidth().navigationBarsPadding().imePadding().padding(horizontal = 20.dp), contentAlignment = Alignment.TopCenter) {
            Column(Modifier.widthIn(max = MuseType.CONTENT_MAX_DP.dp).fillMaxWidth().verticalScroll(rememberScrollState()).padding(top = 8.dp, bottom = 80.dp), verticalArrangement = Arrangement.spacedBy(16.dp)) {
                if (c == null) {
                    MuseCard(padding = PaddingValues(0.dp)) { SkelRow() }
                    return@Column
                }
                val cs = check?.str("status")
                // 实时检查说没配好（比如密码文件空了）：按「未设置」处理，不再出「断开连接」
                val status = if (c.status == "connected" && !checking && cs == "not_configured") "not_configured" else c.status
                val (dot, text) = when {
                    checking -> Muse.textTertiary to tr(R.string.cn_checking)
                    cs == "connected" -> Muse.success to tr(R.string.cn_connected)
                    cs == "reauth_required" -> Muse.warn to tr(R.string.cn_reauth)
                    cs == "unreachable" -> Muse.warn to tr(R.string.cn_unreachable)
                    cs == "unconfirmed" -> Muse.warn to tr(R.string.cn_unconfirmed)
                    cs == "not_configured" -> Muse.textTertiary to statusLabel(status)
                    // 刚填完 Key 但没通过的那种（connectors.configure 回的 check）：探活说了什么就照说，不笼统说「未设置」
                    cs != null -> Muse.warn to tr(R.string.cn_check_failed)
                    status != "connected" -> Muse.textTertiary to statusLabel(status)
                    else -> Muse.warn to tr(R.string.cn_check_failed)
                }
                val account = if (c.status == "connected" && cs == "connected") check?.str("account") else null
                MuseCard {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                        Tile(c, big = true)
                        Column(Modifier.weight(1f)) {
                            Text(c.name, style = MuseType.cardTitle, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            Row(Modifier.padding(top = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                                Box(Modifier.size(8.dp).clip(CircleShape).background(dot))
                                Spacer(Modifier.size(6.dp))
                                Text(text + (account?.let { " · $it" } ?: ""), style = MuseType.caption)
                            }
                        }
                    }
                }
                // 分类与认证方式（D9）：让用户一眼知道这张卡要不要先去拿 Key
                val chips = listOfNotNull(categoryTitle(c.category), authTag(c))
                if (chips.isNotEmpty()) Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) { chips.forEach { Chip(it) } }
                if (c.summary.isNotEmpty()) Text(c.summary, style = MuseType.body, color = Muse.textSecondary)
                issueText(c)?.let { Text(it, style = MuseType.caption, color = Muse.textSecondary) }
                if (c.status == "connected" && !checking && cs == "unconfirmed") MuseCard(padding = PaddingValues(0.dp)) {
                    Box(Modifier.fillMaxWidth().heightIn(min = 52.dp).clickable { pin = true; tick++ }.padding(horizontal = 16.dp), contentAlignment = Alignment.CenterStart) {
                        Text(tr(R.string.cn_check_now), style = MuseType.body, color = Muse.accent)
                    }
                }
                when {
                    // 本机脚本接管（Grok Search 配了 PAM_SEARCH_SCRIPT）：Core 那边已经接好，这里只读，不给填 Key、不给关
                    takenOver(c) -> Text(SvcText.TAKEN_OVER, style = MuseType.caption, color = Muse.textSecondary)
                    // 要 API Key 的搜索卡（D9）：页内填表 → connectors.configure，探活过了才落盘，结果回显在上面那条状态里
                    c.auth == "api_key" -> KeyBlock(c) { nc, chk -> x = nc; check = chk; pin = false }
                    status == "not_configured" -> Text(c.setup ?: tr(R.string.cn_not_set_up_note), style = MuseType.caption) // setup：Core 给的「在哪配置」
                    else -> MuseCard(padding = PaddingValues(0.dp)) {
                        val on = c.status != "connected"
                        Box(Modifier.fillMaxWidth().heightIn(min = 52.dp).clickable(enabled = !busy) { flip(c, on) }.padding(horizontal = 16.dp), contentAlignment = Alignment.CenterStart) {
                            Text(tr(if (on) R.string.cn_connect else R.string.cn_disconnect), style = MuseType.body,
                                color = if (busy) Muse.textTertiary else if (on) Muse.accent else Muse.destructive)
                        }
                    }
                }
                // API Key 卡保存过之后还能收回（清掉 key）：和其它服务共用 connectors.disconnect
                if (c.auth == "api_key" && !takenOver(c) && status == "connected") MuseCard(padding = PaddingValues(0.dp)) {
                    Box(Modifier.fillMaxWidth().heightIn(min = 52.dp).clickable(enabled = !busy) { flip(c, false) }.padding(horizontal = 16.dp), contentAlignment = Alignment.CenterStart) {
                        Text(tr(R.string.cn_disconnect), style = MuseType.body, color = if (busy) Muse.textTertiary else Muse.destructive)
                    }
                }
                // 远程 MCP 服务：浏览器里授权一次就够，回来这里自动重连（Core 存令牌、起服务都自己做）
                // 只给 OAuth 的卡出这一块：免 Key / API Key 的搜索卡没有「登录」这回事
                if (cap(c, "login") && c.auth == "oauth") LoginBlock(c) { tick++ }
                if (cap(c, "logout") && c.auth == "oauth" && status == "connected") MuseCard(padding = PaddingValues(0.dp)) {
                    Box(Modifier.fillMaxWidth().heightIn(min = 52.dp).clickable(enabled = !busy) {
                        busy = true
                        scope.launch {
                            try { g.client.request("connectors.logout", buildJsonObject { put("id", c.id) }, timeoutMs = 30_000) } catch (e: CancellationException) {
                                throw e
                            } catch (e: Exception) {
                                snack.show(tr(R.string.cn_logout_failed))
                            }
                            busy = false; tick++
                        }
                    }.padding(horizontal = 16.dp), contentAlignment = Alignment.CenterStart) {
                        Text(tr(R.string.cn_logout), style = MuseType.body, color = if (busy) Muse.textTertiary else Muse.destructive)
                    }
                }
            }
        }
    }
}

/** 登录进度：pending 时只显示一行说明；失败按 Core 给的 reason 说一句人话（英文原文不上界面）。 */
private enum class LoginPhase { idle, working, done, failed }

@Composable
private fun LoginBlock(c: Connector, onDone: () -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var phase by remember { mutableStateOf(LoginPhase.idle) }
    var note by remember { mutableStateOf<String?>(null) }
    val start = {
        phase = LoginPhase.working; note = null
        scope.launch {
            val failure = runLogin(g, ctx, c)
            if (failure == null) {
                phase = LoginPhase.done
                onDone()
            } else {
                phase = LoginPhase.failed
                note = loginFailureText(failure)
            }
        }
    }
    when (phase) {
        LoginPhase.working -> Text(tr(R.string.cn_login_waiting), style = MuseType.caption)
        LoginPhase.done -> Text(tr(R.string.cn_login_done), style = MuseType.caption)
        else -> {
            note?.let { Text(it, style = MuseType.caption) }
            if (!c.loggedIn) Text(tr(R.string.cn_login_hint), style = MuseType.caption)
            MuseCard(padding = PaddingValues(0.dp)) {
                Box(Modifier.fillMaxWidth().heightIn(min = 52.dp).clickable { start() }.padding(horizontal = 16.dp), contentAlignment = Alignment.CenterStart) {
                    Text(tr(if (c.loggedIn) R.string.cn_relogin else R.string.cn_login), style = MuseType.body, color = Muse.accent)
                }
            }
        }
    }
}

/** 把 [r] 换进列表里同 id 那项；列表是回写时现读的，不是点击时的快照 */
internal fun List<Connector>.withConnector(r: Connector): List<Connector> = map { if (it.id == r.id) r else it }

/** 搜索卡的 API Key 配置（D9）：按 Core 清单给的 fields 出输入框，点「测试并保存」走 connectors.configure——
 *  Core 先探活，通了才写进这台电脑的 familiar.env（一次填卡喂饱聊天搜索、动态、配图、Research、Goals）；
 *  探活结论回显在页面顶部那条状态里（同一个 check），失败时表单内容留着，改完再点一次。 */
@Composable
private fun KeyBlock(c: Connector, onSaved: (Connector, JsonObject?) -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    // 清单条目没给 fields 时按一格「API Key」处理（Core 那边按 id 自己映射到 PAM_*_API_KEY）
    val fields = c.fields.ifEmpty { listOf(ConnectorField("key", SvcText.API_KEY, secret = true)) }
    var values by remember(c.id) { mutableStateOf(fields.associate { it.key to "" }) }
    var busy by remember { mutableStateOf(false) }
    val ready = !busy && fields.all { !values[it.key].isNullOrBlank() }
    val save: () -> Unit = {
        busy = true
        scope.launch {
            val body = buildJsonObject {
                put("id", c.id)
                put("values", buildJsonObject { values.forEach { (k, v) -> put(k, v.trim()) } })
                put("test", true)
            }
            runCatching { g.client.request("connectors.configure", body, timeoutMs = 30_000) }
                .onSuccess { r ->
                    val nc = r.obj("connector")?.toConnector()
                    onSaved(nc ?: c, r.obj("check"))
                    snack.show(if (nc?.status == "connected") SvcText.SAVED else SvcText.TEST_FAILED)
                }
                .onFailure { snack.show(SvcText.SAVE_FAILED) }
            busy = false
        }
    }
    MuseCard {
        if (c.keyGuide.isNotBlank()) Text(c.keyGuide, style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(bottom = 10.dp))
        fields.forEach { f ->
            OutlinedTextField(values[f.key].orEmpty(), { v -> values = values + (f.key to v) }, enabled = !busy, singleLine = true, textStyle = MuseType.body,
                label = { Text(f.label) },
                placeholder = if (f.placeholder.isNotBlank()) { { Text(f.placeholder, style = MuseType.body, color = Muse.textTertiary) } } else null,
                visualTransformation = if (f.secret) PasswordVisualTransformation() else VisualTransformation.None,
                keyboardOptions = KeyboardOptions(keyboardType = if (f.secret) KeyboardType.Password else KeyboardType.Text, autoCorrectEnabled = false),
                modifier = Modifier.fillMaxWidth().padding(bottom = 10.dp).semantics { contentDescription = f.label })
        }
        if (c.keyGuideUrl.isNotBlank()) LinkRow(SvcText.GET_KEY, c.keyGuideUrl)
        Text(SvcText.FORM_HINT, style = MuseType.caption, color = Muse.textTertiary, modifier = Modifier.padding(top = 4.dp, bottom = 8.dp))
        Pill(if (busy) SvcText.SAVING else SvcText.SAVE, save, kind = PillKind.Primary, enabled = ready)
    }
}

/** 「去哪拿 Key」：系统浏览器打开官方页面（只放行 http / https，打不开就明说，不静默失败） */
@Composable
private fun LinkRow(label: String, url: String) {
    val ctx = LocalContext.current
    val snack = LocalSnack.current
    Row(Modifier.fillMaxWidth().heightIn(min = 44.dp).clickable(role = Role.Button) {
        if (!openUrl(ctx, url)) snack.show(SvcText.LINK_FAILED)
    }, verticalAlignment = Alignment.CenterVertically) {
        Text(label, style = MuseType.body, color = Muse.accent)
        Spacer(Modifier.size(2.dp))
        Icon(FamiliarIcons.chev, null, Modifier.size(14.dp), tint = Muse.accent)
    }
}

private fun openUrl(ctx: Context, url: String): Boolean {
    val u = runCatching { Uri.parse(url) }.getOrNull() ?: return false
    if (u.scheme != "http" && u.scheme != "https") return false
    return runCatching { ctx.startActivity(Intent(Intent.ACTION_VIEW, u).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }.isSuccess
}
