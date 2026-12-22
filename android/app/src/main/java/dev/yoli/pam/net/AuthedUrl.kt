// 带登录令牌取资源时的地址解析：相对路径补上 Core 的地址并带令牌；绝对地址只有和 Core 的入口同源才带令牌，
// 别的主机（Bot 头像写成 https://别人的图、卡片截图被写成外链）照样能取图，但绝不把令牌发过去。
// 用在 FileTransfer.getBytes / getHead、审批卡截图、浏览器任务截图。
package dev.yoli.pam.net

import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

object AuthedUrl {
    class Target(val url: String, val bearer: Boolean)

    private fun isAbsolute(p: String) = p.startsWith("http://", ignoreCase = true) || p.startsWith("https://", ignoreCase = true)

    private fun sameOrigin(a: String, b: String): Boolean {
        val x = a.toHttpUrlOrNull() ?: return false
        val y = b.toHttpUrlOrNull() ?: return false
        return x.scheme == y.scheme && x.host == y.host && x.port == y.port
    }

    /** httpBase：本次请求用的 Core HTTP 入口；coreOrigins：同一台 Core 的全部入口（含 httpBase），绝对地址在其中任一处同源才算自己人 */
    fun resolve(path: String, httpBase: String, coreOrigins: List<String>): Target {
        if (!isAbsolute(path)) return Target(httpBase + path, true)
        return Target(path, coreOrigins.any { sameOrigin(path, it) })
    }

    /** 当前登录的 Core：入口取 [AuthApi.httpBase]，自己人 = 它和 [AuthApi.authBases] 里的全部入口 */
    fun of(path: String, coreUrl: String): Target =
        resolve(path, AuthApi.httpBase(coreUrl), listOf(AuthApi.normalize(coreUrl)) + AuthApi.authBases(coreUrl))
}

/** 只有自己人才带令牌 */
fun okhttp3.Request.Builder.authed(t: AuthedUrl.Target, token: String): okhttp3.Request.Builder =
    if (t.bearer) header("Authorization", "Bearer $token") else this
