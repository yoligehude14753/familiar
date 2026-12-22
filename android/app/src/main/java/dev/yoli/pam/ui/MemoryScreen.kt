// 记忆页（pam-muse-ref/specs/memory-ui.md）：MemoryHomeScreen 首页、MemoryFileScreen 全文编辑。
// 首页自上而下：搜索 → 「关于你」画像卡（USER.md）→「你记得我什么？」→ 长期记忆（MEMORY.md 每行一条，⋯ 删除）→ 记忆库（有才出）→ 人物（PeopleScreen.kt）→ 性格与身份 → 最近的变化（夜间成长的人设改动，可撤销）。
// 用 Core memory.files.get/put（hash、base_hash 冲突）、memory.forget、事件 memory.files.updated；界面不出现文件名、标题行、id、分数。
// 陪伴层 #12（companion/design.md §3.6，Figma memory-page/Android·*）：搜索下面先放「我了解的你」夜间画像（照 Today 记忆屏主卡），长期记忆换成五节 claims 条目
// （照 Pally 人物卡出处：正文 + 原话 + 日期，⋯ 修改 / 别再提 / 不用记着了 / 删除）；Core memory.page、memory.claims.update / mute / close、memory.forget{claim_id}。还没有 claims 时退回 MEMORY.md 按行列。
// 看得见、管得住（docs/design/portrait.md §D）：推断的条目标「推断」+ 几份材料 + 「确认」（memory.claims.confirm）；
// 来自截图 / 照片的条目写「来自截图 · 日期」，原图还在能点开（SourceImages.kt）；memory.page 的 changes 列成「记忆最近的变化」（底下「最近的变化」是人设改动，两块分开）；
// portrait.sentences 非空时画像按句显示，点一句高亮它依据的条目并滚过去；portrait.themes 非空时按主题分段（在做的事、常联系的人…）。
// 长期记忆每节默认收起（节名 + 前两行），同来源的多条收成一组，条目的原话、出处、日期点开才出现（docs/design/portrait.md §E）。这几样旧 Core 不回对应字段时都不出。纯逻辑在 MemLogic（单测 MemoryPageLogicTest）。
// 版式（0.3.9.3，和动态页同一套卡片，同 web pages/Memory.tsx）：搜索 →「我了解的你」每个主题一张卡（主题名 + 两三句 +「查看依据」）→「关于你」卡 →「你记得我什么？」→ 长期记忆一张卡
// （每节一行：节名 + 一句预览，点开才列条目）→「正在读」卡 →「记忆最近的变化」卡 → 记忆库 → 人物 → 性格与身份 → 最近的变化。只换版式，接口和操作不变。
package dev.yoli.pam.ui

import androidx.compose.material3.OutlinedTextField
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.IntrinsicSize
import dev.yoli.pam.R
import androidx.compose.ui.graphics.asImageBitmap
import dev.yoli.pam.tr
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.arr
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.ExperimentalFoundationApi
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
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.relocation.BringIntoViewRequester
import androidx.compose.foundation.relocation.bringIntoViewRequester
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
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
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.graphics.BlendMode
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.CompositingStrategy
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.layout.layout
import androidx.compose.ui.unit.Constraints
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put

private const val UPDATED = "memory.files.updated"
private const val PAGE_UPDATED = "memory.updated"

// ---- 五节条目（memory.page）；字段以 G1 为准，quote / at / valid_until 缺失时不显示那一行
// display：Core 换成第二人称、去掉内部记号后给他看的那句（bugs-0.3.9.1 M24）；text 原样留给「修改」。旧 Core 没有就用 text
// from：这条来自读到的哪类数据（「短信」「Chrome 浏览记录」「文件」…，Core source.from），有就在日期前写「来自 X」
// hypothesis：只有一处来源、还没被印证的推断；evidence：印证它的材料有几份（旧 Core 没有 → null，不写）；images：这条是从哪几张截图 / 照片读出来的
data class MemImage(val id: String, val at: Long?, val shot: Boolean, val available: Boolean)
data class MemClaim(val id: String, val sec: String, val text: String, val quote: String, val at: Long?, val until: Long?, val display: String = text, val from: String = "",
    val hypothesis: Boolean = false, val evidence: Int? = null, val images: List<MemImage> = emptyList(), val source: String = "",
    // 边界：display 是不露细节的一句或用户起的短标签（label），原文在 detail，点开才显示；旧 Core 没有 detail（null）
    val detail: String? = null, val label: String = "",
    // pending：只在聊天截图里看到、还没有别的来源印证（标「待印证」；旧 Core 没有 → false）
    val pending: Boolean = false)
/** 记忆的一条变化（memory.page changes）：action = corroborated / promoted / demoted / stale / superseded / expired / extended / merged */
data class MemChange(val at: Long?, val action: String, val display: String, val reason: String, val claimId: String)
/** 画像的一句和它依据的条目 */
data class MemSentence(val text: String, val claims: List<String>)
/** 画像的一个主题（在做的事、常联系的人…，Core page.portrait_themes）和它下面的句子 */
data class MemTheme(val key: String, val label: String, val sentences: List<MemSentence>)
/** 一节里同一个材料来源的多条（屏幕记录一天好几条这类）：latest 是最新那条的句子，claims 按新到旧 */
data class MemGroup(val key: String, val from: String, val count: Int, val latest: String, val at: Long?, val claims: List<String>)
/** 一节怎么排：单条，或收成一行的一组 */
sealed interface MemRow {
    data class Item(val c: MemClaim) : MemRow
    data class Group(val g: MemGroup, val items: List<MemClaim>) : MemRow
}
/** themes 非空时 sentences 是各主题的句子按顺序连起来（点一句按这个编号）；groups：节 key → 这一节的组 */
data class MemPageData(val portrait: String, val portraitAt: Long?, val sections: List<Pair<String, List<MemClaim>>>,
    val changes: List<MemChange> = emptyList(), val sentences: List<MemSentence> = emptyList(),
    val themes: List<MemTheme> = emptyList(), val groups: Map<String, List<MemGroup>> = emptyMap(),
    // 按需取（memory.page）：sections 只有已经取到的节；totals 是每节总条数（没取的节也有）；nexts 是每节下一页的游标（没有下一页没有这一项）
    val totals: Map<String, Int> = emptyMap(), val nexts: Map<String, String> = emptyMap(), val count: Int = 0)
/** 「我了解的你」的一张卡：label 是主题名（没有主题时为空），text 是那几句话连起来，claims 是这张卡依据的、还在页面上的条目 */
data class MemPortraitCard(val key: String, val label: String, val text: String, val claims: List<String>)
/** 条目下面「来自截图 · 日期」那一行：res = 来自截图 / 来自照片，at = 最近一张的时间，open = 原图还点得开的那几张 */
data class MemImageLine(val res: Int, val at: Long?, val open: List<String>)

/** 出处（memory.page 的 source.kind，同 web Memory.tsx sourceLabel）：放在日期那一行最前面；外部资料有 from 时写「来自 X」；空串 / 不认识的不写 */
internal fun memSourceRes(kind: String?): Int? = when (kind) {
    "user" -> R.string.mp_src_user; "tool" -> R.string.mp_src_tool; "external" -> R.string.mp_src_external
    "self" -> R.string.mp_src_self; "model" -> R.string.mp_src_model; else -> null
}

object MemLogic {
    /** 「记忆最近的变化」默认显示几条 */
    const val CHANGES_SHOWN = 3

    fun claim(it: JsonObject, sec: String): MemClaim {
        val text = it.str("text") ?: ""
        val src = it.obj("source")
        return MemClaim(it.str("claim_id") ?: "", sec, text, it.str("quote") ?: "", it.long("at"), it.long("valid_until"), it.str("display")?.takeIf { d -> d.isNotBlank() } ?: text,
            src?.str("from") ?: "", it.bool("hypothesis") == true, it.long("evidence")?.toInt(),
            src?.objs("images").orEmpty().mapNotNull { x -> x.str("id")?.takeIf(String::isNotBlank)?.let { id -> MemImage(id, x.long("at"), x.bool("shot") == true, x.bool("available") == true) } }, src?.str("kind") ?: "",
            it.str("detail"), it.str("label") ?: "", it.bool("pending") == true)
    }
    private fun ids(a: List<kotlinx.serialization.json.JsonElement>) = a.mapNotNull { c -> (c as? kotlinx.serialization.json.JsonPrimitive)?.content?.takeIf(String::isNotBlank) }
    private fun sentences(xs: List<JsonObject>) = xs.mapNotNull { x -> x.str("text")?.takeIf(String::isNotBlank)?.let { t -> MemSentence(t, ids(x.arr("claims"))) } }
    fun page(r: JsonObject): MemPageData {
        val p = r.obj("portrait")
        val themes = p?.objs("themes").orEmpty().mapNotNull { x ->
            val ss = sentences(x.objs("sentences"))
            x.str("key")?.takeIf { ss.isNotEmpty() }?.let { MemTheme(it, x.str("label") ?: "", ss) }
        }
        val secs = r.objs("sections")
        return MemPageData(p?.str("text") ?: "", p?.long("updated_at"),
            secs.map { x -> val k = x.str("key") ?: "fact"; k to x.objs("items").map { claim(it, k) } },
            r.objs("changes").mapNotNull { x -> x.str("display")?.trim()?.takeIf(String::isNotEmpty)?.let { MemChange(x.long("at"), x.str("action") ?: "", it, x.str("reason")?.trim().orEmpty(), x.str("claim_id") ?: "") } },
            if (themes.isNotEmpty()) themes.flatMap { it.sentences } else sentences(p?.objs("sentences").orEmpty()),
            themes,
            secs.associate { x -> (x.str("key") ?: "fact") to groupsOf(x) },
            totals = r.obj("totals")?.let { t -> t.entries.mapNotNull { (k, v) -> (v as? kotlinx.serialization.json.JsonPrimitive)?.longOrNull?.let { k to it.toInt() } }.toMap() }.orEmpty(),
            nexts = secs.mapNotNull { x -> x.str("next_cursor")?.let { (x.str("key") ?: "fact") to it } }.toMap(),
            count = r.long("count")?.toInt() ?: secs.sumOf { it.objs("items").size })
    }
    private fun groupsOf(x: JsonObject): List<MemGroup> = x.objs("groups").mapNotNull { g ->
        val cs = ids(g.arr("claims"))
        g.str("key")?.takeIf { cs.isNotEmpty() }?.let { MemGroup(it, g.str("from") ?: "", g.long("count")?.toInt() ?: cs.size, g.str("latest") ?: "", g.long("at"), cs) }
    }

    // ---- 按需取（Core memory.page 的 sections / limit / cursor）：首屏一个请求，其余节展开时再取，「更多」翻下一页；对应 web lib/memoryPaging.ts
    const val PAGE = 50
    const val PAGE_MAX = 500
    val SECS = listOf("recent", "preference", "fact", "ongoing", "boundary")
    /** 首屏：画像 + 第一节 + 变化 / 撤回 / 未收录行；limit 是第一节要取的条数（刷新时按已经翻到的条数取） */
    fun firstParams(limit: Int = PAGE): JsonObject = buildJsonObject {
        put("sections", kotlinx.serialization.json.JsonArray(listOf("portrait", SECS[0], "changes", "retracted", "unclaimed").map { kotlinx.serialization.json.JsonPrimitive(it) }))
        put("limit", limit.coerceIn(PAGE, PAGE_MAX))
    }
    /** 取一节：cursor 是上一页的 next_cursor；一次只翻一节 */
    fun sectionParams(key: String, cursor: String? = null, limit: Int = PAGE): JsonObject = buildJsonObject {
        put("sections", kotlinx.serialization.json.JsonArray(listOf(kotlinx.serialization.json.JsonPrimitive(key))))
        put("limit", limit.coerceIn(PAGE, PAGE_MAX))
        if (cursor != null) put("cursor", cursor)
    }
    /** 把 key 这一节的返回并进页面数据：append = 翻下一页（接在后面），否则整节换成这一页。
     *  翻页时同一个组可能被切在两页里（屏幕记录一天好几条这类）：组按 `key` 合并成一条（claims 取并集、count 取大、latest 用新到的），
     *  否则 `sectionRows` 会把同一组的几页当成两个组各画一行（B03-003 / A20-001）。 */
    fun withSection(d: MemPageData, key: String, r: JsonObject, append: Boolean): MemPageData {
        val x = r.objs("sections").firstOrNull { it.str("key") == key } ?: return d
        val items = x.objs("items").map { claim(it, key) }
        val have = d.sections.firstOrNull { it.first == key }?.second.orEmpty()
        val merged = if (append) have + items else items
        val groups = if (append) mergeGroups(d.groups[key].orEmpty(), groupsOf(x)) else groupsOf(x)
        val loaded = d.sections.toMap().toMutableMap().also { it[key] = merged }
        val nexts = d.nexts.toMutableMap().also { m -> x.str("next_cursor")?.let { m[key] = it } ?: m.remove(key) }
        return d.copy(sections = SECS.filter { it in loaded }.map { it to loaded.getValue(it) }, groups = d.groups + (key to groups), nexts = nexts,
            totals = d.totals + (key to (x.long("total")?.toInt() ?: merged.size)))
    }
    /** 两页的组接起来：同一个 key 只留一条（claims 并集、count 取大、latest 用后到的、at 取新） */
    fun mergeGroups(a: List<MemGroup>, b: List<MemGroup>): List<MemGroup> {
        if (b.isEmpty()) return a
        val byKey = a.associateBy { it.key }.toMutableMap()
        for (g in b) {
            val old = byKey[g.key]
            byKey[g.key] = if (old == null) g else MemGroup(g.key, g.from.ifBlank { old.from }, maxOf(old.count, g.count), g.latest.ifBlank { old.latest },
                listOfNotNull(old.at, g.at).maxOrNull(), (old.claims + g.claims).distinct())
        }
        return a.map { byKey.getValue(it.key) } + b.map { it.key }.distinct().filter { k -> a.none { it.key == k } }.mapNotNull { byKey[it] }
    }
    /** 一节取满一页（limit 一次最多 PAGE_MAX = 500 条）说明后面还有：接着按 next_cursor 取到底，
     *  刷新后不能只剩前 500 条（B03-003 / A20-001）。没取满一页的说明这一节已经取全了，不多发请求。 */
    suspend fun fill(request: suspend (String, JsonObject) -> JsonObject, d0: MemPageData, key: String): MemPageData {
        var d = d0
        while ((d.sections.firstOrNull { it.first == key }?.second?.size ?: 0) >= PAGE_MAX) {
            val cur = d.nexts[key] ?: break
            val next = more(request, d, key, PAGE_MAX)
            d = next
            if (next.nexts[key] == cur) break // Core 回了同一页（游标没前进）：停下来，别原地转圈
        }
        return d
    }
    /** 首屏（或刷新）：一个请求取画像 + 第一节 + 变化 / 撤回 / 未收录行；刷新时已经展开过的其他节再各取回来（只重拉取过的节）。
     *  一节超过一页时（取满 500 条）剩下的照着 next_cursor 接着取完（B03-003 / A20-001）。 */
    suspend fun load(request: suspend (String, JsonObject) -> JsonObject, have: MemPageData?): MemPageData {
        var d = fill(request, page(request("memory.page", firstParams(have?.sections?.firstOrNull { it.first == SECS[0] }?.second?.size ?: PAGE))), SECS[0])
        for ((k, xs) in have?.sections.orEmpty()) if (k != SECS[0]) d = fill(request, withSection(d, k, request("memory.page", sectionParams(k, null, xs.size)), false), k)
        return d
    }
    /** 这一节还没取过就取第一页 */
    suspend fun ensure(request: suspend (String, JsonObject) -> JsonObject, d: MemPageData, key: String): MemPageData =
        if (d.sections.any { it.first == key }) d else withSection(d, key, request("memory.page", sectionParams(key)), false)
    /** 这一节再取下一页（没有下一页原样返回）；limit 给 fill 一次多取几条用 */
    suspend fun more(request: suspend (String, JsonObject) -> JsonObject, d: MemPageData, key: String, limit: Int = PAGE): MemPageData {
        val cur = d.nexts[key] ?: return d
        return withSection(d, key, request("memory.page", sectionParams(key, cur, limit)), true)
    }
    /** 全部节翻到底（搜索时要在所有条目里找） */
    suspend fun everything(request: suspend (String, JsonObject) -> JsonObject, d0: MemPageData, onStep: (MemPageData) -> Unit = {}): MemPageData {
        var d = d0
        for (k in SECS) {
            if ((d.totals[k] ?: 0) == 0) continue
            d = ensure(request, d, k); onStep(d)
            while (d.nexts[k] != null) { val n = d.nexts[k]; d = more(request, d, k); onStep(d); if (d.nexts[k] == n) break }
        }
        return d
    }
    /** 要定位的条目还没取到：各节依次取第一页，还没有就一节节翻页，找到为止 */
    suspend fun withClaims(request: suspend (String, JsonObject) -> JsonObject, d0: MemPageData, ids: List<String>, onStep: (MemPageData) -> Unit = {}): MemPageData {
        var d = d0
        fun has() = ids.all { id -> d.sections.any { s -> s.second.any { it.id == id } } }
        for (k in SECS) {
            if (has()) break
            if ((d.totals[k] ?: 0) == 0) continue
            d = ensure(request, d, k); onStep(d)
            while (!has() && d.nexts[k] != null) { val n = d.nexts[k]; d = more(request, d, k); onStep(d); if (d.nexts[k] == n) break }
        }
        return d
    }
    /** 一节怎么排（同 web lib/memoryPage sectionRows）：成组的收成一行，放在组里最新那条的位置；组里只剩一条照单条；旧 Core 没有 groups 全是单条 */
    fun sectionRows(items: List<MemClaim>, groups: List<MemGroup>): List<MemRow> {
        // 跨页的同一个组先按 key 合成一条（旧 Core / 别处来的数据可能带着同 key 的两份）：不然同一组会画两行
        val of = mergeGroups(emptyList(), groups).flatMap { g -> g.claims.map { it to g } }.toMap()
        val placed = mutableSetOf<String>()
        val out = mutableListOf<MemRow>()
        for (c in items) {
            val g = of[c.id]
            if (g == null) { out += MemRow.Item(c); continue }
            if (!placed.add(g.key)) continue
            val members = items.filter { of[it.id] == g }
            out += if (members.size > 1) MemRow.Group(g, members) else MemRow.Item(c)
        }
        return out
    }
    /** 一节收起时标题下面那一行：前两行的句子（组按最新那句） */
    fun sectionPreview(rows: List<MemRow>, sep: String): String =
        rows.take(2).joinToString(sep) { when (it) { is MemRow.Group -> it.g.latest; is MemRow.Item -> it.c.display } }
    /** 推断旁边写在几个地方看到过：一处 /「好几个地方」（不写份数）；字段没有（或不是正数）不写 */
    fun evidenceRes(n: Int?): Int? = when { n == null || n < 1 -> null; n == 1 -> R.string.mp_evidence_one; else -> R.string.mp_evidence_n_fmt }
    /** 来自图片的条目：第一张是截图写「来自截图」，否则「来自照片」；没有图 → null */
    fun imageLine(images: List<MemImage>): MemImageLine? {
        val first = images.firstOrNull() ?: return null
        return MemImageLine(if (first.shot) R.string.mp_from_shot else R.string.mp_from_photo, images.mapNotNull { it.at }.maxOrNull(), images.filter { it.available }.map { it.id })
    }
    /** 原图地址（相对 Core）：GET /v1/ingest/image/{观察 id} */
    fun imagePath(id: String): String = "/v1/ingest/image/" + java.net.URLEncoder.encode(id, "UTF-8").replace("+", "%20")
    /** 变化的动作文案；不认识的动作 → null（那一行只写内容） */
    fun changeRes(action: String): Int? = when (action) {
        "corroborated" -> R.string.mp_chg_corroborated; "promoted" -> R.string.mp_chg_promoted; "demoted" -> R.string.mp_chg_demoted; "stale" -> R.string.mp_chg_stale
        "superseded" -> R.string.mp_chg_superseded; "expired" -> R.string.mp_chg_expired; "extended" -> R.string.mp_chg_extended; "merged" -> R.string.mp_chg_merged
        else -> null
    }
    /** 画像按句拼回一段：上一句以英文字母、数字或半角标点结尾时中间补一个空格，中文句子直接相连 */
    fun sentenceSep(prev: String): String = if (prev.lastOrNull()?.let { it.code < 0x80 && !it.isWhitespace() } == true) " " else ""
    /** 句子连起来（同 web lib/memoryPage joinSentences）：空的跳过，句间按 sentenceSep 补空格 */
    fun joinSentences(texts: List<String>): String {
        val sb = StringBuilder()
        for (raw in texts) { val t = raw.trim(); if (t.isEmpty()) continue; if (sb.isNotEmpty()) sb.append(sentenceSep(sb.toString())); sb.append(t) }
        return sb.toString()
    }
    /** 「我了解的你」分成几张卡（同 web portraitCards）：Core 按主题分好了就一个主题一张；只有按句或整段（旧 Core）时合成一张不带主题名的卡；还没写过返回空。
     *  known 是页面上现有条目的 id：已经删掉的条目不算依据 */
    fun portraitCards(d: MemPageData, known: Set<String>): List<MemPortraitCard> {
        fun ids(xs: List<MemSentence>) = xs.flatMap { it.claims }.distinct().filter { it in known }
        if (d.themes.isNotEmpty()) return d.themes.map { MemPortraitCard(it.key, it.label, joinSentences(it.sentences.map { x -> x.text }), ids(it.sentences)) }.filter { it.text.isNotEmpty() }
        val text = if (d.sentences.isNotEmpty()) joinSentences(d.sentences.map { it.text }) else d.portrait.trim()
        return if (text.isEmpty()) emptyList() else listOf(MemPortraitCard("all", "", text, ids(d.sentences)))
    }
    /** 「记忆最近的变化」一行下面的小字：动作 · 日期 · 原因，空的不占位（不认识的动作不写） */
    fun changeSub(action: String?, day: String, reason: String): String = listOf(action.orEmpty(), day, reason).map { it.trim() }.filter { it.isNotEmpty() }.joinToString(" · ")
}
private fun memRequest(g: dev.yoli.pam.Graph): suspend (String, JsonObject) -> JsonObject = { m, p -> g.client.request(m, p) }
private fun secTitle(k: String) = tr(when (k) {
    "recent" -> R.string.mp_sec_recent; "preference" -> R.string.mp_sec_preference; "ongoing" -> R.string.mp_sec_ongoing
    "boundary" -> R.string.mp_sec_boundary; else -> R.string.mp_sec_fact
})
private fun mday(ms: Long?): String {
    if (ms == null) return ""
    val loc = dev.yoli.pam.L.locale()
    return java.time.Instant.ofEpochMilli(ms).atZone(java.time.ZoneId.systemDefault())
        .format(java.time.format.DateTimeFormatter.ofPattern(if (loc.language == "zh") "M月d日" else "MMM d", loc))
}

/** 全文编辑页能打开的文件：key → Core name、标题 */
enum class MemFile(val core: String, val title: Int, val placeholder: Int?) {
    User("USER", R.string.mem_about, R.string.mem_ph_user), Memory("MEMORY", R.string.mem_long_term, R.string.mem_ph_memory),
    Soul("SOUL", R.string.mem_soul, null), Identity("IDENTITY", R.string.mem_identity, null),
    Agents("AGENTS", R.string.mf_agents, null), Tools("TOOLS", R.string.mf_tools, null),
}

data class MemSnap(val content: String, val hash: String, val updatedAt: Long?)
/** memory.list 的一条长期记忆：raw 是删除时交回 Core 的原文；orphan = 没被任何记忆条目收录（text 已是 Core 给的显示文字） */
data class MemEntry(val line: Int, val raw: String, val text: String, val section: String, val orphan: Boolean)
/** memory.list：profile 是「关于你」正文（Core 拆好的）；entries 是 MEMORY.md 的条目；hash 是这版 MEMORY.md，删一行时当 base_hash */
data class MemListData(val hash: String, val profile: String, val entries: List<MemEntry>, val about: MemAbout = MemAbout())
/** memory.list.about：AI 每天写的一段（和手写的 profile 分开）；auto=false 是他清除过 / 关了自动整理 */
data class MemAbout(val text: String = "", val updatedAt: Long? = null, val auto: Boolean = true)

/** 文本处理：编辑页拆头部、搜索匹配。「关于你」正文和长期记忆条目由 Core 的 memory.list 给，端上不拆 markdown */
object MemText {
    private fun templateNote(s: String) = Regex("^[（(][^）)]*[）)]$").matches(s.trim())
    /** 编辑页：开头的 --- frontmatter ---（性格旋钮数字）、第一行 # 标题、紧跟的 <!-- 说明 -->（写给助理的，含文件名）不进输入框，保存时原样补回（与 web 同规则） */
    private val headRe = Regex("^(\\s*---\\n[\\s\\S]*?\\n---[ \\t]*\\n)?(\\s*#\\s[^\\n]*\\n?)?((?:\\s*<!--[\\s\\S]*?-->)*)([\\s\\S]*)$")
    fun split(text: String): Pair<String, String> {
        val g = headRe.find(text)?.groupValues ?: return "" to text
        val raw = g[1] + g[2] + g[3]
        val head = if (raw.isEmpty()) "" else raw.trimEnd() + "\n"
        val body = g[4].trimStart('\n')
        return head to (if (templateNote(body)) "" else body)
    }
    private fun norm(s: String) = java.text.Normalizer.normalize(s, java.text.Normalizer.Form.NFKC).lowercase()
    fun matcher(q: String): (String) -> Boolean { val w = norm(q).split(Regex("\\s+")).filter { it.isNotEmpty() }; return { s -> val n = norm(s); w.all { n.contains(it) } } }
}

private fun JsonObject.snap() = MemSnap(str("content") ?: "", str("hash") ?: "", this["updated_at"]?.jsonPrimitive?.longOrNull)
/** memory.list 的 about 字段（老 Core 没有 → 空且 auto 开着，只显示手写段） */
internal fun parseAbout(a: JsonObject?): MemAbout =
    if (a == null) MemAbout() else MemAbout(a.str("text") ?: "", a["updated_at"]?.jsonPrimitive?.longOrNull, a["auto"]?.jsonPrimitive?.booleanOrNull != false)
private suspend fun getList(g: dev.yoli.pam.Graph): MemListData {
    val r = g.client.request("memory.list", buildJsonObject { })
    val entries = r["entries"]?.jsonArray?.map { it.jsonObject }.orEmpty().map { e ->
        MemEntry(e["line"]?.jsonPrimitive?.intOrNull ?: 0, e.str("raw") ?: "", e.str("text") ?: "", e.str("section") ?: "", e["orphan"]?.jsonPrimitive?.booleanOrNull == true)
    }
    return MemListData(r.str("hash") ?: "", r["profile"]?.jsonObject?.str("text") ?: "", entries, parseAbout(r["about"]?.jsonObject))
}
private suspend fun getFile(g: dev.yoli.pam.Graph, name: String) = g.client.request("memory.files.get", buildJsonObject { put("name", name) }).snap()

@Composable
private fun LinkText(text: String, enabled: Boolean = true, selected: Boolean = false, onClick: () -> Unit) {
    Text(text, style = MuseType.body.copy(fontWeight = androidx.compose.ui.text.font.FontWeight.Medium, textDecoration = if (selected) androidx.compose.ui.text.style.TextDecoration.Underline else null),
        color = if (enabled) Muse.accent else Muse.textTertiary,
        modifier = Modifier.clip(RoundedCornerShape(8.dp)).clickable(enabled = enabled, role = Role.Button, onClick = onClick).padding(horizontal = 6.dp, vertical = 10.dp))
}
/** 待删的一条：file = MEMORY；claimId 不为空时按条目删（memory.forget{claim_id}） */
data class Forget(val file: String, val line: Int, val text: String, val hash: String, val claimId: String? = null)

/** 删除确认 → memory.forget；对不上时提示刚被改过并刷新 */
@Composable
private fun ForgetDialog(p: Forget?, onClose: () -> Unit, after: () -> Unit) {
    if (p == null) return
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var busy by remember { mutableStateOf(false) }
    AlertDialog(
        onDismissRequest = { if (!busy) onClose() },
        title = { Text(tr(R.string.mem_delete_title), style = MuseType.cardTitle) },
        text = { Text(tr(R.string.mem_delete_body), style = MuseType.body, color = Muse.textSecondary) },
        confirmButton = {
            TextButton({
                busy = true
                scope.launch {
                    try {
                        g.client.request("memory.forget", buildJsonObject {
                            if (p.claimId != null) put("claim_id", p.claimId) else { put("file", p.file); put("line", p.line); put("text", p.text); put("base_hash", p.hash) }
                        })
                        snack.show(tr(R.string.mem_deleted))
                    } catch (e: CancellationException) { throw e } catch (e: Exception) {
                        snack.show(tr(if ((e as? RpcException)?.code == "conflict") R.string.mem_delete_conflict else R.string.mem_delete_failed))
                    }
                    busy = false; onClose(); after()
                }
            }, enabled = !busy) { Text(tr(R.string.delete), color = Muse.destructive) }
        },
        dismissButton = { TextButton(onClose, enabled = !busy) { Text(tr(R.string.cancel), color = Muse.text) } },
        containerColor = Muse.surface,
    )
}

@Composable
private fun EntryRow(text: String, tag: String? = null, sub: String? = null, onDelete: () -> Unit) {
    Row(Modifier.fillMaxWidth().heightIn(min = 48.dp).padding(start = 16.dp, top = 10.dp, bottom = 10.dp, end = 4.dp), verticalAlignment = Alignment.Top) {
        Column(Modifier.weight(1f)) {
            if (tag != null) Text(tag, style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(bottom = 2.dp))
            Text(text, style = MuseType.body)
            if (sub != null) Text(sub, style = MuseType.caption)
        }
        Box {
            var open by remember { mutableStateOf(false) }
            Box(Modifier.size(44.dp).clip(CircleShape).clickable(role = Role.Button, onClickLabel = tr(R.string.more)) { open = true }, contentAlignment = Alignment.Center) {
                Icon(FamiliarIcons.more, tr(R.string.more), Modifier.size(18.dp), tint = Muse.textSecondary)
            }
            DropdownMenu(open, { open = false }, containerColor = Muse.elevated, shape = RoundedCornerShape(16.dp)) {
                DropdownMenuItem({ Text(tr(R.string.delete), style = MuseType.body, color = Muse.destructive) }, { open = false; onDelete() })
            }
        }
    }
}

@Composable
private fun Rows(content: List<@Composable () -> Unit>) {
    MuseCard(padding = PaddingValues(0.dp)) {
        content.forEachIndexed { i, c -> if (i > 0) HorizontalDivider(color = Muse.divider, modifier = Modifier.padding(start = 16.dp)); c() }
    }
}

@Composable
private fun NavLine(title: String, icon: androidx.compose.ui.graphics.vector.ImageVector, onClick: () -> Unit) {
    Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).clickable(role = Role.Button, onClick = onClick).padding(horizontal = 16.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
        Icon(icon, null, Modifier.size(20.dp), tint = Muse.textSecondary)
        Text(title, style = MuseType.list, modifier = Modifier.weight(1f).padding(start = 12.dp))
        Icon(FamiliarIcons.chev, null, Modifier.size(20.dp), tint = Muse.textTertiary)
    }
}

@Composable
private fun Section(text: String, right: (@Composable () -> Unit)? = null) {
    // 分区标题用组标题一档（同动态页的日期组标题），和下面的卡片左缘对齐
    Row(Modifier.fillMaxWidth().heightIn(min = 36.dp).padding(top = 16.dp, bottom = 6.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(text, style = MuseType.groupTitle, modifier = Modifier.weight(1f).semantics { heading() })
        right?.invoke()
    }
}

@Composable
private fun Muted(text: String) = Text(text, style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.padding(vertical = 8.dp))

@Composable
private fun Failed(retry: () -> Unit) = ErrorState("", retry)  // 共用错误态（E20），与 web ErrorState 同文案

@Composable
private fun Skel() = MuseCard(padding = PaddingValues(0.dp)) {
    listOf(180, 120, 150).forEach { w -> Box(Modifier.padding(16.dp).size(width = w.dp, height = 12.dp).clip(RoundedCornerShape(6.dp)).background(Muse.skeleton)) }
}

/** 记忆页首页。onAsk：「你记得我什么？」，由外壳切到主要聊天发出（正在回复时预填输入框） */
@OptIn(ExperimentalFoundationApi::class)
@Composable
fun MemoryHomeScreen(initial: String = "", onBack: () -> Unit, onOpenFile: (MemFile) -> Unit, onAsk: (String) -> Unit, onOpenPerson: (RosterRow, String) -> Unit = { _, _ -> }) {
    val g = LocalGraph.current
    val mem = rememberLoader { getList(g) }  // 「关于你」正文和长期记忆条目（Core 拆好的）
    val req = remember(g) { memRequest(g) }
    val have = remember { arrayOfNulls<MemPageData>(1) } // 现在页面上有的（刷新时按它重拉已经取过的节）
    var loadGen by remember { mutableStateOf(0) } // 重拉过几次（展开 / 翻页补进来的数据不算，不清掉高亮）
    val page = rememberLoader { MemLogic.load(req, have[0]).also { have[0] = it; loadGen++ } }  // 首屏只发一个 memory.page：画像 + 第一节
    val companionOn = LocalModules.current.isOn("companion") // 陪伴与成长模块关着：不显示「最近的变化」（docs/design/modules.md）
    val peopleOn = LocalModules.current.isOn("relationships") // 人物关系模块关着：不拉、不显示人物（docs/design/modules.md）
    var q by rememberSaveable { mutableStateOf(initial) }
    var peopleQ by remember { mutableStateOf(initial.trim()) }
    LaunchedEffect(q) { if (q.isNotEmpty()) delay(250); peopleQ = q.trim() }  // 人和圈子由 Core 搜（名单不整份取回来）：输入停下来一会儿再问
    val people = rememberLoader(peopleOn, peopleQ) { if (peopleOn) findPeople(g, peopleQ) else emptyList() }
    ReloadOn(people, "people.updated")
    var pending by remember { mutableStateOf<Forget?>(null) }
    ReloadOn(mem, UPDATED); ReloadOn(page, PAGE_UPDATED, UPDATED)
    val claims = page.data?.sections?.flatMap { it.second } ?: emptyList()
    val useClaims = (page.data?.count ?: 0) > 0 // 有 claims 就按五节列；老工作区还没有 claims 时退回 MEMORY.md 按行
    var editing by remember { mutableStateOf<MemClaim?>(null) }
    var naming by remember { mutableStateOf<MemClaim?>(null) }  // 正在给边界起短标签
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val mute = { c: MemClaim ->
        scope.launch {
            try { g.client.request("memory.claims.mute", buildJsonObject { put("claim_id", c.id) }); snack.show(tr(R.string.mp_muted)) }
            catch (e: CancellationException) { throw e } catch (e: Exception) { snack.show(tr(R.string.mem_save_failed)) }
            page.reload(); mem.reload()
        }; Unit
    }
    // 不用记着了：这件事了结了（Core memory.claims.close：正文留着、不进「不再记」，以后再说起照常能记）
    val close = { c: MemClaim ->
        scope.launch {
            try { g.client.request("memory.claims.close", buildJsonObject { put("claim_id", c.id) }); snack.show(tr(R.string.mp_closed)) }
            catch (e: CancellationException) { throw e } catch (e: Exception) { snack.show(tr(R.string.mem_save_failed)) }
            page.reload(); mem.reload()
        }; Unit
    }
    val delClaim = { c: MemClaim -> pending = Forget("", 0, c.text, "", claimId = c.id) }
    // 确认一条推断：成功后重拉（这条换成用户确认过的新条目）
    var confirming by remember { mutableStateOf<String?>(null) }
    val confirm = { c: MemClaim ->
        if (confirming == null) {
            confirming = c.id
            scope.launch {
                try { g.client.request("memory.claims.confirm", buildJsonObject { put("claim_id", c.id) }); snack.show(tr(R.string.mp_confirmed)) }
                catch (e: CancellationException) { throw e } catch (e: Exception) { snack.show(tr(R.string.mem_save_failed)) }
                confirming = null; page.reload(); mem.reload()
            }
        }; Unit
    }
    // 高亮并滚到条目：画像点一句（一直亮到再点一下或换一句）、变化记录点一行（亮 2.5 秒）
    var hl by remember { mutableStateOf(emptySet<String>()) }
    var sentence by remember { mutableStateOf(-1) }
    val bring = remember { mutableMapOf<String, BringIntoViewRequester>() }
    fun setPage(d: MemPageData) { have[0] = d; page.data = d }
    fun loadClaims(action: suspend () -> Unit) {
        scope.launch {
            try { action() }
            catch (e: CancellationException) { throw e }
            catch (e: Exception) { snack.show(userMessage(e)) }
        }
    }
    val locate: suspend (List<String>) -> Boolean = { ids ->
        // 条目在还没取的节（或还没翻到的页）里：先取到再定位
        page.data?.let { d0 -> setPage(MemLogic.withClaims(req, d0, ids, ::setPage)) }
        val first = page.data?.sections?.flatMap { it.second }?.firstOrNull { it.id in ids }
        // 条目可能在收起的节 / 组里：先高亮（那一节跟着展开），等一帧排好版再滚
        if (first != null) { hl = ids.toSet(); androidx.compose.runtime.withFrameNanos { }; androidx.compose.runtime.withFrameNanos { }; bring[first.id]?.bringIntoView() }
        first != null
    }
    var fetchingClaims by remember { mutableStateOf(false) }
    var fetchFailed by remember { mutableStateOf(false) }
    LaunchedEffect(q.isNotBlank(), loadGen) {
        fetchFailed = false
        val d0 = page.data ?: return@LaunchedEffect
        if (q.isBlank()) return@LaunchedEffect
        fetchingClaims = true
        try { setPage(MemLogic.everything(req, d0, ::setPage)) }
        catch (e: CancellationException) { throw e }
        catch (_: Exception) { fetchFailed = true }
        finally { fetchingClaims = false }
    }
    LaunchedEffect(loadGen) { sentence = -1; hl = emptySet() }
    LaunchedEffect(hl, sentence) { if (hl.isNotEmpty() && sentence < 0) { kotlinx.coroutines.delay(2500); hl = emptySet() } }
    var viewing by remember { mutableStateOf<List<String>?>(null) } // 正在看的原图（观察 id）
    val claimRow = { c: MemClaim -> @Composable {
        ClaimRow(c, onEdit = { editing = c }, onMute = { mute(c) }, onClose = { close(c) }, onDelete = { delClaim(c) }, onName = { naming = c }, highlighted = c.id in hl, bring = bring.getOrPut(c.id) { BringIntoViewRequester() },
            confirming = confirming == c.id, onConfirm = { confirm(c) }, onImages = { viewing = it })
    } }
    val list = remember(mem.data) { mem.data?.entries?.filter { it.orphan }.orEmpty() }  // 没被任何记忆条目收录的行
    val scroll = rememberScrollState()
    val searching = q.isNotBlank()
    LaunchedEffect(searching) { if (!searching) scroll.scrollTo(0) }
    val delMem = { e: MemEntry -> mem.data?.let { pending = Forget("MEMORY", e.line, e.raw, it.hash) }; Unit }
    Column(Modifier.fillMaxSize().background(Muse.bg).imePadding()) {
        SubHead(tr(R.string.mem_title), onBack)
        // 整页失败：提到滚动容器外，在剩余高度里居中
        if (mem.data == null && mem.error != null) Box(Modifier.weight(1f).fillMaxWidth()) {
            Failed { mem.reload(); page.reload(); people.reload() }
        } else Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.TopCenter) {
            Column(Modifier.widthIn(max = MuseType.CONTENT_MAX_DP.dp).fillMaxSize().verticalScroll(scroll).padding(horizontal = MuseSpacing.xl, vertical = 4.dp)) {
                FamiliarSearchField(q, { q = it }, tr(R.string.mem_search), Modifier.padding(vertical = 8.dp), tr(R.string.mem_clear))
                when {
                    searching -> {
                        val hit = MemText.matcher(q)
                        val mh = if (useClaims) emptyList() else list.filter { hit(it.text) }
                        val ch = claims.filter { hit(it.text + "\n" + it.display + "\n" + it.quote) }
                        val waiting = peopleOn && (peopleQ != q.trim() || people.loading || people.dataKeys != listOf(peopleOn, peopleQ))
                        val ph = if (!peopleOn || waiting) emptyList() else people.data.orEmpty()
                        when {
                            fetchFailed || page.error != null || (peopleOn && people.error != null && !people.loading) ->
                                Pill(tr(R.string.retry), { page.reload(); people.reload() }, compact = true)
                            waiting || fetchingClaims || page.loading || mem.loading -> Muted(tr(R.string.loading))
                            mh.isEmpty() && ch.isEmpty() && ph.isEmpty() -> Muted(tr(R.string.mem_no_match))
                        }
                        if (ch.isNotEmpty()) { Section(tr(R.string.mem_long_term)); Rows(ch.map(claimRow)) }
                        if (mh.isNotEmpty()) { Section(tr(R.string.mem_long_term)); Rows(mh.map { e -> { EntryRow(e.text) { delMem(e) } } }) }
                        PeopleHits(ph) { onOpenPerson(it, q) }  // 带着搜索词，返回时搜索结果还在
                    }
                    else -> {
                        // 还有节没取全时，没见到的条目 id 先算在（画像句子、最近的变化据此判断依据还在不在）：点了再取到那一节定位
                        val partial = MemLogic.SECS.any { k -> (page.data?.totals?.get(k) ?: 0) > (page.data?.sections?.firstOrNull { it.first == k }?.second?.size ?: 0) }
                        val known: Set<String> = if (partial) AnyId else claims.map { it.id }.toSet()
                        page.data?.let { d -> MemLogic.portraitCards(d, known) }?.takeIf { it.isNotEmpty() }?.let { cards ->
                            Portrait(cards, page.data?.portraitAt, sentence) { i ->
                                if (i == sentence) { sentence = -1; hl = emptySet() }
                                else loadClaims { if (locate(cards[i].claims)) sentence = i else snack.show(tr(R.string.mp_sentence_none)) }
                            }
                        }
                        ProfileCard(mem, known = claims.size, onEdit = { onOpenFile(MemFile.User) })
                        Pill(tr(R.string.mem_ask), { onAsk(tr(R.string.mem_ask)) }, modifier = Modifier.padding(top = 12.dp), compact = true)
                        Section(tr(R.string.mem_long_term)) { LinkText(tr(R.string.mem_edit)) { onOpenFile(MemFile.Memory) } }
                        when {
                            useClaims -> MuseCard(padding = PaddingValues(0.dp)) {
                                val d = page.data!!
                                MemLogic.SECS.filter { (d.totals[it] ?: 0) > 0 }.forEachIndexed { i, k ->
                                    if (i > 0) HorizontalDivider(color = Muse.divider, modifier = Modifier.padding(start = 16.dp))
                                    val xs = d.sections.firstOrNull { it.first == k }?.second.orEmpty()
                                    ClaimSection(k, MemLogic.sectionRows(xs, d.groups[k].orEmpty()), hl, claimRow, total = d.totals.getValue(k), loaded = xs.size, hasNext = d.nexts[k] != null,
                                        onOpen = { loadClaims { setPage(MemLogic.ensure(req, page.data ?: return@loadClaims, k)) } },
                                        onMore = { loadClaims { setPage(MemLogic.more(req, page.data ?: return@loadClaims, k)) } })
                                }
                            }
                            mem.data == null && mem.loading -> Skel()
                            list.isEmpty() -> Muted(tr(R.string.mem_long_empty))
                            else -> Rows(list.mapIndexed { i, e -> { EntryRow(e.text, tag = e.section.takeIf { it.isNotEmpty() && it != list.getOrNull(i - 1)?.section }) { delMem(e) } } })
                        }
                        page.data?.let { d -> MemChanges(d.changes, known) { sentence = -1; loadClaims { locate(listOf(it)) } } }
                        if (peopleOn) PeopleSection { onOpenPerson(it, "") }
                        Section(tr(R.string.mem_persona))
                        Rows(listOf(
                            { NavLine(tr(R.string.mem_soul), FamiliarIcons.chat) { onOpenFile(MemFile.Soul) } },
                            { NavLine(tr(R.string.mem_identity), FamiliarIcons.assistant) { onOpenFile(MemFile.Identity) } },
                            { NavLine(tr(R.string.mf_agents), FamiliarIcons.list) { onOpenFile(MemFile.Agents) } },
                            { NavLine(tr(R.string.mf_tools), FamiliarIcons.tool) { onOpenFile(MemFile.Tools) } },
                        ))
                        if (companionOn) RecentChanges()
                        BlockedTopics()
                    }
                }
                Spacer(Modifier.size(24.dp))
            }
        }
    }
    ForgetDialog(pending, { pending = null }) { mem.reload(); page.reload() }
    editing?.let { c -> EditClaimDialog(c, { editing = null }) { page.reload(); mem.reload() } }
    naming?.let { c -> NameBoundaryDialog(c, { naming = null }) { page.reload() } }
    viewing?.let { ids -> SourceImagesDialog(ids) { viewing = null } }
}

// ---- 记忆最近的变化（docs/design/portrait.md §D.4，memory.page changes）：一张卡里一行一条——那句话，下面小字写动作、日期和原因（最多两行）；默认 3 条、可展开；那条还在列表里时点一下定位过去
@Composable
private fun MemChanges(list: List<MemChange>, known: Set<String>, onLocate: (String) -> Unit) {
    if (list.isEmpty()) return
    var all by rememberSaveable { mutableStateOf(false) }
    val more = list.size > MemLogic.CHANGES_SHOWN
    MuseCard(Modifier.padding(top = PageCard.GAP), padding = PaddingValues(top = PageCard.PAD_LIST, bottom = if (more) 8.dp else PageCard.PAD_LIST - 10.dp)) {
        Text(tr(R.string.mp_chg_title), style = PageCard.title, modifier = Modifier.padding(horizontal = PageCard.PAD_LIST).padding(bottom = 2.dp).semantics { heading() })
        (if (all) list else list.take(MemLogic.CHANGES_SHOWN)).forEachIndexed { i, x ->
            if (i > 0) HorizontalDivider(color = Muse.divider, modifier = Modifier.padding(horizontal = PageCard.PAD_LIST))
            Column(Modifier.fillMaxWidth().then(if (x.claimId in known) Modifier.clickable { onLocate(x.claimId) } else Modifier).padding(horizontal = PageCard.PAD_LIST, vertical = 10.dp)) {
                Text(x.display, style = MuseType.body, maxLines = 2, overflow = TextOverflow.Ellipsis)
                val sub = MemLogic.changeSub(MemLogic.changeRes(x.action)?.let { tr(it) }, mday(x.at), x.reason)
                if (sub.isNotEmpty()) Text(sub, style = PageCard.sub, maxLines = 2, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(top = 2.dp))
            }
        }
        if (more) Box(Modifier.padding(start = PageCard.PAD_LIST - 6.dp)) { LinkText(tr(if (all) R.string.mem_show_less else R.string.pc_more)) { all = !all } }
    }
}

// ---- 最近的变化（companion/design.md §1.6，Figma persona-undo/Android·*）：照 iOS 设置历史记录行，一行人话 + 日期 · 原话，右侧「撤销」，先确认再 persona.changes.revert；同 web RecentChanges
data class PChange(val id: String, val summary: String, val day: String, val quotes: List<String>, val reverted: Boolean)
private suspend fun getChanges(g: dev.yoli.pam.Graph): List<PChange> =
    g.client.request("persona.changes.list", buildJsonObject { put("limit", 30) }).objs("changes").map { x ->
        PChange(x.str("change_id") ?: "", x.str("summary") ?: "", x.str("day") ?: "",
            x.obj("evidence")?.arr("quotes")?.mapNotNull { (it as? kotlinx.serialization.json.JsonPrimitive)?.content } ?: emptyList(), x.bool("reverted") == true)
    }
private fun changeDay(d: String): String = runCatching {
    val loc = dev.yoli.pam.L.locale()
    java.time.LocalDate.parse(d).format(java.time.format.DateTimeFormatter.ofPattern(if (loc.language == "zh") "M月d日" else "MMM d", loc))
}.getOrDefault(d)

/** 不再记的话题（T-097，原型 R2 72-memory，C28–C33）：在聊天里说「忘掉……」后屏蔽的话题，一行「话题 · 哪天说的」+「解除」；
 *  解除后提示条上能撤销（memory.topics.undo，10 分钟内）；这里只能解除，不能新增。同 web pages/Memory.tsx BlockedTopics */
@Composable
private fun BlockedTopics() {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val l = rememberLoader { ForgetCard.topics(g.client.request("memory.topics.blocked")) }
    ReloadOn(l, PAGE_UPDATED)
    var busy by remember { mutableStateOf<String?>(null) }
    fun undo(label: String) = scope.launch {
        try { l.data = ForgetCard.topics(g.client.request("memory.topics.undo", buildJsonObject { put("label", label) })) }
        catch (e: CancellationException) { throw e } catch (e: Exception) { snack.show(tr(R.string.fg_undo_failed)) }
    }
    fun unblock(label: String) {
        busy = label
        scope.launch {
            try {
                l.data = ForgetCard.topics(g.client.request("memory.topics.unblock", buildJsonObject { put("label", label) }))
                snack.show(tr(R.string.fg_unblocked_fmt, label), action = tr(R.string.undo), long = true) { undo(label) }
            } catch (e: CancellationException) { throw e } catch (e: Exception) { snack.show(tr(R.string.fg_unblock_failed)); l.reload() }
            finally { busy = null }
        }
    }
    Section(tr(R.string.fg_topics_title))
    Text(tr(R.string.fg_topics_note), style = MuseType.caption, modifier = Modifier.padding(bottom = 8.dp))
    val rows = l.data
    when {
        rows == null && l.error != null -> Rows(listOf(@Composable {
            Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).padding(start = 16.dp, end = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(tr(R.string.fg_topics_failed), style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.weight(1f))
                LinkText(tr(R.string.fg_retry)) { l.reload() }
            }
        }))
        rows == null -> Skel()
        rows.isEmpty() -> Muted(tr(R.string.fg_topics_empty))
        else -> {
            Rows(rows.map { x -> @Composable {
                Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).padding(start = 16.dp, end = 10.dp, top = 8.dp, bottom = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                    Text(ForgetCard.topicLine(x).text(), style = MuseType.body, modifier = Modifier.weight(1f))
                    LinkText(tr(if (busy == x.label) R.string.fg_unblocking else R.string.fg_unblock), enabled = busy == null) { unblock(x.label) }
                }
            } })
        }
    }
}

@Composable
private fun RecentChanges() {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val ch = rememberLoader { getChanges(g) }
    ReloadOn(ch, "persona.changes.updated")
    var all by remember { mutableStateOf(false) }
    var ask by remember { mutableStateOf<PChange?>(null) }
    var busy by remember { mutableStateOf(false) }
    if (ch.data == null && ch.error != null) return  // 旧 Core 没有这个方法：不出这一节
    val list = ch.data ?: emptyList()
    val en = dev.yoli.pam.L.locale().language != "zh"
    Section(tr(R.string.pc_title))
    when {
        ch.data == null && ch.loading -> Skel()
        list.isEmpty() -> Muted(tr(R.string.pc_empty))
        else -> {
            val shown = if (all) list else list.take(4)
            Rows(shown.map { x -> @Composable {
                Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).padding(start = 16.dp, end = 10.dp, top = 10.dp, bottom = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text(x.summary, style = MuseType.body, color = if (x.reverted) Muse.textTertiary else Muse.text, maxLines = 2, overflow = TextOverflow.Ellipsis)
                        val q = x.quotes.joinToString(if (en) ", " else "") { "“$it”" }
                        Text(listOf(changeDay(x.day), if (q.isNotEmpty()) tr(R.string.pc_because_fmt, q) else "").filter { it.isNotEmpty() }.joinToString(" · "),
                            style = PageCard.sub, maxLines = 2, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(top = 2.dp))
                    }
                    if (x.reverted) Text(tr(R.string.pc_undone), style = MuseType.body, color = Muse.textTertiary, modifier = Modifier.padding(horizontal = 6.dp))
                    else LinkText(tr(R.string.undo)) { ask = x }
                }
            } } + (if (!all && list.size > 4) listOf(@Composable {
                Box(Modifier.fillMaxWidth().padding(horizontal = 10.dp, vertical = 4.dp)) { LinkText(tr(R.string.pc_more)) { all = true } }
            }) else emptyList()))
        }
    }
    ask?.let { x ->
        AlertDialog(
            onDismissRequest = { if (!busy) ask = null },
            title = { Text(tr(R.string.pc_confirm_title), style = MuseType.cardTitle) },
            text = { Column { Text("“${x.summary}”", style = MuseType.body); Text(tr(R.string.pc_confirm_body), style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.padding(top = 8.dp)) } },
            confirmButton = {
                TextButton({
                    busy = true
                    scope.launch {
                        try { g.client.request("persona.changes.revert", buildJsonObject { put("change_id", x.id) }); snack.show(tr(R.string.pc_undone)) }
                        catch (e: CancellationException) { throw e } catch (e: Exception) { snack.show(tr(R.string.pc_failed)) }
                        busy = false; ask = null; ch.reload()
                    }
                }, enabled = !busy) { Text(tr(R.string.undo), color = Muse.accent) }
            },
            dismissButton = { TextButton({ ask = null }, enabled = !busy) { Text(tr(R.string.cancel), color = Muse.text) } },
            containerColor = Muse.surface,
        )
    }
}

/** 「我了解的你」（companion #12）：夜间由 USER.md + MEMORY.md 写的第二人称画像，不含边界和敏感内容。
 *  每个主题一张卡：主题名 + 那几句话（超过三行收起）；依据的条目还在页面上的卡给「查看依据」，点了高亮那几条并滚过去（picked 是点中的那张），再点一下取消。
 *  只有按句或整段（旧 Core）时是一张不带主题名的卡 */
@Composable
private fun Portrait(cards: List<MemPortraitCard>, at: Long?, picked: Int, onPick: (Int) -> Unit) {
    Section(tr(R.string.mp_know)) { if (at != null) Text(tr(R.string.mem_updated_fmt, fmtTime(at.toString())), style = MuseType.caption) }
    cards.forEachIndexed { i, c ->
        var open by rememberSaveable(c.key) { mutableStateOf(false) }
        var long by remember(c.text) { mutableStateOf(false) }
        MuseCard(Modifier.padding(bottom = PageCard.GAP), padding = PaddingValues(PageCard.PAD_LIST)) {
            if (c.label.isNotBlank()) Text(c.label, style = PageCard.title, maxLines = 2, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(bottom = 6.dp).semantics { heading() })
            Text(c.text, style = PageCard.body, maxLines = if (open) Int.MAX_VALUE else 3, overflow = TextOverflow.Ellipsis, onTextLayout = { if (!open) long = it.hasVisualOverflow })
            if (c.claims.isNotEmpty() || long || open) Row(Modifier.padding(top = 4.dp).offset(x = (-6).dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                if (c.claims.isNotEmpty()) LinkText(tr(R.string.mp_evidence), selected = i == picked) { onPick(i) }
                if (long || open) LinkText(tr(if (open) R.string.mem_show_less else R.string.mem_show_more)) { open = !open }
            }
        }
    }
}

/** 长期记忆的一节（同 web ClaimSection）：长期记忆整张卡里的一行，默认收起，只显示节名和前两行的句子，点开才在下面列出条目；同一来源的多条收成一组，再点开才看到每一条。
 *  要高亮的条目在这一节 / 这一组里时直接展开（点「查看依据」、变化记录点一行） */
@Composable
private fun ClaimSection(key: String, rows: List<MemRow>, hl: Set<String>, claimRow: (MemClaim) -> @Composable () -> Unit,
                         total: Int = rows.size, loaded: Int = total, hasNext: Boolean = false, onOpen: () -> Unit = {}, onMore: () -> Unit = {}) {
    val has = { r: MemRow -> when (r) { is MemRow.Item -> r.c.id in hl; is MemRow.Group -> r.items.any { it.id in hl } } }
    // 定位到新证据时展开，之后允许手动收起，保留定位之前的手动展开状态。
    var open by rememberSaveable(key) { mutableStateOf(false) }
    var reveal by remember(key, hl) { mutableStateOf(true) }
    val shown = open || (reveal && rows.any(has))
    Row(Modifier.fillMaxWidth().heightIn(min = 60.dp)
        .clickable(onClickLabel = tr(if (shown) R.string.mem_show_less else R.string.mem_show_more), role = Role.Button) { if (!shown) onOpen(); reveal = false; open = !shown }
        .padding(start = 16.dp, end = 12.dp, top = 10.dp, bottom = 10.dp), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
            Text(secTitle(key), style = MuseType.cardTitle)
            if (!shown) Text(MemLogic.sectionPreview(rows, tr(R.string.mp_preview_sep)), style = PageCard.sub, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(top = 2.dp))
        }
        Icon(FamiliarIcons.chev, null, Modifier.size(18.dp).rotate(if (shown) -90f else 90f), tint = Muse.textTertiary)
    }
    if (!shown) return
    if (key == "boundary") {
        HorizontalDivider(color = Muse.divider, modifier = Modifier.padding(start = 16.dp))
        Text(tr(R.string.mp_boundary_note), style = MuseType.caption, color = Muse.textTertiary, modifier = Modifier.padding(horizontal = 16.dp, vertical = 10.dp))
    }
    rows.forEach { r ->
        HorizontalDivider(color = Muse.divider, modifier = Modifier.padding(start = 16.dp))
        when (r) {
            is MemRow.Item -> claimRow(r.c)()
            is MemRow.Group -> GroupRow(r, hl, claimRow)
        }
    }
    if (hasNext && total > loaded) {  // 这一节还有下一页：「更多（还有 N 条）」
        HorizontalDivider(color = Muse.divider, modifier = Modifier.padding(start = 16.dp))
        Row(Modifier.fillMaxWidth().heightIn(min = 48.dp).clickable(role = Role.Button) { onMore() }.padding(start = 16.dp, end = 12.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(tr(R.string.mp_more_fmt, total - loaded), style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.weight(1f))
            Icon(FamiliarIcons.chev, null, Modifier.size(18.dp).rotate(90f), tint = Muse.textTertiary)
        }
    }
}

/** 「所有条目 id 都算还在」：记忆页还有节没取全时用（见 known） */
private object AnyId : AbstractSet<String>() {
    override val size = 0
    override fun iterator(): Iterator<String> = emptyList<String>().iterator()
    override fun contains(element: String) = true
}

/** 同一来源的多条：一行写最新那句 +「来自 X · N 条」，点开才列出每一条（缩进一级） */
@Composable
private fun GroupRow(r: MemRow.Group, hl: Set<String>, claimRow: (MemClaim) -> @Composable () -> Unit) {
    var open by rememberSaveable(r.g.key) { mutableStateOf(false) }
    var reveal by remember(r.g.key, hl) { mutableStateOf(true) }
    val shown = open || (reveal && r.items.any { it.id in hl })
    Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).clickable(onClickLabel = tr(if (shown) R.string.mem_show_less else R.string.mem_show_more), role = Role.Button) { reveal = false; open = !shown }
        .padding(start = 16.dp, end = 12.dp, top = 10.dp, bottom = 10.dp), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
            Text(r.g.latest, style = MuseType.body, maxLines = if (shown) Int.MAX_VALUE else 2, overflow = TextOverflow.Ellipsis)
            Text(claimLine(r.g.from.takeIf { it.isNotBlank() }?.let { tr(R.string.mp_from_fmt, it) }, tr(R.string.mp_group_count_fmt, r.g.count), mday(r.g.at)),
                style = MuseType.caption)
        }
        Icon(FamiliarIcons.chev, null, Modifier.size(18.dp).rotate(if (shown) -90f else 90f), tint = Muse.textTertiary)
    }
    if (shown) r.items.forEach { c ->
        HorizontalDivider(color = Muse.divider, modifier = Modifier.padding(start = 32.dp))
        Box(Modifier.padding(start = 16.dp)) { claimRow(c)() }
    }
}

/** 原话：左侧竖线（照 Pally 人物卡出处） */
@Composable
private fun Quote(text: String) {
    Row(Modifier.fillMaxWidth().height(IntrinsicSize.Min).padding(vertical = 4.dp)) {
        Box(Modifier.width(2.dp).fillMaxHeight().background(Muse.divider))
        Text("“$text”", style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(start = 10.dp))
    }
}

/** 条目下面那一行：来源 · 日期 · 到期，空的不占位 */
internal fun claimLine(from: String?, day: String, until: String?): String = listOfNotNull(from?.ifBlank { null }, day.ifBlank { null }, until?.ifBlank { null }).joinToString(" · ")

/** 条目一行。推断（hypothesis）：标「推断」、写几份材料、给「确认」；来自截图 / 照片（images）：写「来自截图 · 日期」，原图还在能点开，不在了写「原图已经不在了」 */
@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun ClaimRow(c: MemClaim, onEdit: () -> Unit, onMute: () -> Unit, onClose: () -> Unit, onDelete: () -> Unit, onName: () -> Unit = {}, highlighted: Boolean = false, bring: BringIntoViewRequester? = null,
                     confirming: Boolean = false, onConfirm: () -> Unit = {}, onImages: (List<String>) -> Unit = {}) {
    Row(Modifier.fillMaxWidth().then(if (bring != null) Modifier.bringIntoViewRequester(bring) else Modifier)
        .background(if (highlighted) Muse.highlight else Color.Transparent, RoundedCornerShape(16.dp))
        .heightIn(min = 48.dp).padding(start = 16.dp, top = 10.dp, bottom = 10.dp, end = 4.dp), verticalAlignment = Alignment.Top) {
        // 默认只显示那一句；原话、出处、日期、推断和看原图点开才出现（高亮的那条直接展开）
        var expanded by rememberSaveable(c.id) { mutableStateOf(false) }
        var reveal by remember(c.id, highlighted) { mutableStateOf(highlighted) }
        val shown = expanded || reveal
        Column(Modifier.weight(1f)) {
            Box(Modifier.fillMaxWidth().heightIn(min = 44.dp).clip(RoundedCornerShape(6.dp))
                .clickable(onClickLabel = tr(if (shown) R.string.mem_show_less else R.string.mem_show_more), role = Role.Button) { reveal = false; expanded = !shown },
                contentAlignment = Alignment.CenterStart) {
                Text(c.display, style = MuseType.body)
            }
            if (c.pending) Box(Modifier.padding(top = 4.dp)) { Chip(tr(R.string.mp_pending)) }
            if (shown) ClaimDetails(c, confirming, onConfirm, onImages)
        }
        Box {
            var open by remember { mutableStateOf(false) }
            Box(Modifier.size(44.dp).clip(CircleShape).clickable(role = Role.Button, onClickLabel = tr(R.string.more)) { open = true }, contentAlignment = Alignment.Center) {
                Icon(FamiliarIcons.more, tr(R.string.more), Modifier.size(18.dp), tint = Muse.textSecondary)
            }
            DropdownMenu(open, { open = false }, containerColor = Muse.elevated, shape = RoundedCornerShape(16.dp)) {
                if (c.sec == "boundary" && c.detail != null) DropdownMenuItem({ Text(tr(if (c.label.isBlank()) R.string.mp_name else R.string.mp_rename), style = MuseType.body) }, { open = false; onName() })
                DropdownMenuItem({ Text(tr(R.string.mp_edit), style = MuseType.body) }, { open = false; onEdit() })
                if (c.sec != "boundary") DropdownMenuItem({ MenuText(tr(R.string.mp_mute), tr(R.string.mp_mute_hint)) }, { open = false; onMute() })
                if (c.sec != "boundary") DropdownMenuItem({ MenuText(tr(R.string.mp_close), tr(R.string.mp_close_hint)) }, { open = false; onClose() })
                DropdownMenuItem({ MenuText(tr(R.string.delete), tr(R.string.mp_delete_hint), Muse.destructive) }, { open = false; onDelete() })
            }
        }
    }
}

/** 菜单一项：名字 + 下面一行灰字说明（「别再提」和「删除」的区别写在这里） */
@Composable
private fun MenuText(label: String, hint: String, color: Color = Muse.text) {
    Column {
        Text(label, style = MuseType.body, color = color)
        Text(hint, style = MuseType.caption, color = Muse.textTertiary)
    }
}

/** 条目点开后的详情：边界的原文、原话、推断（几份材料 + 确认）、来自截图 / 照片（能看原图）、出处 · 日期 · 到期 */
@Composable
private fun ClaimDetails(c: MemClaim, confirming: Boolean, onConfirm: () -> Unit, onImages: (List<String>) -> Unit) {
    if (!c.detail.isNullOrBlank()) Text(c.detail, style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.padding(top = 4.dp))
    if (c.quote.isNotBlank()) Quote(c.quote)
    if (c.hypothesis) androidx.compose.foundation.layout.FlowRow(Modifier.padding(top = 2.dp), itemVerticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        Chip(tr(R.string.mp_hypothesis))
        MemLogic.evidenceRes(c.evidence)?.let { Text(tr(it), style = MuseType.caption) }
        LinkText(tr(R.string.mp_confirm), enabled = !confirming, onClick = onConfirm)
    }
    val img = MemLogic.imageLine(c.images)
    if (img != null) {
        val head = claimLine(tr(img.res), mday(img.at ?: c.at), null)
        if (img.open.isNotEmpty()) Text(head + " · " + tr(R.string.mp_image_open), style = MuseType.caption, color = Muse.accent,
            modifier = Modifier.clip(RoundedCornerShape(6.dp)).clickable(onClickLabel = tr(R.string.mp_image_open), role = Role.Button) { onImages(img.open) }.padding(vertical = 13.dp))
        else Text(head + " · " + tr(R.string.mp_image_gone), style = MuseType.caption)
    }
    // 来自图片的条目上面那行已经写了出处和日期，这里只留到期
    val from = c.from.takeIf { it.isNotBlank() }?.let { tr(R.string.mp_from_fmt, it) }
    val src = if ((c.source == "external" || c.hypothesis) && from != null) from else memSourceRes(c.source.takeUnless { c.hypothesis && it == "model" })?.let { tr(it) } ?: from
    val line = if (img != null) claimLine(null, "", c.until?.let { tr(R.string.mp_until_fmt, mday(it)) })
        else claimLine(src, mday(c.at), c.until?.let { tr(R.string.mp_until_fmt, mday(it)) })
    if (line.isNotBlank()) Text(line, style = MuseType.caption)
}

@Composable
private fun EditClaimDialog(c: MemClaim, onClose: () -> Unit, after: () -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var v by remember(c.id) { mutableStateOf(c.text) }
    var busy by remember { mutableStateOf(false) }
    AlertDialog(
        onDismissRequest = { if (!busy) onClose() },
        title = { Text(tr(R.string.mp_edit_title), style = MuseType.cardTitle) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState())) {
                OutlinedTextField(v, { if (it.length <= 500) v = it }, readOnly = busy, textStyle = MuseType.body, modifier = Modifier.fillMaxWidth().heightIn(min = 88.dp))
                if (c.quote.isNotBlank()) Quote(c.quote)
                if (c.at != null) Text(mday(c.at), style = MuseType.caption)
            }
        },
        confirmButton = {
            TextButton({
                if (v.trim() == c.text) { onClose(); return@TextButton }
                busy = true
                scope.launch {
                    try { g.client.request("memory.claims.update", buildJsonObject { put("claim_id", c.id); put("text", v.trim()) }); onClose() }
                    catch (e: CancellationException) { throw e } catch (e: Exception) {
                        snack.show(tr(if ((e as? RpcException)?.code == "secret_rejected") R.string.mem_secret_rejected else R.string.mem_save_failed))
                    }
                    busy = false; after()
                }
            }, enabled = !busy && v.isNotBlank()) { Text(tr(R.string.save), color = Muse.accent) }
        },
        dismissButton = { TextButton(onClose, enabled = !busy) { Text(tr(R.string.cancel), color = Muse.text) } },
        containerColor = Muse.surface,
    )
}

/** 给边界起一个只有自己看得懂的短标签：记忆页只显示它，不显示原文；留空恢复通用的一句 */
@Composable
private fun NameBoundaryDialog(c: MemClaim, onClose: () -> Unit, after: () -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var v by remember(c.id) { mutableStateOf(c.label) }
    var busy by remember { mutableStateOf(false) }
    AlertDialog(
        onDismissRequest = { if (!busy) onClose() },
        title = { Text(tr(R.string.mp_name_title), style = MuseType.cardTitle) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState())) {
                Text(tr(R.string.mp_name_body), style = MuseType.body, color = Muse.textSecondary)
                OutlinedTextField(v, { if (it.length <= 20) v = it }, readOnly = busy, textStyle = MuseType.body, singleLine = true, modifier = Modifier.fillMaxWidth().padding(top = 12.dp))
            }
        },
        confirmButton = {
            TextButton({
                busy = true
                scope.launch {
                    try { g.client.request("memory.claims.label", buildJsonObject { put("claim_id", c.id); put("label", v.trim()) }); onClose() }
                    catch (e: CancellationException) { throw e } catch (e: Exception) {
                        snack.show(tr(if ((e as? RpcException)?.code == "secret_rejected") R.string.mem_secret_rejected else R.string.mem_save_failed))
                    }
                    busy = false; after()
                }
            }, enabled = !busy) { Text(tr(R.string.save), color = Muse.accent) }
        },
        dismissButton = { TextButton(onClose, enabled = !busy) { Text(tr(R.string.cancel), color = Muse.text) } },
        containerColor = Muse.surface,
    )
}

/** 「关于你」画像卡：先手写的（USER.md，超过 6 行折叠）再我每天整理的一段（标「更新于」，可清除）；两样都没有给空态（同 web Profile） */
@Composable
private fun ProfileCard(l: Loader<MemListData>, known: Int, onEdit: () -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val body = l.data?.profile ?: ""
    val about = l.data?.about ?: MemAbout()
    var open by rememberSaveable { mutableStateOf(false) }
    var long by remember { mutableStateOf(false) }
    var asking by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    fun act(method: String, params: JsonObject, okRes: Int) {
        busy = true
        scope.launch {
            try { g.client.request(method, params); snack.show(tr(okRes)) }
            catch (e: CancellationException) { throw e } catch (e: Exception) { snack.show(tr(R.string.mem_about_failed)) }
            busy = false; asking = false; l.reload()
        }
    }
    MuseCard(padding = PaddingValues(start = PageCard.PAD_LIST, end = PageCard.PAD_LIST - 6.dp, top = PageCard.PAD_LIST - 6.dp, bottom = PageCard.PAD_LIST)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(tr(R.string.mem_about), style = PageCard.title, modifier = Modifier.weight(1f).semantics { heading() })
            LinkText(tr(R.string.mem_edit), onClick = onEdit)
        }
        Spacer(Modifier.size(2.dp))
        when {
            l.data == null && l.loading -> Box(Modifier.size(width = 200.dp, height = 12.dp).clip(RoundedCornerShape(6.dp)).background(Muse.skeleton))
            body.isEmpty() && about.text.isEmpty() -> {
                val msg = when {
                    !about.auto -> tr(R.string.mem_about_off)
                    known > 0 -> tr(R.string.mem_about_pending)
                    else -> tr(R.string.mem_profile_empty)
                }
                Text(msg, style = PageCard.body, modifier = Modifier.padding(end = 6.dp))
                if (!about.auto) Box(Modifier.offset(x = (-6).dp)) { LinkText(tr(R.string.mem_about_reenable), enabled = !busy) { act("memory.about.set", buildJsonObject { put("auto", true) }, R.string.mem_about_enabled) } }
            }
            else -> {
                val cap = 132.dp
                Box(
                    Modifier.fillMaxWidth()
                        .clamp(open, cap) { long = it }
                        .then(if (long && !open) Modifier.fadeBottom() else Modifier),
                ) {
                    Column {
                        if (body.isNotEmpty()) MarkdownText(body, style = PageCard.body)
                        if (about.text.isNotEmpty()) Text(about.text, style = PageCard.body, modifier = Modifier.padding(top = if (body.isNotEmpty()) 12.dp else 0.dp, end = 6.dp))
                    }
                }
                if (about.text.isNotEmpty()) {
                    val at = about.updatedAt?.let { " · " + tr(R.string.mem_updated_fmt, fmtTime(it.toString())) } ?: ""
                    Text(tr(R.string.mem_about_ai_meta) + at, style = MuseType.caption, modifier = Modifier.padding(top = 6.dp))
                }
                Row(horizontalArrangement = Arrangement.spacedBy(16.dp), modifier = Modifier.offset(x = (-6).dp)) {
                    if (long) LinkText(tr(if (open) R.string.mem_show_less else R.string.mem_show_more)) { open = !open }
                    if (about.text.isNotEmpty()) LinkText(tr(R.string.mem_about_clear), enabled = !busy) { asking = true }
                }
            }
        }
    }
    if (asking) AlertDialog(
        onDismissRequest = { if (!busy) asking = false },
        title = { Text(tr(R.string.mem_about_clear_title), style = MuseType.cardTitle) },
        text = { Text(tr(R.string.mem_about_clear_body), style = MuseType.body) },
        confirmButton = { TextButton({ act("memory.about.clear", buildJsonObject { }, R.string.mem_about_cleared) }, enabled = !busy) { Text(tr(R.string.mem_clear), color = Muse.accent) } },
        dismissButton = { TextButton({ asking = false }, enabled = !busy) { Text(tr(R.string.cancel), color = Muse.text) } },
        containerColor = Muse.surface,
    )
}

/** 测出内容自然高度：收起时裁到 cap，并回报是否超出 */
private fun Modifier.clamp(open: Boolean, cap: Dp, onLong: (Boolean) -> Unit) = this.clipToBounds().layout { m, c ->
    val p = m.measure(c.copy(maxHeight = Constraints.Infinity))
    val capPx = cap.roundToPx()
    onLong(p.height > capPx + 2)
    val h = if (open) p.height else minOf(p.height, capPx)
    layout(p.width, h) { p.place(0, 0) }
}

private fun Modifier.fadeBottom() = this
    .graphicsLayer { compositingStrategy = CompositingStrategy.Offscreen }
    .drawWithContent {
        drawContent()
        drawRect(Brush.verticalGradient(0.6f to Color.Black, 1f to Color.Transparent), blendMode = BlendMode.DstIn)
    }
/** 未保存的草稿（进程内，对应 web 的 sessionStorage）：切到别的页再回来还在；记下开始编辑时的 hash，保存时照样做冲突检测。 */
private object MemDrafts { val map = mutableMapOf<String, Pair<String, String>>() }

/** 记忆文件页。身份先进逐字段只读页（IdentityScreen），点「编辑」才进全文编辑，保存或返回回到身份页；有未保存草稿时直接进编辑。其余文件直接全文编辑。 */
@Composable
fun MemoryFileScreen(file: MemFile, onBack: () -> Unit) {
    if (file != MemFile.Identity) { MemoryFileEditor(file, onBack); return }
    var editing by rememberSaveable { mutableStateOf(MemDrafts.map.containsKey(file.core)) }
    if (editing) {
        MemoryFileEditor(file) { editing = false }
    } else IdentityScreen(onBack) { editing = true }
}

/** 身份页（memory-ui E22，Muse IDENTITY 字段 + Edit，M1）：identity.get 逐字段只读，右上「编辑」进全文编辑页。同 web Memory.tsx IdentityPage */
private val ID_FIELDS = listOf(
    "name" to R.string.id_name, "creature" to R.string.id_creature, "vibe" to R.string.id_vibe,
    "emoji" to R.string.id_emoji, "tagline" to R.string.id_tagline, "description" to R.string.id_description,
    "avatar" to R.string.id_avatar,
)
private const val ID_AVATAR_MAX_BYTES = 2L * 1024 * 1024 // 同设置账号卡

/** 头像值（同 web Memory.tsx AvatarValue）：https 图片显示成图，emoji 原样，空值显示当前造型，其他值只写「已设置」，网址不露 */
@Composable
private fun AvatarValue(v: String) {
    val g = LocalGraph.current
    var img by remember(v) { mutableStateOf<androidx.compose.ui.graphics.ImageBitmap?>(null) }
    LaunchedEffect(v) {
        if (v.startsWith("https://")) img = kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
            runCatching {
                g.http.newCall(okhttp3.Request.Builder().url(v).build()).execute().use { r ->
                    val body = r.body
                    if (!r.isSuccessful || body == null || body.contentLength() > ID_AVATAR_MAX_BYTES) null
                    else body.source().let { src ->
                        val buf = okio.Buffer()
                        while (buf.size <= ID_AVATAR_MAX_BYTES && src.read(buf, 8192) != -1L) Unit
                        if (buf.size > ID_AVATAR_MAX_BYTES) null
                        else buf.readByteArray().let { android.graphics.BitmapFactory.decodeByteArray(it, 0, it.size)?.asImageBitmap() }
                    }
                }
            }.getOrNull()
        }
    }
    val emoji = v.isNotEmpty() && v.codePointCount(0, v.length) <= 4 &&
        v.codePoints().anyMatch { android.icu.lang.UCharacter.hasBinaryProperty(it, android.icu.lang.UProperty.EXTENDED_PICTOGRAPHIC) }
    when {
        img != null -> androidx.compose.foundation.Image(img!!, tr(R.string.id_avatar), Modifier.padding(top = 4.dp).size(48.dp).clip(CircleShape),
            contentScale = androidx.compose.ui.layout.ContentScale.Crop)
        emoji -> Text(v, style = MuseType.body)
        v.isEmpty() -> Row(verticalAlignment = Alignment.CenterVertically) {
            MuseAvatar(size = 48)
            Text(tr(R.string.id_avatar_default), style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.padding(start = 8.dp))
        }
        else -> Text(tr(R.string.id_avatar_set), style = MuseType.body)
    }
}

@Composable
private fun IdentityScreen(onBack: () -> Unit, onEdit: () -> Unit) {
    val g = LocalGraph.current
    val l = rememberLoader { g.client.request("identity.get") }
    ReloadOn(l, "identity.updated")
    Column(Modifier.fillMaxSize().background(Muse.bg)) {
        SubHead(tr(R.string.mem_identity), onBack) { LinkText(tr(R.string.mem_edit), onClick = onEdit) }
        // 整页失败：提到滚动容器外，在剩余高度里居中
        if (l.data == null && l.error != null) Box(Modifier.weight(1f).fillMaxWidth()) { Failed { l.reload() } }
        else Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.TopCenter) {
            Column(Modifier.widthIn(max = MuseType.CONTENT_MAX_DP.dp).fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = 16.dp)) {
                val d = l.data
                when {
                    d == null -> Skel()
                    else -> Rows(ID_FIELDS.map { (k, label) -> {
                        val v = d.str(k)?.trim()?.takeIf { it.isNotEmpty() }
                        Column(Modifier.fillMaxWidth().heightIn(min = 52.dp).padding(horizontal = 16.dp, vertical = 10.dp)) {
                            Text(tr(label), style = MuseType.caption)
                            if (k == "avatar") AvatarValue(v ?: "")
                            else Text(v ?: tr(R.string.id_unset), style = MuseType.body, color = if (v != null) Muse.text else Muse.textSecondary)
                        }
                    } })
                }
                Spacer(Modifier.size(24.dp))
            }
        }
    }
}

/** 全文编辑页（USER / MEMORY / SOUL / IDENTITY / AGENTS / TOOLS 共用）：第一行 # 标题不进输入框，保存时补回；
 *  带 base_hash 保存，冲突时让用户选；有未保存修改时返回要确认（返回钮、系统返回）；断线只读；错误用固定文案。 */
@Composable
private fun MemoryFileEditor(file: MemFile, onBack: () -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val conn by g.client.state.collectAsStateWithLifecycle()
    val online = conn is ConnState.Connected
    var snap by remember { mutableStateOf<MemSnap?>(null) }   // Core 上最新的版本
    var base by remember { mutableStateOf<MemSnap?>(null) }   // 开始编辑时的版本
    var failed by remember { mutableStateOf(false) }
    var draft by rememberSaveable(file) { mutableStateOf(MemDrafts.map[file.core]?.second) }
    var draftHash by rememberSaveable(file) { mutableStateOf(MemDrafts.map[file.core]?.first) }
    var busy by remember { mutableStateOf(false) }
    var ask by remember { mutableStateOf<String?>(null) } // leave / conflict
    suspend fun load(): MemSnap? = try {
        getFile(g, file.core).also { d ->
            // 首次成功可能来自重试或更新事件，旧草稿始终沿用开始编辑时的版本。
            if (base == null) base = draftHash?.let { d.copy(hash = it) } ?: d
            snap = d
            failed = false
        }
    } catch (e: CancellationException) { throw e } catch (e: Exception) { failed = true; null }
    LaunchedEffect(file) { load() }
    LaunchedEffect(file) { g.client.events.collect { e -> if (e.event == UPDATED && e.payload.str("name") == file.core) load() } }
    val (head, body) = MemText.split((base ?: snap)?.content ?: "")
    val value = draft ?: body
    val dirty = base != null && draft != null && draft != body
    val changed = snap != null && base != null && snap!!.hash != base!!.hash
    fun clearDraft() { draft = null; draftHash = null; MemDrafts.map.remove(file.core) }
    val takeLatest = { clearDraft(); base = snap; ask = null }
    LaunchedEffect(changed, dirty) { if (changed && !dirty) takeLatest() }
    val back: () -> Unit = {
        when {
            busy -> Unit
            base == null -> onBack()
            dirty -> ask = "leave"
            else -> { clearDraft(); onBack() }
        }
    }
    BackHandler(onBack = back)
    fun save(force: Boolean) {
        if (busy) return
        val b = base ?: return
        busy = true
        scope.launch {
            try {
                val t = value.trimEnd()
                val content = (if (head.isNotEmpty()) head + (if (t.isNotEmpty()) "\n" + t else "") else t) + "\n"
                g.client.request("memory.files.put", buildJsonObject { put("name", file.core); put("content", content); if (!force) put("base_hash", b.hash) })
                clearDraft(); snack.show(tr(R.string.saved)); onBack()
            } catch (e: CancellationException) { throw e } catch (e: Exception) {
                if ((e as? RpcException)?.code == "conflict" && load() != null) ask = "conflict" else snack.show(tr(R.string.mem_save_failed))
            }
            busy = false
        }
    }
    Column(Modifier.fillMaxSize().background(Muse.bg).imePadding()) {
        SubHead(tr(file.title), back) { LinkText(tr(R.string.save), enabled = dirty && !busy && online) { save(false) } }
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.TopCenter) {
        Column(Modifier.widthIn(max = MuseType.CONTENT_MAX_DP.dp).fillMaxSize().padding(horizontal = 16.dp)) {
            if (!online) Text(tr(R.string.mem_offline), style = MuseType.caption, modifier = Modifier.padding(bottom = 8.dp))
            if (changed && dirty) Row(Modifier.fillMaxWidth().padding(bottom = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(tr(R.string.mem_changed), style = MuseType.caption, modifier = Modifier.weight(1f))
                LinkText(tr(R.string.mem_load_latest), enabled = !busy, onClick = takeLatest)
            }
            if (file == MemFile.Soul || file == MemFile.Identity) Text(tr(R.string.mf_care), style = MuseType.caption, modifier = Modifier.padding(bottom = 8.dp))
            when {
                failed && snap == null -> Box(Modifier.weight(1f).fillMaxWidth()) { Failed { scope.launch { load() } } }
                base == null -> Skel()
                else -> Box(Modifier.fillMaxSize().clip(RoundedCornerShape(16.dp)).background(Muse.surface).padding(14.dp)) {
                    if (value.isEmpty() && file.placeholder != null) Text(tr(file.placeholder), style = MuseType.body, color = Muse.textTertiary)
                    BasicTextField(value, { text ->
                        val b = base
                        if (b != null && !busy && online) {
                            if (text == body) clearDraft() else {
                                draft = text
                                draftHash = b.hash
                                MemDrafts.map[file.core] = b.hash to text
                            }
                        }
                    }, readOnly = busy || !online, textStyle = MuseType.body, cursorBrush = SolidColor(Muse.accent),
                        modifier = Modifier.fillMaxSize().semantics { contentDescription = tr(file.title) })
                }
            }
        }
        }
    }
    if (ask == "leave") AlertDialog(
        onDismissRequest = { ask = null },
        title = { Text(tr(R.string.mem_leave_title), style = MuseType.cardTitle) },
        text = { Text(tr(R.string.mem_leave_body), style = MuseType.body, color = Muse.textSecondary) },
        confirmButton = { TextButton({ clearDraft(); ask = null; onBack() }) { Text(tr(R.string.mem_discard), color = Muse.destructive) } },
        dismissButton = { TextButton({ ask = null }) { Text(tr(R.string.mem_keep_editing), color = Muse.text) } },
        containerColor = Muse.surface,
    )
    if (ask == "conflict") AlertDialog(
        onDismissRequest = { ask = null },
        title = { Text(tr(R.string.mem_changed), style = MuseType.cardTitle) },
        text = { Text(tr(R.string.mem_conflict_body), style = MuseType.body, color = Muse.textSecondary) },
        confirmButton = { TextButton({ ask = null; save(true) }, enabled = !busy) { Text(tr(R.string.mem_overwrite), color = Muse.accent) } },
        dismissButton = { TextButton(takeLatest) { Text(tr(R.string.mem_use_latest), color = Muse.text) } },
        containerColor = Muse.surface,
    )
}
