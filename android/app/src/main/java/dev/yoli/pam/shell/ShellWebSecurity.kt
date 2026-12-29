// WebView 安全边界与深链落点的纯逻辑：只认 https://appassets.androidplatform.net 这个源；
// 外部链接仅允许无凭据的 http(s)/mailto；通知/深链映射到 Web hash 路由。纯函数，可直接单测。
package dev.yoli.pam.shell

import dev.yoli.pam.ui.OpenRequest
import java.net.URI
import java.net.URLEncoder

object ShellWebSecurity {
    const val HOST = WebAssetServer.DOMAIN
    const val ORIGIN = "https://$HOST"
    const val BILIBILI_PLAYER_HOST = "player.bilibili.com"

    private fun httpsHost(raw: String?): String? {
        val uri = parse(raw) ?: return null
        if (!uri.scheme.equals("https", ignoreCase = true)) return null
        if (uri.rawUserInfo != null) return null
        if (uri.port != -1 && uri.port != 443) return null
        return uri.host?.lowercase()?.takeIf { it.isNotBlank() }
    }

    /** Feed 卡内嵌的 B 站官方播放器子帧（含移动版跳转）。 */
    fun isBilibiliPlayerUrl(raw: String?): Boolean {
        val host = httpsHost(raw) ?: return false
        return host == BILIBILI_PLAYER_HOST || host == "mbplayer.bilibili.com"
    }

    /** 播放器自身用到的 B 站脚本 / 图片 / 媒体资源（只放行 B 站自己的 https 域名）。 */
    fun isBilibiliResourceUrl(raw: String?): Boolean {
        val host = httpsHost(raw) ?: return false
        return host == BILIBILI_PLAYER_HOST || host == "mbplayer.bilibili.com" ||
            host.endsWith(".bilibili.com") || host.endsWith(".hdslb.com") || host.endsWith(".bilivideo.com")
    }

    private fun parse(raw: String?): URI? {
        val text = raw?.trim().orEmpty()
        if (text.isEmpty()) return null
        return try {
            URI(text)
        } catch (_: java.net.URISyntaxException) {
            null
        }
    }

    /** 主页面 / 资源是否在严格的内置壳源：https + appassets host + 默认端口、无用户信息。 */
    fun isTrustedShellUrl(raw: String?): Boolean {
        val uri = parse(raw) ?: return false
        if (!uri.scheme.equals("https", ignoreCase = true)) return false
        if (!uri.host.equals(HOST, ignoreCase = true)) return false
        if (uri.port != -1 && uri.port != 443) return false
        if (uri.rawUserInfo != null) return false
        return true
    }

    /** WebMessageListener sourceOrigin / PermissionRequest.origin 校验。 */
    fun isTrustedOrigin(raw: String?): Boolean {
        val uri = parse(raw?.trim()?.trimEnd('/')) ?: return false
        if (!uri.scheme.equals("https", ignoreCase = true)) return false
        if (!uri.host.equals(HOST, ignoreCase = true)) return false
        if (uri.port != -1 && uri.port != 443) return false
        if (uri.rawUserInfo != null) return false
        if (!uri.rawPath.isNullOrEmpty() && uri.rawPath != "/") return false
        return uri.rawQuery.isNullOrEmpty() && uri.rawFragment.isNullOrEmpty()
    }

    /** 交系统浏览器 / 邮件只允许无登录凭据的外部链接。 */
    fun isSafeExternalUrl(raw: String?): Boolean {
        val text = raw?.trim().orEmpty()
        if (text.isEmpty()) return false
        if (ShellContract.carriesCredential(text)) return false
        val uri = parse(text) ?: return false
        val scheme = uri.scheme?.lowercase().orEmpty()
        if (scheme !in setOf("http", "https", "mailto")) return false
        if (scheme == "http" || scheme == "https") {
            if (uri.host.isNullOrBlank() || uri.rawUserInfo != null) return false
        }
        return true
    }

    /** data/blob/javascript/file/content/about 等非内置文档一律拦下。 */
    fun isBlockedNavigationScheme(raw: String?): Boolean {
        val scheme = parse(raw)?.scheme?.lowercase()
        return scheme == null || scheme !in setOf("https")
    }

    private fun hash(page: String, q: Map<String, String>): String {
        val qs = q.entries.joinToString("&") { (k, v) -> "$k=" + URLEncoder.encode(v, "UTF-8") }
        return "#/$page" + if (qs.isEmpty()) "" else "?$qs"
    }

    /** OpenRequest → Web hash 路由（保留会话/消息/审批/预填分享，以及已知设置子页）。 */
    fun openRequestHash(req: OpenRequest): String {
        val tab = req.tab
        val q = LinkedHashMap<String, String>()
        if (!req.sessionId.isNullOrBlank()) q["s"] = req.sessionId!!
        if (!req.messageId.isNullOrBlank()) q["m"] = req.messageId!!
        if (!req.approvalId.isNullOrBlank()) q["a"] = req.approvalId!!
        when {
            tab == "permissions" || tab?.startsWith("permissions:") == true -> {
                q["p"] = "permissions"
                tab?.removePrefix("permissions:")?.takeIf { it.isNotBlank() && it != tab }?.let { q["hl"] = it }
                return hash("settings", q)
            }
            tab == "settings" -> return hash("settings", q)
            tab == "settings:about" -> { q["p"] = "about"; return hash("settings", q) }
            tab == "settings:model-new" -> { q["p"] = "model"; q["new"] = "1"; return hash("settings", q) }
            tab?.startsWith("settings:") == true -> {
                q["p"] = tab.removePrefix("settings:")
                return hash("settings", q)
            }
            tab == "feed" -> return hash("feed", q)
            tab == "inspiration" || tab?.startsWith("inspiration:") == true -> {
                tab?.removePrefix("inspiration:")?.takeIf { it.isNotBlank() && it != tab }?.let { q["id"] = it }
                return hash("inspiration", q)
            }
            tab == "chat" || req.sessionId != null || req.messageId != null || req.approvalId != null ||
                req.prefill != null || req.share -> return hash("chat", q)
            else -> return hash("chat", q)
        }
    }

    /** 通知/分享预填落到 Web 的哪个草稿槽位（Composer 初始从 pam.draft.<key> 读）。 */
    fun openRequestPrefill(req: OpenRequest): Pair<String, String>? {
        val text = req.prefill ?: return null
        val sid = req.sessionId?.takeIf { it.isNotBlank() && it != "main" } ?: "__main__"
        return sid to text
    }
}
