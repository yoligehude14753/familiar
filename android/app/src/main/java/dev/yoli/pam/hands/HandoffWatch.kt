// 交给用户亲手做（验证码、登录、协助）之后，后台自己判断他做完没有，不等他点任何东西（做完时他多半还在那个 App 里，点不到「好了」）。三条，先到先算：
//  1. 页面离开：交接时记下那一页的节点文字，同一个 App 在前台、特征几乎都不在了，连续几次如此（用户去看短信、切走、读不到内容都不算）；
//  2. 用户自己回到 Familiar：连续两次读到 Familiar 在前台，当他处理完了；
//  3. 超时：[WATCH_MS] 内两条都没发生，不再扫，按「没检测到你已完成」收：任务停止、App 放回后台、Familiar 回前台、发一条说明。
// 前两条交还后接着做；第三条验证码多半还没过、接着做也过不去，所以停。「好了」通知和任务卡仍是额外入口。
// 判定是纯函数（[HandoffJudge]），测试：android/app/src/test/java/dev/yoli/pam/hands/HandoffWatchTest.kt
package dev.yoli.pam.hands

import android.content.Context
import android.util.DisplayMetrics
import dev.yoli.pam.App
import dev.yoli.pam.R
import dev.yoli.pam.accessibility.PamAccessibilityService
import dev.yoli.pam.hands.display.AgentScreen
import dev.yoli.pam.hands.mika.ScreenReader
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

object HandoffJudge {
    const val SCAN_MS = 1_500L
    const val CAPTURE_MS = 8_000L
    const val WATCH_MS = 10 * 60_000L
    const val MIN_FEATURES = 3
    const val MAX_FEATURES = 40
    const val MAX_LEN = 30
    const val GONE_RATIO = 0.25
    const val CONFIRM_SCANS = 3
    const val FAMILIAR_SCANS = 2

    /** 用户在交接的那一页上连续待满这么久，之后回到 Familiar 才算「处理完回来了」；刚交接就在 Familiar（点通知 / 点卡片去处理）不算 */
    const val ARM_MS = 15_000L

    enum class Outcome { PAGE_LEFT, FAMILIAR_FRONT, TIMEOUT }

    /** 页面特征：节点文字去掉空白、过长的、纯数字符号的（时钟、倒计时、计数），去重后取前 [MAX_FEATURES] 个 */
    fun features(names: List<String>): Set<String> =
        names.asSequence().map { it.trim() }.filter { it.length in 1..MAX_LEN && it.any(Char::isLetter) }.distinct().take(MAX_FEATURES).toSet()

    /** [expectedPkg] 为 null 时取交接后第一个读到足够特征的 App；[ownPkg] 是 Familiar 自己的包名。[CAPTURE_MS] 内没记到特征就只剩后两条 */
    class Tracker(private val expectedPkg: String?, private val ownPkg: String, private val startMs: Long) {
        private var pkg: String? = null
        private var page: Set<String> = emptySet()
        private var gone = 0
        private var familiar = 0
        private var pageSince: Long? = null
        private var armed = false

        val captured: Boolean get() = page.isNotEmpty()

        fun feed(nowMs: Long, topPkg: String?, names: List<String>): Outcome? {
            val now = features(names)
            familiar = if (topPkg == ownPkg) familiar + 1 else 0
            // 「回到 Familiar = 处理完了」只在用户先在那一页上待够 [ARM_MS] 之后才算：交接那一刻起用户多半就在 Familiar 里
            // （点通知、读任务卡、点「我来处理」），那不是处理完，不然刚点去处理页面就被收回副屏。
            val target = pkg ?: expectedPkg
            if (target != null && topPkg == target) {
                val since = pageSince ?: nowMs.also { pageSince = it }
                if (nowMs - since >= ARM_MS) armed = true
            } else if (topPkg != null) {
                pageSince = null
            }
            if (familiar >= FAMILIAR_SCANS && armed) return Outcome.FAMILIAR_FRONT
            if (page.isEmpty()) {
                if (nowMs - startMs < CAPTURE_MS && topPkg != null && topPkg != ownPkg && (expectedPkg == null || topPkg == expectedPkg) && now.size >= MIN_FEATURES) {
                    pkg = topPkg
                    page = now
                }
            } else if (topPkg != pkg || now.isEmpty()) {
                gone = 0
            } else {
                gone = if (page.count { it in now }.toDouble() / page.size <= GONE_RATIO) gone + 1 else 0
                if (gone >= CONFIRM_SCANS) return Outcome.PAGE_LEFT
            }
            return if (nowMs - startMs >= WATCH_MS) Outcome.TIMEOUT else null
        }
    }

    suspend fun await(
        expectedPkg: String?, ownPkg: String, read: () -> Pair<String?, List<String>>,
        now: () -> Long = System::currentTimeMillis, pause: suspend (Long) -> Unit = { delay(it) },
    ): Outcome {
        val t = Tracker(expectedPkg, ownPkg, now())
        while (true) {
            val (pkg, names) = runCatching { read() }.getOrDefault(null to emptyList())
            t.feed(now(), pkg, names)?.let { return it }
            pause(SCAN_MS)
        }
    }
}

object HandoffWatch {
    /** 读用户主屏最上面那一页：(包名, 节点文字) */
    fun readMain(ctx: Context): () -> Pair<String?, List<String>> = {
        val m = ctx.resources.displayMetrics.let { DisplayMetrics().apply { setTo(it) } }
        val r = ScreenReader.read(PamAccessibilityService.get()?.windows.orEmpty(), m.widthPixels, m.heightPixels)
        r.topPackage to r.entries.map { it.element.name }
    }

    suspend fun await(ctx: Context, pkg: String? = null): HandoffJudge.Outcome =
        HandoffJudge.await(pkg, ctx.packageName, readMain(ctx)).also { if (it == HandoffJudge.Outcome.TIMEOUT) unfinished(ctx) }

    fun unfinished(ctx: Context) {
        runCatching { App.graph.notifier.nodeNotify(ctx.getString(R.string.handoff_unfinished_title), ctx.getString(R.string.handoff_unfinished_body), "blocked") }
    }

    val UNFINISHED_STOP get() = phoneText(R.string.phone_step_unfinished)

    /** 任务已经结束、App 已交给用户：副屏留着不关，三条之一发生后把 App 还回副屏、Familiar 回前台，再关屏 */
    fun keep(scope: CoroutineScope, ctx: Context, screen: AgentScreen, pkg: String) {
        scope.launch {
            try {
                await(ctx, pkg)
                screen.takeBack()
                FamiliarReturn.bring(ctx)
            } finally {
                screen.close()
            }
        }
    }
}
