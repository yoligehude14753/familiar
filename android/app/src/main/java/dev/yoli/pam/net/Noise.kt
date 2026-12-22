// Noise_XX_25519_AESGCM_SHA256（与 core/src/pam/identity/noise.py、web/src/lib/noise.ts 同一套，proto/CONTRACT.md「Noise 通道」）。
// X25519 用 Tink（androidx.security-crypto 已带），AES-GCM / HMAC-SHA256 用 JDK。
// NoiseWebSocket 实现 okhttp3.WebSocket：CoreClient 照旧 send(String) / close / cancel，第一次 send 的 hello 放进 msg3；
// msg2 里 Core 的静态公钥必须等于登录时的 core_pub，对不上不发 msg3（令牌不出去），回调 onClosed(PIN_MISMATCH)。
package dev.yoli.pam.net

import com.google.crypto.tink.subtle.X25519
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import okio.ByteString.Companion.toByteString
import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer
import java.security.MessageDigest
import javax.crypto.Cipher as JCipher
import javax.crypto.Mac
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

class NoiseException(msg: String) : Exception(msg)

/** 聊天连接的发送队列里，控制帧前面最多排这么多字节（慢线路 100 KB/s 上约 0.65 s） */
const val BACKLOG_MAX = 64L * 1024

object NoiseXX {
    const val PIN_MISMATCH = 4010
    private val PROTOCOL = "Noise_XX_25519_AESGCM_SHA256".toByteArray()
    private const val DH = 32
    private const val TAG = 16
    const val MAX_MSG = 65535
    const val CHUNK = MAX_MSG - TAG - 1 - 18
    const val MAX_FRAME = 16 * 1024 * 1024

    fun sha256(vararg a: ByteArray): ByteArray = MessageDigest.getInstance("SHA-256").run { a.forEach { update(it) }; digest() }
    private fun hmac(k: ByteArray, vararg d: ByteArray): ByteArray = Mac.getInstance("HmacSHA256").run { init(SecretKeySpec(k, "HmacSHA256")); d.forEach { update(it) }; doFinal() }
    fun hkdf(ck: ByteArray, ikm: ByteArray): Pair<ByteArray, ByteArray> {
        val tk = hmac(ck, ikm)
        val o1 = hmac(tk, byteArrayOf(1))
        return o1 to hmac(tk, o1, byteArrayOf(2))
    }

    class CipherState(val k: ByteArray? = null) {
        var n = 0L
        private fun nonce() = ByteBuffer.allocate(12).putInt(0).putLong(n).array() // AESGCM：大端
        private fun run(mode: Int, ad: ByteArray, x: ByteArray): ByteArray {
            val c = JCipher.getInstance("AES/GCM/NoPadding")
            c.init(mode, SecretKeySpec(k, "AES"), GCMParameterSpec(128, nonce()))
            c.updateAAD(ad)
            return c.doFinal(x).also { n++ }
        }
        fun encrypt(ad: ByteArray, pt: ByteArray): ByteArray = if (k == null) pt else run(JCipher.ENCRYPT_MODE, ad, pt)
        fun decrypt(ad: ByteArray, ct: ByteArray): ByteArray = if (k == null) ct else try { run(JCipher.DECRYPT_MODE, ad, ct) } catch (e: Exception) { throw NoiseException("decrypt failed") }
    }

    /** XX：-> e；<- e, ee, s, es；-> s, se。eFixed 只给测试向量用 */
    class Handshake(private val initiator: Boolean, private val s: ByteArray, prologue: ByteArray = ByteArray(0), private val eFixed: ByteArray? = null) {
        var h: ByteArray = PROTOCOL.copyOf(32)
        private var ck = h
        private var c = CipherState()
        private var step = 0
        private var e: ByteArray? = null
        private var re: ByteArray? = null
        var rs: ByteArray? = null
            private set

        init { mixHash(prologue) }

        private fun mixHash(d: ByteArray) { h = sha256(h, d) }
        private fun mixKey(ikm: ByteArray) { val (a, b) = hkdf(ck, ikm); ck = a; c = CipherState(b) }
        private fun enc(pt: ByteArray) = c.encrypt(h, pt).also { mixHash(it) }
        private fun dec(ct: ByteArray) = c.decrypt(h, ct).also { mixHash(ct) }
        private fun newE(): ByteArray { e = eFixed ?: X25519.generatePrivateKey(); return X25519.publicFromPrivate(e).also { mixHash(it) } }
        private fun dh(a: ByteArray, b: ByteArray) = X25519.computeSharedSecret(a, b)

        fun write(payload: ByteArray = ByteArray(0)): ByteArray {
            val out = ByteArrayOutputStream()
            when (step) {
                0 -> out.write(newE())
                1 -> { out.write(newE()); mixKey(dh(e!!, re!!)); out.write(enc(X25519.publicFromPrivate(s))); mixKey(dh(s, re!!)) }
                2 -> { out.write(enc(X25519.publicFromPrivate(s))); mixKey(dh(s, re!!)) }
                else -> throw NoiseException("handshake done")
            }
            out.write(enc(payload)); step++
            return out.toByteArray()
        }

        fun read(msg: ByteArray): ByteArray {
            if (msg.size > MAX_MSG) throw NoiseException("too large")
            var m = msg
            try {
                when (step) {
                    0 -> { re = m.copyOfRange(0, DH); m = m.copyOfRange(DH, m.size); mixHash(re!!) }
                    1 -> {
                        re = m.copyOfRange(0, DH); m = m.copyOfRange(DH, m.size); mixHash(re!!); mixKey(dh(e!!, re!!))
                        rs = dec(m.copyOfRange(0, DH + TAG)); m = m.copyOfRange(DH + TAG, m.size); mixKey(dh(e!!, rs!!))
                    }
                    2 -> { rs = dec(m.copyOfRange(0, DH + TAG)); m = m.copyOfRange(DH + TAG, m.size); mixKey(dh(e!!, rs!!)) }
                    else -> throw NoiseException("handshake done")
                }
            } catch (x: IndexOutOfBoundsException) { throw NoiseException("short message") }
            catch (x: IllegalArgumentException) { throw NoiseException("short message") }
            return dec(m).also { step++ }
        }

        /** (发送, 接收) */
        fun split(): Pair<CipherState, CipherState> {
            val (k1, k2) = hkdf(ck, ByteArray(0))
            val a = CipherState(k1); val b = CipherState(k2)
            return if (initiator) a to b else b to a
        }
    }
}

/** Noise 上的 WebSocket：上层看到的仍是文本帧；url 是 ws(s)://…/v1/noise。
 *  [deferOpen]/[onReady] 给扫码加入候选用：msg2 公钥校验通过只代表「传输已就绪」，上层可以先准备多个候选，
 *  获准兑换的那一条才调用 send(hello) 作为 msg3；普通连接保持收到 msg2 后调 up.onOpen 的旧行为。
 *  [clock] 与 CoreClient 使用同一单调时钟，用于记录 msg1 发送 / msg2 校验时刻。 */
class NoiseWebSocket(
    http: OkHttpClient,
    url: String,
    private val pin: ByteArray,
    private val up: WebSocketListener,
    phase: ConnPhase? = null,
    private val clock: () -> Long = { System.nanoTime() / 1_000_000 },
    private val deferOpen: Boolean = false,
    private val onReady: ((NoiseWebSocket) -> Unit)? = null,
) : WebSocket {
    private val hs = NoiseXX.Handshake(true, X25519.generatePrivateKey())
    @Volatile private var tx: NoiseXX.CipherState? = null
    @Volatile private var rx: NoiseXX.CipherState? = null
    @Volatile private var gotMsg2 = false
    @Volatile private var pinRejected = false
    @Volatile var msg1SentAt: Long? = null
        private set
    @Volatile var msg2ReceivedAt: Long? = null
        private set
    private val buf = ByteArrayOutputStream()
    private val lock = Any()
    @Volatile private var dead = false
    private val inner: WebSocket = http.newWebSocket(Request.Builder().url(url)
        .tag(ConnPhase::class.java, phase)
        .tag(LanOnly.PinnedNoise::class.java, LanOnly.PinnedNoise.of(pin))
        .build(), object : WebSocketListener() {
        override fun onOpen(webSocket: WebSocket, response: Response) {
            openResp = response
            phase?.enter(ConnPhase.NOISE)
            msg1SentAt = clock()
            val sent = webSocket.send(hs.write().toByteString())
            if (!sent) {
                dead = true
                webSocket.cancel()
                up.onFailure(this@NoiseWebSocket, NoiseException("noise msg1 send failed"), null)
            }
        }
        override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
            if (pinRejected) return
            try { onData(bytes.toByteArray()) } catch (e: Exception) { webSocket.cancel(); up.onFailure(this@NoiseWebSocket, e, null) }
        }
        override fun onMessage(webSocket: WebSocket, text: String) {
            if (pinRejected) return
            webSocket.cancel(); up.onFailure(this@NoiseWebSocket, NoiseException("plaintext frame"), null)
        }
        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
            if (!pinRejected) up.onClosing(this@NoiseWebSocket, code, reason)
        }
        override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
            if (pinRejected) return
            dead = true; up.onClosed(this@NoiseWebSocket, code, reason)
        }
        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
            if (pinRejected) return
            dead = true; up.onFailure(this@NoiseWebSocket, t, response)
        }
    })
    private var openResp: Response? = null

    private fun onData(b: ByteArray) {
        if (!gotMsg2) {
            hs.read(b)
            if (!(hs.rs?.contentEquals(pin) ?: false)) { // 公钥不对：不发 msg3（gotMsg2 不置位，send() 也发不出令牌）
                // 先标记再关底层：OkHttp 的回调可能比下一行先回来，不能让它把 1000 当成这次的结果（CoreClient 靠 4010 判 coreChanged）。
                pinRejected = true
                dead = true
                inner.close(1000, null)
                up.onClosed(this, NoiseXX.PIN_MISMATCH, "pin mismatch")
                return
            }
            gotMsg2 = true
            msg2ReceivedAt = clock()
            onReady?.invoke(this)
            if (!deferOpen) {
                up.onOpen(this, openResp ?: Response.Builder().code(101).message("noise").protocol(okhttp3.Protocol.HTTP_1_1)
                    .request(inner.request()).build()) // 普通连接：上层在 onOpen 里 send(hello)，那一帧变成 msg3
            }
            return
        }
        val r = rx ?: return
        val pt = r.decrypt(ByteArray(0), b)
        if (pt.isEmpty()) throw NoiseException("empty block")
        val flag = pt[0].toInt()
        if (flag and 4 != 0) {
            // 成功解密且块非空才算有效入站进度；HTTP 流帧（net/Tunnel.kt）一块一帧，onStream 不再重复登记。
            onRx?.invoke()
            onStream?.invoke(pt.copyOfRange(1, pt.size))
            return
        }
        val whole: ByteArray
        val complete: Boolean
        synchronized(buf) {
            buf.write(pt, 1, pt.size - 1)
            if (buf.size() > NoiseXX.MAX_FRAME) throw NoiseException("frame too large")
            complete = flag and 1 != 0
            if (complete) { whole = buf.toByteArray(); buf.reset() } else whole = ByteArray(0)
        }
        // 每个成功解密、通过长度/重组检查的 Noise 块（含未完结的大帧分块）都登记一次进展。
        onRx?.invoke()
        if (!complete) return
        if (flag and 2 == 0) up.onMessage(this, String(whole, Charsets.UTF_8))
    }

    override fun send(text: String): Boolean = synchronized(lock) {
        if (dead) return false
        val data = text.toByteArray(Charsets.UTF_8)
        val t = tx
        if (t == null) { // 第一帧（hello）放进 msg3
            if (!gotMsg2) return false
            val msg3 = hs.write(data)
            val ok = inner.send(msg3.toByteString())
            if (!ok) { dead = true; return false }
            val (a, b) = hs.split(); tx = a; rx = b
            return true
        }
        var i = 0
        do {
            val end = minOf(i + NoiseXX.CHUNK, data.size)
            val block = ByteArray(1 + end - i).also { it[0] = (if (end >= data.size) 1 else 0).toByte(); System.arraycopy(data, i, it, 1, end - i) }
            if (!inner.send(t.encrypt(ByteArray(0), block).toByteString())) return false
            i = end
        } while (i < data.size)
        true
    }

    /** HTTP 流帧（net/Tunnel.kt） */
    @Volatile var onStream: ((ByteArray) -> Unit)? = null

    fun sendStream(f: ByteArray): Boolean = synchronized(lock) {
        val t = tx ?: return false
        if (f.size > NoiseXX.CHUNK) throw NoiseException("stream frame too large")
        inner.send(t.encrypt(ByteArray(0), byteArrayOf(5) + f).toByteString())
    }

    /** 二进制帧（语音上行 PCM，CONTRACT「二进制上行帧」）：同文本帧分块加密，标记位 2 = 二进制（Core pam/identity/noise.py FLAG_BINARY） */
    override fun send(bytes: ByteString): Boolean = synchronized(lock) {
        val t = tx ?: return false
        val data = bytes.toByteArray()
        var i = 0
        do {
            val end = minOf(i + NoiseXX.CHUNK, data.size)
            val block = ByteArray(1 + end - i).also { it[0] = ((if (end >= data.size) 1 else 0) or 2).toByte(); System.arraycopy(data, i, it, 1, end - i) }
            if (!inner.send(t.encrypt(ByteArray(0), block).toByteString())) return false
            i = end
        } while (i < data.size)
        true
    }
    /** 成功解密并校验入站块后调一次：CoreClient 据此登记连接活动，判死只看这个（不再看原始密文）。 */
    @Volatile var onRx: (() -> Unit)? = null

    /** 隧道上传的流帧：OkHttp 发送队列里已有的字节超过 [BACKLOG_MAX] 就先等一等再放进去。
     *  OkHttp 的 WebSocket 发送队列是先进先出的：一次塞满几 MB，排在后面的 ping、聊天消息要等这几 MB 发完（公网 100–200 KB/s 就是几十秒，端上据此把线路判死）。
     *  控制帧前面最多排 [BACKLOG_MAX] 字节；比这个大的文件（≥ bulk_min_mb）另开传输连接（BulkConn.kt），不在聊天连接上排队。连接断了返回 false。 */
    fun sendStreamBounded(f: ByteArray): Boolean {
        while (!dead && inner.queueSize() > BACKLOG_MAX) Thread.sleep(1)
        return !dead && sendStream(f)
    }

    /** 排在前面的字节：OkHttp 队列里的（ping、聊天消息进队后前面最多就这么多） */
    fun controlBacklog(): Long = inner.queueSize()

    override fun close(code: Int, reason: String?): Boolean { dead = true; return inner.close(code, reason) }
    override fun cancel() { dead = true; inner.cancel() }
    /** 还没发出去的字节（OkHttp 队列）：「空闲」和「在上传」的判断用它 */
    override fun queueSize(): Long = inner.queueSize()
    override fun request(): Request = inner.request()
}
