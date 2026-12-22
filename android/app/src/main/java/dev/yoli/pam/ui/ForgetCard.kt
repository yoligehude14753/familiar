// 「忘掉 X」预览卡（T-097，presentation kind=forget，Core forget_card.py；原型 R2 72-forget，C01–C15）。和 web lib/forgetCard.ts + ForgetCard.tsx 同一套：
// 三类条数一句（只列有的）、每类可展开看是哪几条（敏感的 Core 已打点、材料不露正文）、有目标 / 提醒 / 点子还用到时提示一句、「以后也不再记关于「X」的。」；
// 「不忘了」「忘掉」走 forget.card.decide，结果以 Core 推的 state 为准；断线时点不了；别的设备点出来的写「已在另一台设备处理」。
// 记忆页「不再记的话题」那一行的说法也在这里（MemoryScreen BlockedTopics）。纯函数给资源 id + 参数（Txt），单测按 res/values 解析。
package dev.yoli.pam.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale

data class ForgetItem(val text: String, val sensitive: Boolean, val at: Long?)
data class ForgetCat(val key: String, val count: Int, val items: List<ForgetItem>)
data class ForgetCardData(val planId: String, val topic: String, val status: String, val cats: List<ForgetCat>, val followups: Boolean, val expiresAt: Long?)
data class BlockedTopic(val label: String, val at: Long?)

object ForgetCard {
    private fun JsonObject.long(k: String): Long? = (this[k] as? JsonPrimitive)?.longOrNull ?: (this[k] as? JsonPrimitive)?.content?.toDoubleOrNull()?.toLong()

    fun parse(d: JsonObject): ForgetCardData? {
        val id = d.str("plan_id") ?: return null
        val cats = (d["categories"] as? JsonArray).orEmpty().mapNotNull { e ->
            val o = e as? JsonObject ?: return@mapNotNull null
            ForgetCat(o.str("key") ?: return@mapNotNull null, o.long("count")?.toInt() ?: 0, (o["items"] as? JsonArray).orEmpty().mapNotNull { x ->
                (x as? JsonObject)?.let { ForgetItem(it.str("text").orEmpty(), it.bool("sensitive") == true, it.long("at")) }
            })
        }.filter { it.count > 0 }
        return ForgetCardData(id, d.str("topic").orEmpty(), d.str("status") ?: "pending", cats, d.bool("followups") == true, d.long("expires_at"))
    }

    fun topics(r: JsonObject): List<BlockedTopic> = (r["topics"] as? JsonArray).orEmpty().mapNotNull { e ->
        (e as? JsonObject)?.let { o -> o.str("label")?.let { BlockedTopic(it, o.long("at")) } }
    }

    /** 卡现在是哪一屏：pending 待确认（过了 expires_at 也按 expired 画，点了 Core 会回 expired） */
    fun phase(d: ForgetCardData, state: JsonObject?, now: Long = System.currentTimeMillis()): String {
        if (d.status != "pending") return d.status
        state?.str("status")?.let { return it }
        return if (d.expiresAt != null && now > d.expiresAt) "expired" else "pending"
    }

    /** 11月3日 / Nov 3；不是今年的带年份 */
    fun mdDay(ms: Long, loc: Locale = dev.yoli.pam.L.locale(), zone: ZoneId = ZoneId.systemDefault(), now: Long = System.currentTimeMillis()): String {
        val d = Instant.ofEpochMilli(ms).atZone(zone)
        val thisYear = d.year == Instant.ofEpochMilli(now).atZone(zone).year
        val zh = loc.language == "zh"
        return d.format(DateTimeFormatter.ofPattern(if (zh) (if (thisYear) "M月d日" else "yyyy年M月d日") else (if (thisYear) "MMM d" else "MMM d, yyyy"), loc))
    }

    fun cat(c: ForgetCat): Txt = Txt(when (c.key) {
        "memory" -> R.string.fg_cat_memory_fmt
        "chat" -> R.string.fg_cat_chat_fmt
        else -> R.string.fg_cat_material_fmt
    }, listOf(c.count.toString()))

    /** 预览一句：只列有的类（C02） */
    fun summary(cats: List<ForgetCat>, text: (Txt) -> String): Txt =
        Txt(R.string.fg_sentence_fmt, listOf(cats.joinToString(text(Txt(R.string.fg_sep_semi))) { text(cat(it)) }))
    /** 忘掉之后的结果句（C10）：条数是预览时的，Core 清掉后卡上不再留原文 */
    fun forgotten(cats: List<ForgetCat>, text: (Txt) -> String): Txt =
        Txt(R.string.fg_forgotten_fmt, listOf(cats.joinToString(text(Txt(R.string.fg_sep_list))) { text(cat(it)) }))
    fun cold(ms: Long, loc: Locale = dev.yoli.pam.L.locale()): Txt = Txt(R.string.fg_cold_fmt, listOf(mdDay(ms, loc)))
    fun block(topic: String, done: Boolean): Txt = Txt(if (done) R.string.fg_block_done_fmt else R.string.fg_block_fmt, listOf(topic))

    /** 展开后每一行：记忆条目是那一句；聊天原话「…」· 日期；材料只写类别 · 日期，不露正文 */
    fun item(key: String, it: ForgetItem, text: (Txt) -> String, loc: Locale = dev.yoli.pam.L.locale()): String {
        val at = it.at?.let { ms -> mdDay(ms, loc) }
        return when (key) {
            "memory" -> it.text
            "chat" -> listOfNotNull(text(Txt(R.string.fg_quote_fmt, listOf(it.text))), at).joinToString(" · ")
            else -> listOfNotNull(it.text, at).joinToString(" · ")
        }
    }

    /** 卡上的状态行（C04–C13）；pending / forgotten 没有 */
    fun status(phase: String, topic: String): Txt? = when (phase) {
        "not_found" -> Txt(R.string.fg_not_found_fmt, listOf(topic))
        "too_broad" -> Txt(R.string.fg_too_broad)
        "forgetting" -> Txt(R.string.fg_forgetting)
        "residue" -> Txt(R.string.fg_residue)
        "cancelled" -> Txt(R.string.fg_cancelled)
        "expired" -> Txt(R.string.fg_expired)
        "failed" -> Txt(R.string.fg_failed)
        else -> null
    }

    /** 结果是别的设备点出来的（C15）：state.node_id 不是本机 */
    fun elsewhere(state: JsonObject?, me: String): Boolean = state?.str("node_id")?.let { it.isNotBlank() && me.isNotBlank() && it != me } == true

    /** 记忆页一行：换工作 · 11月12日说的；早先只记了说法的没有日期 */
    fun topicLine(x: BlockedTopic, loc: Locale = dev.yoli.pam.L.locale()): Txt =
        if (x.at != null) Txt(R.string.fg_topic_said_fmt, listOf(x.label, mdDay(x.at, loc))) else Txt(raw = x.label)
}

@Composable
fun ForgetCardView(p: Presentation) {
    val d = ForgetCard.parse(p.data) ?: return
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val conn by g.client.state.collectAsState()
    val online = conn is ConnState.Connected
    var busy by remember(p.id) { mutableStateOf<String?>(null) }
    var open by remember(p.id) { mutableStateOf<String?>(null) }
    val ph = if (busy == "forget" && p.state?.str("status") == null) "forgetting" else ForgetCard.phase(d, p.state)
    val text: (Txt) -> String = { it.text() }
    fun decide(what: String) {
        busy = what
        scope.launch {
            try { g.client.request("forget.card.decide", buildJsonObject { put("presentation_id", p.id); put("decision", what) }, timeoutMs = 120_000) }
            catch (e: CancellationException) { throw e } catch (e: Exception) { if ((e as? RpcException)?.code != "not_pending") snack.show(tr(R.string.fg_submit_failed)) }
            finally { busy = null }
        }
    }
    val note = Modifier.padding(top = 8.dp)
    CardHead(FamiliarIcons.trash, null, tr(R.string.fg_title_fmt, d.topic), null, null)
    if (ph == "pending" || ph == "forgetting" || ph == "failed") {
        Text(ForgetCard.summary(d.cats, text).text(), style = MuseType.body, modifier = Modifier.padding(top = 10.dp))
        d.cats.filter { it.items.isNotEmpty() }.forEach { c ->
            val shown = open == c.key
            val label = ForgetCard.cat(c).text()
            Text(tr(if (shown) R.string.fg_collapse_fmt else R.string.fg_expand_fmt, label), style = MuseType.body, color = Muse.accent,
                modifier = Modifier.padding(top = 6.dp).clickable { open = if (shown) null else c.key }.padding(vertical = 4.dp))
            if (shown) Column(Modifier.padding(top = 2.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                c.items.forEach { Text(ForgetCard.item(c.key, it, text), style = MuseType.body, color = if (it.sensitive) Muse.textTertiary else Muse.textSecondary) }
            }
        }
        if (d.followups) Text(tr(R.string.fg_followups), style = MuseType.caption, modifier = note)
        Text(ForgetCard.block(d.topic, false).text(), style = MuseType.caption, modifier = note)
    }
    if (ph == "forgotten") {
        Text(ForgetCard.forgotten(d.cats, text).text(), style = MuseType.body, modifier = Modifier.padding(top = 10.dp))
        p.state?.let { s -> (s["cold_until"] as? JsonPrimitive)?.longOrNull }?.let { Text(ForgetCard.cold(it).text(), style = MuseType.caption, modifier = note) }
        Text(ForgetCard.block(d.topic, true).text(), style = MuseType.caption, modifier = note)
    }
    ForgetCard.status(ph, d.topic)?.let { s ->
        Text(s.text(), style = MuseType.body, color = if (ph == "failed") Muse.warn else Muse.textSecondary,
            modifier = Modifier.padding(top = 10.dp).semantics { liveRegion = LiveRegionMode.Polite })
    }
    if ((ph == "forgotten" || ph == "residue" || ph == "cancelled") && ForgetCard.elsewhere(p.state, g.nodeId))
        Text(tr(R.string.fg_elsewhere), style = MuseType.caption, modifier = note)
    if (ph == "pending" || ph == "forgetting") {
        if (!online) Text(tr(R.string.fg_offline), style = MuseType.caption, color = Muse.warn, modifier = Modifier.padding(top = 10.dp).semantics { liveRegion = LiveRegionMode.Polite })
        Row(Modifier.padding(top = 12.dp).fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            val on = busy == null && ph == "pending" && online
            Pill(tr(R.string.fg_keep), { decide("cancel") }, Modifier.weight(1f), enabled = on)
            Pill(tr(R.string.fg_forget), { decide("forget") }, Modifier.weight(1f), kind = PillKind.Destructive, enabled = on)
        }
    }
    if (ph == "failed") Pill(if (busy == "retry") tr(R.string.fg_forgetting) else tr(R.string.fg_retry), { decide("retry") }, Modifier.padding(top = 12.dp).fillMaxWidth(),
        enabled = busy == null && online)
}
