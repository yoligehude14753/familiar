// 「一键开齐」清单（设置 › 权限 里的入口，ui/PermChecklistHost.kt）：把首次引导里分散的几步并成一张清单，
// 逐项检测开没开、点一项直达系统里对应的页、回来自动重读；主按钮永远是「下一项」。和首次引导（PermGuideHost）的区别：
// 首次引导每项只自动弹一次，清单不看「引导过没有」，什么时候点都按系统此刻的实际状态列出还没开的。
// 顺序：先配对无线调试（配好后 Familiar 自己把后面几项都开掉，成功时后面的行会自己变成「已开启」），
// 然后才是需要用户亲手点的几项；不愿意配对的点「不配对，逐项手动开」，这一项就让到最后，其余照常走。
// 这里只放纯逻辑（项的顺序、哪些要列、下一步做什么），测试：android/app/src/test/java/dev/yoli/pam/node/PermChecklistTest.kt
package dev.yoli.pam.node

object PermChecklist {
    /** 能弹系统框的那一组（PermGuide.DIRECT）合成一行：点一下，系统依次弹框 */
    const val RUNTIME = "runtime_perms"

    /** 清单的行序。助手配对排第一：配上之后其余几行 Familiar 自己开，用户不用再点 */
    val ORDER = listOf(PermGuide.PHONE_SHELL, RUNTIME, PermGuide.NOTIF_ACCESS, PermGuide.USAGE, PermGuide.BATTERY, PermGuide.A11Y, PermGuide.MIUI_POPUP)

    /** 这台手机上用得上的行（[applicable] 判断），保持 [ORDER]；[skippedShell] 为真把助手配对挪到最后（用户点了「不配对，逐项手动开」） */
    fun items(applicable: (String) -> Boolean, skippedShell: Boolean = false): List<String> {
        val shown = ORDER.filter(applicable)
        return if (skippedShell && PermGuide.PHONE_SHELL in shown) shown - PermGuide.PHONE_SHELL + PermGuide.PHONE_SHELL else shown
    }

    /** 弹框那一行的状态：这台手机上用得上的每一项都开了才算开 */
    fun runtimeState(keys: List<String>, on: (String) -> Boolean): PermGuide.State =
        if (keys.all(on)) PermGuide.State.On else PermGuide.State.Off

    /** 主按钮此刻是什么：去下一项 / 助手正在开权限（等）/ 还有没开的但都已去看过（再看一遍）/ 都弄完了 */
    sealed interface Action {
        data class Go(val item: String, val first: Boolean) : Action
        data object Wait : Action
        data object Retry : Action
        data object Done : Action
    }

    /**
     * [state] 每行此刻的状态；[visited] 这一轮已经跳去过的行；[busy] 助手正在用 shell 开权限（这时别的行会自己变，不用用户点）。
     * 读不到的行（Unknown，小米个别开关）去过一次就不再追，免得原地打转；确定没开（Off）的去过一次后让到后面，全走完仍没开才给「再看一遍」。
     */
    fun action(items: List<String>, state: (String) -> PermGuide.State, visited: Set<String>, busy: Boolean = false): Action {
        if (busy) return Action.Wait
        val todo = items.filter { state(it) != PermGuide.State.On }
        val next = todo.firstOrNull { it !in visited }
        return when {
            next != null -> Action.Go(next, first = visited.isEmpty())
            todo.any { state(it) == PermGuide.State.Off } -> Action.Retry
            else -> Action.Done
        }
    }

    /** 已开几项 / 一共几项（顶上那行进度） */
    fun counts(items: List<String>, state: (String) -> PermGuide.State): Pair<Int, Int> =
        items.count { state(it) == PermGuide.State.On } to items.size

    /** 助手配对那一行底下要不要展开三四步说明：它是当前要做的一项（下一项、或用户刚点进来过），且还没开 */
    fun showShellSteps(current: String?, state: PermGuide.State, visited: Boolean): Boolean =
        state != PermGuide.State.On && (current == PermGuide.PHONE_SHELL || visited)
}
