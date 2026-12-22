// 移植自 channel-hub android/（d320209），只改了包名。
// 后台保活引导的厂商表（设计 §8-3，照豆包 KeepAliveGuideFragment）：按 Build.MANUFACTURER 取自启动页候选、电池优化 Intent action、
// 分步说明（strings_keepalive.xml，经 tr 取当前渠道语言）。不引用 android.*，单测见 KeepAliveTest；真正发 Intent 的是 SystemPerms.openAutostart / requestBatteryExempt。
// 候选格式照豆包：带「/」的是 包名/Activity（Activity 以「.」开头时相对包名），不带的是包名（打开该 App 的启动页）。
package dev.yoli.pam.notify

import dev.yoli.pam.R
import dev.yoli.pam.tr

object KeepAlive {
    /** 豆包原表，键是大写的 MANUFACTURER；OPPO、一加、realme 豆包单独处理，这里补上常见的 ColorOS 入口 */
    val AUTOSTART: Map<String, List<String>> = mapOf(
        "XIAOMI" to listOf("com.miui.securitycenter/com.miui.permcenter.autostart.AutoStartManagementActivity", "com.miui.securitycenter"),
        "SAMSUNG" to listOf(
            "com.samsung.android.sm_cn/com.samsung.android.sm.ui.ram.AutoRunActivity",
            "com.samsung.android.sm_cn/com.samsung.android.sm.ui.appmanagement.AppManagementActivity",
            "com.samsung.android.sm_cn/com.samsung.android.sm.ui.cstyleboard.SmartManagerDashBoardActivity",
            "com.samsung.android.sm_cn/.ui.ram.RamActivity",
            "com.samsung.android.sm_cn/.app.dashboard.SmartManagerDashBoardActivity",
            "com.samsung.android.sm/com.samsung.android.sm.ui.ram.AutoRunActivity",
            "com.samsung.android.sm/com.samsung.android.sm.ui.appmanagement.AppManagementActivity",
            "com.samsung.android.sm/com.samsung.android.sm.ui.cstyleboard.SmartManagerDashBoardActivity",
            "com.samsung.android.sm/.ui.ram.RamActivity",
            "com.samsung.android.sm/.app.dashboard.SmartManagerDashBoardActivity",
            "com.samsung.android.lool/com.samsung.android.sm.ui.battery.BatteryActivity",
            "com.samsung.android.sm_cn", "com.samsung.android.sm",
        ),
        "HUAWEI" to listOf(
            "com.huawei.systemmanager",
            "com.huawei.systemmanager/.startupmgr.ui.StartupNormalAppListActivity",
            "com.huawei.systemmanager/.appcontrol.activity.StartupAppControlActivity",
            "com.huawei.systemmanager/.optimize.process.ProtectActivity",
            "com.huawei.systemmanager/.optimize.bootstart.BootStartActivity",
        ),
        "VIVO" to listOf(
            "com.iqoo.secure/.ui.phoneoptimize.BgStartUpManager",
            "com.iqoo.secure/.safeguard.PurviewTabActivity",
            "com.vivo.permissionmanager/.activity.BgStartUpManagerActivity",
            "com.iqoo.secure", "com.vivo.permissionmanager",
        ),
        "MEIZU" to listOf("com.meizu.safe/.permission.SmartBGActivity", "com.meizu.safe/.permission.PermissionMainActivity", "com.meizu.safe"),
        "LETV" to listOf("com.letv.android.letvsafe/.AutobootManageActivity", "com.letv.android.letvsafe/.BackgroundAppManageActivity", "com.letv.android.letvsafe"),
        "ZTE" to listOf("com.zte.heartyservice/.autorun.AppAutoRunManager", "com.zte.heartyservice"),
        "GIONEE" to listOf("com.gionee.softmanager/.MainActivity", "com.gionee.softmanager"),
        "SMARTISANOS" to listOf("com.smartisanos.security/.invokeHistory.InvokeHistoryActivity", "com.smartisanos.security"),
        "360" to listOf("com.yulong.android.coolsafe/.ui.activity.autorun.AutoRunListActivity", "com.yulong.android.coolsafe"),
        "ULONG" to listOf("com.yulong.android.coolsafe/.ui.activity.autorun.AutoRunListActivity", "com.yulong.android.coolsafe"),
        "COOLPAD" to listOf("com.yulong.android.security/com.yulong.android.seccenter.tabbarmain", "com.yulong.android.security"),
        "LENOVO" to listOf("com.lenovo.security/.purebackground.PureBackgroundActivity", "com.lenovo.security"),
        "HTC" to listOf("com.htc.pitroad/.landingpage.activity.LandingPageActivity", "com.htc.pitroad"),
        "ASUS" to listOf("com.asus.mobilemanager/.MainActivity", "com.asus.mobilemanager"),
        "YULONG" to listOf("com.yulong.android.softmanager/.SpeedupActivity", "com.yulong.android.security/com.yulong.android.seccenter.tabbarmain", "com.yulong.android.security"),
        "HONOR" to listOf("com.hihonor.systemmanager/com.huawei.systemmanager.startupmgr.ui.StartupNormalAppListActivity", "com.hihonor.systemmanager"),
        "OPPO" to listOf(
            "com.coloros.safecenter/.permission.startup.StartupAppListActivity",
            "com.coloros.safecenter/.startupapp.StartupAppListActivity",
            "com.oplus.safecenter/.permission.startup.StartupAppListActivity",
            "com.coloros.safecenter",
        ),
        "ONEPLUS" to listOf("com.oneplus.security/.chainlaunch.view.ChainLaunchAppListActivity", "com.oplus.battery"),
        "REALME" to listOf("com.coloros.safecenter/.startupapp.StartupAppListActivity", "com.coloros.safecenter"),
    )

    /** 小米子品牌、iQOO 的 MANUFACTURER 归到主品牌 */
    private val ALIAS = mapOf("REDMI" to "XIAOMI", "POCO" to "XIAOMI", "IQOO" to "VIVO")

    fun key(manufacturer: String?): String = manufacturer.orEmpty().trim().uppercase().let { ALIAS[it] ?: it }

    fun candidates(manufacturer: String?): List<String> = AUTOSTART[key(manufacturer)].orEmpty()

    /** 「包名/Activity」→ (包名, 完整类名)；不带「/」→ (包名, null) 表示打开 App 启动页 */
    fun parse(candidate: String): Pair<String, String?> {
        val i = candidate.indexOf('/')
        if (i < 0) return candidate to null
        val pkg = candidate.substring(0, i)
        val cls = candidate.substring(i + 1)
        return pkg to (if (cls.startsWith(".")) pkg + cls else cls)
    }

    const val ACTION_REQUEST = "android.settings.REQUEST_IGNORE_BATTERY_OPTIMIZATIONS"
    const val ACTION_SETTINGS = "android.settings.IGNORE_BATTERY_OPTIMIZATION_SETTINGS"

    /** 照豆包：没加白名单时发 REQUEST（带 package: URI），vivo 改用设置列表页；已加白名单时打开设置列表页 */
    fun batteryAction(manufacturer: String?, exempt: Boolean): String =
        if (!exempt && key(manufacturer) != "VIVO") ACTION_REQUEST else ACTION_SETTINGS

    /** 分步说明（照豆包 dora_keep_alive_auto_start_*_cn 原文，「豆包」换成 App 名）；文案在 strings_keepalive.xml，随渠道语言 */
    fun steps(manufacturer: String?, app: String): List<String> = when (key(manufacturer)) {
        "XIAOMI" -> listOf(R.string.ka_xiaomi_1, R.string.ka_xiaomi_2)
        "SAMSUNG" -> listOf(R.string.ka_samsung_1, R.string.ka_samsung_2)
        "OPPO" -> listOf(R.string.ka_oppo_1, R.string.ka_oppo_2)
        "VIVO" -> listOf(R.string.ka_vivo_1, R.string.ka_vivo_2, R.string.ka_vivo_3)
        "HONOR" -> listOf(R.string.ka_honor_1, R.string.ka_honor_2, R.string.ka_honor_3)
        "HUAWEI" -> listOf(R.string.ka_huawei_1, R.string.ka_huawei_2, R.string.ka_huawei_3)
        "ONEPLUS" -> listOf(R.string.ka_oneplus_1)
        else -> emptyList()
    }.map { tr(it, app) }
}
