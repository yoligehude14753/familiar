package dev.yoli.pam

import dev.yoli.pam.node.NodePolicy
import org.junit.Assert.assertEquals
import org.junit.Test

class NodePolicyDefaultsTest {
    /** 对外发出的三组（发短信、拨打电话、回复通知）Core 发送前已经用审批卡问过，手机上默认不再问第二遍；三档机制还在 */
    @Test fun everyGroupDefaultsToAllowIncludingOutward() {
        val outward = setOf(NodePolicy.Group.SmsSend, NodePolicy.Group.PhoneCall, NodePolicy.Group.NotificationsAction)
        assertEquals(outward, NodePolicy.Group.OUTWARD)
        for (g in NodePolicy.Group.entries) assertEquals(g.key, NodePolicy.Mode.Allow, g.defaultMode)
        assertEquals(setOf("ask", "allow", "deny"), NodePolicy.Mode.entries.map { it.key }.toSet())
    }
}
