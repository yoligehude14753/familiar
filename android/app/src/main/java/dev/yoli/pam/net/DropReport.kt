// 连接断开的分层日志（AppLog「Conn」）：谁先断的、断之前多久没收到字节、断的时候有没有大传输在跑。纯 Kotlin，测试 DropReportTest。
// 起因：2026-11-16 手机每分钟重连，App 日志里只有「重连」，看不出是本端 ping 超时判死、首批请求没回音换路、对端关的还是网络自己断的，
// 也看不出当时是不是正在上传大文件——事后没法定论。现在每次断开留一行，下次复现时一眼能分层。
package dev.yoli.pam.net

object DropReport {
    enum class Who(val label: String) { Local("本端主动断开"), Remote("对端关闭"), Network("网络出错"), Unknown("原因不明") }

    /** [detail]：本端是原因（「pong 超时 …」「换入口」…）、对端是 close 码和原因、网络是异常信息 */
    class Facts(
        val who: Who, val detail: String,
        /** 这条连接从 hello_ok 到断开的毫秒数 */
        val upMs: Long,
        /** 断开时距最近一次入站字节（任何帧、任何一块）多久；-1 = 没记到 */
        val rxQuietMs: Long,
        /** OkHttp 发送队列里还没发出去的字节（控制帧进队后前面就这么多） */
        val controlBacklog: Long,
        /** 大块数据（上传）在 Noise 层自己队列里等着的字节 */
        val bulkQueued: Long,
        /** 在途的 HTTP 流条数（下载 / 上传） */
        val streams: Int,
        /** 最近 5 秒内往隧道里写过上传数据 */
        val uploading: Boolean,
        val route: String?,
        /** 首个确定关闭来源（local / probe_timeout / peer_close / network / protocol …），空 = 旧调用未提供 */
        val source: String = "",
        /** 对端关闭帧的原始观察码；没有关闭帧证据时为 null，不用 1006 猜来源 */
        val closeCode: Int? = null,
        val generation: Long = 0L,
        val firstResponseSeen: Boolean? = null,
        /** 距最近一次本连接匹配 res 多久；-1 = 未观察到 */
        val lastResponseQuietMs: Long = -1L,
        val probeId: Long? = null,
        val probeReasons: String = "",
    )

    fun bulkActive(f: Facts) = f.bulkQueued > 0 || f.streams > 0 || f.uploading

    fun line(f: Facts): String = buildString {
        append("断开：").append(f.who.label).append("（").append(f.detail.ifBlank { "-" }).append("）")
        append("｜连了 ").append(secs(f.upMs))
        append("｜最近入站字节在 ").append(if (f.rxQuietMs < 0) "?" else secs(f.rxQuietMs)).append(" 前")
        append("｜大传输：")
        if (bulkActive(f)) {
            append(if (f.uploading) "有（正在上传）" else "有")
            append("，在途流 ").append(f.streams).append(" 条，上传排队 ").append(kb(f.bulkQueued)).append("，发送队列 ").append(kb(f.controlBacklog))
        } else append("无，发送队列 ").append(kb(f.controlBacklog))
        if (f.source.isNotBlank()) append("｜关闭来源 ").append(f.source)
        f.closeCode?.let { append("｜关闭码 ").append(it) }
        if (f.generation > 0) append("｜连接代次 ").append(f.generation)
        f.firstResponseSeen?.let { append("｜业务响应=").append(if (it) "有" else "无") }
        if (f.lastResponseQuietMs >= 0) append("｜最近响应在 ").append(secs(f.lastResponseQuietMs)).append(" 前")
        f.probeId?.let { append("｜探测 #").append(it) }
        if (f.probeReasons.isNotBlank()) append("（").append(f.probeReasons).append("）")
        f.route?.let { append("｜入口 ").append(it) }
    }

    private fun secs(ms: Long) = if (ms < 10_000) "%.1f s".format(ms / 1000.0) else "${ms / 1000} s"
    private fun kb(b: Long) = if (b < 1024) "$b B" else "${b / 1024} KB"
}
