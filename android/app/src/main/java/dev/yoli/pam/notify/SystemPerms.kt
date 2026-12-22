// 移植自 channel-hub android/perm/SystemPerms.kt（d320209）：改包名和设置存储。
// L0 系统权限的检测与跳转（docs/permissions.md §2 Android）：通知使用权、发送通知、电池优化豁免、厂商自启动。
// 状态值取 granted / denied / not_determined / unavailable；「是否问过」记在 Prefs 的 flag 里。
// 依赖：androidx.core。
package dev.yoli.pam.notify

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.app.NotificationManager
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.service.notification.NotificationListenerService
import androidx.core.app.ActivityCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat

object SystemPerms {
    const val FLAG_LISTENER_ASKED = "listener_asked"
    const val FLAG_POST_ASKED = "post_notifications_asked"
    const val FLAG_BATTERY_ASKED = "battery_asked"
    const val FLAG_AUTOSTART_PROMPTED = "autostart_prompted"

    /** 通知监听服务在清单里登记的组件。类名以清单为准（系统的通知使用权按组件全名记，登记的是原全名处的空子类，见 AndroidManifest），这里不写死类名 */
    fun listenerComponent(ctx: Context): ComponentName = listener ?: resolveListener(ctx)?.also { listener = it }
        ?: ComponentName(ctx, NotificationListener::class.java)

    @Volatile private var listener: ComponentName? = null

    private fun resolveListener(ctx: Context): ComponentName? = runCatching {
        ctx.packageManager.queryIntentServices(Intent(NotificationListenerService.SERVICE_INTERFACE).setPackage(ctx.packageName), 0)
            .firstOrNull { it.serviceInfo.permission == Manifest.permission.BIND_NOTIFICATION_LISTENER_SERVICE }
            ?.serviceInfo?.let { ComponentName(it.packageName, it.name) }
    }.getOrNull()

    // ---- 「已提示」标记：问过一次才算「被拒绝」，没问过是「未确定」 ----
    private fun asked(ctx: Context, name: String): Boolean = askedPrefs(ctx).getBoolean("flag_$name", false)
    fun markAsked(ctx: Context, name: String) { askedPrefs(ctx).edit().putBoolean("flag_$name", true).apply() }
    private fun askedPrefs(ctx: Context) = ctx.applicationContext.getSharedPreferences("pam_notify_asked", Context.MODE_PRIVATE)

    /** 升级前这些标记存在别处，由那边在启动时调 [markAsked] 搬过来（搬完那边就不再需要） */
    val ASKED_FLAGS = listOf(FLAG_LISTENER_ASKED, FLAG_POST_ASKED, FLAG_BATTERY_ASKED, FLAG_AUTOSTART_PROMPTED)

    /** 问通知服务本身（和 `cmd notification get_approved_listeners` 读的是同一份）。`enabled_notification_listeners` 设置是它异步写回的镜像，
     *  `cmd notification allow_listener` 刚返回时还是旧值，只在问不到时才用 */
    fun isListenerGranted(ctx: Context): Boolean = listenerOn(
        runCatching { ctx.getSystemService(NotificationManager::class.java)?.isNotificationListenerAccessGranted(listenerComponent(ctx)) }.getOrNull(),
    ) { NotificationManagerCompat.getEnabledListenerPackages(ctx).contains(ctx.packageName) }

    fun listenerOn(fromService: Boolean?, fromSetting: () -> Boolean): Boolean = fromService ?: fromSetting()

    /** Android 11+ 直接跳本 App 的详情页；Android 10 退回列表页并带高亮参数（照 Muse） */
    fun listenerSettingsIntent(ctx: Context): Intent {
        val cn = listenerComponent(ctx).flattenToString()
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            Intent(Settings.ACTION_NOTIFICATION_LISTENER_DETAIL_SETTINGS)
                .putExtra(Settings.EXTRA_NOTIFICATION_LISTENER_COMPONENT_NAME, cn)
        } else {
            Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS)
                .putExtra(":settings:fragment_args_key", cn)
                .putExtra(":settings:show_fragment_args", Bundle().apply { putString(":settings:fragment_args_key", cn) })
        }
    }

    /** 详情页在部分 ROM 上不存在，打不开就退回列表页 */
    fun openListenerSettings(activity: Activity) {
        markAsked(activity, FLAG_LISTENER_ASKED)
        val ok = runCatching { activity.startActivity(listenerSettingsIntent(activity)) }.isSuccess
        if (!ok) runCatching { activity.startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS)) }
    }

    fun listenerState(ctx: Context): String = when {
        isListenerGranted(ctx) -> "granted"
        asked(ctx, FLAG_LISTENER_ASKED) -> "denied"
        else -> "not_determined"
    }

    // ---- 发送通知 ----
    fun isPostGranted(ctx: Context): Boolean =
        if (Build.VERSION.SDK_INT >= 33)
            ContextCompat.checkSelfPermission(ctx, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED
        else NotificationManagerCompat.from(ctx).areNotificationsEnabled()

    fun postState(ctx: Context): String = when {
        isPostGranted(ctx) -> "granted"
        asked(ctx, FLAG_POST_ASKED) -> "denied"
        else -> "not_determined"
    }

    /** 问过且系统不再给说明机会，说明已永久拒绝，只能去系统设置 */
    fun isPostPermanentlyDenied(activity: Activity): Boolean =
        Build.VERSION.SDK_INT >= 33 && !isPostGranted(activity) && asked(activity, FLAG_POST_ASKED) &&
            !ActivityCompat.shouldShowRequestPermissionRationale(activity, Manifest.permission.POST_NOTIFICATIONS)

    fun appNotificationSettingsIntent(ctx: Context): Intent =
        Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, ctx.packageName)

    // ---- 电池优化豁免 ----
    fun isBatteryExempt(ctx: Context): Boolean =
        (ctx.getSystemService(Context.POWER_SERVICE) as PowerManager).isIgnoringBatteryOptimizations(ctx.packageName)

    fun batteryState(ctx: Context): String = when {
        isBatteryExempt(ctx) -> "granted"
        asked(ctx, FLAG_BATTERY_ASKED) -> "denied"
        else -> "not_determined"
    }

    /** 照豆包：没加白名单发 REQUEST_IGNORE_BATTERY_OPTIMIZATIONS，vivo 改用设置列表页（KeepAlive.batteryAction） */
    @SuppressLint("BatteryLife")
    fun requestBatteryExempt(activity: Activity) {
        markAsked(activity, FLAG_BATTERY_ASKED)
        val action = KeepAlive.batteryAction(Build.MANUFACTURER, isBatteryExempt(activity))
        val intent = Intent(action)
        if (action == KeepAlive.ACTION_REQUEST) intent.data = Uri.parse("package:${activity.packageName}")
        val ok = runCatching { activity.startActivity(intent) }.isSuccess
        if (!ok) runCatching { activity.startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)) }
    }

    // ---- 厂商自启动：无法检测，只记录「已提示」。候选表在 KeepAlive ----
    fun hasAutostartPage(): Boolean = KeepAlive.candidates(Build.MANUFACTURER).isNotEmpty()

    /** 依次尝试厂商自启动页（照豆包：带 / 的按组件打开，否则打开该包的启动页），全部失败返回 false，由界面显示文字说明 */
    fun openAutostart(activity: Activity): Boolean {
        markAsked(activity, FLAG_AUTOSTART_PROMPTED)
        return KeepAlive.candidates(Build.MANUFACTURER).any { c ->
            val (pkg, cls) = KeepAlive.parse(c)
            val intent = if (cls != null) Intent().setComponent(ComponentName(pkg, cls))
            else activity.packageManager.getLaunchIntentForPackage(pkg) ?: return@any false
            runCatching { activity.startActivity(intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }.isSuccess
        }
    }

    fun openAppDetails(activity: Activity) {
        runCatching {
            activity.startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:${activity.packageName}")))
        }
    }
}
