// 断点续传下载引擎（docs/design/media-fetch.md）：FileTransfer 的 download() 用它；不依赖 Android，OkHttp + 文件，测试用 MockWebServer（ResumableDownloadTest）。
// 起因（2026-11-16 Note 13 Pro 录屏）：手机经公网入口连 Core，连接约每分钟重连一次；大文件走 Noise 隧道，隧道一断在途的流全部失败，
// 原来最多 4 次、不等不退避、每次无论有没有进展都扣一次——连断几下就整个失败，页面显示「没加载出来 / 重试」，用户点了又从头再来。
// 现在的规则：
//   · 已下的字节落在 <文件>.part，旁边 <文件>.part.v 记服务端给的校验值（Last-Modified / ETag）；下次接着下带 Range: bytes=<已有>- 和 If-Range: <校验值>，
//     服务端文件变了（If-Range 对不上）回 200 整份，从头写，不会把新旧两份拼成坏文件；
//   · 一次尝试只要多收了字节就算有进展，失败计数清零——连接每分钟断一次也能一段一段下完；没进展的失败才计数，指数退避（0.5 s 起，封顶 8 s），
//     连续 [Policy.maxStalls] 次没进展、或总时长超过 [Policy.maxTotalMs] 才放弃（Network），不再有「一共 4 次」的硬上限；
//   · 401 / 404 / 其它 4xx 不重试（Auth / Gone / Other），5xx 和网络错误重试；416 说明 .part 已经满了或比文件还大：满了就收尾，否则丢掉重下；
//   · 大小校验：卡片 size 与 Content-Length / Content-Range 总数都要对上，对不上丢掉 .part 报 Size（外层再从头来一次）。
package dev.yoli.pam.net

import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.File
import java.io.FileOutputStream
import java.io.IOException

object ResumableDownload {
    class Policy(
        /** 连续这么多次尝试一个字节都没多收到，就放弃 */
        val maxStalls: Int = 6,
        /** 从开始到现在超过这么久还没下完，放弃（再慢的线路 30 分钟也该下完了） */
        val maxTotalMs: Long = 30L * 60 * 1000,
        /** 第 n 次（从 1 起）连续没进展之后等多久再试 */
        val backoffMs: (Int) -> Long = { n -> minOf(500L shl (n - 1).coerceAtMost(4), 8_000L) },
        val sleep: (Long) -> Unit = { Thread.sleep(it) },
        val now: () -> Long = System::currentTimeMillis,
    )

    /** done / total（总数不知道时 ≤ 0）/ retrying：上一次尝试断了，正在接着下 */
    fun interface Listener { fun onProgress(done: Long, total: Long, retrying: Boolean) }

    class Result(val attempts: Int, val resumes: Int)

    /**
     * 下到 [part] 里满为止。url(i)：第 i 次尝试（从 0 起）用哪个地址、direct(i)：这次是不是直连（带 X-Pam-Bulk: 1，不进隧道）、conn(i)：是不是走第二条加密连接（X-Pam-Bulk: conn，BulkConn）——换路由调用方的列表决定（[BulkRoute.pick]）。
     * [expectSize]：卡片上的大小，<= 0 不知道；[exact]：true 时下完必须正好等于 expectSize（网页产物 zip 不校验，传 false）。
     */
    fun run(
        http: OkHttpClient, token: String, part: File, expectSize: Long, exact: Boolean,
        policy: Policy = Policy(), url: (Int) -> String, direct: (Int) -> Boolean = { false }, conn: (Int) -> Boolean = { false }, listener: Listener? = null,
    ): Result {
        part.parentFile?.mkdirs()
        val vfile = File(part.path + ".v")
        val started = policy.now()
        var stalls = 0
        var attempt = 0
        var resumes = 0
        var lastErr: IOException? = null
        while (true) {
            if (attempt > 0 && policy.now() - started > policy.maxTotalMs) throw lastErr ?: FileTransfer.DownloadException(FileTransfer.Reason.Network, "download timed out")
            val have = if (part.isFile) part.length() else 0L
            try {
                once(http, url(attempt), if (direct(attempt)) BulkRoute.DIRECT else if (conn(attempt)) BulkRoute.CONN else null, token, part, vfile, have, expectSize, exact, listener)
                return Result(attempt + 1, resumes)
            } catch (e: FileTransfer.DownloadException) {
                if (e.reason != FileTransfer.Reason.Network) throw e
                lastErr = e
            } catch (e: IOException) {
                lastErr = e
            }
            attempt++
            val now = if (part.isFile) part.length() else 0L
            if (now > have) { stalls = 0; resumes++ } else stalls++
            if (stalls >= policy.maxStalls) throw FileTransfer.DownloadException(FileTransfer.Reason.Network, "no progress after $stalls tries: ${lastErr?.message}")
            listener?.onProgress(now, expectSize, true)
            if (stalls > 0) policy.sleep(policy.backoffMs(stalls))
        }
    }

    /** 4xx（416 / 5xx 除外）→ 该抛的 [FileTransfer.DownloadException]：401 / 403 的判定只走 [ApiError] 一处。
     *  403 带着 Core 的码（fence_denied / role_insufficient …）出去，界面按码说那一句话。 */
    private fun failOf(r: okhttp3.Response): FileTransfer.DownloadException {
        val code = ApiError.codeOfJson(runCatching { r.peekBody(ApiError.MAX_ERROR_BODY.toLong()).string() }.getOrNull())
        return when (ApiError.classify(r.code, code)) {
            ApiFailure.AuthN -> FileTransfer.DownloadException(FileTransfer.Reason.Auth, "HTTP ${r.code}", code)
            ApiFailure.AuthZ -> FileTransfer.DownloadException(FileTransfer.Reason.Denied, "HTTP ${r.code}", code)
            ApiFailure.Other -> when (r.code) {
                404 -> FileTransfer.DownloadException(FileTransfer.Reason.Gone, "HTTP 404", code)
                else -> FileTransfer.DownloadException(FileTransfer.Reason.Other, "HTTP ${r.code}", code)
            }
        }
    }

    private fun once(
        http: OkHttpClient, url: String, bulk: String?, token: String, part: File, vfile: File, have0: Long, expectSize: Long, exact: Boolean,
        listener: Listener?,
    ) {
        var have = have0
        // 已有的比卡片上的大小还大：这份 .part 不对，丢掉从头来
        if (exact && expectSize > 0 && have > expectSize) { part.delete(); vfile.delete(); have = 0 }
        if (exact && expectSize > 0 && have == expectSize) { vfile.delete(); return } // 上次下满了、改名之前被打断
        val validator = if (have > 0) runCatching { vfile.readText().trim() }.getOrNull()?.takeIf { it.isNotEmpty() } else null
        // 没有校验值（上次服务端没给）也接着下：缓存路径里带文件 mtime（v<mtime>），.part 本来就只属于这一版，下完还要核大小
        val req = Request.Builder().url(url).header("Authorization", "Bearer $token").apply { bulk?.let { header(BulkRoute.HEADER, it) } }
            .apply { if (have > 0) { header("Range", "bytes=$have-"); if (validator != null) header("If-Range", validator) } }.build()
        http.newCall(req).execute().use { r ->
            // 401 / 403 只认 ApiError 一处：401 = 令牌不认（Auth，外层让免登录换令牌后静默重试一次）；
            // 403 = 授权类拒绝（Denied：不重试、不清登录态，界面上只提示一句，码跟着走）。
            if (!r.isSuccessful && r.code != 416 && r.code < 500) throw failOf(r)
            when {
                r.code == 416 -> { // Range 超出文件：.part 已满（没来得及改名）就收尾，否则丢掉重下
                    val total = r.header("Content-Range")?.substringAfterLast('/')?.toLongOrNull() ?: -1L
                    if (total > 0 && have == total) { vfile.delete(); return }
                    part.delete(); vfile.delete()
                    throw IOException("HTTP 416, restart")
                }
                r.code >= 500 -> throw IOException("HTTP ${r.code}")
                !r.isSuccessful -> throw FileTransfer.DownloadException(FileTransfer.Reason.Other, "HTTP ${r.code}")
            }
            val body = r.body ?: throw FileTransfer.DownloadException(FileTransfer.Reason.Other, "empty body")
            val resumed = r.code == 206 && have > 0
            // 要了 Range 却回 200：服务端不认续传或文件变了，整份从头写
            if (have > 0 && !resumed) { part.delete(); have = 0 }
            val start = if (resumed) have else 0L
            val total = when {
                r.code == 206 -> r.header("Content-Range")?.substringAfterLast('/')?.toLongOrNull() ?: (start + body.contentLength()).takeIf { body.contentLength() > 0 } ?: -1L
                else -> body.contentLength()
            }
            // 校验值优先 Last-Modified：aiohttp 的 If-Range 只认 HTTP 日期（ETag 形式的 If-Range 被当成没带，Range 照给），日期才真有防拼错的作用
            val tag = r.header("Last-Modified") ?: r.header("ETag")
            if (tag != null) runCatching { vfile.writeText(tag) } else vfile.delete()
            val expect = total.takeIf { it > 0 } ?: expectSize
            var done = start
            var lastPct = -1L
            body.byteStream().use { input ->
                FileOutputStream(part, resumed).use { o ->
                    val buf = ByteArray(64 * 1024)
                    while (true) {
                        val n = input.read(buf); if (n < 0) break
                        o.write(buf, 0, n); done += n
                        // 进度回调按 ≈1% 的步长，不每 64 KB 一次
                        val step = if (expect > 0) done * 100 / expect else done / (512 * 1024)
                        if (step != lastPct) { lastPct = step; listener?.onProgress(done, expect, false) }
                    }
                }
            }
            // 断在半截：.part 留着，下次从这里接。隧道的回应头帧带 length（Tunnel.kt 补成 Content-Length），万一没有总数就拿卡片大小当「该有多少」，
            // 少了也是断了、不是大小不对——只有多了、或总数知道却对不上才丢掉 .part
            val want = total.takeIf { it > 0 } ?: if (exact && expectSize > 0) expectSize else -1L
            if (want > 0 && done < want) throw IOException("short read $done < $want")
            if ((exact && expectSize > 0 && done != expectSize) || (total > 0 && done != total)) {
                part.delete(); vfile.delete()
                throw FileTransfer.DownloadException(FileTransfer.Reason.Size, "size $done != ${if (expectSize > 0) expectSize else total}")
            }
            vfile.delete()
        }
    }
}
