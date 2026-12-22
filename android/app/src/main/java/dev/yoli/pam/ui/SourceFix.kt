// 输入来源断了、Core 自愈不了的那条主聊天提示（Core source_health.py，meta.source_fix{platform, fixes:[{source, fix}]}）：手机上能直达的修复入口。
// Mac 的修复（mac_permissions）、更新 App（update_app）在手机上点不了，不出按钮，只看正文。
package dev.yoli.pam.ui

import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.JsonObject

object SourceFix {
    const val NOTIF = "notification_access"
    const val PERM = "app_permissions"

    fun parse(o: JsonObject?): List<String> =
        o?.objs("fixes").orEmpty().mapNotNull { it.str("fix") }.filter { it == NOTIF || it == PERM }.distinct()
}
