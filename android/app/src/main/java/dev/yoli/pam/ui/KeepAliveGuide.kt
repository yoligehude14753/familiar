// 后台保活引导（Android 11 及以下，首启之后再进主框架）：通知权限、电池优化白名单、自启动设置页（不加就可能被系统关掉后台）。
// 受限模式下和首启最小权限是同一条规则（node/PermGuide.kt FIRST_RUN_*）：只要通知和后台运行，自启动只在小米 / HyperOS 上列；
// 这一页列过的项点「完成」时都记 guided_v.<项>，进主框架后首启引导不再问第二遍。无限制模式照旧列三项、各家 ROM 都列自启动。
package dev.yoli.pam.ui
import dev.yoli.pam.R
import dev.yoli.pam.tr

import android.Manifest
import android.annotation.SuppressLint
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.PowerManager
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.compose.LifecycleEventEffect

internal fun ignoringBattery(ctx: Context) = ctx.getSystemService(PowerManager::class.java).isIgnoringBatteryOptimizations(ctx.packageName)
private fun notifGranted(ctx: Context) = if (Build.VERSION.SDK_INT < 33) {
    NotificationManagerCompat.from(ctx).areNotificationsEnabled()
} else {
    ContextCompat.checkSelfPermission(ctx, Manifest.permission.POST_NOTIFICATIONS) == android.content.pm.PackageManager.PERMISSION_GRANTED
}

@SuppressLint("BatteryLife")
internal fun requestBatteryWhitelist(ctx: Context) {
    dev.yoli.pam.node.PermLinks.launch(ctx, dev.yoli.pam.node.PermLinks.battery(ctx.packageName))
}

/** 各家 ROM 的自启动 / 后台管理页；都打不开就退到应用详情页。 */
internal fun openAutostart(ctx: Context) {
    val candidates = listOf(
        "com.miui.securitycenter" to "com.miui.permcenter.autostart.AutoStartManagementActivity",
        "com.huawei.systemmanager" to "com.huawei.systemmanager.startupmgr.ui.StartupNormalAppListActivity",
        "com.huawei.systemmanager" to "com.huawei.systemmanager.optimize.process.ProtectActivity",
        "com.hihonor.systemmanager" to "com.hihonor.systemmanager.startupmgr.ui.StartupNormalAppListActivity",
        "com.coloros.safecenter" to "com.coloros.safecenter.permission.startup.StartupAppListActivity",
        "com.coloros.safecenter" to "com.coloros.safecenter.startupapp.StartupAppListActivity",
        "com.oplus.safecenter" to "com.oplus.safecenter.startupapp.view.StartupAppListActivity",
        "com.vivo.permissionmanager" to "com.vivo.permissionmanager.activity.BgStartUpManagerActivity",
        "com.iqoo.secure" to "com.iqoo.secure.ui.phoneoptimize.BgStartUpManager",
        "com.meizu.safe" to "com.meizu.safe.permission.SmartBGActivity",
        "com.samsung.android.lool" to "com.samsung.android.sm.battery.ui.BatteryActivity",
    )
    for ((pkg, cls) in candidates) {
        val i = Intent().setComponent(ComponentName(pkg, cls)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        if (runCatching { ctx.startActivity(i) }.isSuccess) return
    }
    runCatching { ctx.startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:${ctx.packageName}")).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
}

/**
 * 首启的保活页（Android 12 以下、没有 shell 通道时才要）**排在五屏引导之后**：
 * 以前它是 MainActivity 里 `Route.KeepAlive`，排在 `Route.Main` 之前，而五屏引导挂在主脚手架里 ——
 * 用户停在保活页（或者干脆没点「完成」），五屏引导一屏都挂不上（wave11 真机 B 段：只出保活 1 屏、五屏一屏未出）。
 * 现在引导在前、保活在后：阶段由 [StartupOverlayHost] 说了算 —— 只有判据
 * `needsKeepAliveGuide(onboarded, ShellChannel.supported())` 为真时它才把这一层挂上来
 * （Android 11 / API 30 且没引导过才出，API 31+ 有 shell 通道时直达权限逐项引导）。
 * 点完「完成」用 [onDone] 交还阶段；这一页只问一次，之后只在 设置 › 权限 里开。
 */
@Composable
fun KeepAliveAfterGuide(onDone: () -> Unit) {
    val g = LocalGraph.current
    val conn by g.client.state.collectAsStateWithLifecycle()
    // 没连上就不画（这段由连接遮罩负责）：阶段停在 ShowingKeepAlive，连回来再出
    if (conn !is dev.yoli.pam.net.ConnState.Connected) return
    KeepAliveGuideScreen {
        g.store.onboarded = true // 完成 / 看过都算问过：之后只在 设置 › 权限 里开
        onDone()
    }
}

@Composable
fun KeepAliveGuideScreen(onDone: () -> Unit) {
    val ctx = LocalContext.current
    var tick by remember { mutableIntStateOf(0) }
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) { tick++ }
    val notifLauncher = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { tick++ }
    val notifOk = remember(tick) { notifGranted(ctx) }
    val batteryOk = remember(tick) { ignoringBattery(ctx) }
    val guideRecords = remember { dev.yoli.pam.node.PermGuide.io(ctx) }
    val restricted = dev.yoli.pam.SystemGrantPolicy.userOnlySystemGrants
    val showAutostart = !restricted || dev.yoli.pam.node.MiuiPerms.isMiui()
    // 记一笔，之后「通知」页 / 提示条不再当“还没问过”；同时记 guided_v.notifications，进主框架后首启引导不再弹第二次
    fun askNotifications() { markNotifAsked(ctx); guideRecords.markGuided("notifications"); notifLauncher.launch(Manifest.permission.POST_NOTIFICATIONS) }
    LaunchedEffect(Unit) { if (!notifGranted(ctx) && Build.VERSION.SDK_INT >= 33) askNotifications() }

    // 版式同首屏（Disclosure.kt）：Muse.bg、左右 20dp、状态栏下 36dp、MuseType 字号，「完成」固定在底部（§5.1/§5.2，F14）
    Column(Modifier.fillMaxSize().background(Muse.bg).statusBarsPadding().navigationBarsPadding().padding(horizontal = 20.dp)) {
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(20.dp)) {
            Spacer(Modifier.height(36.dp))
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(tr(R.string.ob_title), style = MuseType.pageTitle, modifier = Modifier.semantics { heading() })
                Text(tr(R.string.ob_body), style = MuseType.body, color = Muse.textSecondary)
            }
            val legacy = Build.VERSION.SDK_INT < 33
            Step(
                tr(R.string.ob_s1),
                tr(R.string.ob_s1_body),
                notifOk,
                tr(if (legacy) R.string.go_settings else R.string.allow_notif),
                keepAction = legacy
            ) {
                if (legacy) openAppNotifSettings(ctx) else askNotifications()
            }
            Step(tr(R.string.ob_s2), tr(R.string.ob_s2_body), batteryOk, tr(R.string.go_settings)) {
                guideRecords.markGuided(dev.yoli.pam.node.PermGuide.BATTERY) // 首启引导页里不再列这一项
                requestBatteryWhitelist(ctx)
            }
            if (showAutostart) Step(tr(R.string.ob_s3), tr(R.string.ob_s3_body), null, tr(R.string.go_settings)) {
                guideRecords.markGuided(dev.yoli.pam.node.PermGuide.MIUI_AUTOSTART) // 小米手机首启引导页里不再列自启动
                openAutostart(ctx)
            }
        }
        Pill(tr(R.string.done), {
            // 没点的项也算问过（用户看过、选择不开）：只问一次，之后只在 设置 › 权限 里开
            if (restricted) (dev.yoli.pam.node.PermGuide.FIRST_RUN_DIRECT + dev.yoli.pam.node.PermGuide.FIRST_RUN_SETTINGS).forEach(guideRecords::markGuided)
            onDone()
        }, Modifier.fillMaxWidth().padding(vertical = 16.dp), kind = PillKind.Primary)
    }
}

@Composable
private fun Step(title: String, desc: String, ok: Boolean?, action: String, keepAction: Boolean = false, onClick: () -> Unit) {
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(
                title,
                style = MuseType.cardTitle,
                color = Muse.text,
                modifier = Modifier.weight(1f).then(if (keepAction) Modifier.clickable(onClick = onClick) else Modifier),
            )
            if (ok == true) Icon(FamiliarIcons.check, null, tint = Muse.success, modifier = Modifier.size(20.dp))
        }
        Text(desc, style = MuseType.body, color = Muse.textSecondary)
        if (ok != true || keepAction) Pill(action, onClick, Modifier.padding(top = 8.dp), compact = true)
    }
}
