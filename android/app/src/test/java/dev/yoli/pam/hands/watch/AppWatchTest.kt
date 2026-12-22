package dev.yoli.pam.hands.watch

import dev.yoli.pam.hands.mika.UiTreeNode
import dev.yoli.pam.hands.shell.ShellService
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** App 只读巡视：假页面树读订单 / 未读会话，假副屏走脚本，变化比对、调度、推迟条件。 */
class AppWatchTest {
    private fun t(text: String, x1: Int = 0, x2: Int = 600, y: Int = 0, desc: String? = null) =
        UiTreeNode(role = "TextView", bounds = listOf(x1, y, x2, y + 20), text = text, description = desc)
    private fun box(vararg kids: UiTreeNode, clickable: Boolean = false) =
        UiTreeNode(role = "ViewGroup", bounds = listOf(0, 0, 999, 100), clickable = clickable, children = kids.toList())
    private fun list(vararg rows: UiTreeNode) = UiTreeNode(role = "RecyclerView", bounds = listOf(0, 0, 999, 999), scrollable = true, children = rows.toList())

    // 拼多多 待收货：顶上一排标签（也是可滚动的），下面两张订单卡
    private val pddOrders = listOf(box(
        list(box(t("全部")), box(t("待付款")), box(t("待收货"), t("2", 300, 340))),
        list(
            box(t("拼多多官方旗舰店"), t("抽纸 10 包 原木纸巾家用实惠装"), t("¥19.90"), t("x1"), t("派送中"),
                t("【北京市】快件正在派送，快递员王师傅 138****0000"), t("查看物流"), t("确认收货")),
            box(t("农夫山泉 饮用天然水 19L*1桶"), t("运输中"), t("订单编号：251111-998877665"), t("【上海转运中心】已发出"), t("延长收货")),
        ),
    ))

    // 微信会话列表：两个有未读（一个带角标数字、一个免打扰带「[3条]」），一个没未读，一个订阅号
    private val wechatList = listOf(box(
        list(
            box(t("LL"), t("家里水快喝完了"), t("10:42", 850, 960), t("2", 120, 150)),
            box(t("产品群"), t("[3条] 王五: 明早评审改到十点"), t("昨天", 850, 960)),
            box(t("张三"), t("好的"), t("周一", 850, 960)),
            box(t("订阅号消息"), t("某公众号：今日推送"), t("5", 120, 150)),
        ),
        box(t("微信(3)"), t("通讯录"), t("发现"), t("我")),
    ))

    @Test fun readsOrdersFromPddPage() {
        val o = WatchRead.orders(pddOrders)
        assertEquals(listOf("派送中", "运输中"), o.map { it.status })
        assertEquals("抽纸 10 包 原木纸巾家用实惠装", o[0].title)
        assertEquals("【北京市】快件正在派送，快递员王师傅 138****0000", o[0].detail)
        assertNull(o[0].orderId)
        assertEquals("251111-998877665", o[1].orderId)
        assertEquals("251111-998877665", o[1].key)
        assertEquals("农夫山泉 饮用天然水 19L*1桶", o[1].title)
    }

    @Test fun readsOnlyUnreadChats() {
        val c = WatchRead.chats(wechatList)
        assertEquals(listOf("LL", "产品群"), c.map { it.conversation })
        assertEquals(2, c[0].unread)
        assertEquals("10:42", c[0].time)
        assertEquals("王五: 明早评审改到十点", c[1].preview)
        assertEquals(3, c[1].unread)
        assertEquals(listOf(false, true), c.map { it.muted }) // 「[3条]」前缀 = 免打扰
    }

    @Test fun fallsBackToClickableCardsWithoutAList() {
        val page = listOf(box(
            box(t("美团外卖 · 老王麻辣烫"), t("骑手正在送货，预计 12:30 送达"), clickable = true),
            box(t("瑞幸咖啡（望京店）"), t("已完成"), clickable = true),
        ))
        val o = WatchRead.orders(page)
        assertEquals(listOf("派送中", "已签收"), o.map { it.status })
        assertEquals("美团外卖 · 老王麻辣烫", o[0].title)
    }

    @Test fun secretNodesAreNotRead() {
        val page = listOf(list(box(t("张三"), UiTreeNode(role = "EditText", bounds = listOf(0, 0, 500, 20), text = "[redacted]", secret = true), t("1", 120, 150))))
        assertTrue(WatchRead.chats(page).isEmpty())
    }

    @Test fun blackFrameIsSecure() {
        assertTrue(WatchRead.isBlack(IntArray(100) { 0xff000000.toInt() }))
        assertFalse(WatchRead.isBlack(IntArray(100) { if (it < 50) 0xff000000.toInt() else 0xffffffff.toInt() }))
        assertFalse(WatchRead.isBlack(IntArray(0)))
    }

    // ---------- 假副屏 ----------
    private class FakeScreen(var start: Int = ShellService.START_OK, val pages: MutableList<WatchPage?>, var blackFrame: Boolean? = false) : WatchScreen {
        val taps = mutableListOf<String>()
        var backs = 0
        var reads = 0
        private var current: WatchPage? = null
        override fun open(pkg: String) = start
        override suspend fun settle(pkg: String) = pkg
        override fun page(pkg: String): WatchPage? { reads++; current = if (pages.size > 1) pages.removeAt(0) else pages.firstOrNull(); return current }
        override fun tap(x: Int, y: Int): Boolean { taps += current!!.targets.first { it.x == x && it.y == y }.name; return true }
        override fun back(): Boolean { backs++; return true }
        override fun black() = blackFrame
    }

    private fun page(nodes: List<UiTreeNode>, vararg targets: String) =
        WatchPage("p", nodes, targets.mapIndexed { i, n -> WatchPage.Target(n, 10 * i + 5, 900) })

    private val pdd = WatchScripts.of("pinduoduo")!!
    private val wechat = WatchScripts.of("wechat")!!
    private fun run(script: WatchScript, s: FakeScreen, busy: () -> Boolean = { false }) =
        runBlocking { WatchVisit.run(script, "p", s, busy) { } }

    @Test fun visitTapsOnlyNavigationLabels() {
        val home = page(listOf(box(t("首页推荐"))), "首页", "立即购买", "个人中心")
        val me = page(listOf(box(t("我的订单"))), "待付款", "待收货 2", "退款/售后", "去支付")
        val s = FakeScreen(pages = mutableListOf(home, me, page(pddOrders, "查看物流", "确认收货")))
        val v = run(pdd, s)
        assertEquals(Outcome.OK, v.outcome)
        assertEquals(listOf("个人中心", "待收货 2"), s.taps)
        assertEquals(2, v.orders.size)
    }

    @Test fun skipsAppInUseOnMainScreen() {
        val s = FakeScreen(start = ShellService.START_IN_USE_ON_MAIN, pages = mutableListOf(page(pddOrders)))
        assertEquals(Outcome.IN_USE, run(pdd, s).outcome)
        assertEquals(0, s.reads)
        assertEquals(Outcome.NOT_INSTALLED, run(pdd, FakeScreen(start = ShellService.START_NOT_FOUND, pages = mutableListOf())).outcome)
    }

    @Test fun secureWindowFallsBackToTreeThenSkips() {
        val tree = FakeScreen(pages = mutableListOf(page(wechatList, "微信(3)")), blackFrame = true)
        val v = run(wechat, tree)
        assertEquals(Outcome.OK_SECURE_TREE, v.outcome)
        assertEquals(2, v.chats.size)
        val nothing = FakeScreen(pages = mutableListOf(page(emptyList())), blackFrame = true)
        assertEquals(Outcome.SECURE, run(wechat, nothing).outcome)
        assertEquals(Outcome.UNREADABLE, run(wechat, FakeScreen(pages = mutableListOf(page(emptyList())))).outcome)
    }

    @Test fun popupGetsBackKeyNotATap() {
        val ad = page(listOf(box(t("开屏广告"))), "跳过", "立即领取")
        val s = FakeScreen(pages = mutableListOf(ad, page(listOf(box(t("首页"))), "个人中心"), page(listOf(box(t("x"))), "待收货"), page(pddOrders)))
        assertEquals(Outcome.OK, run(pdd, s).outcome)
        assertEquals(1, s.backs)
        assertEquals(listOf("个人中心", "待收货"), s.taps)
    }

    @Test fun stopsOnLoginNavFailureAndUserActivity() {
        assertEquals(Outcome.NEED_LOGIN, run(pdd, FakeScreen(pages = mutableListOf(page(listOf(box(t("欢迎"))), "手机号登录")))).outcome)
        val stuck = FakeScreen(pages = mutableListOf(page(listOf(box(t("首页"))), "首页", "立即购买")))
        assertEquals(Outcome.NAV_FAILED, run(pdd, stuck).outcome)
        assertTrue(stuck.taps.isEmpty())
        assertEquals(Outcome.USER_BUSY, run(pdd, FakeScreen(pages = mutableListOf(page(pddOrders))), busy = { true }).outcome)
    }

    @Test fun optionalTabAlreadyOpenIsFine() {
        val s = FakeScreen(pages = mutableListOf(page(wechatList, "通讯录", "发现", "我")))
        val v = run(wechat, s)
        assertEquals(Outcome.OK, v.outcome)
        assertTrue(s.taps.isEmpty())
        assertEquals(listOf("LL", "产品群"), v.chats.map { it.conversation })
    }

    // ---------- 比对 ----------
    private fun order(key: String, status: String, title: String = "t-$key") = Order(key, null, title, status, null)

    @Test fun orderChangesOnlyWhenStatusMoves() {
        val (first, snap1) = WatchDiff.orders(AppState(), listOf(order("a", "已发货"), order("b", "已签收")))
        assertEquals(listOf("a"), first.map { it.order.key }) // 第一次见到就已签收的不算事件
        val s1 = AppState(orders = snap1)
        assertTrue(WatchDiff.orders(s1, listOf(order("a", "已发货"), order("b", "已签收"))).first.isEmpty())
        val (moved, _) = WatchDiff.orders(s1, listOf(order("a", "派送中"), order("b", "已签收")))
        assertEquals(listOf("派送中" to "已发货"), moved.map { it.order.status to it.prev })
    }

    @Test fun orderGoneFromListMeansProbablyReceived() {
        val s = AppState(orders = mapOf("a" to AppState.OrderSnap("派送中", "抽纸", null), "b" to AppState.OrderSnap("运输中", "水", "251")))
        val (gone, snap) = WatchDiff.orders(s, listOf(order("b", "运输中")))
        assertEquals(listOf(WatchDiff.GONE to "派送中"), gone.map { it.order.status to it.prev })
        assertEquals("抽纸", gone[0].order.title)
        assertEquals(setOf("b"), snap.keys)
        // 一单没读出来、页面也没说「暂无订单」：不当成都签收了
        val (none, kept) = WatchDiff.orders(s, emptyList())
        assertTrue(none.isEmpty())
        assertEquals(s.orders, kept)
        assertEquals(2, WatchDiff.orders(s, emptyList(), listEmpty = true).first.size)
    }

    @Test fun chatChangesOnNewLastLine() {
        val c = Chat("LL", "家里水快喝完了", 1, null)
        val (first, snap) = WatchDiff.chats(AppState(), listOf(c))
        assertEquals(1, first.size)
        assertTrue(WatchDiff.chats(AppState(chats = snap), listOf(c.copy(unread = 2))).first.isEmpty())
        assertEquals(1, WatchDiff.chats(AppState(chats = snap), listOf(c.copy(preview = "要不要买水"))).first.size)
        assertTrue(WatchDiff.chats(AppState(chats = snap), emptyList()).second.isEmpty()) // 读过了就从快照里去掉
    }

    // ---------- 调度与推迟 ----------
    @Test fun scheduleFollowsWhatIsGoingOn() {
        val now = 100 * 3_600_000L
        val tracking = AppState(readAt = now - 50 * 60_000L, orders = mapOf("a" to AppState.OrderSnap("运输中", "x", null)))
        val idle = AppState(readAt = now - 50 * 60_000L)
        val failed = AppState(readAt = now - 13 * 3_600_000L, triedAt = now - 5 * 60_000L)
        val states = mapOf("t" to tracking, "i" to idle, "f" to failed)
        assertEquals(listOf("t"), WatchSchedule.due(states, listOf("t", "i", "f", "new").filter { it != "new" }, now))
        assertEquals(listOf("new"), WatchSchedule.due(states, listOf("new"), now)) // 没看过的马上看
        assertEquals(5 * 60_000L, WatchSchedule.nextIn(mapOf("f" to failed), listOf("f"), now)) // 没读成：10 分钟后再试
        assertEquals(WatchSchedule.MIN_MS, WatchSchedule.nextIn(states, listOf("t"), now))
        assertEquals(WatchSchedule.IDLE_MS - 50 * 60_000L, WatchSchedule.nextIn(mapOf("i" to idle), listOf("i"), now))
    }

    @Test fun gateDefersWhenPhoneIsBusyOrAsleep() {
        fun d(on: Boolean = true, b: Int = 80, ch: Boolean = false, idle: Long = 60_000L, task: Boolean = false) = WatchGate.check(WatchGate.Device(on, b, ch, idle, task))
        assertEquals(WatchGate.Decision.Go, d())
        assertEquals("熄屏", (d(on = false) as WatchGate.Decision.Defer).reason)
        assertEquals("低电量", (d(b = 15) as WatchGate.Decision.Defer).reason)
        assertEquals(WatchGate.Decision.Go, d(b = 15, ch = true))
        assertEquals("用户在用手机", (d(idle = 5_000L) as WatchGate.Decision.Defer).reason)
        assertEquals("手机任务在跑", (d(task = true) as WatchGate.Decision.Defer).reason)
        // T-228：熄屏在充电时也巡（熄屏时没有「用户在用」）；Core 说主动消息关着 / 后台暂停中就不巡，哪怕别的条件都满足
        assertEquals(WatchGate.Decision.Go, d(on = false, ch = true, idle = 0L))
        val paused = WatchGate.check(WatchGate.Device(true, 80, true, 60_000L, false, paused = "后台暂停中"))
        assertEquals("后台暂停中", (paused as WatchGate.Decision.Defer).reason)
        assertEquals("主动消息关着", (WatchGate.check(WatchGate.Device(false, 80, true, 0L, false, paused = "主动消息关着")) as WatchGate.Decision.Defer).reason)
    }

    @Test fun stateRoundTrips() {
        val s = AppState(readAt = 5, triedAt = 7, orders = mapOf("k" to AppState.OrderSnap("派送中", "抽纸", "251")), chats = mapOf("LL" to "水"))
        assertEquals(s, AppState.parse(s.toJson().toString()))
        assertEquals(AppState(), AppState.parse("not json"))
        assertTrue(s.tracking)
        assertFalse(AppState(orders = mapOf("k" to AppState.OrderSnap("已签收", "x", null))).tracking)
    }

    @Test fun scriptsAreOnePerAppWithAnchoredNav() {
        assertEquals(listOf("pinduoduo", "taobao", "jd", "meituan", "wechat", "feishu", "qq", "tim", "wework", "dingtalk", "telegram", "whatsapp", "line", "slack", "discord"),
            WatchScripts.all.map { it.id })
        assertEquals(WatchScripts.all.map { it.id }.toSet().size, WatchScripts.all.size)
        assertEquals(listOf("wechat"), WatchScripts.all.filter { it.mainOnly }.map { it.id }) // 微信不上副屏（FLAG_SECURE）
        for (s in WatchScripts.all) for (n in s.nav) assertTrue(s.id, n.label.pattern.startsWith("^") && n.label.pattern.endsWith("$"))
        assertEquals(WatchKind.Chats, wechat.kind)
    }

    @Test fun commandsGivenInFamiliarCountAsInUse() {
        val own = "dev.yoli.pam"
        assertTrue(WatchGate.userEvent("TYPE_WINDOW_CONTENT_CHANGED", "com.tencent.mm", own))
        assertTrue(WatchGate.userEvent("TYPE_VIEW_CLICKED", own, own))
        assertTrue(WatchGate.userEvent("TYPE_VIEW_TEXT_CHANGED", own, own))
        assertFalse(WatchGate.userEvent("TYPE_WINDOW_CONTENT_CHANGED", own, own))  // 流式出字
        assertFalse(WatchGate.userEvent("TYPE_VIEW_SCROLLED", own, own))           // 自动滚到底
        assertFalse(WatchGate.userEvent("TYPE_VIEW_CLICKED", null, own))
    }
}
