// 设置 › 服务 › 设备通知：管手机通知的读取（主动消息、让 Familiar 读 / 清通知都在用）。
// 没连接：同意框 →「允许访问通知？」说明页 → 通知使用权（11+ 详情页，10 列表页高亮）→ 回来检测，授权了就完成连接。
// 已连接：系统权限（通知使用权 + 「打开系统设置」）、读取范围（所有 App / 指定的 App，逐个勾选）、在后台运行（电池优化豁免）、
//   「无法在后台稳定运行？」→ 保活教学、断开连接。同意状态和读取范围存在 NotifyReadPrefs，通知读取（node/NotificationCommands.visible）只认它。
// 列表页（ConnectorsScreen）末尾的「本机 › 设备通知」一行是这里的 DeviceNotificationsRows。
package dev.yoli.pam.ui

import android.app.Activity
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CheckboxDefaults
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.lifecycle.compose.LifecycleResumeEffect
import dev.yoli.pam.R
import dev.yoli.pam.notify.KeepAlive
import dev.yoli.pam.notify.NotifyReadPrefs
import dev.yoli.pam.notify.SystemPerms
import dev.yoli.pam.tr

const val DEVICE_NOTIFICATIONS = "device_notifications"

/** 本机服务同意框 C14（照 Muse LocalConnectorConsentDialog） */
@Composable
fun LocalConsentDialog(onDismiss: () -> Unit, onContinue: () -> Unit) {
    Dialog(onDismiss) {
        MuseCard(elevated = true) {
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Text(tr(R.string.dn_title), style = MuseType.cardTitle)
                Text(tr(R.string.dn_consent_body_agent), style = MuseType.body)
                Text(tr(R.string.dn_consent_hint), style = MuseType.caption, modifier = Modifier.padding(bottom = 8.dp))
                Pill(tr(R.string.dn_connect), onContinue, Modifier.fillMaxWidth(), kind = PillKind.Primary)
                Pill(tr(R.string.dn_go_settings), onContinue, Modifier.fillMaxWidth())
            }
        }
    }
}

@Composable
fun DeviceNotificationsScreen(initial: String = "", onBack: () -> Unit) {
    val ctx = LocalContext.current
    val p = remember { NotifyReadPrefs.get(ctx) }
    // initial：access / keepalive（debug 直接打开某一步）；空 = 按是否已连接
    var page by remember { mutableStateOf(initial.ifEmpty { if (p.connected) "detail" else "consent" }) }
    when (page) {
        "access" -> DeviceAccessScreen(onBack = { page = "consent" }) { page = "detail" }
        "keepalive" -> KeepAliveScreen { page = "detail" }
        "detail" -> DeviceDetail(onBack, onKeepAlive = { page = "keepalive" }) { page = "consent" }
        else -> SettingsShell(tr(R.string.dn_title), onBack) {
            LocalConsentDialog(onDismiss = onBack) { page = "access" }
        }
    }
}

/** 系统授权说明页 C15：「允许访问通知？」→ 打开通知使用权。回来检测，授权了就完成连接 */
@Composable
private fun DeviceAccessScreen(onBack: () -> Unit, onDone: () -> Unit) {
    val ctx = LocalContext.current
    val p = remember { NotifyReadPrefs.get(ctx) }
    val app = tr(R.string.app_name)
    var asked by remember { mutableStateOf(false) }
    var resume by remember { mutableIntStateOf(0) }
    LifecycleResumeEffect(Unit) { resume++; onPauseOrDispose {} }
    LaunchedEffect(resume) {
        if (asked && SystemPerms.isListenerGranted(ctx)) {
            p.consent = true
            p.enabled = true
            onDone()
        }
    }
    SettingsShell(tr(R.string.dn_access_title_short), onBack) {
        MuseCard(Modifier.padding(top = 40.dp)) {
            Column(Modifier.fillMaxWidth().padding(8.dp), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(14.dp)) {
                MuseAvatar(size = 56)
                Text(tr(R.string.dn_access_title), style = MuseType.groupTitle)
                Text(tr(R.string.dn_access_body, app), style = MuseType.caption)
                Pill(tr(R.string.dn_continue), {
                    // 系统里早就授过通知使用权（升级用户）：不用再跳系统页，点「继续」就是同意
                    if (SystemPerms.isListenerGranted(ctx)) { p.consent = true; p.enabled = true; onDone() }
                    else { asked = true; (ctx as? Activity)?.let(SystemPerms::openListenerSettings) }
                }, Modifier.fillMaxWidth(), kind = PillKind.Primary)
                Pill(tr(R.string.cancel), onBack, Modifier.fillMaxWidth())
            }
        }
    }
}

@Composable
private fun Group(content: @Composable () -> Unit) = MuseCard(padding = PaddingValues(0.dp)) { content() }

@Composable
private fun SwitchRow(label: String, checked: Boolean, onChange: (Boolean) -> Unit) = Row52(label, { onChange(!checked) }) {
    Switch(checked, onChange, colors = SwitchDefaults.colors(checkedTrackColor = Muse.accent, uncheckedTrackColor = Muse.fill, uncheckedBorderColor = Muse.divider, uncheckedThumbColor = Muse.textTertiary))
}

@Composable
private fun DeviceDetail(onBack: () -> Unit, onKeepAlive: () -> Unit, onDisconnected: () -> Unit) {
    val ctx = LocalContext.current
    val act = ctx as? Activity
    val snack = LocalSnack.current
    val p = remember { NotifyReadPrefs.get(ctx) }
    val version by p.version.collectAsState()
    val app = tr(R.string.app_name)
    var resume by remember { mutableIntStateOf(0) }
    LifecycleResumeEffect(Unit) { resume++; onPauseOrDispose {} }
    val granted = remember(resume) { SystemPerms.isListenerGranted(ctx) }
    val battery = remember(resume) { SystemPerms.isBatteryExempt(ctx) }
    val apps = remember { installedApps(ctx) }
    if (version < 0) return
    SettingsShell(tr(R.string.dn_title), onBack) {
        Section(tr(R.string.dn_sys))
        Group {
            Row52(tr(R.string.dn_access), null) {
                Text(tr(if (granted) R.string.dn_granted else R.string.dn_not_granted) + "  ", style = MuseType.caption)
                Text(tr(R.string.dn_open_settings), style = MuseType.caption.copy(color = Muse.text),
                    modifier = Modifier.clip(RoundedCornerShape(8.dp)).background(Muse.fill).clickable { act?.let(SystemPerms::openListenerSettings) }.padding(horizontal = 10.dp, vertical = 6.dp))
            }
            if (!granted) { HorizontalDivider(color = Muse.divider); Row52(tr(R.string.dn_check_again), { resume++ }) }
        }
        Section(tr(R.string.dn_scope_title, app))
        Group {
            RadioRow(tr(R.string.dn_scope_all), !p.selectedOnly) { p.selectedOnly = false }
            RadioRow(tr(R.string.dn_scope_selected), p.selectedOnly) { p.selectedOnly = true }
            if (p.selectedOnly) { // 勾上 = 读取；排除名单存本地
                HorizontalDivider(color = Muse.divider)
                val blocked = p.blockedApps
                apps.forEach { (pkg, label) ->
                    Row(Modifier.fillMaxWidth().clickable { p.blockedApps = if (pkg in blocked) blocked - pkg else blocked + pkg }.padding(horizontal = 8.dp),
                        verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(pkg !in blocked, null, colors = CheckboxDefaults.colors(checkedColor = Muse.accent))
                        Text(label, style = MuseType.body)
                    }
                }
            }
        }
        Spacer(Modifier.size(12.dp))
        // 在后台运行 = 电池优化豁免（系统里真正能查到的状态）
        Group { SwitchRow(tr(R.string.dn_run_bg), battery) { act?.let(SystemPerms::requestBatteryExempt) } }
        Spacer(Modifier.size(12.dp))
        Group {
            Row(Modifier.fillMaxWidth().clickable(onClick = onKeepAlive).padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) { Text(tr(R.string.dn_bg), style = MuseType.body); Text(tr(R.string.dn_bg_hint, app), style = MuseType.caption) }
                Icon(FamiliarIcons.chev, null, Modifier.size(16.dp), tint = Muse.textTertiary)
            }
        }
        Spacer(Modifier.size(12.dp))
        // 断开不再先确认（再连接就恢复）；系统通知使用权要用户自己去系统设置关，这句写在断开后的提示里（长提示）
        Group { Row52(tr(R.string.dn_disconnect), { p.enabled = false; snack.show(tr(R.string.dn_disconnected), long = true); onDisconnected() }) { Text(tr(R.string.dn_disconnect), style = MuseType.caption.copy(color = Muse.destructive)) } }
    }
}

/** 保活教学 D5（照豆包 KeepAliveGuideFragment）：关闭电池优化 + 按厂商跳自启动页并配分步说明 */
@Composable
private fun KeepAliveScreen(onBack: () -> Unit) {
    val ctx = LocalContext.current
    val act = ctx as? Activity
    val app = tr(R.string.app_name)
    var resume by remember { mutableIntStateOf(0) }
    LifecycleResumeEffect(Unit) { resume++; onPauseOrDispose {} }
    val battery = remember(resume) { SystemPerms.isBatteryExempt(ctx) }
    var failed by remember { mutableStateOf(false) }
    val steps = remember { KeepAlive.steps(android.os.Build.MANUFACTURER, app) }
    SettingsShell(tr(R.string.dn_keepalive), onBack) {
        Text(tr(R.string.dn_keepalive_intro), style = MuseType.body, modifier = Modifier.padding(4.dp))
        Spacer(Modifier.size(8.dp))
        Group {
            Row(Modifier.fillMaxWidth().clickable { act?.let(SystemPerms::requestBatteryExempt) }.padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f).padding(end = 12.dp)) { Text(tr(R.string.dn_battery), style = MuseType.body); Text(tr(R.string.dn_battery_sub, app), style = MuseType.caption) }
                Text(tr(if (battery) R.string.dn_set else R.string.dn_not_set) + " ›", style = MuseType.caption)
            }
        }
        Spacer(Modifier.size(12.dp))
        Group {
            Row(Modifier.fillMaxWidth().clickable { if (act == null || !SystemPerms.openAutostart(act)) failed = true }.padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) { Text(tr(R.string.dn_autostart), style = MuseType.body); Text(tr(R.string.dn_autostart_sub, app), style = MuseType.caption) }
                Icon(FamiliarIcons.chev, null, Modifier.size(16.dp), tint = Muse.textTertiary)
            }
            Column(Modifier.padding(start = 16.dp, end = 16.dp, bottom = 12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                steps.forEach { Text(it, style = MuseType.caption) }
                if (failed || !SystemPerms.hasAutostartPage()) Text(tr(R.string.dn_autostart_none_fmt, app), style = MuseType.caption.copy(color = Muse.destructive))
            }
        }
    }
}

/** 设置 › 服务 列表末尾：本机 › 设备通知。没连接「连接」、已连接「查看」、通知使用权没了「重新连接」 */
@Composable
fun DeviceNotificationsRows(search: String, onOpen: (String) -> Unit) {
    val ctx = LocalContext.current
    val p = remember { NotifyReadPrefs.get(ctx) }
    val v by p.version.collectAsState()
    val connected = remember(v) { p.connected }
    if (search.isNotEmpty() && !tr(R.string.dn_title).lowercase().contains(search)) return
    // 系统里授了通知使用权、但这里没同意 / 已断开：采集被挡着，行上直接写出来（点进去走同意流程）
    val blocked = remember(v) { !connected && SystemPerms.isListenerGranted(ctx) }
    Column {
        Section(tr(R.string.dn_your_device))
        MuseCard(padding = PaddingValues(0.dp)) {
            val go = { onOpen(DEVICE_NOTIFICATIONS) }
            Row52(tr(if (blocked) R.string.dn_blocked else R.string.dn_title), go, { IconTile(FamiliarIcons.bell) }) {
                Text(tr(if (!connected) R.string.dn_connect else if (SystemPerms.isListenerGranted(ctx)) R.string.dn_view else R.string.dn_reconnect),
                    style = MuseType.body.copy(color = Muse.accent), modifier = Modifier.clickable(onClick = go))
            }
        }
    }
}

@Composable
private fun RadioRow(label: String, selected: Boolean, onClick: () -> Unit) {
    Row(Modifier.fillMaxWidth().clickable(onClick = onClick).padding(horizontal = 4.dp), verticalAlignment = Alignment.CenterVertically) {
        androidx.compose.material3.RadioButton(selected, onClick, colors = androidx.compose.material3.RadioButtonDefaults.colors(selectedColor = Muse.accent))
        Text(label, style = MuseType.body)
    }
}

@Composable
private fun Row52(label: String, onClick: (() -> Unit)?, leading: (@Composable () -> Unit)? = null, trailing: @Composable () -> Unit = {}) {
    Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).then(if (onClick != null) Modifier.clickable(onClick = onClick) else Modifier).padding(horizontal = 16.dp),
        verticalAlignment = Alignment.CenterVertically) {
        if (leading != null) { leading(); Box(Modifier.size(12.dp)) }
        Text(label, style = MuseType.body, modifier = Modifier.weight(1f))
        trailing()
    }
}

@Composable
private fun Section(title: String) = Text(title, style = MuseType.section, modifier = Modifier.padding(start = 16.dp, top = 12.dp, bottom = 8.dp))

/** 服务行左侧图标块：和同页其他服务一样（32dp 圆角描边块 + 18dp 线性图标） */
@Composable
private fun IconTile(icon: androidx.compose.ui.graphics.vector.ImageVector) =
    Box(Modifier.size(32.dp).clip(RoundedCornerShape(8.dp)).background(Muse.surface).border(1.dp, Muse.divider, RoundedCornerShape(8.dp)), contentAlignment = Alignment.Center) {
        Icon(icon, null, Modifier.size(18.dp), tint = Muse.textSecondary)
    }
