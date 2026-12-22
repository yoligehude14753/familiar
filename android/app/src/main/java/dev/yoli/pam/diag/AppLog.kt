// 出处：nanoMuse android/src/android/app/src/main/java/com/openminis/app/logging/AppLogger.kt（GPL-3.0-or-later，commit f86708a）
// 手机端落盘日志：files/logs/yyyy-MM-dd.log 按天一个文件，保留 15 天，单日超过 4 MB 不再写（防刷爆存储）。
// 只记连接、前台服务、保活、崩溃这类诊断行，不记消息正文；用户报告问题且勾了「添加记录和诊断信息」时随报告传到自己的 Core，
// 或在「关于」/ 连不上时的「导出日志」经系统分享发出去（shareLogs）。
// 另起 logcat --pid=self 尾随，把 android.util.Log 也收进来：debug 包全部级别，release 包 I 及以上。
package dev.yoli.pam.diag

import android.content.Context
import android.util.Log
import java.io.File
import java.io.FileWriter
import java.io.PrintWriter
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

object AppLog {
    private const val TAG = "FamiliarLog"
    const val DIR = "logs"
    const val MAX_AGE_DAYS = 15
    const val MAX_DAY_BYTES = 4L * 1024 * 1024

    private val day = SimpleDateFormat("yyyy-MM-dd", Locale.US)
    private val stamp = SimpleDateFormat("HH:mm:ss.SSS", Locale.US)

    @Volatile private var dir: File? = null
    private var currentDate = ""
    private var writer: PrintWriter? = null
    private var written = 0L
    private var tailer: LogcatTailer? = null

    /** App.onCreate 最先调（安全模式也调）：建目录、删过期文件、写环境横幅 */
    fun init(ctx: Context, debug: Boolean) {
        val d = File(ctx.filesDir, DIR).also { it.mkdirs() }
        dir = d
        runCatching { prune(d, System.currentTimeMillis()) }
        i("App", "进程启动 pid=${android.os.Process.myPid()}")
        EnvBanner.log(ctx)
        tailer = LogcatTailer(if (debug) 'V' else 'I') { line -> writeRaw("[LOGCAT] $line") }.also { it.start() }
    }

    fun dir(ctx: Context): File = dir ?: File(ctx.filesDir, DIR)

    fun i(category: String, message: String) = log("I", category, message)
    fun w(category: String, message: String, t: Throwable? = null) = log("W", category, message + (t?.let { " — ${it.javaClass.simpleName}: ${it.message}" } ?: ""))

    private fun log(level: String, category: String, raw: String) {
        val message = LogRedact.clean(raw)
        // logcat 里的副本用 Familiar. 前缀，尾随时据此跳过，不重复写
        // 11-19 手机上整份 logcat 找不到一条 Familiar.* 行（原因没查清），所以另发一份固定明文 tag（和 PamDataBackfill 同样写法）：tag=FamiliarLog，正文带 [类别]
        val line = "[$category] $message"
        if (level == "W") { Log.w("Familiar.$category", message); Log.w(TAG, line) } else { Log.i("Familiar.$category", message); Log.i(TAG, line) }
        val now = Date()
        writeLine(now, "[${stamp.format(now)}] [$level] [$category] $message")
    }

    private fun writeRaw(line: String) {
        val tag = line.substringAfter('/', "").substringBefore('(').trim()
        if (tag.startsWith("Familiar.") || tag == TAG) return
        writeLine(Date(), LogRedact.clean(line))
    }

    @Synchronized
    private fun writeLine(now: Date, line: String) {
        val d = dir ?: return
        try {
            val today = day.format(now)
            if (today != currentDate || writer == null) {
                writer?.close()
                val f = File(d, "$today.log")
                written = if (f.isFile) f.length() else 0L
                writer = PrintWriter(FileWriter(f, true))
                currentDate = today
            }
            if (written > MAX_DAY_BYTES) return
            writer!!.println(line)
            writer!!.flush()
            written += line.length + 1
        } catch (_: Exception) {
            // 写不了就算了：不能反过来打 logcat，否则尾随时会循环
        }
    }

    /** 报告问题时附上的日志：最近 [days] 天的日记录 + 7 天内的崩溃记录，拼成一份，总量截到 [maxBytes]（从新往旧，旧的先丢） */
    fun bundle(ctx: Context, now: Long = System.currentTimeMillis(), days: Int = 2, maxBytes: Int = 3 * 1024 * 1024): String {
        val files = pickForReport(dir(ctx).listFiles()?.toList().orEmpty(), now, days)
        val sb = StringBuilder()
        for (f in files) {
            val text = runCatching { f.readText() }.getOrNull() ?: continue
            val chunk = "===== ${f.name} =====\n$text\n"
            if (sb.length + chunk.length > maxBytes) { sb.append(chunk.takeLast((maxBytes - sb.length).coerceAtLeast(0))); break }
            sb.append(chunk)
        }
        return sb.toString()
    }

    /** 选哪些文件进报告（纯逻辑）：崩溃记录（crash-*.log，7 天内）在前，日记录（yyyy-MM-dd.log，最近 days 天）在后，都按新到旧 */
    internal fun pickForReport(all: List<File>, now: Long, days: Int): List<File> {
        val crashes = all.filter { it.name.startsWith(CrashGuard.PREFIX) && now - it.lastModified() < 7 * DAY_MS }.sortedByDescending { it.name }
        val daily = all.filter { DAILY.matches(it.name) && now - it.lastModified() < days * DAY_MS }.sortedByDescending { it.name }
        return crashes + daily
    }

    internal fun prune(d: File, now: Long) {
        val cutoff = now - MAX_AGE_DAYS * DAY_MS
        d.listFiles()?.forEach { if (it.lastModified() < cutoff) it.delete() }
    }

    private const val DAY_MS = 24L * 60 * 60 * 1000
    private val DAILY = Regex("""\d{4}-\d{2}-\d{2}\.log""")
}
