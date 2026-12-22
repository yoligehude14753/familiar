// 系统按旧组件全名保存通知使用权：该类仍可加载，并继承真正的通知监听服务。
package dev.yoli.pam.notify

import org.junit.Assert.assertTrue
import org.junit.Test

class NotificationListenerRegistrationTest {
    @Test fun originalComponentStillExtendsTheRealService() {
        val component = Class.forName("dev.yoli.pam.channels.collect.ChannelListenerService", false, javaClass.classLoader)
        assertTrue(NotificationListener::class.java.isAssignableFrom(component))
    }
}
