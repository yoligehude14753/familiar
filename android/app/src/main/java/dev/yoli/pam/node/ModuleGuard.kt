// 高敏模块（node/PhoneModules）的执行守卫：开关判断和副作用之间隔着会等很久的挂起点（三档询问、系统授权框），
// 等之前查过「模块开着」不代表等完还开着（检查点和使用点分离，TOCTOU）。所以：
//   - NodeExecutor 给受模块管的命令装一个 [ModuleWatch]（按协程上下文传，并发的 invoke 各管各的）；
//   - 每个挂起点经 [ModuleGuard.waiting] 等：等的工夫里模块被关，立刻取消等待（确认框从队列撤下、询问通知收掉、没弹出的授权框作废），
//     回 module_disabled，不等用户点；等完再查一次；
//   - 审批之后、调具体命令之前 NodeExecutor 再 [ModuleWatch.requireOn] 一次，这是副作用前的最后判定；
//   - 已经在跑的长任务（phone.task）模块被关时经 [ModuleWatch.running] 请求它自己停下（不硬取消：短命令可能正在发短信，硬取消会把已发出的报成没发）。
// 没装 ModuleWatch 的调用（不受模块管的命令、点通知回到 App 弹授权框）照旧直接执行。单测 ModuleGuardTest
package dev.yoli.pam.node

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.coroutines.AbstractCoroutineContextElement
import kotlin.coroutines.CoroutineContext
import kotlin.coroutines.coroutineContext

/** moduleOn：这个模块开没开，要求订阅时先给出当前值（StateFlow / combine 都满足）；offError：模块关着时抛给 Core 的错误 */
class ModuleWatch(
    val moduleId: String,
    private val moduleOn: Flow<Boolean>,
    private val offError: () -> Throwable,
) : AbstractCoroutineContextElement(Key) {
    companion object Key : CoroutineContext.Key<ModuleWatch>

    suspend fun requireOn() {
        if (!moduleOn.first()) throw offError()
    }

    /** 挂起点：进来前、等完后各查一次；等的期间模块被关就取消 block 并抛 offError */
    suspend fun <T> waiting(block: suspend () -> T): T {
        requireOn()
        val turnedOff = AtomicBoolean(false)
        val outcome: Result<T>? = coroutineScope {
            val work = async { block() }
            val watcher = launch {
                moduleOn.first { on -> !on }
                turnedOff.set(true)
                work.cancel(CancellationException("module $moduleId turned off"))
            }
            try {
                Result.success(work.await())
            } catch (cancelled: CancellationException) {
                if (!turnedOff.get()) throw cancelled
                null
            } finally {
                watcher.cancel()
            }
        }
        if (outcome == null) throw offError()
        requireOn()
        return outcome.getOrThrow()
    }

    /** 副作用阶段：不打断 block；模块被关时调一次 onTurnedOff（请求能停的长任务自己收尾），block 照常跑完、照实回结果 */
    suspend fun <T> running(onTurnedOff: (() -> Unit)?, block: suspend () -> T): T {
        if (onTurnedOff == null) return block()
        return coroutineScope {
            val watcher = launch {
                moduleOn.first { on -> !on }
                onTurnedOff()
            }
            try { block() } finally { watcher.cancel() }
        }
    }
}

object ModuleGuard {
    /** 挂起点统一入口：当前协程装了 ModuleWatch 才受管。
     *  不能写成 `watch?.waiting(block) ?: block()`：block 本身可以返回 null（withTimeoutOrNull 到点），那样会再跑一遍 block、把等待翻倍 */
    suspend fun <T> waiting(block: suspend () -> T): T {
        val watch = coroutineContext[ModuleWatch] ?: return block()
        return watch.waiting(block)
    }
}
