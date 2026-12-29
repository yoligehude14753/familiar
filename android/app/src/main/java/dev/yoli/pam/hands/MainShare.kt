// 和用户同时用手机（T-030，DEC-09 / DEC-49 / DEC-68）：用户在不在用手机、在主屏上做时一碰就让出、锁屏 / 灭屏要等。
// - 在用：亮屏没锁、[IDLE_MS]（2 分钟）内碰过屏幕。「碰过」从 Familiar 自己的无障碍服务读到的主屏事件算（点、长按、改字、切换窗口；在 Familiar 里打字也算），
//   Familiar 自己在主屏上动手后 [OWN_ECHO_MS] 内的事件是它自己弄出来的，不算。滚动事件不算（轮播图自己会滚）。
// - 主屏上做之前（PhoneTaskCommands → ScreenPolicy）：没有用户同意就先问「要占用你的屏幕，现在可以吗」；只有手机灭屏 / 锁着（且不是付款类）才先做。
// - 主屏上每一步动手前（[beforeAct]，MikaScreen / 截图引擎的 port 调）：锁屏 / 灭屏就等解锁；用户刚碰过就等他停手 [QUIET_MS]，这一步不做，
//   回头重新看屏再定下一步（页面多半变了）。
// 判断是纯函数（[Presence]），测试：android/app/src/test/java/dev/yoli/pam/hands/MainShareTest.kt
package dev.yoli.pam.hands

import dev.yoli.pam.R
import android.app.KeyguardManager
import android.content.Context
import android.os.Build
import android.os.PowerManager
import android.view.accessibility.AccessibilityEvent
import dev.yoli.pam.accessibility.PamAccessibilityService
import kotlinx.coroutines.delay

/** 主屏上做的那件任务的「先让一让」：port 每一步动手前调 [before]，动完调 [done]。 */
class MainYield(private val ctx: Context, private val stop: StopSignal, private val gate: ScreenGate? = null, private val onWait: suspend (String) -> Unit) {
    /** 这件任务开始的时刻：开始之前碰的不算（主屏路线开始前已经问过 / 等过） */
    private val startedMs = System.currentTimeMillis()
    suspend fun before(): String? {
        // 选屏策略（ScreenPolicy）：开始时凭手机灭屏上了主屏、没有同意的，用户回来用手机了就先问，他说不就停下（不再接着占他的屏）
        gate?.check(MainShare.userState(ctx))?.let { stop.request(it); return it }
        return MainShare.beforeAct(ctx, stop, startedMs, onWait)
    }
    fun done() = MainShare.markOwn()
    fun userIdle(): Boolean = MainShare.idle(ctx)
    suspend fun note(why: String) = onWait(why)

    /** 副屏上要用的 App 正开在用户眼前：等他离开它（[left]）或不用手机，最多 [capMs]；等到返回 true，被喊停或等不到返回 false。 */
    suspend fun awaitFree(capMs: Long = MainShare.USE_WAIT_MS, left: () -> Boolean): Boolean {
        val end = System.currentTimeMillis() + capMs
        while (stop.requested == null && System.currentTimeMillis() < end) {
            if (left() || MainShare.idle(ctx)) return true
            delay(MainShare.POLL_MS * 2)
        }
        return false
    }
}

object MainShare {
    const val IDLE_MS = 120_000L
    const val QUIET_MS = 6_000L
    const val OWN_ECHO_MS = 1_500L
    const val POLL_MS = 1_000L
    /** 要用的 App 正开在用户眼前时最多等他多久 */
    const val USE_WAIT_MS = 30 * 60_000L
    // 主机按这两个选项原值识别占屏授权，点击仍按原索引回传。卡片单独翻译按钮。
    val consentOptions = listOf("现在可以", "等我用完再做")

    fun optionLabels(options: List<String>): List<Int> = when (options) {
        consentOptions -> listOf(R.string.phone_step_yes, R.string.phone_step_later)
        consentOptions + "停止" -> listOf(R.string.phone_step_yes, R.string.phone_step_later, R.string.phc_stop)
        listOf("好了", "不做了") -> listOf(R.string.phone_handover_done, R.string.phc_queue_drop)
        listOf("先做这件", "排队等", "不做了") -> listOf(R.string.phc_queue_jump, R.string.phc_queue_wait, R.string.phc_queue_drop)
        listOf("排队等", "不做了") -> listOf(R.string.phc_queue_wait, R.string.phc_queue_drop)
        else -> emptyList()
    }

    /** AccessibilityEvent.eventTypeToString 的写法（RecordedEvent.type） */
    private val USER_EVENTS = setOf("TYPE_VIEW_CLICKED", "TYPE_VIEW_LONG_CLICKED", "TYPE_VIEW_TEXT_CHANGED", "TYPE_WINDOW_STATE_CHANGED",
        "TYPE_TOUCH_INTERACTION_START", "TYPE_TOUCH_INTERACTION_END")

    @Volatile var lastUserMs = 0L
        private set
    @Volatile private var lastOwnMs = 0L
    /** 最近一次让开等完（用户停手满 [QUIET_MS]）的时刻：这次碰屏已经让过了，之后动手只看再往后的碰 */
    @Volatile private var lastYieldMs = 0L
    /** Familiar 自己最近一次在主屏上动手的时刻（FamiliarReturn 判断「用户有没有在这之后碰屏幕」） */
    val lastOwn: Long get() = lastOwnMs

    /** 用户在不在用手机的判断（纯函数）。 */
    object Presence {
        /** 这条主屏事件算不算用户碰的。 */
        fun userEvent(type: String, displayId: Int, now: Long, lastOwn: Long): Boolean =
            displayId == 0 && type in USER_EVENTS && now - lastOwn > OWN_ECHO_MS

        /** 没在用：灭屏、锁着，或 [IDLE_MS] 没碰过。 */
        fun idle(now: Long, interactive: Boolean, locked: Boolean, lastUser: Long): Boolean = !interactive || locked || now - lastUser >= IDLE_MS

        /** 在主屏上做时这一步前要不要让：锁着 / 灭屏要等；[since]（Familiar 上一次动手）之后用户碰过要等他停手。 */
        fun mustYield(interactive: Boolean, locked: Boolean, lastUser: Long, since: Long): Boolean = !interactive || locked || lastUser > since

        /** 判断「用户在 Familiar 上一次动手之后碰过没有」的起点：Familiar 上次动手、这件任务开始、上次让开等完，取最晚的。 */
        fun since(lastOwn: Long, startedMs: Long, lastYield: Long): Long = maxOf(lastOwn, startedMs, lastYield)

        /** 「要占用你的屏幕，现在可以吗」的回答算不算同意：点了「现在可以」，或在聊天里回了「可以」「好」这类（带「等」「不」「待会」的不算）。 */
        fun consented(text: String): Boolean {
            val t = text.trim().lowercase()
            if (t.isEmpty()) return false
            if (t == consentOptions.first()) return true
            // 反问 / 征询（「我在用手机，可以吗？」「行吗」）不是同意：里面的「可以」「行」是在问他，不是在答
            if (listOf("等", "不", "别", "待会", "稍后", "晚点", "later", "no", "wait", "吗", "?", "？").any { it in t }) return false
            return listOf("可以", "好", "行", "嗯", "现在", "ok", "yes", "sure").any { it in t }
        }

        /** Core 随续做任务带来的上次同意（[atMs]）还有效：[ttlMs] 内。过了期、且用户在用手机才重新问。 */
        fun inherits(now: Long, atMs: Long, ttlMs: Long): Boolean = atMs > 0 && ttlMs > 0 && now >= atMs && now - atMs < ttlMs

        /** 等到能接着做：亮屏解锁、且用户停手满 [QUIET_MS]。 */
        fun canResume(now: Long, interactive: Boolean, locked: Boolean, lastUser: Long): Boolean = interactive && !locked && now - lastUser >= QUIET_MS
    }

    /** 事件在哪块屏：安卓 13 起事件自己带；更早的只对算「碰过」的那几类去问窗口（副屏上 Familiar 自己的动作不能算成用户碰的），其余按主屏。 */
    fun displayOf(e: AccessibilityEvent): Int = when {
        Build.VERSION.SDK_INT >= 33 -> e.displayId
        AccessibilityEvent.eventTypeToString(e.eventType) in USER_EVENTS -> runCatching { e.source?.window?.displayId }.getOrNull() ?: 0
        else -> 0
    }

    /** 无障碍服务每条事件都过一遍（PamAccessibilityService.onAccessibilityEvent）。 */
    fun onEvent(rec: PamAccessibilityService.RecordedEvent) {
        if (Presence.userEvent(rec.type, rec.displayId, rec.timestamp, lastOwnMs)) lastUserMs = rec.timestamp
    }

    /** Familiar 自己在主屏上动了一下（点、划、打字、返回）。 */
    fun markOwn(now: Long = System.currentTimeMillis()) {
        lastOwnMs = now
    }

    fun interactive(ctx: Context): Boolean = ctx.getSystemService(PowerManager::class.java)?.isInteractive != false
    fun locked(ctx: Context): Boolean = ctx.getSystemService(KeyguardManager::class.java)?.isKeyguardLocked == true

    fun userState(ctx: Context, now: Long = System.currentTimeMillis()): UserState = ScreenPolicy.userState(interactive(ctx), locked(ctx), now, lastUserMs)

    fun idle(ctx: Context, now: Long = System.currentTimeMillis()): Boolean = Presence.idle(now, interactive(ctx), locked(ctx), lastUserMs)

    /** 等用户不用手机（锁屏、灭屏或 2 分钟没碰），最多 [capMs]；等到返回 true。 */
    suspend fun awaitIdle(ctx: Context, capMs: Long, stop: StopSignal? = null): Boolean {
        val end = System.currentTimeMillis() + capMs
        while (System.currentTimeMillis() < end) {
            if (stop?.requested != null) return false
            if (idle(ctx)) return true
            delay(POLL_MS)
        }
        return idle(ctx)
    }

    /** 等用户锁屏 / 灭屏（选屏策略：没同意占屏时，只有手机灭屏才能先在主屏上做），最多 [capMs]；等到返回 true。 */
    suspend fun awaitAway(ctx: Context, capMs: Long, stop: StopSignal? = null): Boolean {
        val end = System.currentTimeMillis() + capMs
        while (System.currentTimeMillis() < end) {
            if (stop?.requested != null) return false
            if (userState(ctx) == UserState.AWAY) return true
            delay(POLL_MS)
        }
        return userState(ctx) == UserState.AWAY
    }

    /**
     * 主屏上这一步动手前：锁屏 / 灭屏、或用户在 Familiar 上一次动手之后碰过屏幕，就等到亮屏解锁且他停手 [QUIET_MS]，返回让开的原因（这一步不做，重新看屏）；
     * 不用让返回 null。[onWait] 第一次要等时调一次（推一句进展给聊天里的卡）。
     */
    suspend fun beforeAct(ctx: Context, stop: StopSignal, startedMs: Long = 0, onWait: suspend (String) -> Unit = {}): String? {
        val wasLocked = locked(ctx) || !interactive(ctx)
        if (!Presence.mustYield(interactive(ctx), wasLocked, lastUserMs, Presence.since(lastOwnMs, startedMs, lastYieldMs))) return null
        val why = phoneText(if (wasLocked) R.string.phone_step_locked else R.string.phone_step_busy)
        onWait(why)
        while (stop.requested == null && !Presence.canResume(System.currentTimeMillis(), interactive(ctx), locked(ctx), lastUserMs)) delay(POLL_MS)
        lastYieldMs = System.currentTimeMillis()
        return phoneText(if (wasLocked) R.string.phone_step_unlocked else R.string.phone_step_resumed)
    }
}
