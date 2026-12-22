// 「接受算力分享」确认框同一个算力链接只问一次的规则（纯逻辑，不依赖 Android；存取由 Io 提供，App.kt Graph.sharePrompt 接到 SecureStore + ShareCode 已处理清单）。
// 算力链接的三个来源（启动 / 首次分流页读剪贴板、算力链接）都先过「已处理清单」；确认框一显示就记为已处理并清掉暂存，
// 所以接受、取消、兑换失败、点外面、返回键、切到后台、进程被杀，之后启动 / 重连 / 回前台都不会再弹同一个算力链接。
// 用法：g.sharePrompt.onClipboard(text)；when (g.sharePrompt.onLink(uri)) { … }；连上后 toAsk()?.let { 问 Core 是否已加过 → 弹框 }；框显示时 shown(code)
// 测试：android/app/src/test/java/dev/yoli/pam/SharePromptOnceTest.kt
package dev.yoli.pam.ui

class SharePromptOnce(private val io: Io) {
    interface Io {
        /** 暂存的待确认算力链接（落盘，重启还在） */
        var pending: String?
        /** 这个算力链接是否已处理过（本机清单） */
        fun handled(code: String): Boolean
        fun markHandled(code: String)
    }

    sealed interface Link {
        /** 链接里认不出算力链接：调用方提示格式不对 */
        data object Bad : Link
        /** 这个算力链接已经处理过：不再弹确认框，调用方给一句提示 */
        data class Handled(val code: String) : Link
        /** 已暂存，可以弹确认框 */
        data class Ask(val code: String) : Link
    }

    /** 剪贴板里的文字：有算力链接且没处理过才暂存；返回暂存下来的算力链接 */
    fun onClipboard(text: CharSequence?): String? {
        val code = ShareCode.find(text)?.takeIf { !io.handled(it) } ?: return null
        io.pending = code
        return code
    }

    /** 用户点开的算力链接 */
    fun onLink(link: String?): Link {
        val code = ShareCode.fromLink(link) ?: return Link.Bad
        if (io.handled(code)) return Link.Handled(code)
        io.pending = code
        return Link.Ask(code)
    }

    /**
     * 加入链接载荷里自带的算力（`s` 字段，CONTRACT-1plusn §3.1 / 「全链路输入链接 ≤ 1 次」）：
     * 加入成功这条路把它落进同一个待兑换暂存，连上之后 onConnected → checkShareCode() 会照常弹确认框，
     * 用户不用再手贴第二条链接。已经处理过的不再暂存（返回 false，也不会重复弹）。
     */
    fun onJoinPayload(code: String?): Boolean {
        val c = ShareCode.fromLink(code) ?: ShareCode.find(code) ?: return false
        if (io.handled(c)) return false
        io.pending = c
        return true
    }

    /** 现在该不该弹：返回要弹的算力链接。暂存的算力链接若已处理过（旧版本留下的、在别处手动添加过的）顺手清掉 */
    fun toAsk(): String? {
        val code = io.pending ?: return null
        if (io.handled(code)) { io.pending = null; return null }
        return code
    }

    /** 这个算力链接已处理（确认框已显示，或 Core 说已经加过）：记进清单、清掉暂存 */
    fun shown(code: String) {
        io.markHandled(code)
        if (io.pending == code) io.pending = null
    }
}

/** 已处理清单的增删（最新的在前、去重、最多 cap 条）；ShareCode.dismiss 落盘用 */
fun handledCodesPlus(list: List<String>, code: String, cap: Int = 50): List<String> = (listOf(code) + list.filter { it != code }).take(cap)
