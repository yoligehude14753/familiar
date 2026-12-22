// 装完首屏（MVP A3，CONTRACT「装完首屏」home.first_screen，同 web components/FirstScreen.tsx）：主聊天还空着时（新装、清空对话后都一样）画在聊天列表顶部——
// 一句开场和三条固定的一键首问，点一下就发进主聊天。拉的时候 Core 不调模型；收到 home.updated / onboarding.updated 重拉。接了几个来源、读了多少条前台不画（用户 11-12）。
// 纯逻辑在 FirstScreenLogic（测试 FirstScreenTest）；文案按渠道（cn 中文 / global 英文）在 strings_first_screen.xml。
// 从上到下：问候 → 信息卡（动态开着才有，点进动态）→ 三条首问（Core 定死，不展开、没有「再看几条」）；拉不到时一行「没加载出来 · 再试一次」。
// 信息卡、首问的宽和左缘同聊天里的卡片：最宽 BUBBLE_MAX、靠左；首问按内容宽。
package dev.yoli.pam.ui

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.proto.arr
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

data class FsStarter(val id: String, val kind: String, val text: String, val prompt: String, val by: String, val refs: List<String>)
/** 「正在为你准备今天的动态」：working = 后台在写；done = 写好了，units 是前几条 (unit_id, 标题) */
data class FsDoing(val state: String, val units: List<Pair<String, String>>)
/** Core 还会带 state / sources / total / reading（来源与条数），前台不读 */
data class FsData(val starters: List<FsStarter>, val doing: FsDoing? = null)

object FirstScreenLogic {
    /** 只在主聊天、不是群、历史加载完且一条消息都没有时画（发出第一条后就不再画、不再拉） */
    fun show(isMain: Boolean, isGroup: Boolean, loaded: Boolean, loadFailed: Boolean, count: Int) = isMain && !isGroup && loaded && !loadFailed && count == 0

    /** 这些事件来了重拉：首屏资格/数据、排队、首条消息、清空与引导状态都能改变是否还该显示入口 */
    val EVENTS = setOf("home.updated", "feed.updated", "workflow.updated", "onboarding.updated", "chat.queue.updated", "delta.message_start", "chat.cleared")

    /** 首屏只摆三条固定入口（同 Core FIRST_ASK_MAX）：一屏看完，不展开，也没有「再看几条」 */
    const val SHOWN = 3
    fun shown(all: List<FsStarter>) = all.take(SHOWN)

    /** 问候按钟点（同 web lib/firstSend.ts greeting） */
    fun greeting(hour: Int): Int = when {
        hour < 5 -> R.string.fs_hi_night
        hour < 11 -> R.string.fs_hi_morning
        hour < 13 -> R.string.fs_hi_noon
        hour < 18 -> R.string.fs_hi_afternoon
        else -> R.string.fs_hi_evening
    }

    fun parse(r: JsonObject): FsData = FsData(
        starters = r.objs("starters").mapNotNull { s ->
            val id = s.str("id") ?: return@mapNotNull null
            val text = s.str("text")?.takeIf { it.isNotBlank() } ?: return@mapNotNull null
            FsStarter(id, s.str("kind").orEmpty(), text, s.str("prompt")?.takeIf { it.isNotBlank() } ?: text, s.str("by") ?: "rules",
                s.arr("refs").mapNotNull { (it as? JsonPrimitive)?.content })
        },
        doing = (r["doing"] as? JsonObject)?.let { o ->
            val st = o.str("state")?.takeIf { it == "working" || it == "done" } ?: return@let null
            FsDoing(st, o.objs("units").mapNotNull { u -> val id = u.str("unit_id") ?: return@mapNotNull null; id to (u.str("title") ?: return@mapNotNull null) })
        },
    )

    /** 引用示例和年报专用入口带 first_screen_id；普通推荐仍发普通消息 */
    fun runId(s: FsStarter): String? = if (s.by == "rules" || s.by == "model" || s.by == "trigger") s.id else null

    /** 专用年报入口（一元触发）：队列项在用户编辑前不得移旁聊 */
    fun isAnnualTrigger(id: String?): Boolean = id?.startsWith("fs_annual_") == true
}

@Composable
fun FirstScreenBlock(onRun: (FsStarter) -> Unit) {
    val g = LocalGraph.current
    val data = rememberLoader { FirstScreenLogic.parse(g.client.request("home.first_screen")) }
    LaunchedEffect(Unit) { g.client.events.collect { if (it.event in FirstScreenLogic.EVENTS) data.reload() } }
    OnReconnect { data.reload() }
    val d = data.data
    Column(Modifier.fillMaxWidth().padding(top = 16.dp, bottom = 8.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(tr(FirstScreenLogic.greeting(java.time.LocalTime.now().hour)), style = MuseType.pageTitle)
            Text(tr(R.string.fs_lead), style = MuseType.body, color = Muse.textSecondary)
        }
        d?.doing?.let { DoingCard(it) }
        InstallComputerHint(Modifier.fillMaxWidth(BUBBLE_MAX))
        if (d == null) {
            if (data.error != null) Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(tr(R.string.fs_failed), style = MuseType.caption, color = Muse.textSecondary)
                Text(tr(R.string.fs_retry), style = MuseType.caption.copy(fontWeight = FontWeight.Medium), color = Muse.accent, modifier = Modifier.clickable { data.reload() })
            }
            return@Column
        }
        val shown = FirstScreenLogic.shown(d.starters)
        if (shown.isNotEmpty()) Text(tr(R.string.fs_ready_label), style = MuseType.section, modifier = Modifier.padding(top = 6.dp))
        if (shown.isNotEmpty()) Column(Modifier.fillMaxWidth(BUBBLE_MAX), verticalArrangement = Arrangement.spacedBy(10.dp)) { shown.forEach { s ->
            val shape = RoundedCornerShape(16.dp)
            Column(
                Modifier.clip(shape).background(Muse.surface).border(BorderStroke(1.dp, Muse.divider), shape)
                    .clickable(onClickLabel = tr(R.string.fs_run)) { onRun(s) }.padding(horizontal = 14.dp, vertical = 12.dp),
                verticalArrangement = Arrangement.spacedBy(2.dp),
            ) {
                Text(s.text, style = MuseType.body)
            }
        } }
    }
}

/** 信息卡（第一期动态）：写的时候是带进度的小卡，写好后列出前几条；整张点了进动态页、点某条滚到那条 */
@Composable
private fun DoingCard(d: FsDoing) {
    val nav = LocalOpenNav.current
    val job = rememberJob("feed")
    Column(
        Modifier.fillMaxWidth(BUBBLE_MAX).clip(RoundedCornerShape(16.dp)).background(Muse.accentSoft).clickable(onClickLabel = tr(R.string.fs_doing_open)) { nav("feed", "", null) }
            .padding(horizontal = 14.dp, vertical = 12.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        if (d.state == "working") {
            Text(tr(R.string.fs_doing_working), style = MuseType.cardTitle)
            Text(job?.let { jobText(it) } ?: tr(R.string.fs_doing_collecting), style = MuseType.caption, color = Muse.textSecondary)
            Text(tr(R.string.fs_doing_note), style = MuseType.caption)
        } else {
            Text(tr(R.string.fs_doing_done), style = MuseType.cardTitle)
            d.units.forEach { (id, title) ->
                Text(title, style = MuseType.body, maxLines = 2, overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.fillMaxWidth().clickable { nav("feed_unit", id, null) }.padding(vertical = 4.dp))
            }
        }
    }
}
