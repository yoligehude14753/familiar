// 用户在审批卡上拒绝过的点按，这一件任务里不许换个 risk 标签再点一遍。
// 起因（2026-11-19 真机 prun_8909de193257）：卡上「上海虹桥站」被用户拒绝后，模型下一步对同一个按钮报 risk=none，守护按「none → 放行」直接点了。
// 提示词里写了「不要再点它」，但提示词不是约束；两个引擎（节点树 / 截图）共用这一处，一件任务一份，不跨任务。纯 Kotlin。
package dev.yoli.pam.hands

import dev.yoli.pam.hands.mika.MikaAction
import dev.yoli.pam.hands.mika.ScreenSnapshot

class UserDenials {
    private data class Key(val pkg: String, val label: String)
    private val denied = mutableSetOf<Key>()
    private var blocked = 0

    /** 只记用户亲手拒绝 / 卡超时的（[PhoneApproval.byUser]）；Familiar 按规则停下的（hold 等）不记，规则变了还可以再试。 */
    fun record(a: MikaAction, pkg: String?, ap: PhoneApproval, s: ScreenSnapshot? = null) {
        if (ap.allowed || !ap.byUser) return
        denied += keys(a, pkg, s)
    }

    /** 这一下点的是用户拒绝过的同一个按钮（同 App、同名字）→ 不点。 */
    fun blocks(a: MikaAction, pkg: String?, s: ScreenSnapshot? = null): Boolean {
        val ks = keys(a, pkg, s)
        if (ks.isEmpty()) return false
        if (ks.any { it in denied }) return true
        blocked = 0 // 放行了一个别的点按：「连续被拦」断了，重新数
        return false
    }

    /** 连续被拦的次数；到 [GIVE_UP] 次就别让模型再绕了，交回用户。 */
    fun hit(): Int = ++blocked

    fun feedback(a: MikaAction.Tap): String = "用户刚拒绝了「${a.label.trim()}」，这一件任务里不能再点它（换 risk 标签也不行）。换别的做法，或用 infeasible / ask_user 结束。"

    /** 一个点按的名字不止一个：模型写的 label，和屏幕上那个元素自己的字（[PhoneGuard.targetName]）。
     *  只认 label 时，换个说法、不写 label 只给 ref / 坐标就绕过了用户的拒绝；两个名字任何一个对上都算同一个按钮。 */
    private fun keys(a: MikaAction, pkg: String?, s: ScreenSnapshot?): Set<Key> {
        val t = a as? MikaAction.Tap ?: return emptySet()
        if (pkg.isNullOrBlank()) return emptySet()
        val names = listOfNotNull(t.label, s?.let { PhoneGuard.targetName(t, it) })
        return names.map { it.trim().lowercase().filter { c -> !c.isWhitespace() } }.filter { it.isNotEmpty() }.map { Key(pkg, it) }.toSet()
    }

    companion object { const val GIVE_UP = 3 }
}
