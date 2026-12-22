// 本包语言由发布渠道决定（cn = 中文，global = 英文，见 app/build.gradle.kts productFlavors），不做应用内切换。
// tr(R.string.x) 在非 Composable 处取文案；L.locale() 给日期格式用；单元测试里没有 Context 时返回空串。
package dev.yoli.pam

import android.content.Context
import java.util.Locale

object L {
    @Volatile internal var app: Context? = null

    fun init(c: Context) { app = c.applicationContext }

    /** 本包文案的语言：资源 app_locale（cn=zh-CN，global=en） */
    fun locale(): Locale = app?.let { Locale.forLanguageTag(it.getString(R.string.app_locale)) } ?: Locale.getDefault()
}

fun tr(id: Int, vararg args: Any?): String {
    val c = L.app ?: return ""
    return if (args.isEmpty()) c.getString(id) else c.getString(id, *args)
}
