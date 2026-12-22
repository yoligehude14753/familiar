// 跨会话通信 session_comm（docs/design/collab.md §2.6，Figma「7 跨会话通信」，与 web components/Comm.tsx 同）：
// 来源条、会话间消息组、空闲通知行、会话信息「关联会话」。开关只看 LocalModules.current.isOn(CommState.ID)（docs/design/modules.md「客户端」）。
// 用法：ChatScreen 里 CommState.runs() 分段、CommMessage / CommGroupHeader / CommInfoButton / LinkedSessionsPanel。
package dev.yoli.pam.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.net.CoreClient
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.serialization.json.JsonObject

/** chat.history / message_start 里的 meta.comm */
data class CommMeta(val deliveryId: String?, val fromSession: String?, val fromTitle: String, val fromAddress: String?, val hop: Int, val idle: Boolean)

object CommState {
    const val ID = "session_comm"

    /** 只认 user 消息里 origin = comm / comm_idle / workflow_done 带的 meta.comm */
    fun parse(m: JsonObject): CommMeta? {
        val origin = m.str("origin")
        if (m.str("role") != "user" || origin !in setOf("comm", "comm_idle", "workflow_done")) return null
        val c = m.obj("meta")?.obj("comm") ?: return null
        return CommMeta(c.str("delivery_id"), c.str("from_session"), c.str("from_title").orEmpty(), c.str("from_address"), (c.long("hop") ?: 0L).toInt(), origin == "comm_idle")
    }

    /** 模块关着时的退化：正文前的文字前缀「来自 X：」 */
    fun prefix(c: CommMeta): String = tr(R.string.comm_prefix_fmt, c.fromTitle.ifBlank { tr(R.string.comm_other) })

    /** 连续 2 条以上的跨会话消息并成一段；模块关着不折叠。返回每条消息所在段的 (段首 id, 段长) */
    fun runs(visible: List<ChatMsg>, on: Boolean): Map<String, Pair<String, Int>> {
        val out = HashMap<String, Pair<String, Int>>()
        if (!on) return out
        var i = 0
        while (i < visible.size) {
            if (visible[i].comm == null) { i++; continue }
            var j = i
            while (j + 1 < visible.size && visible[j + 1].comm != null) j++
            if (j > i) for (k in i..j) out[visible[k].id] = visible[i].id to (j - i + 1)
            i = j + 1
        }
        return out
    }
}

/** 一条跨会话消息：开着时上方来源条、左对齐 fill 底气泡；空闲通知只一行「X 已完成」；关着时正文前加「来自 X：」 */
@Composable
fun CommMessage(m: ChatMsg, on: Boolean, inGroup: Boolean, onOpen: (String) -> Unit) {
    val c = m.comm ?: return
    val title = c.fromTitle.ifBlank { tr(R.string.comm_other) }
    Column(Modifier.fillMaxWidth().padding(top = if (inGroup) 8.dp else 12.dp, start = if (inGroup) 12.dp else 0.dp), horizontalAlignment = Alignment.Start) {
        if (on && c.idle) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Icon(FamiliarIcons.check, null, Modifier.size(16.dp), tint = Muse.textSecondary)
                Spacer(Modifier.width(6.dp))
                Text(tr(R.string.comm_idle_fmt, title), style = MuseType.caption, color = Muse.textSecondary)
            }
            return
        }
        if (on) Row(
            Modifier.clip(RoundedCornerShape(8.dp)).clickable(onClickLabel = tr(R.string.comm_open_from_fmt, title)) { c.fromSession?.let(onOpen) }.padding(vertical = 2.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Icon(FamiliarIcons.side, null, Modifier.size(16.dp), tint = Muse.textSecondary)
            Spacer(Modifier.width(4.dp))
            Text(tr(R.string.comm_from_fmt, title), style = MuseType.caption, color = Muse.textSecondary, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Icon(FamiliarIcons.chev, null, Modifier.size(16.dp), tint = Muse.textSecondary)
        }
        if (on) Spacer(Modifier.size(4.dp))
        Box(Modifier.widthIn(max = 300.dp).clip(RoundedCornerShape(22.dp)).background(Muse.agentBubble).padding(horizontal = 14.dp, vertical = 10.dp)) {
            Text(if (on || c.idle) m.text else CommState.prefix(c) + m.text, style = MuseType.body) // 空闲通知本身就写了谁，不加前缀
        }
    }
}

/** 会话间消息组的头：「N 条会话间消息」，点了展开 / 收起 */
@Composable
fun CommGroupHeader(count: Int, open: Boolean, onToggle: () -> Unit) {
    Row(
        Modifier.padding(top = 12.dp).widthIn(max = 300.dp).fillMaxWidth().clip(RoundedCornerShape(22.dp)).background(Muse.agentBubble)
            .clickable(onClickLabel = tr(if (open) R.string.comm_collapse else R.string.comm_expand), onClick = onToggle).padding(horizontal = 14.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Icon(FamiliarIcons.side, null, Modifier.size(20.dp), tint = Muse.text)
        Text(tr(R.string.comm_group_fmt, count), style = MuseType.body, modifier = Modifier.weight(1f))
        Icon(FamiliarIcons.down, null, Modifier.size(20.dp).rotate(if (open) 180f else 0f), tint = Muse.text)
    }
}

data class LinkedSession(val id: String, val title: String, val kind: String, val count: Int)

/** 聊天页右上 ⓘ：模块开着才出现 */
@Composable
fun CommInfoButton(onClick: () -> Unit) {
    if (!LocalModules.current.isOn(CommState.ID)) return
    Box(Modifier.size(44.dp).clip(CircleShape).clickable(onClickLabel = tr(R.string.comm_info), onClick = onClick), contentAlignment = Alignment.Center) {
        Icon(FamiliarIcons.info, tr(R.string.comm_info), tint = Muse.text)
    }
}

/** 会话信息面板「关联会话」（comm.linked）：最近和本会话互发过消息的会话，点进 */
@Composable
fun LinkedSessionsPanel(client: CoreClient, sid: String, onOpen: (String) -> Unit) {
    var rows by remember(sid) { mutableStateOf<List<LinkedSession>?>(null) }
    var failed by remember(sid) { mutableStateOf(false) }
    var tick by remember(sid) { mutableStateOf(0) }
    LaunchedEffect(sid, tick) {
        failed = false
        rows = runCatching { client.request("comm.linked", jsonOf("session_id" to sid), timeoutMs = 8_000) }.getOrNull()?.objs("sessions")?.map {
            LinkedSession(it.str("session_id").orEmpty(), it.str("title").orEmpty(), it.str("kind").orEmpty(), (it.long("count") ?: 0L).toInt())
        }
        failed = LinkedLoad.failed(rows) // 请求失败：别留一块空白，给一行「没加载出来 · 重试」
    }
    // 浮起的卡片（Figma F7）：同 web .comm-info-panel，surface 底、圆角 16、阴影，和下面的聊天内容分开
    Column(Modifier.fillMaxWidth().padding(start = 16.dp, end = 16.dp, bottom = 8.dp)
        .shadow(12.dp, RoundedCornerShape(16.dp)).clip(RoundedCornerShape(16.dp)).background(Muse.surface).padding(vertical = 8.dp)) {
        Text(tr(R.string.comm_linked), style = MuseType.section, modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp).semantics { heading() })
        val list = rows
        if (failed) Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(tr(R.string.load_failed), style = MuseType.caption, color = Muse.textSecondary)
            Text(tr(R.string.retry), style = MuseType.caption, color = Muse.accent,
                modifier = Modifier.padding(start = 8.dp).clip(RoundedCornerShape(6.dp)).clickable(onClickLabel = tr(R.string.retry)) { tick++ }.padding(4.dp))
        }
        if (list != null && list.isEmpty()) Text(tr(R.string.comm_linked_empty), style = MuseType.caption, modifier = Modifier.padding(horizontal = 16.dp, vertical = 4.dp))
        list.orEmpty().forEach { r ->
            Row(Modifier.fillMaxWidth().clickable { onOpen(r.id) }.padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                Icon(when (r.kind) { "goal" -> FamiliarIcons.goal; "idea" -> FamiliarIcons.idea; "main" -> FamiliarIcons.chat; else -> FamiliarIcons.side }, null, tint = Muse.text)
                Spacer(Modifier.width(16.dp))
                Column(Modifier.weight(1f)) {
                    Text(r.title, style = MuseType.cardTitle, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Text(tr(R.string.comm_linked_sub_fmt, kindLabel(r.kind), r.count), style = MuseType.caption, color = Muse.textSecondary)
                }
                Icon(FamiliarIcons.chev, null, tint = Muse.textSecondary)
            }
        }
    }
}

/** comm.linked 的加载结果：null = 请求失败（空列表是「真的没有」） */
internal object LinkedLoad { fun failed(rows: List<LinkedSession>?): Boolean = rows == null }

private fun kindLabel(k: String): String = tr(when (k) {
    "main" -> R.string.comm_kind_main; "side" -> R.string.comm_kind_side; "discuss" -> R.string.comm_kind_discuss
    "idea" -> R.string.comm_kind_idea; "goal" -> R.string.comm_kind_goal; "subagent" -> R.string.comm_kind_subagent; else -> R.string.comm_kind_other
})
