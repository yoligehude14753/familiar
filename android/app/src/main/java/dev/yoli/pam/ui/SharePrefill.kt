// 系统分享进来的文字预填进输入框时不抢焦点（bugs-0.3.9.1 A13 后半、0.3.9.2 分享输入）：
// 预填一般会聚焦输入框，键盘随之弹起、发送键往上移，用户照着刚看到的位置点发送就落空，看起来像「填进来的字发不出去，要真打一个字才行」。
// 分享进来的字通常原样就发，所以只填字、不弹键盘，发送键停在原地；要改再点输入框。其他预填（定时任务「编辑」等）照旧聚焦。
// MainActivity 收到 ACTION_SEND 时记下文字，Composer 取预填时对上了就按分享处理（对一次就清掉）。测试：SharePrefillTest
// 主聊天不自己弹键盘：点通知（回复没发出去）预填的字同样走这条，只填字不聚焦；离开 App 时 Composer 放掉焦点，回前台系统不会把键盘恢复弹起（ComposerFocus）。
package dev.yoli.pam.ui

/** 输入框焦点策略（纯函数，测试 SharePrefillTest）：用户点输入框、点「回复」、新旁聊草稿页（autoFocus）才聚焦弹键盘，其余场景不抢 */
object ComposerFocus {
    /** 离开前台（ON_STOP）时放掉焦点：否则回前台时系统按「离开前输入框是聚焦的」把键盘恢复弹起；自己要聚焦的浮层（autoFocus）不放 */
    fun releaseOnStop(autoFocus: Boolean): Boolean = !autoFocus
}

object SharePrefill {
    @Volatile private var pending: String? = null

    fun arrived(text: String?) { pending = text?.takeIf { it.isNotBlank() } }

    /** 这条预填是不是刚分享进来的那段字；是就清掉记录，同一段字之后再预填（比如回复失败的重填）照常聚焦 */
    @Synchronized fun take(prefill: String): Boolean = (pending != null && pending == prefill).also { if (it) pending = null }
}
