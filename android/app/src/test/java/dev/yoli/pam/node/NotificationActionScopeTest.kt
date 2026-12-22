package dev.yoli.pam.node

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** notifications.action 和 notifications.get 用同一个「看得见」判断：Familiar 自己的通知（回复框、停手机任务）靠猜 key 也操作不到。 */
class NotificationActionScopeTest {
    private val summary = android.app.Notification.FLAG_GROUP_SUMMARY

    @Test fun ownNotificationsSummariesAndOutOfScopeAreNotVisible() {
        assertFalse(NotificationCommands.visibleRule("dev.yoli.pam", "dev.yoli.pam", 0, true))
        assertFalse(NotificationCommands.visibleRule("dev.yoli.pam", "com.tencent.mm", summary, true))
        assertFalse(NotificationCommands.visibleRule("dev.yoli.pam", "com.bank", 0, false))
        assertTrue(NotificationCommands.visibleRule("dev.yoli.pam", "com.tencent.mm", 0, true))
    }

    private data class N(val key: String, val pkg: String)

    private fun find(all: List<N>, key: String) =
        NotificationCommands.findByKey(all, key, { NotificationCommands.visibleRule("dev.yoli.pam", it.pkg, 0, it.pkg != "com.bank") }, { it.key })

    @Test fun guessedKeyOfOwnOrOutOfScopeNotificationIsNotFound() {
        val all = listOf(N("0|dev.yoli.pam|7|null|10100", "dev.yoli.pam"), N("0|com.bank|1|null|10200", "com.bank"), N("0|com.tencent.mm|2|null|10300", "com.tencent.mm"))
        assertNull(find(all, "0|dev.yoli.pam|7|null|10100"))
        assertNull(find(all, "0|com.bank|1|null|10200"))
        assertEquals("com.tencent.mm", find(all, "0|com.tencent.mm|2|null|10300")?.pkg)
        assertNull(find(all, "no-such-key"))
    }

    @Test fun findsTheRequestedKeyAmongNotificationsFromTheSameApp() {
        val first = N("first", "com.tencent.mm")
        val second = N("second", "com.tencent.mm")
        assertEquals(second, find(listOf(first, second), "second"))
        assertNull(find(listOf(first, second), "com.tencent.mm"))
        assertNull(find(emptyList(), "second"))
    }
}
