package dev.yoli.pam.ui

/** 系统分享进来落到哪个会话（0.3.9.1 冒烟 A13）：Familiar 前台正开着某个旁聊（含新旁聊草稿页）就进那个旁聊，否则进主聊天；不弹「选会话」。
 *  键与聊天页附件 / 输入框同一套：主聊天 [MAIN]，旁聊会话 id，新旁聊草稿 [ChatViewModel.DRAFT_KEY]。
 *  分享常会在发起方的任务里另起一个 MainActivity（singleTop 只复用同任务栈顶），新实例的 ViewModel 停在主聊天，
 *  所以落点记在进程里：哪个 MainScaffold 在前台由它登记，它离开组合时撤掉；只在主线程读写。 */
object ShareTarget {
    const val MAIN = "main"

    private var owner: Any? = null
    var current: String = MAIN
        private set

    /** 聊天 tab、没开覆盖页、开着的是旁聊（不是群聊 / Bot 单聊）才算「正开着某个旁聊」 */
    fun of(onChatTab: Boolean, overlayOpen: Boolean, isMain: Boolean, kind: String, sessionId: String?): String =
        if (onChatTab && !overlayOpen && !isMain && kind == "chat") sessionId ?: ChatViewModel.DRAFT_KEY else MAIN

    /** 聊天页现在开着的就是 key 指的会话：不用重开（不重载历史、不丢草稿页已加的附件） */
    fun isHere(key: String, isMain: Boolean, kind: String, sessionId: String?): Boolean = when (key) {
        MAIN -> isMain
        ChatViewModel.DRAFT_KEY -> !isMain && kind == "chat" && sessionId == null
        else -> !isMain && kind == "chat" && sessionId == key
    }

    fun publish(o: Any, key: String) { owner = o; current = key }

    fun release(o: Any) { if (owner === o) { owner = null; current = MAIN } }
}
