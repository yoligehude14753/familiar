// 3 步导览挂载期间的「真实界面让位」开关（P1-c）。
//
// 为什么需要：导览是盖在主框架上的一层页面快照，底下真实 ChatScreen 还活着。消息到达 / 历史加载完成时
// ChatScreen 会调 ChatViewModel.markSeen() → `chat.mark_seen`，那写的是**被遮住的真实会话**的已读位置：
// 用户还没看过任何东西，却把会话标成已读了。
// 所以：导览挂载期间把 markSeen 挂起（记一笔 pending），导览收工后再补一次；用户真正看到的才被标已读。
// （焦点与命中的隔离在 ui/FirstRunGuide.kt 的 TourFrame 里做：全屏拦指针 + 清焦点。）
package dev.yoli.pam.ui

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

internal object TourActive {
    private val _on = MutableStateFlow(false)

    /** 导览这一层是否挂着（挂上 / 卸下由 FirstRunGuide 维护） */
    val on: StateFlow<Boolean> = _on.asStateFlow()

    /** 导览期间被挂起的 markSeen：导览收工后补一次（只记一笔，重复到达也只补一次） */
    @Volatile var pendingSeen: Boolean = false

    fun enter() { _on.value = true }

    /** 导览卸载：返回「这期间是否被挂起过已读」，调用方据此补一次 markSeen */
    fun exit(): Boolean {
        _on.value = false
        val p = pendingSeen
        pendingSeen = false
        return p
    }
}
