// 一件手机任务用的副屏（照 Mika cap/phone/TaskEnvironment.kt + a11y/AndroidScreen.kt 的做法，Apache-2.0，commit 7172c91；缩成一个类）：
// shell 助手建一块虚拟屏（画面进本进程的 ImageReader），App 由 shell 启动到这块屏上，读屏用 Familiar 自己的无障碍服务读这块屏的窗口，
// 点按 / 划动 / 返回由 shell 注入到这块屏；用户的主屏不被占，也不经过小米「关联启动 / 后台弹出界面」那一层（启动方是 shell）。
// 任务要交给用户（登录、验证码、系统授权框）时 handToUser() 把副屏上的任务挪到主屏；任务结束 close() 放掉屏，留在屏上的 App 随屏关闭。
// 不含 Mika 的这些部分（本项目未采用）：分身用户、任务结束后按规则留 App（AppsAfterTaskEnd）、DeviceStateWatcher（锁屏 / 任务被用户挪走的监视）、静音、屏方向纠正。
// 划动取点是纯逻辑（AgentScreen.stroke），测试：android/app/src/test/java/dev/yoli/pam/hands/shell/ShellChannelTest.kt
// 启动后的等待（awaitTop 先问 shell 这块屏最上面的任务、awaitSettled 等界面安静、awaitFrame 等第一帧）照 Mika AndroidScreen.awaitOpened / waitStable 与
// selfcheck/AndroidSelfCheck.awaitFrame；纯逻辑部分（awaitQuiet、awaitFrame）测试：android/app/src/test/java/dev/yoli/pam/hands/display/AgentScreenWaitTest.kt
package dev.yoli.pam.hands.display

import dev.yoli.pam.R
import dev.yoli.pam.hands.phoneText
import dev.yoli.pam.hands.phoneAppName
import android.content.Context
import android.graphics.Bitmap
import android.hardware.display.DisplayManager
import android.os.Build
import android.os.SystemClock
import android.util.DisplayMetrics
import android.util.Log
import android.view.Display
import android.view.KeyEvent
import android.view.WindowManager
import android.view.accessibility.AccessibilityWindowInfo
import dev.yoli.pam.accessibility.PamAccessibilityService
import dev.yoli.pam.hands.shell.ShellChannel
import dev.yoli.pam.hands.shell.ShellClip
import dev.yoli.pam.hands.shell.ShellService
import dev.yoli.pam.shell.IPamShell
import kotlinx.coroutines.delay
import java.io.ByteArrayOutputStream
import java.util.concurrent.atomic.AtomicLong

class AgentScreen private constructor(private val shell: IPamShell, private val display: AgentDisplay) {
    val displayId: Int get() = display.displayId
    val width: Int get() = display.width
    val height: Int get() = display.height

    /** 这块屏上的无障碍窗口。 */
    fun windows(svc: PamAccessibilityService): List<AccessibilityWindowInfo> = windowsOrNull(svc).orEmpty()

    internal fun windowsOrNull(svc: PamAccessibilityService): List<AccessibilityWindowInfo>? =
        if (Build.VERSION.SDK_INT >= 30) svc.windowsOnAllDisplays.get(displayId).orEmpty() else null

    /**
     * 在这块屏上点一下，按住 [pressMs]。通道照 Mika AndroidScreen.touch 的顺序：无障碍手势（指定这块屏）→ 内置助手按真实时长注入一笔（手指类型）→ 一对注入。
     * 只用一对注入时，按下和抬起是同一毫秒发出、指针类型未知：12306 车站选择页这类内嵌网页（UC 内核）收到了也不当点击（真机 11-11：系统三次都记了注入，页面没动）。
     */
    fun tap(x: Int, y: Int, pressMs: Long = TAP_PRESS_MS, svc: PamAccessibilityService? = PamAccessibilityService.get()): Boolean = firstDelivered(
        { svc?.dispatchTapOn(displayId, x, y, pressMs) == true },
        { runCatching { shell.injectStroke(displayId, intArrayOf(x, x), intArrayOf(y, y), longArrayOf(0, pressMs)) }.getOrDefault(false) },
        { runCatching { shell.injectTap(displayId, x, y) }.getOrDefault(false) },
    )

    /**
     * 往这块屏上拿着输入焦点的框里打字（节点树里看不到那个框：内嵌网页、自绘输入框）。先交给内置助手（ASCII 逐键、其余剪贴板粘贴后还原）；
     * 助手是旧版本（没有 typeText）时，ASCII 退回 shell 的 `input text`，其余做不了。返回 ShellClip 的四种结果。
     */
    fun typeText(text: String): Int {
        val r = runCatching { shell.typeText(displayId, text) }.getOrDefault(ShellClip.NOT_SENT)
        if (r != ShellClip.NOT_SENT) return r
        val cmd = ShellClip.inputCommand(displayId, text) ?: return ShellClip.NOT_SENT
        return if (runCatching { shell.runCommand(cmd).getInt("exitCode", -1) }.getOrDefault(-1) == 0) ShellClip.DISPATCHED else ShellClip.NOT_SENT
    }

    /**
     * 在这块屏上划一笔。通道顺序同 [tap]：无障碍手势（指定这块屏）→ 内置助手注入一笔手指。
     * 只走注入时，12306 车次列表这类内嵌网页（UC 内核）不跟着动（真机 0.3.9.78：往下滑三次、屏幕一点没变，点击有同样的毛病，改了通道才好）。
     */
    fun swipe(x1: Int, y1: Int, x2: Int, y2: Int, ms: Long = 400, svc: PamAccessibilityService? = PamAccessibilityService.get()): Boolean = firstDelivered(
        { svc?.dispatchSwipeOn(displayId, x1, y1, x2, y2, ms) == true },
        { runCatching { val (xs, ys, ts) = stroke(x1, y1, x2, y2, ms); shell.injectStroke(displayId, xs, ys, ts) }.getOrDefault(false) },
    )

    fun back(): Boolean = key(KeyEvent.KEYCODE_BACK)
    fun enter(): Boolean = key(KeyEvent.KEYCODE_ENTER)
    private fun key(code: Int): Boolean = runCatching { shell.injectKey(displayId, code) }.getOrDefault(false)

    /** 把 [pkg] 启动到这块屏上。它正在主屏前台时把那个任务挪过来接着做（用户点名让 Familiar 操作它）。返回 ShellService.START_*。 */
    fun open(pkg: String): Int = runCatching {
        val r = shell.startApp(displayId, pkg)
        if (r != ShellService.START_IN_USE_ON_MAIN) return@runCatching r
        val task = shell.topTaskId(Display.DEFAULT_DISPLAY)
        if (task >= 0 && shell.packageOfTask(task) == pkg && shell.moveTask(task, displayId)) ShellService.START_OK else r
    }.getOrDefault(ShellService.START_ERROR)

    /**
     * 和用户同时用手机（T-030）：[pkg] 正开在用户的屏幕前台、他在用时不挪走——等他离开它或不用手机（[share] 推一句进展），再挪过来从他停下的那一页接着做。
     * 没给 [share] 同 [open]。等不到（被喊停、等太久）回 START_IN_USE_ON_MAIN。
     */
    suspend fun openShared(pkg: String, label: String, share: dev.yoli.pam.hands.MainYield?): Int {
        val r = runCatching { shell.startApp(displayId, pkg) }.getOrDefault(ShellService.START_ERROR)
        if (r != ShellService.START_IN_USE_ON_MAIN || share == null) return if (r == ShellService.START_IN_USE_ON_MAIN) open(pkg) else r
        if (!share.userIdle()) {
            share.note(phoneText(R.string.phone_step_app_busy, phoneAppName(label)))
            if (!share.awaitFree { mainTopPackage() != pkg }) return ShellService.START_IN_USE_ON_MAIN
            if (mainTopPackage() != pkg) return runCatching { shell.startApp(displayId, pkg) }.getOrDefault(ShellService.START_ERROR)
        }
        return open(pkg) // 他不用手机了（锁屏、放下）：把那个任务挪过来，页面还在
    }

    /** 主屏最上面的任务所在的包。 */
    fun mainTopPackage(): String? = runCatching {
        shell.topTaskId(Display.DEFAULT_DISPLAY).takeIf { it >= 0 }?.let(shell::packageOfTask)
    }.getOrNull()

    /** 这块屏上的 App 被用户拿到主屏了（屏上没有任务、主屏最上面是它；Familiar 自己交给用户的不算）。 */
    fun takenAway(pkg: String): Boolean = handed == null && topTaskPackage() == null && mainTopPackage() == pkg

    /**
     * 把这块屏上的 App 还回最近任务（T-030）：挪到主屏，再把用户原来最上面的任务放回最前面。会闪一下，
     * 所以任务结束时默认不调（TaskEndScreen：App 留在后台屏上随屏关闭），只有用户明确要看才调；助手是旧版本（没有 moveTaskToFront）时不挪。
     */
    fun returnToRecents(): Boolean = runCatching {
        val task = shell.topTaskId(displayId).takeIf { it >= 0 } ?: return@runCatching false
        val prev = shell.topTaskId(Display.DEFAULT_DISPLAY)
        if (!shell.moveTaskToFront(-1)) return@runCatching false // 旧助手没有这个方法（读到 false）：不挪
        if (!shell.moveTask(task, Display.DEFAULT_DISPLAY)) return@runCatching false
        if (prev >= 0 && prev != task) shell.moveTaskToFront(prev)
        true
    }.getOrDefault(false)

    /** 后台巡视用（hands/watch/）：把 [pkg] 启动到这块屏上，它正在主屏前台时不挪、直接回 START_IN_USE_ON_MAIN。 */
    fun openQuiet(pkg: String): Int = runCatching { shell.startApp(displayId, pkg) }.getOrDefault(ShellService.START_ERROR)
    /** 把链接 [uri]（指定由 [pkg] 打开）启动到这块屏上。返回 ShellService.START_*；助手是旧版本（没有这个方法）时为 START_ERROR。 */
    fun openLink(uri: String, pkg: String?): Int = runCatching { shell.startLink(displayId, uri, pkg) }.getOrDefault(ShellService.START_ERROR)

    /** 这块屏最上面的任务所在的包；屏上没有任务或问不到为 null。 */
    fun topPackage(): String? = topTaskPackage()

    private fun topTaskPackage(): String? = runCatching {
        shell.topTaskId(displayId).takeIf { it >= 0 }?.let(shell::packageOfTask)?.takeIf { it.isNotBlank() }
    }.getOrNull()

    /** 等 [pkg] 到这块屏的最上面：先问 shell 最上面的任务，问不到任务时退回看无障碍读到的最上面的窗口（[top]）；返回最后看到的最上面的包。 */
    suspend fun awaitTop(svc: PamAccessibilityService, pkg: String, tries: Int = 40, top: (List<AccessibilityWindowInfo>) -> String?): String? {
        var seen: String? = null
        repeat(tries) {
            seen = topTaskPackage() ?: top(windows(svc))
            if (seen == pkg) return seen
            delay(200)
        }
        return seen
    }

    /** 启动后等界面安静下来再读屏：[pkg] 连续 [QUIET_MS] 没有无障碍事件，最多等 [SETTLE_CAP_MS]（冷启动的开屏页、第一帧还没画出来时不急着读）。 */
    suspend fun awaitSettled(svc: PamAccessibilityService, pkg: String): Boolean {
        val last = AtomicLong(SystemClock.uptimeMillis())
        val mark: (PamAccessibilityService.RecordedEvent) -> Unit = { if (it.packageName == pkg) last.set(SystemClock.uptimeMillis()) }
        svc.addEventListener(mark)
        return try {
            awaitQuiet(QUIET_MS, SETTLE_CAP_MS, SystemClock::uptimeMillis, { delay(it) }, last::get)
        } finally {
            svc.removeEventListener(mark)
        }
    }

    /** 最新一帧，宽缩到 [maxWidth] 以内；还没有画面为 null。调用方负责 recycle。 */
    fun frame(maxWidth: Int = Int.MAX_VALUE): Bitmap? {
        val bmp = display.latestFrameBitmap() ?: return null
        if (bmp.width <= maxWidth) return bmp
        val small = Bitmap.createScaledBitmap(bmp, maxWidth, (bmp.height.toLong() * maxWidth / bmp.width).toInt().coerceAtLeast(1), true)
        if (small !== bmp) bmp.recycle()
        return small
    }

    fun jpeg(maxWidth: Int = 720, quality: Int = 70): ByteArray? {
        val bmp = frame(maxWidth) ?: return null
        return try { ByteArrayOutputStream().also { bmp.compress(Bitmap.CompressFormat.JPEG, quality, it) }.toByteArray() } finally { bmp.recycle() }
    }

    /** 交给用户时挪到主屏的那个任务和它的包；用户交还后 [takeBack] 挪回来。 */
    private var handed: Pair<Int, String>? = null

    /** 把这块屏最上面的任务挪到主屏，交给用户接着做；返回挪过去的包名，屏上没有任务或没挪成为 null。已经挪过去的再调一次照样回它。
     *  moveTask 回 true 不算数，要看到主屏最上面就是它才算挪成（11-11 真机：回了成功，任务仍在虚拟屏上）；没挪成就挪回这块屏，不留在半路。 */
    suspend fun handToUser(): String? {
        handed?.let { return it.second }
        val task = runCatching { shell.topTaskId(displayId) }.getOrDefault(-1)
        if (task < 0) return null
        val pkg = runCatching { shell.packageOfTask(task) }.getOrNull().orEmpty()
        if (!runCatching { shell.moveTask(task, Display.DEFAULT_DISPLAY) }.getOrDefault(false)) return null
        if (awaitOnMain(task)) return pkg.also { handed = task to it; current = this }
        Log.w(TAG, "task $task did not reach the main display; moving it back to $displayId")
        runCatching { shell.moveTask(task, displayId) }
        return null
    }

    private suspend fun awaitOnMain(task: Int): Boolean {
        repeat(MOVE_CHECKS) {
            if (runCatching { shell.topTaskId(Display.DEFAULT_DISPLAY) }.getOrDefault(-1) == task) return true
            delay(MOVE_CHECK_MS)
        }
        return false
    }

    /** 用户做好了（点了「好了」）：把交出去的任务从主屏挪回这块屏接着做；用户已经把它关了时返回 false，下一步照常看屏（多半要重新打开 App）。 */
    fun takeBack(): Boolean {
        val (task, _) = handed ?: return false
        handed = null
        if (current === this) current = null
        return runCatching { shell.moveTask(task, displayId) }.getOrDefault(false)
    }

    /** 把交出去的那一页放到主屏最前面（它此刻多半被 Familiar 盖在下面）。没交出去的、助手没有 moveTaskToFront、没放成都回 false。 */
    fun showHanded(): Boolean {
        val (task, _) = handed ?: return false
        return runCatching { shell.moveTaskToFront(task) }.getOrDefault(false)
    }

    fun close() {
        display.release()
        if (current === this) current = null
    }

    companion object {
        private const val TAG = "PamAgentScreen"

        /** 眼下已交给用户的那一页所在的屏（任务卡「我来处理」要把那一页带到前台；没有交出去的为 null） */
        @Volatile var current: AgentScreen? = null

        /**
         * 「我来处理」：把交出去的那一页带到前台，返回是不是成了。[front] 是 [showHanded] 的结果。
         * 没带成才退回「Familiar 退到后台」（[sendFamiliarAway]），这是兜底：退到后台露出什么取决于最近任务，不保证是那一页。
         */
        fun bringHandedPage(front: () -> Boolean = { current?.showHanded() == true }, sendFamiliarAway: () -> Unit): Boolean =
            front().also { if (!it) sendFamiliarAway() }
        private const val STEP_MS = 16L
        const val QUIET_MS = 500L
        const val SETTLE_CAP_MS = 2_000L
        const val FRAME_POLL_MS = 100L
        const val FRAME_TRIES = 20
        /** 点一下按住多久（Mika GesturePacing 的按压在 60–120 ms 之间） */
        const val TAP_PRESS_MS = 90L
        /** 交给用户后确认挪到主屏：每 [MOVE_CHECK_MS] 问一次主屏最上面的任务，问 [MOVE_CHECKS] 次 */
        const val MOVE_CHECKS = 10
        const val MOVE_CHECK_MS = 150L

        /** 按顺序试几条通道，第一条送到了就停。 */
        fun firstDelivered(vararg ways: () -> Boolean): Boolean = ways.any { it() }

        /** 等到连续 [quietMs] 没有界面事件（[last] 是最近一次事件的时刻）；[capMs] 内等到返回 true。 */
        suspend fun awaitQuiet(quietMs: Long, capMs: Long, now: () -> Long, sleep: suspend (Long) -> Unit, last: () -> Long): Boolean {
            val deadline = now() + capMs.coerceAtLeast(0)
            while (true) {
                val t = now()
                val quietFor = t - last()
                if (quietFor >= quietMs) return true
                if (t >= deadline) return false
                sleep(minOf(quietMs - quietFor, deadline - t).coerceIn(10, 100))
            }
        }

        /** 等副屏的第一帧：[frame] 给出画面就返回，没有就隔 [FRAME_POLL_MS] 再取，最多取 [tries] 次；一直没有返回 null。 */
        suspend fun <T : Any> awaitFrame(tries: Int = FRAME_TRIES, sleep: suspend (Long) -> Unit = { delay(it) }, frame: () -> T?): T? {
            repeat(tries) {
                frame()?.let { return it }
                sleep(FRAME_POLL_MS)
            }
            return null
        }

        /** 一笔直线划动的取点：每 [STEP_MS] 毫秒一个点，第一个点在 0 ms，最后一个点在 [ms]。 */
        fun stroke(x1: Int, y1: Int, x2: Int, y2: Int, ms: Long): Triple<IntArray, IntArray, LongArray> {
            val n = (ms / STEP_MS).toInt().coerceIn(1, 500)
            val xs = IntArray(n + 1) { x1 + ((x2 - x1).toLong() * it / n).toInt() }
            val ys = IntArray(n + 1) { y1 + ((y2 - y1).toLong() * it / n).toInt() }
            val ts = LongArray(n + 1) { ms * it / n }
            return Triple(xs, ys, ts)
        }

        /** 有 shell（配对过会去连）就建一块和主屏一样大的副屏；没有 shell、无障碍没开或建不出来返回 null，调用方走前台无障碍。 */
        suspend fun open(ctx: Context): AgentScreen? {
            if (Build.VERSION.SDK_INT < ShellChannel.MIN_SDK) return null
            val shell = ShellChannel.ensure(ctx) ?: return null
            if (PamAccessibilityService.get() == null) {
                // 刚拿到 shell 时无障碍可能才被自己打开，等它连上
                repeat(15) { if (PamAccessibilityService.get() == null) delay(200) }
                if (PamAccessibilityService.get() == null) return null
            }
            return try {
                val wm = ctx.getSystemService(Context.WINDOW_SERVICE) as WindowManager
                val b = wm.maximumWindowMetrics.bounds
                val dpi = ctx.resources.configuration.densityDpi.takeIf { it > 0 } ?: DisplayMetrics.DENSITY_DEFAULT
                val (w, h) = minOf(b.width(), b.height()) to maxOf(b.width(), b.height())
                AgentScreen(shell, AgentDisplay(shell, w, h, dpi, ctx.getSystemService(DisplayManager::class.java)))
                    .also { Log.i(TAG, "display ${it.displayId} ${w}x$h@$dpi") }
            } catch (t: Throwable) {
                Log.w(TAG, "cannot create the agent display", t)
                null
            }
        }
    }
}
