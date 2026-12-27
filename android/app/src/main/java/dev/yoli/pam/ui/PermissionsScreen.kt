// 设置 > 权限（specs/settings-permissions.md 4.6、4.7、4.12、4.14）：原生 Compose 页。
// 「操作」：NodePolicy.Group 每组一行三档 + 「每次都先问我」；「系统授权」：通知、通知使用权、无障碍（Familiar 自己的服务，读屏和操作屏幕用）、使用情况访问、麦克风、位置、后台定位、日历、通讯录、短信、发短信、通话记录、照片、健康、后台运行、自启动，小米 / HyperOS 上多通知类短信、后台弹出界面、锁屏显示；
// 「操作」始终允许但缺系统授权时右侧写「需先开启」，下面一行可点的「去开启」；
// 回到前台（ON_RESUME）重读，不缓存"已开启"（健康例外：Health Connect 查询是异步的，页面按 tick 刷新 SysPerms.healthGranted）；
// 「主动上报」：DataSources.Source 每源一个开关（默认值见 DataSources.DEFAULT_ON），缺系统授权时显示关 + 「去开启」，切换后 DataSourceWatchers.sync；「记住的选择」：Core grants.list / grants.revoke。
// 「配对后自动开启的」：ShellGrants 替用户开过的授权，逐项可关（PermissionsIndex.kt）；底部「其他权限」：Core permissions.index，其余几处能改「允许了什么」的设置页。
// 缺权限的通知点进来时 focus 指到那一行并立即弹系统授权框；官方版（SystemGrantPolicy）只定位到那一行，用户确认后才发起授权。
package dev.yoli.pam.ui

import android.Manifest
import android.app.Activity
import android.content.Context
import android.content.ContextWrapper
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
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
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.unit.dp
import androidx.core.app.ActivityCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import androidx.health.connect.client.HealthConnectClient
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.Graph
import dev.yoli.pam.R
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.net.ViewCache
import dev.yoli.pam.SystemGrantPolicy
import dev.yoli.pam.node.DataSourceWatchers
import dev.yoli.pam.node.DataSources
import dev.yoli.pam.node.HealthPermissions
import dev.yoli.pam.node.NodePolicy
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

/** 系统授权状态（4.7）。权限页、首次引导、node.register 共用同一套检测 */
object SysPerms {
    enum class State { Granted, Approximate, Denied, NotDetermined, Unknown }

    private const val PREFS = "pam_node_perm"
    private fun sp(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
    fun markAsked(ctx: Context, item: String) = sp(ctx).edit().putBoolean("asked.$item", true).apply()
    /** 有运行时权限的那几行（markAskedPerms 反查用） */
    private val RUNTIME_ITEMS = listOf("notifications", "location", "location_always", "calendar", "calendar_write", "contacts", "sms", "sms_send", "call_log", "phone_call", "photos", "recordings", "microphone")

    /** 运行时弹的系统授权框（PermissionBroker → MainActivity）也记一次，按系统权限名反查是哪一项 */
    fun markAskedPerms(ctx: Context, perms: Array<String>) =
        RUNTIME_ITEMS.filter { item -> runtimePerms(item).any { it in perms } }.forEach { markAsked(ctx, it) }
    private fun asked(ctx: Context, item: String) = sp(ctx).getBoolean("asked.$item", false)

    private fun has(ctx: Context, p: String) = ContextCompat.checkSelfPermission(ctx, p) == PackageManager.PERMISSION_GRANTED

    fun runtimePerms(item: String): Array<String> = when (item) {
        "notifications" -> if (Build.VERSION.SDK_INT >= 33) arrayOf(Manifest.permission.POST_NOTIFICATIONS) else emptyArray()
        "location" -> arrayOf(Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION)
        "location_always" -> arrayOf(Manifest.permission.ACCESS_BACKGROUND_LOCATION)
        // 看日程只要读；替你建、改、删日程单独一行，用到写时才问（系统框写「修改日历」，bugs-0.3.9.2 P7）
        "calendar" -> arrayOf(Manifest.permission.READ_CALENDAR)
        "calendar_write" -> arrayOf(Manifest.permission.READ_CALENDAR, Manifest.permission.WRITE_CALENDAR)
        "contacts" -> arrayOf(Manifest.permission.READ_CONTACTS, Manifest.permission.WRITE_CONTACTS)
        "sms" -> arrayOf(Manifest.permission.READ_SMS, Manifest.permission.RECEIVE_SMS)
        "sms_send" -> arrayOf(Manifest.permission.SEND_SMS)
        "call_log" -> arrayOf(Manifest.permission.READ_CALL_LOG)
        "phone_call" -> arrayOf(Manifest.permission.CALL_PHONE)
        "microphone" -> arrayOf(Manifest.permission.RECORD_AUDIO)
        "recordings" -> if (Build.VERSION.SDK_INT >= 33) arrayOf(Manifest.permission.READ_MEDIA_AUDIO) else arrayOf(Manifest.permission.READ_EXTERNAL_STORAGE)
        // API 34+ 同时申请「部分照片」，系统框里才有「选择照片」那一项；视频和照片同组，一起给（相册里的录像也要读）；录音另一组，一起问（录音转成文字）
        "photos" -> when {
            Build.VERSION.SDK_INT >= 34 -> arrayOf(Manifest.permission.READ_MEDIA_IMAGES, Manifest.permission.READ_MEDIA_VIDEO, Manifest.permission.READ_MEDIA_VISUAL_USER_SELECTED, Manifest.permission.READ_MEDIA_AUDIO)
            Build.VERSION.SDK_INT >= 33 -> arrayOf(Manifest.permission.READ_MEDIA_IMAGES, Manifest.permission.READ_MEDIA_VIDEO, Manifest.permission.READ_MEDIA_AUDIO)
            else -> arrayOf(Manifest.permission.READ_EXTERNAL_STORAGE)
        }
        else -> emptyArray()
    }

    /** 健康是否已给（Health Connect 至少给了一项）：HealthPermissions.granted 是 suspend，这里只放缓存，
     *  权限页 LaunchedEffect(tick) 调 refreshHealth 刷新；null = 还没查过 */
    @Volatile var healthGranted: Boolean? = null

    fun healthAvailable(ctx: Context): Boolean =
        runCatching { HealthConnectClient.getSdkStatus(ctx) == HealthConnectClient.SDK_AVAILABLE }.getOrDefault(false)

    suspend fun refreshHealth(ctx: Context) {
        healthGranted = if (healthAvailable(ctx)) runCatching { HealthPermissions.granted(ctx).isNotEmpty() }.getOrNull() else null
    }

    /** Health Connect 没装 / 要更新：去 Play 商店；装了就开它的设置页 */
    fun openHealthConnect(ctx: Context) {
        val status = runCatching { HealthConnectClient.getSdkStatus(ctx) }.getOrDefault(HealthConnectClient.SDK_UNAVAILABLE)
        val store = Intent(Intent.ACTION_VIEW, Uri.parse("market://details?id=com.google.android.apps.healthdata&url=healthconnect%3A%2F%2Fonboarding"))
            .setPackage("com.android.vending").addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        if (status != HealthConnectClient.SDK_UNAVAILABLE_PROVIDER_UPDATE_REQUIRED &&
            runCatching { ctx.startActivity(Intent(HealthConnectClient.ACTION_HEALTH_CONNECT_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }.isSuccess) return
        if (runCatching { ctx.startActivity(store) }.isFailure) openAppDetails(ctx)
    }

    /** 先开 Familiar 自己的通知使用权详情页（Android 11+），部分 ROM 没有就退回列表页，再不行应用信息（跳转链见 PermLinks） */
    fun openNotifAccess(ctx: Context) {
        val cn = dev.yoli.pam.notify.SystemPerms.listenerComponent(ctx).flattenToString()
        dev.yoli.pam.node.PermLinks.launch(ctx, dev.yoli.pam.node.PermLinks.notifAccess(ctx.packageName, cn, Build.VERSION.SDK_INT))
    }

    /** 使用情况访问：先带包名直达 Familiar 那一项（部分 ROM 不认），不行退回列表页，再不行应用信息 */
    fun openUsage(ctx: Context) {
        dev.yoli.pam.node.PermLinks.launch(ctx, dev.yoli.pam.node.PermLinks.usage(ctx.packageName))
    }

    /** 无障碍：先直达 Familiar 的无障碍详情页，不行退到列表页（Familiar 在「已下载的应用」/「已安装的服务」里），见 A11ySettings */
    fun openA11y(ctx: Context) = dev.yoli.pam.accessibility.A11ySettings.open(ctx)

    /** 没问过 → NotDetermined（点了弹系统框）；问过且系统不再弹（被拒过） → Denied（点了去系统设置） */
    fun state(ctx: Context, item: String): State {
        fun runtime(): State {
            val ps = runtimePerms(item)
            // 一行里的几个权限同组、系统一起给；要全给了才算开（读写通讯录、收发短信缺一项命令或采集器会失败）
            if (ps.isNotEmpty() && ps.all { has(ctx, it) }) return State.Granted
            val act = ctx.findActivity()
            val rationale = act != null && ps.any { ActivityCompat.shouldShowRequestPermissionRationale(act, it) }
            return if (!asked(ctx, item) || rationale) State.NotDetermined else State.Denied
        }
        return when (item) {
            "notifications" -> when {
                NotificationManagerCompat.from(ctx).areNotificationsEnabled() -> State.Granted
                Build.VERSION.SDK_INT >= 33 -> runtime().let { if (it == State.Granted) State.Denied else it }
                else -> State.Denied
            }
            "location" -> locationState(has(ctx, Manifest.permission.ACCESS_FINE_LOCATION), has(ctx, Manifest.permission.ACCESS_COARSE_LOCATION)) ?: runtime()
            "location_always" -> runtime()
            "photos" -> photos(ctx).let { (images, video, selected) ->
                photosState(Build.VERSION.SDK_INT, images, video, selected) ?: runtime()
            }
            "calendar", "calendar_write", "contacts", "sms", "sms_send", "call_log", "phone_call", "recordings", "microphone" -> runtime()
            "usage_access" -> if (dev.yoli.pam.node.PermGuide.usageGranted(ctx)) State.Granted else State.Denied
            "notifications_access" -> if (dev.yoli.pam.notify.SystemPerms.isListenerGranted(ctx)) State.Granted else State.Denied
            "accessibility" -> if (dev.yoli.pam.node.PermGuide.a11yEnabled(ctx)) State.Granted else State.Denied
            "phone_shell" -> if (dev.yoli.pam.hands.shell.ShellChannel.running) State.Granted else State.Denied
            "miui_background_popup" -> miuiState(dev.yoli.pam.node.MiuiPerms.backgroundPopupAllowed(ctx))
            "miui_lockscreen" -> miuiState(dev.yoli.pam.node.MiuiPerms.lockscreenAllowed(ctx))
            "miui_notif_sms" -> miuiState(dev.yoli.pam.node.SmsAccess.miuiNotifSmsAllowed(ctx))
            // 小米「锁屏通知」「悬浮通知」：开关本身读不到（PermGuide.MIUI_NOTIF），能确定没开的写「去开启」，其余写「去设置」
            dev.yoli.pam.node.PermGuide.MIUI_NOTIF -> if (notifLock(ctx) == dev.yoli.pam.node.PermGuide.State.Off) State.Denied else State.Unknown
            // Health Connect 不可用 → Unknown（点了去装 / 更新）；可用但还没查过 → NotDetermined
            "health" -> when {
                !healthAvailable(ctx) -> State.Unknown
                healthGranted == true -> State.Granted
                else -> State.NotDetermined
            }
            "background" -> if (ignoringBattery(ctx)) State.Granted else State.Denied
            else -> State.Unknown // 自启动检测不了
        }
    }

    /** 位置一行：精确 + 大致都给了才算开；只给了大致是用户在系统框里选的「大致位置」；只有精确没有大致不是用户能选出来的
     *  （只会是 shell 单独授了精确、或系统撤掉了大致），当没开（null，按没开处理：点了请求一次，系统同组已授会直接补上） */
    fun locationState(fine: Boolean, coarse: Boolean): State? = when {
        fine && coarse -> State.Granted
        coarse -> State.Approximate
        else -> null
    }

    /** 图片、视频、API 34 的「部分照片」各给没给；API 32 及以下图片视频都是 READ_EXTERNAL_STORAGE */
    private fun photos(ctx: Context): Triple<Boolean, Boolean, Boolean> =
        if (Build.VERSION.SDK_INT < 33) has(ctx, Manifest.permission.READ_EXTERNAL_STORAGE).let { Triple(it, it, false) }
        else Triple(has(ctx, Manifest.permission.READ_MEDIA_IMAGES), has(ctx, Manifest.permission.READ_MEDIA_VIDEO),
            Build.VERSION.SDK_INT >= 34 && has(ctx, Manifest.permission.READ_MEDIA_VISUAL_USER_SELECTED))

    /** 照片一行按实际给了什么（bugs-0.3.9.2 R-A15）：图片和视频都给了才算开；只给了一种、或 API 34 只选了部分照片 → 部分开启；都没给 → null */
    fun photosState(sdk: Int, images: Boolean, video: Boolean, selected: Boolean): State? = when {
        images && video -> State.Granted
        images || video || (sdk >= 34 && selected) -> State.Approximate
        else -> null
    }

    /** 首次打开要不要问照片：只给了一种（旧版只要过图片）要补问视频；API 34 用户在系统框里自己选了「部分照片」的不追问 */
    fun photosNeedAsk(sdk: Int, images: Boolean, video: Boolean, selected: Boolean): Boolean =
        photosState(sdk, images, video, selected) != State.Granted && !(sdk >= 34 && selected && !images && !video)

    fun photosNeedAsk(ctx: Context): Boolean = photos(ctx).let { (i, v, s) -> photosNeedAsk(Build.VERSION.SDK_INT, i, v, s) }

    /** 小米「锁屏通知」「悬浮通知」能读到的那部分（PermGuide.notifLockState）：应用通知总开关、「到点提醒」「审批请求」两个渠道够不够悬浮、系统「锁屏显示通知」总开关 */
    private fun notifLock(ctx: Context): dev.yoli.pam.node.PermGuide.State {
        val nm = ctx.getSystemService(android.app.NotificationManager::class.java)
        val headsUp = listOf(dev.yoli.pam.service.Notifier.CH_REMINDER, dev.yoli.pam.service.Notifier.CH_APPROVAL).all { id ->
            nm?.getNotificationChannel(id)?.let { it.importance >= android.app.NotificationManager.IMPORTANCE_HIGH } ?: true // 还没建渠道：按建好时的默认（紧急）
        }
        val lock = runCatching { Settings.Secure.getInt(ctx.contentResolver, "lock_screen_show_notifications") != 0 }.getOrNull()
        return dev.yoli.pam.node.PermGuide.notifLockState(NotificationManagerCompat.from(ctx).areNotificationsEnabled(), headsUp, lock)
    }

    /** 小米专有开关：读不到（隐藏接口被拦）是 Unknown，行上写「去设置」 */
    fun miuiState(allowed: Boolean?): State = when (allowed) { true -> State.Granted; false -> State.Denied; null -> State.Unknown }

    /** node.register 的 permissions（CONTRACT：granted/denied/not_determined/restricted）。accessibility 是 Familiar 自己的无障碍服务：
     *  没开时 Core 不派 phone.use，只在用到时一句话说怎么开 */
    fun report(ctx: Context): Map<String, String> = listOf(
        "notifications", "notifications_access", "location", "location_always", "calendar", "contacts",
        "sms", "sms_send", "call_log", "phone_call", "photos", "health", "background", "accessibility",
    ).associateWith {
        if (it == "notifications_access") return@associateWith dev.yoli.pam.notify.ListenerBind.wire(
            dev.yoli.pam.notify.SystemPerms.isListenerGranted(ctx), dev.yoli.pam.notify.ListenerBind.bound())
        if (it == "accessibility") return@associateWith dev.yoli.pam.node.PermGuide.a11yWire(
            dev.yoli.pam.node.PermGuide.a11yEnabled(ctx), dev.yoli.pam.accessibility.PamAccessibilityService.get() != null)
        when (state(ctx, it)) {
            State.Granted, State.Approximate -> "granted"
            State.NotDetermined -> "not_determined"
            State.Unknown -> "restricted" // 只有健康会到这里：这台手机用不了 Health Connect
            else -> "denied"
        }
    }

    fun toJson(m: Map<String, String>) = JsonObject(m.mapValues { JsonPrimitive(it.value) })

    fun openAppDetails(ctx: Context) {
        runCatching { ctx.startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:${ctx.packageName}")).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
    }

    fun openNotif(ctx: Context) {
        val i = Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, ctx.packageName).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        if (runCatching { ctx.startActivity(i) }.isFailure) openAppDetails(ctx)
    }

    /** 可选项：不开不影响主要功能，权限页单列，不计入「没开完」。其余行都是必需项 */
    val OPTIONAL = setOf("health", "location_always", "calendar_write", "sms_send", "phone_call", "autostart", "phone_shell")

    /** 还没开的必需项（「没开完」只看它）：可选项不算；读不到状态的（Unknown，小米个别开关）不算没开；给了一部分（大致位置、部分照片）算开了 */
    fun missingRequired(keys: List<String>, state: (String) -> State): List<String> =
        keys.filter { it !in OPTIONAL && state(it) in setOf(State.Denied, State.NotDetermined) }

    /** 点通知进权限页时要定位的那一行（MainScaffold 设置；权限页一直在收，页面已经开着时再点通知也会定位） */
    val focus = MutableStateFlow<String?>(null)
}

private tailrec fun Context.findActivity(): Activity? = when (this) {
    is Activity -> this
    is ContextWrapper -> baseContext.findActivity()
    else -> null
}

private data class SysRow(val key: String, val label: Int, val desc: Int, val icon: ImageVector)

/** 授权项在权限页那一行的名字（首次引导的说明框列名字用） */
internal fun sysPermLabel(key: String): Int? = SYS_ROWS.firstOrNull { it.key == key }?.label

private val SYS_ROWS = listOf(
    SysRow("notifications", R.string.np_notifications, R.string.np_notifications_desc, FamiliarIcons.bell),
    SysRow("notifications_access", R.string.nps_notifications_access, R.string.nps_notifications_access_desc, FamiliarIcons.list),
    SysRow("accessibility", R.string.nps_accessibility, R.string.nps_accessibility_desc, FamiliarIcons.hand),
    SysRow("phone_shell", R.string.nps_phone_shell, R.string.nps_phone_shell_desc, FamiliarIcons.ext),
    SysRow("usage_access", R.string.nps_usage_access, R.string.nps_usage_access_desc, FamiliarIcons.clock),
    SysRow("microphone", R.string.nps_microphone, R.string.nps_microphone_desc, FamiliarIcons.mic),
    SysRow("location", R.string.np_location, R.string.np_location_desc, FamiliarIcons.mapPin),
    SysRow("location_always", R.string.nps_location_always, R.string.nps_location_always_desc, FamiliarIcons.pin),
    SysRow("calendar", R.string.np_calendar, R.string.np_calendar_desc, FamiliarIcons.calendar),
    SysRow("calendar_write", R.string.npg_calendar_write, R.string.nps_calendar_write_desc, FamiliarIcons.edit),
    SysRow("contacts", R.string.np_contacts, R.string.np_contacts_desc, FamiliarIcons.people),
    SysRow("sms", R.string.nps_sms, R.string.nps_sms_desc, FamiliarIcons.letter),
    SysRow("sms_send", R.string.nps_sms_send, R.string.nps_sms_send_desc, FamiliarIcons.send),
    SysRow("call_log", R.string.nps_call_log, R.string.nps_call_log_desc, FamiliarIcons.history),
    SysRow("phone_call", R.string.nps_phone_call, R.string.nps_phone_call_desc, FamiliarIcons.phone),
    SysRow("photos", R.string.nps_photos, R.string.nps_photos_desc, FamiliarIcons.image),
    SysRow("recordings", R.string.ds_recordings_permission, R.string.ds_recordings_permission_desc, FamiliarIcons.mic),
    SysRow("health", R.string.nps_health, R.string.nps_health_desc, FamiliarIcons.heart),
    SysRow("background", R.string.np_background, R.string.np_background_desc, FamiliarIcons.battery),
    SysRow("autostart", R.string.np_autostart, R.string.np_autostart_desc, FamiliarIcons.power),
    SysRow("miui_notif_sms", R.string.nps_miui_notif_sms, R.string.nps_miui_notif_sms_desc, FamiliarIcons.phoneBadge),
    SysRow("miui_background_popup", R.string.nps_miui_popup, R.string.nps_miui_popup_desc, FamiliarIcons.ext),
    SysRow("miui_lockscreen", R.string.nps_miui_lockscreen, R.string.nps_miui_lockscreen_desc, FamiliarIcons.lock),
    SysRow("miui_notif_lock", R.string.nps_miui_notif_lock, R.string.pg_why_miui_notif_lock, FamiliarIcons.bell),
)

/** 权限页「系统授权」的行名，按显示顺序（「配对后自动开启的」按这个顺序列） */
internal val SYS_ROW_KEYS: List<String> = SYS_ROWS.map { it.key }
/** 点一行只会「跳系统设置页」的项：已经开着就不跳 */
internal val SETTINGS_JUMP_ITEMS = setOf("background", "notifications_access", "usage_access", "accessibility")

/** 系统授权那一行的名字（引导页「系统没再弹框的：短信、通讯录」用）；不是这张表里的 key 为 null */
internal fun sysRowLabel(key: String): Int? = SYS_ROWS.firstOrNull { it.key == key }?.label

/** 只在小米 / HyperOS 上出现的行（miui_ 开头） */
internal val MIUI_ROWS = setOf("miui_notif_sms", "miui_background_popup", "miui_lockscreen", "miui_notif_lock")
/** 属于关着的高敏手机模块（node/PhoneModules）的项不列；模块表还不知道时也不列（正式版宁可少给）。开着的照常显示状态和「去开启」 */
private fun sysRowShown(key: String, switches: dev.yoli.pam.node.PhoneModules.Switches) = switches.permissionItemAllowed(key) && when (key) {
    "phone_shell" -> dev.yoli.pam.hands.shell.ShellChannel.supported()
    else -> key !in MIUI_ROWS || dev.yoli.pam.node.MiuiPerms.isMiui()
}

/** 要不要引导关「移除未用应用的权限」：Android 11+、没配助手（配了的话被收回的 Familiar 自己补）、系统还会收回（[exempt] 不是 true） */
internal fun autoRevokeGuide(sdk: Int, paired: Boolean, exempt: Boolean?): Boolean = sdk >= 30 && !paired && exempt == false

/** 系统「移除未用应用的权限」开关所在页（Familiar 的应用权限页），打不开退回应用信息 */
private fun openAutoRevoke(ctx: Context) {
    val i = Intent(Intent.ACTION_AUTO_REVOKE_PERMISSIONS, Uri.fromParts("package", ctx.packageName, null)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
    if (runCatching { ctx.startActivity(i) }.isFailure) SysPerms.openAppDetails(ctx)
}

/** 「操作」一行右边写什么：始终允许但系统授权没开时写「需先开启」（置灰），不和下面「去开启」打架（bugs-0.3.9.2 P3） */
internal fun modeText(eff: NodePolicy.Mode, sysOff: Boolean): Int = when {
    eff == NodePolicy.Mode.Allow && sysOff -> R.string.np_mode_need
    eff == NodePolicy.Mode.Ask -> R.string.np_mode_ask
    eff == NodePolicy.Mode.Allow -> R.string.np_mode_allow
    else -> R.string.np_mode_deny
}

/** 系统授权一行给了一部分时右边写什么：照片「部分开启」（缺视频 / 只选了部分照片），位置「大致位置」 */
internal fun approxText(key: String): Int = if (key == "photos") R.string.nps_photos_partial else R.string.np_approximate

/** 照片和视频一行缺哪几类（image / video）：图片、视频是两项系统权限，只开一项时另一项读不到；API 34 只选了部分的不算缺 */
internal fun photosMissing(a: dev.yoli.pam.node.MediaRows.Access): List<String> = dev.yoli.pam.node.MediaRows.gate(a, "all").missing

/** 照片一行部分开启时右边写清开了哪类：「只开了图片」「只开了视频」，只选了部分的写「部分开启」 */
internal fun photosPartialText(a: dev.yoli.pam.node.MediaRows.Access): Int {
    val all = dev.yoli.pam.node.MediaRows.Reach.ALL
    val none = dev.yoli.pam.node.MediaRows.Reach.NONE
    return when {
        a.images == all && a.videos == none -> R.string.nps_photos_only_images
        a.videos == all && a.images == none -> R.string.nps_photos_only_videos
        else -> R.string.nps_photos_partial
    }
}

internal fun mediaKindLabel(kind: String): Int = if (kind == "video") R.string.nps_kind_video else R.string.nps_kind_image

/** 「主动上报」开关显示成开：用户开着、而且系统授权给了；开着但缺授权的显示关 + 一行「去开启」（bugs-0.3.9.2 P6） */
internal fun reportShownOn(enabled: Boolean, sysOk: Boolean): Boolean = enabled && sysOk
internal fun reportNeedsPerm(enabled: Boolean, sysOk: Boolean): Boolean = enabled && !sysOk

/** 「操作」每组的图标（只用 FamiliarIcons 已有的） */
private fun groupIcon(g: NodePolicy.Group): ImageVector = when (g) {
    NodePolicy.Group.Contacts -> FamiliarIcons.people
    NodePolicy.Group.ContactsWrite -> FamiliarIcons.edit
    NodePolicy.Group.Calendar -> FamiliarIcons.calendar
    NodePolicy.Group.CalendarWrite -> FamiliarIcons.clock
    NodePolicy.Group.Sms -> FamiliarIcons.letter
    NodePolicy.Group.SmsSend -> FamiliarIcons.send
    NodePolicy.Group.CallLog -> FamiliarIcons.history
    NodePolicy.Group.PhoneCall -> FamiliarIcons.phone
    NodePolicy.Group.Photos -> FamiliarIcons.image
    NodePolicy.Group.Notifications -> FamiliarIcons.bell
    NodePolicy.Group.NotificationsAction -> FamiliarIcons.reply
    NodePolicy.Group.Health -> FamiliarIcons.heart
    NodePolicy.Group.Location -> FamiliarIcons.mapPin
    NodePolicy.Group.Browser -> FamiliarIcons.globe
    NodePolicy.Group.ScreenRead -> FamiliarIcons.eye
    NodePolicy.Group.ScreenControl -> FamiliarIcons.hand
}

/** 「主动上报」每源的图标 */
private fun sourceIcon(s: DataSources.Source): ImageVector = when (s) {
    DataSources.Source.Alarms -> FamiliarIcons.clock
    DataSources.Source.Battery -> FamiliarIcons.battery
    DataSources.Source.Calendar -> FamiliarIcons.calendar
    DataSources.Source.CallLog -> FamiliarIcons.history
    DataSources.Source.Contacts -> FamiliarIcons.people
    DataSources.Source.Geofences -> FamiliarIcons.pin
    DataSources.Source.Health -> FamiliarIcons.heart
    DataSources.Source.Location -> FamiliarIcons.mapPin
    DataSources.Source.Notifications -> FamiliarIcons.bell
    DataSources.Source.Photos -> FamiliarIcons.image
    DataSources.Source.Reminders -> FamiliarIcons.check
    DataSources.Source.Sms -> FamiliarIcons.letter
    DataSources.Source.Screen -> FamiliarIcons.eye
    DataSources.Source.AppWatch -> FamiliarIcons.cart
}

/** 打开某个源时顺便要的系统授权行（SysPerms key）；null = 不用系统授权 */
private fun sourceSys(s: DataSources.Source): String? = when (s) {
    DataSources.Source.Sms -> "sms"
    DataSources.Source.CallLog -> "call_log"
    DataSources.Source.Contacts -> "contacts"
    DataSources.Source.Calendar -> "calendar"
    DataSources.Source.Location -> "location"
    DataSources.Source.Notifications -> "notifications_access"
    DataSources.Source.Health -> "health"
    DataSources.Source.Photos -> "photos"
    DataSources.Source.Screen -> "accessibility"
    else -> null
}

private fun modeLabel(m: NodePolicy.Mode) = tr(when (m) {
    NodePolicy.Mode.Ask -> R.string.np_mode_ask
    NodePolicy.Mode.Allow -> R.string.np_mode_allow
    NodePolicy.Mode.Deny -> R.string.np_mode_deny
})

// ==== P16 双层权限（Android）====
// 上层「软件权限与安全底线」= 这一页原有的系统授权 / 操作三档 / 主动上报 / 记住的授权：管整个软件的能力边界与不可突破的红线
// （凭据保护、对外发送与付款审批、外泄拦截），**任何 Agent 执行模式都越不过它**。
// 下层「Agent 执行模式 execution_mode」= 只控制 Agent 对本机文件的读写与命令行执行范围，枚举 read_only | workspace | full，默认 workspace。
// 上一版 Android 没有这个档位：Agent 能不能写文件 / 跑命令只看 Core 的全局设置，端上无法降档，也没法在聊天里就地切。

/**
 * Agent 执行模式三挡（跨路契约 2：`[permissions] execution_mode`，枚举严格 `read_only | workspace | full`）。
 * wire 是与 Core 交换的值；label / desc 是端上文案（main / global 各一份 strings_execution_mode.xml）。
 */
internal enum class AgentMode(val wire: String, val label: Int, val desc: Int) {
    ReadOnly("read_only", R.string.em_tier_read_only, R.string.em_tier_read_only_desc),
    Workspace("workspace", R.string.em_tier_workspace, R.string.em_tier_workspace_desc),
    Full("full", R.string.em_tier_full, R.string.em_tier_full_desc);

    val isFull get() = this == Full

    companion object {
        /** Core 的默认档（契约：`execution_mode = "workspace"`）：还没读到时不假装是别的档 */
        val DEFAULT = Workspace
        fun of(raw: String?): AgentMode? = entries.firstOrNull { it.wire == raw?.trim()?.lowercase() }
    }
}

/** 三挡的图标（放在函数里而不是 enum 字段：enum 常量要能在纯 JVM 单测里构造，不拖 Compose 的 ImageVector） */
private fun agentModeIcon(m: AgentMode): ImageVector = when (m) {
    AgentMode.ReadOnly -> FamiliarIcons.eye
    AgentMode.Workspace -> FamiliarIcons.edit
    AgentMode.Full -> FamiliarIcons.warn
}

/** 从 RPC 回应 / permissions.updated 事件里取档位：认 `{execution_mode}`、`{permissions:{execution_mode}}`、`{mode}` 三种写法（老 Core 字段可能在别处） */
internal fun executionModeOf(o: JsonObject?): AgentMode? {
    if (o == null) return null
    o.str("execution_mode")?.let { return AgentMode.of(it) }
    (o["permissions"] as? JsonObject)?.str("execution_mode")?.let { return AgentMode.of(it) }
    o.str("mode")?.let { return AgentMode.of(it) }
    return null
}

/** 每次连上都建立独立的权限状态。多台主机的 coreId 都可能是 local，不能用它判断连接是否相同。 */
internal object ExecutionMode {
    class Target(val connection: ConnState.Connected, val confirmationKey: String?)
    data class State(val target: Target? = null, val mode: AgentMode? = null, val loading: Boolean = false, val saving: Boolean = false)
    val state = MutableStateFlow(State())
    private var started = false

    @Synchronized fun start(g: Graph) {
        if (started) return
        started = true
        g.scope.launch {
            g.client.state.collectLatest { connection ->
                val target = (connection as? ConnState.Connected)?.let { Target(it, confirmationKey(g)) }
                state.value = State(target)
                if (target == null) return@collectLatest
                // 重连时丢弃旧订阅的缓冲事件。握手前的补推由这次读取的快照覆盖。
                val helloSeq = g.client.helloSeq
                coroutineScope {
                    launch { refresh(g, target) }
                    g.client.events.collect { e ->
                        if (e.event != "permissions.updated" || g.client.state.value !== target.connection) return@collect
                        if (e.seq != null && e.seq > 0 && e.seq <= helloSeq) return@collect
                        val mode = executionModeOf(e.payload) ?: return@collect
                        state.update { if (it.target === target) it.copy(mode = mode) else it }
                    }
                }
            }
        }
    }

    suspend fun refresh(g: Graph, target: Target) {
        val before = state.value
        if (before.target !== target || before.loading || g.client.state.value !== target.connection) return
        if (!state.compareAndSet(before, before.copy(loading = true))) return
        try {
            val reply = runCatching {
                g.client.request("permissions.execution_mode.get", timeoutMs = 10_000, waitConnectedMs = 0)
            }.recoverCatching { e ->
                if ((e as? RpcException)?.code != "unknown_method" || g.client.state.value !== target.connection) throw e
                g.client.request("permissions.list", timeoutMs = 10_000, waitConnectedMs = 0)
            }.getOrNull()
            // 读取期间到达的权限变更事件优先，旧连接回包不能覆盖新主机。
            val mode = executionModeOf(reply) ?: return
            state.update { if (it.target === target && it.mode == null) it.copy(mode = mode) else it }
        } finally {
            state.update { if (it.target === target) it.copy(loading = false) else it }
        }
    }

    private fun confirmationKey(g: Graph): String? = g.store.session()?.let { session ->
        val host = session.hostId.ifBlank { g.store.boundHost }
        if (host.isBlank() || session.ownerId.isBlank()) null else ViewCache.scopeOf(host, session.ownerId)
    }

    private fun prefs(g: Graph) = g.app.getSharedPreferences("pam_execution_mode_confirmed", Context.MODE_PRIVATE)
    fun confirmed(g: Graph, target: Target) = target.confirmationKey?.let { prefs(g).getBoolean(it, false) } == true

    // 切换页面只取消界面对结果的等待，写入与确认记录由应用持有。
    fun set(g: Graph, m: AgentMode, target: Target, confirmedNow: Boolean) = g.scope.async {
        fun sameSession() = state.value.target === target && g.client.state.value === target.connection &&
            target.confirmationKey == confirmationKey(g)
        val before = state.value
        if (before.target !== target || before.saving || before.mode == null || before.loading || !sameSession()) return@async false
        if (m.isFull && !confirmedNow && !confirmed(g, target)) return@async false
        if (!state.compareAndSet(before, before.copy(saving = true))) return@async false
        try {
            val body = jsonOf("execution_mode" to m.wire)
            val reply = runCatching {
                g.client.request("permissions.execution_mode.set", body, timeoutMs = 15_000, waitConnectedMs = 0)
            }.recoverCatching { e ->
                if ((e as? RpcException)?.code != "unknown_method" || !sameSession()) throw e
                g.client.request("permissions.set_execution_mode", body, timeoutMs = 15_000, waitConnectedMs = 0)
            }.getOrNull()
            if (!sameSession() || executionModeOf(reply) != m) return@async false
            if (m.isFull && confirmedNow) target.confirmationKey?.let { prefs(g).edit().putBoolean(it, true).apply() }
            state.update { if (it.target === target) it.copy(mode = m) else it }
            true
        } finally {
            state.update { if (it.target === target) it.copy(saving = false) else it }
        }
    }
}

/** 聊天输入栏和设置页共用同一按钮。确认记录只消除再次提示，不改变 Core 的实际权限。 */
@Composable
internal fun ExecutionModeButton(modifier: Modifier = Modifier) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val state by ExecutionMode.state.collectAsStateWithLifecycle()
    val (target, cur, loading, saving) = state
    LaunchedEffect(g) { ExecutionMode.start(g) }
    var open by remember(target, cur) { mutableStateOf(false) }
    var confirming by remember(target, cur) { mutableStateOf(false) }
    LifecycleEventEffect(Lifecycle.Event.ON_PAUSE) { open = false; confirming = false }
    fun pick(mode: AgentMode, confirmed: Boolean = false) {
        open = false
        if (target == null || saving || cur == mode) return
        if (mode.isFull && !confirmed && !ExecutionMode.confirmed(g, target)) {
            confirming = true
            return
        }
        val write = ExecutionMode.set(g, mode, target, confirmed)
        scope.launch {
            if (!write.await() && ExecutionMode.state.value.target === target) {
                snack.show(tr(R.string.em_switch_failed))
            }
        }
    }
    val label = when {
        target == null -> tr(R.string.offline)
        cur != null -> tr(cur.label)
        loading -> tr(R.string.loading)
        else -> tr(R.string.em_retry)
    }
    val tint = if (cur?.isFull == true) Muse.destructive else Muse.textSecondary
    Box(modifier) {
        Row(
            Modifier.clip(RoundedCornerShape(12.dp))
                .clickable(enabled = target != null && !saving && !loading, role = Role.Button, onClickLabel = tr(R.string.em_zone_agent)) {
                    if (cur != null) open = true else if (target != null) g.scope.launch { ExecutionMode.refresh(g, target) }
                }
                .heightIn(min = 40.dp).padding(horizontal = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            // 先测量完整文字。右侧按钮占满时，箭头让位给权限名，长译文可换行。
            Text(label, color = tint, style = MuseType.list)
            if (cur != null) BoxWithConstraints(Modifier.weight(1f, fill = false)) {
                if (maxWidth >= 18.dp) Icon(FamiliarIcons.expand, null, Modifier.padding(start = 3.dp).size(15.dp), tint = tint)
            }
        }
        DropdownMenu(open, { open = false }, containerColor = Muse.elevated, shape = RoundedCornerShape(16.dp)) {
            AgentMode.entries.forEach { mode ->
                val active = mode == cur
                DropdownMenuItem(
                    text = { Text(tr(mode.label), style = MuseType.bodyCompact, color = if (mode.isFull) Muse.destructive else Muse.text) },
                    onClick = { pick(mode) }, enabled = !saving, modifier = Modifier.semantics { selected = active },
                    leadingIcon = { Icon(agentModeIcon(mode), null, Modifier.size(18.dp), tint = tintOf(mode, active)) },
                    trailingIcon = { if (active) Icon(FamiliarIcons.check, null, Modifier.size(18.dp), tint = tintOf(mode, true)) },
                )
            }
        }
    }
    if (confirming) AlertDialog(
        onDismissRequest = { confirming = false },
        title = { Text(tr(R.string.em_full_title), style = MuseType.cardTitle) },
        text = { Text(tr(R.string.em_full_warning), style = MuseType.body, color = Muse.textSecondary) },
        confirmButton = { TextButton({ confirming = false; pick(AgentMode.Full, confirmed = true) }) {
            Text(tr(R.string.em_full_confirm), color = Muse.destructive)
        } },
        dismissButton = { TextButton({ confirming = false }) { Text(tr(R.string.cancel), color = Muse.text) } },
        containerColor = Muse.surface,
    )
}

/** 三挡的颜色：完全权限一律警示色，未选中的普通档走灰字 */
private fun tintOf(m: AgentMode, on: Boolean): Color = when {
    m.isFull -> Muse.destructive
    on -> Muse.accent
    else -> Muse.textSecondary
}

@OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)
@Composable
fun PermissionsPage(onOpen: (String) -> Unit = {}) {
    val ctx = LocalContext.current
    val g = LocalGraph.current
    val policy = g.nodePolicy
    val ver by policy.version.collectAsStateWithLifecycle()
    val dsVer by DataSources.version.collectAsStateWithLifecycle()
    // 高敏模块开关（模块表 + 无限制模式）变了整页按新开关重排：系统授权行、操作组、主动上报源都按它过滤
    val switches by dev.yoli.pam.node.PhoneModules.switchesFlow.collectAsStateWithLifecycle(dev.yoli.pam.node.PhoneModules.switches())
    val scope = rememberCoroutineScope()
    val snack = LocalSnack.current
    var tick by remember { mutableIntStateOf(0) }
    var healthTick by remember { mutableIntStateOf(0) } // 健康缓存刷新完 +1，触发重读
    var pendingItem by remember { mutableStateOf<String?>(null) }
    var permissionToConfirm by remember { mutableStateOf<String?>(null) }
    val userOnlyGrants = dev.yoli.pam.SystemGrantPolicy.userOnlySystemGrants
    // 系统授权变了：重报给 Core，并让采集器按新权限重挂（之前缺权限没挂上的这时挂上）
    fun changed() { tick++; g.reportPermissions(); DataSourceWatchers.sync(ctx) }
    val lastReq = remember { arrayOfNulls<Pair<String, Long>>(1) }
    val launcher = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
        // 照片「部分开启」再点会补问；系统没弹框就回来（视频被拒过两次）且还没开齐 → 去应用权限页
        val (item, t0) = lastReq[0] ?: (null to 0L)
        lastReq[0] = null
        if (!userOnlyGrants && item == "photos" && android.os.SystemClock.elapsedRealtime() - t0 < dev.yoli.pam.node.PermGuide.AUTO_DENY_MS &&
            SysPerms.state(ctx, item) == SysPerms.State.Approximate) SysPerms.openAppDetails(ctx)
        changed()
    }
    // 回前台先按系统此刻的实际状态纠正 shell 授权账本（清掉误记的失败、补上已开成的），再重读一屏
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) {
        scope.launch { kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) { dev.yoli.pam.hands.shell.ShellGrants.reconcile(ctx) }; changed() }
    }
    LaunchedEffect(tick) { SysPerms.refreshHealth(ctx); healthTick++; g.reportPermissions() }

    fun request(item: String) {
        val ps = SysPerms.runtimePerms(item)
        if (ps.isEmpty()) return
        // 两份「问过」一起记（PermissionAsks）：系统层 asked 让下次能认出「拒绝且不再询问」去设置页；guided_v 让之后用到时不再主动弹框或发通知
        dev.yoli.pam.node.PermissionAsks.dialogShown(ctx, listOf(item))
        lastReq[0] = item to android.os.SystemClock.elapsedRealtime()
        launcher.launch(ps)
    }
    fun openRuntime(item: String, st: SysPerms.State) {
        val foregroundLocation = if (item == "location_always") SysPerms.state(ctx, "location") else null
        when (val route = dev.yoli.pam.node.PermissionAsks.turnOnRoute(item, st, Build.VERSION.SDK_INT, foregroundLocation)) {
            is dev.yoli.pam.node.PermissionAsks.TurnOn.Dialog -> request(route.item)
            dev.yoli.pam.node.PermissionAsks.TurnOn.AppDetails -> SysPerms.openAppDetails(ctx)
            dev.yoli.pam.node.PermissionAsks.TurnOn.NotificationSettings -> SysPerms.openNotif(ctx)
        }
    }
    fun manual(item: String) {
        val st = SysPerms.state(ctx, item)
        // 已经开着的不再把用户送去设置页（SettingsJump 规则：开着不跳；只刷新）
        if (dev.yoli.pam.node.SettingsJump.decide(st == SysPerms.State.Granted && item in SETTINGS_JUMP_ITEMS, canDoItself = false) == dev.yoli.pam.node.SettingsJump.Act.AlreadyOn) { changed(); return }
        when (item) {
            "background" -> requestBatteryWhitelist(ctx)
            "autostart" -> openAutostart(ctx)
            "notifications" -> openRuntime(item, st)
            "notifications_access" -> SysPerms.openNotifAccess(ctx)
            "accessibility" -> if (dev.yoli.pam.accessibility.A11yGrant.enableSelf(ctx)) changed() else SysPerms.openA11y(ctx)
            "miui_notif_lock" -> SysPerms.openNotif(ctx) // 本应用的通知设置页：小米在这里列「悬浮通知」「锁屏通知」
            in MIUI_ROWS -> dev.yoli.pam.node.MiuiPerms.openPopupSettings(ctx)
            // 配对过只是助手没在运行（重启后）：先连一次，连不上再去配对
            "phone_shell" -> scope.launch { if (dev.yoli.pam.hands.shell.ShellChannel.ensure(ctx) != null) changed() else dev.yoli.pam.hands.shell.PairingFlow.start(ctx) }
            "usage_access" -> SysPerms.openUsage(ctx)
            // 授权完先刷新健康缓存再报 Core（PermissionAsks.refreshNow），再重读一屏
            "health" -> if (!SysPerms.healthAvailable(ctx)) SysPerms.openHealthConnect(ctx) else scope.launch {
                runCatching { HealthPermissions.request(ctx, HealthPermissions.ALL + HealthPermissions.background(ctx), 120_000) }
                dev.yoli.pam.node.PermissionAsks.refreshNow(ctx)
                changed()
            }
            // 运行时权限几行（后台定位先要前台定位、照片部分开启补问、拒绝且不再询问去应用权限页）：规则在 PermissionAsks.turnOnRoute
            else -> openRuntime(item, st)
        }
    }
    // 有 shell 通道时点一行由 Familiar 自己开（hands/shell/ShellGrants.kt），不弹系统框、不跳设置；没有 shell 或没开成才走原来的路
    val shellItems = remember { dev.yoli.pam.hands.shell.ShellGrants.plan(ctx).map { it.key }.toSet() }
    fun tap(item: String) {
        // 官方版：点一行先弹确认，用户点「开启」后才走系统授权框 / 系统设置；不经 shell 替开
        if (userOnlyGrants) { permissionToConfirm = item; return }
        val off = SysPerms.state(ctx, item) !in setOf(SysPerms.State.Granted, SysPerms.State.Unknown) ||
            (item == "autostart" && item !in dev.yoli.pam.hands.shell.ShellGrants.applied(ctx))
        if (off && item in shellItems && dev.yoli.pam.hands.shell.ShellChannel.running) scope.launch {
            val ok = dev.yoli.pam.hands.shell.ShellGrants.grantOne(ctx, item)
            changed()
            if (ok) snack.show(tr(R.string.nps_shell_opened_fmt, sysRowLabel(item)?.let { tr(it) } ?: item)) else manual(item)
        } else manual(item)
    }
    permissionToConfirm?.let { item ->
        val label = sysRowLabel(item)?.let { tr(it) } ?: item
        AlertDialog(
            onDismissRequest = { permissionToConfirm = null },
            title = { Text(tr(R.string.pg_confirm_fmt, label)) },
            confirmButton = { TextButton(onClick = { permissionToConfirm = null; manual(item) }) { Text(tr(R.string.np_turn_on)) } },
            dismissButton = { TextButton(onClick = { permissionToConfirm = null }) { Text(tr(R.string.cancel)) } },
        )
    }
    // 4.12：从缺权限通知进来，定位到那一行并立即弹系统授权框（被拒过就去系统设置）；页面已开着时再点通知同样处理
    val focus by SysPerms.focus.collectAsStateWithLifecycle()
    LaunchedEffect(focus) {
        val f = focus ?: return@LaunchedEffect
        SysPerms.focus.value = null; pendingItem = f
        // 这一项被功能开关关着：它的授权行不列（最小权限），也不替它弹系统框；页顶那条汇总会说去哪个功能开关打开
        if (!switches.permissionItemAllowed(f)) return@LaunchedEffect
        if (!userOnlyGrants && SysPerms.state(ctx, f) != SysPerms.State.Granted) tap(f)
    }
    LaunchedEffect(pendingItem) { if (pendingItem != null) { delay(2_500); pendingItem = null } } // 高亮一下就退，不常亮

    // 被功能开关关着的能力：授权项、「操作」组、主动上报源都按最小权限不列（docs/design/modules.md），
    // 但页顶必须留一条看得见、点得到的出口——否则从「权限」进来的人只会以为手机没有这项能力（w18：无障碍整行静默消失）。
    // 规则和文案在一处：ui/ModuleOffNotice.kt。行下面的三处过滤保持原样，门控语义不放宽。
    ModuleOffNotice(
        ModuleOff.hiddenModules(
            SYS_ROW_KEYS + NodePolicy.Group.entries.map { it.sys }.filter { it.isNotEmpty() },
            DataSources.Source.entries.map { it.id },
            switches,
        ),
        onOpen = { id -> onOpen("feature:" + id) },
    )

    // ---- 无限制模式：原「主栏与功能 › 管理」页里的那张卡，D7 移到这里（它决定的就是「Familiar 能不能自己开权限」，和这一页是同一件事）。
    // Core 没有 edition.get（旧 Core / 开源档没这项）时这张卡整块不画，不留空白标题。
    UnrestrictedModeCard()
    Spacer(Modifier.size(24.dp))

    // ---- 上层 · 软件权限与安全底线（全局最高）：下面整段（操作 / 系统授权 / 主动上报 / 记住的授权）都不受 Agent 执行模式影响
    Text(tr(R.string.em_zone_above), style = MuseType.section, modifier = Modifier.padding(bottom = 2.dp))
    Text(tr(R.string.em_zone_above_desc), style = MuseType.caption, modifier = Modifier.padding(bottom = 8.dp))

    // ---- 操作
    Text(tr(R.string.np_actions), style = MuseType.section, modifier = Modifier.padding(bottom = 2.dp))
    Text(tr(R.string.np_actions_desc), style = MuseType.caption, modifier = Modifier.padding(bottom = 8.dp))
    MuseCard(padding = PaddingValues(0.dp)) {
        // 行结构同 web：图标、名称、灰字说明；始终允许但系统授权没开时加一行提示，点了等同点系统授权那一行（4.7）
        NodePolicy.Group.entries.filter { switches.permissionItemAllowed(it.sys) }
            .map { ActRow(it, groupIcon(it)) }.forEachIndexed { i, r ->
            if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
            val grp = r.group
            val eff = policy.effective(grp).also { ver }
            // sys 为空（手机浏览器）不需要系统授权，不提示；部分照片（Approximate）算已开
            val sysOff = grp.sys.isNotEmpty() &&
                (SysPerms.state(ctx, grp.sys).also { tick; healthTick }) !in setOf(SysPerms.State.Granted, SysPerms.State.Approximate)
            // 提示里说系统授权那一行的名字（「还要开启短信权限」），和下面「系统授权」卡片对得上
            val sysLabel = SYS_ROWS.firstOrNull { it.key == grp.sys }?.label ?: grp.label
            // 照片只开了图片（或只开了视频）：仍是始终允许，但要写清还缺哪类，像健康那样给「去开启」（bugs-0.3.9.3 A19）
            val lacking = if (grp.sys == "photos" && !sysOff) photosMissing(dev.yoli.pam.node.MediaRows.reach(ctx).also { tick }) else emptyList()
            val need = when {
                eff == NodePolicy.Mode.Allow && sysOff -> tr(R.string.np_need_fmt, tr(sysLabel))
                eff != NodePolicy.Mode.Deny && lacking.isNotEmpty() -> tr(R.string.np_need_more_fmt, lacking.joinToString(tr(R.string.list_sep)) { tr(mediaKindLabel(it)) })
                else -> null
            }
            ModeRow(r.icon, tr(grp.label), tr(grp.desc), shown = eff, sysOff = sysOff, alwaysAsk = policy.alwaysAsk.also { ver }, need = need, onNeed = { tap(grp.sys) }) { policy.setMode(grp, it) }
        }
        HorizontalDivider(color = Muse.divider, thickness = 1.dp)
        Row(Modifier.fillMaxWidth().heightIn(min = 56.dp).padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
            Icon(FamiliarIcons.shield, null, Modifier.size(20.dp), tint = Muse.textSecondary)
            Spacer(Modifier.size(12.dp))
            Column(Modifier.weight(1f)) {
                Text(tr(R.string.np_always_ask), style = MuseType.body)
                Text(tr(R.string.np_always_ask_desc), style = MuseType.caption)
            }
            Spacer(Modifier.size(8.dp))
            val on = policy.alwaysAsk.also { ver }
            FamiliarSwitch(on, tr(R.string.np_always_ask), true) { policy.alwaysAsk = it }
        }
    }

    // ---- 配对后自动开启的（ShellGrants 替用户开过、此刻还开着的；用户逐项可关）
    AutoOpenedSection(tick, onChanged = { changed() }, onManual = { item ->
        if (!userOnlyGrants) manual(item) else when (item) {
            "background" -> runCatching { ctx.startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)) }
            "autostart" -> openAutostart(ctx)
            "notifications", "miui_notif_lock" -> SysPerms.openNotif(ctx)
            "notifications_access" -> SysPerms.openNotifAccess(ctx)
            "usage_access" -> SysPerms.openUsage(ctx)
            "accessibility" -> SysPerms.openA11y(ctx)
            "health" -> SysPerms.openHealthConnect(ctx)
            in MIUI_ROWS -> dev.yoli.pam.node.MiuiPerms.openPopupSettings(ctx)
            else -> SysPerms.openAppDetails(ctx)
        }
    })

    // ---- 系统授权
    Spacer(Modifier.size(24.dp))
    Text(tr(R.string.np_system), style = MuseType.section, modifier = Modifier.padding(bottom = 2.dp))
    val shown = SYS_ROWS.filter { sysRowShown(it.key, switches) }
    val shellFails = remember(tick) { dev.yoli.pam.hands.shell.ShellGrants.failures(ctx) }
    // 「没开完」只算必需项；可选项（健康、后台定位等）在下面单列一张卡
    val missing = SysPerms.missingRequired(shown.map { it.key }) { SysPerms.state(ctx, it).also { tick; healthTick } }
    Text(
        if (missing.isEmpty()) tr(R.string.nps_required_all_on)
        else tr(R.string.nps_required_missing_fmt, missing.size, missing.mapNotNull(::sysRowLabel).joinToString(tr(R.string.list_sep)) { tr(it) }),
        style = MuseType.caption.copy(color = if (missing.isEmpty()) Muse.textTertiary else Muse.accent), modifier = Modifier.padding(bottom = 8.dp),
    )
    // 「一键开齐」：清单里还有没开的就给入口，整页逐项点「下一项」直达系统页，回来自动打勾（ui/PermChecklistHost.kt）
    var checklist by remember { mutableStateOf(false) }
    if (checklistHasOff(ctx).also { tick; healthTick }) Box(Modifier.padding(bottom = 12.dp)) {
        Pill(tr(SystemGrantPolicy.grantText(R.string.pcl_title)), { checklist = true }, Modifier.fillMaxWidth(), kind = PillKind.Primary, large = true)
    }
    if (checklist) PermChecklistDialog(onOpen = onOpen) { checklist = false; changed() }
    // 没配助手：系统长期不用会收回 Familiar 的权限、Familiar 又补不回来，引导关掉「移除未用应用的权限」
    if (autoRevokeGuide(Build.VERSION.SDK_INT, dev.yoli.pam.hands.shell.ShellChannel.paired(ctx),
            remember(tick) { runCatching { Build.VERSION.SDK_INT >= 30 && ctx.packageManager.isAutoRevokeWhitelisted }.getOrNull() })) {
        Box(Modifier.padding(bottom = 8.dp)) { NeedLink(tr(R.string.nps_auto_revoke_hint)) { openAutoRevoke(ctx) } }
    }
    val userOff = remember(tick) { dev.yoli.pam.hands.shell.ShellGrants.userOff(ctx) }
    @Composable fun Rows(rows: List<SysRow>) = MuseCard(padding = PaddingValues(0.dp)) {
        rows.forEachIndexed { i, r ->
            if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
            val st = SysPerms.state(ctx, r.key).also { tick; healthTick }
            // 只能去系统设置开的两行：没开且可能被「受限制的设置」锁住时，下面多一句解锁路径，点了打开对应应用的应用信息
            val pkg = if (r.key in LOCKABLE && st != SysPerms.State.Granted) guidePackage(ctx, r.key) else null
            val locked = remember(pkg) { pkg != null && dev.yoli.pam.node.PermGuide.restricted(ctx, pkg) }
            // 无障碍开着、系统还挂着 Familiar 的无障碍快捷方式（屏幕边上那个半截小图标，bugs-0.3.9.2 P5）：Familiar 去不掉时提示怎么关
            val shortcut = r.key == "accessibility" && st == SysPerms.State.Granted && dev.yoli.pam.accessibility.A11yGrant.shortcutShown(ctx).also { tick }
            val media = if (r.key == "photos" && st == SysPerms.State.Approximate) dev.yoli.pam.node.MediaRows.reach(ctx) else null
            val lacking = media?.let(::photosMissing).orEmpty()
            // shell 自己开没开成的：写明原因，点了去手动开（小米没开「USB 调试（安全设置）」时所有 shell 授权都会被拒，单独说）
            val failNote = shellFails[r.key]?.takeIf { st != SysPerms.State.Granted && st != SysPerms.State.Approximate }
            SystemRow(r, st, highlight = pendingItem == r.key, partial = media?.let { tr(photosPartialText(it)) }, hint = when {
                failNote != null && dev.yoli.pam.hands.shell.ShellGrants.needsMiuiSecurity(failNote) -> tr(R.string.nps_shell_need_miui_security)
                failNote != null -> tr(R.string.nps_grant_manual)
                r.key in userOff && st != SysPerms.State.Granted && st != SysPerms.State.Approximate -> tr(R.string.nps_user_off)
                r.key == "miui_notif_lock" -> tr(if (st == SysPerms.State.Unknown) R.string.pg_cant_read_notif_lock else R.string.pg_how_miui_notif_lock)
                locked -> tr(R.string.pg_restricted_hint)
                shortcut -> tr(R.string.nps_a11y_button_hint)
                lacking.isNotEmpty() -> tr(R.string.np_need_more_fmt, lacking.joinToString(tr(R.string.list_sep)) { tr(mediaKindLabel(it)) })
                else -> null
            }, onHint = {
                if (userOnlyGrants) { if (failNote != null || r.key == "miui_notif_lock" || r.key in userOff || lacking.isNotEmpty()) tap(r.key) else if (shortcut) SysPerms.openA11y(ctx) else pkg?.let { openAppInfo(ctx, it) } }
                else if (failNote != null || r.key == "miui_notif_lock") manual(r.key) else if (r.key in userOff) tap(r.key) else if (shortcut) SysPerms.openA11y(ctx) else if (lacking.isNotEmpty()) tap(r.key) else pkg?.let { openAppInfo(ctx, it) }
            }) { tap(r.key) }
        }
    }
    Rows(shown.filter { it.key !in SysPerms.OPTIONAL })
    Spacer(Modifier.size(16.dp))
    val optional = shown.filter { it.key in SysPerms.OPTIONAL }
    if (optional.isNotEmpty()) {
        Text(tr(R.string.nps_optional), style = MuseType.section, modifier = Modifier.padding(bottom = 8.dp))
        Rows(optional)
    }
    Spacer(Modifier.size(16.dp))
    MuseCard(padding = PaddingValues(0.dp)) {
        Row(Modifier.fillMaxWidth().heightIn(min = 56.dp).padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
            Icon(FamiliarIcons.shield, null, Modifier.size(20.dp), tint = Muse.textSecondary)
            Spacer(Modifier.size(12.dp))
            Column(Modifier.weight(1f)) {
                Text(tr(R.string.keep_dot), style = MuseType.body)
                Text(tr(R.string.keep_dot_desc), style = MuseType.caption)
            }
            Spacer(Modifier.size(8.dp))
            var dot by remember { mutableStateOf(dev.yoli.pam.accessibility.KeepDot.enabled(ctx)) }
            FamiliarSwitch(dot, tr(R.string.keep_dot), true) { dot = it; dev.yoli.pam.accessibility.KeepDot.setEnabled(ctx, it) }
        }
    }

    // ---- 手机助手要的「无线调试」被系统关掉时，由 Familiar 替用户再打开（默认开；每次最多连开 3 次，上限不变）；用户可以关掉这个开关
    if (!userOnlyGrants && dev.yoli.pam.hands.shell.ShellChannel.supported()) {
        Spacer(Modifier.size(16.dp))
        MuseCard(padding = PaddingValues(0.dp)) {
            Row(Modifier.fillMaxWidth().heightIn(min = 56.dp).padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                Icon(FamiliarIcons.ext, null, Modifier.size(20.dp), tint = Muse.textSecondary)
                Spacer(Modifier.size(12.dp))
                Column(Modifier.weight(1f)) {
                    Text(tr(R.string.auto_wireless), style = MuseType.body)
                    Text(tr(R.string.auto_wireless_desc), style = MuseType.caption)
                }
                Spacer(Modifier.size(8.dp))
                var auto by remember { mutableStateOf(dev.yoli.pam.hands.shell.AutoOnSwitch.enabled(ctx)) }
                FamiliarSwitch(auto, tr(R.string.auto_wireless), true) { auto = it; dev.yoli.pam.hands.shell.AutoOnSwitch.set(ctx, it) }
            }
        }
    }

    // ---- 手机后台屏上黑屏过、被记成「只走主屏」的 App：每次任务都先问占屏；记错了（启动页黑屏）可以在这里一键清掉。没有记录时不显示
    run {
        dev.yoli.pam.hands.attachMainOnly(ctx)
        var learned by remember { mutableStateOf(dev.yoli.pam.hands.ForegroundApps.learnedLabels()) }
        if (learned.isNotEmpty()) {
            Spacer(Modifier.size(16.dp))
            MuseCard(padding = PaddingValues(0.dp)) {
                Row(Modifier.fillMaxWidth().heightIn(min = 56.dp).padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                    Icon(FamiliarIcons.phone, null, Modifier.size(20.dp), tint = Muse.textSecondary)
                    Spacer(Modifier.size(12.dp))
                    Column(Modifier.weight(1f)) {
                        Text(tr(R.string.main_only_title), style = MuseType.body)
                        Text(tr(R.string.main_only_desc, learned.joinToString("、")), style = MuseType.caption)
                    }
                    Spacer(Modifier.size(8.dp))
                    TextButton({ dev.yoli.pam.hands.ForegroundApps.clearLearned(); learned = emptyList() }) { Text(tr(R.string.main_only_reset)) }
                }
            }
        }
    }

    // ---- 主动上报（dev-contract-v1 §4）：每源一个开关（默认值见 DataSources.DEFAULT_ON）；行结构同「每次都先问我」
    Spacer(Modifier.size(24.dp))
    Text(tr(R.string.nps_report), style = MuseType.section, modifier = Modifier.padding(bottom = 2.dp))
    Text(tr(R.string.nps_report_desc), style = MuseType.caption, modifier = Modifier.padding(bottom = 8.dp))
    MuseCard(padding = PaddingValues(0.dp)) {
        DataSources.Source.entries.filter { switches.sourceAllowed(it.id) }.forEachIndexed { i, s ->
            if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
            Row(Modifier.fillMaxWidth().heightIn(min = 56.dp).padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                Icon(sourceIcon(s), null, Modifier.size(20.dp), tint = Muse.textSecondary)
                Spacer(Modifier.size(12.dp))
                val enabled = DataSources.enabled(ctx, s).also { dsVer }
                val sys = sourceSys(s)
                val sysOk = sys == null || SysPerms.state(ctx, sys).also { tick; healthTick } in setOf(SysPerms.State.Granted, SysPerms.State.Approximate)
                Column(Modifier.weight(1f)) {
                    Text(tr(s.label), style = MuseType.body)
                    Text(tr(s.desc), style = MuseType.caption)
                    if (reportNeedsPerm(enabled, sysOk) && sys != null) NeedLink(tr(R.string.nps_report_need)) { tap(sys) }
                }
                Spacer(Modifier.size(8.dp))
                FamiliarSwitch(reportShownOn(enabled, sysOk), tr(s.label), true) { v ->
                    DataSources.setEnabled(ctx, s, v)
                    // 打开时系统授权没给就顺便要（被拒过的跳系统设置），给了之后 changed() 会再 sync 一次
                    if (v && sys != null && SysPerms.state(ctx, sys) !in setOf(SysPerms.State.Granted, SysPerms.State.Approximate)) tap(sys)
                    DataSourceWatchers.sync(ctx)
                }
            }
        }
    }

    TaskGrants()
    SavedChoices()
    ElsewhereIndex(onOpen)

    // ---- 下层 · Agent 执行模式（仅控制本机文件与命令）：两区上下分开放，先总闸后 Agent 档，语义一眼看得出谁大
    Spacer(Modifier.size(24.dp))
    MuseCard(padding = PaddingValues(horizontal = 16.dp, vertical = 10.dp)) {
        FlowRow(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, itemVerticalAlignment = Alignment.CenterVertically) {
            Text(tr(R.string.em_zone_agent), style = MuseType.list, modifier = Modifier.padding(end = 8.dp))
            ExecutionModeButton()
        }
        val execution by ExecutionMode.state.collectAsStateWithLifecycle()
        Text(tr(execution.mode?.desc ?: R.string.em_zone_agent_desc), style = MuseType.caption)
    }
}

/** 「操作」一行：组的名称、灰字、系统授权行都从 Group 取 */
private data class ActRow(val group: NodePolicy.Group, val icon: ImageVector)

/** shown：实际生效的档（「每次都先问我」开着时始终允许显示成每次询问），右侧文字和菜单里的勾都按它，同一行不出现两种说法。
 *  开关开着时菜单里的「始终允许」变灰不可选（选了也不生效），要先关开关 */
@Composable
private fun ModeRow(icon: ImageVector, label: String, desc: String, shown: NodePolicy.Mode, sysOff: Boolean, alwaysAsk: Boolean, need: String?, onNeed: () -> Unit,
                    onPick: (NodePolicy.Mode) -> Unit) {
    var open by remember { mutableStateOf(false) }
    Row(
        Modifier.fillMaxWidth().heightIn(min = 56.dp).clickable(onClickLabel = label, role = Role.Button) { open = true }
            .padding(horizontal = 16.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(icon, null, Modifier.size(20.dp), tint = Muse.textSecondary)
        Spacer(Modifier.size(12.dp))
        Column(Modifier.weight(1f)) {
            Text(label, style = MuseType.list)
            Text(desc, style = MuseType.caption)
            if (need != null) NeedLink(need, onNeed)
        }
        Spacer(Modifier.size(8.dp))
        Box(Modifier.widthIn(max = 112.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                val off = need != null && sysOff
                Text(tr(modeText(shown, off)), modifier = Modifier.weight(1f, fill = false), style = MuseType.caption.copy(color = if (off) Muse.textTertiary else Muse.textSecondary))
                Icon(FamiliarIcons.expand, null, Modifier.size(16.dp), tint = Muse.textTertiary)
            }
            DropdownMenu(open, { open = false }, containerColor = Muse.elevated, shape = RoundedCornerShape(16.dp)) {
                NodePolicy.Mode.entries.forEach { m ->
                    val off = alwaysAsk && m == NodePolicy.Mode.Allow
                    DropdownMenuItem(
                        { Text(modeLabel(m)) }, { open = false; if (m != shown) onPick(m) },
                        enabled = !off,
                        leadingIcon = { Box(Modifier.size(20.dp)) { if (m == shown) Icon(FamiliarIcons.check, null, Modifier.size(20.dp), tint = Muse.text) } },
                    )
                }
            }
        }
    }
}

@Composable
private fun SystemRow(r: SysRow, st: SysPerms.State, highlight: Boolean, partial: String? = null, hint: String? = null, onHint: () -> Unit = {}, onTap: () -> Unit) {
    val (text, accent) = when {
        r.key == "autostart" -> tr(R.string.np_open_settings) to false
        r.key in MIUI_ROWS && st == SysPerms.State.Unknown -> tr(R.string.np_open_settings) to false
        st == SysPerms.State.Granted -> tr(R.string.np_on) to false
        st == SysPerms.State.Approximate -> (partial ?: tr(approxText(r.key))) to (r.key == "photos") // 照片缺一部分：蓝字，点了补问
        else -> tr(R.string.np_turn_on) to true
    }
    Row(
        Modifier.fillMaxWidth().heightIn(min = 56.dp).then(if (highlight) Modifier.background(Muse.accentSoft) else Modifier)
            .clickable(onClickLabel = tr(r.label), role = Role.Button, onClick = onTap).padding(horizontal = 16.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(r.icon, null, Modifier.size(20.dp), tint = Muse.textSecondary)
        Spacer(Modifier.size(12.dp))
        Column(Modifier.weight(1f)) {
            Text(tr(r.label), style = MuseType.list)
            Text(tr(r.desc), style = MuseType.caption)
            if (hint != null) NeedLink(hint, onHint)
        }
        Spacer(Modifier.size(8.dp))
        // 「已开启 ›」和「去开启 ›」都带箭头，右边缘对齐（bugs-0.3.9.2 P4）
        val tint = if (accent) Muse.accent else Muse.textTertiary
        Text(text, style = MuseType.caption.copy(color = tint), modifier = Modifier.widthIn(max = 96.dp))
        Icon(FamiliarIcons.chev, null, Modifier.size(20.dp), tint = tint)
    }
}

/** 缺少授权时保留独立触控区，避免误点外层权限菜单 */
@Composable
private fun NeedLink(text: String, onClick: () -> Unit) {
    Row(Modifier.padding(top = 2.dp).clip(RoundedCornerShape(6.dp)).clickable(role = Role.Button, onClick = onClick).heightIn(min = 48.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(text, style = MuseType.caption.copy(color = Muse.accent), modifier = Modifier.weight(1f, fill = false))
        Icon(FamiliarIcons.chev, null, Modifier.size(16.dp), tint = Muse.accent)
    }
}

// ---- 记住的选择（4.14）：审批卡上「以后都允许 / 以后都拒绝 / 今天都允许」记下的
internal fun grantLabel(o: JsonObject): String {
    PhoneGrants.saved(o)?.let { (l, arg) -> return grantText(l, arg) }
    val v = o.str("scope_value").orEmpty()
    val ch = when (o.str("channel")) {
        "email" -> R.string.apr_ch_email; "sms" -> R.string.apr_ch_sms; "call" -> R.string.apr_ch_call
        "message" -> R.string.apr_ch_message; "notification" -> R.string.apr_ch_notification; else -> null
    }
    val what = when (o.str("scope_kind")) {
        "recipient" -> if (ch != null) tr(R.string.np_g_to_ch_fmt, v, tr(ch)) else tr(R.string.np_g_to, v)
        // 按渠道 / 服务 / 工作流记下的（审批卡上「以后所有邮件都直接发」这类，或在聊天里说的）
        "channel" -> when (v) {
            "email" -> tr(R.string.np_g_all_email); "sms" -> tr(R.string.np_g_all_sms); "call" -> tr(R.string.np_g_all_call)
            "message" -> tr(R.string.np_g_all_message); "notification" -> tr(R.string.np_g_all_notification); else -> tr(R.string.np_g_any)
        }
        "connector_all_actions" -> if (v.isNotBlank()) tr(R.string.np_g_connector_fmt, v) else tr(R.string.np_g_any)
        "workflow" -> if (v.isNotBlank()) tr(R.string.np_g_workflow_fmt, v.substringBefore('@')) else tr(R.string.np_g_any)
        "domain" -> tr(R.string.np_g_on, v)
        "destination" -> tr(R.string.np_g_to, v)
        "entity" -> v.ifBlank { tr(R.string.np_g_any) }
        else -> when (o.str("tool")) {
            "message.send" -> tr(R.string.np_g_message)
            "device.invoke" -> tr(R.string.np_g_device)
            "browser.submit" -> tr(R.string.np_g_submit)
            "browser.files" -> tr(R.string.np_g_upload)
            else -> tr(R.string.np_g_any)
        }
    }
    val allow = o.str("effect") == "allow"
    val head = tr(if (allow) R.string.np_g_always_allow else R.string.np_g_always_deny, what)
    // 和审批卡的说法一致（cards-approval）：定时任务 / 点子 / 动态来源的写明是哪一个
    val t = o.str("scope_title").orEmpty()
    return head + when (o.str("scope_type")) {
        null -> ""
        "schedule" -> if (t.isNotBlank()) tr(R.string.np_g_schedule_only_fmt, t) else tr(R.string.np_g_schedule_only)
        "idea" -> if (t.isNotBlank()) tr(R.string.np_g_idea_only_fmt, t) else tr(R.string.np_g_idea_only)
        "feed" -> tr(R.string.np_g_feed_only)
        else -> tr(R.string.np_g_task_only)
    }
}

/** 第二行：动作类型 · 什么时候记下的 · 来自哪张审批卡（同 web grantDetail） */
internal fun grantDetail(o: JsonObject): String {
    val act = when (o.str("tool")) {
        "message.send" -> tr(R.string.np_g_message)
        "device.invoke" -> tr(R.string.np_g_device)
        "browser.submit" -> tr(R.string.np_g_submit)
        "browser.files" -> tr(R.string.np_g_upload)
        else -> o.str("tool").orEmpty()
    }.replaceFirstChar { it.uppercase() }
    val at = fmtTime(o.str("created_at")).takeIf { it.isNotBlank() }?.let { tr(R.string.np_g_saved_at_fmt, it) }
    val src = (o["source_approval"] as? JsonObject)?.let {
        tr(R.string.np_g_from_fmt, tr(when (it.str("origin")) {
            "schedule" -> R.string.np_g_src_schedule; "idea" -> R.string.np_g_src_idea; "feed" -> R.string.np_g_src_feed
            "proactive" -> R.string.np_g_src_proactive; else -> R.string.np_g_src_chat
        }))
    }
    return listOfNotNull(act.ifBlank { null }, at, src).joinToString(" · ")
}

/** 危险命令的类（T-041，grants.list 带 danger）：「递归强制删除 · 以后不用问」；第二行「11月12日记下 · 在审批卡上点的 / 在聊天里说的」（同 web dangerDetail） */
internal fun dangerLabel(o: JsonObject): String? = (o["danger"] as? JsonObject)?.str("label")?.takeIf { it.isNotBlank() }

internal fun dangerDetail(o: JsonObject, day: (String) -> String = ::grantDay): String {
    val d = o.str("created_at")?.let(day)?.takeIf { it.isNotBlank() }?.let { tr(R.string.dg_perm_saved_fmt, it) }
    return listOfNotNull(d, tr(if (o["source_approval"] is JsonObject) R.string.dg_perm_from_card else R.string.dg_perm_from_chat)).joinToString(" · ")
}

/** 只写哪天（中文「11月12日」，英文「Nov 12」） */
private fun grantDay(v: String): String {
    val n = v.toDoubleOrNull() ?: return ""
    val loc = dev.yoli.pam.L.locale()
    val at = java.time.Instant.ofEpochMilli(if (n < 1e11) (n * 1000).toLong() else n.toLong()).atZone(java.time.ZoneId.systemDefault())
    return at.format(java.time.format.DateTimeFormatter.ofPattern(if (loc.language == "zh") "M月d日" else "MMM d", loc))
}

@Composable
private fun SavedChoices() {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var list by remember { mutableStateOf<List<JsonObject>?>(null) }
    var failed by remember { mutableStateOf(false) }
    var tick by remember { mutableStateOf(0) }
    LaunchedEffect(tick) {
        runCatching { g.client.request("grants.list", timeoutMs = 10_000, waitConnectedMs = 5_000).objs("grants") }
            .onSuccess { list = it }.onFailure { failed = true }
    }
    // 卡上点了「这一类以后不用问」：这一段跟着变
    LaunchedEffect(Unit) { g.client.events.collect { if (it.event == "approval.decided") tick++ } }
    if (failed && list == null) return // 断线时只隐藏这一段（4.8）
    val all = list ?: return
    fun revoke(o: JsonObject, danger: Boolean) {
        val id = o.str("grant_id") ?: return
        list = all.filterNot { it.str("grant_id") == id }
        scope.launch {
            runCatching { g.client.request("grants.revoke", jsonOf("grant_id" to id)) }.onSuccess { snack.show(tr(R.string.np_revoked)) }.onFailure { e ->
                // 已经不在了（别处撤过）：结果一样，不提示；其他失败恢复原行并提示（同 web）
                when (PrefRecon.revokeOutcome(e)) {
                    PrefRecon.Revoke.Done -> {}
                    PrefRecon.Revoke.Reload -> tick++ // 结果不明（超时 / 掉线）：以 Core 现在的为准，不本地回滚
                    PrefRecon.Revoke.Rollback -> { list = all; snack.show(if (danger) tr(R.string.dg_perm_revoke_failed) else userMessage(e)) }
                }
            }
        }
    }
    val danger = all.filter { dangerLabel(it) != null }
    val l = all.filter { dangerLabel(it) == null }
    if (danger.isNotEmpty()) {
        Spacer(Modifier.size(24.dp))
        Text(tr(R.string.dg_perm_section), style = MuseType.section, modifier = Modifier.padding(bottom = 4.dp))
        Text(tr(R.string.dg_perm_desc), style = MuseType.caption, modifier = Modifier.padding(bottom = 8.dp))
        MuseCard(padding = PaddingValues(0.dp)) {
            danger.forEachIndexed { i, o ->
                val label = dangerLabel(o).orEmpty()
                val cd = tr(R.string.dg_perm_revoke_cd_fmt, label)
                if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
                Row(Modifier.fillMaxWidth().heightIn(min = 56.dp).padding(start = 16.dp, end = 8.dp, top = 10.dp, bottom = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text(tr(R.string.dg_perm_row_fmt, label), style = MuseType.body)
                        Text(dangerDetail(o), style = MuseType.caption, modifier = Modifier.padding(top = 2.dp))
                    }
                    Text(tr(R.string.dg_perm_revoke), style = MuseType.caption.copy(color = Muse.accent),
                        modifier = Modifier.semantics { contentDescription = cd }.clickable(role = Role.Button) { revoke(o, true) }.heightIn(min = 48.dp).padding(horizontal = 12.dp, vertical = 14.dp))
                }
            }
        }
    }
    Spacer(Modifier.size(24.dp))
    Text(tr(R.string.np_saved), style = MuseType.section, modifier = Modifier.padding(bottom = 8.dp))
    if (l.isEmpty()) { Text(tr(R.string.np_saved_empty), style = MuseType.caption); return }
    MuseCard(padding = PaddingValues(0.dp)) {
        l.forEachIndexed { i, o ->
            if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
            Row(Modifier.fillMaxWidth().heightIn(min = 56.dp).padding(start = 16.dp, end = 8.dp, top = 10.dp, bottom = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(grantLabel(o), style = MuseType.body)
                    Text(grantDetail(o), style = MuseType.caption, modifier = Modifier.padding(top = 2.dp))
                }
                Text(tr(R.string.np_revoke), style = MuseType.caption.copy(color = Muse.accent),
                    modifier = Modifier.clickable(role = Role.Button) { revoke(o, false) }.heightIn(min = 48.dp).padding(horizontal = 12.dp, vertical = 14.dp))
            }
        }
    }
}

/** 「每次询问」档（4.6、4.9）：应用内对话框，允许一次 / 拒绝 / 始终允许 / 始终拒绝。显示 NodePolicy 队首，答完或超时出队后显示下一个。
 *  挂在 MainActivity 顶层（引导页、告知页上也能答），应用锁锁着时不显示（MainActivity 判断） */
@Composable
fun NodeAskHost() {
    val g = LocalGraph.current
    val q by g.nodePolicy.queue.collectAsStateWithLifecycle()
    val a = q.firstOrNull() ?: return
    fun pick(d: String) = g.nodePolicy.decide(a.id, d)
    val title = tr(a.group.ask)
    androidx.compose.ui.window.Dialog(onDismissRequest = { pick("deny") }) {
        Box(Modifier.safeDrawingPadding()) {
            MuseCard {
                Text(title, style = MuseType.cardTitle, modifier = Modifier.padding(bottom = 16.dp))
                listOf("allow_once" to R.string.np_allow_once, "deny" to R.string.np_deny, "allow_always" to R.string.np_mode_allow, "deny_always" to R.string.np_mode_deny)
                    .forEach { (d, l) ->
                        Text(tr(l), style = MuseType.body.copy(color = if (d.startsWith("allow")) Muse.accent else Muse.text),
                            modifier = Modifier.fillMaxWidth().clickable(role = Role.Button) { pick(d) }.padding(vertical = 12.dp))
                    }
            }
        }
    }
}

// ---- 无限制模式（edition.get / edition.set，同 web pages/Permissions.tsx）：原在「主栏与功能 › 管理」页（AdminScreen.kt，D7 整页已删），
// 现移到「权限」——它决定的就是「Familiar 能不能自己开权限」，和这一页是同一件事。默认关 = 正式版行为；打开 = 原日常版行为。
// 打开前先确认，关掉直接生效；Core 太旧（没有这个方法）时整块不显示。开关值同时随 client_config 下发，SystemGrantPolicy 读的是那一份。
@Composable
internal fun UnrestrictedModeCard() {
    val graph = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var unrestricted by remember { mutableStateOf<Boolean?>(null) }
    var confirming by remember { mutableStateOf(false) }
    var saving by remember { mutableStateOf(false) }
    LaunchedEffect(Unit) {
        unrestricted = runCatching { graph.client.request("edition.get").bool("unrestricted") }.getOrNull()
    }
    LaunchedEffect(Unit) {
        graph.client.events.collect { event -> if (event.event == "edition.updated") event.payload.bool("unrestricted")?.let { unrestricted = it } }
    }
    val current = unrestricted ?: return
    fun apply(enabled: Boolean) {
        confirming = false; saving = true
        scope.launch {
            runCatching { graph.client.request("edition.set", jsonOf("unrestricted" to enabled)).bool("unrestricted") }
                .onSuccess { value ->
                    unrestricted = value ?: enabled
                    snack.show(tr(if (enabled) R.string.unrestricted_on_done else R.string.unrestricted_off_done))
                }
                .onFailure { snack.show(userMessage(it)) }
            saving = false
        }
    }
    MuseCard(padding = PaddingValues(0.dp)) {
        Row(Modifier.fillMaxWidth().heightIn(min = 60.dp).padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f).padding(end = 12.dp)) {
                Text(tr(R.string.unrestricted_title), style = MuseType.cardTitle)
                Text(tr(R.string.unrestricted_desc), style = MuseType.caption, modifier = Modifier.padding(top = 2.dp))
            }
            FamiliarSwitch(current, tr(R.string.unrestricted_title), !saving) { next -> if (next) confirming = true else apply(false) }
        }
    }
    if (confirming) AlertDialog(
        onDismissRequest = { confirming = false },
        title = { Text(tr(R.string.unrestricted_confirm_title), style = MuseType.cardTitle) },
        text = { UnrestrictedConfirmText() },
        confirmButton = { TextButton({ apply(true) }) { Text(tr(R.string.unrestricted_confirm_ok), color = Muse.destructive) } },
        dismissButton = { TextButton({ confirming = false }) { Text(tr(R.string.cancel), color = Muse.text) } },
        containerColor = Muse.surface,
    )
}

/** 确认框正文：列出 Familiar 会替你打开的权限。清单和开齐那一轮同出 UnrestrictedGrant.confirmationKeys（ShellGrants.plan + 自授两项），
 *  文案和行为对得上；系统不让替开的（小米锁屏 / 悬浮通知）单列 */
@Composable
private fun UnrestrictedConfirmText() {
    val ctx = LocalContext.current
    val keys = remember { dev.yoli.pam.hands.shell.UnrestrictedGrant.confirmationKeys(ctx) }
    val systemOnly = remember { dev.yoli.pam.hands.shell.UnrestrictedGrant.systemOnlyKeys() }
    Column(Modifier.heightIn(max = 420.dp).verticalScroll(rememberScrollState())) {
        Text(tr(R.string.unrestricted_confirm_body), style = MuseType.body, color = Muse.textSecondary)
        Text(tr(R.string.unrestricted_confirm_list_title), style = MuseType.section, modifier = Modifier.padding(top = 12.dp, bottom = 4.dp))
        keys.forEach { Text("· " + unrestrictedItemLabel(it), style = MuseType.body, modifier = Modifier.padding(top = 2.dp)) }
        if (systemOnly.isNotEmpty()) {
            Text(tr(R.string.unrestricted_confirm_system_only), style = MuseType.caption, modifier = Modifier.padding(top = 10.dp))
            systemOnly.forEach { Text("· " + unrestrictedItemLabel(it), style = MuseType.body, modifier = Modifier.padding(top = 2.dp)) }
        }
        Text(tr(R.string.unrestricted_confirm_off_note), style = MuseType.caption, modifier = Modifier.padding(top = 10.dp))
    }
}
