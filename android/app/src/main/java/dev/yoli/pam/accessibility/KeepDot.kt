// 屏幕右上角一个几乎看不见的小点（无障碍浮层 TYPE_ACCESSIBILITY_OVERLAY，窗口归 Familiar）。
// 小米 / HyperOS 在用户打开别的应用时冻结后台应用，冻之前会跳过「屏幕上有窗口」的应用（greezer 的 updateAppsOnWindowsStatus，
// 名单不分窗口类型、不看大小）；Familiar 退到后台后这个点还在屏上，系统就不冻它，消息、通知、手机任务不停。
// 思路出处：Mika 默认一直显示的悬浮胶囊（app/cap/phone/a11y/OverlayHost.kt，Apache-2.0）碰巧就是这个豁免；这里只要窗口在，不要胶囊的功能。
// 不接触摸、不抢焦点、不挡任何操作；用户在 设置 › 权限 里可以关（默认开）。
package dev.yoli.pam.accessibility

import android.accessibilityservice.AccessibilityService
import android.content.Context
import android.graphics.PixelFormat
import android.graphics.drawable.GradientDrawable
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.view.Gravity
import android.view.View
import android.view.WindowManager

object KeepDot {
    private const val TAG = "PamKeepDot"
    private const val PREFS = "keep_dot"
    private const val KEY = "on"
    private const val SIZE_DP = 3f
    private const val COLOR = 0x26808080 // 灰色、约 15% 不透明

    @Volatile private var view: View? = null
    private val main = Handler(Looper.getMainLooper())

    fun enabled(ctx: Context): Boolean = ctx.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getBoolean(KEY, true)

    fun setEnabled(ctx: Context, on: Boolean) {
        ctx.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putBoolean(KEY, on).apply()
        PamAccessibilityService.get()?.let(::sync)
    }

    /** 按开关显示或收起；无障碍服务连上时、开关变了时调 */
    fun sync(svc: AccessibilityService) = main.post { if (enabled(svc)) show(svc) else hide(svc) }

    /** 服务要走了：收起（窗口跟着服务的令牌，不收也会被系统拿掉，这里只是把引用清干净） */
    fun detach(svc: AccessibilityService) = main.post { hide(svc) }

    private fun show(svc: AccessibilityService) {
        if (view != null) return
        val wm = svc.getSystemService(WindowManager::class.java) ?: return
        val px = (SIZE_DP * svc.resources.displayMetrics.density).toInt().coerceAtLeast(1)
        val dot = View(svc).apply { background = GradientDrawable().apply { shape = GradientDrawable.OVAL; setColor(COLOR) } }
        val lp = WindowManager.LayoutParams(
            px, px,
            WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE or
                WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN or WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS,
            PixelFormat.TRANSLUCENT,
        ).apply {
            gravity = Gravity.TOP or Gravity.END
            title = "FamiliarKeepDot"
        }
        runCatching { wm.addView(dot, lp); view = dot }.onFailure { Log.w(TAG, "cannot add the dot: ${it.message}") }
    }

    private fun hide(svc: AccessibilityService) {
        val v = view ?: return
        view = null
        runCatching { svc.getSystemService(WindowManager::class.java)?.removeViewImmediate(v) }
    }
}
