// 握手失败分层记录：一次连接尝试卡在 DNS / TCP / TLS / WS 升级 / Noise / hello 哪一层、各层花了多久，失败时写进日志（android.util.Log tag "pam"，AppLog 会收），
// 不上屏（用户看到的只有连接条）。排查「手机连中继经常失败」时据此分清是线路（TCP / TLS 慢）还是 Worker / Core（升级、Noise、hello 慢）。
// 做法：请求带 [ConnPhase] 标签（Request.tag），[Listener] 是 OkHttp EventListener，在 dns / connect / tls / 升级这几个事件上推进层；
// Noise（NoiseWebSocket）和 hello（CoreClient）在自己的位置调 [enter]。纯 JVM，单测 net/ConnPhaseTest.kt（时钟注入）。
package dev.yoli.pam.net

import okhttp3.Call
import okhttp3.EventListener
import okhttp3.Request
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.Proxy
import okhttp3.Protocol

class ConnPhase(private val now: () -> Long = System::currentTimeMillis) {
    private val starts = LinkedHashMap<String, Long>()
    private val ends = LinkedHashMap<String, Long>()
    @Volatile var layer: String = DNS
        private set
    private val t0 = now()
    init { starts[DNS] = t0 }

    /** 进入某一层（上一层按此刻结束）。同一层重复进入（重试 IP）只记第一次开始 */
    @Synchronized fun enter(next: String) {
        val t = now()
        if (layer != next && layer !in ends) ends[layer] = t
        starts.putIfAbsent(next, t)
        layer = next
    }

    /** 当前层已经花的时间 ms */
    @Synchronized fun elapsedInLayer(): Long = now() - (starts[layer] ?: t0)

    /** 各层耗时 ms（已结束的层用结束时间，正在进行的层到此刻）：dns、tcp、tls、upgrade、noise、hello 里发生过的 */
    @Synchronized fun spans(): Map<String, Long> {
        val t = now()
        return starts.mapValues { (k, s) -> (ends[k] ?: t) - s }
    }

    /** 日志一行：「卡在 tls（已 5230 ms）：dns 3 → tcp 210 → tls 5230」；ok = 连上了（layer 记为 done） */
    fun describe(error: String? = null): String {
        val sp = spans().entries.joinToString(" → ") { "${it.key} ${it.value}" }
        return "卡在 $layer（已 ${elapsedInLayer()} ms）：$sp" + (error?.let { "；$it" } ?: "")
    }

    /** 从开始到此刻 ms */
    fun spentMs(): Long = now() - t0

    /** 连上了的一行：「dns 3 → tcp 210 → tls 5230 → upgrade 40 → noise 90 → hello 120，共 5693 ms」 */
    fun summary(): String = spans().entries.joinToString(" → ") { "${it.key} ${it.value}" } + "，共 ${spentMs()} ms"

    /** 失败原因归到哪一层给日志用：异常本身能说明层（解析失败 = dns）就以异常为准，否则以当前停在的层为准 */
    fun layerOf(t: Throwable?): String = when (t) {
        is java.net.UnknownHostException -> DNS
        is javax.net.ssl.SSLException -> if (layer == DNS || layer == TCP) TLS else layer
        else -> layer
    }

    class Listener : EventListener() {
        private fun ph(call: Call): ConnPhase? = call.request().tag(ConnPhase::class.java)
        override fun dnsStart(call: Call, domainName: String) { ph(call)?.enter(DNS) }
        override fun dnsEnd(call: Call, domainName: String, inetAddressList: List<InetAddress>) { ph(call)?.enter(TCP) }
        override fun connectStart(call: Call, inetSocketAddress: InetSocketAddress, proxy: Proxy) { ph(call)?.enter(TCP) }
        override fun secureConnectStart(call: Call) { ph(call)?.enter(TLS) }
        override fun secureConnectEnd(call: Call, handshake: okhttp3.Handshake?) { ph(call)?.enter(UPGRADE) }
        override fun connectEnd(call: Call, inetSocketAddress: InetSocketAddress, proxy: Proxy, protocol: Protocol?) {
            if (call.request().url.isHttps.not()) ph(call)?.enter(UPGRADE) // http：TCP 通了就是等升级
        }
    }

    companion object {
        const val DNS = "dns"; const val TCP = "tcp"; const val TLS = "tls"; const val UPGRADE = "upgrade"; const val NOISE = "noise"; const val HELLO = "hello"
        fun of(r: Request): ConnPhase? = r.tag(ConnPhase::class.java)
    }
}
