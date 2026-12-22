// 扫码加入链接解析（net/JoinLink.kt）：和 Core auth.pairing_link() 同一格式
package dev.yoli.pam

import dev.yoli.pam.net.JoinLink
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.util.Base64

class JoinLinkTest {
    private val pub = Base64.getUrlEncoder().withoutPadding().encodeToString(ByteArray(32) { it.toByte() })
    private fun link(json: String) = JoinLink.prefix() + Base64.getUrlEncoder().withoutPadding().encodeToString(json.toByteArray())
    private val good = link("""{"v":1,"t":"ppt_abc","r":[{"url":"wss://relay.example/c/h1","kind":"relay"},{"url":"https://192.168.1.2:8765","kind":"lan"}],"k":"$pub","h":"h1"}""")

    @Test fun parsesValidLink() {
        val j = JoinLink.parse(good)!!
        assertEquals("ppt_abc", j.token)
        assertEquals("h1", j.hostId)
        assertEquals(pub, j.corePub)
        assertEquals(2, j.roster.size)
        assertEquals("relay", j.kinds[j.urls[0]])
    }

    @Test fun deepLinkOnlyBeforeLoginOrAfterRemoval() {
        assertEquals(true, JoinLink.deepLinkAllowed(hasSession = false, removed = false))
        assertEquals(false, JoinLink.deepLinkAllowed(hasSession = true, removed = false))
        assertEquals(true, JoinLink.deepLinkAllowed(hasSession = true, removed = true))
    }

    @Test fun deepLinkActionCoversLoggedOutAndLoggedIn() {
        // 未登录：合法链接进加入流程（不能被「已经在用」吞掉），不合法的提示链接不对
        assertEquals(JoinLink.DeepLink.Join, JoinLink.deepLinkAction(hasSession = false, removed = false, link = good))
        assertEquals(JoinLink.DeepLink.BadLink, JoinLink.deepLinkAction(hasSession = false, removed = false, link = "familiar://join#invalid"))
        assertEquals(JoinLink.DeepLink.BadLink, JoinLink.deepLinkAction(hasSession = false, removed = false, link = null))
        // 已登录：不动会话，只提示「这台设备已经在用 Familiar 了」（链接对不对都一样）
        assertEquals(JoinLink.DeepLink.AlreadyIn, JoinLink.deepLinkAction(hasSession = true, removed = false, link = good))
        assertEquals(JoinLink.DeepLink.AlreadyIn, JoinLink.deepLinkAction(hasSession = true, removed = false, link = "familiar://join#invalid"))
        // 已登录但被移除：可以重新加入
        assertEquals(JoinLink.DeepLink.Join, JoinLink.deepLinkAction(hasSession = true, removed = true, link = good))
    }

    @Test fun firstOpenFlipsToJoinPageWhenAJoinIsRunningOrFailed() {
        val choose = true
        assertEquals(false, JoinLink.opensJoinPage(dev.yoli.pam.net.JoinProgress.Idle, null, choose))
        assertEquals(true, JoinLink.opensJoinPage(dev.yoli.pam.net.JoinProgress.Connecting, null, choose))
        assertEquals(true, JoinLink.opensJoinPage(dev.yoli.pam.net.JoinProgress.Unreachable, null, choose))
        assertEquals(true, JoinLink.opensJoinPage(dev.yoli.pam.net.JoinProgress.Idle, "这不是 Familiar 的加入链接。", choose))
        // 人已经在别的子页上（填入口 / 装服务器）时不抢页面
        assertEquals(false, JoinLink.opensJoinPage(dev.yoli.pam.net.JoinProgress.Connecting, null, onChoose = false))
    }

    /** 网页写法 `<https_entry>#join=<b64u>`（Core 的 web_link，H5 / 浏览器打开）：载荷与深链完全一样，粘贴 / 扫码都认 */
    @Test fun parsesWebJoinLinkToo() {
        val payload = Base64.getUrlEncoder().withoutPadding().encodeToString("""{"v":1,"t":"ppt_web","r":[{"url":"https://relay.example/h/h1","kind":"relay"}],"k":"$pub","h":"h1"}""".toByteArray())
        val web = "https://relay.example/h/h1#join=$payload"
        assertEquals("ppt_web", JoinLink.parse(web)!!.token)
        assertEquals(web, JoinLink.find("电脑给的：$web"))
        assertTrue(JoinLink.looksLikeJoinLink(web))
        assertEquals(JoinLink.DeepLink.Join, JoinLink.deepLinkAction(hasSession = false, removed = false, link = web))
        assertNull("`#join=` 后面载荷坏了照样不认", JoinLink.parse("https://relay.example/h/h1#join=!!!"))
        assertNull("普通网页锚点不算加入链接", JoinLink.parse("https://relay.example/h/h1#top"))
    }

    @Test fun findsLinkInsideMessage() {
        assertEquals(good, JoinLink.find("电脑上复制的：$good 点开就行"))
        assertNull(JoinLink.find("没有链接"))
        assertNull(JoinLink.find(null))
    }

    @Test fun rejectsBadLinks() {
        assertNull(JoinLink.parse("https://familiar.yoliyoli.uk/s#FAMILIAR-1"))
        assertNull(JoinLink.parse(JoinLink.prefix() + "!!!"))
        assertNull(JoinLink.parse(link("""{"v":2,"t":"x","r":[{"url":"https://a","kind":"lan"}],"k":"$pub","h":"h"}""")))
        assertNull(JoinLink.parse(link("""{"v":1,"r":[{"url":"https://a","kind":"lan"}],"k":"$pub","h":"h"}""")))
        assertNull(JoinLink.parse(link("""{"v":1,"t":"x","r":[],"k":"$pub","h":"h"}""")))
        assertNull(JoinLink.parse(link("""{"v":1,"t":"x","r":[{"url":"https://a","kind":"lan"}],"k":"c2hvcnQ","h":"h"}""")))
    }

    // ---- 深链 scheme 由变体决定（ops/variants.json → BuildConfig.URL_SCHEME）：每个变体只认自己的，互不抢 ----
    /** 把 good 换成另一个 scheme 的同一份载荷（生成侧不写死 scheme：当前档从 BuildConfig 来，历史别名从身份表来，只在断言里点名） */
    private fun linkWith(scheme: String) = good.replaceFirst(JoinLink.prefix(), "$scheme://join#")

    @Test fun govOnlyAcceptsItsOwnScheme() {
        val gov = linkWith("familiar-gov")
        assertEquals("ppt_abc", JoinLink.parse(gov, "familiar-gov")!!.token)
        assertEquals(gov, JoinLink.find("粘贴：$gov 点开", "familiar-gov"))
        assertNull(JoinLink.parse(good, "familiar-gov")) // 治理版不认日常版的 familiar://
        assertNull(JoinLink.find(good, "familiar-gov"))
        assertEquals(JoinLink.DeepLink.Join, JoinLink.deepLinkAction(false, false, gov, "familiar-gov"))
        assertEquals(JoinLink.DeepLink.BadLink, JoinLink.deepLinkAction(false, false, good, "familiar-gov"))
    }

    @Test fun dailyOnlyAcceptsFamiliarNotGov() {
        val gov = linkWith("familiar-gov")
        assertEquals("ppt_abc", JoinLink.parse(good, "familiar")!!.token)
        assertNull(JoinLink.parse(gov, "familiar")) // 日常版不认 familiar-gov://
        assertNull(JoinLink.find(gov, "familiar"))
        assertEquals(JoinLink.DeepLink.BadLink, JoinLink.deepLinkAction(false, false, gov, "familiar"))
    }

    @Test fun schemeMustNotBeASuffixOfAnotherWord() {
        assertNull(JoinLink.find("x" + good, "familiar")) // xfamiliar://join# 不是 familiar://join#
    }

    @Test fun defaultSchemeComesFromTheProfileAndNoFlavorStealsAnother() {
        // 单测只跑 cn：默认 scheme 必须等于配置档里 open 档的 url_scheme（gradle 从 profiles/*.toml 注入，ops/variants.json 只剩版本表）
        assertEquals(BuildConfig.URL_SCHEME, JoinLink.SCHEME)
        fun schemeOf(profile: String): String {
            val t = java.io.File("../../profiles/$profile.toml").readText()
            return Regex("""(?m)^\s*url_scheme\s*=\s*"([^"]+)"""").find(t)!!.groupValues[1]
        }
        assertEquals(schemeOf("open"), JoinLink.SCHEME)
        // 四个档各自认自己的 scheme，互不抢：都不为空、两两不同、谁也不等于别人的后缀（防 xfamiliar:// 吃掉 familiar://）
        val schemes = mapOf("open" to schemeOf("open"), "official-cn" to schemeOf("official-cn"),
                            "official-global" to schemeOf("official-global"), "internal" to schemeOf("internal"))
        assertEquals("各档 scheme 必须互不相同：$schemes", schemes.values.toSet().size, schemes.values.size)
        for ((a, x) in schemes) for ((b, y) in schemes) if (a != b) assertFalse("$b 的 $y 以 $a 的 $x 结尾，会抢深链", y.endsWith(x))
    }

    // ---- 历史 scheme 别名（P1-2）：唯一真源 core/src/pam/data/pre_rename_identity.json 的 profile_url_schemes，
    //      gradle 按档注入 BuildConfig.LEGACY_URL_SCHEMES + 清单的 legacyUrlScheme。测试里同样不写旧 scheme 字面量，只读那张表。 ----
    private fun legacyFromTable(profile: String): List<String> {
        val o = Json.parseToJsonElement(java.io.File("../../core/src/pam/data/pre_rename_identity.json").readText()) as JsonObject
        val table = o["profile_url_schemes"] as? JsonObject ?: return emptyList()
        return (table[profile] as? JsonArray)?.map { it.jsonPrimitive.content } ?: emptyList()
    }

    @Test fun injectedLegacySchemesComeFromTheIdentityTable() {
        // 单测默认档是 open（同 defaultSchemeComesFromTheProfileAndNoFlavorStealsAnother）：注入值必须逐字等于表里 open 那一份
        val expected = legacyFromTable("open")
        assertEquals("BuildConfig.LEGACY_URL_SCHEMES 应与身份表 profile_url_schemes.open 一致", expected.joinToString(","), BuildConfig.LEGACY_URL_SCHEMES)
        assertEquals("注入值要过 scheme 形状过滤后原样进 LEGACY_SCHEMES", expected, JoinLink.LEGACY_SCHEMES)
    }

    @Test fun legacySchemeLinksAreFoundAndParsed() {
        val legacy = legacyFromTable("open")
        assumeTrue("core/src/pam/data/pre_rename_identity.json 还没有 profile_url_schemes.open（gate-cleanup 在加），本用例暂无输入", legacy.isNotEmpty())
        for (s in legacy) {
            assertTrue("$s 没进 ACCEPTED_SCHEMES（注入没接上）", JoinLink.ACCEPTED_SCHEMES.contains(s))
            val l = linkWith(s)
            // 不显式传 schemes：全走 ACCEPTED_SCHEMES（本档 + 同族 + 注入的历史别名）
            assertEquals("历史 scheme 的加入链接要能解析：$s", "ppt_abc", JoinLink.parse(l)!!.token)
            assertEquals("历史 scheme 的链接要能从一段文字里认出来：$s", l, JoinLink.find("电脑上复制的：$l 点开"))
            assertEquals("$s 的深链要能进加入流程", JoinLink.DeepLink.Join, JoinLink.deepLinkAction(hasSession = false, removed = false, link = l))
            assertEquals("已登录时只提示「已经在用」", JoinLink.DeepLink.AlreadyIn, JoinLink.deepLinkAction(hasSession = true, removed = false, link = l))
        }
    }

    @Test fun unrelatedSchemeIsRejected() {
        // 不相干的 scheme（别的产品 / 垃圾串）：形状像 join 链接，但不是我们认的
        val other = linkWith("zzz-unrelated-scheme")
        assertNull("不认的 scheme 不许解析出 JoinInfo", JoinLink.parse(other))
        assertNull("不认的 scheme 不许从文字里找出来", JoinLink.find("粘贴：$other 点开"))
        assertNull(JoinLink.parse(other, "familiar"))
        assertTrue("形状要认得出来（界面据此说「有链接但不是本版本认的」）", JoinLink.looksLikeJoinLink(other))
        assertEquals(JoinLink.DeepLink.BadLink, JoinLink.deepLinkAction(hasSession = false, removed = false, link = other))
    }

    // ── 可选 `s`（share_code / 算力链接码，CONTRACT-1plusn §3.1）：一次配对同时挂上算力，全链路输入链接 ≤ 1 次 ──

    @Test fun parsesOptionalShareCode() {
        val withCode = link(
            """{"v":1,"t":"ppt_abc","r":[{"url":"https://192.168.1.2:8765","kind":"lan"}],""" +
                """"k":"$pub","h":"h1","s":"FAMILIAR-AB12-CD34-EF56-GH78"}""",
        )
        assertEquals("载荷带 s 时要解析出 shareCode", "FAMILIAR-AB12-CD34-EF56-GH78", JoinLink.parse(withCode)!!.shareCode)
        assertEquals("shareCodeIn 是给加入流程用的那一层", "FAMILIAR-AB12-CD34-EF56-GH78", JoinLink.shareCodeIn(withCode))
        // 老链接（没有 s）：照旧解析，shareCode 是 null —— 行为与以前完全一致（向后兼容）
        assertNull("没有 s 的老链接不许凭空造一个算力", JoinLink.parse(good)!!.shareCode)
        assertNull(JoinLink.shareCodeIn(good))
        assertNull("null / 垃圾串一样返回 null", JoinLink.shareCodeIn(null))
    }

    @Test fun ignoresUnrecognisableShareCode() {
        // s 不是 FAMILIAR-… 的形状（截断 / 别的东西）：当没带，别把垃圾塞进待兑换暂存
        for (bad in listOf("abc123", "FAMILIAR-AB12", "FAMILIAR-AB12-CD34-EF56", "  ")) {
            val l = link("""{"v":1,"t":"ppt_abc","r":[{"url":"https://192.168.1.2:8765","kind":"lan"}],"k":"$pub","h":"h1","s":"$bad"}""")
            assertNull("认不出的 s 要当没带：$bad", JoinLink.parse(l)!!.shareCode)
        }
        // 完整的算力链接（含 &from= 署名）也能认出来：Core 可能直接把整条链接塞进 s
        val full = link(
            """{"v":1,"t":"ppt_abc","r":[{"url":"https://192.168.1.2:8765","kind":"lan"}],""" +
                """"k":"$pub","h":"h1","s":"https://familiar.yoliyoli.uk/s#FAMILIAR-AB12-CD34-EF56-GH78&from=%E5%B0%8F%E7%8E%8B"}""",
        )
        assertEquals("整条算力链接也认", "FAMILIAR-AB12-CD34-EF56-GH78", JoinLink.parse(full)!!.shareCode)
    }

    // ── P1-a：s 必须在 join() 那一刻取出（onAuth 会先清 pendingJoin，onConnected 再读就是空） ──

    @Test fun shareCodeSurvivesThePendingJoinBeingClearedBeforeConnect() {
        val link = link(
            """{"v":1,"t":"ppt_abc","r":[{"url":"https://192.168.1.2:8765","kind":"lan"}],""" +
                """"k":"$pub","h":"h1","s":"FAMILIAR-AB12-CD34-EF56-GH78"}""",
        )
        // 加入那一刻（join() 里）取出来 —— 与 App.joinShareCode 同一个动作
        val captured = JoinLink.shareCodeIn(link)
        assertEquals("FAMILIAR-AB12-CD34-EF56-GH78", captured)

        // onAuth 把 pendingJoin 清掉（等价：暂存里没有链接了）
        val io = object : dev.yoli.pam.ui.SharePromptOnce.Io {
            override var pending: String? = null
            override fun handled(code: String) = false
            override fun markHandled(code: String) = Unit
        }
        val prompt = dev.yoli.pam.ui.SharePromptOnce(io)

        // 连上之后（onConnected → checkShareCode）仍然能落进待兑换暂存，用户不用贴第二条链接
        assertTrue("带 s 的链接在配对成功后要能挂上算力", prompt.onJoinPayload(captured))
        assertEquals("待兑换暂存里就是它", "FAMILIAR-AB12-CD34-EF56-GH78", prompt.toAsk())

        // 源码守卫：join() 里先取出 joinShareCode，checkShareCode 优先读它（不是只读 pendingJoin）
        val app = listOf(java.io.File("src/main/java/dev/yoli/pam/App.kt"), java.io.File("app/src/main/java/dev/yoli/pam/App.kt"))
            .first { it.exists() }.readText()
        assertTrue("join() 那一刻就取出 s", "joinShareCode = info.shareCode" in app)
        assertTrue("checkShareCode 优先读它", "val fromJoin = joinShareCode ?: store.pendingJoin" in app)
        assertTrue("用完即清（一次性）", "joinShareCode = null" in app)
    }
}
