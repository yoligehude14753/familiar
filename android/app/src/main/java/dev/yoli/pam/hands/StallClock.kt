// 手机任务卡住判定（T-170，D05 状态表 E10「运行中 5 分钟没有新进展 → 已结束（卡住了）」）：从上一次界面变了算起，
// 等用户回话 / 亲手做、等审批、来电让开、用户在用手机时让开的时间不算。两个引擎的规划循环每步开头看一次。纯 Kotlin。
package dev.yoli.pam.hands

import dev.yoli.pam.R

class StallClock(private val now: () -> Long, val limitMs: Long = LIMIT_MS) {
    private var from = now()

    /** 界面变了 / 用户回了话：重新计时 */
    fun moved() { from = now() }

    /** 这段时间在等别人，不算没进展 */
    fun credit(ms: Long) { if (ms > 0) from += ms }

    suspend fun <T> excluding(block: suspend () -> T): T {
        val t0 = now()
        try {
            return block()
        } finally {
            credit(now() - t0)
        }
    }

    val stalled: Boolean get() = now() - from >= limitMs

    companion object {
        const val LIMIT_MS = 5 * 60_000L
        /** 同一处（同一屏同一个动作）原样重试的次数：第一次不算，再试两次还不行就停（确认 §2.1 第 7 条） */
        const val RETRIES = 2

        /** 卡住收尾时给用户的那句（D05 结果说法表「卡住了」）；[where] 是「拼多多 · 订单列表」这类，读不到为 null */
        fun stuckLine(where: String?, step: Int): String =
            if (where.isNullOrBlank()) phoneText(R.string.phone_step_stuck, step, LIMIT_MS / 60_000)
            else phoneText(R.string.phone_step_stuck_at, where, step, LIMIT_MS / 60_000)

        fun retryLine(step: Int, action: String): String =
            phoneText(R.string.phone_step_retry_failed, step, RETRIES, action)

        /** 重试中推给聊天卡片的那句 */
        fun retrying(n: Int): String = phoneText(R.string.phone_step_retry, n, RETRIES)
    }
}
