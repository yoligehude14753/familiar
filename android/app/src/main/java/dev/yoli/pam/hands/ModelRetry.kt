// 手机操作器调模型遇到一时的故障：就地等一会儿再问同一步，不把整件任务判失败、不换引擎从头来。
// 出处：Mika core/src/main/kotlin/com/wangzan101/mika/core/agent/RetryPolicy.kt（Apache-2.0）：每次调用最多重试 3 次，指数退避 1→8 s（一半固定一半随机），
// 一件任务里花在等重试上的总时间不超过 5 分钟。一时的故障换成 Familiar 的 RPC 错误码：超时、断线、Core 调上游模型出错；额度、权限、请求不对再试也一样。纯 Kotlin。
package dev.yoli.pam.hands

import dev.yoli.pam.R
import dev.yoli.pam.net.RpcException
import java.io.IOException
import kotlin.random.Random

class ModelRetry(
    val maxRetries: Int = 3,
    private val baseMs: Long = 1_000,
    private val maxBackoffMs: Long = 8_000,
    val taskWaitBudgetMs: Long = 5 * 60_000,
    private val jitter: () -> Double = { Random.nextDouble() },
) {
    /** 这次调用已重试 [retriesSoFar] 次后又遇到 [e]、这件任务已为重试等了 [waitedMs]：返回再试前要等的毫秒数；不该再试为 null。 */
    fun delayFor(e: Throwable, retriesSoFar: Int, waitedMs: Long): Long? {
        if (retriesSoFar >= maxRetries || !transient(e)) return null
        val ceiling = minOf(maxBackoffMs, baseMs shl minOf(retriesSoFar, 20))
        val wait = ceiling / 2 + (ceiling / 2 * jitter().coerceIn(0.0, 1.0)).toLong()
        return wait.takeIf { waitedMs + it <= taskWaitBudgetMs }
    }

    /** 一件任务里调模型已经花在「失败的那几次 + 再试前的等待」上的毫秒数；两个引擎各持一份，跨步累计。 */
    class Spent { var ms = 0L }

    /** 带重试地问一次模型：失败那一次本身花的时间（超时就是整整 120 s）也记进 [spent]，和退避的等待一起算进 [taskWaitBudgetMs]，
     *  所以一件任务为重试最多耗 5 分钟，不会是「每次 120 s 超时 × 4 次 × 每一步」。两个引擎共用这一处，不各写一份循环。 */
    suspend fun <T> call(
        spent: Spent, now: () -> Long, sleep: suspend (Long) -> Unit,
        giveUp: () -> Boolean = { false }, onRetry: (Throwable, Long, Int) -> Unit = { _, _, _ -> },
        block: suspend () -> T,
    ): T {
        var tries = 0
        while (true) {
            val t0 = now()
            try {
                return block()
            } catch (e: Exception) {
                spent.ms += (now() - t0).coerceAtLeast(0)
                if (giveUp()) throw e
                val wait = delayFor(e, tries, spent.ms) ?: throw e
                tries++
                spent.ms += wait
                onRetry(e, wait, tries)
                sleep(wait)
            }
        }
    }

    companion object {
        fun failureMessage(error: Exception): String = phoneText(
            if ((error as? RpcException)?.code == "quota_exceeded") R.string.phone_step_quota
            else R.string.phone_step_model_failed
        )

        val TRANSIENT = setOf("timeout", "offline", "disconnected", "model_error", "internal", "rate_limited", "overloaded")

        fun transient(e: Throwable): Boolean = when (e) {
            is RpcException -> e.code in TRANSIENT
            is IOException -> true
            else -> false
        }
    }
}
