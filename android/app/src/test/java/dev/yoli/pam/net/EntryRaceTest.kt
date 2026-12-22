// 入口赛跑：下一条入口怎么挑、探测全没通时盲连挑谁。
package dev.yoli.pam.net

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class EntryRaceTest {
    private val lan = "http://192.168.1.5:18810"
    private val pub = "https://familiar.example.com"
    private val tail = "http://100.100.1.2:18810"
    private val relay = "https://relay.example.com/h/abcdefghij234567"
    private val kinds = mapOf(lan to "lan", pub to "public", tail to "tailscale", relay to "relay")

    @Test fun alternateExcludesThePrimaryAndPrefersLowerTier() {
        val st = RouteStats()
        assertEquals(tail, EntryRace.alternate(pub, listOf(pub, relay, tail), kinds, st)) // 公网 / tailnet 同档，relay 档位在后
        assertEquals(relay, EntryRace.alternate(pub, listOf(pub, relay), kinds, st))
        assertNull(EntryRace.alternate(pub, listOf(pub), kinds, st)) // 只有一条入口：不赛跑
        assertNull(EntryRace.alternate(pub, emptyList(), kinds, st))
        assertEquals(relay, EntryRace.alternate("$pub/", listOf(pub, relay), kinds, st)) // 地址写法不同也认出是首选本身
    }

    @Test fun alternateRanksByCostWithinATierAndPushesRecentFailuresBack() {
        val st = RouteStats()
        st.ok(pub, 900); st.ok(tail, 200)
        assertEquals(tail, EntryRace.alternate(relay, listOf(relay, pub, tail), kinds, st)) // 同档里更便宜的
        st.fail(tail) // 最近失败、还没恢复：排到没失败的后面（不是不用）
        assertEquals(pub, EntryRace.alternate(relay, listOf(relay, pub, tail), kinds, st))
        assertEquals(tail, EntryRace.alternate(pub, listOf(pub, tail), kinds, st)) // 只剩它时仍选它
    }

    @Test fun demotedEntryIsLast() {
        val st = RouteStats()
        st.handshakeFail(pub); st.handshakeFail(pub) // 连续握手不通 → 降档
        assertEquals(relay, EntryRace.alternate(tail, listOf(tail, pub, relay), kinds, st))
    }

    @Test fun blindPickOnlyTimeoutOrUnknownAndRotates() {
        val st = RouteStats()
        val tried = listOf(
            RouteTry(lan, "lan", RouteDiag.UNREACHABLE),
            RouteTry(pub, "public", RouteDiag.TIMEOUT),
            RouteTry(relay, "relay", RouteDiag.TIMEOUT),
            RouteTry(tail, "tailscale", "dns"), // 立刻有结论的失败：不盲连
        )
        // 档位低的先：局域网 → 公网 → 中继，之后循环
        assertEquals(listOf(lan, pub, relay, lan), (0..3).map { EntryRace.blindPick(tried, st, it) })
        assertNull(EntryRace.blindPick(listOf(RouteTry(tail, "tailscale", "dns")), st, 0))
        assertNull(EntryRace.blindPick(emptyList(), st, 0))
    }
}
