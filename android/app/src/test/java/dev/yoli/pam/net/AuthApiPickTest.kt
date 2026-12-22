// 连接前挑地址：局域网通就用、tailnet 和公网同档按质量（成功率 + 延迟）、都不通才用中继、都不通给 null；失败过的不拖慢首连；sslip.io 本地解析；
// 地址按类型分（不认具体主机）：只走公网 / 只用一条入口；连着中继时登录刷新按名册里的公网入口逐条试。
package dev.yoli.pam.net

import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Test
import okhttp3.tls.HandshakeCertificates
import okhttp3.tls.HeldCertificate
import java.util.concurrent.TimeUnit

class AuthApiPickTest {
    private fun server(delayMs: Long, ok: Boolean = true) = MockWebServer().apply {
        dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest) =
                MockResponse().setResponseCode(if (ok) 200 else 503).setBody("{}").setBodyDelay(delayMs, TimeUnit.MILLISECONDS)
        }
        start()
    }

    private val api = AuthApi(OkHttpClient())
    @Before fun freshMemory() = AuthApi.stats.clear() // MockWebServer 端口会复用：上个用例记下的不通不能带过来
    private fun MockWebServer.u() = url("/").toString().trimEnd('/')

    @Test fun routeOfRosterKind() {
        val kinds = mapOf("http://10.0.0.2:18810" to "lan", "https://core.example.org" to "public")
        assertEquals("lan", AuthApi.routeOf("10.0.0.2:18810/", kinds))
        assertEquals("public", AuthApi.routeOf("wss://core.example.org", kinds))
        assertEquals("lan", AuthApi.routeOf("http://192.168.1.5:18810", kinds)) // 不在名册里按通用规则兜底
        assertEquals("tailscale", AuthApi.urlKind("http://100.70.1.2:18810"))
        assertEquals("public", AuthApi.urlKind("https://core.example.net"))
        assertEquals("relay", AuthApi.urlKind("wss://relay.example.net/h/abcdefghijklmnop"))
        assertEquals("local", AuthApi.urlKind("http://127.0.0.1:18810"))
    }

    @Test fun sameTierByLatency() = runBlocking {
        val a = server(300); val b = server(0)
        assertEquals(b.u(), api.pick(listOf(a.u(), b.u())))
        a.shutdown(); b.shutdown()
    }

    // 选路规则（decideRoute / pickWith）：假探测，地址编造
    private fun fake(plan: Map<String, Pair<Long, Boolean>>): suspend (String) -> Boolean = { u ->
        val p = plan[u]
        if (p == null) kotlinx.coroutines.awaitCancellation()
        kotlinx.coroutines.delay(p.first); p.second
    }
    private val kinds by lazy { mapOf(lan to "lan", tail to "tailscale", pubA to "public", pubB to "public", relay to "relay") }
    private suspend fun pick(c: List<String>, plan: Map<String, Pair<Long, Boolean>>, mem: RouteStats = RouteStats(), wait: Long = 150, settle: Long = 150) =
        AuthApi.pickWith(c, kinds, mem, wait, settle, fake(plan))

    @Test fun lanReachableWinsWithoutWaitingForPublic() = runBlocking {
        val t0 = System.currentTimeMillis()
        assertEquals(lan, pick(roster, mapOf(lan to (20L to true), pubA to (0L to true), relay to (0L to true))))
        assert(System.currentTimeMillis() - t0 < 140)
    }

    @Test fun awayFromHomePublicAfterLanWaitNotTailnetTimeout() = runBlocking {
        val t0 = System.currentTimeMillis()
        assertEquals(pubA, pick(roster, mapOf(pubA to (10L to true), pubB to (40L to true), relay to (0L to true))))
        val ms = System.currentTimeMillis() - t0
        assert(ms in 140..600) { "用了 $ms ms" }
    }

    @Test fun tailnetAndPublicSameTierByLatency() = runBlocking {
        assertEquals(pubA, pick(listOf(tail, pubA), mapOf(tail to (120L to true), pubA to (10L to true))))
        assertEquals(tail, pick(listOf(tail, pubA), mapOf(tail to (5L to true), pubA to (60L to true))))
    }

    @Test fun relayOnlyAfterDirectEntriesFail() = runBlocking {
        assertEquals(relay, pick(listOf(pubA, pubB, relay), mapOf(pubA to (5L to false), pubB to (10L to false), relay to (0L to true))))
        assertNull(pick(listOf(pubA, relay), mapOf(pubA to (5L to false), relay to (5L to false))))
    }

    @Test fun rememberedUnreachableDoesNotDelayFirstConnect() = runBlocking {
        val mem = RouteStats()
        mem.fail(lan); mem.fail(tail)
        val t0 = System.currentTimeMillis()
        assertEquals(pubA, pick(roster, mapOf(pubA to (5L to true), relay to (0L to true)), mem, settle = 30)) // pubB 没量过：只等 settle
        assert(System.currentTimeMillis() - t0 < 120)
    }

    // 11-11 现场：Cloudflare 入口对北京联通一半探测超时、首字节约 3 s；edge 0–1% 失败、约 1 s。edge 断过一次，下一次仍然选 edge
    @Test fun flakyEntryLosesEvenWhenItAnswersFirst() = runBlocking {
        val mem = RouteStats()
        repeat(6) { i -> if (i % 2 == 0) mem.fail(pubA) else mem.ok(pubA, 3_000) }  // pubA = Cloudflare：一半超时
        repeat(6) { mem.ok(pubB, 1_000) }                                          // pubB = edge：稳定
        mem.fail(pubB)                                                             // edge 刚断过一次
        // 这一次 Cloudflare 先回，edge 晚一点：仍选 edge
        assertEquals(pubB, pick(listOf(pubA, pubB), mapOf(pubA to (5L to true), pubB to (60L to true)), mem))
    }

    @Test fun unknownSameTierEntryGetsShortSettleWindowOnly() = runBlocking {
        // 第一次见的入口：先回的不立刻用，最多再等 settle；超过 settle 就用已回的
        val t0 = System.currentTimeMillis()
        assertEquals(pubA, pick(listOf(pubA, pubB), mapOf(pubA to (5L to true)), settle = 100))
        assert(System.currentTimeMillis() - t0 in 90..400)
        // settle 里回来了、又更快（这次耗时更短）：用它
        assertEquals(pubB, pick(listOf(pubA, pubB), mapOf(pubA to (5L to true), pubB to (6L to true)), RouteStats().apply { ok(pubA, 900) }, settle = 200))
    }

    @Test fun knownWorseEntryNotWaitedFor() = runBlocking {
        val mem = RouteStats().apply { repeat(4) { fail(pubB) }; ok(pubB, 3_000) }
        val t0 = System.currentTimeMillis()
        assertEquals(pubA, pick(listOf(pubA, pubB), mapOf(pubA to (5L to true)), mem, settle = 1_000))
        assert(System.currentTimeMillis() - t0 < 300)
    }

    @Test fun lowerTierStillWinsOverCheaperHigherTier() = runBlocking {
        val mem = RouteStats().apply { repeat(3) { ok(relay, 10) } }
        assertEquals(pubA, pick(listOf(pubA, relay), mapOf(pubA to (50L to true), relay to (1L to true)), mem))
    }

    @Test fun decideRoutePure() {
        val t = listOf(0, 1, 2)
        val no = listOf(false, false, false)
        // 局域网等待期内还在探局域网：等；过了等待期用公网
        assertEquals(AuthApi.WAIT, AuthApi.decideRoute(t, listOf(null, 100.0, 50.0), no, listOf(null, true, true), false, true))
        assertEquals(1, AuthApi.decideRoute(t, listOf(null, 100.0, 50.0), no, listOf(null, true, true), false, false))
        assertEquals(AuthApi.NONE, AuthApi.decideRoute(t, listOf(null, null, null), no, listOf(false, false, false), false, false))
        // 同档：探通的里挑代价最低的；还没回的历史更好时 settle 内等它，过了 settle 不等
        val pub = listOf(1, 1, 1)
        assertEquals(1, AuthApi.decideRoute(pub, listOf(7_000.0, 1_200.0, 9_000.0), no, listOf(true, true, false), false, false))
        assertEquals(AuthApi.WAIT, AuthApi.decideRoute(pub, listOf(7_000.0, 1_000.0, null), no, listOf(true, null, false), false, false))
        assertEquals(0, AuthApi.decideRoute(pub, listOf(7_000.0, 1_000.0, null), no, listOf(true, null, false), true, false))
        assertEquals(0, AuthApi.decideRoute(pub, listOf(1_000.0, 7_000.0, null), no, listOf(true, null, false), false, false))
        // 最近失败过、代价又高的不等；这一档还没有探通的时候，最近失败过的也不等（局域网等待期照样跳过）
        assertEquals(0, AuthApi.decideRoute(pub, listOf(7_000.0, 9_000.0, 9_000.0), listOf(false, true, true), listOf(true, null, null), false, false))
        assertEquals(1, AuthApi.decideRoute(listOf(0, 1), listOf(9_000.0, 1_000.0), listOf(true, false), listOf(null, true), false, true))
    }

    @Test fun handshakeFailingEntryDemotedUntilNetworkChangeOrUserRetry() = runBlocking {
        val mem = RouteStats()
        val plan = mapOf(lan to (5L to true), pubA to (10L to true), relay to (0L to true))
        mem.handshakeFail(lan)
        assertEquals(lan, pick(roster, plan, mem)) // 一次不算
        mem.handshakeFail(lan)
        assertEquals(RouteStats.DEMOTED_TIER, mem.tier(lan, "lan"))
        // 探测照样通：同一个网络上一直选别的
        assertEquals(pubA, pick(roster, plan, mem))
        assertEquals(pubA, pick(roster, plan, mem))
        // 换线比较也看降档：连着公网时不因为局域网「更低一档」换过去
        assertEquals(false, AuthApi.shouldSwitch(mem.tier(pubA, "public"), mem.cost(pubA), mem.tier(lan, "lan"), mem.cost(lan)))
        // 其余都不通时仍会试它
        assertEquals(lan, pick(listOf(lan, pubA), mapOf(lan to (5L to true), pubA to (5L to false)), mem))
        mem.clearDemoted() // 用户点重试
        assertEquals(lan, pick(roster, plan, mem))
        mem.handshakeFail(lan); mem.handshakeFail(lan); mem.clear() // 网络变化
        assertEquals(false, mem.demoted(lan))
        mem.handshakeFail(lan); mem.handshakeOk(lan); mem.handshakeFail(lan) // 握手通过一次就重新计
        assertEquals(false, mem.demoted(lan))
    }

    @Test fun shouldSwitchRule() {
        assertEquals(true, AuthApi.shouldSwitch(1, 1_000.0, 0, 2_500.0))          // 回到局域网：换
        assertEquals(false, AuthApi.shouldSwitch(1, 1_000.0, 0, 5_000.0))         // 低一档但超过 3 倍且超过 1 s：不换
        assertEquals(false, AuthApi.shouldSwitch(1, 9_000.0, 2, 100.0))           // 不往中继换
        assertEquals(true, AuthApi.shouldSwitch(1, 7_000.0, 1, 1_100.0))          // 落在一半超时的入口上：换
        assertEquals(false, AuthApi.shouldSwitch(1, 1_500.0, 1, 900.0))           // 差得不多：不来回跳
        assertEquals(false, AuthApi.shouldSwitch(1, 1_800.0, 1, 850.0))           // 不到一半、但省不到 1 s
        assertEquals(false, AuthApi.shouldSwitch(1, null, 1, 100.0))
    }

    @Test fun statsCostTracksFailuresAndLatency() {
        val s = RouteStats()
        org.junit.Assert.assertNull(s.cost(pubA))
        s.ok(pubA, 1_000); assertEquals(1_000.0, s.cost(pubA)!!, 0.1)
        s.fail(pubA); assertEquals(1_000.0 + 0.25 * RouteStats.FAIL_PENALTY_MS, s.cost(pubA)!!, 0.1)
        assert(s.skip(pubA))
        s.ok(pubA); assert(!s.skip(pubA)); assertEquals(1_000.0 + 0.1875 * RouteStats.FAIL_PENALTY_MS, s.cost(pubA)!!, 0.1)
        s.fail(pubB); assertEquals(RouteStats.DEFAULT_RTT_MS + RouteStats.FAIL_PENALTY_MS, s.cost(pubB)!!, 0.1)
    }

    // 匹配 probe_id 的慢 pong 只记真实延迟和成功，不再拿 HTTP health 上限当作线路失败
    @Test fun slowMatchedEchoRecordsLatencyAsSuccess() {
        val s = RouteStats(); val h = "http://203.0.113.5:18820"; val tls = "https://core.example.org"
        s.ok(h, 100); s.echo(h, 5_000); assertEquals(0.0, s.failRate(h)!!, 1e-9)
        val slowCost = s.cost(h)!!
        assert(slowCost > 1_000.0)
        s.echo(h, 200); assertEquals(0.0, s.failRate(h)!!, 1e-9)
        assert(s.cost(h)!! < slowCost) // 真实延迟滑窗随新样本下降
        s.echo(tls, 5_000); assertEquals(0.0, s.failRate(tls)!!, 1e-9)
    }

    @Test fun deadLanFallsThrough() = runBlocking {
        val dead = server(0, ok = false); val b = server(0)
        assertEquals(b.u(), api.pick(listOf(dead.u(), b.u())))
        dead.shutdown(); b.shutdown()
    }

    @Test fun standbySkipped() = runBlocking {
        val standby = MockWebServer().apply {
            dispatcher = object : Dispatcher() { override fun dispatch(request: RecordedRequest) = MockResponse().setBody("""{"ok":true,"role":"standby"}""") }
            start()
        }
        val b = server(0)
        assertEquals(b.u(), api.pick(listOf(standby.u(), b.u())))
        standby.shutdown(); b.shutdown()
    }

    @Test fun nothingReachable() = runBlocking {
        val dead = server(0, ok = false)
        assertNull(api.pick(listOf(dead.u())))
        dead.shutdown()
    }

    private val cert = HeldCertificate.Builder().addSubjectAlternativeName("localhost").build()
    private val tls = HandshakeCertificates.Builder().heldCertificate(cert).build()
    private val trust = HandshakeCertificates.Builder().addTrustedCertificate(cert.certificate).build()
    private fun httpsServer(delayMs: Long, ok: Boolean = true) = MockWebServer().apply {
        useHttps(tls.sslSocketFactory(), false)
        dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest) =
                MockResponse().setResponseCode(if (ok) 200 else 503).setBody("{}").setBodyDelay(delayMs, TimeUnit.MILLISECONDS)
        }
        start()
    }
    // 公网样子的域名（按类型算 public）解析到本机 MockWebServer：localhost 按类型算本机，不算公网
    private val tlsApi = AuthApi(OkHttpClient.Builder().sslSocketFactory(trust.sslSocketFactory(), trust.trustManager).hostnameVerifier { _, _ -> true }
        .dns(object : okhttp3.Dns { override fun lookup(hostname: String) = if (hostname.endsWith(".example.com")) listOf(java.net.InetAddress.getByName("127.0.0.1")) else okhttp3.Dns.SYSTEM.lookup(hostname) }).build())
    private fun MockWebServer.https(path: String = "") = url("/").toString().trimEnd('/').replace("127.0.0.1", "pub.example.com") + path

    @Test fun slowPublicEntryBeatsFastRelay() = runBlocking {
        val relay = httpsServer(0); val cf = httpsServer(400)
        val r = relay.https("/h/abcdefghijklmnop")
        assertEquals(cf.https(), tlsApi.pick(listOf(r, cf.https()), mapOf(cf.https() to "public"))) // localhost 按类型算本机，名册 kind 标成公网
        relay.shutdown(); cf.shutdown()
    }

    @Test fun relayOnlyWhenPublicEntriesDown() = runBlocking {
        val relay = httpsServer(0); val cf = httpsServer(0, ok = false)
        val r = relay.https("/h/abcdefghijklmnop")
        assertEquals(r, tlsApi.pick(listOf(cf.https(), r), mapOf(cf.https() to "public")))
        relay.shutdown(); cf.shutdown()
    }

    @Test fun sslipResolvesLocally() {
        assertEquals("203.0.113.7", SslipDns.lookup("core.203-0-113-7.sslip.io").single().hostAddress)
    }

    // 下面都用编造的地址：逻辑只看地址类型，不认具体主机
    private val lan = "http://192.168.1.20:18810"; private val tail = "http://100.101.102.103:18810"
    private val pubA = "https://core.example.com"; private val pubB = "https://203.0.113.7:8443"
    private val relay = "https://relay.example.net/h/abcdefghijklmnop"
    private val roster = listOf(lan, tail, pubA, pubB, relay)

    @Test fun urlKindByShapeNotHost() {
        assertEquals("lan", AuthApi.urlKind(lan)); assertEquals("lan", AuthApi.urlKind("http://nas.local:18810"))
        assertEquals("tailscale", AuthApi.urlKind(tail)); assertEquals("public", AuthApi.urlKind(pubA))
        assertEquals("public", AuthApi.urlKind(pubB)); assertEquals("relay", AuthApi.urlKind(relay))
        assertEquals("local", AuthApi.urlKind("http://127.0.0.1:18810")); assertEquals("lan", AuthApi.urlKind("http://[fd00::5]:18810"))
    }

    @Test fun candidatesKeepRosterOrderThenBootstrap() {
        if (dev.yoli.pam.BuildConfig.CORE_URL_OVERRIDE.isNotBlank()) return
        val c = AuthApi.candidates(roster, null)
        assertEquals((roster + AuthApi.BOOTSTRAP).distinct(), c)
    }

    @Test fun publicOnlyKeepsPublicAndRelayByKind() {
        if (dev.yoli.pam.BuildConfig.CORE_URL_OVERRIDE.isNotBlank()) return
        AuthApi.publicOnly = true
        try {
            val c = AuthApi.candidates(roster, lan)
            assertEquals(listOf(pubA, pubB, relay), c.filter { it in roster })
            assert(c.all { AuthApi.isPublic(it) }) { c }
        } finally { AuthApi.publicOnly = false }
    }

    @Test fun debugPinUsesOnlyThatEntry() {
        if (dev.yoli.pam.BuildConfig.CORE_URL_OVERRIDE.isNotBlank()) return
        AuthApi.debugPin = "$pubB/"
        try { assertEquals(listOf(pubB), AuthApi.candidates(roster, null)) } finally { AuthApi.debugPin = null }
    }

    @Test fun authOnRelayTriesEveryPublicEntryOfTheRoster() {
        assertEquals(listOf(pubA, pubB), AuthApi.authBases(relay, roster))
        assertEquals(listOf(pubB), AuthApi.authBases(pubB, roster))
        assertEquals(listOf(lan), AuthApi.authBases(lan, roster))
    }

    private val mb8 = 8L shl 20
    private fun bulkUrls(cur: String, r: List<String>) = AuthApi.bulkBases(cur, -1L, mb8, r).map { it.url }

    /** 大文件分流（M54）：达到阈值且有 https 入口 / 局域网 → 直连在前、隧道（原来的路）在后；中继只有隧道；不到阈值全是隧道 */
    @Test fun bulkDirectWhenBigAndHttpsEntryOrLan() {
        val big = 200L shl 20
        // 局域网：当前地址直连，名册里的 https 入口也直连，最后是隧道
        assertEquals(listOf(BulkBase(lan, true), BulkBase(pubA, true), BulkBase(pubB, true), BulkBase(lan, false)), AuthApi.bulkBases(lan, big, mb8, roster))
        // 只连着中继：名册里的 https 入口直连，回落是同一批入口走隧道
        assertEquals(listOf(BulkBase(pubA, true), BulkBase(pubB, true), BulkBase(pubA, false), BulkBase(pubB, false)), AuthApi.bulkBases(relay, big, mb8, roster))
        // 当前就是 https 入口：它先直连
        assertEquals(listOf(BulkBase(pubB, true), BulkBase(pubA, true), BulkBase(pubB, false), BulkBase(pubA, false)), AuthApi.bulkBases(pubB, big, mb8, roster))
        // 不到阈值（或大小不知道）：只有原来的路，一个直连都没有
        assertEquals(false, AuthApi.bulkBases(pubB, mb8 - 1, mb8, roster).any { it.direct })
        assertEquals(false, AuthApi.bulkBases(lan, -1L, mb8, roster).any { it.direct })
        assertEquals(true, AuthApi.bulkBases(lan, mb8, mb8, roster).first().direct) // 正好到阈值算大文件
    }

    /** 名册里只有中继、或只有公网明文入口（没有 https / 局域网直连入口）：大文件走第二条加密连接（X41），不占聊天那条；不到阈值仍走聊天隧道 */
    @Test fun bulkUsesSecondConnectionWithoutDirectEntry() {
        val big = 200L shl 20
        val second = BulkBase(BulkRoute.CONN_BASE, false, conn = true)
        // 只连着中继：没有别的入口，只有第二条连接
        assertEquals(listOf(second, BulkBase(AuthApi.relayOrigin(relay), false)), AuthApi.bulkBases(relay, big, mb8, listOf(relay))) // 之后是聊天隧道的退路（N14：去掉 /h/<id> 的源）
        // 公网明文入口 + 中继：第二条连接在前，聊天隧道（原来的路）在后
        assertEquals(listOf(second, BulkBase(cn, false)), AuthApi.bulkBases(cn, big, mb8, listOf(cn, relay)))
        assertEquals(false, AuthApi.bulkBases(relay, big, mb8, listOf(relay)).any { it.direct })
        // 正好到阈值算大文件；不到阈值 / 大小不知道：不开第二条连接
        assertEquals(second, AuthApi.bulkBases(relay, mb8, mb8, listOf(relay)).first())
        assertEquals(false, AuthApi.bulkBases(cn, mb8 - 1, mb8, listOf(cn, relay)).any { it.conn })
        assertEquals(false, AuthApi.bulkBases(cn, -1L, mb8, listOf(cn, relay)).any { it.conn })
        // 有直连入口（局域网 / https）：照旧直连，不开第二条连接
        assertEquals(false, AuthApi.bulkBases(lan, big, mb8, roster).any { it.conn })
        assertEquals(false, AuthApi.bulkBases(relay, big, mb8, roster).any { it.conn })
    }

    /** 只连着中继、名册里没有 https 入口：小文件 / 大小不知道也有一条隧道路（不是空列表、不是空地址），地址去掉 /h/<id> 才会被 Tunnel 拦截器认 */
    @Test fun bulkOnRelayWithoutHttpsEntryStillHasTunnelBase() {
        val onlyRelay = listOf(relay)
        val origin = relay.replace(Regex("/h/[a-z2-7]{16}/?$"), "")
        for (size in listOf(-1L, 0L, mb8 - 1)) {
            assertEquals(listOf(BulkBase(origin, false)), AuthApi.bulkBases(relay, size, mb8, onlyRelay))
        }
        assertEquals(false, origin.contains("/h/"))
        assertEquals(false, AuthApi.bulkBases(relay, 200L shl 20, mb8, onlyRelay).any { it.direct })
        assertEquals(listOf(pubA, pubB), bulkUrls(relay, roster)) // 名册里有 https 入口时不变
    }

    @Test fun bulkBasesCurrentFirstThenOtherPublic() {
        assertEquals(listOf(pubB, pubA), bulkUrls(pubB, roster))
        assertEquals(listOf(pubA, pubB), bulkUrls(relay, roster))
        assertEquals(listOf(tail), bulkUrls(tail, roster))
    }

    // 公网明文入口（http://公网IP:端口，不出境的国内入口）：只在钉着 Core 公钥走 Noise 时参选；登录 / 刷新不走它
    private val cn = "http://203.0.113.9:28810"
    @Test fun publicPlainHttpEntryOnlyWithNoise() {
        if (dev.yoli.pam.BuildConfig.CORE_URL_OVERRIDE.isNotBlank()) return
        val r = listOf(lan, cn, pubA, relay)
        org.junit.Assert.assertFalse(cn in AuthApi.candidates(r, cn))
        org.junit.Assert.assertFalse(cn in AuthApi.known)
        assertEquals((r + AuthApi.BOOTSTRAP).distinct(), AuthApi.candidates(r, cn, noise = true))
        assertEquals("public", AuthApi.urlKind(cn)); assertEquals(1, AuthApi.routeTier(AuthApi.urlKind(cn)))
        assert(AuthApi.noiseOnly(cn) && AuthApi.noiseOnly(relay) && !AuthApi.noiseOnly(pubA) && !AuthApi.noiseOnly(lan))
        assertEquals("ws://203.0.113.9:28810/v1/noise", AuthApi.wsUrl(cn, noise = true))
    }

    @Test fun authAndBulkOnPublicPlainHttpEntry() {
        val r = listOf(lan, cn, pubA, pubB, relay)
        assertEquals(listOf(pubA, pubB), AuthApi.authBases(cn, r))          // 登录 / 刷新改走 https 入口
        assertEquals(listOf(cn), AuthApi.authBases(cn, listOf(lan, cn)))    // 没有 https 入口：原样给出，随后被 LanOnly 拒（令牌不出手机）
        assertEquals(listOf(pubA, pubB), AuthApi.authBases(relay, r))       // 中继的直连回退里不含明文入口
        assertEquals(listOf(cn, pubA, pubB), bulkUrls(cn, r))      // 大文件：当前入口先（连着时走隧道），断了换 https 入口
        assertEquals(listOf(pubA, pubB), bulkUrls(relay, r))
    }

    @Test fun publicPlainHttpEntryWinsWhenFaster() = runBlocking {
        val k = kinds + (cn to "public")
        val got = AuthApi.pickWith(listOf(lan, tail, pubA, cn), k, RouteStats(), 150, 150, fake(mapOf(cn to (30L to true), pubA to (400L to true), lan to (60L to false))))
        assertEquals(cn, got)
    }

    @Test fun tryBasesSkipsNetworkErrorsButNotHttpErrors() {
        val dead = MockWebServer().apply { start() }.let { val u = it.u(); it.shutdown(); u } // 端口已关：连不上
        val ok = server(0)
        val http = OkHttpClient()
        fun get(b: String) = http.newCall(okhttp3.Request.Builder().url("$b/v1/health").build()).execute().use {
            if (!it.isSuccessful) throw AuthException(it.code, "HTTP ${it.code}"); b
        }
        assertEquals(ok.u(), AuthApi.tryBases(listOf(dead, ok.u()), ::get))
        val bad = server(0, ok = false)
        val e = runCatching { AuthApi.tryBases(listOf(bad.u(), ok.u()), ::get) }.exceptionOrNull()
        assertEquals(503, (e as AuthException).status)
        ok.shutdown(); bad.shutdown()
    }
}
