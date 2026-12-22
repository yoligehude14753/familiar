// 视频产物后台预取（docs/design/media-fetch.md）：带视频的主动卡 / 文件卡到达手机时，Wi-Fi 下就先把整份存进下载缓存，
// 用户点开（预览页、内联播放）时已缓存就是秒开，不用现下 30 多 MB 等一分钟。下载走 FileTransfer（同一条断点续传链路，进度写在 FileTransfer.state，
// 卡上直接看得到），预取失败静默：不挂红字，用户点开时并进这次下载接着下。
// 触发：App.kt 全局事件里的 delta.presentation（卡到达）、bot_message（主动卡随消息到，拉一下最近几条）；卡片画出来时也补一次（MediaPrefetchLine）。
// 条件（[Logic.decide]）：视频、有大小且不超过上限（Core 下发 client_config.media.prefetch_max_mb，缺省 200 MB）、Wi-Fi 且不计流量、没被 Core 关（media.prefetch_off）、
// 没缓存；一次只下一个，有用户自己点开的下载在跑就先让路，隧道在上传（心跳会被挤）时也等一等。纯逻辑在 [Logic]，单测 MediaPrefetchTest。
package dev.yoli.pam.net

import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import dev.yoli.pam.Graph
import dev.yoli.pam.diag.AppLog
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

object MediaPrefetch {
    private const val TAG = "MediaPrefetch"

    object Logic {
        const val DEFAULT_MAX_MB = 200.0
        private val VIDEO_EXT = setOf("mp4", "m4v", "mov", "webm")

        enum class Decision { Go, Off, NotVideo, NoSize, TooBig, NotWifi, Cached }

        fun isVideo(i: FileTransfer.Info) = i.type == "video" || i.ext.lowercase().trimStart('.') in VIDEO_EXT

        fun capBytes(maxMb: Double) = (maxMb * 1024 * 1024).toLong()

        /** 这个文件现在要不要预取。顺序即优先级：Core 关了 → 不是视频 → 大小未知（没法按上限判）→ 超上限 → 不是 Wi-Fi / 计流量 → 已缓存 */
        fun decide(i: FileTransfer.Info, maxMb: Double, off: Boolean, wifiUnmetered: Boolean, cached: Boolean): Decision = when {
            off -> Decision.Off
            !isVideo(i) -> Decision.NotVideo
            i.size <= 0 -> Decision.NoSize
            i.size > capBytes(maxMb) -> Decision.TooBig
            !wifiUnmetered -> Decision.NotWifi
            cached -> Decision.Cached
            else -> Decision.Go
        }

        /** 一张卡 / 一条 presentation 里所有带产物的 file 对象：file 卡本身；主动卡每项的 file；多文件清单不管 */
        fun fileObjects(kind: String?, data: JsonObject?): List<JsonObject> {
            if (data == null) return emptyList()
            return when (kind) {
                "file" -> listOf(data)
                "proactive_card" -> (data["items"] as? JsonArray).orEmpty().mapNotNull { (it as? JsonObject)?.obj("file") }
                else -> emptyList()
            }.filter { !it.str("artifact_id").isNullOrBlank() }
        }

        /** chat.history 的 messages 里最近 [n] 条的 presentations 展开成 (kind, data) */
        fun recentPresentations(messages: List<JsonObject>, n: Int): List<Pair<String?, JsonObject?>> =
            messages.takeLast(n).flatMap { m -> m.objs("presentations").map { it.str("kind") to it.obj("data") } }
    }

    private val queue = Channel<FileTransfer.Info>(Channel.UNLIMITED)
    private val offered = java.util.concurrent.ConcurrentHashMap.newKeySet<String>()
    @Volatile private var started = false

    private fun cfgMaxMb() = ClientConfig.mediaNum("prefetch_max_mb", Logic.DEFAULT_MAX_MB)
    private fun cfgOff() = ClientConfig.mediaFlag("prefetch_off")

    internal fun wifiUnmetered(ctx: Context): Boolean {
        val cm = ctx.getSystemService(ConnectivityManager::class.java)
        val caps = runCatching { cm.getNetworkCapabilities(cm.activeNetwork) }.getOrNull() ?: return false
        return caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) && caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_METERED)
    }

    /** 一张卡 / presentation 到了：把里头够条件的视频排进预取队列 */
    fun onPresentation(g: Graph, kind: String?, data: JsonObject?) {
        for (f in Logic.fileObjects(kind, data)) FileTransfer.Info.of(f)?.let { offer(g, it) }
    }

    /** 卡片画出来 / 用户点开前补一次（事件到达时在后台、Wi-Fi 当时不通之类漏掉的） */
    fun offer(g: Graph, info: FileTransfer.Info) {
        val d = Logic.decide(info, cfgMaxMb(), cfgOff(), wifiUnmetered(g.app), FileTransfer.cached(g.app, info) != null)
        if (d != Logic.Decision.Go) return
        if (!offered.add(info.artifactId + ":" + info.mtime)) return // 同一版只排一次；失败了下次卡片重画再 offer 不会重复排，由点开时的前台下载兜底
        ensureWorker(g)
        queue.trySend(info)
    }

    /** bot_message 来了：主动卡随消息到，但事件里没有卡，拉这个会话最近几条看一眼 */
    fun scanRecent(g: Graph, sessionId: String) {
        if (cfgOff() || !wifiUnmetered(g.app)) return
        g.scope.launch {
            val r = runCatching { g.client.request("chat.history", jsonOf("session_id" to sessionId, "limit" to 6), timeoutMs = 15_000, waitConnectedMs = 0) }.getOrNull() ?: return@launch
            for ((k, d) in Logic.recentPresentations(r.objs("messages"), 6)) onPresentation(g, k, d)
        }
    }

    private fun ensureWorker(g: Graph) {
        if (started) return
        synchronized(this) {
            if (started) return
            started = true
            g.scope.launch(Dispatchers.IO) { for (info in queue) runOne(g, info) }
        }
    }

    private suspend fun runOne(g: Graph, info: FileTransfer.Info) {
        // 让路：用户自己点开的下载在跑、隧道在上传（心跳 ping 会排在数据后面）、没连着、不在 Wi-Fi 了 —— 等，最多等 10 分钟再放弃这一个
        var waited = 0L
        while (waited < 10 * 60_000L) {
            val busy = FileTransfer.state.value.isNotEmpty() || Tunnel.uploading()
            if (!busy && g.client.state.value is ConnState.Connected && wifiUnmetered(g.app)) break
            delay(3_000); waited += 3_000
        }
        if (waited >= 10 * 60_000L || FileTransfer.cached(g.app, info) != null) { offered.remove(info.artifactId + ":" + info.mtime); return }
        if (Logic.decide(info, cfgMaxMb(), cfgOff(), wifiUnmetered(g.app), false) != Logic.Decision.Go) { offered.remove(info.artifactId + ":" + info.mtime); return }
        AppLog.i(TAG, "后台预取 ${info.artifactId} ${info.size / 1024} KB")
        val done = CompletableDeferred<Boolean>()
        withContext(Dispatchers.Main) {
            // join：这一刻用户恰好点开了同一个文件时，并进他那次下载，一起等结果，不会被当连点忽略后永远等不到回调
            FileTransfer.fetch(g, info, onError = { done.complete(false) }, join = true, silent = true) { done.complete(true) }
        }
        val ok = kotlinx.coroutines.withTimeoutOrNull(45 * 60_000L) { done.await() } ?: false
        if (!ok) offered.remove(info.artifactId + ":" + info.mtime) // 下次卡片重画时还能再试
        AppLog.i(TAG, "预取 ${info.artifactId} " + if (ok) "完成" else "没下完，点开时接着下")
    }
}
