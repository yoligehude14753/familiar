package dev.yoli.pam

/**
 * hello 里上报的构建号（Core 的 devices.build 只认这一个来源，proto/CONTRACT.md「WebSocket 帧」）。
 *
 * 取的是**运行时真正装着的** versionCode（PackageManager），不是编译期常量 BuildConfig.VERSION_CODE：
 * 正常构建里两者相等，但只要机器上的包被换过（回滚到旧包、外壳重签、发版脚本另给了 versionCode），
 * 编译期常量就变成一个跟这台手机毫无关系的旧数字——那样设备页显示的版本永远对不上「设置 › 关于」。
 *
 * 读不到（PackageManager 抛异常 / 在测试 JVM 里没有 PackageManager）就上报 [UNKNOWN]，
 * 让 Core 照实记 unknown，而不是拿一个可能是旧的常量冒充这一版。
 */
object BuildStamp {
    const val UNKNOWN = "unknown"

    /** App.onCreate 里 [install] 一次就固定下来；换包会重启进程，所以进程活着的这段时间不会变。 */
    @Volatile
    var installedVersionCode: String = UNKNOWN
        private set

    fun install(ctx: android.content.Context) {
        installedVersionCode = read(ctx)
    }

    fun read(ctx: android.content.Context): String = runCatching {
        ctx.packageManager.getPackageInfo(ctx.packageName, 0).longVersionCode
    }.getOrNull()?.takeIf { it > 0 }?.toString() ?: UNKNOWN
}
