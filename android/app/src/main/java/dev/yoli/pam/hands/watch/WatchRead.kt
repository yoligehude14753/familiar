// 「App 只读巡视」的读页面（通用，不分 App）：副屏上那一页的无障碍节点树（UiTreeNode，ScreenReader.read 出的）→ 一行行（列表里的每一项）→
// 订单（状态、订单号、商品名、物流一句）或未读会话（会话名、最后一句、未读数、时间）。不认 resource-id，只看文字和位置，改版了也大致能读。
// 黑屏判定照 Mika core/uistate/ScreenDiagnosis.kt 的「secure window: the frame stays black」：副屏画面全黑 = FLAG_SECURE 页面，照实记下，仍按节点树读。
// 纯 Kotlin，测试：android/app/src/test/java/dev/yoli/pam/hands/watch/AppWatchTest.kt
package dev.yoli.pam.hands.watch

import dev.yoli.pam.hands.mika.ScreenReader
import dev.yoli.pam.hands.mika.UiTreeNode

/** 一次读到的页面。[top]：副屏最上面的包；[nodes]：这个 App 窗口的节点树；[targets]：有名字的元素和它在屏上的像素中心（导航只点这些）。 */
data class WatchPage(val top: String?, val nodes: List<UiTreeNode>, val targets: List<Target>) {
    data class Target(val name: String, val x: Int, val y: Int)
    val texts: List<String> by lazy { WatchRead.texts(nodes) }
    val hasContent: Boolean get() = texts.isNotEmpty()
}

data class Order(val key: String, val orderId: String?, val title: String, val status: String, val detail: String?)
/** [muted]：读出来这个会话设了免打扰（「[N条]」前缀、免打扰 / 静音图标的描述）；读不出就是 false，不等于没设。 */
data class Chat(val conversation: String, val preview: String, val unread: Int, val time: String?, val muted: Boolean = false)

object WatchRead {
    private const val MAX_ORDERS = 20
    private const val MAX_CHATS = 10
    /** 未读角标的最大宽度（归一化 0–999）：会话列表里正文也可能只是一个数字，角标窄。 */
    private const val BADGE_MAX_WIDTH = 120

    /** 状态归一：从具体到笼统排，一行里先命中的算。 */
    private val STATUS: List<Pair<String, Regex>> = listOf(
        "已签收" to Regex("已签收|已送达|订单已送达|交易成功|已完成"),
        "已取消" to Regex("已取消|交易关闭"),
        "已退款" to Regex("退款成功|已退款"),
        "退款中" to Regex("退款中|售后中"),
        "待取件" to Regex("待取件|取件码|已到达.{0,12}(驿站|自提|快递柜)|已放入.{0,8}(驿站|快递柜)"),
        "派送中" to Regex("派送中|派件中|正在派送|正在配送|配送中|骑手正在|骑手已取|送货中"),
        "运输中" to Regex("运输中|已揽收|揽件|在途"),
        "已发货" to Regex("已发货"),
        "待发货" to Regex("待发货|等待发货|商家已接单|备货中|待出库"),
        "待收货" to Regex("^(待收货|等待收货)$"),
        "待使用" to Regex("^待使用$"),
    )
    /** 到了这几个就不用再跟了。 */
    val FINAL = setOf("已签收", "已取消", "已退款")
    private val ORDER_ID = Regex("订单(?:编号|号)\\s*[:：]?\\s*([0-9A-Za-z-]{8,40})")
    private val LOGISTICS = Regex("快件|快递|驿站|派送|派件|签收|到达|揽收|运输|骑手|预计|送达|发出|转运")
    private val NOT_TITLE = Regex(
        "^(查看物流|确认收货|再买一单|延长收货|申请售后|联系商家|联系卖家|联系客服|更多|评价|去评价|删除订单|催发货|修改地址|加入购物车|再来一单|追加评价|" +
            "分享|退换/售后|退款/售后|取消订单|付款|立即付款|去支付|查看详情|订单详情|进店|店铺|全部|待付款|待发货|待收货|待评价|售后)$" +
            "|^[¥￥]\\s*[\\d.,]+$|^(实付|合计|共|总价|需付款|应付)|^[x×]\\s*\\d+$|^\\d+$|^\\d+(\\.\\d+)?$")
    private val TIME = Regex("^(\\d{1,2}:\\d{2}|昨天.*|前天.*|星期.|周.|\\d{1,2}/\\d{1,2}|\\d{1,2}月\\d{1,2}日|\\d{4}[/-]\\d{1,2}[/-]\\d{1,2}|刚刚|\\d+\\s*分钟前)$")
    private val BADGE = Regex("^(\\d{1,3}|\\d{1,3}\\+|99\\+|…)$")
    private val BADGE_DESC = Regex("(\\d+)\\s*条(?:未读|新消息)")
    private val MUTED_COUNT = Regex("^\\[(\\d+)\\s*条]\\s*")
    /** 免打扰标记：只有描述没有文字的图标（「免打扰」「已静音」「Muted」），或整串就是「免打扰」的文字；聊天内容里提到静音不算 */
    private val MUTE_DESC = Regex("免打扰|静音|muted|mute", RegexOption.IGNORE_CASE)
    private val MUTE_TEXT = Regex("^(消息)?免打扰$|^已?静音$|^muted$", RegexOption.IGNORE_CASE)
    private val NOT_A_CHAT = setOf("订阅号消息", "服务通知", "服务号", "微信支付", "微信团队", "腾讯新闻", "文件传输助手", "折叠的群聊")
    private val POPUP = Regex("^(跳过|关闭|我知道了|知道了|以后再说|暂不|暂不需要|下次再说)$")
    private val LOGIN = Regex("^(登录|手机号登录|立即登录|登录/注册|一键登录|其他手机号登录|密码登录)$")

    private fun own(n: UiTreeNode): String? =
        (n.text ?: n.description)?.trim()?.takeIf { it.isNotEmpty() && it != ScreenReader.REDACTED && !n.secret }

    /** 节点树里的文字（按树的顺序，同一个节点的 text 优先于 description，去掉密码类）。 */
    fun texts(nodes: List<UiTreeNode>): List<String> = buildList {
        fun walk(n: UiTreeNode) { own(n)?.let { add(it) }; n.children.forEach { walk(it) } }
        nodes.forEach(::walk)
    }

    /** 一行 = 列表里的一项：最大的可滚动容器的每个孩子；没有可滚动容器（部分自绘界面）时退回「带两段以上文字、里面没有更小的这种节点的可点节点」。 */
    fun rows(nodes: List<UiTreeNode>): List<List<UiTreeNode>> {
        val lists = mutableListOf<UiTreeNode>()
        fun findLists(n: UiTreeNode) { if (n.scrollable && n.children.size >= 2) lists += n; n.children.forEach(::findLists) }
        nodes.forEach(::findLists)
        val fromLists = lists.flatMap { l -> l.children.map { flatten(it) } }.filter { r -> r.count { own(it) != null } >= 2 }
        if (fromLists.isNotEmpty()) return fromLists
        val out = mutableListOf<List<UiTreeNode>>()
        fun cards(n: UiTreeNode): Boolean {
            val inner = n.children.map(::cards).any { it }
            if (inner) return true
            val flat = flatten(n)
            if (n.clickable && flat.count { own(it) != null } >= 2) { out += flat; return true }
            return false
        }
        nodes.forEach(::cards)
        return out
    }

    private fun flatten(n: UiTreeNode): List<UiTreeNode> = buildList {
        fun w(x: UiTreeNode) { add(x); x.children.forEach { w(it) } }
        w(n)
    }

    fun status(texts: List<String>): String? = STATUS.firstOrNull { (_, rx) -> texts.any { rx.containsMatchIn(it) } }?.first

    fun orders(nodes: List<UiTreeNode>): List<Order> = rows(nodes).mapNotNull { row ->
        val texts = row.mapNotNull(::own).distinct()
        val status = status(texts) ?: return@mapNotNull null
        val id = texts.firstNotNullOfOrNull { ORDER_ID.find(it)?.groupValues?.get(1) }
        val statusTexts = texts.filter { t -> STATUS.any { (_, rx) -> rx.matches(t) } }.toSet()
        val detail = texts.filter { it !in statusTexts && LOGISTICS.containsMatchIn(it) && it.length >= 6 }.maxByOrNull { it.length }
        val title = texts.filter { it !in statusTexts && it != detail && it.length >= 4 && !NOT_TITLE.containsMatchIn(it) && !ORDER_ID.containsMatchIn(it) && !TIME.matches(it) }
            .maxByOrNull { it.length } ?: return@mapNotNull null
        Order(id ?: title.take(40), id, title.take(60), status, detail?.take(80))
    }.distinctBy { it.key }.take(MAX_ORDERS)

    /** 会话列表里有未读的会话（没数字的小红点读不到未读数，免打扰群看「[3条]」前缀）。 */
    fun chats(nodes: List<UiTreeNode>): List<Chat> = rows(nodes).mapNotNull { row ->
        val named = row.mapNotNull { n -> own(n)?.let { n to it } }
        var unread = 0
        val rest = mutableListOf<String>()
        var time: String? = null
        var muted = false
        for ((n, t) in named) {
            val narrow = n.bounds.size == 4 && n.bounds[2] - n.bounds[0] in 1..BADGE_MAX_WIDTH
            when {
                MUTE_TEXT.matches(t) || (n.text.isNullOrBlank() && t.length <= 12 && MUTE_DESC.containsMatchIn(t)) -> muted = true
                BADGE_DESC.containsMatchIn(t) -> unread = maxOf(unread, BADGE_DESC.find(t)!!.groupValues[1].toInt())
                narrow && BADGE.matches(t) -> unread = maxOf(unread, t.trimEnd('+').toIntOrNull() ?: 99)
                time == null && TIME.matches(t) -> time = t
                t !in rest -> rest += t
            }
        }
        val name = rest.firstOrNull() ?: return@mapNotNull null
        var preview = rest.drop(1).maxByOrNull { it.length } ?: return@mapNotNull null
        MUTED_COUNT.find(preview)?.let { m -> unread = maxOf(unread, m.groupValues[1].toInt()); preview = preview.removeRange(m.range).trim(); muted = true }
        if (unread <= 0 || name in NOT_A_CHAT || preview.isEmpty()) return@mapNotNull null
        Chat(name.take(60), preview.take(200), unread, time, muted)
    }.distinctBy { it.conversation }.take(MAX_CHATS)

    /** 这一页上名字整串匹配 [step] 的导航目标。 */
    fun target(page: WatchPage, step: NavStep): WatchPage.Target? = page.targets.firstOrNull { step.label.matches(it.name.trim()) }

    private val EMPTY = Regex("暂无.{0,6}(订单|记录)|没有.{0,8}订单|空空如也|还没有订单")
    fun emptyList(page: WatchPage): Boolean = page.texts.any { EMPTY.containsMatchIn(it) }

    fun hasPopup(page: WatchPage): Boolean = page.targets.any { POPUP.matches(it.name.trim()) }
    fun needsLogin(page: WatchPage): Boolean = page.targets.any { LOGIN.matches(it.name.trim()) }

    /** 抽样的像素（ARGB）几乎全黑：FLAG_SECURE 页面在副屏上的样子。没有像素算不出，返回 false。 */
    fun isBlack(pixels: IntArray): Boolean {
        if (pixels.isEmpty()) return false
        val dark = pixels.count { p -> (p shr 16 and 0xff) < 10 && (p shr 8 and 0xff) < 10 && (p and 0xff) < 10 }
        return dark >= pixels.size * 98 / 100
    }
}
