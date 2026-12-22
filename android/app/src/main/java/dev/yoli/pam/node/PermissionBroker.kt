// 运行时权限查询，以及经 MainActivity 弹系统授权框的通道（ensure）。
// 受限模式下节点命令第一次用到某项权限时经 ensure 弹框（NodeCtx.need → PermGuide.askOnce，每项只问一次）；点了后台授权通知回到 App 也经 ensure 弹框。
// 无限制模式不走这里：命令缺权限直接回 permission_denied。
// 「只问一次」要分清框到底弹没弹出来，所以 ensure 回四种结果（Outcome），真弹出来的那一刻另有 onShown 回调给调用方记账。
package dev.yoli.pam.node

import android.content.Context
import android.content.pm.PackageManager
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import java.util.concurrent.atomic.AtomicInteger

class PermissionBroker(private val ctx: Context) {
    /** 一次弹框申请。等着弹（WAITING）时申请方可以撤回；MainActivity 认领（claim）后才算弹出来，两边抢同一个状态，只有一边能赢 */
    class Ask(val perms: Array<String>, private val onShown: () -> Unit = {}) {
        val result = CompletableDeferred<Map<String, Boolean>>()
        private val state = AtomicInteger(WAITING)
        val shown: Boolean get() = state.get() == SHOWN

        /** 弹框的一方调：false = 申请方已经不等了，别弹 */
        fun claim(): Boolean = state.compareAndSet(WAITING, SHOWN).also { if (it) onShown() }

        /** 申请方调：true = 还没弹出来，这次作废 */
        fun withdraw(): Boolean = state.compareAndSet(WAITING, WITHDRAWN)

        private companion object { const val WAITING = 0; const val SHOWN = 1; const val WITHDRAWN = 2 }
    }

    enum class Outcome {
        /** 权限有了 */
        Granted,
        /** 框弹出来了，用户没给（或系统不再弹框、直接拒了） */
        Refused,
        /** 框弹出来了，到点用户还没点；框还开着 */
        NoAnswer,
        /** 框没弹出来：界面不在前台、被应用锁挡着、或者前一个框一直没答完 */
        NotShown,
    }

    // 用队列而不是 SharedFlow：点通知冷启动时申请可能早于 MainActivity 开始收，SharedFlow 没有订阅者时直接丢
    private val queue = Channel<Ask>(Channel.UNLIMITED)
    val asks: Flow<Ask> = queue.receiveAsFlow()

    private val attached = MutableStateFlow(false)
    /** MainActivity 处于 STARTED 时置 true。 */
    var uiAttached: Boolean
        get() = attached.value
        set(value) { attached.value = value }

    /** 正开着的那个系统框（一次只弹一个）。记在这里而不是 Activity 里：框开着时 Activity 被系统重建，结果回来仍交得到等着的那次申请 */
    private val open = MutableStateFlow<Ask?>(null)

    fun granted(p: String) = ContextCompat.checkSelfPermission(ctx, p) == PackageManager.PERMISSION_GRANTED

    /** 这几项权限的系统框是不是还开着、用户还没点 */
    fun dialogOpen(perms: List<String>): Boolean = open.value?.perms?.any { it in perms } == true

    /** MainActivity 弹框前调：等上一个框答完再认领；false = 申请方已经撤回，不弹 */
    suspend fun begin(ask: Ask): Boolean {
        open.first { it == null }
        if (!ask.claim()) return false
        open.value = ask
        return true
    }

    /** 系统框的结果回来了：交给等着的申请 */
    fun finish(res: Map<String, Boolean>) {
        open.value?.result?.complete(res)
        open.value = null
    }

    /** 弹框的 Activity 没了（任务被划掉、重新打开）：那个框的结果不会再回来，别让后面的申请一直等它 */
    fun abandon() = finish(emptyMap())

    /**
     * anyOf=true：任一权限给了就算通过（定位 fine/coarse）。
     * timeoutMs：等系统授权框的上限，调用方按 Core 剩下的预算给（三档询问已经用掉的要扣掉）。
     * onShown：框真的弹出来那一刻调（主线程）；没弹出来不调。
     */
    suspend fun ensure(perms: List<String>, anyOf: Boolean = false, timeoutMs: Long = 120_000, onShown: () -> Unit = {}): Outcome {
        fun ok() = if (anyOf) perms.any(::granted) else perms.all(::granted)
        if (ok()) return Outcome.Granted
        if (!uiAttached) return Outcome.NotShown
        val ask = Ask(perms.filterNot(::granted).toTypedArray(), onShown)
        queue.trySend(ask)
        val answered = try {
            // 命令所属的高敏模块在等框的工夫里被关（ModuleGuard）：不再等，没弹出来的作废；已弹出的系统框关不掉，用户点了也不执行
            ModuleGuard.waiting {
                withTimeoutOrNull(timeoutMs.coerceAtLeast(0)) {
                    coroutineScope {
                        // 还没弹出来界面就离开了前台：不再等（已经弹出来的照常等到点，用户可能马上回来点）
                        val left = launch { attached.first { !it }; if (ask.withdraw()) ask.result.complete(emptyMap()) }
                        try { ask.result.await() } finally { left.cancel() }
                    }
                }
            } != null
        } finally {
            ask.withdraw() // 到点或调用方被取消时还没弹：作废，MainActivity 之后收到也不弹
        }
        return when {
            ok() -> Outcome.Granted
            !ask.shown -> Outcome.NotShown
            answered -> Outcome.Refused
            else -> Outcome.NoAnswer
        }
    }
}
