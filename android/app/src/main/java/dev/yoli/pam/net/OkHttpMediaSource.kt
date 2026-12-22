// 视频原地播放的数据源：播放器要哪一段，就用 Range 向 Core 取哪一段（边下边播、拖进度条只取要看的位置），
// 请求走 Graph.http —— Noise 隧道、只许局域网明文那两道拦截照常生效（系统自己的 HTTP 取流绕过它们）。
// 数据块按 CHUNK 对齐，只留最近 2 块：起播读头部、moov 在文件尾的 mp4 读尾部，两头互不挤掉。
package dev.yoli.pam.net

import android.media.MediaDataSource
import okhttp3.Call
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.IOException
import java.util.concurrent.CopyOnWriteArrayList

class OkHttpMediaSource(private val http: OkHttpClient, private val url: String, private val token: String) : MediaDataSource() {
    private class Chunk(val start: Long, val bytes: ByteArray)

    private val cache = CopyOnWriteArrayList<Chunk>()
    @Volatile private var total = -1L
    @Volatile private var closed = false
    @Volatile private var call: Call? = null

    @Synchronized override fun getSize(): Long {
        if (total < 0) load(0)
        return total
    }

    @Synchronized override fun readAt(position: Long, buffer: ByteArray, offset: Int, size: Int): Int {
        if (size <= 0) return 0
        val t = getSize()
        if (position < 0 || position >= t) return -1
        val c = cache.firstOrNull { position >= it.start && position < it.start + it.bytes.size } ?: load(position / CHUNK * CHUNK)
        val from = (position - c.start).toInt()
        val n = minOf(size, c.bytes.size - from)
        if (n <= 0) return -1
        System.arraycopy(c.bytes, from, buffer, offset, n)
        return n
    }

    /** 不加锁：播放器释放时在主线程调，不能等正在飞的那次请求；直接掐断它 */
    override fun close() { closed = true; call?.cancel() }

    private fun load(start: Long): Chunk {
        if (closed) throw IOException("closed")
        val req = Request.Builder().url(url).header("Authorization", "Bearer $token")
            .header("Range", "bytes=$start-${start + CHUNK - 1}").build()
        val c = http.newCall(req).also { call = it }
        return c.execute().use { r ->
            if (!r.isSuccessful) throw IOException("HTTP ${r.code}")
            val body = r.body ?: throw IOException("empty body")
            val partial = r.code == 206
            if (partial) r.header("Content-Range")?.substringAfterLast('/')?.toLongOrNull()?.let { total = it }
            else if (total < 0) total = body.contentLength()  // 对端不认 Range（整份回来）：从头跳到 start
            if (total < 0) throw IOException("unknown size")
            val src = body.source()
            if (!partial && start > 0) src.skip(start)
            val want = minOf(CHUNK, total - start).toInt()
            val bytes = src.readByteArray(want.toLong())
            Chunk(start, bytes).also { cache.add(0, it); while (cache.size > 2) cache.removeAt(cache.size - 1) }
        }
    }

    companion object { const val CHUNK = 2L * 1024 * 1024 }
}
