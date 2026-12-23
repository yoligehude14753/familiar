// 设置 > 设备（specs/settings-devices.md）：本设备 / 其他设备两组，每台显示名称、手机或电脑、在线状态；点行进详情，可重命名、移除其他设备。
// 入口 Overlay.SettingsPage("devices")，详情 Overlay.SettingsPage("device:<node_id>")（node_id 只在路由里，不显示）。
// 数据 devices.list（this_node_id 分组），devices.updated 到达时重拉；被移除的端由 DeviceRemovedScreen 整屏提示。
// 顶部「运行主机（Agent Computer）」状态卡（D4 + D11）：这台手机此刻连着的 Familiar 在哪台电脑上、通不通，右侧「切换主机 ›」进
//   OwnMachinePage（用我自己的机器：手机 SSH 代装 / 粘贴已装好的主机加入链接 / 折叠的复制给 AI 与一行命令）。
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
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedTextField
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
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.R
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject

/** others：最近还在用的；past：离线超过 30 天的（DeviceGroups，同 web）；all：原样，详情页按 node_id 找；removed：已移除但还留着数据的（devices.removed） */
private class DeviceList(val me: String, val mine: JsonObject?, val others: List<JsonObject>, val past: List<JsonObject>, val all: List<JsonObject>, val removed: List<JsonObject> = emptyList())

// 「运行主机（Agent Computer）」状态卡的新增文案（不进 strings.xml：五路并发禁改 res/values*，键与中英文交 WP-7 统一落盘）：
// ac_title → 运行主机（Agent Computer）/ Running host (Agent Computer)；ac_switch → 切换主机 › / Switch host ›；
// ac_running → 在这台电脑上运行 / Running on this computer；ac_on → 已连接 / Connected；ac_connecting → 正在连接… / Connecting…；
// ac_off → 当前离线 / Offline；ac_sleep → 这台电脑当前离线（合盖或关机时 Familiar 会暂停）/ This computer is offline right now (Familiar pauses while it sleeps).
private const val AC_TITLE = "运行主机（Agent Computer）"
private const val AC_SWITCH = "切换主机 ›"
private const val AC_RUNNING = "在这台电脑上运行"
private const val AC_ON = "已连接"
private const val AC_CONNECTING = "正在连接…"
private const val AC_OFF = "当前离线"
private const val AC_SLEEP = "这台电脑当前离线（合盖或关机时 Familiar 会暂停）"

/** 顶部「运行主机（Agent Computer）」状态卡（D4 + D11）：主线只有一条——现在连的是哪台电脑、通不通、点一下换一台。
 *  主机名取 machine.uninstall_info 的 name（卸载确认用的同一个名字，用户认得）；没连上时不显示名字（旧的已作废，别骗人）。
 *  未连接时说明这台电脑可能是合盖休眠（A02 在 CoreClient 里区分休眠与网络不通，这里先按「连不上就明说会暂停」措辞，不猜原因）。 */
@Composable
internal fun AgentComputerCard(onSwitch: () -> Unit) {
    val g = LocalGraph.current
    val conn by g.client.state.collectAsStateWithLifecycle()
    val connected = conn is ConnState.Connected
    val host = rememberLoader(connected) { if (!connected) null else runCatching { g.client.request("machine.uninstall_info").str("name") }.getOrNull() }
    val name = host.data?.takeIf { it.isNotBlank() }
    val state = when {
        connected -> AC_ON
        conn is ConnState.Connecting || conn is ConnState.Waiting -> AC_CONNECTING
        else -> AC_OFF
    }
    MuseCard(padding = PaddingValues(0.dp)) {
        Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp)) {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Icon(FamiliarIcons.monitor, null, Modifier.size(20.dp), tint = Muse.textSecondary)
                Spacer(Modifier.size(12.dp))
                Column(Modifier.weight(1f)) {
                    Text(AC_TITLE, style = MuseType.cardTitle)
                    // 主机名只说当前这台：换主机后旧名字要等新主机连上才出现，不拿旧名字冒充新主机
                    (name?.takeIf { connected }?.let { "$it · $AC_RUNNING" })?.let {
                        Text(it, style = MuseType.caption.copy(color = Muse.textSecondary), maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(top = 2.dp))
                    }
                }
                Pill(AC_SWITCH, onSwitch, kind = PillKind.Ghost, compact = true)
            }
            Row(Modifier.padding(top = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.size(6.dp).background(if (connected) Muse.success else Muse.textTertiary, CircleShape))
                Spacer(Modifier.size(6.dp))
                Text(state, style = MuseType.caption.copy(color = if (connected) Muse.textSecondary else Muse.textTertiary))
            }
            if (!connected) Text(AC_SLEEP, style = MuseType.caption.copy(color = Muse.textTertiary), modifier = Modifier.padding(top = 4.dp))
        }
    }
}

private fun devOf(d: JsonObject) = DeviceGroups.Dev(
    nodeId = d.str("node_id").orEmpty(), name = d.str("name").orEmpty(),
    family = d.str("device_family") ?: if ((d.str("platform") ?: "android") == "android") "phone" else "computer",
    platform = d.str("platform").orEmpty(), online = d.bool("online") == true,
    lastSeen = d.str("last_seen_at")?.toDoubleOrNull()?.toLong() ?: 0L,
)

private fun nameOf(d: JsonObject?): String = d?.str("name")?.trim()?.takeIf { it.isNotEmpty() } ?: tr(R.string.unnamed_device)
/** 缺 device_family 时按 platform 推（同 Core default_family：android→手机，其余→电脑）；合成的本机行（d == null）是这台 Android 手机 */
private fun isPhone(d: JsonObject?): Boolean = (d?.str("device_family") ?: if ((d?.str("platform") ?: "android") == "android") "phone" else "computer") == "phone"
private fun familyOf(d: JsonObject?): String = tr(if (isPhone(d)) R.string.family_phone else R.string.family_computer)
/** §4.4：本设备恒为在线；离线有时间写「{时间}在线」，没有写「离线」 */
/** settings-permissions SP-22：其他设备最近一次上报的系统授权（node.register permissions），只读；同 web Devices.tsx permsOf。
 *  没报过或只有不认识的键 → null（不显示这一行）；全开 →「都已开启」；否则「缺少：屏幕录制、通知」 */
private val PERM_LABEL = listOf(
    "screen_recording" to R.string.perm_screen_recording, "full_disk_access" to R.string.perm_full_disk_access,
    "accessibility" to R.string.perm_accessibility, "automation" to R.string.perm_automation,
    "notifications" to R.string.np_notifications, "location" to R.string.np_location, "calendar" to R.string.np_calendar,
    "contacts" to R.string.np_contacts, "background" to R.string.np_background,
)
private fun permsOf(d: JsonObject?): String? {
    val p = d?.get("permissions") as? JsonObject ?: return null
    val known = PERM_LABEL.filter { (k, _) -> k in p }
    if (known.isEmpty()) return null
    val miss = known.filter { (k, _) -> p.str(k) != "granted" }.map { tr(it.second) }
    return if (miss.isEmpty()) tr(R.string.device_perms_all) else tr(R.string.device_perms_missing_fmt, miss.joinToString(tr(R.string.device_perms_sep)))
}

private fun statusOf(d: JsonObject?, mine: Boolean): String = when {
    mine || d?.bool("online") == true -> tr(R.string.online)
    else -> d?.str("last_seen_at")?.takeIf { it.isNotBlank() }?.let { tr(R.string.dev_last_seen_fmt, fmtTime(it)) } ?: tr(R.string.offline)
}

/** devices.list → 本设备 / 其他设备 / 以前的设备；其他设备在线在前、再按最近在线倒序、同时间按名称（§4.6），每个 node_id 一行（DeviceGroups） */
@Composable
private fun rememberDevices(): Loader<DeviceList> {
    val g = LocalGraph.current
    val l = rememberLoader {
        val r = g.client.request("devices.list")
        val me = r.str("this_node_id")?.takeIf { it.isNotBlank() } ?: g.nodeId
        val all = r.objs("devices")
        val byId = all.associateBy { it.str("node_id").orEmpty() }
        val a = DeviceGroups.arrange(all.map(::devOf), me, System.currentTimeMillis())
        fun objs(rows: List<DeviceGroups.Dev>) = rows.mapNotNull { byId[it.nodeId] }
        // devices.removed：已移除但还留着它传来数据的设备（devices.list 不列已移除的）；老 Core 没有这个方法就当没有
        val removed = runCatching { g.client.request("devices.removed").objs("devices") }.getOrDefault(emptyList())
        DeviceList(me, all.firstOrNull { it.str("node_id") == me }, objs(a.others), objs(a.past), all, removed)
    }
    ReloadOn(l, "devices.updated")
    return l
}

@Composable
fun DevicesPage(onOpen: (String) -> Unit) {
    val g = LocalGraph.current
    val l = rememberDevices()
    val d = l.data
    if (d == null && l.error != null) {
        Placeholder(tr(R.string.no_devices_found), tr(R.string.retry), l::reload)
        LoginSecurityRows(othersCount = 0)
        return
    }
    AgentComputerCard(onSwitch = { onOpen("own-machine") }) // 顶部：运行主机状态 + 切换主机（D4 + D11）
    Spacer(Modifier.size(16.dp))
    AddDeviceButton()
    Text(tr(R.string.this_device), style = MuseType.section, modifier = Modifier.padding(bottom = 8.dp))
    DevGroup {
        if (d == null) SkelRow()
        else DeviceRow(d.mine, mine = true, fallbackName = g.displayName) { onOpen("device:${d.me}") }
    }
    LoginSecurityRows(othersCount = d?.others?.size ?: 0) // 退出登录 / 退出所有其他设备（ui/LoginSecurity.kt）
    Text(tr(R.string.other_devices), style = MuseType.section, modifier = Modifier.padding(top = 16.dp, bottom = 8.dp))
    DevGroup {
        when {
            d == null -> SkelRow()
            d.others.isEmpty() -> Text(tr(if (d.past.isEmpty()) R.string.no_other_devices else R.string.no_recent_devices), style = MuseType.body, color = Muse.textTertiary,
                modifier = Modifier.fillMaxWidth().heightIn(min = 56.dp).padding(horizontal = 16.dp, vertical = 18.dp))
            else -> d.others.forEachIndexed { i, x ->
                if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
                DeviceRow(x, mine = false) { onOpen("device:${x.str("node_id")}") }
            }
        }
    }
    if (d != null && d.past.isNotEmpty()) {
        var open by remember { mutableStateOf(false) }
        Row(Modifier.fillMaxWidth().heightIn(min = 48.dp).clickable(role = Role.Button) { open = !open }.padding(top = 16.dp, bottom = 8.dp),
            verticalAlignment = Alignment.CenterVertically) {
            Text(tr(R.string.dev_past_fmt, d.past.size), style = MuseType.section, modifier = Modifier.weight(1f))
            Icon(FamiliarIcons.expand, null, Modifier.size(20.dp).rotate(if (open) 180f else 0f), tint = Muse.textTertiary)
        }
        if (open) DevGroup {
            d.past.forEachIndexed { i, x ->
                if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
                DeviceRow(x, mine = false) { onOpen("device:${x.str("node_id")}") }
            }
        }
    }
    if (d != null && d.removed.isNotEmpty()) {
        Text(tr(R.string.purge_removed_devices), style = MuseType.section, modifier = Modifier.padding(top = 16.dp, bottom = 8.dp))
        DevGroup {
            d.removed.forEachIndexed { i, x ->
                if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
                RemovedRow(x) { onOpen("device:${x.str("node_id")}") }
            }
        }
    }
    PhoneTasksGroup() // 手机上在途的任务（ui/PhoneTasksGroup.kt）：有才显示
    NetworkModeGroup() // 联网方式（本文件末尾）：用户 11-01 定放回设备页，普通用户能看到能选
}

@Composable
private fun DevGroup(content: @Composable () -> Unit) { MuseCard(padding = PaddingValues(0.dp)) { content() } }

@Composable
private fun SkelRow() {
    Row(Modifier.fillMaxWidth().heightIn(min = 64.dp).padding(horizontal = 16.dp), verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.size(20.dp).background(Muse.fill, RoundedCornerShape(6.dp)))
        Column(Modifier.padding(start = 12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Box(Modifier.size(120.dp, 12.dp).background(Muse.fill, RoundedCornerShape(6.dp)))
            Box(Modifier.size(72.dp, 10.dp).background(Muse.fill, RoundedCornerShape(5.dp)))
        }
    }
}

@Composable
private fun StatusText(d: JsonObject?, mine: Boolean, style: androidx.compose.ui.text.TextStyle) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        if (mine || d?.bool("online") == true) { Box(Modifier.size(6.dp).background(Muse.success, CircleShape)); Spacer(Modifier.size(6.dp)) }
        Text(statusOf(d, mine), style = style)
    }
}

/** §4.1：图标 + 名称 / 「手机 · 在线」两行 + 右箭头，整行可点；读屏读「名称，类型，状态」 */
@Composable
private fun DeviceRow(d: JsonObject?, mine: Boolean, fallbackName: String? = null, onClick: () -> Unit) {
    val name = if (d == null && fallbackName != null) fallbackName else nameOf(d)
    // Core 的 behind：这台的版本比现在发布的旧（ota-sync.md），不打扰地标一行
    val behind = if (d?.bool("behind") == true) d.str("latest_version")?.takeIf { it.isNotBlank() }
        ?.let { tr(R.string.dev_behind_latest_fmt, it) } ?: tr(R.string.dev_behind) else null
    val label = tr(R.string.dev_row_desc_fmt, name, familyOf(d), statusOf(d, mine) + (behind?.let { " · $it" } ?: ""))
    Row(
        Modifier.fillMaxWidth().heightIn(min = 64.dp).clickable(role = Role.Button, onClick = onClick)
            .clearAndSetSemantics { contentDescription = label; role = Role.Button }
            .padding(horizontal = 16.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(if (isPhone(d)) FamiliarIcons.phone else FamiliarIcons.monitor, null, Modifier.size(20.dp), tint = Muse.textSecondary)
        Column(Modifier.padding(start = 12.dp).weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(name, style = MuseType.list, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("${familyOf(d)} · ", style = MuseType.caption.copy(color = Muse.textTertiary))
                StatusText(d, mine, MuseType.caption.copy(color = Muse.textTertiary))
            }
            behind?.let { Text(it, style = MuseType.caption.copy(color = Muse.warn)) }
        }
        Icon(FamiliarIcons.chev, null, Modifier.size(20.dp), tint = Muse.textTertiary)
    }
}

private fun removedCount(d: JsonObject) = (d.long("observations") ?: 0L) + (d.long("sessions") ?: 0L)

@Composable
private fun RemovedRow(d: JsonObject, onClick: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = 64.dp).clickable(role = Role.Button, onClick = onClick).padding(horizontal = 16.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(if (isPhone(d)) FamiliarIcons.phone else FamiliarIcons.monitor, null, Modifier.size(20.dp), tint = Muse.textSecondary)
        Column(Modifier.padding(start = 12.dp).weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(nameOf(d), style = MuseType.list, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text(tr(R.string.purge_removed_row_fmt, fmtTime(d.str("removed_at")), removedCount(d)), style = MuseType.caption.copy(color = Muse.textTertiary))
        }
        Icon(FamiliarIcons.chev, null, Modifier.size(20.dp), tint = Muse.textTertiary)
    }
}

/** 删除这台设备传来的数据：先 devices.purge_data 预览（每类几条、样本，只列不删的单独写），用户确认才带 confirm + expect 删 */
@Composable
private fun PurgeDialog(nodeId: String, name: String, onDismiss: () -> Unit, onDone: () -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var pv by remember { mutableStateOf<JsonObject?>(null) }
    var failed by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var gen by remember { mutableStateOf(0) }
    LaunchedEffect(nodeId, gen) {
        pv = null; failed = false
        runCatching { g.client.request("devices.purge_data", jsonOf("node_id" to nodeId)).obj("preview") }
            .onSuccess { pv = it; failed = it == null }.onFailure { failed = true }
    }
    val p = pv
    val total = DevicePurge.total(p)
    AlertDialog(
        onDismissRequest = { if (!busy) onDismiss() },
        title = { Text(tr(R.string.purge_title_fmt, name), style = MuseType.cardTitle) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                when {
                    failed -> Text(tr(R.string.purge_load_failed), style = MuseType.body, color = Muse.textSecondary)
                    p == null -> Text(tr(R.string.purge_counting), style = MuseType.body, color = Muse.textSecondary)
                    total == 0L -> Text(tr(R.string.purge_nothing), style = MuseType.body)
                    else -> {
                        Text(tr(R.string.purge_will_delete), style = MuseType.body)
                        for (c in DevicePurge.rows(p, "delete")) {
                            Column {
                                Text(tr(R.string.purge_row_fmt, c.label?.let { tr(it) } ?: c.key, c.count), style = MuseType.body)
                                if (c.samples.isNotEmpty()) Text(tr(R.string.purge_sample_fmt, c.samples.take(3).joinToString(tr(R.string.purge_sample_sep))),
                                    style = MuseType.caption.copy(color = Muse.textTertiary), maxLines = 3, overflow = TextOverflow.Ellipsis)
                            }
                        }
                        val keep = DevicePurge.rows(p, "keep")
                        if (keep.isNotEmpty()) {
                            Text(tr(R.string.purge_will_keep), style = MuseType.body, color = Muse.textSecondary)
                            for (c in keep) Text(tr(R.string.purge_row_fmt, c.label?.let { tr(it) } ?: c.key, c.count), style = MuseType.body, color = Muse.textSecondary)
                        }
                        Text(tr(R.string.purge_only_this), style = MuseType.caption.copy(color = Muse.textTertiary))
                    }
                }
            }
        },
        confirmButton = {
            if (failed) TextButton({ gen++ }) { Text(tr(R.string.retry), color = Muse.accent) }
            else if (p != null && total > 0) TextButton({
                busy = true
                scope.launch {
                    val r = runCatching { g.client.request("devices.purge_data", jsonOf("node_id" to nodeId, "confirm" to true, "expect" to DevicePurge.expect(p))) }
                    busy = false
                    val code = (r.exceptionOrNull() as? dev.yoli.pam.net.RpcException)?.code
                    when {
                        r.isSuccess -> { snack.show(tr(R.string.purge_done)); onDone() }
                        code == "changed" -> { snack.show(tr(R.string.purge_changed)); gen++ }
                        code == "no_space" -> snack.show(tr(R.string.purge_no_space))
                        code == "busy" -> snack.show(tr(R.string.purge_busy))
                        else -> snack.show(tr(R.string.purge_failed))
                    }
                }
            }, enabled = !busy) { Text(tr(R.string.purge_delete), color = Muse.destructive) }
        },
        dismissButton = { TextButton(onDismiss, enabled = !busy) { Text(tr(R.string.cancel), color = Muse.text) } },
        containerColor = Muse.surface,
    )
}

/** 已移除但还留着它传来数据的设备：只能删数据，不能重命名或恢复 */
@Composable
private fun RemovedDetail(d: JsonObject, onBack: () -> Unit) {
    var ask by remember { mutableStateOf(false) }
    val nodeId = d.str("node_id").orEmpty()
    SettingsShell(nameOf(d), onBack) {
        DevGroup {
            KvRow(tr(R.string.device_type)) { Text(familyOf(d), style = MuseType.body) }
            HorizontalDivider(color = Muse.divider, thickness = 1.dp)
            KvRow(tr(R.string.device_status)) { Text(tr(R.string.purge_removed_at_fmt, fmtTime(d.str("removed_at"))), style = MuseType.body) }
        }
        Spacer(Modifier.size(16.dp))
        DevGroup { ActRow(tr(R.string.purge_action), color = Muse.destructive) { ask = true } }
        Text(tr(R.string.purge_removed_note), style = MuseType.caption.copy(color = Muse.textTertiary), modifier = Modifier.padding(top = 8.dp, start = 16.dp, end = 16.dp))
    }
    if (ask) PurgeDialog(nodeId, nameOf(d), onDismiss = { ask = false }, onDone = { ask = false; onBack() })
}

/** §5 设备详情：名称在标题中，信息卡列出类型、状态和授权。 */
@Composable
fun DeviceDetailPage(nodeId: String, onBack: () -> Unit, onOpen: (String) -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val l = rememberDevices()
    val list = l.data
    val mine = list != null && nodeId == list.me
    val d = list?.let { if (mine) it.mine else it.all.firstOrNull { x -> x.str("node_id") == nodeId } }
    val gone = list?.takeIf { d == null && !mine }?.removed?.firstOrNull { it.str("node_id") == nodeId }
    LaunchedEffect(list, d, gone) { if (list != null && d == null && gone == null && !mine) onBack() } // 已被移除且没留数据，或不存在：回列表
    if (gone != null) { RemovedDetail(gone, onBack); return }
    var dlg by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    val name = if (d == null && mine) g.displayName else nameOf(d)
    SettingsShell(if (list == null) (if (l.error != null) tr(R.string.devices) else "") else name, onBack) {
        if (list == null && l.error != null) { Placeholder(tr(R.string.no_devices_found), tr(R.string.retry), l::reload); return@SettingsShell } // §5.1：失败且无缓存，同列表页
        if (list == null) { DevGroup { SkelRow() }; return@SettingsShell }
        DevGroup {
            KvRow(tr(R.string.device_type)) { Text(familyOf(d), style = MuseType.body) }
            HorizontalDivider(color = Muse.divider, thickness = 1.dp)
            KvRow(tr(R.string.device_status)) { StatusText(d, mine, MuseType.body) }
            val perms = if (mine) null else permsOf(d)
            if (perms != null) {
                HorizontalDivider(color = Muse.divider, thickness = 1.dp)
                KvRow(tr(R.string.device_perms)) { Text(perms, style = MuseType.body) }
            }
        }
        Spacer(Modifier.size(16.dp))
        DevGroup {
            ActRow(tr(R.string.rename), chev = true) { dlg = "rename" }
            if (mine) {
                HorizontalDivider(color = Muse.divider, thickness = 1.dp)
                ActRow(tr(R.string.manage_permissions), chev = true) { onOpen("permissions") }
                HorizontalDivider(color = Muse.divider, thickness = 1.dp)
                ActRow(tr(R.string.purge_action), color = Muse.destructive) { dlg = "purge" }
            } else {
                HorizontalDivider(color = Muse.divider, thickness = 1.dp)
                ActRow(tr(R.string.remove_device), color = Muse.destructive) { dlg = "remove" }
            }
        }
    }
    if (dlg == "rename") RenameDialog((d?.str("name") ?: if (mine) g.displayName else "").trim(), onDismiss = { dlg = null }) { v, done ->
        scope.launch {
            val ok = runCatching { g.client.request("devices.rename", jsonOf("node_id" to nodeId, "name" to v)) }.isSuccess
            if (ok) { snack.show(tr(R.string.renamed)); dlg = null; l.reload() } else snack.show(tr(R.string.rename_failed))
            done()
        }
    }
    if (dlg == "purge") PurgeDialog(nodeId, name, onDismiss = { dlg = null }, onDone = { dlg = null; l.reload() })
    if (dlg == "remove") AlertDialog(
        onDismissRequest = { if (!busy) dlg = null },
        title = { Text(tr(R.string.remove_confirm_title_fmt, name), style = MuseType.cardTitle, maxLines = 2, overflow = TextOverflow.Ellipsis) },
        text = { Text(tr(R.string.remove_confirm_body), style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.verticalScroll(rememberScrollState())) },
        confirmButton = {
            TextButton({
                busy = true
                scope.launch {
                    val ok = runCatching { g.client.request("devices.remove", jsonOf("node_id" to nodeId)) }.isSuccess
                    busy = false; dlg = null
                    if (ok) { snack.show(tr(R.string.removed)); onBack() } else snack.show(tr(R.string.remove_failed))
                }
            }, enabled = !busy) { Text(tr(R.string.remove), color = Muse.destructive) }
        },
        dismissButton = { TextButton({ dlg = null }, enabled = !busy) { Text(tr(R.string.cancel), color = Muse.text) } },
        containerColor = Muse.surface,
    )
}

@Composable
private fun KvRow(key: String, value: @Composable () -> Unit) {
    Row(Modifier.fillMaxWidth().heightIn(min = 56.dp).padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(key, style = MuseType.body.copy(color = Muse.textSecondary), modifier = Modifier.width(80.dp))
        Box(Modifier.weight(1f)) { value() }
    }
}

@Composable
private fun ActRow(label: String, chev: Boolean = false, color: androidx.compose.ui.graphics.Color = Muse.text, onClick: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = 56.dp).clickable(onClickLabel = label, role = Role.Button, onClick = onClick).padding(horizontal = 16.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(label, style = MuseType.body.copy(color = color), modifier = Modifier.weight(1f))
        if (chev) Icon(FamiliarIcons.chev, null, Modifier.size(20.dp), tint = Muse.textTertiary)
    }
}

/** §6 重命名：预填当前名称并全选（未命名设备没有名称可填，输入框为空、显示占位「未命名设备」）；去首尾空白后 1-40 字，空时「保存」置灰；失败保留输入 */
@Composable
private fun RenameDialog(initial: String, onDismiss: () -> Unit, onSave: (String, () -> Unit) -> Unit) {
    var v by remember { mutableStateOf(TextFieldValue(initial, TextRange(0, initial.length))) }
    var busy by remember { mutableStateOf(false) }
    val focus = remember { FocusRequester() }
    LaunchedEffect(Unit) { focus.requestFocus() }
    val name = v.text.trim()
    val ok = name.length in 1..40 && !busy
    AlertDialog(
        onDismissRequest = { if (!busy) onDismiss() },
        title = { Text(tr(R.string.rename_device), style = MuseType.cardTitle) },
        text = {
            OutlinedTextField(v, { if (it.text.length <= 40) v = it }, readOnly = busy, singleLine = true, textStyle = MuseType.body,
                placeholder = { Text(tr(R.string.unnamed_device), style = MuseType.body, color = Muse.textTertiary) },
                modifier = Modifier.fillMaxWidth().focusRequester(focus))
        },
        confirmButton = {
            TextButton({ busy = true; onSave(name) { busy = false } }, enabled = ok) { Text(tr(R.string.save), color = if (ok) Muse.accent else Muse.textTertiary) }
        },
        dismissButton = { TextButton(onDismiss, enabled = !busy) { Text(tr(R.string.cancel), color = Muse.text) } },
        containerColor = Muse.surface,
    )
}

/** §7.4 这台设备已从 Familiar 移除：整屏说明 + 「重新连接」（Graph.rejoin 带 rejoin 登录）+ 扫码 / 粘贴加入链接 */
@Composable
fun DeviceRemovedScreen() {
    val g = LocalGraph.current
    val scope = rememberCoroutineScope()
    var busy by remember { mutableStateOf(false) }
    var issue by remember { mutableStateOf<Int?>(null) }
    PageState(PageKind.Info, tr(R.string.device_removed_title),
        modifier = Modifier.fillMaxSize().background(Muse.bg).safeDrawingPadding().verticalScroll(rememberScrollState())) {
        Pill(tr(if (busy) R.string.cb_reconnecting else R.string.reconnect), {
            busy = true
            issue = null
            scope.launch {
                try {
                    g.rejoin()
                } catch (e: kotlinx.coroutines.CancellationException) {
                    throw e
                } catch (_: dev.yoli.pam.net.JoinRequiredException) {
                    issue = R.string.dev_rejoin_link
                } catch (_: Exception) {
                    issue = R.string.dev_rejoin_failed
                } finally {
                    busy = false
                }
            }
        }, Modifier.padding(top = 16.dp), kind = PillKind.Primary, enabled = !busy)
        issue?.let {
            Text(tr(it), style = MuseType.caption, color = Muse.destructive, textAlign = TextAlign.Center,
                modifier = Modifier.padding(top = 8.dp).semantics { liveRegion = LiveRegionMode.Polite })
        }
        JoinEntry(kind = PillKind.Secondary, enabled = !busy, onActed = { issue = null })
        // 装的是别人转来的包、连进了别人的 Familiar：丢掉原来那台，回首开页配自己的（Graph.useOwnFamiliar）
        Pill(tr(R.string.device_own_familiar), { g.useOwnFamiliar() }, Modifier.padding(top = 8.dp), kind = PillKind.Ghost, enabled = !busy)
        Text(tr(R.string.device_own_familiar_note), style = MuseType.caption, color = Muse.textSecondary,
            textAlign = TextAlign.Center, modifier = Modifier.padding(top = 4.dp))
    }
}

/** 连到的 Familiar 不是这台设备加入的那台（ConnState.WrongCore）：整屏问一次，固定控件文本、没有说明文案（docs/design/one-core-per-user.md）。
 *  「继续用原来的 Familiar」回原来那台；「换到这个 Familiar」绑到刚连到的这台（中继地址换不了 HTTP 登录，给「重新加入（回首启）」）；
 *  所有情况都保留「扫码或粘贴加入链接」的脱困路（同 web WrongCore 的 D7），中继上不会只剩「继续用原来的」死循环。 */
@Composable
fun WrongCoreScreen(base: String?) {
    val g = LocalGraph.current
    val canSwitch = !base.isNullOrBlank() && !dev.yoli.pam.net.AuthApi.isRelay(base)
    PageState(PageKind.Info, tr(R.string.wrong_core_title), null, tr(R.string.wrong_core_keep), { g.keepBound() },
        Modifier.background(Muse.bg), actionKind = PillKind.Primary) {
        if (canSwitch) {
            Pill(tr(R.string.wrong_core_switch), { g.switchHere(base) }, Modifier.padding(top = 8.dp), kind = PillKind.Ghost)
        } else {
            Pill(tr(R.string.wrong_core_rejoin), { g.useOwnFamiliar() }, Modifier.padding(top = 8.dp), kind = PillKind.Ghost)
        }
        JoinEntry(kind = PillKind.Ghost)
    }
}

/** 协议版本对不上（ConnState.Outdated）：说清该升级哪一端，升级后点重试 */
@Composable
fun VersionMismatchScreen(side: String) {
    val g = LocalGraph.current
    val core = side == "core"
    PageState(PageKind.Info, tr(if (core) R.string.ci_outdated_core_title else R.string.ci_outdated_app_title),
        tr(if (core) R.string.ci_outdated_core_body else R.string.ci_outdated_app_body), tr(R.string.retry), {
        g.client.reconnectNow(user = true)
    }, Modifier.background(Muse.bg), actionKind = PillKind.Primary)
}

/** 开发者选项 / 设置 › 设备「联网方式」：局域网和公网（默认）/ 只用局域网；切到只局域网先确认（经公网连着会马上断开）。
 *  原在 ui/LoginApproval.kt，随 6 位确认页删除拆到这里（普通用户在设备页就能看到、能选）。 */
@Composable
fun NetworkModeGroup() {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var rtt by remember { mutableStateOf<Long?>(null) }
    val l = rememberLoader {
        val t0 = System.currentTimeMillis()
        g.client.request("network.get").also { rtt = System.currentTimeMillis() - t0 }
    }
    ReloadOn(l, "network.updated")
    val n = l.data ?: return
    val mode = n.str("mode") ?: "public"
    if (n.bool("public_available") != true && mode == "public") return
    var ask by remember { mutableStateOf(false) }
    fun set(m: String) = scope.launch {
        val ok = runCatching { g.client.request("network.set", jsonOf("mode" to m)) }.isSuccess
        snack.show(tr(if (ok) R.string.saved else R.string.net_save_failed)); if (ok) l.reload()
    }
    @Composable fun opt(m: String, title: Int, sub: Int) {
        Row(Modifier.fillMaxWidth().heightIn(min = 64.dp).background(if (m == mode) Muse.accentSoft else Muse.surface)
            .selectable(selected = m == mode, role = Role.RadioButton) { if (m != mode) { if (m == "lan") ask = true else set(m) } }
            .padding(horizontal = 16.dp, vertical = 12.dp), verticalAlignment = Alignment.Top) {
            Row(Modifier.width(28.dp)) { if (m == mode) Icon(FamiliarIcons.check, null, Modifier.size(18.dp), tint = Muse.accent) }
            Column(Modifier.weight(1f)) {
                Text(tr(title), style = MuseType.body)
                Text(tr(sub), style = MuseType.caption, color = if (m == mode) Muse.textSecondary else Muse.textTertiary)
            }
        }
    }
    Text(tr(R.string.net_mode), style = MuseType.section, modifier = Modifier.padding(top = 16.dp, bottom = 8.dp))
    // 这台手机现在经哪条路连着、往返多久（launch-plan §7.4「已连接 · 局域网 38 ms」）
    val base = dev.yoli.pam.net.AuthApi.normalize(g.store.session()?.coreUrl ?: "")
    val via = tr(when (dev.yoli.pam.net.AuthApi.urlKind(base)) { // 按地址类型，不认具体入口
        "public" -> R.string.net_via_public
        "relay" -> R.string.net_via_relay
        "tailscale" -> R.string.net_via_tailscale
        else -> R.string.net_via_lan
    })
    Text(rtt?.let { tr(R.string.net_now_rtt_fmt, via, it) } ?: tr(R.string.net_now_fmt, via),
        style = MuseType.caption.copy(color = Muse.textTertiary), modifier = Modifier.padding(bottom = 8.dp))
    MuseCard(modifier = Modifier.selectableGroup(), padding = PaddingValues(0.dp)) {
        opt("public", R.string.net_public, R.string.net_public_sub)
        HorizontalDivider(color = Muse.divider, thickness = 1.dp)
        opt("lan", R.string.net_lan, R.string.net_lan_sub)
    }
    if (ask) AlertDialog(
        onDismissRequest = { ask = false },
        title = { Text(tr(R.string.net_lan_confirm_title), style = MuseType.cardTitle) },
        text = { Text(tr(if (n.bool("via_public") == true) R.string.net_lan_confirm_via_public else R.string.net_lan_confirm_body), style = MuseType.body, color = Muse.textSecondary) },
        confirmButton = { TextButton(onClick = { ask = false; set("lan") }) { Text(tr(R.string.net_lan)) } },
        dismissButton = { TextButton(onClick = { ask = false }) { Text(tr(R.string.cancel)) } },
    )
}
