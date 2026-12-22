// 通知监听服务：系统的通知使用权绑定它。只做四件事：连上 / 断开时记下状态并通知订阅者，来通知 / 通知没了时通知订阅者（NotificationFeed），
// 断开时请求系统重新绑定，并对外提供托盘访问（all / dismiss / dismissAll）。谁订阅、订阅了做什么，服务不知道。
// 清单里登记的是原全名处的空子类 ChannelListenerService（系统的通知使用权按组件全名记，类名不能改，见那个文件的头注释）。
package dev.yoli.pam.notify

import android.content.ComponentName
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import android.util.Log
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow

open class NotificationListener : NotificationListenerService() {
    override fun onListenerConnected() {
        instance = this
        _connected.value = true
        NotificationFeed.fireConnected(this)
    }

    override fun onListenerDisconnected() {
        instance = null
        _connected.value = false
        Log.w(TAG, "通知监听断开，请求重新绑定")
        NotificationFeed.fireDisconnected(this)
        runCatching { requestRebind(ComponentName(this, this.javaClass)) }
    }

    override fun onDestroy() {
        if (instance === this) { instance = null; _connected.value = false }
        NotificationFeed.fireDestroyed(this)
        super.onDestroy()
    }

    override fun onNotificationPosted(sbn: StatusBarNotification) = NotificationFeed.firePosted(this, sbn)
    override fun onNotificationRemoved(sbn: StatusBarNotification) = NotificationFeed.fireRemoved(this, sbn)

    fun dismiss(key: String) = cancelNotification(key)

    /** 整个通知栏（手机节点命令 notifications.get / action 用） */
    fun all(): List<StatusBarNotification> = runCatching { activeNotifications?.toList().orEmpty() }.getOrDefault(emptyList())

    /** 清除全部可清除的通知（常驻通知系统不会清） */
    fun dismissAll() = cancelAllNotifications()

    /** 只清指定的几条（dismiss_all 按读取范围过滤后用，不动范围外的） */
    fun dismissKeys(keys: List<String>) = cancelNotifications(keys.toTypedArray())

    companion object {
        private const val TAG = "PamNotify"
        @Volatile var instance: NotificationListener? = null
            private set
        private val _connected = MutableStateFlow(false)
        val connected: StateFlow<Boolean> = _connected
    }
}
