// 通知监听服务的事件分发（notify/NotificationFeed.kt）：服务不认识任何渠道，来了通知只交给订阅者；默认订阅者是「通知」源（NotificationsWatcher）。
// 分发逻辑是普通类 Feed，这里用字符串当服务和通知，不需要 Android 环境。
package dev.yoli.pam.notify

import dev.yoli.pam.node.NotificationsWatcher
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class NotificationFeedTest {
    private class Spy(private val log: MutableList<String>, private val name: String) : NotificationSubscriber<String, String> {
        override fun connected(svc: String) { log += "$name.connected($svc)" }
        override fun disconnected(svc: String) { log += "$name.disconnected($svc)" }
        override fun destroyed(svc: String) { log += "$name.destroyed($svc)" }
        override fun posted(svc: String, n: String) { log += "$name.posted($svc,$n)" }
        override fun removed(svc: String, n: String) { log += "$name.removed($svc,$n)" }
    }

    @Test fun everyEventReachesSubscribersInOrder() {
        val log = mutableListOf<String>()
        val feed = Feed<String, String>()
        feed.subscribe(Spy(log, "a")); feed.subscribe(Spy(log, "b"))
        feed.fireConnected("s"); feed.firePosted("s", "n1"); feed.fireRemoved("s", "n1"); feed.fireDisconnected("s"); feed.fireDestroyed("s")
        assertEquals(
            listOf(
                "a.connected(s)", "b.connected(s)", "a.posted(s,n1)", "b.posted(s,n1)", "a.removed(s,n1)", "b.removed(s,n1)",
                "a.disconnected(s)", "b.disconnected(s)", "a.destroyed(s)", "b.destroyed(s)",
            ),
            log,
        )
    }

    @Test fun oneBrokenSubscriberDoesNotBlockTheOthers() {
        val log = mutableListOf<String>()
        val feed = Feed<String, String>()
        feed.subscribe(object : NotificationSubscriber<String, String> { override fun posted(svc: String, n: String) = error("boom") })
        feed.subscribe(Spy(log, "ok"))
        feed.firePosted("s", "n")
        assertEquals(listOf("ok.posted(s,n)"), log)
    }

    @Test fun subscribingTwiceDeliversOnce() {
        val log = mutableListOf<String>()
        val feed = Feed<String, String>()
        val spy = Spy(log, "a")
        assertTrue(feed.subscribe(spy))
        assertFalse(feed.subscribe(spy))
        feed.firePosted("s", "n")
        assertEquals(1, log.size)
        feed.unsubscribe(spy)
        feed.firePosted("s", "n")
        assertEquals(1, log.size)
    }

    @Test fun theNotificationSourceIsSubscribedWithoutAnyChannelCode() {
        // 服务一启动 Feed 里就只有「通知」源这一个订阅者；别的模块（渠道）要接，自己 subscribe
        assertEquals(listOf<Any>(NotificationsWatcher), NotificationFeed.subscribers())
    }
}
