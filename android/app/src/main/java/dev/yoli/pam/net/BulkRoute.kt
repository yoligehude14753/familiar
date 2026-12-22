// 大文件走哪条路（M54）：文件达到 client_config.media.bulk_min_mb（默认 8 MB）、且名册里有 https 入口（或当前就是局域网直连）时，
// 请求带 X-Pam-Bulk: 1，Tunnel 拦截器放行，走独立的 HTTP 连接，不占聊天那条加密连接；没有直连入口的（只连着中继 / 国内明文入口）另开第二条加密连接传（BulkConn，X41）；文件不到阈值，仍走聊天那条隧道。
// 直连（或第二条连接）超时 / TLS 失败 / 连续两次失败，同一个续传会话换回隧道，偏移不归零（[Failover]）。纯 Kotlin，测试 BulkRouteTest。
package dev.yoli.pam.net

import okhttp3.Request

/** 大文件的一条路：[direct] = 带 [BulkRoute.HEADER]=1、不进隧道、走独立的 HTTP 连接；
 *  [conn] = 没有直连入口时走第二条加密连接（BulkConn，X-Pam-Bulk: conn；地址只是占位，拦截器按头选路）；都不是 = 按平时的规则（Noise 连着就走隧道，没连着走网络） */
data class BulkBase(val url: String, val direct: Boolean, val conn: Boolean = false) {
    /** 请求上要带的 X-Pam-Bulk 值；null = 不带 */
    val header: String? get() = if (direct) BulkRoute.DIRECT else if (conn) BulkRoute.CONN else null
}

object BulkRoute {
    const val HEADER = "X-Pam-Bulk"
    const val DIRECT = "1"
    const val CONN = "conn"
    /** 第二条连接的请求地址只是占位（拦截器按头选路，不解析主机）；路径照常是 /v1/... */
    const val CONN_BASE = "http://bulk.pam.invalid"
    const val DEFAULT_MIN_MB = 8.0
    /** 直连连续失败几次就换回隧道 */
    const val DIRECT_FAILS = 2

    /** 阈值（字节）：Core 下发的 client_config.media.bulk_min_mb，缺省 8 MB */
    fun minBytes(): Long = (ClientConfig.mediaNum("bulk_min_mb", DEFAULT_MIN_MB) * 1024 * 1024).toLong()

    /** 这条路的请求：地址 = base + path，直连的带 X-Pam-Bulk */
    fun Request.Builder.on(b: BulkBase, path: String): Request.Builder = url(b.url + path).apply { b.header?.let { header(HEADER, it) } }

    /** 下载按尝试次数选路：直连的每条给 [DIRECT_FAILS] 次机会再换下一条（隧道一次），轮流 */
    fun pick(bases: List<BulkBase>, attempt: Int): BulkBase {
        val seq = bases.flatMap { b -> if (b.direct || b.conn) List(DIRECT_FAILS) { b } else listOf(b) }
        return seq[attempt % seq.size]
    }

    /** 上传 / 续传时的换路（契约「大文件选路与换路」，用例 proto/vectors/bulk_route.json）：一直用当前这条，直连连续失败 [DIRECT_FAILS] 次或遇到 TLS 失败 / 超时就换下一条；
     *  不是直连的每次失败都换。只往后走，到最后一条（聊天隧道）为止，不再绕回已经失败过的直连（S07-F3）。PUT 回 429 不是失败，调用方不要喂给这里 */
    class Failover(val bases: List<BulkBase>) {
        var index = 0
            private set
        private var streak = 0
        val current: BulkBase get() = bases[minOf(index, bases.size - 1)]
        fun ok() { streak = 0 }
        /** 返回是否换了路 */
        fun failed(e: Throwable?): Boolean {
            streak++
            val hard = e is javax.net.ssl.SSLException || e is java.net.SocketTimeoutException
            val move = index < bases.size - 1 && (!(current.direct || current.conn) || hard || streak >= DIRECT_FAILS)
            if (move) { index++; streak = 0 }
            return move
        }
    }

    /** PUT 回 429 too_many_uploads 时等多久再原地重试（Retry-After 秒，没给或不合理按 2 秒，最多 30 秒） */
    fun busyWaitMs(retryAfter: String?): Long = (retryAfter?.trim()?.toLongOrNull()?.coerceIn(1, 30) ?: 2L) * 1000
}
