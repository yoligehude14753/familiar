// 通知监听服务的事件分发：服务只负责「连上 / 断开 / 销毁 / 来了通知 / 通知没了」，把事件交给订阅者，自己不认识任何订阅者的业务。
// 默认订阅者是主动能力的「通知」源（node/NotificationsWatcher）；别的模块（要读通知的）自己 subscribe。
// 分发逻辑是普通类 Feed，不依赖 Android 类型的实例，单测用字符串当事件（见 NotificationFeedTest）。
package dev.yoli.pam.notify

import android.service.notification.StatusBarNotification
import android.util.Log
import dev.yoli.pam.node.NotificationsWatcher
import java.util.concurrent.CopyOnWriteArrayList

/** 服务事件的订阅者；S = 服务，N = 通知。不关心的事件不用实现 */
interface NotificationSubscriber<S, N> {
    fun connected(svc: S) {}
    fun disconnected(svc: S) {}
    fun destroyed(svc: S) {}
    fun posted(svc: S, n: N) {}
    fun removed(svc: S, n: N) {}
}

open class Feed<S, N> {
    private val subs = CopyOnWriteArrayList<NotificationSubscriber<S, N>>()

    /** 已订阅过的不重复加；返回是否新加 */
    fun subscribe(s: NotificationSubscriber<S, N>): Boolean = subs.addIfAbsent(s)
    fun unsubscribe(s: NotificationSubscriber<S, N>) { subs.remove(s) }
    fun subscribers(): List<NotificationSubscriber<S, N>> = subs.toList()

    fun fireConnected(svc: S) = each { it.connected(svc) }
    fun fireDisconnected(svc: S) = each { it.disconnected(svc) }
    fun fireDestroyed(svc: S) = each { it.destroyed(svc) }
    fun firePosted(svc: S, n: N) = each { it.posted(svc, n) }
    fun fireRemoved(svc: S, n: N) = each { it.removed(svc, n) }

    /** 一个订阅者出错不影响后面的订阅者，也不影响系统回调 */
    private inline fun each(f: (NotificationSubscriber<S, N>) -> Unit) {
        for (s in subs) runCatching { f(s) }.onFailure { Log.w("PamNotify", "订阅者处理通知事件失败", it) }
    }
}

object NotificationFeed : Feed<NotificationListener, StatusBarNotification>() {
    init { subscribe(NotificationsWatcher) }
}
