// 连不上时的回落与诊断（net/ConnIssue.kt、ui/ConnIssueUi.kt）。来由：2026-11-11 真机，会话里只剩一台已不存在的 Core 的地址，
// App 只探这些地址、一直「正在重试」，填过的入口没人试，也说不出试了哪些线路。
// 覆盖：会话地址通就不碰自选入口；全不通回落自选入口；都不通给出每条线路的原因；探测把原因记下来；Core 拒绝不算「连不上」；两渠道文案齐。
package dev.yoli.pam.net

import dev.yoli.pam.R
import dev.yoli.pam.ui.connIssueSkipped
import dev.yoli.pam.ui.connIssueTried
import dev.yoli.pam.ui.connRejected
import dev.yoli.pam.ui.routeAddress
import dev.yoli.pam.ui.routeKindRes
import dev.yoli.pam.ui.routeReasonRes
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.io.File

class ConnIssueTest {
    private val dead = "http://127.0.0.1:18955"            // 会话里那台已经不在的 Core
    private val lan = "http://192.168.1.20:18810"
    private val custom = "https://core.example.org:8443"   // 用户自己填的入口
    @Before fun fresh() { AuthApi.stats.clear(); AuthApi.probeFail.clear() }

    private fun picker(alive: Set<String>, seen: MutableList<List<String>> = mutableListOf()): suspend (List<String>) -> String? =
        { c -> seen += c; c.firstOrNull { it in alive } }

    @Test fun sessionRouteAliveNeverTouchesCustomEntry() = runBlocking {
        val seen = mutableListOf<List<String>>()
        val r = reachWith(listOf(dead, lan), listOf(custom), picker(setOf(lan, custom), seen), { null })
        assertEquals(Reach.Hit(lan, fallback = false), r)
        assertEquals(listOf(listOf(dead, lan)), seen) // 自选入口可能是另一台 Core：会话自己的地址通就不去探它
    }

    @Test fun allSessionRoutesDeadFallsBackToCustomEntry() = runBlocking {
        val seen = mutableListOf<List<String>>()
        val r = reachWith(listOf(dead), listOf(dead, custom), picker(setOf(custom), seen), { null })
        assertEquals(Reach.Hit(custom, fallback = true), r)
        assertEquals(listOf(listOf(dead), listOf(custom)), seen) // 第二段只探会话里没有的那些
    }

    @Test fun nothingReachableListsEveryRouteWithItsReason() = runBlocking {
        val why = mapOf(dead to RouteDiag.REFUSED, custom to RouteDiag.http(502))
        val r = reachWith(listOf(dead, lan), listOf(custom), picker(emptySet()), { why[it] }) as Reach.Miss
        assertEquals(listOf(
            RouteTry(dead, "local", RouteDiag.REFUSED),
            RouteTry(lan, "lan", RouteDiag.UNREACHABLE), // 没记到原因的按「网络不通」
            RouteTry(custom, "public", "http_502"),
        ), r.tried)
    }

    @Test fun noCustomEntryStillReportsSessionRoutes() = runBlocking {
        val r = reachWith(listOf(dead), emptyList(), picker(emptySet()), { RouteDiag.TIMEOUT }) as Reach.Miss
        assertEquals(listOf(RouteTry(dead, "local", RouteDiag.TIMEOUT)), r.tried)
        assertEquals(Reach.Miss(emptyList()), reachWith(emptyList(), emptyList(), picker(emptySet()), { null }))
    }

    @Test fun reasonCodes() {
        assertEquals(RouteDiag.TIMEOUT, RouteDiag.reasonOf(java.net.SocketTimeoutException("timeout")))
        assertEquals(RouteDiag.TIMEOUT, RouteDiag.reasonOf(java.io.InterruptedIOException("timeout"))) // OkHttp callTimeout
        assertEquals(RouteDiag.REFUSED, RouteDiag.reasonOf(java.net.ConnectException("Failed to connect to /127.0.0.1:18955")))
        assertEquals(RouteDiag.REFUSED, RouteDiag.reasonOf(java.net.NoRouteToHostException()))
        assertEquals(RouteDiag.DNS, RouteDiag.reasonOf(java.net.UnknownHostException("core.example.org")))
        assertEquals(RouteDiag.TLS, RouteDiag.reasonOf(javax.net.ssl.SSLHandshakeException("bad cert")))
        assertEquals(RouteDiag.UNREACHABLE, RouteDiag.reasonOf(java.io.IOException("reset")))
    }

    /**
     * 「Core 只允许局域网（lan_only）」和「明文被本地策略拒」都不是「网络不通」。
     * 以前两者都落成 UNREACHABLE：界面说「网络不通」，用户以为线路坏了；EntryRace.blindPick 还只收 TIMEOUT / UNREACHABLE，
     * 于是把一条「按策略没试 / 不许带凭据」的入口拿去盲连，白等一次握手。
     */
    @Test fun lanOnlyAndPlainRefusedAreNotUnreachable() {
        val tried = listOf(RouteTry(lan, "lan", RouteDiag.TIMEOUT))
        // 直接走生产派生：跳过项只进 lanOnlySkipped，tried 只有实际尝试；重复 / 已尝试的不重复列进跳过。
        val issue = RoutePolicy.issue(tried, listOf(custom, lan, "$custom/"))
        assertEquals("按策略跳过的公网入口单独记，不许混进 tried 冒充「探过不通」", listOf(custom), issue.lanOnlySkipped)
        assertEquals(tried, issue.tried)
        assertEquals(tried, connIssueTried(issue))
        assertEquals(listOf(custom), connIssueSkipped(issue))
        assertFalse("跳过项绝不能出现在实际尝试列表里", issue.tried.any { it.url == custom })
        assertFalse("lan_only 不是「被拒」：不许跳重新登录", connRejected(ConnState.Waiting(4, 8000, "x"), issue))

        // 明文公网被本地策略拦下（LanOnly.Refused）：归 refused ——「不在这个网络里」；不是 unreachable
        val refused = LanOnly.Refused("8.8.8.8")
        assertEquals(RouteDiag.REFUSED, RouteDiag.reasonOf(refused))
        assertNotEquals(RouteDiag.UNREACHABLE, RouteDiag.reasonOf(refused))
        assertNull("有结论的失败不许进盲连池", EntryRace.blindPick(
            listOf(RouteTry("http://8.8.8.8:18810", "public", RouteDiag.reasonOf(refused))), RouteStats(), 0))
    }

    @Test fun labelsHideSchemeAndRelayHostId() {
        assertEquals("192.168.1.20:18810", RouteDiag.label("http://192.168.1.20:18810/"))
        assertEquals("core.example.org:8443", RouteDiag.label("wss://core.example.org:8443"))
        assertEquals("relay.example.net", RouteDiag.label("https://relay.example.net/h/abcdefghijklmnop"))
    }

    @Test fun visibleRouteLabelsExcludePathsAndLoopbackAddresses() {
        assertEquals("Familiar", routeAddress(dead))
        assertEquals("Familiar", routeAddress("http://[::1]:18810/v1/health"))
        assertEquals("relay.example.net", routeAddress("https://relay.example.net/h/abcdefghijklmnop"))
        assertEquals("core.example.org:8443", routeAddress("$custom/path?query=value#part"))
    }

    @Test fun reasonAndKindTexts() {
        assertEquals(R.string.ci_r_timeout, routeReasonRes(RouteDiag.TIMEOUT))
        assertEquals(R.string.ci_r_refused, routeReasonRes(RouteDiag.REFUSED))
        assertEquals(R.string.ci_r_dns, routeReasonRes(RouteDiag.DNS))
        assertEquals(R.string.ci_r_tls, routeReasonRes(RouteDiag.TLS))
        assertEquals(R.string.ci_r_standby, routeReasonRes(RouteDiag.STANDBY))
        assertEquals(R.string.ci_r_http, routeReasonRes(RouteDiag.http(502)))
        assertEquals(R.string.ci_r_unreachable, routeReasonRes("something-new"))
        assertEquals(R.string.ci_kind_lan, routeKindRes("lan"))
        assertEquals(R.string.ci_kind_relay, routeKindRes("relay"))
        assertEquals(R.string.ci_kind_public, routeKindRes(null))
    }

    /** Core 明确拒绝（停在 AuthFailed，或记下了被拒原因）界面走「需要重新登录」；线路不通、还在连都不算 */
    @Test fun rejectedIsNotUnreachable() {
        assertTrue(connRejected(ConnState.AuthFailed("unauthorized"), null))
        assertTrue(connRejected(ConnState.Waiting(4, 8000, "x"), ConnIssue.Rejected(ConnIssue.Rejected.Cause.CORE_CHANGED)))
        assertTrue(connRejected(ConnState.Connecting(0), ConnIssue.Rejected(ConnIssue.Rejected.Cause.TOKEN)))
        assertFalse(connRejected(ConnState.Waiting(4, 8000, "局域网和公网地址都连不上"), ConnIssue.Unreachable(emptyList())))
        assertFalse(connRejected(ConnState.Connecting(2), null))
    }

    /** 真探测：503 记成 http_503、端口没人听记成 refused、探通后把旧原因清掉 */
    @Test fun probeRecordsWhyARouteFailed() = runBlocking {
        val api = AuthApi(OkHttpClient())
        val down = MockWebServer().apply { enqueue(MockResponse().setResponseCode(503).setBody("{}")); start() }
        val downUrl = down.url("/").toString().trimEnd('/')
        val closed = MockWebServer().apply { start() }.let { s -> s.url("/").toString().trimEnd('/').also { s.shutdown() } }
        assertNull(api.pick(listOf(downUrl, closed)))
        assertEquals("http_503", AuthApi.probeReason(downUrl))
        assertEquals(RouteDiag.REFUSED, AuthApi.probeReason(closed))
        AuthApi.stats.clear()
        down.enqueue(MockResponse().setBody("""{"ok":true}"""))
        assertEquals(downUrl, api.pick(listOf(downUrl)))
        assertNull(AuthApi.probeReason(downUrl))
        down.enqueue(MockResponse().setBody("""{"ok":true,"role":"standby"}""")) // 备核：有回应但不接会话
        AuthApi.stats.clear()
        assertNull(api.pick(listOf(downUrl)))
        assertEquals(RouteDiag.STANDBY, AuthApi.probeReason(downUrl))
        down.shutdown()
    }

    /** 新文案 cn（main/res）和 global（global/res）两边都有、占位符一致 */
    @Test fun stringsExistInBothChannels() {
        fun load(dir: String): Map<String, String> {
            val f = File(dir).takeIf { it.isFile } ?: File("app/$dir")
            return Regex("""<string name="([^"]+)"[^>]*>(.*?)</string>""", RegexOption.DOT_MATCHES_ALL).findAll(f.readText())
                .associate { it.groupValues[1] to it.groupValues[2] }
        }
        fun ph(s: String) = Regex("""%\d+\$[sd]""").findAll(s).map { it.value }.sorted().toList()
        val cn = load("src/main/res/values/strings_conn_issue.xml")
        val en = load("src/global/res/values/strings_conn_issue.xml")
        assertTrue("没有读到连接诊断文案", cn.isNotEmpty())
        assertEquals(cn.keys, en.keys)
        for (copy in listOf(cn, en)) {
            val reason = copy.getValue("ci_r_http")
            assertFalse(reason.contains("HTTP") || reason.contains("%"))
        }
        for ((k, v) in cn) { assertTrue(k, v.isNotBlank() && en[k]!!.isNotBlank()); assertEquals(k, ph(v), ph(en[k]!!)) }
    }
}
