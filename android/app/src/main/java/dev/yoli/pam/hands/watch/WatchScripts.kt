// 「App 只读巡视」每个 App 的最小读取脚本（主动性设计 §2 第 2 类）：包名、入口（启动后依次点哪几个导航标签）、读哪一类（订单 / 未读会话）。
// 引擎只有一个（WatchVisit + WatchRead）；加一个 App 只在这里加一行。导航标签一律整串匹配，只点这些，别的按钮一概不碰。
// 纯 Kotlin，测试：android/app/src/test/java/dev/yoli/pam/hands/watch/AppWatchTest.kt
package dev.yoli.pam.hands.watch

enum class WatchKind { Orders, Chats }

/** 入口里的一步：点名字整串匹配 [label] 的那一个；[optional] 的找不到就跳过（App 打开时可能已经在这一页）。 */
data class NavStep(val label: Regex, val optional: Boolean = false)

/** [pkgs] 装了哪个用哪个（同一 App 的国内 / 国际版）；[nav] 启动后依次点的导航；读完那一页就走，不翻页、不点进详情、不点进会话。
 *  [mainOnly]：副屏上是黑的（FLAG_SECURE），不上副屏，只在 ImGate.wechatMain 的条件下在主屏上补读（消息巡检，docs/design/im-patrol.md）。 */
data class WatchScript(val id: String, val app: String, val pkgs: List<String>, val kind: WatchKind, val nav: List<NavStep>, val mainOnly: Boolean = false)

object WatchScripts {
    private fun step(rx: String, optional: Boolean = false) = NavStep(Regex(rx), optional)
    private val TO_RECEIVE = step("^待收货(\\s*\\d+)?$")
    private val MESSAGES = step("^消息(\\s*\\(?\\d+\\)?)?$", optional = true)

    val all: List<WatchScript> = listOf(
        WatchScript("pinduoduo", "拼多多", listOf("com.xunmeng.pinduoduo"), WatchKind.Orders, listOf(step("^(个人中心|我的)$"), TO_RECEIVE)),
        WatchScript("taobao", "淘宝", listOf("com.taobao.taobao"), WatchKind.Orders, listOf(step("^(我的淘宝|我的)$"), TO_RECEIVE)),
        WatchScript("jd", "京东", listOf("com.jingdong.app.mall"), WatchKind.Orders, listOf(step("^我的$"), TO_RECEIVE)),
        // 美团：有「订单」底栏的版本直接进；没有的从「我的」进「全部订单」
        WatchScript("meituan", "美团", listOf("com.sankuai.meituan"), WatchKind.Orders,
            listOf(step("^(订单|我的)$"), step("^(全部订单|我的订单|全部)$", optional = true))),
        WatchScript("wechat", "微信", listOf("com.tencent.mm"), WatchKind.Chats, listOf(step("^微信(\\s*\\(\\d+\\))?$", optional = true)), mainOnly = true),
        // 聊天 App 只读会话列表（列表上的预览就是最近一句）；底栏「消息」类标签找不到就是已经在列表页
        WatchScript("feishu", "飞书", listOf("com.ss.android.lark", "com.larksuite.suite"), WatchKind.Chats, listOf(step("^消息$", optional = true))),
        WatchScript("qq", "QQ", listOf("com.tencent.mobileqq"), WatchKind.Chats, listOf(MESSAGES)),
        WatchScript("tim", "TIM", listOf("com.tencent.tim"), WatchKind.Chats, listOf(MESSAGES)),
        WatchScript("wework", "企业微信", listOf("com.tencent.wework"), WatchKind.Chats, listOf(MESSAGES)),
        WatchScript("dingtalk", "钉钉", listOf("com.alibaba.android.rimet"), WatchKind.Chats, listOf(MESSAGES)),
        WatchScript("telegram", "Telegram", listOf("org.telegram.messenger", "org.telegram.messenger.web"), WatchKind.Chats, listOf(step("^(全部|All|All Chats)$", optional = true))),
        WatchScript("whatsapp", "WhatsApp", listOf("com.whatsapp"), WatchKind.Chats, listOf(step("^(Chats|聊天|对话)$", optional = true))),
        WatchScript("line", "LINE", listOf("jp.naver.line.android"), WatchKind.Chats, listOf(step("^(聊天|Chats)$", optional = true))),
        WatchScript("slack", "Slack", listOf("com.Slack"), WatchKind.Chats, listOf(step("^(DMs|私信)$", optional = true))),
        WatchScript("discord", "Discord", listOf("com.discord"), WatchKind.Chats, listOf(step("^(Messages|消息|私信)$", optional = true))),
    )

    fun of(id: String): WatchScript? = all.firstOrNull { it.id == id }
}
