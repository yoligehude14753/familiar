// 出处：nanoMuse android/src/android/app/src/main/java/com/openminis/app/diagnostics/EnvironmentBanner.kt、MemorySnapshot.kt（GPL-3.0-or-later，commit f86708a）
// 每次进程启动在落盘日志开头写两三行：机型 / ROM 版本号（Build.DISPLAY，MIUI、ColorOS 等的版本在这里）/ RAM / 堆上限 / 当前内存。
// 进程内存用 /proc/self/status 的 VmRSS：Debug.getNativeHeapAllocatedSize() 在部分 vivo ROM 上会报出几 GB 的假值，不能用来判断是不是被系统杀。
// 不记 IMEI、序列号、账号。
package dev.yoli.pam.diag

import android.app.ActivityManager
import android.content.Context
import android.os.Build
import java.io.File

object EnvBanner {
    fun log(ctx: Context) {
        try {
            val mb = 1024L * 1024L
            val rt = Runtime.getRuntime()
            val am = ctx.getSystemService(Context.ACTIVITY_SERVICE) as? ActivityManager
            val mi = ActivityManager.MemoryInfo().also { am?.getMemoryInfo(it) }
            val ver = runCatching { ctx.packageManager.getPackageInfo(ctx.packageName, 0).let { "${it.versionName} (${it.longVersionCode})" } }.getOrDefault("?")
            AppLog.i("Env", "app=$ver device=${Build.MANUFACTURER}/${Build.BRAND}/${Build.MODEL} android=${Build.VERSION.RELEASE} sdk=${Build.VERSION.SDK_INT} rom=${Build.DISPLAY}")
            AppLog.i("Env", "heapMaxMB=${rt.maxMemory() / mb} memoryClassMB=${am?.memoryClass ?: -1} ramMB=${mi.totalMem / mb} availMB=${mi.availMem / mb} lowMemory=${mi.lowMemory}")
            AppLog.i("Env", "memory ${memoryLine()}")
        } catch (t: Throwable) {
            AppLog.w("Env", "横幅失败", t)
        }
    }

    /** 当前进程内存一行：Java 堆、RSS、RSS 峰值（读不到写 -1） */
    fun memoryLine(): String {
        val rt = Runtime.getRuntime()
        val mb = 1024L * 1024L
        val s = runCatching { parseStatus(File("/proc/self/status").readLines()) }.getOrDefault(emptyMap())
        fun m(k: String) = s[k]?.let { it / 1024 } ?: -1
        return "javaHeapMB=${(rt.totalMemory() - rt.freeMemory()) / mb}/${rt.maxMemory() / mb} rssMB=${m("VmRSS")} peakRssMB=${m("VmHWM")}"
    }

    /** "/proc/self/status" 里 VmRSS / VmHWM 的 kB 数（纯逻辑，单测用） */
    internal fun parseStatus(lines: List<String>): Map<String, Long> = lines.mapNotNull { l ->
        val k = l.substringBefore(':')
        if (k != "VmRSS" && k != "VmHWM") null else l.filter { it.isDigit() }.toLongOrNull()?.let { k to it }
    }.toMap()
}
