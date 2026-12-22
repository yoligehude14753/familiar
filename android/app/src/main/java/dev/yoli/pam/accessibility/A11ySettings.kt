// 「去开无障碍」尽量直达 Familiar 那一项：Android 11+ 先试无障碍详情页（ACTION_ACCESSIBILITY_DETAILS_SETTINGS，SDK 里是 @SystemApi，
// 用字面量；AOSP 要求 OPEN_ACCESSIBILITY_DETAILS_SETTINGS，第三方 App 多半拿 SecurityException，小米没有这页），
// 不行退到无障碍列表并带 :settings:fragment_args_key 高亮 Familiar（Pixel 等认，不认的 ROM 忽略这个参数），最后应用信息页。
// 权限页、首次引导、无障碍被吊销的提醒都走这里。
package dev.yoli.pam.accessibility

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings

object A11ySettings {
    const val ACTION_DETAILS = "android.settings.ACCESSIBILITY_DETAILS_SETTINGS"

    enum class Step { Details, List, AppInfo }

    fun plan(sdk: Int): List<Step> = (if (sdk >= 30) listOf(Step.Details) else emptyList()) + listOf(Step.List, Step.AppInfo)

    fun open(ctx: Context) {
        val cn = "${ctx.packageName}/${PamAccessibilityService::class.java.name}"
        for (s in plan(Build.VERSION.SDK_INT)) {
            val i = when (s) {
                Step.Details -> Intent(ACTION_DETAILS).putExtra(Intent.EXTRA_COMPONENT_NAME, cn)
                Step.List -> Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)
                    .putExtra(":settings:fragment_args_key", cn)
                    .putExtra(":settings:show_fragment_args", Bundle().apply { putString(":settings:fragment_args_key", cn) })
                Step.AppInfo -> Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:${ctx.packageName}"))
            }.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            if (runCatching { ctx.startActivity(i) }.isSuccess) return
        }
    }
}
