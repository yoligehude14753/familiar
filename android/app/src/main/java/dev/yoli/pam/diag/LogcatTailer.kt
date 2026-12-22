// 出处：nanoMuse android/src/android/app/src/main/java/com/openminis/app/logging/LogcatTailer.kt（GPL-3.0-or-later，commit f86708a）
// 起 logcat --pid=<自己> 子进程逐行读，把 android.util.Log 的输出也收进落盘日志。读自己进程的日志不需要权限。
// 发出去的 release 包也起（adb run-as 用不了，用户导出的日志是唯一来源），只收 I 及以上；debug 包收全部。
package dev.yoli.pam.diag

import java.io.BufferedReader
import java.io.InputStreamReader

internal class LogcatTailer(private val minLevel: Char, private val sink: (String) -> Unit) {
    private var process: Process? = null
    @Volatile private var stopping = false

    @Synchronized
    fun start() {
        if (process != null) return
        stopping = false
        try {
            // -T 1 从最新一行起；逐帧刷屏、对诊断没用的三个框架 tag 静音
            val pid = android.os.Process.myPid().toString()
            val p = ProcessBuilder(args(pid, minLevel)).redirectErrorStream(true).start()
            process = p
            val reader = BufferedReader(InputStreamReader(p.inputStream, Charsets.UTF_8))
            Thread({
                try {
                    while (true) {
                        val l = reader.readLine() ?: break
                        if (stopping) break
                        if (l.startsWith("---------")) continue
                        try { sink(l) } catch (_: Throwable) {}
                    }
                } catch (_: Throwable) {
                } finally {
                    try { reader.close() } catch (_: Throwable) {}
                }
            }, "LogcatTailer").apply { isDaemon = true; start() }
        } catch (_: Exception) {
            process = null
        }
    }

    companion object {
        fun args(pid: String, minLevel: Char) = listOf("logcat", "-v", "time", "-T", "1", "--pid=$pid",
            "View:S", "ViewRootImpl:S", "BLASTBufferQueue_Java:S", "*:$minLevel")
    }

    @Synchronized
    fun stop() {
        stopping = true
        try { process?.destroy() } catch (_: Throwable) {}
        process = null
    }
}
