// 出处：nanoMuse android/src/android/app/src/main/java/com/openminis/app/accessibility/RestrictedSettingsManager.kt（GPL-3.0-or-later，commit f86708a）
// Android 13+ 的「受限制的设置」：从浏览器 / 文件管理器装的 APK（packageSource = LOCAL_FILE / DOWNLOADED_FILE），
// 系统会把无障碍、通知使用权、设备管理员三个开关锁住，点了只弹「受限制的设置」。App 自己解不开（要签名级权限），
// 只能引导用户：设置 → 应用 → Familiar → 右上角 ⋮ →「允许受限制的设置」，再回来开。
// 该 appop 本身对 App 不可读，只能按安装来源判断；getPackageSource 是 Android 14 才有的，13 上判断不了，只给通用提示。
// nanoMuse 的 Shizuku 解锁不搬。
package dev.yoli.pam.accessibility

import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.net.Uri
import android.os.Build
import android.provider.Settings

object RestrictedSettings {
    /** 已确定被锁（Android 14+ 读得到安装来源时）。读不到一律当没锁，免得冤枉正常安装。 */
    fun isRestricted(context: Context): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.UPSIDE_DOWN_CAKE) return false
        return try {
            isRestrictedSource(context.packageManager.getInstallSourceInfo(context.packageName).packageSource)
        } catch (_: Throwable) {
            false
        }
    }

    /** 可能被锁：Android 13 读不到来源，但开关点不动多半就是它，界面上给一句「点不动时」的提示。 */
    fun mayBeRestricted(context: Context): Boolean =
        isRestricted(context) || Build.VERSION.SDK_INT == Build.VERSION_CODES.TIRAMISU

    /** 只有 LOCAL_FILE 与 DOWNLOADED_FILE 会触发（与 AOSP InstallPackageHelper 同条件）；adb / 应用商店 / 未声明都不会。 */
    fun isRestrictedSource(packageSource: Int): Boolean =
        packageSource == PackageInstaller.PACKAGE_SOURCE_LOCAL_FILE || packageSource == PackageInstaller.PACKAGE_SOURCE_DOWNLOADED_FILE

    /** 打开本 App 的应用详情页（「允许受限制的设置」在这页右上角菜单里）。 */
    fun openAppDetails(context: Context): Boolean = runCatching {
        context.startActivity(
            Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:${context.packageName}")).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
        )
        true
    }.getOrDefault(false)

    fun openAccessibilitySettings(context: Context): Boolean = runCatching { A11ySettings.open(context); true }.getOrDefault(false)
}
