// 思路出自 nanoMuse android/src/android/app/src/main/java/com/openminis/app/service/AgentForegroundService.kt acquireWakeLock（GPL-3.0-or-later，commit f86708a）
// 手上有活时持 PARTIAL_WAKE_LOCK：执行 Core 发来的节点命令、附件上传、文件卡下载。息屏后 CPU 不打盹，命令不会因为读超时被 Core 判死。
// 只在有活时持：常驻连接本身不持（那样整夜耗电）。计数从 0 到 1 时拿锁、回到 0 时放（finally 里，异常、取消都放）；
// 锁本身不计数，最后一个工作 scope 结束才释放。不跟前台服务的生命周期走：服务没起来时保活 Worker 的短连接也会执行命令。
package dev.yoli.pam.service

import android.content.Context
import android.os.PowerManager
import dev.yoli.pam.diag.AppLog

object WakeHold {
    private const val NAME = "familiar:node"

    /** 计数（纯逻辑，单测用）：0→1 调 onFirst，1→0 调 onLast */
    class Counter(private val onFirst: () -> Unit, private val onLast: () -> Unit) {
        var holders = 0
            private set
        @Synchronized fun enter() { if (holders++ == 0) onFirst() }
        @Synchronized fun exit() { if (holders == 0) return; if (--holders == 0) onLast() }
    }

    @Volatile private var lock: PowerManager.WakeLock? = null
    @Volatile private var app: Context? = null

    private val counter = Counter(
        onFirst = {
            runCatching {
                val l = lock ?: (app!!.getSystemService(Context.POWER_SERVICE) as PowerManager)
                    .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, NAME).apply { setReferenceCounted(false) }.also { lock = it }
                l.acquire()
                AppLog.i("Wake", "持唤醒锁")
            }.onFailure { AppLog.w("Wake", "拿唤醒锁失败", it) }
        },
        onLast = {
            runCatching { lock?.takeIf { it.isHeld }?.release(); AppLog.i("Wake", "放唤醒锁") }
        },
    )

    inline fun <T> hold(ctx: Context, block: () -> T): T {
        enter(ctx)
        try { return block() } finally { exit() }
    }

    suspend fun <T> during(ctx: Context, block: suspend () -> T): T {
        enter(ctx)
        try { return block() } finally { exit() }
    }

    fun enter(ctx: Context) {
        if (app == null) app = ctx.applicationContext
        counter.enter()
    }

    fun exit() = counter.exit()
}
