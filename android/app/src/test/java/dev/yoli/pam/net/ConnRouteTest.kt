// 按质量选路（conn-route，2026-11-11）：连着时比一次入口、明显更好才换、等空闲再换；换入口时直连选好的那条、不算失败；
// hello_ok 带名册；请求超时且链路上没回音才记到入口头上，连续两次叫 RouteWatch 去比。
// CoreClient 对 MockWebServer 跑真实 WS 帧（同 ConnStableTest）。
package dev.yoli.pam.net

import dev.yoli.pam.proto.Backoff
import dev.yoli.pam.proto.FrameCodec
import dev.yoli.pam.proto.str
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import okhttp3.OkHttpClient
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.atomic.AtomicBoolean

class ConnRouteTest {
    private val cf = "https://core.example.com"; private val edge = "https://203.0.113.7:8443"
    private val wifi = "http://10.10.100.177:18820"; private val relay = "https://relay.example.net/h/abcdefghijklmnop"
    private val kinds = mapOf(cf to "public", edge to "public", wifi to "lan", relay to "relay")

    // ---------- RouteWatch：纯逻辑，假 pick ----------
    private fun watch(stats: RouteStats, cur: () -> String?, best: String?, idle: () -> Boolean = { true }, switched: MutableList<String>,
                      list: List<String> = listOf(cf, edge)) =
        RouteWatch(stats, cur, { list to kinds }, { _, _ -> best }, idle, { switched += it }, idlePollMs = 10, idleMaxMs = 2_000)

    @Test fun stuckOnFlakyEntrySwitchesToTheStableOne() = runBlocking {
        val s = RouteStats()
        repeat(4) { i -> if (i % 2 == 0) s.fail(cf) else s.ok(cf, 3_000) } // Cloudflare：一半超时
        repeat(4) { s.ok(edge, 1_000) }
        val sw = mutableListOf<String>()
        assertEquals(edge, watch(s, { cf }, edge, switched = sw).checkOnce("degraded"))
        assertEquals(listOf(edge), sw)
    }

    @Test fun slightlyBetterSameTierEntryDoesNotCauseFlapping() = runBlocking {
        val s = RouteStats().apply { ok(edge, 1_200); ok(cf, 900) }
        val sw = mutableListOf<String>()
        assertNull(watch(s, { edge }, cf, switched = sw).checkOnce())
        assertTrue(sw.isEmpty())
    }

    @Test fun lanEntryFromNewRosterTakenOverWhenIdle() = runBlocking {
        // 办公 Wi-Fi 中转（kind=lan）进了名册：连着 edge 也换过去；回复进行中先等
        val s = RouteStats().apply { ok(edge, 1_000); ok(wifi, 100) }
        val busy = AtomicBoolean(true)
        val sw = CopyOnWriteArrayList<String>()
        val w = watch(s, { edge }, wifi, idle = { !busy.get() }, switched = sw, list = listOf(wifi, cf, edge))
        val job = launch { w.checkOnce("roster") }
        delay(150)
        assertTrue(sw.isEmpty()) // 回复还在进行：不换
        busy.set(false)
        withTimeout(2_000) { while (sw.isEmpty()) delay(10) }
        assertEquals(listOf(wifi), sw.toList())
        job.join()
    }

    @Test fun slowLowerTierEntryIsNotTakenOver() = runBlocking {
        // 11-12 K20：连着代价 61 的公网，局域网量出来 4593（低一档但慢得多）：不换
        val s = RouteStats().apply { ok(edge, 61); ok(wifi, 4_593) }
        val sw = mutableListOf<String>()
        assertNull(watch(s, { edge }, wifi, switched = sw, list = listOf(wifi, edge)).checkOnce("roster"))
        assertTrue(sw.isEmpty())
        assertTrue(!AuthApi.betterKnown(edge, listOf(wifi, edge), kinds, s))
        assertTrue(!AuthApi.shouldSwitch(1, 756.0, 0, 6_461.0))
        assertTrue(!AuthApi.shouldSwitch(1, 1_000.0, 0, 5_000.0))
        assertTrue(AuthApi.shouldSwitch(1, 100.0, 0, 900.0)) // 9 倍但不到 1 s：换
        assertTrue(AuthApi.shouldSwitch(1, 2_000.0, 0, 5_900.0)) // 不到 3 倍：换
        assertTrue(AuthApi.shouldSwitch(1, 1_000.0, 0, null)) // 没量过：照旧换
    }

    @Test fun neverSwitchesToRelayWhileConnected() = runBlocking {
        val s = RouteStats().apply { ok(edge, 2_000); ok(relay, 50) }
        val sw = mutableListOf<String>()
        assertNull(watch(s, { edge }, relay, switched = sw, list = listOf(edge, relay)).checkOnce())
    }

    @Test fun givesUpWhenConnectionChangesWhileWaitingForIdle() = runBlocking {
        val s = RouteStats().apply { ok(edge, 1_000); ok(wifi, 100) }
        var cur: String? = edge
        val sw = mutableListOf<String>()
        val w = watch(s, { cur }, wifi, idle = { false }, switched = sw, list = listOf(wifi, edge))
        val job = launch { assertNull(w.checkOnce()) }
        delay(100); cur = null
        job.join()
        assertTrue(sw.isEmpty())
    }

    @Test fun clearlyWorseCurrentEntryIsCheckedWithinOneEvalTick() = runBlocking {
        // 11-12 K20：连着的入口代价 4514、另一条 1585，以前要等两次 30 s 请求超时或 5 分钟定时才比
        val s = RouteStats().apply { ok(edge, 1_500); ok(cf, 1_000); fail(cf); fail(cf) }
        val sw = CopyOnWriteArrayList<String>()
        val w = RouteWatch(s, { cf }, { listOf(cf, edge) to kinds }, { _, _ -> edge }, { true }, { sw += it },
            periodMs = 600_000, minGapMs = 0, evalMs = 50, idlePollMs = 10)
        assertTrue(w.likelyBetter())
        val job = w.start(this)
        withTimeout(2_000) { while (sw.isEmpty()) delay(10) }
        job.cancel()
        assertEquals(edge, sw.first())
    }

    @Test fun unmeasuredOrFailingLanEntryDoesNotTriggerChecks() {
        // 不在家：名册里的局域网地址档位更低，但没量过 / 刚探过不通，不能每 10 s 去探一遍
        val s = RouteStats().apply { ok(edge, 1_500) }
        val w = RouteWatch(s, { edge }, { listOf(wifi, edge) to kinds }, { _, _ -> null }, { true }, {})
        assertTrue(!w.likelyBetter())
        s.fail(wifi)
        assertTrue(!w.likelyBetter())
        s.ok(wifi, 80)
        assertTrue(!w.likelyBetter()) // 刚失败过一次：代价 ~6 s，低档也不换
        repeat(4) { s.ok(wifi, 80) }
        assertTrue(w.likelyBetter()) // 回到家、稳定通了：换回局域网
        assertTrue(!AuthApi.betterKnown(edge, listOf(edge, cf), kinds, RouteStats().apply { ok(edge, 1_200); ok(cf, 900) })) // 同档只是略好：不算
    }

    // ---------- CoreClient：真实 WS 帧 ----------
    private lateinit var server: MockWebServer
    private lateinit var scope: CoroutineScope
    private val seq = object : CoreClient.SeqStore { override var lastSeq: Long = 0 }

    /** answer = false：链路「哑了」，请求和 ping 都不回 */
    private inner class FakeCore(val id: String, val roster: String? = null, val answer: Boolean = true) : WebSocketListener() {
        @Volatile var ws: WebSocket? = null
        override fun onOpen(webSocket: WebSocket, response: Response) { ws = webSocket }
        override fun onMessage(webSocket: WebSocket, text: String) {
            val o = FrameCodec.json.parseToJsonElement(text) as JsonObject
            when (o.str("type")) {
                "hello" -> webSocket.send("""{"type":"hello_ok","core_id":"$id","seq":0${roster?.let { ",\"roster\":$it" } ?: ""}}""")
                "ping" -> if (answer) webSocket.send("""{"type":"pong"}""")
                "req" -> if (answer) webSocket.send("""{"type":"res","id":"${o.str("id")}","ok":true,"result":{}}""")
            }
        }
    }

    private fun up(core: FakeCore) = server.enqueue(MockResponse().withWebSocketUpgrade(core))
    private fun ws() = server.url("/v1/ws").toString().replace("http", "ws")

    private fun client(stats: RouteStats, creds: suspend (CoreClient) -> Credentials) = run {
        lateinit var c: CoreClient
        c = CoreClient(OkHttpClient(), scope, credentials = { creds(c) }, refreshAuth = { false }, seqStore = seq,
            pingIntervalMs = 60_000, pongTimeoutMs = 2_000, backoff = Backoff(initialMs = 50, maxMs = 200), stats = stats)
        c
    }

    @Before fun setUp() { server = MockWebServer(); server.start(); scope = CoroutineScope(SupervisorJob() + Dispatchers.IO) }
    @After fun tearDown() { scope.cancel(); runCatching { server.close() } }

    @Test fun switchToReconnectsStraightToTheChosenEntryWithoutPenalty() = runBlocking {
        up(FakeCore("a")); up(FakeCore("b"))
        val stats = RouteStats()
        val resumes = CopyOnWriteArrayList<String>()
        val c = client(stats) { cl ->
            val r = cl.takeResume()
            resumes += r ?: "-"
            Credentials(ws(), "tok", "node-1", base = r ?: edge)
        }
        c.start()
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("a") } }
        assertEquals(AuthApi.normalize(edge), c.connectedBase)
        withTimeout(5_000) { while (!c.idle) delay(10) } // 连上后会先问一次 background.status，回了才算空闲
        val before = stats.failRate(edge)
        c.switchTo(cf)
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("b") } }
        assertEquals(listOf("-", cf), resumes.toList())
        assertEquals(cf, c.connectedBase)
        assertEquals(before, stats.failRate(edge)) // 主动换的：不算 edge 一次失败
        c.stop()
    }

    @Test fun dropAfterHelloCountsAgainstThatEntry() = runBlocking {
        val a = FakeCore("a")
        up(a); up(FakeCore("b"))
        val stats = RouteStats()
        val c = client(stats) { Credentials(ws(), "tok", "node-1", base = edge) }
        c.start()
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("a") } }
        a.ws!!.close(1012, null)
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("b") } }
        assertEquals(0.25 * 0.75, stats.failRate(edge)!!, 1e-9) // 断一次记 1/4，重连上又成功一次衰减
        c.stop()
    }

    @Test fun dropOnSlowEntryReroutesInsteadOfResumingWhenAnotherIsClearlyBetter() = runBlocking {
        // 断线后：记录里已经看得出另一条明显更好，就不直连回原线路，交给选路（这里直接用 cf）
        val a = FakeCore("a")
        up(a); up(FakeCore("b"))
        val stats = RouteStats().apply { ok(edge, 2_500); ok(cf, 800) }
        val resumes = CopyOnWriteArrayList<String>()
        val c = client(stats) { cl ->
            val r = cl.takeResume { !AuthApi.betterKnown(it, listOf(edge, cf), kinds, stats) }
            resumes += r ?: "-"
            Credentials(ws(), "tok", "node-1", base = r ?: if (resumes.size == 1) edge else cf)
        }
        c.start()
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("a") } }
        a.ws!!.close(1012, null)
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("b") } }
        assertEquals(listOf("-", "-"), resumes.toList())
        assertEquals(cf, c.connectedBase)
        c.stop()
    }

    @Test fun helloOkRosterHandedToApp() = runBlocking {
        up(FakeCore("a", roster = """[{"url":"$wifi","kind":"lan"},{"url":"$edge","kind":"public"}]"""))
        val got = CopyOnWriteArrayList<JsonArray>()
        val c = client(RouteStats()) { Credentials(ws(), "tok", "node-1", base = edge) }
        c.onRoster = { got += it }
        c.start()
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("a") } }
        assertEquals(2, got.single().size)
        c.stop()
    }

    @Test fun silentRpcTimeoutsSubmitOneHealthProbeAndOneFailure() = runBlocking {
        up(FakeCore("a", answer = false))
        val stats = RouteStats().apply { ok(edge, 1_000) }
        val degraded = AtomicBoolean(false)
        val c = client(stats) { Credentials(ws(), "tok", "node-1", base = edge) }
        c.onDegraded = { degraded.set(true) }
        c.start()
        withTimeout(5_000) { c.state.first { it == ConnState.Connected("a") } }
        delay(CoreClient.LINK_QUIET_MS + 100) // 链路上一阵没有任何帧
        repeat(2) { runCatching { c.request("core.status", timeoutMs = 100) } }
        // 业务超时只提交一次探测原因，不直接罚线路；等唯一状态机的探测真正失败后才记一次
        org.junit.Assert.assertEquals(0.0, stats.failRate(edge) ?: 0.0, 0.0)
        withTimeout(6_000) { while (!degraded.get()) delay(20) }
        org.junit.Assert.assertEquals(0.25, stats.failRate(edge)!!, 1e-9)
        assertTrue(stats.cost(edge)!! > 1_000.0 + RouteStats.FAIL_PENALTY_MS * 0.2)
        c.stop()
    }
}
