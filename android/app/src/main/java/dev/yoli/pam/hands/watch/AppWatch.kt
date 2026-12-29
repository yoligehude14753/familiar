// 「App 只读巡视」的 Android 一侧（主动性设计 §2 第 2 类「Familiar 定期去看的」）：DataSources 的 app_watch 源，开关开着就在后台按 WatchSchedule 一轮轮看。
// 每个 App 一块自己的副屏（AgentScreen：shell 助手建的虚拟屏，不占前台、不抢焦点，屏放掉时上面的 App 随之结束、不会冒到主屏），
// 用 WatchVisit 走脚本（WatchScripts）读一页，WatchDiff 比出变化，经 DataSources.publish("app_watch") → Core device.data.publish →
// put_observations → inbox.normalize → event.in。每轮末尾另报一条 round（各 App 结果、下一轮多久后、没 shell 时的原因），Core 记进来源水位做健康监控。
// 每轮先问 Core（app_watch.gate）：主动消息关着或后台暂停中就不巡；问不到用上次的回答，旧 Core 没这个方法当作照常。
// 不打扰用户：熄屏没充电 / 低电量 / 手机任务在跑 / 20 秒内主屏有界面事件就推迟（熄屏在充电时照常巡）；看的过程中主屏一有动静就收手；用户正在主屏用这个 App（助手回
// START_IN_USE_ON_MAIN）或 10 分钟内用过它（UsageStats，拿不到就不查）就跳过这个 App——否则它在后台的任务会被拉到副屏上随屏结束。
// 消息巡检（im-patrol，docs/design/im-patrol.md）：聊天 App 按 Core im_patrol.plan 读（间隔、安静时段不读、读哪些 App、模块 / policy 关了不读），
// 只读会话列表、不点进会话；熄屏没充电时只在 ImGate.lockedOk 时读，锁屏 / 熄屏下读失败一次就一段时间内（policy，默认 7 天）锁屏不再试。微信副屏上是黑的，
// 只在解锁亮屏、充电、他几分钟没碰手机时在主屏上补读一次（MainWatchScreen），一碰屏就停下；他没碰就按一次返回退回原来的界面。
// 测试：纯逻辑都在 WatchPlan / WatchRead / ImPlan（AppWatchTest.kt、ImPatrolTest.kt）；这里只是把它们接到副屏、无障碍和系统状态上。
package dev.yoli.pam.hands.watch

import android.accessibilityservice.AccessibilityService
import android.app.KeyguardManager
import android.app.usage.UsageEvents
import android.app.usage.UsageStatsManager
import android.content.Context
import android.content.Intent
import android.graphics.Path
import android.os.BatteryManager
import android.os.Build
import android.os.PowerManager
import android.os.SystemClock
import android.util.Log
import dev.yoli.pam.App
import dev.yoli.pam.R
import dev.yoli.pam.accessibility.PamAccessibilityService
import dev.yoli.pam.hands.PhoneTaskRunner
import dev.yoli.pam.hands.StopSignal
import dev.yoli.pam.hands.display.AgentScreen
import dev.yoli.pam.hands.mika.ScreenReader
import dev.yoli.pam.hands.shell.ShellService
import dev.yoli.pam.hands.shell.ShellChannel
import dev.yoli.pam.node.DataSources
import dev.yoli.pam.node.DataWatcher
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.str
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonObject

object AppWatch : DataWatcher {
    override val source = DataSources.Source.AppWatch
    private const val TAG = "PamAppWatch"
    private const val PREFS = "pam_app_watch"
    private const val UNAVAILABLE_MS = 6 * 3_600_000L
    private const val RECENT_USE_MS = 10 * 60_000L
    /** 推迟时也报一条 round（健康监控知道这一源还活着），最多这么频繁 */
    private const val DEFER_REPORT_MS = 30 * 60_000L
    // 不是用户在操作：系统界面（通知到了也会有事件）
    private val NOT_USER = setOf("com.android.systemui", "com.miui.systemui")

    private var scope: CoroutineScope? = null
    private var attached: PamAccessibilityService? = null
    private val wake = Channel<Unit>(Channel.CONFLATED)
    @Volatile private var lastUserMs = 0L
    @Volatile private var visiting: String? = null
    @Volatile private var lastRoundReport = 0L
    private val visitedAt = HashMap<String, Long>()
    /** 副屏放掉后这个包还会陆续来几条界面事件（App 在结束）：这段时间里它的事件不算用户在动 */
    private val ownUntil = java.util.concurrent.ConcurrentHashMap<String, Long>()
    private const val OWN_TAIL_MS = 10_000L
    private const val IM_MODULE = "im_patrol"
    private const val PLAN_KEY = "im.plan"
    private const val LOCK_FAIL_KEY = "im.lock_fail_until"
    private const val WECHAT_LAST_KEY = "im.wechat_main_at"
    private const val WECHAT_CONFIRM_KEY = "im.wechat_confirm_until"
    /** 微信主屏补读的条件还没满足（他在用手机、没充电…）：多久后再看一眼 */
    private const val MAIN_CHECK_MS = 15 * 60_000L
    /** 主屏补读时 Familiar 自己打开 / 点导航后这么久之内的界面事件不算他碰了屏 */
    private const val MAIN_OWN_MS = 3_000L
    /** 主屏补读进行中：在读的包、Familiar 自己的动作到什么时候；他碰了屏就置 [mainTouched] */
    @Volatile private var mainPkg: String? = null
    @Volatile private var mainOwnUntil = 0L
    @Volatile private var mainTouched = false

    /** 不是 Familiar 自己在副屏上看的 App 的界面事件 = 用户在主屏上动了；Familiar 自己的界面上用户点、打字也算（WatchGate.userEvent）。 */
    private val listener: (PamAccessibilityService.RecordedEvent) -> Unit = { ev ->
        val p = ev.packageName
        val t = SystemClock.uptimeMillis()
        val main = mainPkg
        if (main != null) {
            if (ImGate.mainTouched(ev.type, p, main, NOT_USER + listOfNotNull(attached?.packageName), t, mainOwnUntil)) { mainTouched = true; lastUserMs = t }
        } else if (WatchGate.userEvent(ev.type, p, attached?.packageName) && p != visiting && p !in NOT_USER && t >= (ownUntil[p] ?: 0L)) lastUserMs = t
    }

    @Synchronized override fun start(ctx: Context) {
        if (scope != null) return
        val app = ctx.applicationContext
        val s = CoroutineScope(SupervisorJob() + Dispatchers.Default)
        scope = s
        s.launch {
            while (isActive) {
                val svc = PamAccessibilityService.get()
                if (svc !== attached) synchronized(this@AppWatch) {
                    attached?.removeEventListener(listener)
                    svc?.addEventListener(listener)
                    attached = svc
                }
                delay(3_000)
            }
        }
        // 助手连上了：没 shell 时睡着的那一轮马上起来
        s.launch { ShellChannel.status.collect { if (it.state == ShellChannel.State.Running) wake.trySend(Unit) } }
        s.launch {
            delay(30_000) // 开机 / 进程起来先让别的事做完
            while (isActive) {
                val wait = runCatching { round(app) }.onFailure { Log.w(TAG, "round failed", it) }.getOrDefault(WatchSchedule.RETRY_MS)
                withTimeoutOrNull(wait) { wake.receive() }
            }
        }
    }

    @Synchronized override fun stop(ctx: Context) {
        attached?.removeEventListener(listener)
        attached = null
        scope?.cancel()
        scope = null
    }

    /** 设置页「立即看一次」之类：马上跑一轮（仍过 WatchGate）。 */
    fun kick() { wake.trySend(Unit) }

    private fun prefs(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
    private fun load(ctx: Context, id: String) = AppState.parse(prefs(ctx).getString("s.$id", null))
    private fun save(ctx: Context, id: String, s: AppState) = prefs(ctx).edit().putString("s.$id", s.toJson().toString()).apply()

    private fun installed(ctx: Context, script: WatchScript): String? =
        script.pkgs.firstOrNull { runCatching { ctx.packageManager.getPackageInfo(it, 0) }.isSuccess }

    /** Core 的 im_patrol.plan；连不上用 6 小时内缓存的，旧 Core（没有这个方法）按默认读，模块关着就不读聊天 App。 */
    private suspend fun plan(ctx: Context): ImPlan {
        if (dev.yoli.pam.ui.ModuleStore.state.value.isOff(IM_MODULE)) return ImPlan.OFF
        val now = System.currentTimeMillis()
        val r = runCatching { App.graph.client.request("im_patrol.plan", JsonObject(emptyMap()), timeoutMs = 10_000, waitConnectedMs = 0) }
        r.getOrNull()?.let { o ->
            val p = ImPlan.parse(o, now)
            prefs(ctx).edit().putString(PLAN_KEY, p.toJson().toString()).apply()
            return p
        }
        when ((r.exceptionOrNull() as? RpcException)?.code) {
            "module_disabled" -> return ImPlan.OFF
            "unknown_method" -> return ImPlan(fetchedAt = now)
        }
        val cached = runCatching { prefs(ctx).getString(PLAN_KEY, null)?.let { ImPlan.parse(Json.parseToJsonElement(it).jsonObject, now) } }.getOrNull()
        return cached?.takeIf { now - it.fetchedAt < ImPlan.STALE_MS } ?: ImPlan(fetchedAt = now)
    }

    /** 一轮：返回离下一轮多久。 */
    private suspend fun round(ctx: Context): Long {
        val now = System.currentTimeMillis()
        val plan = plan(ctx)
        val dev = device(ctx)
        val lockedRun = !dev.screenOn || dev.locked
        val lockFailUntil = prefs(ctx).getLong(LOCK_FAIL_KEY, 0L)
        val lockedOk = ImGate.lockedOk(plan, Build.VERSION.SDK_INT, lockFailUntil, now)
        val lockFailed = now < lockFailUntil
        val chatsNow = ImGate.chatsNow(plan, now)
        val installedAll = WatchScripts.all.mapNotNull { s -> installed(ctx, s)?.let { s to it } }
        // 该看的：订单照旧；聊天 App 按消息巡检的安排（不在安静时段、在 plan.apps 里）；微信只在主屏补读
        val scripts = installedAll.filter { (s, pkg) -> !s.mainOnly && (s.kind == WatchKind.Orders || (chatsNow && plan.reads(pkg))) }
        val intervals = scripts.filter { it.first.kind == WatchKind.Chats }.associate { it.first.id to plan.intervalMs }
        val states = scripts.associate { (s, _) -> s.id to load(ctx, s.id) }
        val ids = scripts.map { it.first.id }
        // policy 说锁屏不读聊天 App：锁屏 / 熄屏时只看订单
        val runIds = if (lockedRun && plan.whenLocked == "never") scripts.filter { it.first.kind == WatchKind.Orders }.map { it.first.id } else ids
        val quietWait = plan.quietUntilMs?.takeIf { plan.inQuiet }?.let { (it - now).coerceAtLeast(WatchSchedule.MIN_MS) } ?: Long.MAX_VALUE
        val wx = installedAll.firstOrNull { it.first.mainOnly }
        val due = WatchSchedule.due(states, runIds, now, intervals)
        val wait = when {
            due.isEmpty() -> WatchSchedule.nextIn(states, ids, now, intervals)
            else -> secondary(ctx, scripts.filter { it.first.id in due }, states, ids, intervals, dev.copy(paused = corePaused()), lockedRun, lockedOk, lockFailed, plan.lockFailBackoffMs, now)
        }
        val wxWait = if (wx != null && chatsNow) wechatMain(ctx, plan, wx.first, wx.second) else Long.MAX_VALUE
        return minOf(wait, quietWait, wxWait)
    }

    /** 副屏上看这一轮该看的几个 App；返回离下一轮多久。 */
    private suspend fun secondary(ctx: Context, scripts: List<Pair<WatchScript, String>>, states: Map<String, AppState>, ids: List<String>,
                                  intervals: Map<String, Long>, dev: WatchGate.Device, lockedRun: Boolean, lockedOk: Boolean, lockFailed: Boolean, lockFailBackoffMs: Long, now: Long): Long {
        when (val g = WatchGate.check(dev, lockedOk, lockFailed)) {
            is WatchGate.Decision.Defer -> {
                if (now - lastRoundReport >= DEFER_REPORT_MS) report(now, emptyMap(), states, g.ms, deferred = g.reason)
                return g.ms
            }
            WatchGate.Decision.Go -> Unit
        }
        val shell = ShellChannel.ensure(ctx)
        val reason = when {
            !ShellChannel.supported() -> ctx.getString(R.string.phone_helper_unsupported)
            shell == null -> ShellChannel.status.value.let { status ->
                status.detail ?: ctx.getString(when (status.state) {
                    ShellChannel.State.NotPaired -> R.string.phone_helper_not_paired
                    ShellChannel.State.WirelessOff -> R.string.phone_helper_wireless_off
                    else -> R.string.phone_helper_stopped
                })
            }
            PamAccessibilityService.get() == null -> ctx.getString(R.string.watch_accessibility_off)
            else -> null
        }
        if (reason != null) {
            report(now, emptyMap(), states, UNAVAILABLE_MS, unavailable = reason)
            return UNAVAILABLE_MS
        }
        val cur = PhoneTaskRunner.Current("watch-$now", PhoneTaskRunner.WATCH, now, StopSignal())
        if (!PhoneTaskRunner.claim(cur)) return 5 * 60_000L
        val results = LinkedHashMap<String, String>()
        val items = mutableListOf<JsonObject>()
        val next = states.toMutableMap()
        try {
            for ((script, pkg) in scripts) {
                // 用户交办的手机任务来了（PhoneTaskRunner.yieldBackground 喊停）：这一轮到此为止，没看的下一轮再看
                if (cur.stop.requested != null) break
                val visit = if (recentlyUsed(ctx, pkg)) Visit(pkg, Outcome.RECENT_USE) else cur.stop.race { visitOne(ctx, script, pkg) } ?: break
                results[pkg] = visit.outcome
                if (lockedRun && ImGate.lockedFailure(visit.outcome)) {
                    // 锁屏下副屏用不了（亮不起来、被锁屏挡着）：lockFailBackoffMs 内锁屏不再试，等亮屏解锁再读
                    prefs(ctx).edit().putLong(LOCK_FAIL_KEY, System.currentTimeMillis() + lockFailBackoffMs).apply()
                    results[pkg] = "locked_" + visit.outcome
                    Log.i(TAG, "${script.id} 锁屏下读不了（${visit.outcome}），${lockFailBackoffMs / 3_600_000L} 小时内锁屏不再试")
                    break
                }
                val prev = next[script.id] ?: AppState()
                val t = System.currentTimeMillis()
                var st = prev.copy(triedAt = t)
                if (Outcome.ok(visit.outcome)) {
                    val (orderChanges, orderSnap) = WatchDiff.orders(prev, visit.orders, visit.listEmpty)
                    val (chatChanges, chatSnap) = WatchDiff.chats(prev, visit.chats)
                    if (script.kind == WatchKind.Orders) orderChanges.mapTo(items) { orderItem(t, script, pkg, it) }
                    if (script.kind == WatchKind.Chats) chatChanges.mapTo(items) { chatItem(t, script, pkg, it) }
                    st = st.copy(readAt = t, orders = if (script.kind == WatchKind.Orders) orderSnap else prev.orders,
                        chats = if (script.kind == WatchKind.Chats) chatSnap else prev.chats)
                } else if (Outcome.settled(visit.outcome)) st = st.copy(readAt = t)
                next[script.id] = st
                save(ctx, script.id, st)
                Log.i(TAG, "${script.id} ${visit.outcome} orders=${visit.orders.size} chats=${visit.chats.size}")
                if (visit.outcome == Outcome.USER_BUSY) break
            }
        } finally {
            PhoneTaskRunner.release(cur)
        }
        val wait = WatchSchedule.nextIn(next, ids, System.currentTimeMillis(), intervals)
        if (items.isNotEmpty()) DataSources.publish(source.id, items)
        report(System.currentTimeMillis(), results, next, wait, locked = lockedRun)
        return wait
    }

    /** 微信主屏补读：条件都满足才读一次会话列表；返回离下次再看多久。 */
    private suspend fun wechatMain(ctx: Context, plan: ImPlan, script: WatchScript, pkg: String): Long {
        val now = System.currentTimeMillis()
        val p = prefs(ctx)
        if (now < p.getLong(WECHAT_CONFIRM_KEY, 0L)) return MAIN_CHECK_MS * 4
        val svc = PamAccessibilityService.get() ?: return Long.MAX_VALUE
        val d = device(ctx)
        val last = p.getLong(WECHAT_LAST_KEY, 0L)
        val top = runCatching { ScreenReader.topPackage(svc.windows ?: emptyList()) }.getOrNull()
        val why = ImGate.wechatMain(plan, ImGate.Main(d.screenOn, d.locked, d.charging, d.userIdleMs, d.phoneTask, top == pkg), last, now)
        when (why) {
            null -> Unit
            "off" -> return Long.MAX_VALUE
            "too_soon" -> return (last + plan.wechat.minIntervalMs - now).coerceAtLeast(WatchSchedule.MIN_MS)
            else -> return MAIN_CHECK_MS
        }
        if (corePaused() != null) return MAIN_CHECK_MS // 主动消息关着、后台暂停中：主屏也不补读
        val cur = PhoneTaskRunner.Current("watch-main-$now", PhoneTaskRunner.WATCH, now, StopSignal())
        if (!PhoneTaskRunner.claim(cur)) return MAIN_CHECK_MS
        val screen = MainWatchScreen(ctx, svc) { mainOwnUntil = SystemClock.uptimeMillis() + MAIN_OWN_MS }
        mainTouched = false
        mainOwnUntil = SystemClock.uptimeMillis() + MAIN_OWN_MS
        mainPkg = pkg
        val visit = try {
            cur.stop.race { WatchVisit.run(script, pkg, screen, busy = { mainTouched || !screenOn(ctx) || locked(ctx) }) } ?: Visit(pkg, Outcome.USER_BUSY)
        } finally {
            mainPkg = null
            // 他没碰：按一次返回，微信退到后台、回到原来的界面；他碰了（接过去在用了）就不再动
            if (!mainTouched && runCatching { ScreenReader.topPackage(svc.windows ?: emptyList()) }.getOrNull() == pkg) svc.performGlobalAction(AccessibilityService.GLOBAL_ACTION_BACK)
            PhoneTaskRunner.release(cur)
        }
        val t = System.currentTimeMillis()
        p.edit().putLong(WECHAT_LAST_KEY, t).apply()
        if (screen.confirmShown) {
            p.edit().putLong(WECHAT_CONFIRM_KEY, t + plan.wechat.confirmBackoffMs).apply()
            Log.i(TAG, "wechat 主屏补读：系统弹了打开确认，Familiar 不点，24 小时内不再试")
        }
        val prev = load(ctx, script.id)
        var st = prev.copy(triedAt = t)
        val items = mutableListOf<JsonObject>()
        if (Outcome.ok(visit.outcome)) {
            val (changes, snap) = WatchDiff.chats(prev, visit.chats)
            changes.mapTo(items) { chatItem(t, script, pkg, it) }
            st = st.copy(readAt = t, chats = snap)
        }
        save(ctx, script.id, st)
        if (items.isNotEmpty()) DataSources.publish(source.id, items)
        Log.i(TAG, "wechat 主屏补读 ${visit.outcome} chats=${visit.chats.size} touched=$mainTouched")
        return plan.wechat.minIntervalMs
    }

    private fun screenOn(ctx: Context) = ctx.getSystemService(PowerManager::class.java)?.isInteractive ?: false
    private fun locked(ctx: Context) = ctx.getSystemService(KeyguardManager::class.java)?.isKeyguardLocked ?: false

    private suspend fun visitOne(ctx: Context, script: WatchScript, pkg: String): Visit {
        val svc = PamAccessibilityService.get() ?: return Visit(pkg, Outcome.ERROR)
        val screen = AgentScreen.open(ctx) ?: return Visit(pkg, Outcome.ERROR)
        val start = SystemClock.uptimeMillis()
        visiting = pkg
        return try {
            WatchVisit.run(script, pkg, DisplayWatchScreen(screen, svc), busy = { lastUserMs > start })
        } finally {
            ownUntil[pkg] = SystemClock.uptimeMillis() + OWN_TAIL_MS
            screen.close()
            visiting = null
            synchronized(visitedAt) { visitedAt[pkg] = System.currentTimeMillis() }
        }
    }

    private fun report(at: Long, apps: Map<String, String>, states: Map<String, AppState>, nextMs: Long, unavailable: String? = null, deferred: String? = null,
                       locked: Boolean = false) {
        lastRoundReport = at
        DataSources.publish(source.id, listOf(jsonOf(
            "kind" to "round", "ts_ms" to at, "next_in_s" to nextMs / 1000, "tracking" to states.values.count { it.tracking },
            "apps" to JsonObject(apps.mapValues { JsonPrimitive(it.value) }), "unavailable" to unavailable, "deferred" to deferred,
            "locked" to locked.takeIf { it },
        )))
    }

    private fun orderItem(t: Long, s: WatchScript, pkg: String, c: WatchDiff.OrderChange) = jsonOf(
        "kind" to "order", "ts_ms" to t, "package" to pkg, "app" to s.app, "order_id" to c.order.orderId, "title" to c.order.title,
        "status" to c.order.status, "prev_status" to c.prev, "detail" to c.order.detail,
    )

    private fun chatItem(t: Long, s: WatchScript, pkg: String, c: Chat) = jsonOf(
        "kind" to "chat", "ts_ms" to t, "package" to pkg, "app" to s.app, "conversation" to c.conversation,
        "unread" to c.unread, "preview" to c.preview, "time" to c.time, "muted" to c.muted.takeIf { it },
    )

    @Volatile private var lastPaused: String? = null

    /** Core 说这一轮巡不巡：断线、超时用上次的回答；旧 Core 没有 app_watch.gate 当作照常巡。 */
    private suspend fun corePaused(): String? {
        val g = runCatching { App.graph }.getOrNull() ?: return lastPaused
        val r = runCatching { g.client.request("app_watch.gate", timeoutMs = 10_000, waitConnectedMs = 0) }
        r.exceptionOrNull()?.let { e -> if ((e as? RpcException)?.code == "unknown_method") lastPaused = null; return lastPaused }
        lastPaused = r.getOrNull()?.str("paused")
        return lastPaused
    }

    private fun device(ctx: Context): WatchGate.Device {
        val power = ctx.getSystemService(PowerManager::class.java)
        val battery = ctx.getSystemService(BatteryManager::class.java)
        return WatchGate.Device(
            screenOn = power?.isInteractive ?: false,
            battery = battery?.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY) ?: -1,
            charging = battery?.isCharging ?: false,
            userIdleMs = SystemClock.uptimeMillis() - lastUserMs,
            phoneTask = PhoneTaskRunner.running,
            locked = locked(ctx),
        )
    }

    /** 用户 10 分钟内在主屏用过 [pkg]（不算 Familiar 自己在副屏上看的那几次）；没有使用情况访问权限时当作没用过。 */
    private fun recentlyUsed(ctx: Context, pkg: String): Boolean = runCatching {
        val usm = ctx.getSystemService(UsageStatsManager::class.java) ?: return false
        val now = System.currentTimeMillis()
        val ours = synchronized(visitedAt) { visitedAt[pkg] } ?: 0L
        val events = usm.queryEvents(now - RECENT_USE_MS, now)
        val e = UsageEvents.Event()
        var used = false
        while (events.hasNextEvent()) {
            events.getNextEvent(e)
            if (e.packageName == pkg && e.eventType == UsageEvents.Event.ACTIVITY_RESUMED && e.timeStamp > ours + 5_000) used = true
        }
        used
    }.getOrDefault(false)
}

/** WatchScreen 的产品实现：AgentScreen（shell 副屏）+ Familiar 的无障碍服务读这块屏的窗口。 */
private class DisplayWatchScreen(private val screen: AgentScreen, private val svc: PamAccessibilityService) : WatchScreen {
    override fun open(pkg: String): Int = screen.openQuiet(pkg)

    override suspend fun settle(pkg: String): String? =
        screen.awaitTop(svc, pkg) { ScreenReader.topPackage(it) }.also { if (it == pkg) screen.awaitSettled(svc, pkg) }

    override fun page(pkg: String): WatchPage? = runCatching {
        val read = ScreenReader.read(screen.windows(svc), screen.width, screen.height)
        val nodes = read.windows.filter { it.packageName == pkg }.flatMap { it.nodes }
        val targets = read.entries.mapNotNull { e -> e.element.name.takeIf { it.isNotBlank() }?.let { WatchPage.Target(it, e.element.centerX, e.element.centerY) } }
        WatchPage(read.topPackage, nodes, targets)
    }.getOrNull()

    override fun tap(x: Int, y: Int): Boolean = screen.tap(x, y)
    override fun back(): Boolean = screen.back()

    override fun black(): Boolean? {
        val bmp = screen.frame(maxWidth = 64) ?: return null
        return try {
            val px = IntArray(bmp.width * bmp.height)
            bmp.getPixels(px, 0, bmp.width, 0, 0, bmp.width, bmp.height)
            WatchRead.isBlack(px)
        } finally {
            bmp.recycle()
        }
    }
}

/** 微信主屏补读用的 WatchScreen：用户的主屏 + 无障碍。只读：打开微信、点导航标签（「微信」底栏）、读会话列表，不点进会话、不滚动。
 *  系统弹了「Familiar 想要打开微信」确认（小米关联启动）就记下 [confirmShown] 收手，不替他点；他碰屏由 AppWatch 的事件监听判断。 */
private class MainWatchScreen(private val ctx: Context, private val svc: PamAccessibilityService, private val own: () -> Unit) : WatchScreen {
    var confirmShown = false
        private set

    private fun wins() = svc.windows ?: emptyList()

    override fun open(pkg: String): Int {
        if (ScreenReader.topPackage(wins()) == pkg) return ShellService.START_IN_USE_ON_MAIN
        val intent = ctx.packageManager.getLaunchIntentForPackage(pkg)?.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK) ?: return ShellService.START_NOT_FOUND
        own()
        return if (runCatching { svc.startActivity(intent) }.isSuccess) ShellService.START_OK else ShellService.START_ERROR
    }

    override suspend fun settle(pkg: String): String? {
        var top: String? = null
        repeat(25) {
            top = ScreenReader.topPackage(wins())
            if (top == ImGate.SYSTEM_CONFIRM) { confirmShown = true; return top }
            if (top == pkg) { delay(1_000); return top }
            delay(200)
        }
        return top
    }

    override fun page(pkg: String): WatchPage? = runCatching {
        val m = ctx.resources.displayMetrics
        val read = ScreenReader.read(wins(), m.widthPixels, m.heightPixels)
        val nodes = read.windows.filter { it.packageName == pkg }.flatMap { it.nodes }
        val targets = read.entries.mapNotNull { e -> e.element.name.takeIf { it.isNotBlank() }?.let { WatchPage.Target(it, e.element.centerX, e.element.centerY) } }
        WatchPage(read.topPackage, nodes, targets)
    }.getOrNull()

    override fun tap(x: Int, y: Int): Boolean {
        own()
        return svc.dispatchSimpleGesture(Path().apply { moveTo(x.toFloat(), y.toFloat()) }, 0, AgentScreen.TAP_PRESS_MS)
    }

    override fun back(): Boolean {
        own()
        return svc.performGlobalAction(AccessibilityService.GLOBAL_ACTION_BACK)
    }

    override fun black(): Boolean = false
}
