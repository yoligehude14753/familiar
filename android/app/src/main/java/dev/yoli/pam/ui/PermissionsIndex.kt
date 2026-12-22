// 设置 › 权限 底部「其他权限」（M67，Core permissions.index）和上面「配对后自动开启的」两段（同 web lib/permissionsIndex.ts）。
// 其他权限：其余几处能改「允许了什么」的设置页，每组一行，只有标题和条数，点了用现有导航跳过去；端上不认识的 where 那一行不显示，没有 count 不显示数字。
// 配对后自动开启的：拿到 shell 后 Familiar 自己开齐的系统授权（ShellGrants.autoOpened），这里逐项列出、此刻还开着的可以逐项关掉（设计上配对后一次开齐是用户定的，这里只让用户看得见、关得掉）。
// 纯逻辑（行怎么算）和界面分开：测试 ui/PermissionsIndexTest.kt。
package dev.yoli.pam.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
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
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonObject

/** 一行：[where] 是端上页面标识（跳转时原样交给设置的 onOpen），[title] 是被跳转页面现有的名称的字符串资源，[count] 为 null 不显示数字 */
internal data class IndexRow(val id: String, val where: String, val title: Int, val count: Int?)

/** 端上认识的 where（和 proto/permission_wheres.json 的名单对账，见 PermissionsIndexTest）：密码页只在 Mac 壳里有，Android 没有这一项，不认识就不显示 */
internal val INDEX_TITLES: Map<String, Int> = mapOf(
    "model" to R.string.row_model,
    "settings" to R.string.settings,  // 管理页已删（D7）：功能开关与其它权限并进设置
    "proactive" to R.string.pro_title,
    "devices" to R.string.devices,
    "share" to R.string.shr_title,
)

/** 索引 → 行：不认识的 where 不出；count 不是数字不带 */
internal fun indexRows(groups: List<JsonObject>): List<IndexRow> = groups.mapNotNull { g ->
    val where = g.str("where") ?: return@mapNotNull null
    val title = INDEX_TITLES[where] ?: return@mapNotNull null
    IndexRow(g.str("id") ?: where, where, title, g.long("count")?.toInt())
}

/** 「配对后自动开启的」要列哪几行：[autoOpened] 里、权限页有这一行、此刻还开着的，按权限页的顺序 */
internal fun autoOpenedKeys(autoOpened: Set<String>, order: List<String>, isOn: (String) -> Boolean): List<String> =
    order.filter { it in autoOpened && isOn(it) }

/** 设置 › 权限底部：其他权限。取不到时整段不显示（按普通取数失败处理） */
@Composable
internal fun ElsewhereIndex(onOpen: (String) -> Unit) {
    val g = LocalGraph.current
    var rows by remember { mutableStateOf<List<IndexRow>?>(null) }
    LaunchedEffect(Unit) { runCatching { g.client.request("permissions.index", timeoutMs = 10_000, waitConnectedMs = 5_000).objs("groups") }.onSuccess { rows = indexRows(it) } }
    val list = rows?.takeIf { it.isNotEmpty() } ?: return
    Spacer(Modifier.size(24.dp))
    Text(tr(R.string.pi_title), style = MuseType.section, modifier = Modifier.padding(bottom = 8.dp))
    MuseCard(padding = PaddingValues(0.dp)) {
        list.forEachIndexed { i, r ->
            if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
            val title = tr(r.title)
            Row(Modifier.fillMaxWidth().heightIn(min = 56.dp).semantics { contentDescription = title }.clickable(role = Role.Button) { onOpen(r.where) }
                .padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(title, style = MuseType.body, modifier = Modifier.weight(1f))
                r.count?.let { Text(it.toString(), style = MuseType.caption) }
                Spacer(Modifier.size(8.dp))
                Icon(FamiliarIcons.chev, null, Modifier.size(20.dp), tint = Muse.textTertiary)
            }
        }
    }
}

/** 设置 › 权限：配对后自动开启的。没有就整段不显示；关一项：有 shell 就直接关，关不掉（没有 shell）带用户去那一项的系统页（[onManual]） */
@Composable
internal fun AutoOpenedSection(tick: Int, onChanged: () -> Unit, onManual: (String) -> Unit) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val keys = autoOpenedKeys(dev.yoli.pam.hands.shell.ShellGrants.autoOpened(ctx), SYS_ROW_KEYS) {
        SysPerms.state(ctx, it).also { tick } in setOf(SysPerms.State.Granted, SysPerms.State.Approximate)
    }
    if (keys.isEmpty()) return
    Spacer(Modifier.size(24.dp))
    Text(tr(R.string.pi_auto_title), style = MuseType.section, modifier = Modifier.padding(bottom = 8.dp))
    MuseCard(padding = PaddingValues(0.dp)) {
        keys.forEachIndexed { i, key ->
            if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
            val label = sysRowLabel(key)?.let { tr(it) } ?: key
            Row(Modifier.fillMaxWidth().heightIn(min = 56.dp).padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(label, style = MuseType.body, modifier = Modifier.weight(1f))
                Spacer(Modifier.size(8.dp))
                FamiliarSwitch(true, label, true) { on ->
                    if (!on) scope.launch {
                        val ok = withContext(Dispatchers.IO) { dev.yoli.pam.hands.shell.ShellGrants.turnOff(ctx, key) }
                        if (!ok) onManual(key)
                        onChanged()
                    }
                }
            }
        }
    }
}
