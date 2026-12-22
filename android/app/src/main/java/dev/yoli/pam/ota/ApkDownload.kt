// OTA 安装包下载（Updater.download 用）：断点续传 + 退避重试，不依赖 Android，单测见 ApkDownloadTest。
// 已下的部分留在 .part 里，下一次从它的长度起用 HTTP Range 接着下（Core 的 /v1/app/<file> 是 FileResponse，支持 Range；
// 走 Noise 隧道时 Range / Content-Range 原样透传）。大小和 sha256 都以 manifest 为准：长度不够算中断（接着下），
// 长度够了 sha256 不对才整份丢掉重下，且只重下一次。
package dev.yoli.pam.ota

import okhttp3.Call
import okhttp3.Request
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.security.MessageDigest

object ApkDownload {
    /** 连续这么多次一个字节都没多下到就放弃（期间共等约 2 分钟），界面显示「下载中断，点按继续」；.part 留着，下次接着下 */
    const val MAX_STALLS = 6

    /** 第 n 次连续没进展的失败后等多久再试：2、4、8、16、32、60 s */
    fun backoffMs(stalls: Int): Long = minOf(60_000L, 2_000L shl (stalls - 1).coerceIn(0, 5))

    /** 已下字节占 manifest 大小的百分比；manifest 没给大小就是 null（界面不显示百分比） */
    fun percent(bytes: Long, size: Long): Int? = if (size <= 0) null else (bytes * 100 / size).toInt().coerceIn(0, 100)

    /** manifest 的 sha256 是 64 位十六进制才算能校验 */
    fun verifiable(sha256: String): Boolean = sha256.length == 64 && sha256.all { it in '0'..'9' || it.lowercaseChar() in 'a'..'f' }

    fun sha256(f: File): String {
        val md = MessageDigest.getInstance("SHA-256")
        f.inputStream().use { i -> val buf = ByteArray(64 * 1024); while (true) { val n = i.read(buf); if (n < 0) break; md.update(buf, 0, n) } }
        return md.digest().joinToString("") { "%02x".format(it) }
    }

    /** Content-Range: bytes <start>-<end>/<total> 里的 start；认不出返回 -1 */
    fun rangeStart(contentRange: String?): Long =
        Regex("^bytes\\s+(\\d+)-").find(contentRange?.trim().orEmpty())?.groupValues?.get(1)?.toLongOrNull() ?: -1L

    /**
     * 下一次：从 [part] 现有长度接着下到底。服务端回 206 就续写，回 200（不认 Range）就从头覆盖。
     * 连接中途断开、回应提前结束（长度不到 [size]）都抛 IOException，已写入的部分留在 [part] 里。
     */
    fun fetch(http: Call.Factory, req: Request, part: File, size: Long, onBytes: (Long) -> Unit = {}) {
        var have = if (part.isFile) part.length() else 0L
        if (size > 0 && have > size) { part.delete(); have = 0 } // 比 manifest 还长：不是这一份
        if (size > 0 && have == size) return // 上次已经下完，只差校验
        val r = http.newCall(if (have > 0) req.newBuilder().header("Range", "bytes=$have-").build() else req).execute()
        r.use {
            when (r.code) {
                206 -> if (rangeStart(r.header("Content-Range")) != have) throw IOException("unexpected Content-Range ${r.header("Content-Range")}")
                200 -> have = 0
                416 -> { part.delete(); throw IOException("HTTP 416") } // 续传位置服务端不认：丢掉重来
                else -> throw IOException("HTTP ${r.code}")
            }
            val body = r.body ?: throw IOException("empty body")
            FileOutputStream(part, have > 0).use { out ->
                body.byteStream().use { input ->
                    val buf = ByteArray(64 * 1024)
                    while (true) {
                        val n = input.read(buf)
                        if (n < 0) break
                        out.write(buf, 0, n); have += n
                        onBytes(have)
                    }
                }
            }
        }
        if (size > 0 && part.length() < size) throw IOException("truncated at ${part.length()}/$size")
    }

    /**
     * 下到 [part] 并校验：成功返回 true（[part] 是完整且 sha256 对上的文件）。失败后退避重试、接着已下的部分下；
     * 有进展（比上次多下到了字节）退避就回到 2 s，连续 [MAX_STALLS] 次没进展返回 false（[part] 保留）。
     * [request]：每次重试重新取请求（令牌可能已刷新；参数是连续没进展的次数，调用方据此换入口）。
     * [onState]：(已下字节, 是否正在等重试)。
     */
    fun run(http: Call.Factory, request: (Int) -> Request, part: File, size: Long, sha256: String,
            sleep: (Long) -> Unit = { Thread.sleep(it) }, onState: (Long, Boolean) -> Unit = { _, _ -> }): Boolean {
        if (!verifiable(sha256)) return false // CONTRACT「下载后必须校验 sha256」：清单没写就不下、不装
        var stalls = 0
        var badSum = 0
        while (true) {
            val before = if (part.isFile) part.length() else 0L
            try {
                fetch(http, request(stalls), part, size) { onState(it, false) }
                if (sha256(part).equals(sha256, ignoreCase = true)) return true
                part.delete() // 整份下完但内容不对：续传救不回来，从头再下一次
                if (++badSum >= 2) return false
                throw IOException("sha256 mismatch")
            } catch (e: Exception) {
                if (e is InterruptedException) throw e
                val now = if (part.isFile) part.length() else 0L
                stalls = if (now > before) 1 else stalls + 1
                if (stalls > MAX_STALLS) return false
                onState(now, true)
                sleep(backoffMs(stalls))
            }
        }
    }
}
