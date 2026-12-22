package dev.yoli.pam.hands.mika

/** 读屏的范围：只有被操作的 App 与它的弹层属于内容；系统界面（状态栏、通知栏、横幅通知、锁屏、录屏悬浮）的文字不给模型、不落盘。纯 Kotlin。 */
object WindowScope {
    private val SYSTEM_PACKAGES = setOf("com.android.systemui", "com.android.keyguard", "com.miui.systemui", "com.miui.notification")

    fun isSystemShell(pkg: String?): Boolean {
        if (pkg.isNullOrBlank()) return false
        return pkg in SYSTEM_PACKAGES || pkg.endsWith(".systemui") || pkg.startsWith("com.android.systemui.") || pkg.startsWith("miui.systemui.")
    }

    /** [isApplication]：窗口类型是应用窗口（系统界面自己开的 Activity，如截屏编辑，仍是应用窗口，算内容）。 */
    fun isContent(pkg: String?, isApplication: Boolean): Boolean = isApplication || !isSystemShell(pkg)
}
