package dev.yoli.pam.hands.shell

import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.wifi.WifiManager
import android.provider.Settings
import dev.yoli.pam.accessibility.A11yGrant
import dev.yoli.pam.node.PermGuide

/** 一项读数有多可信：Verified 直接问了系统；Inferred 由别的信号推出来；Unknown 读不到（[PairPlan] 对 Unknown 一律当作「不拦路」，绝不据此去跳设置页）。 */
enum class Trust { Verified, Inferred, Unknown }

/** 一项读数：值 + 从哪读的 + 可信度。来源只写给日志和测试看。 */
data class Reading<out T>(val value: T, val source: String, val trust: Trust) {
    /** 读到了、值可信到足以据此行动 */
    val known: Boolean get() = trust != Trust.Unknown
}

/** Wi‑Fi 的三种真实状态：总开关关着（含只剩扫描）/ 开着但没连上 / 已连上（有 IP 的 Wi‑Fi 网络，不要求能上网，也不管有几个——MIUI 双 Wi‑Fi、同名多 AP 漫游都算连着）。 */
enum class WifiLink { RadioOff, NotConnected, Connected }

/** [PhoneSnapshotReader] 读到的一个 Wi‑Fi 网络。 */
data class WifiNet(val hasAddress: Boolean, val validated: Boolean)

/**
 * 手机此刻的状态快照：配对引导的所有决定（[PairPlan]）只看这一份，不再各处各读各的。
 * 读取只在 [PhoneSnapshotReader.read] 一处；纯逻辑部分（[wifiOf]）可在单测里直接喂数据。
 *
 * 为什么有它（2026-11-19 实测）：用户点「去配对」时 Wi‑Fi 总开关是关着的，旧代码一个孤立的 `!wifi → Wi‑Fi 页` 把人带去 Wi‑Fi 页，页面上没说为什么，
 * 也不看 WRITE_SECURE_SETTINGS（有就能自己开无线调试）；Wi‑Fi 开着没连上、双 AP 漫游、已连无外网也都被同一个布尔糊在一起。
 */
data class PhoneSnapshot(
    val wifi: Reading<WifiLink>,
    val developerOptions: Reading<Boolean>,
    val wirelessDebugging: Reading<Boolean>,
    val canWriteSecure: Reading<Boolean>,
    val a11yOn: Reading<Boolean>,
    /** 「受限制的设置」锁着无障碍开关（Android 13+ 非商店安装） */
    val restrictedLocked: Reading<Boolean>,
    val paired: Boolean,
    val shellRunning: Boolean,
) {
    companion object {
        /**
         * Wi‑Fi 的判断：只要有一个带地址的 Wi‑Fi 网络就是连着（不看是否「已验证能上网」——需要登录的热点 / 无外网的路由器也是连着，配对用的是局域网）；
         * 没有网络时看总开关：关着 = [WifiLink.RadioOff]，开着 = [WifiLink.NotConnected]，总开关也读不到才是 Unknown（按连着算）。
         */
        fun wifiOf(nets: List<WifiNet>?, radioEnabled: Boolean?): Reading<WifiLink> = when {
            nets == null && radioEnabled == null -> Reading(WifiLink.Connected, "unreadable", Trust.Unknown)
            nets != null && nets.any { it.hasAddress } -> Reading(WifiLink.Connected, "ConnectivityManager.allNetworks×${nets.count { it.hasAddress }}", Trust.Verified)
            radioEnabled == false -> Reading(WifiLink.RadioOff, "WifiManager.isWifiEnabled=false", Trust.Verified)
            radioEnabled == true && nets != null -> Reading(WifiLink.NotConnected, "radio on, no wifi network", Trust.Verified)
            radioEnabled == true -> Reading(WifiLink.NotConnected, "radio on, networks unreadable", Trust.Inferred)
            else -> Reading(WifiLink.NotConnected, "no wifi network, radio unreadable", Trust.Inferred)
        }
    }
}

/** 唯一读取手机状态的地方。每项单独容错：读不到记 Unknown，不抛。 */
object PhoneSnapshotReader {
    fun read(ctx: Context): PhoneSnapshot {
        val app = ctx.applicationContext
        val cr = app.contentResolver
        return PhoneSnapshot(
            wifi = wifi(app),
            developerOptions = setting("Settings.Global.development_settings_enabled") { DeveloperSettings.developerOptions(cr) },
            wirelessDebugging = wireless(cr),
            canWriteSecure = Reading(runCatching { A11yGrant.canWriteSecure(app) }.getOrDefault(false), "checkSelfPermission(WRITE_SECURE_SETTINGS)", Trust.Verified),
            a11yOn = setting("PermGuide.a11yEnabled") { PermGuide.a11yEnabled(app) },
            restrictedLocked = setting("AppOps ACCESS_RESTRICTED_SETTINGS") { PermGuide.restrictedLocked(app) },
            paired = ShellChannel.paired(app),
            shellRunning = ShellChannel.running,
        )
    }

    /** Wi‑Fi 的唯一读法（快照和 [ShellChannel.wifiConnected] 共用） */
    fun wifi(ctx: Context): Reading<WifiLink> = PhoneSnapshot.wifiOf(wifiNets(ctx.applicationContext), radioEnabled(ctx.applicationContext))

    private fun setting(source: String, f: () -> Boolean): Reading<Boolean> = runCatching { Reading(f(), source, Trust.Verified) }
        .getOrElse { Reading(false, "$source (read failed)", Trust.Unknown) }

    /** 系统开机时总会把 adb_wifi_enabled 写成 0 / 1；一直没有这一项说明这个系统没带无线调试，当作读不到的缺项（Inferred） */
    private fun wireless(cr: android.content.ContentResolver): Reading<Boolean> = runCatching {
        if (DeveloperSettings.wirelessDebuggingMissing(cr)) Reading(false, "Settings.Global.adb_wifi_enabled (absent)", Trust.Inferred)
        else Reading(DeveloperSettings.wirelessDebugging(cr), "Settings.Global.adb_wifi_enabled", Trust.Verified)
    }.getOrElse { Reading(false, "Settings.Global.adb_wifi_enabled (read failed)", Trust.Unknown) }

    @Suppress("DEPRECATION")
    private fun wifiNets(app: Context): List<WifiNet>? = runCatching {
        val cm = app.getSystemService(ConnectivityManager::class.java)
        cm.allNetworks.mapNotNull { n ->
            val caps = cm.getNetworkCapabilities(n) ?: return@mapNotNull null
            if (!caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)) return@mapNotNull null
            WifiNet(cm.getLinkProperties(n)?.linkAddresses?.isNotEmpty() == true, caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED))
        }
    }.getOrNull()

    /** 总开关：WifiManager 优先（只剩扫描时也是关），读不到再看 Settings.Global.wifi_on（0 = 关） */
    @Suppress("DEPRECATION")
    private fun radioEnabled(app: Context): Boolean? =
        runCatching { app.getSystemService(WifiManager::class.java).isWifiEnabled }.getOrNull()
            ?: runCatching { Settings.Global.getInt(app.contentResolver, Settings.Global.WIFI_ON) != 0 }.getOrNull()
}
