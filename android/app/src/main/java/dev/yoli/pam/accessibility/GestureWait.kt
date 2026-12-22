// 手势派发的等待：调用方限时等结果。
// 手势是先 post 到主线程再派发的；主线程忙超过时限时，这一下过后才真派出去，和调用方的「没成」叠成重复点击（付款按钮上就是重复扣款）。
// 所以超时后还没轮到派发的，作废不再派（NOT_SENT）；已经派出去、到点还没回执的撤不回（系统没有取消接口），照实报「已派、没确认」（UNCONFIRMED），
// 不报成没做成——报成没成，上层会换通道再点一次或让模型重做（S15-F2）。纯 Kotlin，测试：GestureWaitTest。
package dev.yoli.pam.accessibility

import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger

object GestureWait {
    /** 一次手势的结局：没派出去 / 派了且系统回执完成 / 派了但系统回执取消或没收下 / 派了、到点没等到回执 */
    enum class Outcome { NOT_SENT, DONE, FAILED, UNCONFIRMED;
        /** 手势已经到了系统那边（可能已经点下去了）：上层不能再换通道补一下 */
        val delivered: Boolean get() = this == DONE || this == UNCONFIRMED
    }

    private const val PENDING = 0
    private const val SENT = 1
    private const val ABANDONED = 2

    /** 调用线程上最近一次手势的结局：Boolean 接口（dispatchTapOn 等）只回 delivered，要区分「已派未确认」的调用方紧接着读它（同一线程、中间不挂起）。 */
    private val last = ThreadLocal<Outcome>()

    fun lastOutcome(): Outcome? = last.get()

    /** 换通道之前清掉上一次的结局：没走无障碍手势（例如走了 shell 注入）时读到的是 null，不是上一下的残留 */
    fun clearLast() = last.remove()

    /** [post]：把派发动作放到要求的线程（主线程）；[send]：真派发，结果经 onDone 回，返回 false 表示系统没收下。 */
    fun await(post: (Runnable) -> Unit, timeoutMs: Long, send: (onDone: (Boolean) -> Unit) -> Boolean): Outcome {
        val done = CountDownLatch(1)
        val ok = AtomicBoolean(false)
        val state = AtomicInteger(PENDING)
        post(Runnable {
            if (!state.compareAndSet(PENDING, SENT)) return@Runnable
            val sent = send { r -> ok.set(r); done.countDown() }
            if (!sent) done.countDown()
        })
        val finished = done.await(timeoutMs, TimeUnit.MILLISECONDS)
        val outcome = when {
            finished -> if (ok.get()) Outcome.DONE else Outcome.FAILED
            state.compareAndSet(PENDING, ABANDONED) -> Outcome.NOT_SENT
            else -> Outcome.UNCONFIRMED
        }
        last.set(outcome)
        return outcome
    }
}
