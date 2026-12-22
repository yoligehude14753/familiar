// 用户在这台手机的 设置 › 功能 里打开一个高敏手机模块（node/PhoneModules）时，当场把这个模块还缺的系统授权走一遍（用户 11-30：打开模块时才问）。
// 只有本机开关触发（rememberModuleSwitcher.flip 成功后调 PhoneModuleAsk.request）：web 管理页、无限制模式、助理在聊天里开的都不弹，由首次引导 / 无限制模式那套处理。
// 步骤与顺序是纯逻辑（node/PhoneModuleAskPlan）；记账与刷新上报走 node/PermissionAsks（框真弹出来才记 guided_v 与系统层 asked，授权后先刷新健康缓存再报 Core）；
// 能弹框的走 PermissionBroker.ensure（MainActivity 弹系统框），
// 要去设置开的复用首次引导的跳转（openSettings：通知使用权、使用情况、无障碍、无线调试配对），健康走 HealthPermissions.request。
// 每步这次只问一次，拒了或点「先不开」就跳过；模块照样开着，缺的项留在 设置 › 权限 显示「去开启」。挂在 MainScaffold，应用锁锁着时不挂。
package dev.yoli.pam.ui

import android.content.Context
import android.os.Build
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.R
import dev.yoli.pam.diag.AppLog
import dev.yoli.pam.hands.shell.ShellChannel
import dev.yoli.pam.node.HealthPermissions
import dev.yoli.pam.node.MiuiPerms
import dev.yoli.pam.node.PermGuide
import dev.yoli.pam.node.PermissionAsks
import dev.yoli.pam.node.PhoneModuleAskPlan
import dev.yoli.pam.node.PhoneModules
import dev.yoli.pam.tr
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch

object PhoneModuleAsk {
    /** 刚在本机打开、要走一遍授权的模块；PhoneModuleAskHost 走完清空 */
    val pending = MutableStateFlow<String?>(null)

    /** 开关页打开模块成功后调：只认八个高敏模块（一起被打开的依赖模块里也可能有），其余忽略 */
    fun request(moduleIds: List<String>) {
        moduleIds.firstOrNull { it in PhoneModules.ALL }?.let { pending.value = it }
    }

    /** 这台手机上有没有这一项：小米专有项只在小米上有，无线调试配对要 Android 12+ */
    internal fun applicable(item: String): Boolean = when {
        item in MIUI_ROWS -> MiuiPerms.isMiui()
        item == PermGuide.PHONE_SHELL -> ShellChannel.supported()
        else -> true
    }

    /** 开着没有：无线调试配对过（助手没在运行也算，Familiar 会自己连回去）；其余按权限页的状态，部分开启（大致位置）也算开着 */
    internal fun granted(ctx: Context, item: String): Boolean =
        if (item == PermGuide.PHONE_SHELL) ShellChannel.running || ShellChannel.paired(ctx)
        else SysPerms.state(ctx, item) in setOf(SysPerms.State.Granted, SysPerms.State.Approximate)

    /** 能直接弹系统框：有运行时权限、没被拒到系统不再弹；后台定位 Android 11+ 系统不弹框，只能去设置选「始终允许」 */
    internal fun byDialog(ctx: Context, item: String): Boolean =
        PermissionAsks.byDialog(item, SysPerms.state(ctx, item), Build.VERSION.SDK_INT, SysPerms.runtimePerms(item).isNotEmpty())

    internal fun label(item: String): String = sysRowLabel(item)?.let { tr(it) } ?: tr(stepLabel(item))
}

@Composable
fun PhoneModuleAskHost() {
    val moduleId by PhoneModuleAsk.pending.collectAsStateWithLifecycle()
    val id = moduleId ?: return
    val ctx = LocalContext.current
    val g = LocalGraph.current
    val scope = rememberCoroutineScope()
    var tick by remember(id) { mutableIntStateOf(0) }
    var visited by remember(id) { mutableStateOf(setOf<PhoneModuleAskPlan.Step>()) }
    // 去系统页 / 等系统框期间不画对话框，回到 Familiar（ON_RESUME）或框关掉再接着下一步
    var away by remember(id) { mutableStateOf(false) }
    var steps by remember(id) { mutableStateOf<List<PhoneModuleAskPlan.Step>?>(null) }
    // 授权可能变了：先刷新健康缓存再上报（PermissionAsks.refreshNow），否则健康授权完报上去的还是授权前的旧值
    suspend fun refreshNow() { PermissionAsks.refreshNow(ctx); tick++ }
    fun refreshed() { scope.launch { refreshNow() } }
    fun finish() { PhoneModuleAsk.pending.value = null; refreshed() }

    LaunchedEffect(id) {
        SysPerms.refreshHealth(ctx) // 健康是否已给要异步查一次，不然已经给过的也会再问
        steps = PhoneModuleAskPlan.steps(id, PhoneModuleAsk::applicable, { PhoneModuleAsk.granted(ctx, it) }, { PhoneModuleAsk.byDialog(ctx, it) })
            .also { AppLog.i("PhoneModuleAsk", "打开 $id，要问 ${it.size} 步") }
    }
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) { if (away) { away = false; refreshed() } }

    val plan = steps ?: return
    val next = PhoneModuleAskPlan.next(plan, visited) { PhoneModuleAsk.granted(ctx, it) }.also { tick }
    if (next == null) { LaunchedEffect(Unit) { finish() }; return }
    if (away) return

    val items = when (next) {
        is PhoneModuleAskPlan.Step.Runtime -> next.items
        is PhoneModuleAskPlan.Step.Settings -> listOf(next.item)
    }
    fun openSettingsStep(item: String) {
        when (item) {
            // 健康授权完先刷新健康缓存再上报（refreshNow），不然报给 Core 的一直是授权前缓存的「没给」
            "health" -> if (!SysPerms.healthAvailable(ctx)) SysPerms.openHealthConnect(ctx) else scope.launch {
                runCatching { HealthPermissions.request(ctx, HealthPermissions.ALL + HealthPermissions.background(ctx), 120_000) }
                refreshNow(); away = false
            }
            PermGuide.MIUI_SMS -> MiuiPerms.openPopupSettings(ctx)
            // 通知使用权、使用情况、无障碍、无线调试配对：同首次引导；没离开 Familiar（已经开着 / Familiar 自己开了）就直接下一步
            PermGuide.NOTIF_ACCESS, PermGuide.USAGE, PermGuide.A11Y, PermGuide.PHONE_SHELL ->
                if (!openSettings(ctx, item)) { away = false; refreshed() }
            // 后台定位（Android 11+）、被拒到系统不再弹框的：去应用权限页
            else -> SysPerms.openAppDetails(ctx)
        }
    }
    fun go() {
        visited = visited + next
        away = true
        when (next) {
            // 框真弹出来才记两份「问过」（guided_v 与系统层 asked）：权限页据 asked 区分没问过 / 拒绝且不再询问
            is PhoneModuleAskPlan.Step.Runtime -> scope.launch {
                g.perms.ensure(items.flatMap { SysPerms.runtimePerms(it).asList() }.distinct()) { PermissionAsks.dialogShown(ctx, items) }
                refreshNow(); away = false
            }
            is PhoneModuleAskPlan.Step.Settings -> {
                PermissionAsks.settingsVisited(ctx, next.item)
                openSettingsStep(next.item)
            }
        }
    }
    val sep = tr(R.string.list_sep)
    AlertDialog(
        onDismissRequest = { visited = visited + next },
        title = { Text(tr(R.string.pm_ask_title_fmt, PhoneModules.displayName(id))) },
        text = { Text(tr(R.string.pm_ask_body_fmt, items.joinToString(sep, transform = PhoneModuleAsk::label))) },
        confirmButton = { TextButton(onClick = ::go) { Text(tr(R.string.np_turn_on)) } },
        dismissButton = { TextButton(onClick = { visited = visited + next }) { Text(tr(R.string.pm_ask_skip)) } },
    )
}
