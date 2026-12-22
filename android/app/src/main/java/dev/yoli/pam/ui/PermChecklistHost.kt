// 设置 › 权限 里的「一键开齐」清单页（规则见 node/PermChecklist.kt）：整页一张清单，每行一项授权，右边写已开启 / 去开启 / 没开；
// 点一行、或点底部「下一项」，直接跳到对应的系统页（跳转链在 node/PermLinks.kt），回来自动重读（回前台 + 每 1.5 秒），开了的行变成「已开启」。
// 第一行是无线调试配对：配上之后 Familiar 自己用 shell 把后面几行开掉（ShellGrants），这时底部按钮变成「正在帮你开齐权限… N/M」，行会自己打勾；
// 不愿意配对点「不配对，逐项手动开」，这一行让到最后。不看「引导过没有」，什么时候点都按系统此刻的状态列。
// 和首次引导（PermGuideHost）互不影响：这里不弹系统框以外的任何东西，也不改首次引导的触发规则。
package dev.yoli.pam.ui

import android.content.Context
import android.util.Log
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.core.app.NotificationManagerCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.R
import dev.yoli.pam.SystemGrantPolicy
import dev.yoli.pam.accessibility.A11yGrant
import dev.yoli.pam.hands.shell.DeveloperSettings
import dev.yoli.pam.hands.shell.PairingFlow
import dev.yoli.pam.hands.shell.ShellChannel
import dev.yoli.pam.hands.shell.ShellGrants
import dev.yoli.pam.node.DataSourceWatchers
import dev.yoli.pam.node.MiuiPerms
import dev.yoli.pam.node.PermChecklist
import dev.yoli.pam.node.PermGuide
import dev.yoli.pam.tr
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

private const val TAG = "PamPermChecklist"

private fun runtimeKeys(): List<String> =
    PermGuide.DIRECT.filter { SysPerms.runtimePerms(it).isNotEmpty() && dev.yoli.pam.node.PhoneModules.permissionItemAllowed(it) }

private fun rowApplicable(ctx: Context, item: String): Boolean =
    if (item == PermChecklist.RUNTIME) runtimeKeys().isNotEmpty() else applicable(ctx, item, emptyList())

private fun rowState(ctx: Context, item: String): PermGuide.State =
    if (item == PermChecklist.RUNTIME) PermChecklist.runtimeState(runtimeKeys()) { guideState(ctx, it, emptyList()) == PermGuide.State.On }
    else guideState(ctx, item, emptyList())

/** 权限页入口要不要显示：清单里还有没开的行（助手配对也算，没配对时点进去第一行就是它） */
internal fun checklistHasOff(ctx: Context): Boolean =
    PermChecklist.items({ rowApplicable(ctx, it) }).any { rowState(ctx, it) == PermGuide.State.Off }

private fun rowLabel(item: String): Int = if (item == PermChecklist.RUNTIME) SystemGrantPolicy.grantText(R.string.pcl_runtime) else stepLabel(item)

/** [onOpen]：点汇总里的一行去那个功能的详情页（参数是模块 id 拼好之后的设置子页 key，如 feature:phone_control） */
@Composable
fun PermChecklistDialog(onOpen: (String) -> Unit = {}, onClose: () -> Unit) {
    val ctx = LocalContext.current
    val g = LocalGraph.current
    val scope = rememberCoroutineScope()
    val io = remember { PermGuide.io(ctx) }
    var tick by remember { mutableIntStateOf(0) }
    var visited by remember { mutableStateOf(setOf<String>()) }
    var skippedShell by remember { mutableStateOf(false) }
    var askedAt by remember { mutableLongStateOf(0L) }
    val shell by ShellChannel.status.collectAsStateWithLifecycle()
    val prog by ShellGrants.progress.collectAsStateWithLifecycle()

    fun refreshed() { dev.yoli.pam.node.PermissionAsks.refreshAfterChange(ctx); tick++ }
    val items = remember(skippedShell) { PermChecklist.items({ rowApplicable(ctx, it) }, skippedShell) }
    fun st(item: String): PermGuide.State = rowState(ctx, item).also { tick }

    val userOnlyGrants = dev.yoli.pam.SystemGrantPolicy.userOnlySystemGrants
    val launcher = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { res ->
        dev.yoli.pam.node.PermissionAsks.recordSystemDialog(ctx, res.keys.toTypedArray())
        refreshed()
        // 回来得比人点一下还快、也没开齐：系统没弹框（被拒过两次），改去应用权限页；官方版停在清单上，由用户自己决定下一步
        if (!userOnlyGrants && android.os.SystemClock.elapsedRealtime() - askedAt < PermGuide.AUTO_DENY_MS && rowState(ctx, PermChecklist.RUNTIME) != PermGuide.State.On) SysPerms.openAppDetails(ctx)
    }
    // 配对码要填在通知里：没允许通知先要这一项，再去无线调试页（同首次引导）；官方版不先弹通知授权框，直接去配对
    val notifAsk = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {
        SysPerms.markAsked(ctx, "notifications"); refreshed(); PairingFlow.start(ctx)
    }
    fun goPair() {
        val perm = SysPerms.runtimePerms("notifications")
        if (!userOnlyGrants && perm.isNotEmpty() && !NotificationManagerCompat.from(ctx).areNotificationsEnabled()) notifAsk.launch(perm.first()) else PairingFlow.start(ctx)
    }
    fun go(item: String) {
        Log.i(TAG, "go $item state=${st(item)} visited=${visited.size}")
        visited = visited + item
        when (item) {
            PermGuide.PHONE_SHELL -> { io.markGuided(item); goPair() }
            PermChecklist.RUNTIME -> {
                val asks = runtimeKeys().filter { guideState(ctx, it, emptyList()) != PermGuide.State.On }
                asks.forEach(io::markGuided)
                val perms = asks.flatMap { SysPerms.runtimePerms(it).asList() }.distinct().toTypedArray()
                if (perms.isEmpty()) refreshed() else { askedAt = android.os.SystemClock.elapsedRealtime(); launcher.launch(perms) }
            }
            // Familiar 持有「修改系统设置」授权时无障碍自己开，不用跳页（官方版 enableSelf 恒为 false，总是跳系统设置）
            PermGuide.A11Y -> if (A11yGrant.enableSelf(ctx)) { io.markGuided(item); refreshed() } else { io.markGuided(item); SysPerms.openA11y(ctx) }
            else -> { io.markGuided(item); openSettings(ctx, item) }
        }
    }

    // 回前台：开发者选项刚打开就接着去无线调试；按系统此刻的实际状态纠正 shell 授权账本，再重读；停在页面上时每 1.5 秒也读一次（助手开权限是异步的）
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) {
        if (!userOnlyGrants) PairingFlow.resume(ctx)
        scope.launch { withContext(Dispatchers.IO) { runCatching { ShellGrants.reconcile(ctx) } }; refreshed() }
    }
    LaunchedEffect(Unit) { while (true) { delay(1_500); tick++ } }
    LaunchedEffect(Unit) { Log.i(TAG, "open items=${items.joinToString(",")}") }

    val busy = ShellChannel.running && prog?.running == true
    val action = PermChecklist.action(items, ::st, visited, busy).also { tick }
    val current = (action as? PermChecklist.Action.Go)?.item
    val (on, total) = PermChecklist.counts(items, ::st)
    LaunchedEffect(action) { Log.i(TAG, "action=${action::class.simpleName}${(action as? PermChecklist.Action.Go)?.let { " item=" + it.item } ?: ""} on=$on/$total") }

    Dialog(onClose, DialogProperties(usePlatformDefaultWidth = false, dismissOnClickOutside = false)) {
        Column(Modifier.fillMaxSize().background(Muse.bg).padding(horizontal = 20.dp)) {
            BoxWithConstraints(Modifier.weight(1f).fillMaxWidth()) {
                Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).heightIn(min = maxHeight).padding(vertical = 20.dp),
                    verticalArrangement = Arrangement.spacedBy(12.dp, Alignment.CenterVertically)) {
                    Text(tr(SystemGrantPolicy.grantText(R.string.pcl_title)), style = MuseType.pageTitle, modifier = Modifier.semantics { heading() })
                    Text(tr(R.string.pcl_progress_fmt, on, total), style = MuseType.caption)
                    // 被功能开关关着的项现在不列（最小权限，docs/design/modules.md）：清单少了几项要在这里说清，
                    // 否则用户会以为清单已经列全了；点一行先去打开那个功能，回来这几项就会出现在清单里（ui/ModuleOffNotice.kt）
                    ModuleOffNotice(
                        ModuleOff.hiddenModules(PermChecklist.ORDER + PermGuide.DIRECT, emptyList(), dev.yoli.pam.node.PhoneModules.switches()),
                        onOpen = { id -> onClose(); onOpen("feature:" + id) },
                    )
                    MuseCard(padding = PaddingValues(0.dp)) {
                        items.forEachIndexed { i, item ->
                            if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
                            ChecklistRow(ctx, i + 1, item, st(item), tried = item in visited, current = item == current, shell = shell, prog = prog) { go(item) }
                        }
                    }
                }
            }
            Column(Modifier.padding(top = 8.dp, bottom = 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                when (action) {
                    is PermChecklist.Action.Go -> {
                        val goLabel = when {
                            userOnlyGrants && action.item == PermChecklist.RUNTIME -> tr(R.string.pg_request_runtime)
                            userOnlyGrants || !action.first -> tr(R.string.pg_next_fmt, tr(rowLabel(action.item)))
                            else -> tr(R.string.pg_start)
                        }
                        Pill(goLabel, { go(action.item) },
                            Modifier.fillMaxWidth(), kind = PillKind.Primary, large = true)
                        if (action.item == PermGuide.PHONE_SHELL) Pill(tr(R.string.pg1_manual), { Log.i(TAG, "skip pairing"); skippedShell = true }, Modifier.fillMaxWidth(), large = true)
                        Pill(tr(R.string.close), onClose, Modifier.fillMaxWidth(), large = true)
                    }
                    PermChecklist.Action.Wait -> Pill(grantingText(prog), {}, Modifier.fillMaxWidth(), kind = PillKind.Primary, enabled = false, large = true)
                    PermChecklist.Action.Retry -> {
                        Pill(tr(R.string.pcl_retry), { Log.i(TAG, "retry"); visited = emptySet() }, Modifier.fillMaxWidth(), kind = PillKind.Primary, large = true)
                        Pill(tr(R.string.close), onClose, Modifier.fillMaxWidth(), large = true)
                    }
                    PermChecklist.Action.Done -> Pill(tr(R.string.done), onClose, Modifier.fillMaxWidth(), kind = PillKind.Primary, large = true)
                }
            }
        }
    }
}

@Composable
private fun ChecklistRow(ctx: Context, n: Int, item: String, state: PermGuide.State, tried: Boolean, current: Boolean,
                         shell: ShellChannel.Status, prog: ShellGrants.Progress?, onGo: () -> Unit) {
    val scope = rememberCoroutineScope()
    val on = state == PermGuide.State.On
    val status = PermGuide.rowStatus(state, tried)
    val pkg = guidePackage(ctx, item)
    val locked = item in LOCKABLE && !on && PermGuide.restricted(ctx, pkg)
    Row(
        Modifier.fillMaxWidth().heightIn(min = 56.dp).clickable(enabled = !on, role = Role.Button, onClick = onGo)
            .padding(horizontal = 16.dp, vertical = 14.dp),
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Box(Modifier.size(24.dp).clip(CircleShape).background(if (on) Muse.fill else Muse.accent.copy(alpha = 0.12f)), contentAlignment = Alignment.Center) {
            Text("$n", style = MuseType.caption.copy(color = if (on) Muse.textTertiary else Muse.accent))
        }
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(tr(rowLabel(item)), style = MuseType.cardTitle, modifier = Modifier.weight(1f))
                Spacer(Modifier.size(8.dp))
                Text(tr(when (status) {
                    PermGuide.RowStatus.On -> R.string.np_on
                    PermGuide.RowStatus.NotOn -> R.string.pg_not_on
                    PermGuide.RowStatus.Seen -> R.string.pg_seen
                    PermGuide.RowStatus.TurnOn -> R.string.np_turn_on
                }), style = MuseType.caption.copy(color = if (status == PermGuide.RowStatus.TurnOn || status == PermGuide.RowStatus.NotOn) Muse.accent else Muse.textTertiary))
            }
            if (!on && current) {
                when (item) {
                    PermGuide.PHONE_SHELL -> {
                        val dev = DeveloperSettings.developerOptions(ctx.contentResolver)
                        val steps = listOfNotNull((if (MiuiPerms.isMiui()) R.string.pg1_step_dev_miui else R.string.pg1_step_dev).takeIf { !dev },
                            R.string.pg1_step_wifi.takeIf { !ShellChannel.wifiConnected(ctx) },
                            SystemGrantPolicy.grantText(R.string.pg1_step_wireless), R.string.pg1_step_pair, R.string.pg1_step_code)
                        steps.forEachIndexed { i, id -> Text("${i + 1}. " + tr(id), style = MuseType.caption.copy(color = Muse.text)) }
                    }
                    PermChecklist.RUNTIME -> Text(tr(SystemGrantPolicy.grantText(R.string.pcl_how_runtime)), style = MuseType.caption.copy(color = Muse.text))
                    else -> Text(tr(stepHow(item)), style = MuseType.caption.copy(color = Muse.text))
                }
                if (item == PermGuide.MIUI_POPUP) {
                    Text(miuiExtras(ctx).joinToString(tr(R.string.list_sep)) { (label, v) ->
                        tr(label) + tr(R.string.colon_sep) + tr(when (v) { true -> R.string.np_on; false -> R.string.pg_not_on; null -> R.string.pg_unknown })
                    }, style = MuseType.caption)
                    Text(tr(R.string.pg_miui_autostart), style = MuseType.caption.copy(color = Muse.accent),
                        modifier = Modifier.clickable(role = Role.Button) { openAutostart(ctx) }.padding(vertical = 4.dp))
                }
                if (locked) {
                    Text(tr(R.string.pg_restricted_fmt, tr(R.string.app_name)), style = MuseType.caption)
                    Text(tr(R.string.pg_unlock), style = MuseType.caption.copy(color = Muse.accent),
                        modifier = Modifier.clickable(role = Role.Button) { openAppInfo(ctx, pkg) }.padding(vertical = 4.dp))
                }
            }
            // 助手这一行：配对中的状态写出来；配对没成时（去过一次）展开页内填码（通知没出来时的兜底，同首次引导）
            if (item == PermGuide.PHONE_SHELL && !on) {
                val note = when (shell.state) {
                    ShellChannel.State.Connecting -> tr(R.string.pg1_connecting)
                    ShellChannel.State.Failed -> shell.detail?.takeIf { ShellChannel.paired(ctx) }
                    else -> null
                }
                if (note != null) Text(note, style = MuseType.caption)
                if (PermChecklist.showShellSteps(if (current) item else null, state, tried)) {
                    if (!ShellChannel.paired(ctx))
                        ManualCode { c -> PairingFlow.submit(ctx, c, null) }
                }
            }
            if (item == PermGuide.PHONE_SHELL && on && prog?.running == true) Text(grantingText(prog), style = MuseType.caption)
        }
    }
}
