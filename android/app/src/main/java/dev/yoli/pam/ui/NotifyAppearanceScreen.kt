// 设置 → 通知、设置 → 回复偏好（specs/settings-notify-appearance.md §3、§4）：共用固定页头和滚动内容栏。
// 通知：允许通知（显示值 = 本机偏好 且 系统已授权；授权状态写在这一行）+ 四类（与渠道 proactive / task_results / approvals / feed 对应，
// 渠道被系统关了显示“去开启”）+ 后台运行 + 只对这台设备生效 + 「推到系统通知的事」三选一（Core push.settings，所有设备共用）+ 「Familiar 什么时候主动找你」组（proactive-ui 的「主动消息」行，所有设备共用）。偏好写 pam_plain，键见 service/NotifyPrefs.kt。
package dev.yoli.pam.ui

import android.Manifest
import android.content.Context
import android.content.Intent
import android.os.Build
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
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
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.str
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import dev.yoli.pam.R
import dev.yoli.pam.service.Notifier
import dev.yoli.pam.service.NotifyPrefs
import dev.yoli.pam.tr

/** 设置页共用固定页头，内容避让键盘与系统导航栏 */
@Composable
fun CenteredSettingsShell(title: String, onBack: () -> Unit, right: (@Composable () -> Unit)? = null, content: @Composable () -> Unit) {
    Column(Modifier.fillMaxSize().background(Muse.bg)) {
        SubHead(title, onBack, right)
        Column(
            Modifier.fillMaxSize().navigationBarsPadding().imePadding().verticalScroll(rememberScrollState()).padding(horizontal = 20.dp, vertical = 8.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            Column(Modifier.widthIn(max = MuseType.CONTENT_MAX_DP.dp).fillMaxWidth()) {
                content()
                Spacer(Modifier.size(16.dp))
            }
        }
    }
}

@Composable
internal fun FamiliarSwitch(on: Boolean, label: String, enabled: Boolean, onChange: (Boolean) -> Unit) {
    Switch(on, { if (enabled) onChange(it) }, enabled = enabled, modifier = Modifier.semantics { contentDescription = label },
        colors = SwitchDefaults.colors(checkedTrackColor = Muse.brand, checkedThumbColor = Muse.onAccent, uncheckedTrackColor = Muse.fill,
            uncheckedBorderColor = Muse.textTertiary, uncheckedThumbColor = Muse.textTertiary))
}

/** 名称 + 说明（居左）+ 右侧控件 */
@Composable
private fun PrefRow(title: String, desc: String?, dim: Boolean = false, trailing: @Composable () -> Unit) {
    Row(Modifier.fillMaxWidth().heightIn(min = 60.dp).padding(horizontal = 16.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
        Column(Modifier.weight(1f)) {
            Text(title, style = MuseType.body.copy(color = if (dim) Muse.textTertiary else Muse.text))
            if (desc != null) Text(desc, style = MuseType.caption.copy(color = if (dim) Muse.textTertiary else Muse.textSecondary), modifier = Modifier.padding(top = 2.dp))
        }
        trailing()
    }
}

@Composable
private fun TurnOn(onClick: () -> Unit) {
    Text(tr(R.string.sna_turn_on), style = MuseType.body.copy(color = Muse.accent),
        modifier = Modifier.clickable(role = Role.Button, onClick = onClick).heightIn(min = 48.dp).padding(vertical = 12.dp))
}

@Composable
fun NotificationsPage(onBack: () -> Unit, onBackground: () -> Unit) {
    val ctx = LocalContext.current
    val sp = remember { ctx.getSharedPreferences(NotifyPrefs.FILE, Context.MODE_PRIVATE) }
    var tick by remember { mutableIntStateOf(0) }  // 回到前台 / 改了偏好时重读
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) { tick++ }
    // 系统授权、申请、首次引导里拒过后直接开系统设置：和「主动消息」页提示条共用一份（ProactiveScreen.kt rememberNotifPerm，PU-09）
    val perm = rememberNotifPerm(onGranted = { sp.edit().putBoolean(NotifyPrefs.KEY_ENABLED, true).apply(); tick++ })
    val sysOn = perm.on
    val undecided = perm.undecided
    val pref = remember(tick, sysOn) { sp.getBoolean(NotifyPrefs.KEY_ENABLED, true) }
    val master = pref && sysOn
    val put = { k: String, v: Boolean -> sp.edit().putBoolean(k, v).apply(); tick++ }
    CenteredSettingsShell(tr(R.string.row_notifications), onBack) {
        MuseCard(padding = PaddingValues(0.dp)) {
            val label = tr(R.string.allow_notif)
            PrefRow(label, if (!sysOn && !undecided) tr(R.string.sna_sys_off) else null) {
                if (!sysOn && !undecided) TurnOn(perm.request)
                else FamiliarSwitch(master, label, true) { v -> if (v && undecided) perm.request() else put(NotifyPrefs.KEY_ENABLED, v) }
            }
        }
        // 后台运行（电池优化等，KeepAliveGuide 页）：只有 Android 有，决定这台设备收不收得到通知，属于本机设置，放在“只对这台设备生效”之上；
        // 设置里只有这一个入口，所以留在通知页（spec §3.2 注）
        Spacer(Modifier.size(12.dp))
        MuseCard(padding = PaddingValues(0.dp)) {
            Row(Modifier.fillMaxWidth().heightIn(min = 56.dp).clickable(onClickLabel = tr(R.string.ob_entry), role = Role.Button, onClick = onBackground)
                .padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(tr(R.string.ob_entry), style = MuseType.body, modifier = Modifier.weight(1f))
                Icon(FamiliarIcons.chev, null, Modifier.size(20.dp), tint = Muse.textTertiary)
            }
        }
        Text(tr(R.string.sna_device_only), style = MuseType.caption, modifier = Modifier.padding(top = 8.dp))
        PushLevel()
        // 主动消息（频率、安静时段、话题）是设置根页「后台与主动」组里单独一行（Core settings.rows，SettingsRows.kt），这页只管推到系统通知的事
    }
}

/** 推到系统通知的事（docs/design/push.md）：Core 统一判定、所有设备共用；Core 太旧或没连上不显示 */
@Composable
private fun PushLevel() {
    val g = LocalGraph.current
    val ctx = LocalContext.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val conn by g.client.state.collectAsStateWithLifecycle()
    var level by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(conn is ConnState.Connected) {
        if (conn !is ConnState.Connected) return@LaunchedEffect
        level = try { g.client.request("push.settings").str("level") } catch (e: CancellationException) { throw e } catch (_: Exception) { null }
    }
    LaunchedEffect(Unit) { g.client.events.collect { if (it.event == "push.settings.updated") it.payload.str("level")?.let { l -> level = l } } }
    val cur = level ?: return
    val opts = listOf(
        "all" to R.string.push_level_all,
        "blocked" to R.string.push_level_blocked,
        "off" to R.string.push_level_off,
    )
    Text(tr(R.string.push_level_title), style = MuseType.section, modifier = Modifier.padding(top = 20.dp, bottom = 8.dp))
    MuseCard(padding = PaddingValues(0.dp), modifier = Modifier.selectableGroup()) {
        opts.forEachIndexed { i, (k, label) ->
            if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
            val sel = cur == k
            Row(Modifier.fillMaxWidth().heightIn(min = 56.dp)
                .background(if (sel) Muse.accentSoft else Muse.surface)
                .selectable(selected = sel, role = Role.RadioButton) {
                    if (sel) return@selectable
                    level = k
                    scope.launch {
                        try {
                            val r = g.client.request("push.settings.update", jsonOf("level" to k))
                            level = r.str("level") ?: k
                            NotifyPrefs.savePushClasses(ctx, r)
                        } catch (e: CancellationException) { throw e } catch (e: Exception) {
                            // 超时 / 掉线不等于没改成：以 Core 现在的值为准，Core 明确拒绝才退回
                            level = PrefRecon.settle(e, cur) { g.client.request("push.settings").also { NotifyPrefs.savePushClasses(ctx, it) }.str("level") }
                            if (level != k) snack.show(tr(R.string.push_level_failed))
                        }
                    }
                }
                .padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(tr(label), style = MuseType.body, modifier = Modifier.weight(1f))
                Box(Modifier.size(20.dp)) { if (sel) Icon(FamiliarIcons.check, null, Modifier.size(20.dp), tint = Muse.accent) }
            }
        }
    }
    Text(tr(R.string.push_level_foot), style = MuseType.caption, modifier = Modifier.padding(top = 8.dp))
}

/** 回复过程中再发消息（reply.prefs.get / update）：排队 = 排在这一轮后面；插入 = 下一步之前交给这一轮。存在主机上、所有设备共用 */
@Composable
private fun BusySendPref() {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val conn by g.client.state.collectAsStateWithLifecycle()
    val cur by ReplyPrefs.busySend.collectAsStateWithLifecycle()
    var loaded by remember { mutableStateOf(false) }
    LaunchedEffect(conn is ConnState.Connected) {
        if (conn !is ConnState.Connected) return@LaunchedEffect
        ReplyPrefs.load(g.client); loaded = true
    }
    if (!loaded) return
    Text(tr(R.string.busy_send_title), style = MuseType.section, modifier = Modifier.padding(top = 20.dp, bottom = 8.dp))
    MuseCard(padding = PaddingValues(0.dp), modifier = Modifier.selectableGroup()) {
        listOf(SteerLogic.QUEUE, SteerLogic.STEER).forEachIndexed { i, k ->
            if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
            val sel = cur == k
            Row(Modifier.fillMaxWidth().heightIn(min = 56.dp)
                .background(if (sel) Muse.accentSoft else Muse.surface)
                .selectable(selected = sel, role = Role.RadioButton) {
                    if (sel) return@selectable
                    val prev = cur
                    ReplyPrefs.set(k)
                    scope.launch {
                        try { ReplyPrefs.set(g.client.request("reply.prefs.update", jsonOf("busy_send" to k)).str("busy_send")) }
                        catch (e: CancellationException) { throw e } catch (e: Exception) {
                            val now = PrefRecon.settle(e, prev) { g.client.request("reply.prefs.get").str("busy_send") }
                            ReplyPrefs.set(now)
                            if (now != k) snack.show(tr(R.string.push_level_failed))
                        }
                    }
                }
                .padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(tr(SteerLogic.modeLabel(k)), style = MuseType.body, modifier = Modifier.weight(1f))
                Box(Modifier.size(20.dp)) { if (sel) Icon(FamiliarIcons.check, null, Modifier.size(20.dp), tint = Muse.accent) }
            }
        }
    }
}

/** 产出偏好（docs/design/output-format.md）：卡片和网页 / 文档，存在主机上、所有设备共用；Core 太旧或没连上不显示 */
@Composable
private fun OutputPref() {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val conn by g.client.state.collectAsStateWithLifecycle()
    var pref by remember { mutableStateOf<String?>(null) }
    var sync by remember { mutableStateOf(false) }
    val feedOn = LocalModules.current.isOn("feed")
    LaunchedEffect(conn is ConnState.Connected) {
        if (conn !is ConnState.Connected) return@LaunchedEffect
        val r = try { g.client.request("output.prefs.get") } catch (e: CancellationException) { throw e } catch (_: Exception) { null }
        pref = r?.str("pref"); sync = r?.bool("feed_sync") == true
    }
    LaunchedEffect(Unit) {
        g.client.events.collect { if (it.event == "output.prefs.updated") { it.payload.str("pref")?.let { v -> pref = v }; it.payload.bool("feed_sync")?.let { v -> sync = v } } }
    }
    val cur = pref ?: return
    val opts = listOf(
        "cards" to R.string.output_pref_cards,
        "documents" to R.string.output_pref_documents,
    )
    Text(tr(R.string.output_pref_title), style = MuseType.section, modifier = Modifier.padding(top = 20.dp, bottom = 8.dp))
    MuseCard(padding = PaddingValues(0.dp), modifier = Modifier.selectableGroup()) {
        opts.forEachIndexed { i, (k, label) ->
            if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
            val sel = cur == k
            Row(Modifier.fillMaxWidth().heightIn(min = 56.dp)
                .background(if (sel) Muse.accentSoft else Muse.surface)
                .selectable(selected = sel, role = Role.RadioButton) {
                    if (sel) return@selectable
                    pref = k
                    scope.launch {
                        try { pref = g.client.request("output.prefs.set", jsonOf("pref" to k)).str("pref") ?: k }
                        catch (e: CancellationException) { throw e } catch (e: Exception) {
                            pref = PrefRecon.settle(e, cur) { g.client.request("output.prefs.get").str("pref") }
                            if (pref != k) snack.show(tr(R.string.push_level_failed))
                        }
                    }
                }
                .padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(tr(label), style = MuseType.body, modifier = Modifier.weight(1f))
                Box(Modifier.size(20.dp)) { if (sel) Icon(FamiliarIcons.check, null, Modifier.size(20.dp), tint = Muse.accent) }
            }
        }
    }
    Text(tr(R.string.output_pref_foot), style = MuseType.caption, modifier = Modifier.padding(top = 8.dp))
    if (!feedOn) return
    val syncLabel = tr(R.string.output_feed_sync)
    MuseCard(padding = PaddingValues(0.dp), modifier = Modifier.padding(top = 12.dp)) {
        Row(Modifier.fillMaxWidth().heightIn(min = 56.dp).padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(syncLabel, style = MuseType.body, modifier = Modifier.weight(1f))
            FamiliarSwitch(sync, syncLabel, true) { v ->
                val prev = sync
                sync = v
                scope.launch {
                    try { sync = g.client.request("output.prefs.set", jsonOf("feed_sync" to v)).bool("feed_sync") ?: v }
                    catch (e: CancellationException) { throw e } catch (e: Exception) {
                        sync = PrefRecon.settle(e, prev) { g.client.request("output.prefs.get").bool("feed_sync") }
                        if (sync != v) snack.show(tr(R.string.push_level_failed))
                    }
                }
            }
        }
    }
}

@Composable
fun ReplyPreferencesPage(onBack: () -> Unit) {
    val conn by LocalGraph.current.client.state.collectAsStateWithLifecycle()
    CenteredSettingsShell(tr(R.string.row_reply_prefs), onBack) {
        if (conn is ConnState.Connected) {
            OutputPref()
            BusySendPref()
        } else {
            Text(tr(R.string.pro_offline), style = MuseType.bodyCompact, modifier = Modifier.padding(top = 12.dp))
        }
    }
}
