// 「添加设备」的二维码用什么链接、这次生成能怎么连（ui/AddDevice.kt 的 AddDeviceLogic）：
// 二维码要紧凑深链（familiar://join#…），按 Core 回的名册（roster[].kind）说清「同 Wi-Fi 可直连 / 远程已就绪」。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.net.JoinLink
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.Base64

class AddDeviceLogicTest {
    private fun payload(): String {
        val b64 = Base64.getUrlEncoder().withoutPadding()
        val json = """{"v":1,"t":"ppt_${"z".repeat(32)}","r":[{"url":"http://192.168.1.5:18810","kind":"lan"}],""" +
            """"k":"${b64.encodeToString(ByteArray(32) { 7 })}","h":"0123456789abcdef"}"""
        return b64.encodeToString(json.toByteArray())
    }

    private fun deep() = JoinLink.prefix() + payload()
    private fun web() = "https://familiar.example.test/#join=" + payload()
    private fun obj(s: String) = Json.parseToJsonElement(s).jsonObject

    @Test fun compactLinkPrefersDeepLink() {
        assertEquals(deep(), AddDeviceLogic.compactLink(deep(), web()))
        assertEquals(web(), AddDeviceLogic.compactLink(null, web()))          // 没有深链才用网页写法
        assertEquals(web(), AddDeviceLogic.compactLink("", web()))
        assertNull(AddDeviceLogic.compactLink("https://example.com/x", null)) // 两条都不认：不出二维码
        assertNull(AddDeviceLogic.compactLink(null, null))
    }

    @Test fun reachFollowsRosterKinds() {
        assertEquals(AddDeviceLogic.Reach.SameWifi, AddDeviceLogic.reach(listOf("lan"), false))
        assertEquals(AddDeviceLogic.Reach.Remote, AddDeviceLogic.reach(listOf("public"), false))
        assertEquals(AddDeviceLogic.Reach.Remote, AddDeviceLogic.reach(listOf("relay"), false))
        assertEquals(AddDeviceLogic.Reach.Remote, AddDeviceLogic.reach(listOf("tailscale"), false))
        assertEquals(AddDeviceLogic.Reach.Both, AddDeviceLogic.reach(listOf("lan", "public"), false))
        assertEquals(AddDeviceLogic.Reach.LoopbackOnly, AddDeviceLogic.reach(listOf("local"), false))
        assertEquals(AddDeviceLogic.Reach.LoopbackOnly, AddDeviceLogic.reach(listOf("lan"), true)) // Core 明说 loopback_only
        assertEquals(AddDeviceLogic.Reach.None, AddDeviceLogic.reach(emptyList(), false))
    }

    @Test fun reachCopyDiffersPerCase() {
        val ids = AddDeviceLogic.Reach.entries.map { AddDeviceLogic.reachRes(it) }
        assertEquals("每种情况一句话，不能复用同一条文案", ids.size, ids.toSet().size)
        assertNotEquals(R.string.dev_add_reach_same, R.string.dev_add_reach_remote)
        assertNotEquals(R.string.dev_add_reach_both, R.string.dev_add_reach_loopback)
    }

    @Test fun pairParsesLinkExpiryRosterAndLoopback() {
        val r = obj("""{"link":"${deep()}","web_link":"${web()}","expires_in":86400,"roster":[{"url":"http://192.168.1.5:18810","kind":"lan"},{"url":"https://familiar.203-0-113-9.sslip.io:8443","kind":"public"}]}""")
        val p = AddDeviceLogic.pair(r, 1_000L)!!
        assertEquals(deep(), p.link)
        assertEquals(1_000L + 86_400_000L, p.expiresAtMs)
        assertEquals(listOf("lan", "public"), p.kinds)
        assertEquals(AddDeviceLogic.Reach.Both, AddDeviceLogic.reach(p.kinds, p.loopbackOnly))
        assertTrue(!p.loopbackOnly)

        val loop = AddDeviceLogic.pair(obj("""{"link":"${deep()}","expires_in":86400,"loopback_only":true,"roster":[{"kind":"local"}]}"""), 0L)!!
        assertEquals(AddDeviceLogic.Reach.LoopbackOnly, AddDeviceLogic.reach(loop.kinds, loop.loopbackOnly))
    }

    @Test fun pairRejectsWhatCannotBeScanned() {
        assertNull(AddDeviceLogic.pair(obj("""{"link":"https://example.com/x","expires_in":86400}"""), 0L))
        assertNull(AddDeviceLogic.pair(obj("""{"link":"${deep()}"}"""), 0L))       // 没有 expires_in
        assertNull(AddDeviceLogic.pair(obj("""{}"""), 0L))
    }

    /** loopback_only 是布尔，不是「字段在不在」：false（Core 明确说「不只本机」）不能被读成 true，
     *  否则好端端的链接会被说成「这台电脑只监听本机」，把一次能用的加入劝退。 */
    @Test fun loopbackOnlyReadsTheBooleanNotMerePresence() {
        fun r(v: String) = obj("""{"link":"${deep()}","expires_in":86400,$v"roster":[{"kind":"lan"}]}""")

        val off = AddDeviceLogic.pair(r(""""loopback_only":false,"""), 0L)!!
        assertFalse("loopback_only=false 不能判成只回环", off.loopbackOnly)
        assertEquals(AddDeviceLogic.Reach.SameWifi, AddDeviceLogic.reach(off.kinds, off.loopbackOnly))

        val on = AddDeviceLogic.pair(r(""""loopback_only":true,"""), 0L)!!
        assertTrue("loopback_only=true 才是只回环", on.loopbackOnly)
        assertEquals(AddDeviceLogic.Reach.LoopbackOnly, AddDeviceLogic.reach(on.kinds, on.loopbackOnly))

        // 字段根本不带（旧 Core）：不是只回环
        val absent = AddDeviceLogic.pair(r(""), 0L)!!
        assertFalse("没有 loopback_only 时按不限定处理", absent.loopbackOnly)

        // 形状怪（字符串 / null）也不许当成 true
        assertFalse(AddDeviceLogic.pair(r(""""loopback_only":"false","""), 0L)!!.loopbackOnly)
        assertFalse(AddDeviceLogic.pair(r(""""loopback_only":null,"""), 0L)!!.loopbackOnly)
    }

    /** devices.pairing.create 的三个拒绝码各说各的话（都把「只监听本机」「几秒后就好」「出错了」糊成「请重试」等于没说） */
    @Test fun createFailResMapsEachRejection() {
        assertEquals(R.string.dev_add_no_reachable, AddDeviceLogic.createFailRes("no_reachable_entry"))
        assertEquals(R.string.dev_add_relay_connecting, AddDeviceLogic.createFailRes("relay_connecting"))
        assertEquals(R.string.dev_add_relay_unavailable, AddDeviceLogic.createFailRes("relay_unavailable"))
        // P1-3：too_many 不再糊成「请重试」——那句话让重试变成死循环（名额要等 24 小时才回来）
        assertEquals("too_many 有自己的说法", R.string.dev_add_too_many, AddDeviceLogic.createFailRes("too_many"))
        assertNull("其余码用通用文案", AddDeviceLogic.createFailRes("expired"))
        assertNull("没码用通用文案", AddDeviceLogic.createFailRes(null))
        assertNull(AddDeviceLogic.createFailRes(""))
        // 四条文案必须各不相同
        val ids = listOf("no_reachable_entry", "relay_connecting", "relay_unavailable", "too_many")
            .mapNotNull { AddDeviceLogic.createFailRes(it) }
        assertEquals("四种拒绝各一条文案", 4, ids.toSet().size)
        assertNotEquals(R.string.dev_add_failed, AddDeviceLogic.createFailRes("relay_unavailable"))
        assertNotEquals(R.string.dev_add_failed, AddDeviceLogic.createFailRes("too_many"))
    }

    /** 只有「远程通道正在准备」值得自动再来一次：文案说「几秒后自动重试」，代码就得真去重试；
     *  出错 / 没有可达入口 / 其余码再要多少次都是同一个结论。 */
    @Test fun onlyRelayConnectingIsWorthAutoRetrying() {
        assertTrue(AddDeviceLogic.retryableCode(AddDeviceLogic.CODE_RELAY_CONNECTING))
        assertFalse(AddDeviceLogic.retryableCode(AddDeviceLogic.CODE_RELAY_UNAVAILABLE))
        assertFalse(AddDeviceLogic.retryableCode(AddDeviceLogic.CODE_NO_REACHABLE))
        assertFalse(AddDeviceLogic.retryableCode("too_many"))
        assertFalse(AddDeviceLogic.retryableCode(null))
        assertEquals("relay_connecting", AddDeviceLogic.CODE_RELAY_CONNECTING)
        assertEquals("relay_unavailable", AddDeviceLogic.CODE_RELAY_UNAVAILABLE)
        assertEquals("no_reachable_entry", AddDeviceLogic.CODE_NO_REACHABLE)
    }

    /** P2：relay_connecting 的自动重试有预算，用完就得换说法——不能再写「几秒后自动重试」（那时界面已经不动了）。
     *  第 3 次仍是这个码 → 改 dev_add_relay_unavailable，由人点「再试一次」重开一轮。 */
    @Test fun relayAutoRetryHasABudgetAndASayableEnding() {
        assertEquals("自动重试最多两次", 2, AddDeviceLogic.RELAY_AUTO_RETRIES)
        assertTrue("第 1 次仍 relay_connecting：自动再来", AddDeviceLogic.relayRetryAfter(0).autoRetry)
        assertTrue("第 2 次仍 relay_connecting：还能自动再来", AddDeviceLogic.relayRetryAfter(1).autoRetry)
        assertNull("自己还会重试时按码给的那条文案就够", AddDeviceLogic.relayRetryAfter(0).res)
        assertNull(AddDeviceLogic.relayRetryAfter(1).res)

        val done = AddDeviceLogic.relayRetryAfter(AddDeviceLogic.RELAY_AUTO_RETRIES)
        assertFalse("第 3 次仍是 relay_connecting：不再自动重试", done.autoRetry)
        assertEquals("用完改说中继出错（配「再试一次」按钮）", R.string.dev_add_relay_unavailable, done.res)
        assertNotEquals("不能还挂着「几秒后自动重试」", R.string.dev_add_relay_connecting, done.res)
        assertFalse("额度用完之后一直保持用完", AddDeviceLogic.relayRetryAfter(9).autoRetry)
    }

    // ── D9：no_reachable_entry 页内一键开通道（切回「局域网和公网」）后自动重新出码 ──

    @Test fun onlyNoReachableGetsTheOneTapChannel() {
        assertTrue("no_reachable_entry 才有一键开通道", AddDeviceLogic.canOpenChannel(AddDeviceLogic.CODE_NO_REACHABLE))
        // 其余码不靠这个开关解决：中继在准备 / 出错 / 别的一律不给（给了也是白点）
        assertFalse(AddDeviceLogic.canOpenChannel(AddDeviceLogic.CODE_RELAY_CONNECTING))
        assertFalse(AddDeviceLogic.canOpenChannel(AddDeviceLogic.CODE_RELAY_UNAVAILABLE))
        assertFalse(AddDeviceLogic.canOpenChannel("expired"))
        assertFalse(AddDeviceLogic.canOpenChannel(null))
        // 那一下发的是 network.set，参数切回默认的「局域网和公网」（契约 MODES = public / lan）
        val p = AddDeviceLogic.openChannelParams()
        assertEquals("public", p["mode"]?.let { (it as kotlinx.serialization.json.JsonPrimitive).content })
    }

    @Test fun noReachableDialogHasTheButtonAndAutoRefreshes() {
        val s = java.io.File("app/src/main/java/dev/yoli/pam/ui/AddDevice.kt").takeIf { it.exists() }
            ?: java.io.File("src/main/java/dev/yoli/pam/ui/AddDevice.kt")
        val src = s.readText()
        assertTrue("页内直接给按钮（不是让人自己跑设置）", "R.string.dev_add_open_channel" in src)
        assertTrue("点一下走 network.set", "\"network.set\"" in src && "AddDeviceLogic.openChannelParams()" in src)
        assertTrue("成功后自动重新出码", "generation++" in src)
        assertTrue("通道在别处被打开时也自动刷（监听 network.updated）", "network.updated" in src)
        assertTrue("失败要说清（不是静默）", "R.string.dev_add_open_failed" in src)
        // 仍然只在 no_reachable_entry 这一支出现
        assertTrue("按钮挂在 canOpenChannel 分支下", "if (AddDeviceLogic.canOpenChannel(failCode))" in src)
    }

    // ── 复审必修 ────────────────────────────────────────────────────────

    @Test fun loopbackOnlyCountsAsUnreachable() {
        // #5：Core 在默认 public 模式下对纯回环核照签，回 loopback_only:true —— 这张码别的设备一定扫不通，
        // 要和「拒发」同一个处置（一键开通道 + 监听 network.updated 自动重画）
        assertTrue("签发成功但只回环 = 不可达", AddDeviceLogic.unreachable(null, loopbackOnly = true))
        assertTrue("拒发 = 不可达", AddDeviceLogic.unreachable(AddDeviceLogic.CODE_NO_REACHABLE, loopbackOnly = false))
        assertFalse("正常签发 = 可达", AddDeviceLogic.unreachable(null, loopbackOnly = false))
        assertFalse("中继在准备不是这条（它自己会说）", AddDeviceLogic.unreachable(AddDeviceLogic.CODE_RELAY_CONNECTING, loopbackOnly = false))
        val src = java.io.File("app/src/main/java/dev/yoli/pam/ui/AddDevice.kt").takeIf { it.exists() }
            ?: java.io.File("src/main/java/dev/yoli/pam/ui/AddDevice.kt")
        val s = src.readText()
        assertTrue("界面按 unreachable 判定", "AddDeviceLogic.unreachable(failCode, pair?.loopbackOnly == true)" in s)
        assertTrue("只回环那一支不出码、给开通道", "current.loopbackOnly ->" in s)
        assertTrue("同一支给「一键开通道」", "R.string.dev_add_open_channel" in s)
    }

    @Test fun regenerateClearsTheFailCodeAndNetworkRefreshIsDebounced() {
        // #6：failCode 不清 → 首次 no_reachable_entry 之后每次 network.updated 都重新签发（Core 最多 5 个待用令牌），
        // 把有效二维码刷成错误页
        val src = java.io.File("app/src/main/java/dev/yoli/pam/ui/AddDevice.kt").takeIf { it.exists() }
            ?: java.io.File("src/main/java/dev/yoli/pam/ui/AddDevice.kt")
        val s = src.readText()
        // 重生成一开始就清（在 LaunchedEffect(generation) 开头、读 plan 之前）
        val genAt = s.indexOf("LaunchedEffect(generation) {")
        val clearAt = s.indexOf("failCode = null", genAt)
        val callAt = s.indexOf("devices.pairing.create", genAt)
        assertTrue("重生成一开始就清 failCode", clearAt in (genAt + 1) until callAt)
        // 成功也清（P1-3 之后这一段改成先取 val p，再在 if (p != null) 里清）
        val successAt = s.indexOf("failed = p == null")
        assertTrue("签发成功后也清", successAt > 0 && s.indexOf("failCode = null", successAt) > successAt)
        // 去抖：2 s 内只重画一次
        assertTrue("网络事件去抖", "lastNetRefreshAt" in s && "t - lastNetRefreshAt < 2_000L" in s)
        assertTrue("只对 network.updated 反应", "if (e.event != \"network.updated\") return@collect" in s)
    }

    // ── P1-2：纯回环核上「一键开通道」是空操作（D9 真机：点完界面逐像素相同） ──────────

    private fun src(): String = (java.io.File("app/src/main/java/dev/yoli/pam/ui/AddDevice.kt").takeIf { it.exists() }
        ?: java.io.File("src/main/java/dev/yoli/pam/ui/AddDevice.kt")).readText()

    /** 开通道之后要不要再签一张：名册没变 / 还是只有回环 → 不签（那只是白占一个 24 小时的待用码）。 */
    @Test fun resignOnlyWhenTheRosterReallyChanged() {
        // 名册没变 → false
        assertFalse("只回环到只回环", AddDeviceLogic.shouldResignAfterOpenChannel(listOf("local"), listOf("local")))
        assertFalse("局域网到同一份局域网", AddDeviceLogic.shouldResignAfterOpenChannel(listOf("lan"), listOf("lan")))
        assertFalse("空到空", AddDeviceLogic.shouldResignAfterOpenChannel(emptyList(), emptyList()))
        // 新增了非回环入口 → true（这时才真该重签出码）
        assertTrue("空到局域网", AddDeviceLogic.shouldResignAfterOpenChannel(emptyList(), listOf("lan")))
        assertTrue("只回环到局域网", AddDeviceLogic.shouldResignAfterOpenChannel(listOf("local"), listOf("lan")))
        assertTrue("只回环到公网", AddDeviceLogic.shouldResignAfterOpenChannel(listOf("local"), listOf("public")))
        assertTrue("只回环到中继", AddDeviceLogic.shouldResignAfterOpenChannel(listOf("local"), listOf("relay")))
        // 从空 / 只有回环到仍然只有回环 → false
        assertFalse("空到回环", AddDeviceLogic.shouldResignAfterOpenChannel(emptyList(), listOf("local")))
        assertFalse("回环到空", AddDeviceLogic.shouldResignAfterOpenChannel(listOf("local"), emptyList()))
        assertFalse("不认识的入口不算可达", AddDeviceLogic.shouldResignAfterOpenChannel(emptyList(), listOf("weird")))
        // 名册里的 kind 大小写 / 空白不该影响判断
        assertFalse("本地大写在一样是回环", AddDeviceLogic.shouldResignAfterOpenChannel(listOf("local"), listOf(" LOCAL ")))
    }

    /** 点之前就能看出「这个开关改不了任何东西」：本来就是「局域网和公网」，名册还是空 / 只剩回环。 */
    @Test fun openingTheChannelIsPointlessWhenItIsAlreadyPublic() {
        assertTrue("public + 只回环", AddDeviceLogic.openChannelPointless("public", listOf("local"), false))
        assertTrue("public + 空名册", AddDeviceLogic.openChannelPointless("public", emptyList(), false))
        assertTrue("Core 明说 loopback_only", AddDeviceLogic.openChannelPointless("public", listOf("lan"), true))
        assertTrue("大小写 / 空白也认", AddDeviceLogic.openChannelPointless(" PUBLIC ", listOf("local"), false))
        assertFalse("还是 lan：切回 public 真能改到（A2 那一支）", AddDeviceLogic.openChannelPointless("lan", listOf("local"), false))
        assertFalse("mode 不知道就不说死（照旧让它点，名册变没变另判）", AddDeviceLogic.openChannelPointless(null, listOf("local"), false))
        assertFalse("名册里有局域网入口就不是这条路", AddDeviceLogic.openChannelPointless("public", listOf("lan"), false))
        assertFalse("名册里有中继入口也不是", AddDeviceLogic.openChannelPointless("public", listOf("relay"), false))
    }

    /** hasNonLoopback：只有 local 一条 / 空 / 明说 loopback_only 都不算「别的设备连得上」。 */
    @Test fun nonLoopbackMeansSomebodyElseCanReachIt() {
        assertTrue(AddDeviceLogic.hasNonLoopback(listOf("lan"), false))
        assertTrue(AddDeviceLogic.hasNonLoopback(listOf("local", "public"), false))
        assertFalse(AddDeviceLogic.hasNonLoopback(listOf("local"), false))
        assertFalse(AddDeviceLogic.hasNonLoopback(emptyList(), false))
        assertFalse("Core 明说只回环", AddDeviceLogic.hasNonLoopback(listOf("lan"), true))
        assertFalse(AddDeviceLogic.hasNonLoopback(listOf(""), false))
    }

    /** 界面：开之前先只读地问一眼联网方式，白开就不再签；两支共用同一个动作，只留一份 network.set。 */
    @Test fun dialogLooksBeforeItSignsAgain() {
        val s = src()
        assertTrue("开之前先读联网方式（只读，不占名额）", "\"network.get\"" in s)
        assertTrue("按纯逻辑判它会不会白开", "AddDeviceLogic.openChannelPointless(modeBefore, beforeKinds, loopbackOnly)" in s)
        assertTrue("白开时给结论 + 下一步", "R.string.dev_add_open_stuck" in s)
        assertTrue("开完回来比名册", "AddDeviceLogic.shouldResignAfterOpenChannel(before, pair?.kinds ?: emptyList())" in s)
        assertTrue("没变就不再自动重签（结论挂在 openStuck 上）", "openStuck = true" in s)
        assertEquals("network.set 只在一个地方发（以前两支各抄一份）", 1, Regex("\"network.set\"").findAll(s).count())
        assertEquals("开通道动作只有一处定义", 1, Regex("fun openChannel\\(\\)").findAll(s).count())
        assertEquals("三支共用同一个收尾（只留一份）", 3, Regex("channelAction\\(\\)").findAll(s).count())
        assertTrue("收尾是一份 lambda", "val channelAction: @Composable () -> Unit" in s)
        // 自己这次 network.set 引起的 network.updated 要吃掉，否则 2 s 内还会再签一张（D9 见过 63 ms 内两张）
        val fn = s.substringAfter("fun openChannel()").substringBefore("@Composable")
        assertTrue("吞掉自己引起的网络事件", "lastNetRefreshAt = System.currentTimeMillis()" in fn)
    }

    // ── P1-3：too_many 死路 + 开面板就签一张 ────────────────────────────

    /** too_many 有自己的说法，而且「重新生成」不再无限重试（名额 24 小时才回来，点多少次都是同一个错）。 */
    @Test fun tooManySaysWhatHappenedAndStopsRetrying() {
        assertEquals("too_many", AddDeviceLogic.CODE_TOO_MANY)
        assertEquals(R.string.dev_add_too_many, AddDeviceLogic.createFailRes(AddDeviceLogic.CODE_TOO_MANY))
        assertNotEquals("不能糊成通用文案", R.string.dev_add_failed, AddDeviceLogic.createFailRes(AddDeviceLogic.CODE_TOO_MANY))
        assertTrue("重新生成置灰", AddDeviceLogic.regenerateBlocked(AddDeviceLogic.CODE_TOO_MANY))
        assertFalse("别的码照旧可点", AddDeviceLogic.regenerateBlocked(AddDeviceLogic.CODE_NO_REACHABLE))
        assertFalse(AddDeviceLogic.regenerateBlocked(AddDeviceLogic.CODE_RELAY_CONNECTING))
        assertFalse("没码也照旧可点", AddDeviceLogic.regenerateBlocked(null))
        assertFalse("别指望自动重试能好", AddDeviceLogic.retryableCode(AddDeviceLogic.CODE_TOO_MANY))
        assertFalse("too_many 不是「没有入口」，不给一键开通道", AddDeviceLogic.canOpenChannel(AddDeviceLogic.CODE_TOO_MANY))
        val button = src().substringAfter("dismissButton = {")
        assertTrue("按钮按纯逻辑置灰", "AddDeviceLogic.regenerateBlocked(failCode)" in button)
        assertTrue("仍然刷新中不可点", "enabled = !loading" in button)
    }

    /** 面板打开时先复用手上那条（Core 只留 5 条待用码，每开一次面板签一张就是 P1-3 的死路）。 */
    @Test fun anUnusedPairingIsReusedInsteadOfBurningAnotherSlot() {
        val now = 1_000_000L
        val good = AddDeviceLogic.Pair(deep(), now + 86_400_000L, listOf("lan"), false)
        assertEquals("没过期 + 有非回环入口 → 复用", good, AddDeviceLogic.reusable(good, now))
        assertNull("过期了不复用", AddDeviceLogic.reusable(good.copy(expiresAtMs = now - 1), now))
        assertNull("快过期（发给对方也来不及）不复用",
            AddDeviceLogic.reusable(good.copy(expiresAtMs = now + InstallHintLogic.REUSE_MIN_LEFT_MS - 1), now))
        assertEquals("还剩够久就复用",
            good.copy(expiresAtMs = now + InstallHintLogic.REUSE_MIN_LEFT_MS),
            AddDeviceLogic.reusable(good.copy(expiresAtMs = now + InstallHintLogic.REUSE_MIN_LEFT_MS), now))
        assertNull("只有回环不复用：那张别的设备本来就扫不通",
            AddDeviceLogic.reusable(good.copy(kinds = listOf("local"), loopbackOnly = true), now))
        assertNull("kinds 只剩 local 也不复用",
            AddDeviceLogic.reusable(good.copy(kinds = listOf("local"), loopbackOnly = false), now))
        assertNull("空名册不复用", AddDeviceLogic.reusable(good.copy(kinds = emptyList()), now))
        assertNull("没有缓存", AddDeviceLogic.reusable(null, now))
        // 中继还在准备的那条也算「有非回环入口」：复用它能省一个名额，扫了会自己等中继
        assertEquals("中继那一条照样复用",
            good.copy(kinds = listOf("relay"), relayReady = false),
            AddDeviceLogic.reusable(good.copy(kinds = listOf("relay"), relayReady = false), now))
    }

    /** 复用真的接在「面板打开」这一刻（人点「重新生成」必须签新的一张），而且按 hostId 隔开。 */
    @Test fun theSheetReusesOnlyOnOpenAndOnlyForThisHost() {
        val s = src()
        assertTrue("打开面板（generation == 0）先看缓存", "if (generation == 0) PairCache.peek(host, System.currentTimeMillis())" in s)
        assertTrue("签出来就存起来", "PairCache.put(host, p)" in s)
        assertTrue("换一台 Familiar 不认上一条", "g.store.session()?.hostId" in s)
        // 复用时不再签发：这一段必须早于 devices.pairing.create
        val genAt = s.indexOf("LaunchedEffect(generation) {")
        val peekAt = s.indexOf("PairCache.peek", genAt)
        val callAt = s.indexOf("devices.pairing.create", genAt)
        assertTrue("先复用再看要不要签发", peekAt in (genAt + 1) until callAt)
    }

    /** 只有回环的那句结论要记住（D9 的死路就是「每开一次面板签一张 24 h 的码」，第 6 次 too_many），
     *  但网络真变了就得作废 —— 否则插上网线再打开面板还是那句旧结论。 */
    @Test fun loopbackConclusionIsRememberedButDroppedOnNetworkChange() {
        val now = 5_000_000L
        assertFalse("没记过就不信", AddDeviceLogic.loopbackMemoFresh(0L, now))
        assertTrue("刚记下就信", AddDeviceLogic.loopbackMemoFresh(now, now))
        assertTrue("窗口内还信", AddDeviceLogic.loopbackMemoFresh(now - AddDeviceLogic.LOOPBACK_MEMO_MS + 1, now))
        assertFalse("过了窗口就不信（可能早插上网线了）", AddDeviceLogic.loopbackMemoFresh(now - AddDeviceLogic.LOOPBACK_MEMO_MS, now))
        assertFalse("时间倒着来的也别信", AddDeviceLogic.loopbackMemoFresh(now + 1_000L, now))
        assertEquals("记多久", 10 * 60_000L, AddDeviceLogic.LOOPBACK_MEMO_MS)

        val s = src()
        assertTrue("打开面板先看这句结论", "PairCache.stuckOnLoopback(host, System.currentTimeMillis())" in s)
        // 这条捷径必须早于 devices.pairing.create（不然还是签了一张才发现只有回环）
        val genAt = s.indexOf("LaunchedEffect(generation) {")
        val memoAt = s.indexOf("PairCache.stuckOnLoopback", genAt)
        assertTrue("先看结论再决定签不签", memoAt in (genAt + 1) until s.indexOf("devices.pairing.create", genAt))
        assertTrue("签出来只有回环就记下", "PairCache.noteLoopback(host)" in s)
        assertTrue("有非回环入口才进复用缓存", "if (AddDeviceLogic.hasNonLoopback(p.kinds, p.loopbackOnly))" in s)
        assertTrue("网络变了就作废", "PairCache.networkChanged()" in s)
        // 记住的那一句要在「已过期，请重新生成」前面（不然复用一命中就显示成过期，人还是会去点重新生成）
        val stuckBranch = s.indexOf("stuck && (current == null || current.loopbackOnly) -> channelAction()")
        assertTrue("结论分支排在「已过期」前面", stuckBranch in 0 until s.indexOf("current == null -> Text(tr(R.string.dev_add_expired)"))
        // 不出码的那几支不许再挂着「点「扫码」扫这个二维码」（D9 P1-1 的同一类自相矛盾）
        assertTrue("引导句只真会出码时才说", "if (loading || (current != null && !current.loopbackOnly && !stuck))" in s)
    }

    /** 新文案两边都要有（中文 + 英文渠道目录），且不许出现内部词。 */
    @Test fun newCopyExistsInBothLocales() {
        fun xml(rel: String): String =
            (java.io.File("app/$rel").takeIf { it.exists() } ?: java.io.File(rel)).readText()
        fun value(s: String, key: String): String? =
            Regex("<string name=\"$key\"[^>]*>(.*?)</string>", RegexOption.DOT_MATCHES_ALL).find(s)?.groupValues?.get(1)

        val cn = xml("src/main/res/values/strings_first_open.xml")
        val en = xml("src/global/res/values/strings_first_open.xml")
        for (key in listOf("dev_add_open_stuck", "dev_add_too_many")) {
            val c = value(cn, key)
            val e = value(en, key)
            assertTrue("$key 在中文资源里", c != null && c.isNotBlank())
            assertTrue("$key 在英文渠道资源里", e != null && e.isNotBlank())
            for (bad in listOf("loopback_only", "no_reachable_entry", "too_many", "roster", "network.set", "devices.pairing")) {
                assertFalse("$key 不露内部词 $bad（中文）", c!!.contains(bad))
                assertFalse("$key 不露内部词 $bad（英文）", e!!.contains(bad))
            }
        }
        // 结论那句要同时给出两条下一步：局域网（Wi-Fi / 网线）与远程
        assertTrue("中文结论带局域网下一步", listOf("Wi-Fi", "网线").all { it in value(cn, "dev_add_open_stuck")!! })
        assertTrue("中文结论带远程下一步", "在外面也能连回电脑" in value(cn, "dev_add_open_stuck")!!)
        // too_many 要说清名额上限（5 条 / 24 小时）和去哪撤销
        val too = value(cn, "dev_add_too_many")!!
        assertTrue("说清上限", "5" in too && "24" in too)
        assertTrue("说清去哪撤销", "设置" in too && "设备" in too)
    }
}
