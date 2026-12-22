// 首次打开的系统授权引导（规则见 node/PermGuide.kt，每项全程只引导一次；升级后不再因为版本号变了重复要，缺的只在 设置 › 权限 被动显示）。
// 受限模式（UserOnlyPermGuideHost）只要通知 + 后台运行（小米另加自启动），不推无线调试配对；其余权限用到时再问一次（node/Cmd.kt NodeCtx.need）。
// 下面 0–2 是无限制模式（DailyPermGuideHost）的流程：
// 0. Android 12+ 且还没配对：主路径只有一步「开启无线调试并配对」（OneStepDialog，文案照 Mika 的 strings_phone.xml）。配对成功后显示「正在帮你开齐权限… N/M」（ShellGrants.progress），
//    跑完只对确实没开成的走下面两步；点「不配对，逐项手动开」直接走下面两步。小米上被「USB 调试（安全设置）」挡住时提示开那个开关再试一次。
// 1. 能弹系统框的（通知、短信、发短信、通讯录、日历、通话记录、打电话、照片和视频、位置、麦克风）一次 requestPermissions，系统依次弹框；
// 2. 紧接着一页式引导列出要去系统设置开的（通知使用权、使用情况访问、忽略电池优化、无线调试配对（Android 12+，照 Mika 的引导：去无线调试页点「使用配对码配对设备」，配对码填在 Familiar 的通知里；配对后 Familiar 自授 WRITE_SECURE_SETTINGS、自开无障碍）、Familiar 自己的无障碍；小米 / HyperOS 多「通知类短信」「锁屏/悬浮通知」「后台弹出界面 + 自启动」三项），
//    点「开始」跳第一项，开好按返回，回来自动跳下一项；每项只跳一次。Android 13+ 从浏览器装的包，通知使用权和无障碍开关会被
//    「受限制的设置」锁住，那两行多一段解锁步骤和「打开应用信息」。Familiar 持有 WRITE_SECURE_SETTINGS 时无障碍由它自己打开（A11yGrant），不进列表。点「完成」「跳过」或返回键都算引导过，之后只在 设置 › 权限 显示状态和「去开启」。
// 每次授权结果回来都重报权限、重挂采集器（DataSourceWatchers.sync 会顺带启动存量回填），数据源立刻开始回填。挂在 MainScaffold，应用锁锁着时不挂。
package dev.yoli.pam.ui

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.provider.Settings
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
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.TextButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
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
import dev.yoli.pam.diag.AppLog
import dev.yoli.pam.hands.shell.PairInput
import dev.yoli.pam.hands.shell.PairPlan
import dev.yoli.pam.hands.shell.PairingFlow
import dev.yoli.pam.hands.shell.ShellChannel
import dev.yoli.pam.hands.shell.ShellGrants
import dev.yoli.pam.node.DataSourceWatchers
import dev.yoli.pam.node.MiuiPerms
import dev.yoli.pam.node.PermGuide
import dev.yoli.pam.node.SettingsJump
import dev.yoli.pam.node.SmsAccess
import dev.yoli.pam.tr
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/** 可能被「受限制的设置」锁住开关的两项 */
internal val LOCKABLE = setOf(PermGuide.NOTIF_ACCESS, PermGuide.A11Y)

/** 解锁去哪个应用的应用信息：通知使用权和无障碍都是 Familiar 自己的 */
@Suppress("UNUSED_PARAMETER")
internal fun guidePackage(ctx: Context, item: String): String = ctx.packageName

internal fun openAppInfo(ctx: Context, pkg: String) {
    runCatching { ctx.startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$pkg")).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
}

/** 这台手机上用得上：能弹框的项要这个系统版本有对应权限（通知权限 API 33 起才有）；小米专有权限只在 MIUI / HyperOS 上列；
 *  无障碍（Familiar 自己的服务）不看系统版本，但它归「替你操作手机」（node/PhoneModules.CONTROL）：那个功能关着时不列
 *  （docs/design/modules.md 最小权限：模块关着不问它要的授权），由引导页顶部那条汇总说明去哪个功能开关打开（ui/ModuleOffNotice.kt）；
 *  APP_PERMS 只在这一轮批量申请时系统没弹框（blocked 非空）才列，小米手机并进 MIUI_POPUP（同一个应用权限页） */
internal fun applicable(ctx: Context, item: String, blocked: List<String>): Boolean =
    dev.yoli.pam.node.PhoneModules.permissionItemAllowed(item) && applicableOnThisPhone(ctx, item, blocked)

/** 属于关着的高敏模块（短信、通话、使用情况、操作手机等，node/PhoneModules）的项首次引导和一键开齐清单都不问：模块打开时由 PhoneModuleAsk 问 */
private fun applicableOnThisPhone(ctx: Context, item: String, blocked: List<String>): Boolean = when (item) {
    in PermGuide.DIRECT -> SysPerms.runtimePerms(item).isNotEmpty()
    PermGuide.MIUI_POPUP, PermGuide.MIUI_AUTOSTART -> MiuiPerms.isMiui()
    PermGuide.APP_PERMS -> blocked.isNotEmpty() && !MiuiPerms.isMiui()
    PermGuide.PHONE_SHELL -> ShellChannel.supported()
    else -> true
}

internal fun runtimeOn(ctx: Context, item: String) = SysPerms.state(ctx, item) in setOf(SysPerms.State.Granted, SysPerms.State.Approximate)

private fun on(b: Boolean) = if (b) PermGuide.State.On else PermGuide.State.Off

/** 小米专有权限三项各自开没开（null = 读不到），顺序同 HyperOS「设置相关」里的排列 */
internal fun miuiExtras(ctx: Context): List<Pair<Int, Boolean?>> = listOf(
    R.string.nps_miui_notif_sms to SmsAccess.miuiNotifSmsAllowed(ctx),
    R.string.pg_sub_lockscreen to MiuiPerms.lockscreenAllowed(ctx),
    R.string.pg_sub_popup to MiuiPerms.backgroundPopupAllowed(ctx),
)

internal fun guideState(ctx: Context, item: String, blocked: List<String>): PermGuide.State = when (item) {
    PermGuide.A11Y -> on(PermGuide.a11yEnabled(ctx))
    PermGuide.PHONE_SHELL -> on(ShellChannel.running || ShellChannel.paired(ctx))
    PermGuide.USAGE -> on(PermGuide.usageGranted(ctx))
    PermGuide.BATTERY -> on(ignoringBattery(ctx))
    PermGuide.MIUI_POPUP -> {
        val x = miuiExtras(ctx).map { it.second }
        if (!blocked.all { runtimeOn(ctx, it) }) PermGuide.State.Off else PermGuide.miuiExtrasState(x[2], x[1], x[0])
    }
    PermGuide.APP_PERMS -> on(blocked.all { runtimeOn(ctx, it) })
    PermGuide.MIUI_AUTOSTART -> PermGuide.State.Unknown // 小米不给应用读自启动开关
    "photos" -> on(!SysPerms.photosNeedAsk(ctx)) // 只给了图片（旧版只要过图片）要补问视频（bugs-0.3.9.2 R-A15）
    else -> on(runtimeOn(ctx, item))
}

private fun granted(ctx: Context, item: String, blocked: List<String>): Boolean = guideState(ctx, item, blocked) == PermGuide.State.On

/** 状态不依赖「这一轮批量申请被拦了哪些」的项：能直接问系统开没开 */
private val STATE_ONLY = setOf(PermGuide.NOTIF_ACCESS, PermGuide.USAGE, PermGuide.BATTERY, PermGuide.A11Y)

/**
 * 引导去开一项：先问 [SettingsJump]——已经开着不跳；持有「修改系统设置」授权时无障碍由 Familiar 自己写；办不了才跳设置页。
 * 返回 true = 把用户送去了系统页（回来时 ON_RESUME 接着走）；false = 没离开 Familiar（已经开着 / 直接办了），调用方自己刷新状态接着走。
 */
internal fun openSettings(ctx: Context, item: String): Boolean {
    val on = item in STATE_ONLY && guideState(ctx, item, emptyList()) == PermGuide.State.On
    if (SystemGrantPolicy.userOnlySystemGrants) return if (on) false else jumpToSettings(ctx, item)
    return when (SettingsJump.decide(on, canDoItself = item == PermGuide.A11Y && A11yGrant.canWriteSecure(ctx))) {
        SettingsJump.Act.AlreadyOn -> false
        SettingsJump.Act.Direct -> if (A11yGrant.enableSelf(ctx)) false else jumpToSettings(ctx, item)
        SettingsJump.Act.Jump -> jumpToSettings(ctx, item)
    }
}

private fun jumpToSettings(ctx: Context, item: String): Boolean {
    when (item) {
        PermGuide.NOTIF_ACCESS -> SysPerms.openNotifAccess(ctx)
        PermGuide.USAGE -> SysPerms.openUsage(ctx)
        PermGuide.BATTERY -> requestBatteryWhitelist(ctx)
        PermGuide.MIUI_POPUP -> MiuiPerms.openPopupSettings(ctx)
        PermGuide.MIUI_AUTOSTART -> openAutostart(ctx)
        PermGuide.APP_PERMS -> SysPerms.openAppDetails(ctx)
        PermGuide.PHONE_SHELL -> PairingFlow.start(ctx)
        else -> SysPerms.openA11y(ctx)
    }
    return true
}

internal fun stepLabel(item: String) = when (item) {
    PermGuide.NOTIF_ACCESS -> R.string.nps_notifications_access
    PermGuide.USAGE -> R.string.nps_usage_access
    PermGuide.BATTERY -> R.string.np_background
    PermGuide.MIUI_POPUP -> R.string.pg_miui_extras
    PermGuide.MIUI_AUTOSTART -> R.string.ob_s3
    PermGuide.APP_PERMS -> R.string.pg_app_perms
    PermGuide.PHONE_SHELL -> R.string.nps_phone_shell
    else -> R.string.nps_accessibility
}

/** 一句话为什么要 */
private fun stepWhy(item: String) = when (item) {
    PermGuide.NOTIF_ACCESS -> R.string.pg_why_notifications_access
    PermGuide.USAGE -> R.string.pg_why_usage_access
    PermGuide.BATTERY -> R.string.pg_why_background
    PermGuide.MIUI_POPUP -> R.string.pg_why_miui_extras
    PermGuide.MIUI_AUTOSTART -> R.string.pg_why_miui_autostart
    PermGuide.APP_PERMS -> R.string.pg_why_app_perms
    PermGuide.PHONE_SHELL -> SystemGrantPolicy.grantText(R.string.pg_why_phone_shell)
    else -> R.string.pg_why_accessibility
}

/** 到了系统页面里怎么点：照系统里的字写，一步不省 */
internal fun stepHow(item: String) = when (item) {
    PermGuide.NOTIF_ACCESS -> R.string.pg_how_notifications_access
    PermGuide.USAGE -> R.string.pg_how_usage_access
    PermGuide.BATTERY -> R.string.pg_how_background
    PermGuide.MIUI_POPUP -> if (MiuiPerms.isHyperOs()) R.string.pg_how_miui_extras_hyperos else R.string.pg_how_miui_extras
    PermGuide.MIUI_AUTOSTART -> R.string.ob_s3_body
    PermGuide.APP_PERMS -> R.string.pg_how_app_perms
    // 无线调试配对（BUG-21）：原来没有这一支，落进 else 把「在无障碍里点 Familiar 并打开」当成无线调试的步骤，
    // 用户照着去无障碍里找一个叫「无线调试」的服务——永远找不到。这一步真实的动作是：点进「无线调试」→
    // 「使用配对码配对设备」→ 屏幕上出现 6 位数字（见 pg1_step_pair，两种模式同一份文案）
    PermGuide.PHONE_SHELL -> R.string.pg1_step_pair
    else -> R.string.pg_how_accessibility
}


@Composable
fun PermGuideHost(onDone: () -> Unit) {
    if (SystemGrantPolicy.userOnlySystemGrants) UserOnlyPermGuideHost(onDone) else DailyPermGuideHost(onDone)
}

/**
 * 日常版：配对后由 shell 助手开齐、能弹框的一次申请、无障碍有授权就自己开、从系统设置回来自动跳下一项。
 * [onDone] = 这一页收工了（点完 / 跳过 / 根本没有要问的）：交给 [StartupOverlayHost] 进下一阶段 ——
 * 这一层是首启覆盖层的最后一层，收工就是 Ready。
 */
@Composable
private fun DailyPermGuideHost(onDone: () -> Unit) {
    val ctx = LocalContext.current
    val g = LocalGraph.current
    val io = remember { PermGuide.io(ctx) }
    var todo by remember { mutableStateOf<List<String>>(emptyList()) }
    var visited by remember { mutableStateOf(setOf<String>()) }
    var away by remember { mutableStateOf<String?>(null) }
    var tick by remember { mutableIntStateOf(0) }
    var waiting by remember { mutableStateOf<CompletableDeferred<Unit>?>(null) }
    var blocked by remember { mutableStateOf<List<String>>(emptyList()) } // 这一轮批量申请时系统没弹框就拒了的项
    var prompted by remember { mutableStateOf(false) } // 这一轮真的弹过系统授权框
    fun applicable(item: String) = applicable(ctx, item, blocked)
    fun granted(item: String) = granted(ctx, item, blocked)
    // 授权变了：重报给 Core（权限 + 数据源 is_permission_granted），采集器按新权限挂上并启动回填
    fun refreshed() { dev.yoli.pam.node.PermissionAsks.refreshAfterChange(ctx); tick++ }
    val launcher = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { res ->
        dev.yoli.pam.node.PermissionAsks.recordSystemDialog(ctx, res.keys.toTypedArray())
        refreshed()
        waiting?.complete(Unit)
    }
    fun go(item: String) {
        io.markGuided(item); visited = visited + item; away = item
        // 没离开 Familiar（已经开着 / 直接办了）就不会有 ON_RESUME，自己刷新并接着走下一项
        if (!openSettings(ctx, item)) { away = null; refreshed() }
    }
    fun close() { todo.forEach(io::markGuided); todo = emptyList(); refreshed(); onDone() }

    // 逐项引导（兜底）：能弹框的一次申请，再列出要去系统设置开的
    suspend fun manual() {
        val asks = PermGuide.directAsks(::applicable, ::granted, io)
        if (asks.isNotEmpty()) {
            asks.forEach(io::markGuided)
            val d = CompletableDeferred<Unit>().also { waiting = it }
            val t0 = android.os.SystemClock.elapsedRealtime()
            launcher.launch(asks.flatMap { SysPerms.runtimePerms(it).asList() }.distinct().toTypedArray())
            d.await()
            blocked = PermGuide.autoDenied(asks, ::granted, android.os.SystemClock.elapsedRealtime() - t0)
            prompted = PermGuide.promptsShown(asks.size, blocked.size)
        }
        if (!io.guided(PermGuide.A11Y) && !A11yGrant.declined(ctx) && !PermGuide.a11yEnabled(ctx) && A11yGrant.enableSelf(ctx)) {
            io.markGuided(PermGuide.A11Y)
            refreshed()
        }
        todo = PermGuide.settingsTodo(::applicable, ::granted, io)
        // 逐项也没有要问的（都开过了 / 被功能开关关着不列）：这一层没有东西可显示，交还阶段
        if (todo.isEmpty()) onDone()
    }
    // ---- 主路径「一步」：开启无线调试并配对 → Familiar 用 shell 自己开齐（引导文案与流程照 Mika strings_phone.xml / PhoneSetupFlow）
    val scope = rememberCoroutineScope()
    var stage by remember { mutableStateOf(OneStepStage.None) }
    var startRound by remember { mutableIntStateOf(0) } // 进这一步时 ShellGrants 已跑到第几轮：之后轮次变了才算这次配对后的那一轮
    var retried by remember { mutableStateOf(false) }
    val shell by ShellChannel.status.collectAsStateWithLifecycle()
    val prog by ShellGrants.progress.collectAsStateWithLifecycle()
    // 引导页的出现、点了什么、停在哪一阶段都记一行诊断日志（只有阶段名，不含任何内容）：以前这里一行日志也没有，用户卡在哪查不到
    fun toManual(why: String = "不配对或返回键") {
        AppLog.i("PermGuide", "转逐项引导：$why（阶段 $stage）")
        // 只有这台手机上真的有「无线调试配对」这一项才记「引导过」：Android 11 及以下、或功能开关关着时这项不适用，
        // 替用户记一笔会让它以后在别的模式下永久消失（BUG-21：引导项要按 applicable 走，不能一律记账）
        if (applicable(PermGuide.PHONE_SHELL)) io.markGuided(PermGuide.PHONE_SHELL)
        stage = OneStepStage.None; scope.launch { manual() }
    }
    LaunchedEffect(stage) { if (stage != OneStepStage.None) AppLog.i("PermGuide", "引导阶段 $stage") }
    var notifWait by remember { mutableStateOf<CompletableDeferred<Unit>?>(null) }
    val notifFirst = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {
        SysPerms.markAsked(ctx, "notifications"); refreshed(); notifWait?.complete(Unit)
    }
    // 通知权限已在第一次打开时、出这一页之前问过（上面）；这里不再先冒系统框，直接去无线调试
    fun goPair() {
        AppLog.i("PermGuide", "点「去开启无线调试」")
        away = PermGuide.PHONE_SHELL; PairingFlow.start(ctx)
    }

    LaunchedEffect(Unit) {
        delay(600) // 主界面先出来再弹
        // 有 shell 通道（配对过，或电脑起了助手）：等它把权限开齐再看还缺什么，开成的就不用弹框、不进引导页了（hands/shell/ShellGrants.kt）
        if (ShellChannel.running || ShellChannel.paired(ctx)) {
            // 助手已在、正在开权限：直接显示「正在帮你开齐权限… N/M」，不再弹"开启无线调试并配对"；跑完交给下面的收尾转到逐项（只剩开不成的）
            val p0 = ShellGrants.progress.value
            if (ShellChannel.running && (p0 == null || p0.running)) {
                startRound = (p0?.round ?: 1) - 1
                stage = OneStepStage.Granting
            }
            kotlinx.coroutines.withTimeoutOrNull(20_000) {
                while (ShellChannel.status.value.state == ShellChannel.State.Connecting ||
                    (ShellChannel.running && ShellGrants.progress.value?.running != false)) delay(300)
            }
            runCatching { ShellGrants.reconcile(ctx) } // 按系统此刻的实际状态纠正账本，已开的不再当没开列进引导
            refreshed()
            if (stage == OneStepStage.Granting) return@LaunchedEffect // 由 LaunchedEffect(stage, shell, prog) 跑完转逐项
        }
        val missing = PermGuide.directAsks(::applicable, ::granted, io).isNotEmpty() ||
            PermGuide.settingsTodo(::applicable, ::granted, io).any { it != PermGuide.PHONE_SHELL }
        // 一步配对只在「无线调试配对」这一项对这台手机适用时才推（BUG-21）：supported() 只说系统够 Android 12+，
        // 「替你操作手机」那个功能模块关着时这一项是不适用的（applicable = PhoneModules 允许 + ShellChannel.supported），
        // 原来只看 supported()，模块关着也照样把人带去配对，配完这一项又不在清单里，两头对不上
        if (PermGuide.oneStep(applicable(PermGuide.PHONE_SHELL), ShellChannel.running, io.guided(PermGuide.PHONE_SHELL), missing)) {
            startRound = ShellGrants.progress.value?.round ?: 0
            // 通知权限在第一次打开时就问（配对码要填在通知里，别等点了「去开启无线调试」才弹）：系统只弹这一个框，回来再出引导页
            if (SysPerms.runtimePerms("notifications").isNotEmpty() && !NotificationManagerCompat.from(ctx).areNotificationsEnabled()) {
                AppLog.i("PermGuide", "首次打开：先问通知权限")
                val d = CompletableDeferred<Unit>().also { notifWait = it }
                notifFirst.launch(SysPerms.runtimePerms("notifications").first())
                kotlinx.coroutines.withTimeoutOrNull(60_000) { d.await() }
            }
            stage = OneStepStage.Pair
        } else manual()
    }
    // 配对成功（助手交接回来）→ 显示进度；这一轮跑完 → 只对确实没开成的走逐项引导
    LaunchedEffect(stage, shell.state, prog) {
        if (stage == OneStepStage.Pair && shell.state == ShellChannel.State.Running) stage = OneStepStage.Granting
        val p = prog
        if (stage == OneStepStage.Granting && p != null && p.round != startRound && !p.running) {
            refreshed()
            io.markGuided(PermGuide.PHONE_SHELL)
            val blockedByMiui = p.failed.any { ShellGrants.needsMiuiSecurity(it.note) }
            if (PermGuide.afterGrant(blockedByMiui, retried) == PermGuide.AfterGrant.RetryMiuiSecurity) stage = OneStepStage.RetryMiui
            else { stage = OneStepStage.None; scope.launch { manual() } }
        }
    }
    // 助手在却迟迟没跑完（不该发生）：一分钟后不再等，走逐项引导
    LaunchedEffect(stage) { if (stage == OneStepStage.Granting) { delay(60_000); toManual("开权限一分钟没跑完") } }
    if (stage != OneStepStage.None) {
        OneStepDialog(stage, shell, prog?.takeIf { it.round != startRound }, onPair = ::goPair, onManual = { toManual("点了「不配对，逐项手动开」") }, onBack = { toManual("按了返回键") }, onRetry = {
            val sh = ShellChannel.shellOrNull()
            val keys = prog?.failed?.map { it.key }?.toSet().orEmpty()
            if (sh == null || keys.isEmpty()) toManual("再试时没有助手或没有失败项") else {
                retried = true
                startRound = prog?.round ?: 0
                stage = OneStepStage.Granting
                scope.launch { ShellGrants.run(ctx, sh, keys) }
            }
        })
        LifecycleEventEffect(Lifecycle.Event.ON_RESUME) {
            if (away != null) { away = null; refreshed() }
            // 刚从某个设置页（开发者选项 / Wi-Fi / 无线调试）回来：按手机此刻的状态接着走，不用再点「去配对」
            if (stage == OneStepStage.Pair) PairingFlow.resume(ctx)
        }
        return
    }
    // 从系统设置回来：只重读状态，不再 400 ms 后自己跳下一项（NEW-06②）：刚从系统页回来，用户还在看这一项的结果，
    // 自动跳屏会把界面抢走、看起来像是自己乱跳；下一步由用户点底部的「下一项：…」走
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) { if (away != null) { away = null; refreshed() } }

    if (todo.isEmpty()) return
    val next = PermGuide.nextStep(todo, visited, ::granted).also { tick }
    Dialog(::close, DialogProperties(usePlatformDefaultWidth = false, dismissOnClickOutside = false)) {
        // 内容少时整块在按钮上方的空间里竖直居中，不再上半屏一大段字、下半屏空着（bugs-0.3.9.3 A4）；多了就滚
        Column(Modifier.fillMaxSize().background(Muse.bg).padding(horizontal = 20.dp)) {
            BoxWithConstraints(Modifier.weight(1f).fillMaxWidth()) {
                Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).heightIn(min = maxHeight).padding(vertical = 20.dp),
                    verticalArrangement = Arrangement.spacedBy(16.dp, Alignment.CenterVertically)) {
                    Text(tr(SystemGrantPolicy.grantText(R.string.pg_title)), style = MuseType.pageTitle, modifier = Modifier.semantics { heading() })
                    Text(tr(if (prompted) SystemGrantPolicy.grantText(R.string.pg_body_after_prompts) else SystemGrantPolicy.grantText(R.string.pg_body)), style = MuseType.body, color = Muse.textSecondary)
                    // 被功能开关关着的项不在这一页列：说清少了哪几项，别让用户以为该列的都在这里（ui/ModuleOffNotice.kt）。
                    // 这一页是 Dialog，点一下换页会把「引导过」的记录一次标完，所以这里只显示、不带跳转。
                    ModuleOffNotice(ModuleOff.hiddenModules(PermGuide.DIRECT + PermGuide.SETTINGS, emptyList(), dev.yoli.pam.node.PhoneModules.switches()))
                    MuseCard(padding = PaddingValues(0.dp)) {
                        todo.forEachIndexed { i, item ->
                            if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
                            StepRow(ctx, i + 1, item, guideState(ctx, item, blocked).also { tick }, tried = item in visited, blocked = blocked) { go(item) }
                        }
                    }
                }
            }
            Column(Modifier.padding(top = 8.dp, bottom = 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                if (next != null) {
                    val text = if (visited.isEmpty()) tr(R.string.pg_start) else tr(R.string.pg_next_fmt, tr(stepLabel(next)))
                    Pill(text, { go(next) }, Modifier.fillMaxWidth(), kind = PillKind.Primary, large = true)
                    Pill(tr(R.string.pg_skip), ::close, Modifier.fillMaxWidth(), large = true)
                } else Pill(tr(R.string.done), ::close, Modifier.fillMaxWidth(), kind = PillKind.Primary, large = true)
            }
        }
    }
}

/** 受限模式（SystemGrantPolicy）：首次打开只列通知和后台运行（小米另加自启动），每一步都由用户点了才弹系统授权框或去系统设置；
 *  不推无线调试配对，也不替用户开任何授权。收工（点完 / 跳过 / 没有要问的）用 [onDone] 交还阶段 */
@Composable
private fun UserOnlyPermGuideHost(onDone: () -> Unit) {
    val ctx = LocalContext.current
    val g = LocalGraph.current
    val io = remember { PermGuide.io(ctx) }
    var todo by remember { mutableStateOf<List<String>>(emptyList()) }
    var visited by remember { mutableStateOf(setOf<String>()) }
    var away by remember { mutableStateOf<String?>(null) }
    var tick by remember { mutableIntStateOf(0) }
    var runtimeAsks by remember { mutableStateOf<List<String>>(emptyList()) }
    var requested by remember { mutableStateOf<List<String>>(emptyList()) }
    var requestedAt by remember { mutableStateOf(0L) }
    var blocked by remember { mutableStateOf<List<String>>(emptyList()) } // 这一轮批量申请时系统没弹框就拒了的项
    var prompted by remember { mutableStateOf(false) } // 这一轮真的弹过系统授权框
    fun applicable(item: String) = applicable(ctx, item, blocked)
    fun granted(item: String) = granted(ctx, item, blocked)
    // 授权变了：重报给 Core（权限 + 数据源 is_permission_granted），采集器按新权限挂上并启动回填
    fun refreshed() { dev.yoli.pam.node.PermissionAsks.refreshAfterChange(ctx); tick++ }
    val launcher = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { res ->
        dev.yoli.pam.node.PermissionAsks.recordSystemDialog(ctx, res.keys.toTypedArray())
        blocked = PermGuide.autoDenied(requested, ::granted, android.os.SystemClock.elapsedRealtime() - requestedAt)
        prompted = PermGuide.promptsShown(requested.size, blocked.size)
        requested = emptyList()
        todo = PermGuide.firstRunSettings(::applicable, ::granted, io)
        refreshed()
        // 申请回来的项目勾完之后一样可能没有剩余项：这一层没东西可显示就交还阶段
        if (todo.isEmpty() && runtimeAsks.isEmpty()) onDone()
    }
    fun go(item: String) {
        io.markGuided(item); visited = visited + item; away = item
        // 没离开 Familiar（已经开着 / 直接办了）就不会有 ON_RESUME，自己刷新并接着走下一项
        if (!openSettings(ctx, item)) { away = null; refreshed() }
    }
    fun close() {
        (todo + runtimeAsks).forEach(io::markGuided)
        todo = emptyList(); runtimeAsks = emptyList(); refreshed(); onDone()
    }

    LaunchedEffect(Unit) {
        delay(600) // 主界面先出来再弹
        runtimeAsks = PermGuide.firstRunDirect(::applicable, ::granted, io)
        todo = PermGuide.firstRunSettings(::applicable, ::granted, io)
        if (runtimeAsks.isNotEmpty() || todo.isNotEmpty()) AppLog.i("PermGuide", "首启最小权限：弹框 ${runtimeAsks.size} 项、去设置 ${todo.size} 项")
        else onDone() // 没有要问的：这一层不出，交还阶段（别让首启覆盖层空挂在这一阶段）
    }
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) { if (away != null) { away = null; refreshed() } }

    if (todo.isEmpty() && runtimeAsks.isEmpty()) return
    val next = PermGuide.nextStep(todo, visited, ::granted).also { tick }
    Dialog(::close, DialogProperties(usePlatformDefaultWidth = false, dismissOnClickOutside = false)) {
        // 内容少时整块在按钮上方的空间里竖直居中，不再上半屏一大段字、下半屏空着（bugs-0.3.9.3 A4）；多了就滚
        Column(Modifier.fillMaxSize().background(Muse.bg).padding(horizontal = 20.dp)) {
            BoxWithConstraints(Modifier.weight(1f).fillMaxWidth()) {
                Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).heightIn(min = maxHeight).padding(vertical = 20.dp),
                    verticalArrangement = Arrangement.spacedBy(16.dp, Alignment.CenterVertically)) {
                    Text(tr(SystemGrantPolicy.grantText(R.string.pg_title)), style = MuseType.pageTitle, modifier = Modifier.semantics { heading() })
                    Text(tr(if (prompted) SystemGrantPolicy.grantText(R.string.pg_body_after_prompts) else SystemGrantPolicy.grantText(R.string.pg_body)), style = MuseType.body, color = Muse.textSecondary)
                    if (runtimeAsks.isNotEmpty()) Text(tr(R.string.ob_s1_body), style = MuseType.body) // 能弹框的只有通知这一项
                    // 这里不列 ModuleOffNotice（NEW-06②）：受限模式首启只有通知 + 后台运行这两项，本来就不该出现
                    // 「有哪些项被功能开关挡着」这种模块配置说明——首启讲的是怎么把这台手机接上，不是模块开关
                    if (todo.isNotEmpty()) MuseCard(padding = PaddingValues(0.dp)) {
                        todo.forEachIndexed { i, item ->
                            if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
                            StepRow(ctx, i + 1, item, guideState(ctx, item, blocked).also { tick }, tried = item in visited, blocked = blocked) { go(item) }
                        }
                    }
                }
            }
            Column(Modifier.padding(top = 8.dp, bottom = 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                if (runtimeAsks.isNotEmpty()) {
                    Pill(tr(R.string.allow_notif), {
                        requested = runtimeAsks
                        requested.forEach(io::markGuided)
                        requestedAt = android.os.SystemClock.elapsedRealtime()
                        runtimeAsks = emptyList()
                        launcher.launch(requested.flatMap { SysPerms.runtimePerms(it).asList() }.distinct().toTypedArray())
                    }, Modifier.fillMaxWidth(), kind = PillKind.Primary, large = true)
                    Pill(tr(R.string.pg_skip), ::close, Modifier.fillMaxWidth(), large = true)
                } else if (next != null) {
                    Pill(tr(R.string.pg_next_fmt, tr(stepLabel(next))), { go(next) }, Modifier.fillMaxWidth(), kind = PillKind.Primary, large = true)
                    Pill(tr(R.string.pg_skip), ::close, Modifier.fillMaxWidth(), large = true)
                } else Pill(tr(R.string.done), ::close, Modifier.fillMaxWidth(), kind = PillKind.Primary, large = true)
            }
        }
    }
}

@Composable
private fun StepRow(ctx: Context, n: Int, item: String, state: PermGuide.State, tried: Boolean, blocked: List<String>, onGo: () -> Unit) {
    val pkg = guidePackage(ctx, item)
    val locked = remember(item) { item in LOCKABLE && PermGuide.restricted(ctx, pkg) }
    val on = state == PermGuide.State.On
    val status = PermGuide.rowStatus(state, tried)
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
                Text(tr(stepLabel(item)), style = MuseType.cardTitle, modifier = Modifier.weight(1f))
                Spacer(Modifier.size(8.dp))
                Text(tr(when (status) {
                    PermGuide.RowStatus.On -> R.string.np_on
                    PermGuide.RowStatus.NotOn -> R.string.pg_not_on
                    PermGuide.RowStatus.Seen -> R.string.pg_seen
                    PermGuide.RowStatus.TurnOn -> R.string.np_turn_on
                }), style = MuseType.caption.copy(color = if (status == PermGuide.RowStatus.TurnOn || status == PermGuide.RowStatus.NotOn) Muse.accent else Muse.textTertiary))
            }
            Text(tr(stepWhy(item)), style = MuseType.caption)
            if (!on) Text(tr(stepHow(item)), style = MuseType.caption.copy(color = Muse.text))
            if (item == PermGuide.MIUI_POPUP && !on) {
                // 三项各自的状态：读得到就写开没开，用户回来一眼看出还差哪项
                Text(miuiExtras(ctx).joinToString(tr(R.string.list_sep)) { (label, v) ->
                    tr(label) + tr(R.string.colon_sep) + tr(when (v) { true -> R.string.np_on; false -> R.string.pg_not_on; null -> R.string.pg_unknown })
                }, style = MuseType.caption)
                Text(tr(R.string.pg_only_always_allow), style = MuseType.caption)
            }
            val missing = blocked.filterNot { runtimeOn(ctx, it) }
            if (!on && missing.isNotEmpty() && (item == PermGuide.APP_PERMS || item == PermGuide.MIUI_POPUP))
                Text(tr(R.string.pg_blocked_fmt, missing.mapNotNull(::sysRowLabel).joinToString(tr(R.string.list_sep)) { tr(it) }), style = MuseType.caption)
            if (item == PermGuide.MIUI_POPUP) Text(tr(R.string.pg_miui_autostart), style = MuseType.caption.copy(color = Muse.accent),
                modifier = Modifier.clickable(role = Role.Button) { openAutostart(ctx) }.padding(vertical = 4.dp))
            if (locked && !on) {
                Text(tr(R.string.pg_restricted_fmt, tr(R.string.app_name)), style = MuseType.caption)
                Text(tr(R.string.pg_unlock), style = MuseType.caption.copy(color = Muse.accent),
                    modifier = Modifier.clickable(role = Role.Button) { openAppInfo(ctx, pkg) }.padding(vertical = 4.dp))
            }
        }
    }
}

/** 「一步」引导页现在在哪：Pair 等用户去配对；Granting Familiar 正在用 shell 开权限；RetryMiui 小米的「USB 调试（安全设置）」没开，提示后再试一次 */
internal enum class OneStepStage { None, Pair, Granting, RetryMiui }

/** 进度那一行：还没开始数（刚配对上、先自授修改系统设置的授权）只写「正在帮你开齐权限…」，开始后带 N/M */
internal fun grantingText(p: ShellGrants.Progress?): String =
    if (p == null || p.total == 0) tr(R.string.pg1_granting) else tr(R.string.pg1_granting_fmt, p.done, p.total)

@Composable
private fun OneStepDialog(stage: OneStepStage, shell: ShellChannel.Status, prog: ShellGrants.Progress?, onPair: () -> Unit, onManual: () -> Unit, onBack: () -> Unit, onRetry: () -> Unit) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var beat by remember { mutableIntStateOf(0) }
    LaunchedEffect(Unit) { while (true) { delay(1_000); beat++ } }
    val mode = PairingFlow.mode(ctx).also { beat }
    // 正在开权限时不让关（几秒就完）；别的时候按返回 = 不配对，走逐项引导
    Dialog({ if (stage != OneStepStage.Granting) onBack() }, DialogProperties(usePlatformDefaultWidth = false, dismissOnClickOutside = false)) {
        Column(Modifier.fillMaxSize().background(Muse.bg).padding(horizontal = 20.dp)) {
            BoxWithConstraints(Modifier.weight(1f).fillMaxWidth()) {
                Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).heightIn(min = maxHeight).padding(vertical = 20.dp),
                    verticalArrangement = Arrangement.spacedBy(16.dp, Alignment.CenterVertically)) {
                    when (stage) {
                        OneStepStage.Granting -> {
                            Text(grantingText(prog), style = MuseType.pageTitle, modifier = Modifier.semantics { heading() })
                            Text(tr(R.string.pg1_granting_body), style = MuseType.body, color = Muse.textSecondary)
                        }
                        OneStepStage.RetryMiui -> {
                            Text(tr(R.string.pg1_retry_title), style = MuseType.pageTitle, modifier = Modifier.semantics { heading() })
                            Text(tr(R.string.pg1_retry_body), style = MuseType.body, color = Muse.textSecondary)
                        }
                        else -> {
                            val next = PairingFlow.next(ctx).also { beat }
                            // 前提没齐时只说真正缺的那一项（状态一变自己接着办）；不再是「没 Wi-Fi」一句话
                            val hint = when (next) { is PairPlan.Next.Guide -> next.why; is PairPlan.Next.Wait -> next.why; else -> null }
                            val cfg = LocalConfiguration.current
                            val compact = PairInput.compact(remember(cfg) { PairingFlow.inMultiWindow(ctx) }, ShellChannel.paired(ctx))
                            Text(tr(if (compact) R.string.pg1_split_title else R.string.pg1_title), style = MuseType.pageTitle, modifier = Modifier.semantics { heading() })
                            if (hint != null) Text(tr(PairingFlow.whyText(hint)), style = MuseType.caption.copy(color = Muse.destructive))
                            when (mode) {
                                PairPlan.Mode.Auto -> Text(tr(SystemGrantPolicy.grantText(R.string.pg1_auto_body)), style = MuseType.body, color = Muse.textSecondary)
                                PairPlan.Mode.EnableA11y -> Text(tr(R.string.pg1_a11y_body), style = MuseType.body, color = Muse.textSecondary)
                                PairPlan.Mode.Unlock -> Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                                    for (id in listOf(R.string.pg1_unlock_1, R.string.pg1_unlock_2, R.string.pg1_unlock_3, SystemGrantPolicy.grantText(R.string.pg1_unlock_auto)))
                                        Text(tr(id), style = MuseType.body, color = Muse.textSecondary)
                                }
                                PairPlan.Mode.CodeOnly -> Unit
                            }
                            if (mode == PairPlan.Mode.CodeOnly && !compact) MuseCard {
                                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                                    // 每秒读一次系统开关，做完一步自动打勾、下一步亮起来；读不准的手机上每步有「我已经打开了」；做完的步骤点一下回去重做
                                    val cr = ctx.contentResolver
                                    val devAtStart = remember { dev.yoli.pam.hands.shell.DeveloperSettings.developerOptions(cr) }
                                    val wifiAtStart = remember { ShellChannel.wifiConnected(ctx) }
                                    var manualDone by remember { mutableStateOf(emptySet<PermGuide.PairStep>()) }
                                    val marks = PermGuide.pairMarks(
                                        dev.yoli.pam.hands.shell.DeveloperSettings.developerOptions(cr), ShellChannel.wifiConnected(ctx),
                                        dev.yoli.pam.hands.shell.DeveloperSettings.wirelessDebugging(cr),
                                        ShellChannel.paired(ctx), shell.state == ShellChannel.State.Running, manualDone,
                                    )
                                    LaunchedEffect(marks) { AppLog.i("PermGuide", "配对步骤 " + marks.entries.joinToString(" ") { "${it.key}=${it.value}" }) }
                                    // 清单开头一行通用提示（不分机型、不写品牌）
                                    Text(tr(SystemGrantPolicy.grantText(R.string.pg1_tip)), style = MuseType.caption.copy(color = Muse.accent))
                                    val miui = MiuiPerms.isMiui()
                                    PermGuide.pairLines(!devAtStart, !wifiAtStart, marks).forEachIndexed { i, (line, mark) ->
                                        val step = when (line) {
                                            PermGuide.PairLine.Dev -> PermGuide.PairStep.Dev
                                            PermGuide.PairLine.Wifi -> PermGuide.PairStep.Wifi
                                            PermGuide.PairLine.Wireless -> PermGuide.PairStep.Wireless
                                            else -> PermGuide.PairStep.Pair
                                        }
                                        val id = when (line) {
                                            PermGuide.PairLine.Dev -> if (miui) R.string.pg1_step_dev_miui else R.string.pg1_step_dev
                                            PermGuide.PairLine.Wifi -> R.string.pg1_step_wifi
                                            PermGuide.PairLine.Wireless -> SystemGrantPolicy.grantText(R.string.pg1_step_wireless)
                                            PermGuide.PairLine.Pair -> R.string.pg1_step_pair
                                            PermGuide.PairLine.Code -> R.string.pg1_step_code
                                        }
                                        val redo = {
                                            AppLog.i("PermGuide", "点了第 ${i + 1} 行（$line，${mark}）去系统页")
                                            manualDone = manualDone - step
                                            when (step) {
                                                // 没做完的步骤交给 PairingFlow 按快照办（能直接办的直接办）；做完又想重做的才原样去那一页
                                                PermGuide.PairStep.Dev -> if (mark == PermGuide.Mark.Done) startFirst(ctx, dev.yoli.pam.hands.shell.DeveloperSettings.aboutPhone()) else PairingFlow.start(ctx)
                                                PermGuide.PairStep.Wifi -> if (mark == PermGuide.Mark.Done) startFirst(ctx, dev.yoli.pam.hands.shell.DeveloperSettings.wifiPage()) else PairingFlow.start(ctx)
                                                else -> { PairingFlow.start(ctx) }
                                            }
                                        }
                                        Column(Modifier.fillMaxWidth().clickable(role = Role.Button, onClick = redo)) {
                                            Row(verticalAlignment = Alignment.CenterVertically) {
                                                Text((if (mark == PermGuide.Mark.Done) "✓ " else "${i + 1}. ") + tr(id), style = MuseType.body, modifier = Modifier.weight(1f),
                                                    color = when (mark) { PermGuide.Mark.Done -> Muse.textTertiary; PermGuide.Mark.Current -> Muse.text; PermGuide.Mark.Todo -> Muse.textSecondary })
                                                if (mark == PermGuide.Mark.Done) Text(tr(R.string.pg1_redo), style = MuseType.caption.copy(color = Muse.accent))
                                            }
                                            // 当前步、且是系统读得到的开关：读不准时点一下自己标成做完（配对 / 填码不用，配上了自然打勾）
                                            if (mark == PermGuide.Mark.Current && line != PermGuide.PairLine.Pair && line != PermGuide.PairLine.Code)
                                                Text(tr(R.string.pg1_done_btn), style = MuseType.caption.copy(color = Muse.accent),
                                                    modifier = Modifier.clickable(role = Role.Button) {
                                                        AppLog.i("PermGuide", "点了「我已经打开了」（$step）"); manualDone = manualDone + step
                                                    }.padding(vertical = 8.dp))
                                        }
                                    }
                                    // 配对这一步的三个图标（照 Mika）：点哪一行、通知在哪、在哪填数字
                                    if (marks.getValue(PermGuide.PairStep.Pair) != PermGuide.Mark.Done) PairIcons()
                                    // 无障碍：出现但默认跳过（不点也往下走；配对后 Familiar 自己会开）
                                    SideRow(R.string.pg1_side_a11y, PermGuide.a11yMark(PermGuide.a11yEnabled(ctx).also { beat })) {
                                        if (PermGuide.restricted(ctx, ctx.packageName)) openAppInfo(ctx, ctx.packageName) else SysPerms.openA11y(ctx)
                                    }
                                    // 配对通知收不到（通知没开 / 「配对」频道被关）：说出来，给修复按钮；配对的 6 位数字也能在下面直接填
                                    if (!ShellChannel.paired(ctx) && PairingFlow.channelBlocked(ctx).also { beat }) {
                                        Text(tr(R.string.pg1_notif_off), style = MuseType.caption.copy(color = Muse.destructive))
                                        Text(tr(R.string.pg1_notif_fix), style = MuseType.caption.copy(color = Muse.accent),
                                            modifier = Modifier.clickable(role = Role.Button) { AppLog.i("PermGuide", "点了「去打开通知」"); PairingFlow.openChannelSettings(ctx) }.padding(vertical = 8.dp))
                                    }
                                    // 助手没起来：点出最可能卡在哪一步
                                    PermGuide.stuckAt(shell.state == ShellChannel.State.WirelessOff, shell.state == ShellChannel.State.Failed, ShellChannel.wifiConnected(ctx))?.let { st ->
                                        Text(tr(R.string.pg1_stuck_fmt, tr(when (st) {
                                            PermGuide.PairStep.Dev -> R.string.pg1_short_dev
                                            PermGuide.PairStep.Wifi -> R.string.pg1_short_wifi
                                            PermGuide.PairStep.Wireless -> R.string.pg1_short_wireless
                                            PermGuide.PairStep.Pair -> R.string.pg1_short_pair
                                        })), style = MuseType.caption.copy(color = Muse.destructive))
                                    }
                                }
                            }
                            // 配对上了但助手没连回来、配对失效这类：把原因写出来
                            val note = when (shell.state) {
                                ShellChannel.State.Connecting -> tr(R.string.pg1_connecting)
                                ShellChannel.State.Failed -> shell.detail?.takeIf { ShellChannel.paired(ctx) }
                                else -> null
                            }
                            if (note != null) Text(note, style = MuseType.caption)
                            val pairState by PairInput.state.collectAsStateWithLifecycle()
                            if (mode == PairPlan.Mode.CodeOnly) {
                                if (!ShellChannel.paired(ctx)) ManualCode { c -> PairingFlow.submit(ctx, c, null) }
                            } else (pairState as? PairInput.State.Failed)?.let { Text(it.message, style = MuseType.caption.copy(color = Muse.destructive)) }
                        }
                    }
                }
            }
            Column(Modifier.padding(top = 8.dp, bottom = 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                when (stage) {
                    OneStepStage.Granting -> Unit
                    OneStepStage.RetryMiui -> {
                        Pill(tr(R.string.pg1_retry), onRetry, Modifier.fillMaxWidth(), kind = PillKind.Primary, large = true)
                        Pill(tr(R.string.pg1_manual), onManual, Modifier.fillMaxWidth(), large = true)
                    }
                    else -> {
                        val go = when (mode) {
                            PairPlan.Mode.EnableA11y -> R.string.pg1_go_a11y
                            PairPlan.Mode.Unlock -> R.string.pg1_go_unlock
                            else -> R.string.pg1_go
                        }
                        Pill(tr(go), onPair, Modifier.fillMaxWidth(), kind = PillKind.Primary, large = true)
                        if (mode == PairPlan.Mode.EnableA11y || mode == PairPlan.Mode.Unlock) Pill(tr(R.string.pg1_skip_a11y), { PairingFlow.skipAccessibility(ctx) }, Modifier.fillMaxWidth(), large = true)
                        Pill(tr(R.string.pg1_manual), onManual, Modifier.fillMaxWidth(), large = true)
                    }
                }
            }
        }
    }
}

private fun startFirst(ctx: Context, intents: List<Intent>) {
    for (i in intents) if (runCatching { ctx.startActivity(Intent(i).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }.isSuccess) return
}

/** 配对页上不挡路的一行：未开前缀「·」+ 右边「去打开」，开了打勾 */
@Composable
private fun SideRow(label: Int, mark: PermGuide.Mark, onOpen: () -> Unit) {
    val done = mark == PermGuide.Mark.Done
    Row(Modifier.fillMaxWidth().heightIn(min = 44.dp).clickable(role = Role.Button, onClick = onOpen), verticalAlignment = Alignment.CenterVertically) {
        Text((if (done) "✓ " else "· ") + tr(label), style = MuseType.body, color = if (done) Muse.textTertiary else Muse.textSecondary, modifier = Modifier.weight(1f))
        if (!done) Text(tr(R.string.pg1_side_open), style = MuseType.caption.copy(color = Muse.accent))
    }
}

/** 配对一步的三个图标：点「使用配对码配对设备」那一行 → 顶部通知 → 填 6 位数字 */
@Composable
private fun PairIcons() {
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceEvenly) {
        listOf(FamiliarIcons.list to R.string.pg1_icon_pair, FamiliarIcons.bell to R.string.pg1_icon_notif, FamiliarIcons.keyboard to R.string.pg1_icon_code).forEach { (icon, text) ->
            Column(Modifier.weight(1f), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Icon(icon, null, Modifier.size(24.dp), tint = Muse.accent)
                Text(tr(text), style = MuseType.caption, textAlign = TextAlign.Center)
            }
        }
    }
}
