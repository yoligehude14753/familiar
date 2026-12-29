// 在主线程等当前窗口获焦后再读剪贴板。启动页、WebView 和聊天提示共用。
// 调用方的协程随界面销毁取消，同时移除焦点监听。
// 测试见 ClipboardFocusTest。
package dev.yoli.pam

import android.content.ClipboardManager
import android.content.Context
import android.util.Log
import android.view.View
import android.view.ViewTreeObserver.OnWindowFocusChangeListener
import kotlinx.coroutines.channels.Channel

internal suspend fun View.awaitClipboardFocus() = awaitClipboardFocus(
    hasFocus = ::hasWindowFocus,
    addListener = { viewTreeObserver.addOnWindowFocusChangeListener(it) },
    removeListener = { viewTreeObserver.removeOnWindowFocusChangeListener(it) },
)

internal suspend fun awaitClipboardFocus(
    hasFocus: () -> Boolean,
    addListener: (OnWindowFocusChangeListener) -> Unit,
    removeListener: (OnWindowFocusChangeListener) -> Unit,
) {
    if (hasFocus()) return
    val gained = Channel<Unit>(Channel.CONFLATED)
    val listener = OnWindowFocusChangeListener { if (it) gained.trySend(Unit) }
    addListener(listener)
    try {
        // 从回调恢复执行时焦点可能已经转给别的窗口。
        while (!hasFocus()) gained.receive()
    } finally {
        removeListener(listener)
    }
}

internal fun Context.clipboardText(): CharSequence? = try {
    val clip = getSystemService(ClipboardManager::class.java)?.primaryClip
    clip?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.coerceToText(this)
} catch (e: SecurityException) {
    Log.w("ClipboardFocus", "Cannot read clipboard content")
    null
}
