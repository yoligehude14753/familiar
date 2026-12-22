// 应用内搜索页（A1:app-search，规格 pam-muse-ref/specs/app-search.md S03–S15）：抽屉“搜索”胶囊进来，Overlay.Search(initial)。
// 调 Core `search`（proto/CONTRACT.md）：7 组固定顺序、关键词高亮、点结果跳原位置；最近搜索存本机 SharedPreferences("search") 键 recent。
// 常量写在头部：停顿、条数、长度。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import android.content.Context
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonPrimitive
import java.text.Normalizer

private const val RECENT_MAX = 10
private const val DEBOUNCE_MS = 250L
private const val MAX_LEN = 100
private const val FIRST_DEFAULT = 3
private val FIRST = mapOf("chat" to 5, "side" to 5)
private const val MORE_PAGE = 20
private const val MAX_PAGE = 50 // Core search limit 上限
private const val COMPOSE_DEBOUNCE_MS = 700L // 输入法组字区还在（拼音或英文联想都会有）：多等一会儿再查，不一直不查

/** 点结果前记下查询、滚动位置、展开过的组及条数；从点子/产物返回时恢复（S03，同 web sessionStorage pam.search_back） */
private object SearchBack {
    data class Snap(val q: String, val index: Int, val offset: Int, val more: Map<String, Int>)
    var snap: Snap? = null
}

/** 一条结果（字段同 CONTRACT `search` Item） */
data class SearchHit(val o: JsonObject) {
    val type get() = o.str("type") ?: ""
    val id get() = o.str("id") ?: ""
    val sessionId get() = o.str("session_id")
    val isTitle get() = o.str("match") == "title"
}

private class Group(val type: String, val total: Int, val items: List<SearchHit>)

/** 最近搜索：本机，不上传（S05） */
object SearchRecent {
    private fun prefs(c: Context) = c.getSharedPreferences("search", Context.MODE_PRIVATE)
    fun load(c: Context): List<String> = runCatching {
        Json.parseToJsonElement(prefs(c).getString("recent", "[]") ?: "[]").jsonArray.map { it.jsonPrimitive.content }
    }.getOrDefault(emptyList()).take(RECENT_MAX)
    fun save(c: Context, a: List<String>) = prefs(c).edit().putString("recent", JsonArray(a.take(RECENT_MAX).map { JsonPrimitive(it) }).toString()).apply()
    fun add(c: Context, q: String): List<String> {
        val s = Normalizer.normalize(q, Normalizer.Form.NFKC).trim()
        if (s.isEmpty()) return load(c)
        return (listOf(s) + load(c).filter { it != s }).take(RECENT_MAX).also { save(c, it) }
    }
}

/** 客户端高亮：NFKC + 忽略大小写找所有出现，重叠/相邻合并（S09） */
fun highlight(text: String, terms: List<String>, style: SpanStyle): AnnotatedString {
    if (text.isEmpty() || terms.isEmpty()) return AnnotatedString(text)
    val n = Normalizer.normalize(text, Normalizer.Form.NFKC).lowercase()
    // 长度对不上时逐字符小写（长度不变）：text.lowercase() 会把「İ」变成两个字符，下标越过原文长度，addStyle 抛异常、搜索页崩
    val src = if (n.length == text.length) n else String(CharArray(text.length) { Character.toLowerCase(text[it]) })
    val spans = mutableListOf<IntRange>()
    for (w in terms) {
        if (w.isEmpty()) continue
        var i = src.indexOf(w)
        while (i >= 0) { spans += i until i + w.length; i = src.indexOf(w, i + w.length) }
    }
    if (spans.isEmpty()) return AnnotatedString(text)
    spans.sortBy { it.first }
    val merged = mutableListOf<IntRange>()
    for (s in spans) {
        val l = merged.lastOrNull()
        if (l != null && s.first <= l.last + 1) merged[merged.size - 1] = l.first..maxOf(l.last, s.last) else merged += s
    }
    return buildAnnotatedString {
        append(text)
        merged.filter { it.first < text.length }.forEach { r -> addStyle(style, r.first, minOf(r.last + 1, text.length)) }
    }
}

private fun groupLabel(t: String) = tr(when (t) {
    "chat" -> R.string.search_g_chat; "side" -> R.string.search_g_side; "feed" -> R.string.search_g_feed; "idea" -> R.string.search_g_idea
    "goal" -> R.string.search_g_goal; "artifact" -> R.string.search_g_artifact; else -> R.string.search_g_memory
})
private fun groupIcon(t: String): ImageVector = when (t) {
    "chat" -> FamiliarIcons.chat; "side" -> FamiliarIcons.side; "feed" -> FamiliarIcons.feed
    "idea" -> FamiliarIcons.idea; "goal" -> FamiliarIcons.goal; else -> FamiliarIcons.memory // 同设置里“记忆”一行；diary 是日记 tab 的
}
/** 时间：今天/昨天 + 时分，其余月日 + 时分（同 web lib/format.ts when()） */
private fun whenText(ms: Long?): String {
    if (ms == null || ms <= 0) return ""
    val z = java.time.ZoneId.systemDefault()
    val t = java.time.Instant.ofEpochMilli(ms).atZone(z)
    val today = java.time.LocalDate.now(z)
    val hm = "%02d:%02d".format(t.hour, t.minute)
    return when (t.toLocalDate()) {
        today -> tr(R.string.tt_today_fmt, hm)
        today.minusDays(1) -> tr(R.string.art_yesterday_fmt, hm)
        else -> fmtTime(ms.toString())
    }
}

/** 两行文字（S08）；第四项：第二行是否高亮（只有摘录/标题高亮，来源、发言人、时间不高亮，S09） */
private data class Lines(val a: String, val b: String, val clamp: Boolean, val hb: Boolean)
private fun lines(h: SearchHit, name: String): Lines {
    val o = h.o
    val ts = whenText(o.long("ts"))
    val who = if (o.str("role") == "user") tr(R.string.search_you) else name  // 助理名字跟 IDENTITY（P-WHO-3）
    val arch = if (o.bool("archived") == true) tr(R.string.search_archived) + " · " else ""
    val snip = o.str("snippet") ?: ""
    val title = o.str("title") ?: ""
    return when (h.type) {
        "chat" -> Lines(snip, "$who · $ts", true, false)
        "side" -> {
            val st = (o.str("session_title") ?: "").ifBlank { tr(R.string.sr_untitled) } // 空标题同抽屉的叫法
            if (h.isTitle) Lines(st, "$arch${tr(R.string.side_chat)} · $ts", false, false) else Lines(snip, "$arch$st · $who · $ts", true, false)
        }
        "goal" -> {
            val rest = o.str("parent_title")?.let { p -> if (snip.isNotEmpty()) "$p · $snip" else p } ?: snip
            val done = if (o.str("status") == "completed") tr(R.string.search_goal_done) + (if (rest.isNotEmpty()) " · " else "") else "" // 已完成的目标标出来（同已归档旁聊）
            Lines(title, done + rest, false, true)
        }
        "artifact" -> if (snip.isNotEmpty()) Lines(title, snip, false, true) else Lines(title, "${artifactTypeLabel(o.str("art_type"))} · $ts", false, false)
        "memory" -> {
            val src = when (o.str("source")) {
                "person" -> tr(R.string.search_mem_person, o.str("name") ?: ""); "group" -> tr(R.string.search_mem_group, o.str("name") ?: "")
                "pending" -> tr(R.string.search_mem_pending); "profile" -> tr(R.string.mf_user)
                else -> tr(R.string.search_mem_long)
            }
            Lines(snip.replace(Regex("(^|\\s)#+\\s"), "$1"), src, true, false)
        }
        else -> Lines(title, snip, false, true) // feed / idea：第二行是正文摘录
    }
}

/** 所有搜索框共用一个图标槽和一个边框。列表筛选用 String，全局搜索保留组字区与光标。 */
@Composable
internal fun FamiliarSearchField(
    value: String, onValueChange: (String) -> Unit, hint: String, modifier: Modifier = Modifier,
    clearLabel: String = tr(R.string.search_clear_input), autoFocus: Boolean = false,
) {
    var editing by remember { mutableStateOf(TextFieldValue(value, TextRange(value.length))) }
    val field = if (editing.text == value) editing else TextFieldValue(value, TextRange(value.length))
    SearchInput(field, { next ->
        editing = next
        if (next.text != value) onValueChange(next.text)
    }, hint, modifier, clearLabel, autoFocus)
}

@Composable
private fun SearchInput(
    value: TextFieldValue, onValueChange: (TextFieldValue) -> Unit, hint: String, modifier: Modifier,
    clearLabel: String, autoFocus: Boolean, loading: Boolean = false, onSubmit: () -> Unit = {},
) {
    val focus = remember { FocusRequester() }
    val keyboard = LocalSoftwareKeyboardController.current
    var focused by remember { mutableStateOf(false) }
    val shape = RoundedCornerShape(MuseRadius.r12)
    LaunchedEffect(autoFocus) { if (autoFocus) { focus.requestFocus(); keyboard?.show() } }
    BasicTextField(
        value, onValueChange, singleLine = true, textStyle = MuseType.body, cursorBrush = SolidColor(Muse.brand),
        keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
        keyboardActions = KeyboardActions(onSearch = { onSubmit(); keyboard?.hide() }),
        modifier = modifier.fillMaxWidth().focusRequester(focus).onFocusChanged { focused = it.isFocused }
            .semantics { contentDescription = hint }.clip(shape).background(Muse.surface)
            .border(1.dp, if (focused) Muse.brand else Muse.divider, shape),
        decorationBox = { inner ->
            Row(Modifier.fillMaxWidth().heightIn(min = 48.dp).padding(start = 14.dp, end = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                Icon(FamiliarIcons.search, null, Modifier.size(20.dp), tint = Muse.textTertiary)
                Box(Modifier.weight(1f).padding(start = 10.dp, end = 4.dp, top = 8.dp, bottom = 8.dp), contentAlignment = Alignment.CenterStart) {
                    if (value.text.isEmpty()) Text(hint, style = MuseType.body, color = Muse.textTertiary, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    inner()
                }
                if (loading) CircularProgressIndicator(Modifier.size(16.dp), color = Muse.accent, strokeWidth = 2.dp)
                if (value.text.isNotEmpty()) Box(Modifier.size(44.dp).clip(CircleShape).clickable(role = Role.Button) {
                    onValueChange(TextFieldValue("")); focus.requestFocus(); keyboard?.show()
                }, contentAlignment = Alignment.Center) {
                    Icon(FamiliarIcons.close, clearLabel, Modifier.size(18.dp), tint = Muse.textSecondary)
                }
            }
        },
    )
}

@Composable
fun SearchScreen(initial: String, onBack: () -> Unit, onQuery: (String) -> Unit, onPick: (SearchHit) -> Unit) {
    val g = LocalGraph.current
    val aName = assistantName()
    val ctx = LocalContext.current
    val conn by g.client.state.collectAsStateWithLifecycle()
    val online = conn is ConnState.Connected
    val kb = LocalSoftwareKeyboardController.current
    val scope = rememberCoroutineScope()
    var field by remember { mutableStateOf(TextFieldValue(initial, TextRange(initial.length))) }
    val q = field.text.trim()
    val autoFocus = remember { SearchBack.snap?.q != initial }
    var groups by remember(q) { mutableStateOf<List<Group>?>(null) }
    var terms by remember { mutableStateOf<List<String>>(emptyList()) }
    var loading by remember { mutableStateOf(false) }
    var failed by remember(q) { mutableStateOf(false) }
    var recent by remember { mutableStateOf(SearchRecent.load(ctx)) }
    val more = remember(q) { mutableStateMapOf<String, Int>() } // 展开过的组：现在显示几条（每点一次“显示更多”多 20 条）
    val moreErr = remember(q) { mutableStateMapOf<String, Boolean>() } // 只是“显示更多”翻页失败：该组下面提示重试，已有结果不动
    val paging = remember(q) { mutableStateMapOf<String, Boolean>() }
    var tick by remember { mutableIntStateOf(0) } // 回车 / 重试 / 点最近搜索：立即重查
    val now = remember { booleanArrayOf(false) } // 本次查询跳过去抖（S05 点最近搜索、S04 回车都是立即查）
    val composing = field.composition != null
    val list = rememberLazyListState()

    LaunchedEffect(q) { onQuery(q) }
    // 停 250ms 再查；组字区还在时等 700ms（Gboard 英文联想也保持组字区，不能一直不查）；连上后自动重查；新查询发出时旧的协程被取消（结果丢弃）
    LaunchedEffect(q, online, composing, tick) {
        if (!online) return@LaunchedEffect
        if (q.isEmpty()) { groups = null; loading = false; failed = false; return@LaunchedEffect }
        if (now[0]) now[0] = false else delay(if (composing) COMPOSE_DEBOUNCE_MS else DEBOUNCE_MS)
        loading = true
        try { // 被取消（断网 / 换了查询）也要把转圈关掉：之前取消直接跳过 loading=false，断网后顶栏一直转
            val back = SearchBack.snap?.takeIf { it.q == q }
            if (SearchBack.snap != null && back == null) SearchBack.snap = null
            runCatching {
                val r = g.client.request("search", jsonOf("query" to q))
                val full = back?.more?.mapNotNull { (type, n) ->
                    runCatching { g.client.request("search", jsonOf("query" to q, "types" to listOf(type), "limit" to minOf(MAX_PAGE, n))) }.getOrNull()
                        ?.objs("groups")?.firstOrNull()?.let { type to it.objs("items").map(::SearchHit) }
                }?.toMap().orEmpty()
                r to full
            }
                .onSuccess { (r, full) ->
                    terms = (r["terms"] as? JsonArray)?.map { it.jsonPrimitive.content } ?: emptyList()
                    groups = r.objs("groups").map { x ->
                        val type = x.str("type") ?: ""
                        Group(type, x.long("total")?.toInt() ?: 0, full[type] ?: x.objs("items").map(::SearchHit))
                    }.filter { x -> !ModuleStore.state.value.isOff(when (x.type) { "feed" -> "feed"; "idea" -> "ideas"; "goal" -> "goals"; else -> "" }) } // 关着的功能模块的分组不显示（Core 也不返回）
                    more.clear(); moreErr.clear(); full.forEach { (k, v) -> more[k] = v.size }; failed = false
                    if (back != null) { SearchBack.snap = null; list.scrollToItem(back.index, back.offset) }
                }
                .onFailure { if (it is kotlinx.coroutines.CancellationException) throw it; failed = true }
        } finally { loading = false }
    }

    fun submit() { recent = SearchRecent.add(ctx, q); now[0] = true; tick++; kb?.hide() }
    fun shownOf(gr: Group) = gr.items.take(more[gr.type] ?: FIRST[gr.type] ?: FIRST_DEFAULT)
    fun pick(h: SearchHit) {
        recent = SearchRecent.add(ctx, q); kb?.hide()
        val opened = groups.orEmpty().filter { more[it.type] != null }.associate { it.type to shownOf(it).size }
        SearchBack.snap = SearchBack.Snap(q, list.firstVisibleItemIndex, list.firstVisibleItemScrollOffset, opened)
        onPick(h)
    }
    // 每次多显示 20 条（S07）：首查已多带回的几条先用上，不够再按 offset 补齐
    fun showMore(gr: Group) {
        if (paging[gr.type] == true) return
        val next = minOf(gr.total, shownOf(gr).size + MORE_PAGE)
        moreErr[gr.type] = false
        if (gr.items.size >= next) { more[gr.type] = next; return }
        paging[gr.type] = true
        scope.launch {
            runCatching { g.client.request("search", jsonOf("query" to q, "types" to listOf(gr.type), "limit" to minOf(MAX_PAGE, next - gr.items.size), "offset" to gr.items.size)) }
                .onSuccess { r ->
                    if (groups?.none { it === gr } != false) return@onSuccess
                    val add = r.objs("groups").firstOrNull()?.objs("items")?.map(::SearchHit) ?: emptyList()
                    groups = groups?.map { x -> if (x.type == gr.type) Group(x.type, x.total, x.items + add) else x }
                    more[gr.type] = next
                }
                .onFailure { if (groups?.any { it === gr } == true) moreErr[gr.type] = true }
            paging.remove(gr.type)
        }
    }

    val mark = SpanStyle(background = Muse.accentSoft.copy(alpha = 0.3f))
    Column(Modifier.fillMaxSize().imePadding()) {
        Row(Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Box(
                Modifier.size(46.dp).clip(CircleShape).background(Muse.fill).clickable(onClickLabel = tr(R.string.back), onClick = onBack)
                    .semantics { role = Role.Button; contentDescription = tr(R.string.back) },
                contentAlignment = Alignment.Center,
            ) { Icon(FamiliarIcons.back, null, tint = Muse.text, modifier = Modifier.size(20.dp)) }
            SearchInput(field, { v ->
                field = if (v.text.length > MAX_LEN) v.copy(text = v.text.take(MAX_LEN), selection = TextRange(MAX_LEN)) else v
            }, tr(R.string.search_title), Modifier.weight(1f), tr(R.string.search_clear_input),
                autoFocus = autoFocus, loading = loading && q.isNotEmpty(), onSubmit = ::submit)
        }
        val gs = groups
        val total = gs?.sumOf { it.total } ?: 0
        // 结果计数播报：1dp 透明文字（0 尺寸节点 TalkBack 可能跳过）
        Text(if (gs != null && q.isNotEmpty() && !loading && !failed) ctx.resources.getQuantityString(R.plurals.search_count, total, total) else "", color = androidx.compose.ui.graphics.Color.Transparent,
            style = MuseType.caption, maxLines = 1, modifier = Modifier.size(1.dp).semantics { liveRegion = LiveRegionMode.Polite })
        LazyColumn(Modifier.fillMaxSize(), state = list, contentPadding = androidx.compose.foundation.layout.PaddingValues(horizontal = 20.dp, vertical = 12.dp)) {
            when {
                q.isEmpty() && recent.isNotEmpty() -> {
                    item {
                        Row(Modifier.fillMaxWidth().padding(bottom = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                            Text(tr(R.string.search_recent), style = MuseType.section, modifier = Modifier.weight(1f).semantics { heading() })
                            Text(tr(R.string.search_clear_all), style = MuseType.caption.copy(color = Muse.accent),
                                modifier = Modifier.clip(RoundedCornerShape(8.dp)).clickable(role = Role.Button, onClickLabel = tr(R.string.search_clear_all)) { SearchRecent.save(ctx, emptyList()); recent = emptyList() }.padding(horizontal = 8.dp, vertical = 13.dp))
                        }
                    }
                    recent.forEach { r ->
                        item(key = "r:$r") {
                            Row(Modifier.fillMaxWidth().heightIn(min = 44.dp).clip(RoundedCornerShape(12.dp)), verticalAlignment = Alignment.CenterVertically) {
                                Row(Modifier.weight(1f).heightIn(min = 44.dp).clickable(role = Role.Button, onClickLabel = tr(R.string.open)) {
                                    field = TextFieldValue(r, TextRange(r.length)); recent = SearchRecent.add(ctx, r); now[0] = true; tick++
                                }.padding(horizontal = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                                    Icon(FamiliarIcons.history, null, tint = Muse.textSecondary, modifier = Modifier.size(18.dp))
                                    Text(r, style = MuseType.body, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(start = 12.dp))
                                }
                                Box(Modifier.size(44.dp).clip(CircleShape).clickable(role = Role.Button, onClickLabel = tr(R.string.search_remove)) {
                                    recent = recent.filter { it != r }; SearchRecent.save(ctx, recent)
                                }, contentAlignment = Alignment.Center) { Icon(FamiliarIcons.close, tr(R.string.search_remove), tint = Muse.textTertiary, modifier = Modifier.size(16.dp)) }
                            }
                        }
                    }
                }
                q.isEmpty() -> Unit
                !online -> item { Text(tr(R.string.search_offline), style = MuseType.body, modifier = Modifier.padding(vertical = 8.dp)) }
                failed -> item {
                    Row(Modifier.padding(vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                        Text(tr(R.string.search_failed) + " · ", style = MuseType.body)
                        Text(tr(R.string.retry), style = MuseType.body.copy(color = Muse.accent), modifier = Modifier
                            .clickable(role = Role.Button, onClickLabel = tr(R.string.retry)) { failed = false; now[0] = true; tick++ }
                            .padding(horizontal = 8.dp, vertical = 10.dp))
                    }
                }
                gs == null -> items3Skeleton()
                gs.isEmpty() && !loading -> item {
                    Text(tr(R.string.search_none, if (q.length > 20) q.take(20) + "…" else q), style = MuseType.body,
                        color = Muse.textSecondary, modifier = Modifier.padding(vertical = 8.dp))
                }
                else -> gs.forEach { gr ->
                    val shown = shownOf(gr)
                    item(key = "h:${gr.type}") { Text(groupLabel(gr.type), style = MuseType.section, modifier = Modifier.padding(bottom = 8.dp).semantics { heading() }) }
                    shown.forEach { h ->
                        item(key = "i:${gr.type}:${h.id}") {
                            val (a, b, clamp, hb) = lines(h, aName)
                            Row(
                                Modifier.fillMaxWidth().heightIn(min = 56.dp).clip(RoundedCornerShape(12.dp)).clickable(role = Role.Button, onClickLabel = tr(R.string.open)) { pick(h) }
                                    .padding(horizontal = 4.dp, vertical = 8.dp),
                                verticalAlignment = Alignment.Top,
                            ) {
                                Box(Modifier.width(20.dp).padding(top = 1.dp), contentAlignment = Alignment.Center) {
                                    if (h.type == "artifact") FileBadge(h.o.str("ext").orEmpty(), h.o.str("art_type").orEmpty(), height = 20)
                                    else Icon(groupIcon(h.type), null, tint = Muse.textSecondary, modifier = Modifier.size(20.dp))
                                }
                                Column(Modifier.weight(1f).padding(start = 12.dp)) {
                                    Text(highlight(a, terms, mark), style = MuseType.body, maxLines = if (clamp) 2 else 1, overflow = TextOverflow.Ellipsis)
                                    if (b.isNotEmpty()) Text(if (hb) highlight(b, terms, mark) else AnnotatedString(b), style = MuseType.caption, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(top = 2.dp))
                                }
                            }
                        }
                    }
                    val left = gr.total - shown.size
                    if (left > 0) item(key = "m:${gr.type}") {
                        val label = if (moreErr[gr.type] == true) tr(R.string.search_failed) + " · " + tr(R.string.retry) else tr(R.string.search_more, if (left > 99) "99+" else left.toString())
                        Text(label, style = MuseType.caption.copy(color = Muse.accent),
                            modifier = Modifier.padding(start = 36.dp, top = 4.dp).clip(RoundedCornerShape(8.dp))
                                .clickable(enabled = paging[gr.type] != true, role = Role.Button, onClickLabel = tr(if (moreErr[gr.type] == true) R.string.retry else R.string.search_more_a11y)) { showMore(gr) }.padding(horizontal = 4.dp, vertical = 13.dp))
                    }
                    item(key = "s:${gr.type}") { Spacer(Modifier.height(24.dp)) }
                }
            }
        }
    }
}

private fun androidx.compose.foundation.lazy.LazyListScope.items3Skeleton() {
    item {
        Column(Modifier.padding(vertical = 8.dp)) {
            listOf(0.9f, 0.7f, 0.5f).forEach { w ->
                Box(Modifier.fillMaxWidth(w).height(12.dp).padding(vertical = 0.dp).clip(RoundedCornerShape(6.dp)).background(Muse.fill))
                Spacer(Modifier.height(12.dp))
            }
        }
    }
}
