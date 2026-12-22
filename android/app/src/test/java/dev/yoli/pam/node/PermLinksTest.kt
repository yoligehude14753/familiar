// 「去开」各项的跳转链（node/PermLinks.kt）：每一项由近到远的备选、包名和组件名带对、按系统版本取详情页还是列表页、失败退下一个。
package dev.yoli.pam.node

import dev.yoli.pam.node.PermLinks.Link
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class PermLinksTest {
    private val pkg = "dev.yoli.pam"
    private val cn = "dev.yoli.pam/dev.yoli.pam.channels.collect.ChannelListenerService"

    @Test fun batteryAsksTheConfirmDialogFirstThenTheListThenAppInfo() {
        assertEquals(
            listOf(
                Link("android.settings.REQUEST_IGNORE_BATTERY_OPTIMIZATIONS", "package:$pkg"),
                Link("android.settings.IGNORE_BATTERY_OPTIMIZATION_SETTINGS"),
                Link("android.settings.APPLICATION_DETAILS_SETTINGS", "package:$pkg"),
            ),
            PermLinks.battery(pkg),
        )
    }

    @Test fun usageTriesPackageDirectThenPlainListThenAppInfo() {
        assertEquals(
            listOf(
                Link("android.settings.USAGE_ACCESS_SETTINGS", "package:$pkg"),
                Link("android.settings.USAGE_ACCESS_SETTINGS"),
                PermLinks.appInfo(pkg),
            ),
            PermLinks.usage(pkg),
        )
    }

    @Test fun notificationAccessUsesTheDetailPageFromAndroid11() {
        val chain = PermLinks.notifAccess(pkg, cn, sdk = 34)
        assertEquals(Link("android.settings.NOTIFICATION_LISTENER_DETAIL_SETTINGS", componentExtra = cn), chain.first())
        assertEquals(Link("android.settings.ACTION_NOTIFICATION_LISTENER_SETTINGS"), chain[1])
        assertEquals(PermLinks.appInfo(pkg), chain.last())
        assertNull(chain.first().fragmentArgsKey)
    }

    @Test fun notificationAccessBeforeAndroid11HighlightsFamiliarInTheList() {
        val chain = PermLinks.notifAccess(pkg, cn, sdk = 29)
        assertEquals(Link("android.settings.ACTION_NOTIFICATION_LISTENER_SETTINGS", fragmentArgsKey = cn), chain.first())
        assertNull(chain.first().componentExtra)
        assertEquals(3, chain.size)
    }

    @Test fun globalBuildKeepsItsOwnPackageName() {
        val g = "dev.yoli.pam.global"
        assertTrue(PermLinks.usage(g).first().data == "package:$g")
        assertTrue(PermLinks.battery(g).first().data == "package:$g")
        assertEquals("package:$g", PermLinks.appInfo(g).data)
    }

    @Test fun everyChainEndsWithAppInfoSoSomethingAlwaysOpens() {
        listOf(PermLinks.battery(pkg), PermLinks.usage(pkg), PermLinks.notifAccess(pkg, cn, 28), PermLinks.notifAccess(pkg, cn, 35))
            .forEach { assertEquals(PermLinks.appInfo(pkg), it.last()) }
    }

    @Test fun openStopsAtTheFirstLinkThatStarts() {
        val tried = mutableListOf<String>()
        val ok = openWith(PermLinks.usage(pkg)) { tried += it.action; it.data != null }
        assertTrue(ok)
        assertEquals(listOf("android.settings.USAGE_ACCESS_SETTINGS"), tried)
    }

    @Test fun openFallsThroughWhenARomDoesNotKnowTheLink() {
        val tried = mutableListOf<Link>()
        val ok = openWith(PermLinks.notifAccess(pkg, cn, 34)) { tried += it; it.action.endsWith("APPLICATION_DETAILS_SETTINGS") }
        assertTrue(ok)
        assertEquals(3, tried.size)
    }

    @Test fun openReportsFailureWhenNothingStarts() {
        assertFalse(openWith(PermLinks.battery(pkg)) { false })
    }

    /** 不碰 android.content.Intent（单元测试里是空壳）：[start] 抛异常当作这个 ROM 不认 */
    private fun openWith(links: List<Link>, start: (Link) -> Boolean): Boolean =
        PermLinks.open(links) { check(start(it)) }
}
