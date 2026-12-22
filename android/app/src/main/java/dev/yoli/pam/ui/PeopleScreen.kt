// 人物页与技能页（memory-ui；需求见 docs/design/relationships.md、skills.md 末节）：与 web pages/People.tsx、Skills.tsx 同结构。
// 人物：记忆页「圈子」「人物」两节（people.page：Core 排好序、一页页给，每一处先露出前几个，点「更多」再取一页；节里能搜；拼接在 PeopleGroups.kt）
//   → PersonScreen（people.get；「忘掉」→ people.forget；「TA 和另一个人是同一个人」→ people.merge；并进来的可以「拆开」→ people.split）；收到 people.updated 重拉。
//   Core 拿不准是不是同一个人的一对在两节顶上问一句（people.same，不推送）。
// 技能：设置一行「技能」→ SkillsScreen（skills.list，自带 / 学到的 / 你的，retired 不显示；每行 ui_title + ui_summary；顶上「最近变化」skills.changes，另存的那份能找回）。SKILL.md 正文和 description 是写给 agent 的，不给用户看，没有详情页。
// 界面不出现 slug、rank、路径、name；名单没名字时显示「未命名」。
package dev.yoli.pam.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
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
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.proto.arr
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.tr
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.put

private const val PEOPLE_UPDATED = "people.updated"

/** lastAt：最近一次来往的日期 YYYY-MM-DD（旧 Core 不带）；aliases：合并前名字/别名（有就一起参与本地搜索） */
data class RosterRow(val kind: String, val slug: String, val name: String, val nickname: String, val firstName: String, val summary: String, val lastAt: String = "",
                     val aliases: List<String> = emptyList()) {
    val searchText get() = listOf(name, nickname, firstName, summary).plus(aliases).joinToString("\n")
}
internal fun rosterRow(o: JsonObject) = RosterRow(o.str("kind") ?: "person", o.str("slug") ?: "", o.str("display_name") ?: "", o.str("nickname") ?: "", o.str("first_name") ?: "",
    o.str("summary") ?: "", o.str("last_at") ?: "", o.arr("aliases").mapNotNull { (it as? JsonPrimitive)?.contentOrNull?.trim() }.filter { it.isNotEmpty() })
private fun paged(o: JsonObject?) = PeopleGroupLogic.Paged(o?.objs("rows").orEmpty().map(::rosterRow), (o?.long("total") ?: 0L).toInt())
private fun circles(o: JsonObject?) = PeopleGroupLogic.Paged(o?.objs("rows").orEmpty().map { PeopleGroupLogic.Circle(rosterRow(it), paged(it.obj("members"))) }, (o?.long("total") ?: 0L).toInt())
private suspend fun peoplePage(g: dev.yoli.pam.Graph, part: String, q: String = "", slug: String = "", offset: Int = 0, limit: Int = 0) =
    g.client.request("people.page", buildJsonObject {
        put("part", part); if (q.isNotEmpty()) put("q", q); if (slug.isNotEmpty()) put("slug", slug); if (offset > 0) put("offset", offset); if (limit > 0) put("limit", limit)
    })
/** 旧 Core 没有 people.page：整份名单（people.index）拿回来在本机分组 */
private suspend fun legacyHome(g: dev.yoli.pam.Graph, q: String): PeopleGroupLogic.Home {
    val roster = g.client.request("people.index").objs("roster")
    return PeopleGroupLogic.fromRoster(roster.map(::rosterRow),
        roster.associate { (it.str("slug") ?: "") to it.arr("members").mapNotNull { m -> (m as? JsonPrimitive)?.contentOrNull } }, q)
}
private fun homeFromJson(r: JsonObject): PeopleGroupLogic.Home =
    PeopleGroupLogic.Home(circles(r.obj("circles")), paged(r.obj("loose")), r.bool("folded") == true,
        r.objs("ask").mapNotNull { a -> val x = a.obj("a"); val y = a.obj("b"); if (x == null || y == null) null else PeopleGroupLogic.Ask(a.str("pair_id") ?: "", rosterRow(x), rosterRow(y), a.str("why").orEmpty()) })

/** 只有旧 Core 明确没有 people.page 才退回整份名单；超时/掉线/保存失败一律保留调用方当前页并让错误可重试。 */
internal suspend fun peopleHomeWith(q: String, page: suspend () -> JsonObject, legacy: suspend (String) -> PeopleGroupLogic.Home): PeopleGroupLogic.Home {
    val r = try { page() } catch (e: CancellationException) { throw e } catch (e: Exception) {
        if (e !is RpcException || e.code != "unknown_method") throw e
        return try { legacy(q) } catch (e2: CancellationException) { throw e2 } catch (_: Exception) { throw e }
    }
    return homeFromJson(r)
}

internal suspend fun peopleFindWith(q: String, page: suspend () -> JsonObject, legacy: suspend (String) -> List<RosterRow>): List<RosterRow> {
    val r = try { page() } catch (e: CancellationException) { throw e } catch (e: Exception) {
        if (e !is RpcException || e.code != "unknown_method") throw e
        return try { legacy(q) } catch (e2: CancellationException) { throw e2 } catch (_: Exception) { throw e }
    }
    return paged(r).rows
}

/** 第一屏：前几个圈子（各带前几个人）、前几个不在圈子里的人、等你确认的几对 */
suspend fun getPeopleHome(g: dev.yoli.pam.Graph, q: String): PeopleGroupLogic.Home =
    peopleHomeWith(q, { peoplePage(g, "home", q) }, { legacyHome(g, q) })

private suspend fun legacyFind(g: dev.yoli.pam.Graph, q: String): List<RosterRow> =
    g.client.request("people.index").objs("roster").map(::rosterRow).filter { it.searchText.lowercase().contains(q.trim().lowercase()) }

/** 记忆页顶上的搜索、「并进来」的候选：搜到的人和圈子（Core 那边搜名字、昵称、并进来的名字、描述）；旧 Core 退回整份名单在本机找 */
suspend fun findPeople(g: dev.yoli.pam.Graph, q: String): List<RosterRow> {
    if (q.isBlank()) return emptyList()
    return peopleFindWith(q, { peoplePage(g, "find", q.trim(), limit = 50) }, { legacyFind(g, it) })
}

// ---- 共用小件（MemoryScreen.kt 里的同名件是 private，这里单独一份）
@Composable
private fun PSection(text: String, top: Int = 16, home: Boolean = false) =  // home：记忆页首页的分区标题，和那一页别的分区同一档（组标题）
    Text(text, style = if (home) MuseType.groupTitle else MuseType.section, modifier = Modifier.fillMaxWidth().padding(top = if (home) 20.dp else top.dp, bottom = if (home) 10.dp else 8.dp))
@Composable
private fun PMuted(text: String) = Text(text, style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.padding(vertical = 8.dp))
@Composable
private fun PRows(content: List<@Composable () -> Unit>) {
    MuseCard(padding = PaddingValues(0.dp)) {
        content.forEachIndexed { i, c -> if (i > 0) HorizontalDivider(color = Muse.divider, modifier = Modifier.padding(start = 16.dp)); c() }
    }
}
@Composable
private fun PNav(title: String, nick: String = "", sub: String = "", subLines: Int = Int.MAX_VALUE, bold: Boolean = false, onClick: () -> Unit) {
    Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).clickable(onClick = onClick).padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
            Row { Text(title, style = if (bold) MuseType.body.copy(fontWeight = FontWeight.SemiBold) else MuseType.body); if (nick.isNotBlank() && nick != title) Text(nick, style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.padding(start = 6.dp)) }
            if (sub.isNotBlank()) Text(sub, style = MuseType.caption, maxLines = subLines, overflow = TextOverflow.Ellipsis)
        }
        Icon(FamiliarIcons.chev, null, Modifier.size(18.dp), tint = Muse.textTertiary)
    }
}
@Composable
private fun PSkel() = MuseCard(padding = PaddingValues(0.dp)) {
    listOf(180, 120).forEach { w -> Box(Modifier.padding(16.dp).size(width = w.dp, height = 12.dp).clip(RoundedCornerShape(6.dp)).background(Muse.skeleton)) }
}
@Composable
private fun PFailed(retry: () -> Unit) = ErrorState("", retry)  // 共用错误态（E20），与 web ErrorState 同文案
@Composable
private fun PPage(title: String, onBack: () -> Unit, failed: (() -> Unit)? = null, body: @Composable () -> Unit) {
    Column(Modifier.fillMaxSize().background(Muse.bg)) {
        SubHead(title, onBack)
        // 整页失败：不进滚动列，在剩余高度里居中
        if (failed != null) Box(Modifier.weight(1f).fillMaxWidth()) { PFailed(failed) }
        else Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.TopCenter) {
            Column(Modifier.widthIn(max = MuseType.CONTENT_MAX_DP.dp).fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = MuseSpacing.xl, vertical = 4.dp)) {
                body(); Spacer(Modifier.size(24.dp))
            }
        }
    }
}

/** 名字：Core 名单没有名字时给空（不露 slug），这里显示「未命名」 */
@Composable
private fun nameOf(name: String, nick: String = "", first: String = "") = name.ifBlank { nick.ifBlank { first.ifBlank { tr(R.string.pp_untitled) } } }
@Composable
private fun RosterNav(r: RosterRow, onOpen: (RosterRow) -> Unit, bold: Boolean = false) =
    PNav(nameOf(r.name, r.nickname, r.firstName), r.nickname, r.summary, subLines = 3, bold = bold) { onOpen(r) }  // 列表里描述最多三行，全文在详情页

/** 「更多」一行：还收着 rest 个，点一次向 Core 再取一页 */
@Composable
private fun PMore(rest: Int, circles: Boolean = false, enabled: Boolean = true, onClick: () -> Unit) {
    Row(Modifier.fillMaxWidth().heightIn(min = 48.dp).clickable(enabled = enabled, onClick = onClick).padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(tr(if (circles) R.string.pp_more_circles_fmt else R.string.pp_more_people_fmt, rest), style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.weight(1f))
        Icon(FamiliarIcons.chev, null, Modifier.size(18.dp).rotate(90f), tint = Muse.textTertiary)
    }
}

/** Core 拿不准是不是同一个人的一对：问一句，两个按钮。是 → 合成一页（之后在那个人的页上可以拆开）；不是 → 之后不再问。
 *  页上最多一条（PeopleGroupLogic.askSlot：只认第一条、必须有理由，多出来的忽略不排队）；动作交给 onAnswer，本地立刻移除由调用方做。 */
@Composable
private fun SameAsk(a: PeopleGroupLogic.Ask, busy: Boolean = false, onAnswer: (Boolean) -> Unit) {
    MuseCard {
        Text(tr(R.string.pp_same_q_fmt, nameOf(a.a.name, a.a.nickname, a.a.firstName), nameOf(a.b.name, a.b.nickname, a.b.firstName)), style = MuseType.body)
        Text(a.why, style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(top = 6.dp)) // 理由必带：askSlot 已经把没理由的挡在外面
        Row(Modifier.fillMaxWidth().padding(top = 10.dp), horizontalArrangement = Arrangement.End) {
            Pill(tr(R.string.pp_same_no), { onAnswer(false) }, enabled = !busy, compact = true)
            Spacer(Modifier.size(8.dp))
            Pill(tr(R.string.pp_same_yes), { onAnswer(true) }, kind = PillKind.Primary, enabled = !busy, compact = true)
        }
    }
    Spacer(Modifier.size(12.dp))
}

/** 记忆页「圈子」「人物」两节：圈子在前，每个圈子一张卡（圈子自己一行 + 最近有来往的几个人 + 「更多」）；不在任何圈子里的人列在「人物」下面。
 *  每一处先只有 Core 给的前几个，点「更多」再取一页拼上；有东西收着时出一个搜索框，搜的时候 Core 只给命中的。一个都没有时只出「人物」和一行空态；没拉到时显示失败和重试 */
@Composable
fun PeopleSection(onOpen: (RosterRow) -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var find by remember { mutableStateOf("") }
    var q by remember { mutableStateOf("") }
    LaunchedEffect(find) { if (find.isNotEmpty()) delay(250); q = find.trim() }  // 输入停下来一会儿再问 Core
    val l = rememberLoader(q) { getPeopleHome(g, q) }
    ReloadOn(l, PEOPLE_UPDATED)
    var view by remember { mutableStateOf<PeopleGroupLogic.Home?>(null) }
    LaunchedEffect(l.data) { l.data?.let { view = it } }  // 第一屏换了（搜索词变了、名单更新了）：从头来
    var busy by remember { mutableStateOf("") }
    // 顶上那一问：本地已经点掉的 pairId（点了「不是」立刻消失，不等 Core 回来；people.updated 到了再校正）
    var dismissed by remember { mutableStateOf(emptySet<String>()) }
    var answering by remember { mutableStateOf(false) }
    val v = view
    if (v == null) { if (l.error != null) { PSection(tr(R.string.pp_people), home = true); EmptyState(null, tr(R.string.load_failed), tr(R.string.err_generic)) { Pill(tr(R.string.ap_retry), l::reload, compact = true) } }; return } // 分区内小块，居左
    val searching = q.isNotEmpty()
    fun answerAsk(a: PeopleGroupLogic.Ask, same: Boolean) {
        dismissed = dismissed + a.pairId                                            // 本地立刻移除
        answering = true
        scope.launch {
            try {
                g.client.request("people.same", buildJsonObject { put("pair_id", a.pairId); put("same", same) })
                if (same) snack.show(tr(R.string.pp_merged))
                view = view?.let { cur -> PeopleGroupLogic.withoutAsk(cur, a.pairId) }   // 数据里也拿掉；随后的 people.updated 整体校正
            } catch (e: CancellationException) { throw e } catch (e: Exception) {
                snack.show(tr(R.string.pp_save_failed)); dismissed = dismissed - a.pairId; l.reload()  // 没存上：放回来，按 Core 重新校一遍
            }
            answering = false
        }
    }
    fun more(part: String, slug: String = "") {
        val have = when (part) { "circles" -> v.circles.rows.size; "loose" -> v.loose.rows.size; else -> v.circles.rows.firstOrNull { it.row.slug == slug }?.members?.rows?.size ?: 0 }
        busy = part + slug
        scope.launch {
            try {
                val r = peoplePage(g, part, q, slug, have)
                if (l.dataKeys == listOf(q)) view = view?.let { cur ->
                    when (part) {
                        "circles" -> cur.copy(circles = PeopleGroupLogic.append(cur.circles, circles(r)) { it.row.slug })
                        "loose" -> cur.copy(loose = PeopleGroupLogic.append(cur.loose, paged(r)) { it.slug })
                        else -> PeopleGroupLogic.appendMembers(cur, slug, paged(r))
                    }
                }
            } catch (e: CancellationException) { throw e } catch (e: Exception) { snack.show(tr(R.string.err_generic)) }
            busy = ""
        }
    }
    PSection(tr(if (v.circles.total > 0) R.string.pp_groups else R.string.pp_people), home = true)
    if (v.folded || searching || find.isNotEmpty()) {
        FamiliarSearchField(find, { find = it }, tr(R.string.pp_find), Modifier.padding(bottom = 12.dp))
    }
    if (find.trim() != q) { PMuted(tr(R.string.loading)); return }
    val sameQuery = l.dataKeys == listOf(q)
    if (l.error != null && !l.loading && sameQuery) {
        Pill(tr(R.string.ap_retry), l::reload, compact = true)
        Spacer(Modifier.size(8.dp))
    }
    if (!sameQuery) {
        if (l.error != null && !l.loading) Pill(tr(R.string.ap_retry), l::reload, compact = true)
        else PMuted(tr(R.string.loading))
        return
    }
    if (l.loading && l.data == null) { PMuted(tr(R.string.loading)); return }
    // 只有这一处、最多一条：不按列表挨个画（旧 Core 的历史 ask 行会堆满首页），多出来的忽略不排队
    if (!searching) PeopleGroupLogic.askSlot(v.ask, dismissed)?.let { a -> SameAsk(a, answering) { same -> answerAsk(a, same) } }
    if (searching && v.circles.total == 0 && v.loose.total == 0) {
        PMuted(tr(R.string.search_none, q))
        return
    }
    if (v.circles.total > 0) {
        v.circles.rows.forEach { c ->
            val items = ArrayList<@Composable () -> Unit>()
            items.add { RosterNav(c.row, onOpen, bold = true) }
            c.members.rows.forEach { r -> items.add { RosterNav(r, onOpen) } }
            val left = PeopleGroupLogic.rest(c.members)
            if (left > 0) items.add { PMore(left, enabled = busy != "members" + c.row.slug) { more("members", c.row.slug) } }
            PRows(items)
            Spacer(Modifier.size(12.dp))
        }
        val left = PeopleGroupLogic.rest(v.circles)
        if (left > 0) PRows(listOf<@Composable () -> Unit>({ PMore(left, circles = true, enabled = busy != "circles") { more("circles") } }))
    }
    if (v.loose.total > 0 || v.circles.total == 0) {
        if (v.circles.total > 0) PSection(tr(R.string.pp_people), home = true)
        if (v.loose.total == 0) PMuted(tr(R.string.pp_empty)) else {
            val items = ArrayList<@Composable () -> Unit>()
            v.loose.rows.forEach { r -> items.add { RosterNav(r, onOpen) } }
            val left = PeopleGroupLogic.rest(v.loose)
            if (left > 0) items.add { PMore(left, enabled = busy != "loose") { more("loose") } }
            PRows(items)
        }
    }
}

/** 搜索结果里的人物（名字、昵称、摘要命中） */
@Composable
fun PeopleHits(rows: List<RosterRow>, onOpen: (RosterRow) -> Unit) {
    if (rows.isEmpty()) return
    PSection(tr(R.string.pp_people), home = true)
    PRows(rows.map { r -> { RosterNav(r, onOpen) } })
}

private val PERSON_SECS = listOf("facts" to R.string.pp_facts, "history" to R.string.pp_history, "relationship" to R.string.pp_relationship,
    "in_common" to R.string.pp_in_common, "open_threads" to R.string.pp_open_threads, "strengthening" to R.string.pp_strengthening)
private val GROUP_SECS = listOf("purpose" to R.string.pp_purpose, "members" to R.string.pp_members, "dynamics" to R.string.pp_dynamics,
    "themes" to R.string.pp_themes, "open_threads" to R.string.pp_open_threads)

/** - [ ] / - [x] 显示成只读勾选项 */
private fun checks(s: String) = s.replace(Regex("(?m)^(\\s*[-*]\\s+)\\[ ]\\s*"), "$1☐ ").replace(Regex("(?m)^(\\s*[-*]\\s+)\\[[xX]]\\s*"), "$1☑ ")
// 圈子成员：Core 在 people.get 的 member_rows 里拆好（名字、链到的人物页 slug、说明）；端上不再拆 markdown
private data class Member(val name: String, val slug: String?, val sub: String)
/** 更新日期：Core 写的是不带时区的 YYYY-MM-DD，按本地日期取；解析不了不显示 */
private fun pday(s: String): String = runCatching {
    val loc = dev.yoli.pam.L.locale()
    java.time.LocalDate.parse(s.take(10)).format(java.time.format.DateTimeFormatter.ofPattern(if (loc.language == "zh") "yyyy年M月d日" else "MMM d, yyyy", loc))
}.getOrDefault("")

/** merged：并进这一页的那些页（pair_id 到名字），可以拆开 */
private data class PersonPage(val name: String, val nickname: String, val firstName: String, val summary: String, val updated: String, val sections: Map<String, String>,
                              val merged: List<Pair<String, String>> = emptyList(), val memberRows: List<Member> = emptyList())
private data class Holder(val page: PersonPage?)

/** 人物 / 圈子详情：名字 + 摘要 + 更新于；各节（空节不显示）；圈子成员可点进人物页；底部「忘掉」 */
@Composable
fun PersonScreen(kind: String, slug: String, onBack: () -> Unit, onOpenPerson: (String) -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val l = rememberLoader(kind, slug) {
        val p = g.client.request("people.get", buildJsonObject { put("kind", kind); put("slug", slug) }).obj("page")
        Holder(p?.let { o ->
            val m = o.obj("meta"); val s = o.obj("sections")
            PersonPage(m?.str("display_name") ?: "", m?.str("nickname") ?: "", m?.str("first_name") ?: "", m?.str("summary") ?: "", m?.str("updated") ?: "",
                s?.keys?.associateWith { s.str(it) ?: "" } ?: emptyMap(), o.objs("merged").map { (it.str("pair_id") ?: "") to (it.str("display_name") ?: "") },
                o.objs("member_rows").map { Member(it.str("name") ?: "", it.str("slug"), it.str("sub") ?: "") })
        })
    }
    ReloadOn(l, PEOPLE_UPDATED)
    var ask by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var picking by remember { mutableStateOf(false) }
    fun act(method: String, done: Int, params: kotlinx.serialization.json.JsonObjectBuilder.() -> Unit) {  // 并进来 / 拆开：做完重拉这一页
        busy = true
        scope.launch {
            try { g.client.request(method, buildJsonObject(params)); snack.show(tr(done)); picking = false; l.reload() }
            catch (e: CancellationException) { throw e } catch (e: Exception) { snack.show(tr(R.string.pp_save_failed)) }
            busy = false
        }
    }
    val p = l.data?.page
    val person = kind == "person"
    val title = p?.let { nameOf(it.name, it.nickname, it.firstName) } ?: ""
    val mem = remember(p) { if (p != null && !person) p.memberRows else emptyList() }
    PPage(title, onBack, failed = if (l.data == null && l.error != null) l::reload else null) {
        when {
            l.data == null -> PSkel()
            p == null -> PMuted(tr(if (person) R.string.pp_gone_person else R.string.pp_gone_group))
            else -> {
                MuseCard {
                    Row { Text(title, style = MuseType.cardTitle); if (p.nickname.isNotBlank() && p.nickname != title) Text(p.nickname, style = MuseType.cardTitle, color = Muse.textSecondary, modifier = Modifier.padding(start = 6.dp)) }
                    if (p.summary.isNotBlank()) Text(p.summary, style = MuseType.body, modifier = Modifier.padding(top = 4.dp))
                    pday(p.updated).takeIf { it.isNotEmpty() }?.let { Text(tr(R.string.mem_updated_fmt, it), style = MuseType.caption, modifier = Modifier.padding(top = 4.dp)) }
                }
                (if (person) PERSON_SECS else GROUP_SECS).filter { (k, _) -> if (k == "members") mem.isNotEmpty() else p.sections[k].orEmpty().isNotBlank() }.forEach { (k, label) ->
                    PSection(tr(label))
                    if (k == "members") {
                        // 成员行：链到人物页的整行可点（Markdown 组件只放行网址，这里单独处理）
                        PRows(mem.map { m ->
                            val row: @Composable () -> Unit = if (m.slug != null) {
                                { PNav(m.name, sub = m.sub) { onOpenPerson(m.slug) } }
                            } else {
                                { MarkdownText(m.name, style = MuseType.body, modifier = Modifier.padding(horizontal = 16.dp, vertical = 12.dp)) }
                            }
                            row
                        })
                    } else MuseCard { MarkdownText(checks(p.sections[k].orEmpty()), style = MuseType.body) }
                }
                if (person && p.merged.isNotEmpty()) {
                    PSection(tr(R.string.pp_merged_in))
                    PRows(p.merged.map { (pair, name) -> {
                        Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).padding(start = 16.dp, end = 12.dp, top = 6.dp, bottom = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                            Text(name.ifBlank { tr(R.string.pp_untitled) }, style = MuseType.body, modifier = Modifier.weight(1f))
                            Pill(tr(R.string.pp_split), { act("people.split", R.string.pp_split_done) { put("pair_id", pair) } }, enabled = !busy, compact = true)
                        }
                    } })
                }
                Spacer(Modifier.size(16.dp))
                val tail = ArrayList<@Composable () -> Unit>()
                if (person) tail.add { PNav(tr(R.string.pp_same_as_other)) { picking = true } }
                tail.add { Text(tr(if (person) R.string.pp_forget_person else R.string.pp_forget_group), style = MuseType.body, color = Muse.destructive,
                    modifier = Modifier.fillMaxWidth().heightIn(min = 52.dp).clickable { ask = true }.padding(horizontal = 16.dp, vertical = 15.dp)) }
                PRows(tail)
            }
        }
    }
    if (picking) MergePick(slug, busy, onClose = { if (!busy) picking = false }) { src -> act("people.merge", R.string.pp_merged) { put("src", src); put("dst", slug) } }
    if (ask) AlertDialog(
        onDismissRequest = { if (!busy) ask = false },
        title = { Text(tr(if (person) R.string.pp_forget_person_q else R.string.pp_forget_group_q), style = MuseType.cardTitle) },
        text = { Text(tr(if (person) R.string.pp_forget_person_body else R.string.pp_forget_group_body), style = MuseType.body, color = Muse.textSecondary) },
        confirmButton = {
            TextButton({
                busy = true
                scope.launch {
                    try {
                        // 人：Core 复查过还有没有提到 TA（verified_clean）才说「已忘掉」；目标、提醒、点子里的不会自动改，照实说（同 web）
                        val r = g.client.request("people.forget", buildJsonObject { put("kind", kind); put("slug", slug) })
                        snack.show(tr(when {
                            person && r.bool("verified_clean") == false -> R.string.pp_forgotten_partial
                            person && r.bool("followups") == true -> R.string.pp_forgotten_followups
                            else -> R.string.pp_forgotten
                        }))
                        ask = false; onBack()
                    }
                    catch (e: CancellationException) { throw e } catch (e: Exception) {
                        // 超时 / 掉线结果不明：Core 可能已经忘掉了。再读一次这页，已经不在就按成功处理，别说「没成功」
                        if (PrefRecon.revokeOutcome(e) == PrefRecon.Revoke.Reload && personGone(g, kind, slug)) { snack.show(tr(R.string.pp_forgotten)); ask = false; onBack() }
                        else { snack.show(tr(R.string.pp_forget_failed)); ask = false }
                    }
                    busy = false
                }
            }, enabled = !busy) { Text(tr(R.string.pp_forget), color = Muse.destructive) }
        },
        dismissButton = { TextButton({ ask = false }, enabled = !busy) { Text(tr(R.string.cancel), color = Muse.text) } },
        containerColor = Muse.surface,
    )
}

/** 「TA 和另一个人是同一个人」：搜出那个人，点一下把那一页并进这一页（不调模型，之后可以拆开） */
@Composable
private fun MergePick(slug: String, busy: Boolean, onClose: () -> Unit, onPick: (String) -> Unit) {
    val g = LocalGraph.current
    var s by remember { mutableStateOf("") }
    var q by remember { mutableStateOf("") }
    LaunchedEffect(s) { if (s.isNotEmpty()) delay(250); q = s.trim() }
    val hits = rememberLoader(q) { findPeople(g, q).filter { it.kind == "person" && it.slug != slug } }
    AlertDialog(
        onDismissRequest = onClose,
        title = { Text(tr(R.string.pp_merge_pick), style = MuseType.cardTitle) },
        text = {
            Column {
                Text(tr(R.string.pp_merge_note), style = MuseType.body, color = Muse.textSecondary)
                FamiliarSearchField(s, { s = it }, tr(R.string.pp_merge_search), Modifier.padding(top = 12.dp))
                val waiting = s.trim() != q || hits.loading || hits.dataKeys != listOf(q)
                val rows = if (waiting) emptyList() else hits.data.orEmpty()
                when {
                    hits.error != null && !hits.loading -> Pill(tr(R.string.ap_retry), hits::reload, compact = true)
                    s.isNotBlank() && waiting -> PMuted(tr(R.string.loading))
                    q.isNotEmpty() && rows.isEmpty() -> PMuted(tr(R.string.search_none, q))
                }
                Column(Modifier.heightIn(max = 280.dp).verticalScroll(rememberScrollState())) {
                    if (q.isNotEmpty()) rows.forEach { r ->
                        Column(Modifier.fillMaxWidth().clickable(enabled = !busy) { onPick(r.slug) }.padding(vertical = 10.dp)) {
                            Text(nameOf(r.name, r.nickname, r.firstName), style = MuseType.body)
                            if (r.summary.isNotBlank()) Text(r.summary, style = MuseType.caption, maxLines = 2, overflow = TextOverflow.Ellipsis)
                        }
                    }
                }
            }
        },
        confirmButton = {},
        dismissButton = { TextButton(onClose, enabled = !busy) { Text(tr(R.string.cancel), color = Muse.text) } },
        containerColor = Muse.surface,
    )
}

// ---- 技能页：每行 ui_title + ui_summary（给用户看的第一人称一句话）、「停用」开关和「删除」（自带的只能停用，删前不确认）；没有详情页
private data class SkillRow(val name: String, val title: String, val summary: String, val learned: Boolean, val builtin: Boolean, val amends: String?, val status: String,
                            val enabled: Boolean, val deletable: Boolean, val group: String, val marks: List<Int>, val moduleOff: Boolean)
private data class SkillChangeRow(val at: Long, val kind: String, val name: String, val title: String)
private data class KeptRow(val local: String, val title: String)
private data class Recent(val changes: List<SkillChangeRow>, val kept: List<KeptRow>)

/** 技能页「最近变化」的说法（DEC-113，T-418/T-420），同 web lib/skillChanges；认不出的 kind 返回 null、不显示 */
object SkillChanges {
    fun labelRes(kind: String): Int? = when (kind) {
        "added" -> R.string.sk_ch_added
        "rewritten" -> R.string.sk_ch_rewritten
        "retired" -> R.string.sk_ch_retired
        "kept_local" -> R.string.sk_ch_kept_local
        "removed" -> R.string.sk_ch_removed
        else -> null
    }
}

private fun changeTime(ms: Long) = ScreenLogic.artifactTime(ms, yesterday = { tr(R.string.art_yesterday_fmt, it) }, locale = ScreenLogic.channelLocale(tr(R.string.lang_code)))

/** 顶上「最近变化」：skills.changes 的 7 天内新增、改写、淘汰，和升级时另存的那份（带「找回」）；都没有就不显示。只在这里看，不发消息 */
@Composable
private fun RecentSkills(onRestored: () -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val l = rememberLoader { g.client.request("skills.changes").let { r ->
        Recent(r.objs("changes").map { SkillChangeRow(it.long("at") ?: 0L, it.str("kind") ?: "", it.str("name") ?: "", it.str("ui_title") ?: "") }
            .filter { SkillChanges.labelRes(it.kind) != null },
            r.objs("kept").map { KeptRow(it.str("local") ?: "", it.str("title") ?: "") })
    } }
    var busy by remember { mutableStateOf(false) }
    val d = l.data ?: return
    if (d.changes.isEmpty() && d.kept.isEmpty()) return
    PSection(tr(R.string.sk_recent))
    val rows = mutableListOf<@Composable () -> Unit>()
    d.kept.forEach { k -> rows.add {
        Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).padding(start = 16.dp, end = 8.dp, top = 6.dp, bottom = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(k.title, style = MuseType.body)
                Text(tr(R.string.sk_kept_sub), style = MuseType.caption)
            }
            TextButton({
                busy = true
                scope.launch {
                    try {
                        g.client.request("skills.restore_local", buildJsonObject { put("local", k.local) })
                        snack.show(tr(R.string.sk_restored)); l.reload(); onRestored()
                    } catch (e: CancellationException) { throw e } catch (e: Exception) { snack.show(tr(R.string.sk_restore_failed)) }
                    busy = false
                }
            }, enabled = !busy) { Text(tr(R.string.sk_restore), color = Muse.text) }
        }
    } }
    d.changes.forEach { c -> rows.add {
        Column(Modifier.fillMaxWidth().heightIn(min = 52.dp).padding(horizontal = 16.dp, vertical = 10.dp)) {
            Text(c.title.ifBlank { c.name }, style = MuseType.body)
            val label = SkillChanges.labelRes(c.kind)?.let { tr(it) }.orEmpty()
            Text(listOf(changeTime(c.at), label).filter { it.isNotBlank() }.joinToString(" · "), style = MuseType.caption)
        }
    } }
    PRows(rows)
}

/** 技能页的分组与小标（DEC-112，T-411），同 web lib/skills：source ∈ builtin / learned / yours / inspiration；
 *  灵感库添加的标「Familiar 装的」（模型装的）、「已下架」，灵感库关着时显示停用、开关不能动 */
object SkillRows {
    val GROUPS = listOf("builtin", "learned", "yours", "inspiration")
    fun group(source: String?, builtin: Boolean, learned: Boolean): String = source?.takeIf { it in GROUPS } ?: if (builtin) "builtin" else if (learned) "learned" else "yours"
    fun groupRes(g: String): Int = when (g) {
        "builtin" -> R.string.sk_builtin
        "learned" -> R.string.sk_learned
        "inspiration" -> R.string.sk_inspiration
        else -> R.string.sk_yours
    }
    fun marks(source: String?, addedBy: String?, delisted: Boolean, moduleOff: Boolean): List<Int> = buildList {
        if (source == "inspiration" && addedBy == "agent") add(R.string.sk_by_familiar)
        if (delisted) add(R.string.sk_delisted)
        if (moduleOff) add(R.string.sk_module_off)
    }
}

@Composable
fun SkillsScreen(onBack: () -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val l = rememberLoader { g.client.request("skills.list").objs("skills").map {
        SkillRow(it.str("name") ?: "", it.str("ui_title") ?: "", it.str("ui_summary") ?: "", it.bool("learned") == true, it.bool("builtin") == true, it.str("amends"), it.str("status") ?: "active",
            it.bool("enabled") != false, it.bool("deletable") == true, SkillRows.group(it.str("source"), it.bool("builtin") == true, it.bool("learned") == true),
            SkillRows.marks(it.str("source"), it.str("added_by"), it.bool("delisted") == true, it.bool("module_off") == true), it.bool("module_off") == true)
    } }
    ReloadOn(l, "skills.updated")
    var busy by remember { mutableStateOf(false) }
    fun act(method: String, name: String, done: Int, extra: Boolean? = null) {
        busy = true
        scope.launch {
            try {
                g.client.request(method, buildJsonObject { put("name", name); if (extra != null) put("enabled", extra) })
                snack.show(tr(done)); l.reload()
            } catch (e: CancellationException) { throw e } catch (e: Exception) { snack.show(userMessage(e)) }
            busy = false
        }
    }
    PPage(tr(R.string.sk_title), onBack, failed = if (l.data == null && l.error != null) l::reload else null) {
        PMuted(tr(R.string.sk_intro))
        val all = l.data?.filter { it.status != "retired" }
        if (all != null) RecentSkills(onRestored = l::reload)
        when {
            all == null -> PSkel()
            // 学到的 = 每日审计写的，含它给自带 skill 写的修订；你的 = 会话里写的、被人改过的
            else -> SkillRows.GROUPS.map { grp -> grp to all.filter { it.group == grp } }.filter { it.second.isNotEmpty() }.forEach { (grp, xs) ->
                PSection(tr(SkillRows.groupRes(grp)))
                PRows(xs.map { s -> {
                    Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).padding(start = 16.dp, end = 12.dp, top = 8.dp, bottom = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text(s.title, style = MuseType.cardTitle)
                            if (s.summary.isNotBlank()) Text(s.summary, style = MuseType.caption)
                            if (s.marks.isNotEmpty()) Text(s.marks.joinToString(" · ") { tr(it) }, style = MuseType.caption)
                            if (s.deletable) Text(tr(R.string.sk_delete), style = MuseType.caption, color = Muse.destructive,
                                modifier = Modifier.clickable(enabled = !busy) { act("skills.delete", s.name, R.string.sk_deleted) }.padding(vertical = 13.dp, horizontal = 8.dp))
                        }
                        FamiliarSwitch(s.enabled, tr(R.string.sk_use_fmt, s.title), enabled = !busy && !s.moduleOff) { v ->
                            act("skills.set_enabled", s.name, if (v) R.string.sk_enabled else R.string.sk_disabled, v)
                        }
                    }
                } })
            }
        }
    }
}

/** people.forget 结果不明后对账：读不到这页（not_found）= 已经忘掉；读到了或又失败 = 当作没成 */
private suspend fun personGone(g: dev.yoli.pam.Graph, kind: String, slug: String): Boolean =
    try { g.client.request("people.get", buildJsonObject { put("kind", kind); put("slug", slug) }).obj("page") == null }
    catch (c: CancellationException) { throw c }
    catch (e: dev.yoli.pam.net.RpcException) { e.code == "not_found" }
    catch (_: Exception) { false }
