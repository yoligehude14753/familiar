// Core 的钟（G-C8-07）：hello_ok.now_ms 到时记下 Core 钟减本机钟，事件的 ts_ms 是 Core 钟，「10 分钟内的事件才弹」按 Core 钟比，
// 手机钟快慢多少都不影响（快了一条不弹、慢了把补推的历史当新事件弹）。旧 Core 不给 now_ms 时差为 0，照旧按本机钟。
package dev.yoli.pam.net

object CoreClock {
    /** 只为这么久以内的事件弹通知，防重连补推（三端统一 10 分钟） */
    const val FRESH_MS = 10 * 60_000L

    @Volatile var skewMs = 0L
        private set

    fun note(coreNowMs: Long?, localNow: Long = System.currentTimeMillis()) {
        skewMs = if (coreNowMs != null && coreNowMs > 0) coreNowMs - localNow else 0L
    }

    /** 现在 Core 那边几点（毫秒） */
    fun now(localNow: Long = System.currentTimeMillis()): Long = localNow + skewMs

    /** 这个事件是不是 10 分钟内的；不带 ts_ms 的当旧事件 */
    fun fresh(tsMs: Long?, localNow: Long = System.currentTimeMillis()): Boolean = tsMs != null && now(localNow) - tsMs < FRESH_MS
}
