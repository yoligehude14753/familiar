package dev.yoli.pam.hands.shell

import android.content.Context
import android.provider.Settings

/** [WirelessDebuggingRestore.restore] 的结果。 */
enum class RestoreResult {
    /** 开关不是 Familiar 打开的（用户自己开着，或 Familiar 从没替他开过）：不碰。 */
    NotOurs,
    /** 是 Familiar 打开的，现在已经是关着（用户或系统关过）：只清记号。 */
    AlreadyOff,
    /** 是 Familiar 打开的，这次写回了关。 */
    TurnedOff,
    /** 是 Familiar 打开的，但系统不让写（没有修改系统设置的授权）：记号留着，下次再试。 */
    Refused,
}

/**
 * 用户在应用里「退出登录」时，把 Familiar 自己替用户打开的无线调试开关写回去（docs/design/install-uninstall.md §3.4）。
 *
 * 只关 Familiar 打开的：写打开之前先看一眼，开关本来就开着（用户自己开的）就不记、也不会去关；本来关着、由 Familiar 写成开且写成功，才记「是 Familiar 开的」。
 * 卸载本身不会执行任何代码，所以这个只覆盖「先退出登录、再卸载」的路径；系统里那条配对记录 Familiar 删不了，见文档。
 * 退出登录后 Familiar 再要用 shell 时，[ShellChannel] 的自动打开（用户在设置 › 权限里没关的话）会按原来的规则再把它打开，不会因此少一项能力。
 */
class WirelessDebuggingRestore(
    /** 系统的无线调试开关；读不到（系统没写过这一项）为 null，按关着算。 */
    private val read: () -> Boolean?,
    /** 把开关写成 [on]；系统不让写时返回 false 或抛异常。 */
    private val write: (Boolean) -> Boolean,
    /** 「这个开关是 Familiar 打开的」的记号，要跨进程重启保存。 */
    private val marked: Marker,
) {
    interface Marker {
        var byFamiliar: Boolean
    }

    /** Familiar 把无线调试写成打开（引导、配对、自动打开共用这一处）；返回写没写成。已经记过的记号保持，本来就开着的不记。 */
    fun turnOn(): Boolean {
        if (dev.yoli.pam.SystemGrantPolicy.userOnlySystemGrants) return false
        val was = read()
        val ok = runCatching { write(true) }.getOrDefault(false)
        if (ok && was != true) marked.byFamiliar = true
        return ok
    }

    fun restore(): RestoreResult {
        if (!marked.byFamiliar) return RestoreResult.NotOurs
        if (read() != true) {
            marked.byFamiliar = false
            return RestoreResult.AlreadyOff
        }
        val ok = runCatching { write(false) }.getOrDefault(false)
        if (!ok) return RestoreResult.Refused
        marked.byFamiliar = false
        return RestoreResult.TurnedOff
    }

    companion object {
        private const val PREFS = "pam_shell_wireless_owner"
        private const val KEY = "turned_on_by_familiar"

        /** 真实的开关和记号（SharedPreferences）。 */
        fun of(ctx: Context): WirelessDebuggingRestore {
            val app = ctx.applicationContext
            val prefs = app.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            val cr = app.contentResolver
            return WirelessDebuggingRestore(
                read = { runCatching { DeveloperSettings.wirelessDebugging(cr) }.getOrNull() },
                write = { on -> Settings.Global.putInt(cr, DeveloperSettings.ADB_WIFI_ENABLED, if (on) 1 else 0) },
                marked = object : Marker {
                    override var byFamiliar: Boolean
                        get() = prefs.getBoolean(KEY, false)
                        set(v) = prefs.edit().putBoolean(KEY, v).apply()
                },
            )
        }

        /** Familiar 要把无线调试写成打开时用这个，不要直接调 [DeveloperSettings.turnOnWirelessDebugging]。 */
        fun turnOn(ctx: Context): Boolean = of(ctx).turnOn()
    }
}
