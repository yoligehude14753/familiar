package dev.yoli.pam.hands.shell

import android.content.Context

/**
 * 「无线调试被系统关掉时由 Familiar 替你再打开」的用户开关（设置 › 权限）。默认开；关了就只提醒、不替用户写系统设置。
 * 开着时每次连续写 [WirelessDebuggingAutoOn.MAX_WRITES]（3）次助手还没起来就停手，上限不变。
 */
object AutoOnSwitch {
    private const val PREFS = "pam_shell_autoon"
    private const val KEY = "wireless_auto_on"

    fun enabled(ctx: Context): Boolean = ctx.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getBoolean(KEY, true)

    fun set(ctx: Context, on: Boolean) {
        ctx.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putBoolean(KEY, on).apply()
    }
}
