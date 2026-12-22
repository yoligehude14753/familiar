// Noise 通道里的 HTTP（core/src/pam/mesh/tunnel.py，proto/CONTRACT.md「Noise 里的 HTTP」）：Android 端。
// TunnelInterceptor 挂在 Graph.http 上（所有派生的 client 都继承）：发往当前 Core 的 /v1/ 数据请求，在 Noise 连上时改走加密通道；
// 没连上、地址不是这台 Core、或是登录 / 实时通道本身时照常走网络。回应体边收边给（大文件下载不进内存）。
// 隧道里超时 / 调用方取消 / 被 Core RESET 的请求**不**退回网络（请求已经进过隧道，退回等于同一笔再发一遍）；等回应头兜 60 s。
// 流帧：4 字节 stream_id（大端，本端奇数）+ 1 字节类型 + 负载；1 REQ 2 BODY 3 END 4 RES（{status, headers, length}）5 DATA 6 FIN 7 RESET 8 ACK（流控）
// 带 X-Pam-Bulk 的请求（达到阈值且有 https 入口 / 局域网的大文件，BulkRoute.kt）拦截器放行，走独立的 HTTP 连接
// WS 流（[openWs]，REQ 带 ws:true）：BODY / DATA 负载首字节是标志（0x01 文本 / 0x02 二进制，0x80 末块）；只连着中继时云电脑查看页的
// 两条 WebSocket（/v1/ws、/v1/browser/websockify）走这里（ui/Browser.kt 的 PamTunnelWs 桥）。
package dev.yoli.pam.net

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.Headers
import okhttp3.Interceptor
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.Protocol
import okhttp3.Response
import okhttp3.ResponseBody
import okio.Buffer
import okio.BufferedSource
import okio.Pipe
import okio.buffer
import java.io.IOException
import java.nio.ByteBuffer
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

class Tunnel(internal val sock: NoiseWebSocket, private val bulk: Boolean = false) {
    /** WS 流的回调：[open] 101 之后；[message] 一条完整消息（文本或二进制）；[closed] 只来一次（401 → 4401，403 → 1008，没打开就断 → 1006） */
    interface WsSink { fun open(protocol: String); fun message(text: String?, bytes: ByteArray?); fun closed(code: Int) }
    class WsHandle internal constructor(private val t: Tunnel, private val sid: Int) {
        fun send(text: String?, bytes: ByteArray?) = t.wsSend(sid, text, bytes)
        fun close() = t.wsClose(sid)
    }
    private class WsStream(val sink: WsSink) {
        @Volatile var opened = false; var status = 0; var kind = 0; val buf = java.io.ByteArrayOutputStream(); var unacked = 0
        val done = java.util.concurrent.atomic.AtomicBoolean(false)
        fun finish(code: Int) { if (done.compareAndSet(false, true)) sink.closed(code) }
    }
    private val wsStreams = ConcurrentHashMap<Int, WsStream>()

    fun openWs(path: String, protocols: List<String>, sink: WsSink): WsHandle {
        val sid = next.getAndAdd(2)
        val w = WsStream(sink); wsStreams[sid] = w
        val js = { v: String -> Json.encodeToString(kotlinx.serialization.json.JsonPrimitive.serializer(), kotlinx.serialization.json.JsonPrimitive(v)) }
        val head = """{"method":"GET","path":${js(path)},"headers":[],"body":true,"flow":true,"ws":true,"protocols":[${protocols.joinToString(",") { js(it) }}]}"""
        if (!sock.sendStream(frame(sid, REQ, head.toByteArray()))) { wsStreams.remove(sid); w.finish(1006) }
        return WsHandle(this, sid)
    }

    internal fun wsSend(sid: Int, text: String?, bytes: ByteArray?) {
        val w = wsStreams[sid]?.takeIf { it.opened } ?: return
        val k = if (text != null) WS_TEXT else WS_BINARY
        val b = text?.toByteArray(Charsets.UTF_8) ?: bytes ?: return
        val max = NoiseXX.CHUNK - 6
        var i = 0
        do {
            val n = minOf(max, b.size - i)
            val last = i + n >= b.size
            if (!sock.sendStream(frame(sid, BODY, byteArrayOf((k or if (last) WS_FIN else 0).toByte()) + b.copyOfRange(i, i + n)))) { wsStreams.remove(sid); w.finish(1006); return }
            i += n
        } while (i < b.size)
    }

    internal fun wsClose(sid: Int) { wsStreams.remove(sid)?.let { sock.sendStream(frame(sid, END)); it.finish(1000) } }

    private fun onWsFrame(sid: Int, w: WsStream, kind: Int, p: ByteArray) {
        when (kind) {
            RES -> {
                val o = Json.parseToJsonElement(String(p, Charsets.UTF_8)) as JsonObject
                w.status = o["status"]!!.jsonPrimitive.int
                if (w.status == 101) {
                    w.opened = true
                    val proto = (o["headers"] as? JsonArray)?.firstOrNull { it.jsonArray[0].jsonPrimitive.content.equals("Sec-WebSocket-Protocol", true) }?.jsonArray?.get(1)?.jsonPrimitive?.content
                    w.sink.open(proto ?: "")
                }
            }
            DATA -> {
                if (!w.opened || p.isEmpty()) return
                if (w.buf.size() == 0) w.kind = p[0].toInt() and 0x0f
                w.buf.write(p, 1, p.size - 1)
                w.unacked += p.size
                if (w.unacked >= ACK_EVERY) { sock.sendStream(frame(sid, ACK, ByteBuffer.allocate(4).putInt(w.unacked).array())); w.unacked = 0 }
                if (p[0].toInt() and WS_FIN != 0) {
                    val all = w.buf.toByteArray(); w.buf.reset()
                    if (w.kind == WS_TEXT) w.sink.message(String(all, Charsets.UTF_8), null) else w.sink.message(null, all)
                }
            }
            FIN -> {
                wsStreams.remove(sid)
                // 401 / 403 分开（判据只走 [ApiError]）：没打开就断时，401 关成 4401（沿用既有语义：这条流的凭据不认）；
                // 403 是授权类拒绝（fence_denied / role_insufficient …），关成 1008（policy violation，只在这一条流上表示「不归你做」）——
                // 绝不关成 4401，否则上层会把它当成要重新登录、把用户踢回配对页。
                w.finish(if (w.opened) 1000 else when (ApiError.classify(w.status)) {
                    ApiFailure.AuthN -> 4401
                    ApiFailure.AuthZ -> 1008
                    ApiFailure.Other -> 1006
                })
            }
            RESET -> { wsStreams.remove(sid); w.finish(1006) }
        }
    }

    private class Stream {
        val head = java.util.concurrent.CompletableFuture<Pair<Int, Headers>>()
        // ACK 按读走的量回，Core 未确认超过窗口就停发：管道里最多「窗口 + 一次 ACK 的量」。窗口取最大的那种（bulk 4 MiB，policies/gateway.toml），
        // 聊天连接的 1 MiB 也就一并装得下，DATA 写管道永远不阻塞读线程
        val pipe = Pipe(BULK_WINDOW + ACK_EVERY)
        @Volatile var error: String? = null
        private var unacked = 0
        /** 应用读走了 n 字节：攒够 ACK_EVERY 回一次 ACK */
        @Synchronized fun consumed(n: Long): Int { unacked += n.toInt(); if (unacked < ACK_EVERY) return 0; return unacked.also { unacked = 0 } }
    }

    private val next = AtomicInteger(1)
    private val streams = ConcurrentHashMap<Int, Stream>()
    /** 本 Tunnel（也就是本连接）最近一次上传写入时间；旧连接的上传宽限不会带到新连接。 */
    @Volatile private var lastUploadAtMs = 0L
    fun uploading(nowMs: Long = System.currentTimeMillis()): Boolean =
        nowMs - lastUploadAtMs < 5_000 ||
            (sock.queueSize() > 0 && lastUploadAtMs > 0 && nowMs - lastUploadAtMs < 60_000)
    /** 在途的 HTTP 流条数（断线日志用：断开时有没有大传输在跑） */
    fun streamCount() = streams.size

    fun onFrame(f: ByteArray) {
        if (f.size < 5) return
        val bb = ByteBuffer.wrap(f)
        val sid = bb.int; val kind = f[4].toInt()
        wsStreams[sid]?.let { onWsFrame(sid, it, kind, f.copyOfRange(5, f.size)); return }
        val s = streams[sid] ?: return
        val p = f.copyOfRange(5, f.size)
        when (kind) {
            RES -> {
                val o = Json.parseToJsonElement(String(p, Charsets.UTF_8)) as JsonObject
                val hb = Headers.Builder()
                (o["headers"] as? JsonArray)?.forEach { h -> h.jsonArray.let { runCatching { hb.addUnsafeNonAscii(it[0].jsonPrimitive.content, it[1].jsonPrimitive.content) } } }
                // 回应体长度（Core 的 RES 帧 length，M54）：补成 Content-Length，下载进度条有总数
                (o["length"] as? kotlinx.serialization.json.JsonPrimitive)?.takeIf { !it.isString }?.content?.toLongOrNull()?.let { hb.set("Content-Length", it.toString()) }
                s.head.complete(o["status"]!!.jsonPrimitive.int to hb.build())
            }
            // 这里只写管道、不记 ACK：ACK 记的是应用已读走的字节（call() 里回应体的 read，proto/CONTRACT.md「隧道流控」），
            // 收到就 ACK 的话 Core 的窗口管不住管道，读得慢时管道写满会堵住整条连接的读线程（pong 也收不到）
            DATA -> runCatching { s.pipe.sink.write(Buffer().write(p), p.size.toLong()); s.pipe.sink.flush() }
            FIN -> { streams.remove(sid); runCatching { s.pipe.sink.close() } }
            RESET -> {
                streams.remove(sid)
                s.error = runCatching { (Json.parseToJsonElement(String(p, Charsets.UTF_8)) as JsonObject)["code"]?.jsonPrimitive?.content }.getOrNull() ?: "reset"
                s.head.completeExceptionally(TunnelReset(s.error!!)); runCatching { s.pipe.sink.close() }
            }
        }
    }

    /** 整个连接断了：在途的都失败 */
    fun fail() { wsStreams.values.forEach { it.finish(1006) }; wsStreams.clear(); streams.values.forEach { it.error = "disconnected"; it.head.completeExceptionally(IOException("tunnel disconnected")); runCatching { it.pipe.sink.close() } }; streams.clear() }

    fun call(chain: Interceptor.Chain): Response {
        val req = chain.request()
        val sid = next.getAndAdd(2)
        val s = Stream(); streams[sid] = s
        val hdrs = buildList {
            for (i in 0 until req.headers.size) if (!req.headers.name(i).equals(BulkRoute.HEADER, true)) add(listOf(req.headers.name(i), req.headers.value(i))) // X-Pam-Bulk 是端内选路的标记，不发给 Core
            req.body?.contentType()?.let { add(listOf("Content-Type", it.toString())) }
        }
        val path = req.url.encodedPath + (req.url.encodedQuery?.let { "?$it" } ?: "")
        val head = """{"method":${Json.encodeToString(kotlinx.serialization.json.JsonPrimitive.serializer(), kotlinx.serialization.json.JsonPrimitive(req.method))},"path":${Json.encodeToString(kotlinx.serialization.json.JsonPrimitive.serializer(), kotlinx.serialization.json.JsonPrimitive(path))},"headers":${Json.encodeToString(JsonArray.serializer(), JsonArray(hdrs.map { JsonArray(it.map { v -> kotlinx.serialization.json.JsonPrimitive(v) }) }))},"body":${req.body != null},"flow":true}"""
        if (!sock.sendStream(frame(sid, REQ, head.toByteArray()))) { streams.remove(sid); throw IOException("tunnel send failed") }
        req.body?.let { body ->
            val sink = object : okio.Sink {
                override fun write(source: Buffer, byteCount: Long) {
                    var left = byteCount
                    while (left > 0) {
                        val n = minOf(left, (FRAME_BYTES - 5).toLong()) // 小块：发送队列的字节数才量得准
                        if (s.error != null) throw IOException("tunnel ${s.error}")
                        // 发送队列里已有的字节超过 BACKLOG_MAX 就等一等：ping / 聊天消息前面最多排这么多（Noise.kt sendStreamBounded）
                        if (!sock.sendStreamBounded(frame(sid, BODY, source.readByteArray(n)))) throw IOException("tunnel send failed")
                        if (!bulk) lastUploadAtMs = System.currentTimeMillis() // 传输连接上的上传不影响聊天连接的心跳判断
                        left -= n
                    }
                }
                override fun flush() {}
                override fun timeout() = okio.Timeout.NONE
                override fun close() {}
            }.buffer()
            // 上传途中失败（发不出去、调用方取消）：这条流要告诉 Core 作废并从表里摘掉，不然在途表一直留着它、Core 那头也等到整条连接断才放
            try { body.writeTo(sink); sink.flush() } catch (e: IOException) { cancel(sid); throw e }
            sock.sendStream(frame(sid, END))
        }
        val (status, headers) = try { awaitHead(s.head, chain.readTimeoutMillis().takeIf { it > 0 }?.toLong() ?: HEAD_TIMEOUT_MS, { chain.call().isCanceled() }) }
            catch (e: java.util.concurrent.TimeoutException) { cancel(sid); throw TunnelTimeout() }
            catch (e: CanceledWhileWaiting) { cancel(sid); throw TunnelCanceled() }
            catch (e: java.util.concurrent.ExecutionException) { throw (e.cause as? IOException) ?: IOException(e.cause) }
        // 流被 RESET 或整条连接断了时管道只是被关上：读到末尾要报错，不能当成回应体正常结束（否则半截文件被当成完整的）
        val src: BufferedSource = object : okio.ForwardingSource(s.pipe.source) {
            override fun read(sink: Buffer, byteCount: Long): Long {
                val n = super.read(sink, byteCount)
                if (n == -1L) s.error?.let { throw TunnelReset(it) }
                if (n > 0) s.consumed(n).takeIf { it > 0 }?.let { acked -> if (streams.containsKey(sid)) sock.sendStream(frame(sid, ACK, ByteBuffer.allocate(4).putInt(acked).array())) }
                return n
            }
        }.buffer()
        val len = headers["Content-Length"]?.toLongOrNull() ?: -1L
        val type = headers["Content-Type"]?.toMediaTypeOrNull()
        val body = object : ResponseBody() {
            override fun contentType() = type
            override fun contentLength() = len
            override fun source() = src
            override fun close() { super.close(); if (streams.containsKey(sid)) cancel(sid) }
        }
        return Response.Builder().request(req).protocol(Protocol.HTTP_1_1).code(status).message("").headers(headers).body(body).build()
    }

    private fun cancel(sid: Int) {
        val s = streams.remove(sid) ?: return
        // 先关本端写端再告诉 Core：还在上传的 body 下一次写就抛错停下（只看 s.error 的话取消时它是空的，能一直往上发），
        // 管道关掉读着的回应体也立刻收到 EOF；只发 RESET 不关写端的话，Core 那头要等到整条连接断才放开这条流
        s.error = "canceled"
        runCatching { s.pipe.sink.close() }
        sock.sendStream(frame(sid, RESET))
    }

    companion object {
        const val REQ = 1; const val BODY = 2; const val END = 3; const val RES = 4; const val DATA = 5; const val FIN = 6; const val RESET = 7; const val ACK = 8
        /** 隧道上传每块的大小（Noise 一块上限 64 KB） */
        private const val FRAME_BYTES = 16 * 1024
        /** 等回应头的上限：调用方没设读超时（Graph.http 的 readTimeout 是 0，给 WS 用的）时兜 60 s。
         *  以前是 600_000：半开连接上 Core 永远不回，这次请求就挂十分钟，取消之后线程也还占着 */
        const val HEAD_TIMEOUT_MS = 60_000L
        private const val ACK_EVERY = 256 * 1024 // 应用每读走 256 KB 回一次 ACK
        /** Core 每条流最多领先多少未确认字节：聊天连接 1 MiB、传输连接 4 MiB（policies/gateway.toml [tunnel]），取大的 */
        private const val BULK_WINDOW = 4L * 1024 * 1024
        const val WS_TEXT = 0x01; const val WS_BINARY = 0x02; const val WS_FIN = 0x80
        fun frame(sid: Int, kind: Int, p: ByteArray = ByteArray(0)): ByteArray =
            ByteBuffer.allocate(5 + p.size).putInt(sid).put(kind.toByte()).put(p).array()

        @Volatile var current: Tunnel? = null
        /** 兼容进程内查询（MediaPrefetch）：只看当前这条连接的实例状态。 */
        fun uploading(now: Long = System.currentTimeMillis()) = current?.uploading(now) ?: false
        /** 当前 Noise 连的是哪台 Core（host[:port]）：只有发往它的请求才走隧道 */
        @Volatile var coreHost: String? = null
        // 哪些路径不走隧道：Core 下发的 tunnel.deny（hello_ok.client_config，三端同一份，Core 的 tunnel.DENY 是唯一来源），见 ClientConfig.tunnelDenied；端上不留名单。
        // 隧道建在握手之后（hello_ok 先 ClientConfig.onSnapshot 再 Tunnel.set），所以到这里一定拿到了；没下发（空）就一律不走隧道
        /** 名册和出厂入口里的地址（公网入口、中继）都是同一台 Core：也算 */
        private fun sameCore(host: String) = host == coreHost || AuthApi.known.any { hostPort(it) == host }
        private fun hostPort(u: String) = runCatching { java.net.URI(u) }.getOrNull()?.let { it.host + if (it.port > 0 && it.port != 443 && it.port != 80) ":${it.port}" else "" }

        fun set(t: Tunnel?, host: String?) { current?.fail(); current = t; coreHost = host }
        /** 只在当前仍是这个实例时清理，防止旧连接 finally 把新连接的 Tunnel 清掉。 */
        @Synchronized fun clearIfCurrent(t: Tunnel) {
            if (current === t) { current?.fail(); current = null; coreHost = null }
        }

        class CanceledWhileWaiting : Exception()

        /**
         * 隧道里这次请求失败的原因（[call]）：拦截器据类型决定要不要退回直连网络。
         * 超时 / 调用方取消 / Core 主动 RESET 都不退回——请求已经进了隧道（Core 可能已经处理过），
         * 退回直连等于同一笔请求再发一遍（大文件下两遍、写类做两遍），而且取消根本不是网络错误。
         */
        open class TunnelFailure(message: String) : IOException(message)
        class TunnelTimeout : TunnelFailure("tunnel timeout")
        class TunnelCanceled : TunnelFailure("Canceled")
        class TunnelReset(val code: String) : TunnelFailure("tunnel $code")

        /** 等回应头：每 [pollMs] 看一眼调用方有没有取消（OkHttp 的 cancel 不打断拦截器线程，直接 get 会一直占着线程到读超时：协程取消、预览关掉后这条线程还挂着几分钟）。
         *  超时抛 TimeoutException，取消抛 [CanceledWhileWaiting]，对端失败抛 ExecutionException */
        internal fun <T> awaitHead(f: java.util.concurrent.CompletableFuture<T>, timeoutMs: Long, isCanceled: () -> Boolean, pollMs: Long = 200): T {
            val deadline = System.nanoTime() + timeoutMs * 1_000_000
            while (true) {
                if (isCanceled()) throw CanceledWhileWaiting()
                val left = (deadline - System.nanoTime()) / 1_000_000
                if (left <= 0) throw java.util.concurrent.TimeoutException()
                try { return f.get(minOf(pollMs, left), TimeUnit.MILLISECONDS) } catch (_: java.util.concurrent.TimeoutException) { /* 再看一眼取消 */ }
            }
        }

        val interceptor = Interceptor { chain ->
            val req = chain.request()
            val t = current
            val host = req.url.host + if (req.url.port != 443 && req.url.port != 80) ":${req.url.port}" else ""
            val p = req.url.encodedPath
            val mode = req.header(BulkRoute.HEADER)
            if (mode == BulkRoute.CONN) { // 大文件、没有 https / 局域网直连入口：走第二条加密连接（BulkConn）；开不了（旧 Core、断网）退回聊天那条隧道
                val bt = if (p.startsWith("/v1/") && req.header("Upgrade") == null) BulkConn.tunnel() else null
                val use = bt ?: t?.takeIf { p.startsWith("/v1/") && req.header("Upgrade") == null }
                if (use == null) throw IOException("no tunnel for bulk")
                BulkConn.touch(bt)
                try { use.call(chain) } finally { BulkConn.touch(bt) }
            }
            else if (t == null || !p.startsWith("/v1/") || ClientConfig.tunnelDenied(p) || !sameCore(host) || req.header("Upgrade") != null || mode != null) chain.proceed(req) // X-Pam-Bulk: 1：大文件直连（BulkRoute）
            else try { t.call(chain) } catch (e: TunnelFailure) {
                // 超时 / 取消 / Core 主动 RESET：这条请求已经进了隧道，绝不改成直连再发一遍（取消更不是网络错误）
                throw e
            } catch (e: IOException) {
                if (req.body == null) chain.proceed(req) else throw e // 隧道当场建不起来（没握上手 / 发不出去）：GET 退回网络；带体的不重发（上层自己重试）
            }
        }
    }
}
