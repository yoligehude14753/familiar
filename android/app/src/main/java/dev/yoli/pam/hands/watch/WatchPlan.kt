// 「App 只读巡视」的通用流程与安排（纯 Kotlin，不碰 Android）：
// WatchVisit：在副屏上静默打开一个 App → 只点脚本里的导航标签 → 读那一页 → 走人；用户在主屏用着这个 App、一动手机、要登录、读不到都直接收手。
// WatchDiff：和上次读到的比，只有状态变了（发货、派送、签收、从待收货里消失）、会话来了新的一句才算事件。
// WatchSchedule：有在途订单 / 有未读会话的 App 每 45 分钟看一次，其余每 12 小时（每天 1–2 次）；没读成的 10 分钟后再试。
// WatchGate：熄屏没充电（锁屏下副屏能用时除外）、锁屏下读失败过、低电量、手机任务在跑、用户正在用手机时推迟；没有 shell 通道时这一类不做（原因进来源状态）。
// 测试：android/app/src/test/java/dev/yoli/pam/hands/watch/AppWatchTest.kt（假副屏、假页面树）
package dev.yoli.pam.hands.watch

import dev.yoli.pam.hands.ForegroundGuard
import dev.yoli.pam.hands.shell.ShellService
import kotlinx.coroutines.delay
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.longOrNull

/** 巡视只用到副屏的这几样：产品里是 AgentScreen + Familiar 的无障碍服务（AppWatch.kt），测试里是假副屏。 */
interface WatchScreen {
    /** 把 [pkg] 静默启动到副屏，不挪用户主屏上的任务；返回 ShellService.START_*。 */
    fun open(pkg: String): Int
    /** 等 [pkg] 到副屏最上面、界面安静下来；返回最后看到的最上面的包。 */
    suspend fun settle(pkg: String): String?
    fun page(pkg: String): WatchPage?
    fun tap(x: Int, y: Int): Boolean
    fun back(): Boolean
    /** 副屏画面全黑（FLAG_SECURE）；还没有画面为 null。 */
    fun black(): Boolean?
}

object Outcome {
    const val OK = "ok"
    /** 画面是黑的（FLAG_SECURE），按节点树读到了 */
    const val OK_SECURE_TREE = "ok_secure_tree"
    /** 画面是黑的，节点树也读不到：跳过 */
    const val SECURE = "secure_unreadable"
    const val UNREADABLE = "unreadable"
    const val IN_USE = "in_use"
    const val RECENT_USE = "recent_use"
    const val NOT_INSTALLED = "not_installed"
    const val NOT_OPENED = "not_opened"
    const val NAV_FAILED = "nav_failed"
    const val NEED_LOGIN = "need_login"
    const val USER_BUSY = "user_busy"
    const val ERROR = "error"
    fun ok(o: String) = o == OK || o == OK_SECURE_TREE
    /** 这几种结果短时间内重试也不会变：按平时的间隔再来 */
    fun settled(o: String) = ok(o) || o == NOT_INSTALLED || o == NEED_LOGIN
}

/** [listEmpty]：订单页明写着没有订单（「暂无订单」之类）。 */
data class Visit(val pkg: String, val outcome: String, val orders: List<Order> = emptyList(), val chats: List<Chat> = emptyList(), val listEmpty: Boolean = false)

object WatchVisit {
    const val STEP_TRIES = 6
    const val STEP_WAIT_MS = 700L
    const val AFTER_TAP_MS = 1_500L

    /** [busy]：用户这会儿在用手机（有主屏上的界面事件）；为 true 立刻收手。 */
    suspend fun run(script: WatchScript, pkg: String, screen: WatchScreen, busy: () -> Boolean, sleep: suspend (Long) -> Unit = { delay(it) }): Visit {
        when (screen.open(pkg)) {
            ShellService.START_OK -> Unit
            ShellService.START_IN_USE_ON_MAIN -> return Visit(pkg, Outcome.IN_USE)
            ShellService.START_NOT_FOUND -> return Visit(pkg, Outcome.NOT_INSTALLED)
            else -> return Visit(pkg, Outcome.ERROR)
        }
        if (screen.settle(pkg) != pkg) return Visit(pkg, Outcome.NOT_OPENED)
        for (step in script.nav) {
            var done = false
            var backed = false
            for (i in 0 until STEP_TRIES) {
                if (busy()) return Visit(pkg, Outcome.USER_BUSY)
                val p = screen.page(pkg)
                // 前台核对（同手机操作的 ForegroundGuard）：这一页上最上面的不是要巡视的 App（被用户顶掉、弹出别的 App）就收手，不点也不按返回
                if (p?.top != null && p.top != pkg && p.top !in ForegroundGuard.DEFAULT_SYSTEM_ALLOW) return Visit(pkg, Outcome.NOT_OPENED)
                val t = p?.takeIf { it.top == pkg }?.let { WatchRead.target(it, step) }
                if (t != null) {
                    screen.tap(t.x, t.y)
                    sleep(AFTER_TAP_MS)
                    done = true
                    break
                }
                if (p != null && WatchRead.needsLogin(p)) return Visit(pkg, Outcome.NEED_LOGIN)
                // 开屏广告 / 弹窗：按一次返回键（导航键），不去点弹窗上的按钮
                if (p != null && p.top == pkg && !backed && WatchRead.hasPopup(p)) { screen.back(); backed = true }
                else if (step.optional && p?.hasContent == true && i >= 1) break
                sleep(STEP_WAIT_MS)
            }
            if (!done && !step.optional) return Visit(pkg, Outcome.NAV_FAILED)
        }
        if (busy()) return Visit(pkg, Outcome.USER_BUSY)
        val page = screen.page(pkg)
        val black = screen.black() == true
        if (page == null || !page.hasContent) return Visit(pkg, if (black) Outcome.SECURE else Outcome.UNREADABLE)
        val outcome = if (black) Outcome.OK_SECURE_TREE else Outcome.OK
        return when (script.kind) {
            WatchKind.Orders -> Visit(pkg, outcome, orders = WatchRead.orders(page.nodes), listEmpty = WatchRead.emptyList(page))
            WatchKind.Chats -> Visit(pkg, outcome, chats = WatchRead.chats(page.nodes))
        }
    }
}

/** 一个 App 上次读到的样子。[orders]：key → (状态, 商品名, 订单号)；[chats]：会话名 → 最后一句（只记有未读的）。 */
data class AppState(
    val readAt: Long = 0,
    val triedAt: Long = 0,
    val orders: Map<String, OrderSnap> = emptyMap(),
    val chats: Map<String, String> = emptyMap(),
) {
    data class OrderSnap(val status: String, val title: String, val orderId: String?)
    /** 还有在途的订单、还有没读的会话：勤看。 */
    val tracking: Boolean get() = orders.values.any { it.status !in WatchRead.FINAL } || chats.isNotEmpty()

    fun toJson(): JsonObject = buildJsonObject {
        put("read", JsonPrimitive(readAt)); put("tried", JsonPrimitive(triedAt))
        put("orders", JsonObject(orders.mapValues { (_, o) -> buildJsonObject {
            put("s", JsonPrimitive(o.status)); put("t", JsonPrimitive(o.title)); o.orderId?.let { put("id", JsonPrimitive(it)) }
        } }))
        put("chats", JsonObject(chats.mapValues { JsonPrimitive(it.value) }))
    }

    companion object {
        fun parse(s: String?): AppState = runCatching {
            val o = Json.parseToJsonElement(s ?: return AppState()).jsonObject
            AppState(
                readAt = o["read"]?.jsonPrimitive?.longOrNull ?: 0, triedAt = o["tried"]?.jsonPrimitive?.longOrNull ?: 0,
                orders = o["orders"]?.jsonObject?.mapValues { (_, v) -> v.jsonObject.let { j ->
                    OrderSnap(j["s"]?.jsonPrimitive?.content.orEmpty(), j["t"]?.jsonPrimitive?.content.orEmpty(), j["id"]?.jsonPrimitive?.content)
                } }.orEmpty(),
                chats = o["chats"]?.jsonObject?.mapValues { it.value.jsonPrimitive.content }.orEmpty(),
            )
        }.getOrDefault(AppState())
    }
}

object WatchDiff {
    /** 在途的单不在「待收货」列表里了：多半是签收了（也可能被取消、退款）。 */
    const val GONE = "不在待收货了"

    data class OrderChange(val order: Order, val prev: String?)

    /** 这次读到的订单和上次比：新出现的在途单、状态变了的、从列表里消失的在途单（这次读到的比上次少才算，免得把没读全当成消失）。
     *  第一次见到就已经结束的单（已签收、已取消）只记下，不算事件。返回 (变化, 新的快照)。 */
    fun orders(prev: AppState, now: List<Order>, listEmpty: Boolean = false): Pair<List<OrderChange>, Map<String, AppState.OrderSnap>> {
        // 一单都没读出来、页面上也没写「暂无订单」：多半是没读懂这一页，不当成全都签收了
        if (now.isEmpty() && !listEmpty) return emptyList<OrderChange>() to prev.orders
        val changes = mutableListOf<OrderChange>()
        for (o in now) {
            val p = prev.orders[o.key]?.status
            if (p == null && o.status !in WatchRead.FINAL) changes += OrderChange(o, null)
            else if (p != null && p != o.status) changes += OrderChange(o, p)
        }
        val seen = now.map { it.key }.toSet()
        val open = prev.orders.filterValues { it.status !in WatchRead.FINAL && it.status != GONE }
        if (now.size < open.size) for ((k, s) in open) if (k !in seen) changes += OrderChange(Order(k, s.orderId, s.title, GONE, null), s.status)
        val snap = now.associate { it.key to AppState.OrderSnap(it.status, it.title, it.orderId) }
        return changes to snap
    }

    /** 有未读、而且最后一句和上次不一样的会话；读过了（没未读了）的从快照里去掉。 */
    fun chats(prev: AppState, now: List<Chat>): Pair<List<Chat>, Map<String, String>> =
        now.filter { prev.chats[it.conversation] != it.preview } to now.associate { it.conversation to it.preview }
}

object WatchSchedule {
    const val TRACKING_MS = 45 * 60_000L
    const val IDLE_MS = 12 * 3_600_000L
    const val RETRY_MS = 10 * 60_000L
    const val MIN_MS = 60_000L

    /** [override]：这个 App 按固定间隔看（聊天 App 按消息巡检的 im_patrol.plan interval_s），不分勤看 / 闲看。 */
    fun interval(s: AppState, override: Long? = null): Long = override ?: if (s.tracking) TRACKING_MS else IDLE_MS

    private fun dueAt(s: AppState, override: Long?): Long = maxOf(s.readAt + interval(s, override), s.triedAt + RETRY_MS)

    fun due(states: Map<String, AppState>, ids: List<String>, now: Long, intervals: Map<String, Long> = emptyMap()): List<String> =
        ids.filter { now >= dueAt(states[it] ?: AppState(), intervals[it]) }

    /** 离下一个该看的 App 还有多久（至少 [MIN_MS]）。 */
    fun nextIn(states: Map<String, AppState>, ids: List<String>, now: Long, intervals: Map<String, Long> = emptyMap()): Long =
        (ids.minOfOrNull { dueAt(states[it] ?: AppState(), intervals[it]) - now } ?: IDLE_MS).coerceAtLeast(MIN_MS)
}

object WatchGate {
    const val USER_IDLE_MS = 20_000L
    const val LOW_BATTERY = 20
    /** Familiar 自己界面上只有这几种是人手动的（点、长按、打字、摸屏）；流式出字、自动滚动、刷新不算 */
    private val OWN_USER_EVENTS = setOf("TYPE_VIEW_CLICKED", "TYPE_VIEW_LONG_CLICKED", "TYPE_VIEW_TEXT_CHANGED", "TYPE_TOUCH_INTERACTION_START")

    /** 一条界面事件算不算用户在用手机：别的 App 的都算；Familiar 自己的只算人手动的那几种（在 Familiar 里给命令也是在用，T-044） */
    fun userEvent(type: String, pkg: String?, ownPkg: String?): Boolean =
        pkg != null && (pkg != ownPkg || type in OWN_USER_EVENTS)

    /** [paused]：Core 说这一轮不巡的原因（主动消息关着、后台暂停中），null = 照常；[locked]：锁屏界面在（KeyguardManager.isKeyguardLocked） */
    data class Device(val screenOn: Boolean, val battery: Int, val charging: Boolean, val userIdleMs: Long, val phoneTask: Boolean, val paused: String? = null,
                      val locked: Boolean = false)

    sealed class Decision {
        data object Go : Decision()
        data class Defer(val reason: String, val ms: Long) : Decision()
    }

    /** 熄屏在充电时也巡（人不在用、不费电）；熄屏没充电才推迟，除非 [lockedOk]（ImGate.lockedOk：锁屏 / 熄屏时副屏照样能用）。
     *  [lockFailed]：最近在锁屏 / 熄屏时副屏上读失败过（ImPlan.lockFailBackoffMs 之内），锁屏 / 熄屏时一律等亮屏解锁。 */
    fun check(d: Device, lockedOk: Boolean = false, lockFailed: Boolean = false): Decision = when {
        d.paused != null -> Decision.Defer(d.paused, 15 * 60_000L)
        (!d.screenOn || d.locked) && lockFailed -> Decision.Defer(if (d.screenOn) "锁屏" else "熄屏", 10 * 60_000L)
        !d.screenOn && !d.charging && !lockedOk -> Decision.Defer("熄屏", 10 * 60_000L)
        d.battery in 0 until LOW_BATTERY && !d.charging -> Decision.Defer("低电量", 30 * 60_000L)
        d.phoneTask -> Decision.Defer("手机任务在跑", 5 * 60_000L)
        d.screenOn && d.userIdleMs < USER_IDLE_MS -> Decision.Defer("用户在用手机", 3 * 60_000L)
        else -> Decision.Go
    }
}
