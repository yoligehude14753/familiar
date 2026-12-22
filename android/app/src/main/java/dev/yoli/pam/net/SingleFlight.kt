// 同一个键同时只跑一次（FileTransfer 下载）。跑着时再来的调用方：join = true 排进等待表，跑完和第一个一起回调；
// join = false 照旧忽略（文件卡连点两下不重复打开）。聊天里的图片格在流式重组 / 列表回收时会被销毁重建，
// 新格子不 join 就永远等不到这次下载的结果，一直是灰块（A7）。纯 Kotlin，测试：SingleFlightTest
package dev.yoli.pam.net

import kotlinx.coroutines.ensureActive

class SingleFlight<K, T> {
    class Waiter<T>(val onDone: (T) -> Unit, val onError: (Throwable) -> Unit)

    private val running = HashMap<K, MutableList<Waiter<T>>>()

    /** true = 这个键没在跑，调用方要去真的执行；false = 已在跑（join 时已排进等待表） */
    @Synchronized fun begin(key: K, waiter: Waiter<T>, join: Boolean): Boolean {
        val list = running[key]
        if (list != null) { if (join) list += waiter; return false }
        running[key] = mutableListOf(waiter)
        return true
    }

    /** 跑完：取走并清掉这个键的全部等待者（含第一个），由调用方逐个回调 */
    @Synchronized fun finish(key: K): List<Waiter<T>> = running.remove(key).orEmpty()

    @Synchronized fun isRunning(key: K): Boolean = key in running

    /**
     * 挂起版：没在跑就自己跑 [block]，跑着就排进等待表、等那一次的结果（同一个键绝不并发跑两份）。
     * 起因：节点命令 photos.save 的 fetchNow 绕开了 [begin]，和用户点开 / 后台预取同时下同一个产物，两个写手追加同一份 .part，拼出坏文件。
     * 别的等待者的回调经 [deliver] 派发（FileTransfer 传主线程）；跑的人自己直接拿返回值 / 异常。
     * 跑的人被取消时，同样排队的挂起调用方不会跟着被取消，而是重新排队、由其中一个接手去跑。
     */
    suspend fun runOrJoin(key: K, deliver: suspend (() -> Unit) -> Unit = { it() }, block: suspend () -> T): T {
        while (true) {
            val mine = kotlinx.coroutines.CompletableDeferred<T>()
            val w = Waiter<T>({ mine.complete(it) }, { mine.completeExceptionally(it) })
            if (!begin(key, w, join = true)) {
                try { return mine.await() }
                catch (e: kotlinx.coroutines.CancellationException) {
                    kotlin.coroutines.coroutineContext.ensureActive() // 自己被取消：照常退出
                    continue                                          // 只是跑的人被取消：重新排队
                }
            }
            val r = runCatching { block() }
            val ws = finish(key)
            // 跑的人被取消时也要把结果交给等着的人，否则它们永远挂着
            kotlinx.coroutines.withContext(kotlinx.coroutines.NonCancellable) {
                deliver { r.fold({ v -> ws.forEach { it.onDone(v) } }, { e -> ws.forEach { it.onError(e) } }) }
            }
            return r.getOrThrow()
        }
    }
}
