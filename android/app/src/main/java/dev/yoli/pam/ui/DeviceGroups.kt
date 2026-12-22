// 设置 › 设备的分组规则，口径同 web lib/devices.ts splitStale：每个 node_id 单独一行（同名的几台不合并，移除只移那一台、不留漏网的）；
// 离线且最近在线超过 PAST_DAYS 天的收进「以前的设备」（默认收起），在线的、没有时间的不收。纯逻辑，测试：AndroidR4Test.devicesListedOneByOneAndOldOnesFolded
package dev.yoli.pam.ui

object DeviceGroups {
    const val PAST_DAYS = 30
    const val PAST_MS = PAST_DAYS * 24 * 3600_000L

    data class Dev(val nodeId: String, val name: String, val family: String, val platform: String, val online: Boolean, val lastSeen: Long)

    data class Arranged(val others: List<Dev>, val past: List<Dev>)

    fun arrange(all: List<Dev>, me: String, now: Long): Arranged {
        val rows = all.filter { it.nodeId != me }
            .sortedWith(compareByDescending<Dev> { it.online }.thenByDescending { it.lastSeen }.thenBy { it.name })
        val (past, others) = rows.partition { !it.online && it.lastSeen > 0 && now - it.lastSeen > PAST_MS }
        return Arranged(others, past)
    }
}
