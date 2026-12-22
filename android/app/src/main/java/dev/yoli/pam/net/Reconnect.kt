// 手机任务回调 Core 时跨短暂断线重试：连接断开（disconnected）或还没连上（offline）时隔一秒再试，直到 [windowMs] 用完；
// 其余错误（超时、Core 拒绝）照常抛出。手机上的任务在断线期间不停，重连后接着要模型、等审批（bugs-0.3.9.2 A5 / A9）。纯 Kotlin。
package dev.yoli.pam.net

import kotlinx.coroutines.delay

object Reconnect {
    const val WINDOW_MS = 90_000L
    val TRANSIENT = setOf("offline", "disconnected")

    suspend fun <T> retrying(windowMs: Long = WINDOW_MS, now: () -> Long = System::currentTimeMillis, pause: suspend () -> Unit = { delay(1_000) },
                             block: suspend () -> T): T {
        val deadline = now() + windowMs
        while (true) {
            try {
                return block()
            } catch (e: RpcException) {
                if (e.code !in TRANSIENT || now() >= deadline) throw e
            }
            pause()
        }
    }
}
