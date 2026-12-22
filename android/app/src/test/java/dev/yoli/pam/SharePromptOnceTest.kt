// 「接受算力分享」同一个算力链接只问一次（ui/SharePromptOnce.kt）：0.3.8 反复弹的三条路径各一条用例——
// 剪贴板里一直留着同一个算力链接（每次启动重新认出来）、每次重连都从暂存重弹、确认框没答就退出后下次又弹；外加算力链接和清单上限。
package dev.yoli.pam

import dev.yoli.pam.ui.SharePromptOnce
import dev.yoli.pam.ui.SharePromptOnce.Link
import dev.yoli.pam.ui.handledCodesPlus
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class SharePromptOnceTest {
    private val code = "FAMILIAR-ABCD-EFGH-JKMN-PQRS"
    private val other = "FAMILIAR-7KQ2-X9M3-4N8P-A2BQ"

    /** 落盘的两样东西：暂存算力链接 + 已处理清单；重启 = 用同一个 Disk 新建 SharePromptOnce */
    private class Disk : SharePromptOnce.Io {
        override var pending: String? = null
        var handled = listOf<String>()
        override fun handled(code: String) = code in handled
        override fun markHandled(code: String) { handled = handledCodesPlus(handled, code) }
    }

    @Test fun clipboardCodeAsksOnceAcrossLaunchesAndReconnects() {
        val disk = Disk()
        var p = SharePromptOnce(disk)
        assertEquals(code, p.onClipboard("朋友发来的：familiar-abcd efgh jkmn pqrs"))
        assertEquals(code, p.toAsk())      // 连上 → 弹
        p.shown(code)                      // 框显示出来
        assertNull(disk.pending)
        assertNull(p.toAsk())              // 断线重连：不再弹
        p = SharePromptOnce(disk)          // 重启，剪贴板里还是这个算力链接
        assertNull(p.onClipboard(code))
        assertNull(p.toAsk())
        assertNull(SharePromptOnce(disk).also { it.onClipboard(code) }.toAsk()) // 再重启一次也一样
    }

    @Test fun shownButUnansweredIsHandledAfterRestart() {
        // 点外面 / 返回键 / 切到后台 / 进程被杀：都没有回调，只要框显示过就算处理过
        val disk = Disk()
        SharePromptOnce(disk).apply { onLink("familiar://share?code=$code"); assertEquals(code, toAsk()); shown(code) }
        assertNull(SharePromptOnce(disk).toAsk())
    }

    @Test fun pendingNotYetShownSurvivesRestart() {
        // 还没连上就退出了：框没显示过，下次连上照常问（只问这一次）
        val disk = Disk()
        SharePromptOnce(disk).onClipboard(code)
        val p = SharePromptOnce(disk)
        assertEquals(code, p.toAsk())
        assertEquals(code, p.toAsk()) // 没显示之前重连多少次都还是它
        p.shown(code)
        assertNull(p.toAsk())
    }

    @Test fun stalePendingOfHandledCodeIsDropped() {
        // 旧版本留下的暂存（0.3.8 兑换成功没记清单、暂存又被剪贴板写回）或在设置里手动加过的算力链接
        val disk = Disk().apply { pending = code; markHandled(code) }
        assertNull(SharePromptOnce(disk).toAsk())
        assertNull(disk.pending)
    }

    @Test fun knownByCoreCountsAsHandledWithoutAsking() {
        val disk = Disk()
        val p = SharePromptOnce(disk)
        p.onClipboard(code)
        p.shown(code) // Core 回 known:true，不弹，直接记
        assertNull(p.toAsk())
        assertNull(SharePromptOnce(disk).onClipboard(code))
    }

    @Test fun linkResults() {
        val disk = Disk()
        val p = SharePromptOnce(disk)
        assertEquals(Link.Bad, p.onLink("familiar://share?code=FAMILIAR-TEST-0000"))
        assertEquals(Link.Bad, p.onLink(null))
        assertNull(disk.pending)
        assertEquals(Link.Ask(code), p.onLink("https://familiar.yoliyoli.uk/s#$code"))
        assertEquals(code, disk.pending)
        p.shown(code)
        assertEquals(Link.Handled(code), p.onLink("familiar://share?code=$code")) // 同一个算力链接再点链接：不再弹
        assertNull(disk.pending)
        assertEquals(Link.Ask(other), p.onLink("familiar://share?code=$other"))   // 别的算力链接照常问
        assertEquals(other, p.toAsk())
    }

    @Test fun firstOpenAcceptsBareCodeAndEncodedShareLinkWithoutBecomingDeviceLogin() {
        val disk = Disk()
        val p = SharePromptOnce(disk)
        assertEquals(Link.Ask(code), p.onLink(code))
        assertEquals(code, p.toAsk())
        assertEquals(Link.Ask(other), p.onLink("https://familiar.yoliyoli.uk/s#" + other.replace("-", "%2D")))
        assertEquals(other, p.toAsk())
        assertNull(dev.yoli.pam.net.JoinLink.parse(code))
        assertNull(dev.yoli.pam.net.JoinLink.parse("https://familiar.yoliyoli.uk/s#$other"))
    }

    @Test fun shownKeepsNewerPendingCode() {
        // 第一个算力链接的框还开着时又点开了另一个算力链接的链接：记第一个为已处理时不能把第二个的暂存清掉
        val disk = Disk()
        val p = SharePromptOnce(disk)
        p.onClipboard(code)
        p.onLink("familiar://share?code=$other")
        p.shown(code)
        assertEquals(other, p.toAsk())
    }

    @Test fun handledListNewestFirstDedupedAndCapped() {
        assertEquals(listOf("b", "a"), handledCodesPlus(listOf("a"), "b"))
        assertEquals(listOf("a", "b"), handledCodesPlus(listOf("b", "a"), "a"))
        val full = (1..50).map { "c$it" }
        val next = handledCodesPlus(full, "new")
        assertEquals(50, next.size)
        assertEquals("new", next.first())
        assertEquals("c49", next.last()) // 最旧的 c50 被挤掉
    }
}
