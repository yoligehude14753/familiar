// 界面和手机节点共用的两个系统小工具：打开外部链接、列出桌面上能看到的 App。
package dev.yoli.pam.ui

import android.content.Context
import android.content.Intent
import android.net.Uri

fun openUrl(ctx: Context, url: String?) {
    if (url.isNullOrBlank()) return
    runCatching { ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
}

/** 桌面上能看到的 App（不含自己），按名称排序；设置 › 称呼 的 device 参数以前也用它 */
internal fun installedApps(ctx: Context): List<Pair<String, String>> {
    val pm = ctx.packageManager
    @Suppress("DEPRECATION")
    return pm.queryIntentActivities(Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER), 0)
        .map { it.activityInfo.packageName }.filter { it != ctx.packageName }.distinct()
        .map { it to runCatching { pm.getApplicationLabel(pm.getApplicationInfo(it, 0)).toString() }.getOrDefault(it) }
        .sortedBy { it.second }
}
