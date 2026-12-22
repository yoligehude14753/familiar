// 重连退避：第一次立即重连（切网 / 闪断通常一次就回来），之后 0.5 s 起 ×2，上限 15 s，一直是 15 s（三端同一套：web net.ts、macOS ConnTimings）。
// 原来连续失败 10 次后改成每 60 s 一次：中继 / Cloudflare 卡一阵、恢复后最多再等一分钟才重试（2026-11-16 实测国内到中继握手 p90 约 6 s、health 成功率约 70%，
// 重试要勤，不能退到分钟级）。「不轰炸」靠抖动和每次尝试自带的 20 s 握手上限，不靠拉长间隔。（design.md §10.2；docs/archive/network-optimization.md §2.4）
// 抖动（jitter > 0）：每次等待在 [d × (1 − jitter), d] 里随机取，不超过原定值。中继 / Cloudflare 出一次问题，所有手机的 0 / 0.5 / 1 / 2 s … 是同一个节拍，
// 恢复的那一刻一起冲上去；错开后重连请求摊开。
// 纯 Kotlin，单元测试覆盖。连接成功（hello_ok）后 reset()。
package dev.yoli.pam.proto

class Backoff(
    private val initialMs: Long = 500,
    private val maxMs: Long = 15_000,
    private val firstImmediate: Boolean = true,
    private val factor: Double = 2.0,
    private val jitter: Double = 0.0,
    private val random: () -> Double = { Math.random() },
) {
    var attempt = 0
        private set

    /** 下一次重连前要等多久；调用一次算一次尝试。 */
    fun nextDelayMs(): Long {
        val n = attempt++
        if (firstImmediate && n == 0) return 0
        var d = initialMs.toDouble()
        val steps = if (firstImmediate) n - 1 else n
        for (i in 0 until steps) { d *= factor; if (d >= maxMs) { d = maxMs.toDouble(); break } } // 逐步封顶：attempt 很大时不会乘到溢出
        return jittered(d.toLong().coerceAtMost(maxMs))
    }

    private fun jittered(ms: Long): Long =
        if (jitter <= 0.0 || ms <= 0) ms else (ms * (1.0 - jitter * random().coerceIn(0.0, 1.0))).toLong()

    fun reset() {
        attempt = 0
    }
}
