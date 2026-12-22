// 出处：nanoMuse android/src/android/app/src/main/java/com/openminis/app/crash/CrashFrequencyDetector.kt（GPL-3.0-or-later，commit f86708a）
// 崩溃记录与安全模式：未捕获异常写 files/logs/crash-<时刻>.log（不引 ACRA、不外发），再交回系统默认处理。
// 启动时数 1 小时内、且晚于用户上次「继续打开」和本包最近一次安装 / 更新的崩溃记录，≥2 次就进安全模式：Graph 不初始化，前台服务只满足前台化时限后立即退出、
// 开机广播和保活 Worker 不拉服务，主界面只显示「最近连续崩溃」页（分享记录 / 继续打开）。
// 否则 START_STICKY + 开机广播 + 保活 Worker 会把一个启动就崩的进程无限重拉，用户只能卸载。
package dev.yoli.pam.diag

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.os.Build
import androidx.core.app.NotificationCompat
import dev.yoli.pam.R
import java.io.File
import java.io.PrintWriter
import java.io.StringWriter
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

object CrashGuard {
    const val PREFIX = "crash-"
    const val WINDOW_MS = 60L * 60 * 1000
    const val THRESHOLD = 2
    private const val PREFS = "pam_crash"
    private const val KEY_DISMISSED_AT = "dismissed_at"

    @Volatile var safeMode = false
        private set
    @Volatile private var installed = false

    /** 装未捕获异常处理：先写崩溃记录，再交给原来的处理器（系统照常结束进程） */
    fun install(ctx: Context) {
        if (installed) return
        installed = true
        val app = ctx.applicationContext
        val prev = Thread.getDefaultUncaughtExceptionHandler()
        Thread.setDefaultUncaughtExceptionHandler { t, e ->
            runCatching { write(app, t, e) }
            prev?.uncaughtException(t, e)
        }
    }

    private fun write(ctx: Context, t: Thread, e: Throwable) {
        val dir = AppLog.dir(ctx).also { it.mkdirs() }
        val now = Date()
        val st = StringWriter().also { e.printStackTrace(PrintWriter(it)) }.toString()
        val ver = runCatching { ctx.packageManager.getPackageInfo(ctx.packageName, 0).let { "${it.versionName} (${it.longVersionCode})" } }.getOrDefault("?")
        File(dir, PREFIX + SimpleDateFormat("yyyy-MM-dd_HH-mm-ss", Locale.US).format(now) + ".log").writeText(buildString {
            appendLine("=== Familiar crash ===")
            appendLine("time: ${SimpleDateFormat("yyyy-MM-dd HH:mm:ss.SSS Z", Locale.US).format(now)}")
            appendLine("app: $ver")
            appendLine("device: ${Build.MANUFACTURER} ${Build.MODEL} android=${Build.VERSION.RELEASE} sdk=${Build.VERSION.SDK_INT} rom=${Build.DISPLAY}")
            appendLine("thread: ${t.name}")
            appendLine("memory: ${runCatching { EnvBanner.memoryLine() }.getOrDefault("?")}")
            appendLine()
            append(st)
        })
    }

    /** App.onCreate 调：按磁盘上的崩溃记录决定这次进程是不是安全模式 */
    fun evaluate(ctx: Context, now: Long = System.currentTimeMillis()) {
        val times = AppLog.dir(ctx).listFiles { f -> f.name.startsWith(PREFIX) }?.map { it.lastModified() }.orEmpty()
        // 装了新版本（OTA 修好了）之前的崩溃不算：起点取「继续打开」和本包安装 / 更新时刻里较晚的
        val updated = runCatching { ctx.packageManager.getPackageInfo(ctx.packageName, 0).lastUpdateTime }.getOrDefault(0L)
        val dismissed = maxOf(updated, runCatching { ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getLong(KEY_DISMISSED_AT, 0L) }.getOrDefault(0L))
        safeMode = shouldSafeMode(times, now, dismissed)
        if (safeMode) AppLog.w("Crash", "1 小时内崩溃 ${times.count { it > now - WINDOW_MS && it > dismissed }} 次，进入安全模式")
    }

    /** 纯逻辑：窗口内、且晚于上次「继续打开」的崩溃 ≥ THRESHOLD 次 */
    internal fun shouldSafeMode(crashTimes: List<Long>, now: Long, dismissedAt: Long): Boolean =
        crashTimes.count { it > now - WINDOW_MS && it > dismissedAt } >= THRESHOLD

    /** 用户点「继续打开」：之前的崩溃记录不再算数，退出安全模式（调用方随后初始化 Graph、重建界面） */
    fun continueNormally(ctx: Context, now: Long = System.currentTimeMillis()) {
        runCatching { ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putLong(KEY_DISMISSED_AT, now).commit() }
        runCatching { ctx.getSystemService(NotificationManager::class.java).cancel(NOTIFY_ID) }
        safeMode = false
        AppLog.i("Crash", "用户选择继续打开，退出安全模式")
    }

    const val NOTIFY_ID = 4_100_001
    private const val CH_SAFE = "safe_mode"

    /** 后台入口（开机广播、保活 Worker、前台服务）因为安全模式什么都没跑：发一条通知说明（原则 22），点开是安全模式页（原因 + 「继续打开」）。
     *  同一个 id，反复调用只是替换、不重复响 */
    fun notifyBlocked(ctx: Context) {
        if (!safeMode) return
        runCatching {
            val nm = ctx.getSystemService(NotificationManager::class.java)
            nm.createNotificationChannel(NotificationChannel(CH_SAFE, ctx.getString(R.string.crash_safe_channel), NotificationManager.IMPORTANCE_DEFAULT))
            val open = PendingIntent.getActivity(ctx, NOTIFY_ID, Intent(ctx, dev.yoli.pam.MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
            val text = ctx.getString(R.string.crash_safe_notify)
            nm.notify(NOTIFY_ID, NotificationCompat.Builder(ctx, CH_SAFE).setSmallIcon(R.drawable.ic_stat)
                .setContentTitle(ctx.getString(R.string.crash_safe_title)).setContentText(text)
                .setStyle(NotificationCompat.BigTextStyle().bigText(text))
                .setContentIntent(open).setAutoCancel(true).setOnlyAlertOnce(true).build())
            AppLog.i("Crash", "安全模式：已发通知说明后台没在跑")
        }
    }

    /** 最近一次崩溃的原因（安全模式页显示）：最新那份记录里异常的第一行；读不到 null */
    fun lastReason(ctx: Context): String? = runCatching {
        AppLog.dir(ctx).listFiles { f -> f.name.startsWith(PREFIX) }?.maxByOrNull { it.lastModified() }?.readText()?.let(::reasonOf)
    }.getOrNull()

    /** 纯逻辑：崩溃记录里空行之后第一行就是异常（类名: 消息），太长截断 */
    internal fun reasonOf(log: String): String? {
        val lines = log.lines()
        val i = lines.indexOfFirst { it.isBlank() }
        val first = lines.drop(if (i < 0) 0 else i + 1).firstOrNull { it.isNotBlank() }?.trim() ?: return null
        return if (first.length > REASON_MAX) first.take(REASON_MAX) + "…" else first
    }
    private const val REASON_MAX = 200
}
