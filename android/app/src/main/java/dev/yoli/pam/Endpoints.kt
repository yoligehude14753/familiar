package dev.yoli.pam

import java.net.URI

/**
 * 出厂地址（官方站点 / 官方连接服务 / 登记算力链接）：开源后别人要换成自己的，只改配置表（docs/config-table.md）里的变量，不在别处写域名。
 * 手机读不了文件，所以只有「构建时」这一个来源：app/build.gradle.kts 从构建配置文件（构建配置文件，没有就用配置表默认值）取
 * PAM_SITE_URL / PAM_RELAY_URL / PAM_RELAY_JOIN_TOKEN 写进 BuildConfig；没有运行时设置、没有环境变量、没有谁覆盖谁。cn / global 两个渠道共用同一份。
 * 下面的 DEFAULT_* 只是 BuildConfig 值不合格时的兜底，和配置表默认值一致（core/tests/test_config_table.py 守着）。
 * 用法：Endpoints.relayUrl() / joinToken() / siteUrl("/install") / rebaseSite(url)
 */
object Endpoints {
    const val DEFAULT_SITE_URL = "https://familiar.yoliyoli.uk"
    const val DEFAULT_RELAY_URL = "https://relay.yoliyoli.uk"
    const val DEFAULT_JOIN_TOKEN = "familiar-join-v1"

    /** 只收 https://域名（本机回环可用 http），不带账号、路径、查询；合格返回去尾斜杠的地址，否则 null */
    fun check(raw: String?): String? {
        val s = raw?.trim()?.trimEnd('/')?.takeIf { it.isNotEmpty() } ?: return null
        val u = runCatching { URI(s) }.getOrNull() ?: return null
        val host = u.host?.takeIf { it.isNotEmpty() } ?: return null
        val loop = host == "localhost" || host == "127.0.0.1" || host == "[::1]"
        if (u.scheme != "https" && !(u.scheme == "http" && loop)) return null
        if (u.rawUserInfo != null || u.rawQuery != null || u.rawFragment != null || !(u.rawPath.isNullOrEmpty() || u.rawPath == "/")) return null
        return s
    }

    /** 选地址：构建时注入的；填坏了（不合格）用内置默认，不崩 */
    fun pick(built: String?, default: String): String = check(built) ?: default

    fun siteBase(built: String? = BuildConfig.SITE_URL): String = pick(built, DEFAULT_SITE_URL)
    fun siteUrl(path: String = ""): String = siteBase() + path
    fun siteHost(built: String? = BuildConfig.SITE_URL): String = URI(siteBase(built)).host

    /** 现在用的中继地址 */
    fun relayUrl(): String = pick(BuildConfig.RELAY_URL, DEFAULT_RELAY_URL)

    /** 中继 /join 的登记算力链接：构建时注入的；没注入或为空 = 历史兼容算力链接（旧中继、新中继都放行） */
    fun joinToken(built: String = BuildConfig.RELAY_JOIN_TOKEN): String = built.trim().ifEmpty { DEFAULT_JOIN_TOKEN }

    /** 文案 / 链接里写着官方默认站点的（资源字符串是出厂默认文案）：构建时换了站点，开头这一段换成它，其余原样 */
    fun rebaseSite(url: String, built: String? = BuildConfig.SITE_URL): String {
        val base = siteBase(built)
        return if (base != DEFAULT_SITE_URL && url.startsWith(DEFAULT_SITE_URL)) base + url.removePrefix(DEFAULT_SITE_URL) else url
    }

    /** 整段文案里的官方站点地址（含只写了主机名的）换成注入的站点；没注入 = 原样 */
    fun rebaseText(s: String, built: String? = BuildConfig.SITE_URL): String {
        val base = siteBase(built)
        if (base == DEFAULT_SITE_URL) return s
        return s.replace(DEFAULT_SITE_URL, base).replace(URI(DEFAULT_SITE_URL).host, URI(base).host)
    }

    /** 是不是本站的下载 / 算力链接页地址（粘进「已有入口」框时要挡掉：那是下载页，不是 Familiar 入口） */
    fun isSiteHost(host: String?): Boolean = host != null && (host == URI(DEFAULT_SITE_URL).host || host == siteHost())
}
