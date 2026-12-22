// 冷启动分流：已登录设备升级后不进分流页；新装的设备不管包里带不带入口都进分流页，包里的入口只对连过那台 Core 的设备生效。
package dev.yoli.pam

import dev.yoli.pam.ui.needsFirstOpen
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class FirstOpenRouteTest {
    @Test fun loggedInDeviceSkipsFirstOpen() {
        assertFalse(needsFirstOpen(hasSession = true, hasCustomEntry = false, hasOverride = false, hasBootstrap = false))
        assertFalse(needsFirstOpen(hasSession = true, hasCustomEntry = false, hasOverride = false, hasBootstrap = true))
    }

    @Test fun bootstrapPackageSkipsFirstOpen() {
        assertFalse(needsFirstOpen(hasSession = false, hasCustomEntry = false, hasOverride = false, hasBootstrap = true))
    }

    @Test fun customEntryOrOverrideSkipsFirstOpen() {
        assertFalse(needsFirstOpen(hasSession = false, hasCustomEntry = true, hasOverride = false, hasBootstrap = false))
        assertFalse(needsFirstOpen(hasSession = false, hasCustomEntry = false, hasOverride = true, hasBootstrap = false))
    }

    @Test fun publicPackageFirstLaunchShowsFirstOpen() {
        assertTrue(needsFirstOpen(hasSession = false, hasCustomEntry = false, hasOverride = false, hasBootstrap = false))
    }

    @Test fun keepAliveGuideOnlyForUnguidedAndroid11AndBelow() {
        assertTrue(dev.yoli.pam.ui.needsKeepAliveGuide(onboarded = false, shellSupported = false))
        assertFalse("Android 12+ 由配对后的 shell 一把开，不单独占一屏", dev.yoli.pam.ui.needsKeepAliveGuide(onboarded = false, shellSupported = true))
        assertFalse("引导过一次不再来", dev.yoli.pam.ui.needsKeepAliveGuide(onboarded = true, shellSupported = false))
    }

    @Test fun joinLinkPastedIntoFriendCodeBoxIsRecognised() {
        val pub = java.util.Base64.getUrlEncoder().withoutPadding().encodeToString(ByteArray(32) { it.toByte() })
        val body = """{"v":1,"t":"ppt_abc","r":[{"url":"https://192.168.1.2:8765","kind":"lan"}],"k":"$pub","h":"h1"}"""
        val link = dev.yoli.pam.net.JoinLink.prefix() + java.util.Base64.getUrlEncoder().withoutPadding().encodeToString(body.toByteArray())
        assertEquals(link, dev.yoli.pam.ui.joinLinkIn(link))
        assertEquals("夹在消息里也认得出来", link, dev.yoli.pam.ui.joinLinkIn("来加入我的 Familiar：$link 点开就行"))
        assertNull("朋友的算力链接不是加入链接", dev.yoli.pam.ui.joinLinkIn("FAMILIAR-AAAA-BBBB-CCCC-DDDD"))
        assertNull("残缺的加入链接不拦着用户继续改", dev.yoli.pam.ui.joinLinkIn("familiar://join#invalid"))
        assertNull(dev.yoli.pam.ui.joinLinkIn(""))
    }

    @Test fun pasteBoxSortsTheThreeKinds() {
        val pub = java.util.Base64.getUrlEncoder().withoutPadding().encodeToString(ByteArray(32) { it.toByte() })
        val body = """{"v":1,"t":"ppt_abc","r":[{"url":"https://192.168.1.2:8765","kind":"lan"}],"k":"$pub","h":"h1"}"""
        val deep = dev.yoli.pam.net.JoinLink.prefix() + java.util.Base64.getUrlEncoder().withoutPadding().encodeToString(body.toByteArray())
        val web = "https://relay.example/h/abcdefghijklmnop#join=" + java.util.Base64.getUrlEncoder().withoutPadding().encodeToString(body.toByteArray())
        assertEquals(dev.yoli.pam.ui.PasteKind.Join, dev.yoli.pam.ui.pasteKind(deep))
        assertEquals("网页写法的加入链接同样认", dev.yoli.pam.ui.PasteKind.Join, dev.yoli.pam.ui.pasteKind(web))
        assertEquals("算力链接：手机端不消费、只提示回电脑打开", dev.yoli.pam.ui.PasteKind.Compute, dev.yoli.pam.ui.pasteKind("https://familiar.yoliyoli.uk/s#FAMILIAR-AB12-CD34-EF56-GH78"))
        assertEquals(dev.yoli.pam.ui.PasteKind.Entry, dev.yoli.pam.ui.pasteKind("http://192.168.1.9:8765"))
        assertEquals(dev.yoli.pam.ui.PasteKind.Bad, dev.yoli.pam.ui.pasteKind("随便一段字"))
        assertEquals(dev.yoli.pam.ui.PasteKind.Bad, dev.yoli.pam.ui.pasteKind(""))
    }

    @Test fun existingDeviceEntryAcceptsServerAndRejectsShareLandingPages() {
        assertEquals("https://core.example", dev.yoli.pam.ui.parseEntryInput(" https://core.example/ ")?.url)
        assertEquals("abcdefghijklmnop", dev.yoli.pam.ui.parseEntryInput("https://relay.example/h/abcdefghijklmnop")?.hostId)
        assertNull(dev.yoli.pam.ui.parseEntryInput("https://"))
        assertNull(dev.yoli.pam.ui.parseEntryInput("https://familiar.yoliyoli.uk/s"))
        assertNull(dev.yoli.pam.ui.parseEntryInput("https://familiar.yoliyoli.uk/download"))
        assertNull(dev.yoli.pam.ui.parseEntryInput("https://familiar.yoliyoli.uk/s#FAMILIAR-ABCD-EFGH-JKMN-PQRS"))
    }

    @Test fun seedOnlyAppliesToDevicesThatJoinedThatCore() {
        val seed = listOf("https://owner.example.com")
        assertFalse(dev.yoli.pam.net.AuthApi.seedApplies(seed, emptyList()))
        assertFalse(dev.yoli.pam.net.AuthApi.seedApplies(seed, listOf(null, "https://friend.example.org")))
        assertTrue(dev.yoli.pam.net.AuthApi.seedApplies(seed, listOf("http://192.168.1.9:8787", "https://owner.example.com/")))
        assertFalse(dev.yoli.pam.net.AuthApi.seedApplies(emptyList(), listOf("https://owner.example.com")))
    }
}

/** 会话里的地址全不通时的回落（App.reach / ui/ConnectCover.kt）：自选入口补在名册最后；连不上页给「重新登录」并列出试过的线路 */
class ReloginFallbackTest {
    @Test fun customEntryIsTriedAfterTheSessionRoster() {
        val roster = listOf("http://127.0.0.1:18955", "http://192.168.1.5:18810")
        assertEquals(roster + "https://relay.example/h/abc", Graph.withFallback(roster, "https://relay.example/h/abc"))
        assertEquals(roster, Graph.withFallback(roster, null))
        assertEquals(roster, Graph.withFallback(roster, " "))
        assertEquals(roster, Graph.withFallback(roster, roster[1])) // 已在名册里不重复
    }

    @Test fun reloginOnlyWhenLoggedInAndUnreachable() {
        assertTrue(dev.yoli.pam.ui.showRelogin(hasSession = true, unreachable = true))
        assertFalse(dev.yoli.pam.ui.showRelogin(hasSession = true, unreachable = false)) // 还在连接中 / 没联网：不给
        assertFalse(dev.yoli.pam.ui.showRelogin(hasSession = false, unreachable = true)) // 没会话走「扫码加入」
    }

    @Test fun triedRoutesAreListedOnePerLine() {
        assertEquals("· http://127.0.0.1:18955\n· https://a.example", dev.yoli.pam.ui.triedLines(listOf("http://127.0.0.1:18955", "https://a.example", "http://127.0.0.1:18955")))
        assertEquals(6, dev.yoli.pam.ui.triedLines((1..9).map { "http://h$it" }).lines().size)
    }

    @Test fun clearingTheSessionWithoutAnyEntryGoesBackToFirstOpen() {
        // 重新登录清掉会话后：正式包（无内置入口）又没自选入口 → 分流页；有自选入口 → 留在主框架从它自动登录
        assertTrue(needsFirstOpen(hasSession = false, hasCustomEntry = false, hasOverride = false, hasBootstrap = false))
        assertFalse(needsFirstOpen(hasSession = false, hasCustomEntry = true, hasOverride = false, hasBootstrap = false))
    }
}
