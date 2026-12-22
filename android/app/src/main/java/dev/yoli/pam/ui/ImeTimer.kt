// 点聊天输入框到软键盘弹好用了多久，写一行落盘日志（ChatComposer 接焦点和 WindowInsets.ime）：
// 「开始弹出」= 键盘高度第一次大于 0，「弹好」= 高度到了动画目标；帧数是动画期间键盘高度变了几次。
// Android 11 起键盘升起的动画在 App 自己的主线程上一帧帧推，帧数少、总时长长就是这边每帧太慢。不依赖 Android，单测 ImeTimerTest。
package dev.yoli.pam.ui

class ImeTimer(private val log: (String) -> Unit) {
    private var focusAt = -1L
    private var firstAt = -1L
    private var frames = 0

    /** 输入框拿到焦点。键盘已经在（换了个输入框）不计 */
    fun focused(now: Long, imeBottom: Int) {
        focusAt = if (imeBottom > 0) -1 else now
        firstAt = -1
        frames = 0
    }

    fun unfocused() { focusAt = -1 }

    /** 键盘高度变了：bottom = 现在的高度，target = 动画终点 */
    fun inset(now: Long, bottom: Int, target: Int) {
        if (focusAt < 0) return
        if (now - focusAt > GIVE_UP_MS) { focusAt = -1; return } // 实体键盘、或键盘没弹
        if (bottom <= 0) return
        if (firstAt < 0) firstAt = now
        frames++
        if (target in 1..bottom) {
            log("输入法：点输入框到开始弹出 ${firstAt - focusAt} ms，到弹好 ${now - focusAt} ms，动画 $frames 帧")
            focusAt = -1
        }
    }

    companion object { const val GIVE_UP_MS = 10_000L }
}
