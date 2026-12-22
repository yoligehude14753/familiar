// 动态卡片外壳（动态页、无限流、以后结果同步到动态的卡共用；与 web components/FeedCard.tsx 同一版式）：
// 一行类目 → 可选配图 → 标题（最多 2 行）→ 一句结论（最多 2 行）→ 来源一行 → 底栏。全文、要点、来源列表、为什么给我看在点开后的详情里。
// 字段口径（feed.list 每个 unit）：summary 一句结论、points 要点、tags 2–6 字短类目、layer card | body（body = 旧帖，详情照旧显示全文）；卡片上的字都是 Core 给的（summary / source_names / days），端上不再从正文里取。
// 类目从不截断：卡上一行放不下的整个不画，详情里全部显示。
package dev.yoli.pam.ui.feed

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.ui.draw.clip
import androidx.compose.runtime.Composable
import dev.yoli.pam.ui.PageCard
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import dev.yoli.pam.R
import dev.yoli.pam.tr
import dev.yoli.pam.ui.Muse
import dev.yoli.pam.ui.MuseCard
import dev.yoli.pam.ui.MuseType
import dev.yoli.pam.proto.arr
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.proto.text
import kotlinx.serialization.json.JsonObject
import java.time.LocalDate
import java.time.format.DateTimeFormatter

/** 卡片纯逻辑（不依赖 Compose，单测直接调）；与 web/src/lib/feedCard.ts 同口径 */
object FeedCardLogic {
    private val CITE = Regex("""(?:引用|来源|见|据)?\s*[\[【]\s*c\d+(?:\s*[,，、]\s*c\d+)*\s*[\]】]\s*(?:显示|指出|称|提到)?\s*""")
    private val MD_LINE = Regex("""^\s*(?:#{1,6}\s+|[-*+]\s+|>\s*|\d+[.)]\s+)""")

    fun stripCites(s: String?): String = (s ?: "").replace(CITE, "").trim()

    fun plainText(md: String?): String {
        var s = (md ?: "").replace(Regex("""!\[[^\]]*]\([^)]*\)"""), "").replace(Regex("""\[([^\]]*)]\([^)]*\)"""), "$1")
        s = s.replace(Regex("""(\*\*|__|\*|_|`)(\S(?:.*?\S)?)\1"""), "$2")
        return s.lines().map { it.replace(MD_LINE, "").trim() }.filter { it.isNotEmpty() }.joinToString(" ").replace(Regex("""\s+"""), " ").trim()
    }

    /** 卡片上的一句结论：Core 给的 summary（去掉漏写的候选编号） */
    fun summary(summary: String?): String = stripCites(summary)

    /** 顶部类目，从不截断：Core 给的 tags（可以是空） */
    fun tags(tags: List<String>?): List<String> = tags.orEmpty().filter { it.isNotBlank() }

    /** 有「给用户看的那层」才按结论 + 要点排详情；旧帖照旧显示全文和核对提示 */
    fun hasCardLayer(layer: String?): Boolean = layer == "card"

    /** feed.list 的分组：Core 的 days（日期倒序，同一天的几期合成一组）按 edition_ids 取出各期；端上不自己分组 */
    fun days(r: JsonObject): List<Pair<String, List<JsonObject>>> {
        val byId = r.objs("editions").associateBy { it.str("edition_id") ?: "" }
        return r.objs("days").map { d -> (d.str("day") ?: "") to d.arr("edition_ids").mapNotNull { byId[it.text()] } }
    }

    /** 来源一行用的名字：Core 给的 source_names */
    fun sourceNames(u: JsonObject): List<String> = u.arr("source_names").map { it.text() }.filter { it.isNotBlank() }
}

/** 日期组标题：今天、昨天，再早写日期（格式在字符串资源里，中英各一套） */
fun feedDayLabel(day: String, today: LocalDate = LocalDate.now()): String {
    val d = runCatching { LocalDate.parse(day.take(10)) }.getOrNull() ?: return day
    return when (d) {
        today -> tr(R.string.feed_day_today)
        today.minusDays(1) -> tr(R.string.feed_day_yesterday)
        else -> d.format(DateTimeFormatter.ofPattern(tr(R.string.feed_day_fmt)))
    }
}

data class CardTag(val label: String, val full: String = label, val tone: Tone = Tone.Accent) { enum class Tone { Accent, Warn, Neutral } }

/** 类目胶囊：24 高、字 12；不截断（放不下由 CardTagRow 整个藏起来） */
@Composable
fun CardTagChip(t: CardTag, modifier: Modifier = Modifier) {
    val (fg, bg) = when (t.tone) { CardTag.Tone.Accent -> Muse.accent to Muse.accentSoft; CardTag.Tone.Warn -> Muse.warn to Muse.warnFill; CardTag.Tone.Neutral -> Muse.textSecondary to Muse.fill }
    Text(t.label, style = MuseType.caption.copy(color = fg, fontWeight = FontWeight.Medium, lineHeight = 16.sp), maxLines = 1, softWrap = false,
        modifier = modifier.background(bg, RoundedCornerShape(50)).padding(horizontal = 10.dp, vertical = 4.dp).semantics { contentDescription = t.full })
}

/** 一行类目：未读点 + 胶囊。放不下的标签留在详情中。 */
@Composable
fun CardTagRow(tags: List<CardTag>, unread: Boolean, modifier: Modifier = Modifier) {
    androidx.compose.ui.layout.Layout({
        if (unread) Box(Modifier.size(7.dp).background(Muse.accent, CircleShape).semantics { contentDescription = tr(R.string.feed_unread) })
        tags.forEach { CardTagChip(it) }
    }, modifier.fillMaxWidth().heightIn(min = 24.dp)) { measurables, c ->
        val gap = 6.dp.roundToPx()
        val ps = measurables.map { it.measure(androidx.compose.ui.unit.Constraints()) }
        val placed = mutableListOf<Pair<androidx.compose.ui.layout.Placeable, Int>>()
        var x = 0
        for (p in ps) {
            val at = if (placed.isEmpty()) 0 else x + gap
            if (at + p.width > c.maxWidth) break
            placed += p to at
            x = at + p.width
        }
        val h = maxOf(c.minHeight, placed.maxOfOrNull { it.first.height } ?: 0)
        layout(c.maxWidth, h) { placed.forEach { (p, at) -> p.placeRelative(at, (h - p.height) / 2) } }
    }
}

@Composable
fun FeedCard(
    title: String, summary: String, modifier: Modifier = Modifier, tags: List<CardTag> = emptyList(), unread: Boolean = false, source: String? = null,
    onOpen: (() -> Unit)? = null, media: (@Composable ColumnScope.() -> Unit)? = null, footer: (@Composable () -> Unit)? = null,
    below: (@Composable ColumnScope.() -> Unit)? = null,
) {
    val card = if (onOpen == null) modifier else modifier.clip(RoundedCornerShape(16.dp))
        .clickable(role = androidx.compose.ui.semantics.Role.Button, onClickLabel = tr(R.string.feed_open_card), onClick = onOpen)
    MuseCard(card, padding = PaddingValues(PageCard.PAD)) {
        val hasTags = tags.isNotEmpty() || unread
        if (hasTags) CardTagRow(tags, unread)
        media?.invoke(this)
        Text(title.ifBlank { summary }, style = PageCard.title, maxLines = 2, overflow = TextOverflow.Ellipsis,
            modifier = Modifier.padding(top = if (hasTags || media != null) 8.dp else 0.dp).semantics { heading() })
        if (title.isNotBlank() && summary.isNotBlank() && summary.trim() != title.trim()) Text(summary, style = PageCard.body, maxLines = 2, overflow = TextOverflow.Ellipsis,
            modifier = Modifier.padding(top = 6.dp))
        source?.takeIf { it.isNotBlank() && it != title && it != summary }?.let { Text(it, style = PageCard.sub, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(top = 8.dp)) }
        footer?.let { actions -> FlowRow(Modifier.fillMaxWidth().padding(top = 12.dp), horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(4.dp), itemVerticalAlignment = Alignment.CenterVertically) { actions() } }
        below?.invoke(this)
    }
}

/** 详情里的要点：每条一行，accent 圆点 */
@Composable
fun CardPoints(points: List<String>, modifier: Modifier = Modifier) {
    androidx.compose.foundation.layout.Column(modifier, verticalArrangement = Arrangement.spacedBy(10.dp)) {
        points.forEach { p ->
            Row(verticalAlignment = Alignment.Top) {
                Box(Modifier.padding(top = 8.dp, end = 10.dp).size(6.dp).background(Muse.accent, CircleShape))
                Text(p, style = MuseType.body, modifier = Modifier.widthIn(max = 640.dp))
            }
        }
    }
}
