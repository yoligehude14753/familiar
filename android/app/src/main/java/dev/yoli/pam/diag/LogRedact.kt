// 落盘日志脱敏：日志会随反馈报告传到 Core、或经系统分享发给别人，LogcatTailer 又把整个进程的 logcat（含第三方库）收进来，
// 所以在写盘这唯一的出口把令牌、静态凭据、加入链接、算力链接抹掉，而不是指望每个调用点都不写。纯 Kotlin。
package dev.yoli.pam.diag

object LogRedact {
    const val MASK = "***"
    private val KEYED = Regex("""(?i)\b((?:run_|pairing_|access_|refresh_|api_?)?token|secret|passw(?:or)?d|authorization|api[_-]?key|ticket|credential|share_?code|pair(?:ing)?_?code|approve_key)(["']?\s*[:=]\s*["']?)([^\s"'&,;}\]]{4,})""")
    private val BEARER = Regex("""(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}""")
    private val SHARE = Regex("""FAMILIAR(?:-[A-Z0-9]{4}){4}""")
    private val JOIN = Regex("""(?i)(://join)[#?/][^\s"']+""")
    private val QUERY = Regex("""(?i)([?&#](?:token|t|key|code|ticket|sig))=[^\s"'&#]{4,}""")

    fun clean(s: String): String {
        if (s.isEmpty()) return s
        var r = s
        r = JOIN.replace(r) { "${it.groupValues[1]}#$MASK" }
        r = BEARER.replace(r) { "${it.groupValues[1]} $MASK" }
        r = SHARE.replace(r, MASK)
        r = QUERY.replace(r) { "${it.groupValues[1]}=$MASK" }
        r = KEYED.replace(r) { "${it.groupValues[1]}${it.groupValues[2]}$MASK" }
        return r
    }
}
