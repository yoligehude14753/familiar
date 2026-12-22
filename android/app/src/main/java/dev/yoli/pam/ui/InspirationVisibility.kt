// 灵感 › 显示哪些（同 web pages/InspirationVisibility.tsx）：灵感页右上角进，设置子页 key = inspiration-visibility（from = 灵感覆盖页，返回回灵感页）；原先平铺在 设置 › 管理 里。
// 按分类折叠：每类一行「名字 · 显示 x / y」，点开才列这一类的条目和开关；筛选时有命中的分类自动展开。改动立即写 Core（inspiration.visibility.set，跨端）。
package dev.yoli.pam.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

/** 按 market_category 分组：组按第一次出现的顺序，组内保持 Core 给的顺序；filter 按名字、说明、分类（不分大小写） */
internal fun visibilityGroups(entries: List<JsonObject>, filter: String, other: String): List<Pair<String, List<JsonObject>>> {
    val f = filter.trim().lowercase()
    return entries.filter { e -> f.isEmpty() || (e.str("name").orEmpty() + e.str("summary").orEmpty() + e.str("market_category").orEmpty()).lowercase().contains(f) }
        .groupBy { it.str("market_category").orEmpty().ifBlank { other } }.toList()
}

@Composable
fun InspirationVisibilityPage() {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val insp = rememberLoader(Unit) { g.client.request("inspiration.list", jsonOf("include_hidden" to true)).objs("entries") }
    ReloadOn(insp, "inspiration.updated")
    var pending by remember { mutableStateOf<List<String>?>(null) }
    var filter by remember { mutableStateOf("") }
    var open by remember { mutableStateOf(emptySet<String>()) }
    Text(tr(R.string.admin_insp_note), style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.padding(start = 4.dp, top = 4.dp, bottom = 10.dp))
    val entries = insp.data
    if (entries == null) { Text(insp.error ?: tr(R.string.loading), style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.padding(start = 4.dp)); return }
    val hidden = pending ?: entries.filter { it.bool("hidden") == true }.mapNotNull { it.str("id") }
    fun save(next: List<String>) {
        pending = next
        scope.launch {
            runCatching { g.client.request("inspiration.visibility.set", jsonOf("hidden" to JsonArray(next.distinct().map(::JsonPrimitive)))) }
                .onSuccess { insp.reload() }.onFailure { snack.show(tr(R.string.modules_failed)) }
            pending = null
        }
    }
    val groups = visibilityGroups(entries, filter, tr(R.string.admin_other))
    val ids = groups.flatMap { (_, l) -> l.mapNotNull { it.str("id") } }
    FamiliarSearchField(filter, { filter = it }, tr(R.string.insp_vis_filter))
    Row(Modifier.fillMaxWidth().padding(start = 4.dp, top = 6.dp, bottom = 6.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
        Text(tr(R.string.admin_insp_count_fmt, entries.size - hidden.size, entries.size), style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.weight(1f))
        TextButton({ save(hidden.filter { it !in ids }) }, enabled = pending == null && ids.isNotEmpty()) { Text(tr(R.string.admin_show_all), color = Muse.accent) }
        TextButton({ save(hidden + ids) }, enabled = pending == null && ids.isNotEmpty()) { Text(tr(R.string.admin_hide_all), color = Muse.accent) }
    }
    MuseCard(padding = androidx.compose.foundation.layout.PaddingValues(0.dp)) {
        groups.forEachIndexed { gi, (cat, list) ->
            if (gi > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
            val expanded = filter.isNotBlank() || cat in open
            val shown = list.count { it.str("id") !in hidden }
            Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).clickable(enabled = filter.isBlank(), role = Role.Button) { open = if (cat in open) open - cat else open + cat }.padding(horizontal = 16.dp),
                verticalAlignment = Alignment.CenterVertically) {
                Text(cat, style = MuseType.body, modifier = Modifier.weight(1f))
                Text(tr(R.string.admin_insp_count_fmt, shown, list.size), style = MuseType.caption.copy(color = Muse.textSecondary))
                if (filter.isBlank()) Icon(FamiliarIcons.chev, null, Modifier.padding(start = 8.dp).size(16.dp).rotate(if (expanded) 90f else 0f), tint = Muse.textTertiary)
            }
            if (expanded) list.forEach { e ->
                val id = e.str("id") ?: return@forEach
                val on = id !in hidden
                HorizontalDivider(color = Muse.divider, thickness = 1.dp, modifier = Modifier.padding(start = 28.dp))
                Row(Modifier.fillMaxWidth().heightIn(min = 60.dp).padding(start = 28.dp, end = 16.dp, top = 10.dp, bottom = 10.dp),
                    verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    Column(Modifier.weight(1f)) {
                        Text(e.str("name").orEmpty(), style = MuseType.body.copy(color = if (on) Muse.text else Muse.textTertiary))
                        val added = if (e["adoption"] is JsonObject) " · " + tr(R.string.admin_added) else ""
                        Text(e.str("summary").orEmpty() + added, style = MuseType.caption.copy(color = if (on) Muse.textSecondary else Muse.textTertiary), modifier = Modifier.padding(top = 2.dp))
                    }
                    FamiliarSwitch(on, e.str("name").orEmpty(), pending == null) { v -> save(if (v) hidden - id else hidden + id) }
                }
            }
        }
    }
    if (groups.isEmpty()) Text(tr(R.string.insp_vis_empty), style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.padding(start = 4.dp, top = 8.dp))
    Spacer(Modifier.size(4.dp))
}
