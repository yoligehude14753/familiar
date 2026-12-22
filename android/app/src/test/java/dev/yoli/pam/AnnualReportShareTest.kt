// 年报卡分享（Android）：固定文案 + 完整链接的拼装，以及「只交给系统分享、绝不替用户发」这条边界。
// 纯逻辑测 ui/WidgetCards.kt 的 AnnualReportShare：不构造 Intent、不需要 Activity / Robolectric（本机不跑 gradle，等 daheng 上跑）。
package dev.yoli.pam

import dev.yoli.pam.ui.AnnualReportShare
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class AnnualReportShareTest {
    private fun parse(s: String) = Json.parseToJsonElement(s) as JsonObject

    // 一整条带路径、token、查询串和 fragment 的分享链接：中间任何一处被截断都要挂
    private val url = "https://relay.example/v1/shared/AbCdEfGh-9_123?from=annual&v=1#top"

    /** 复制全文 = 固定文案 + 换行 + 完整链接；「复制链接」只给链接本身。 */
    @Test fun payloadContainsFixedCopyAndFullUrl() {
        // 文案原样冻结：与 web/lib/annualReportShare.ts 的 ANNUAL_REPORT_SHARE_TEXT 一字不差，改一处必须改两处
        assertEquals("Hi，这是familiar帮我总结的我使用agent的一年。下载familiar 来帮你总结你的AI 2026吧", AnnualReportShare.MESSAGE)

        val payload = AnnualReportShare.payload(url)
        assertEquals(AnnualReportShare.MESSAGE + "\n" + url, payload)
        assertTrue(payload.startsWith(AnnualReportShare.MESSAGE))
        assertTrue(payload.endsWith(url))
        assertTrue(payload.contains("\n$url"))
        // 完整链接：一个字都不少（没有省略号、没有把 query / fragment 切掉）
        assertEquals(url.length, payload.length - AnnualReportShare.MESSAGE.length - 1)
        assertTrue(payload.contains("AbCdEfGh-9_123?from=annual&v=1#top"))

        // 三个动作各自给什么：「复制链接」= 链接，「复制全文」= 文案 + 链接
        assertEquals(url, AnnualReportShare.copyTextFor(url, link = true))
        assertEquals(payload, AnnualReportShare.copyTextFor(url, link = false))
        val englishMessage = "Hi, Familiar made a recap of my year using AI agents."
        assertEquals("$englishMessage\n$url", AnnualReportShare.payload(url, englishMessage))
        assertEquals("$englishMessage\n$url", AnnualReportShare.copyTextFor(url, englishMessage, link = false))

        // 卡上显示的链接：Core 给了就原样显示（READY），没给就明确「这台还没有可分享链接」
        assertEquals(AnnualReportShare.LinkState.READY to url, AnnualReportShare.resolve(parse("""{"share_url":"$url"}""")))
        assertEquals(AnnualReportShare.LinkState.UNAVAILABLE to null,
            AnnualReportShare.resolve(parse("""{"ok":false,"error":"no_public_base","message":"这台电脑还没有对外地址"}""")))
        assertEquals(AnnualReportShare.LinkState.UNAVAILABLE to null, AnnualReportShare.resolve(null, "no_public_base"))
        assertEquals(AnnualReportShare.LinkState.FAILED to null, AnnualReportShare.resolve(null, "offline"))
        assertEquals(AnnualReportShare.LinkState.FAILED to null, AnnualReportShare.resolve(parse("""{"ok":false,"error":"not_found"}""")))
        // 不是绝对 http(s) 地址的不算能分享（空串 / 只有裸路径）
        assertEquals(false, AnnualReportShare.shareable(""))
        assertEquals(false, AnnualReportShare.shareable("/v1/shared/AbCdEfGh"))
        assertEquals(false, AnnualReportShare.shareable(null))
        assertEquals(true, AnnualReportShare.shareable(url))
    }

    /** 平台快捷入口与系统分享都只递内容：ACTION_SEND + 纯文本，发送键留在目标 App 里；没有任何「已发送」的说法。 */
    @Test fun platformTargetsDoNotAutoSend() {
        val title = "我的 AI 2026"

        // 平台入口：只限定包名，动作仍是 ACTION_SEND，extras 只有标题和全文（没有流 / URI / HTML 版 / 会话 id）
        assertTrue(AnnualReportShare.TARGETS.map { it.pkg }.toSet().size >= 3)
        for (t in AnnualReportShare.TARGETS) {
            val spec = AnnualReportShare.sendSpec(title, url, t.pkg)
            assertEquals(AnnualReportShare.ACTION, spec.action)
            assertEquals("android.intent.action.SEND", spec.action)
            assertEquals("text/plain", spec.type)
            assertEquals(setOf("android.intent.extra.SUBJECT", "android.intent.extra.TEXT"), spec.extras.keys)
            assertEquals(title, spec.extras["android.intent.extra.SUBJECT"])
            assertEquals(AnnualReportShare.payload(url), spec.extras["android.intent.extra.TEXT"])
            assertEquals(t.pkg, spec.pkg)
            // 不带任何 flag：没有「发完就清栈 / 静默完成」这类味道
            assertTrue("平台入口不该带 flag：${spec.flags}", spec.flags == 0)
        }

        // 系统分享：不 setPackage，交给系统选择器让用户自己选 App
        val system = AnnualReportShare.sendSpec(title, url)
        assertNull(system.pkg)
        assertEquals(AnnualReportShare.payload(url), system.extras["android.intent.extra.TEXT"])

        // 端上只允许 ACTION_SEND 这唯一一个 action（没有 SEND_MULTIPLE、没有某个 App 的私有发布 action）
        val actions = (AnnualReportShare.TARGETS.map { it.pkg } + listOf(null))
            .map { AnnualReportShare.sendSpec(title, url, it).action }.toSet()
        assertEquals(setOf("android.intent.action.SEND"), actions)

        // 文案里不许出现「已发送」这种替用户发完的说法：发送动作在目标 App 里，端上只说复制 / 打开
        assertNoSentClaim()
    }

    /** 两个渠道的 annual_report_* 键一一对应，且没有一条文案宣称「已发送」。 */
    private fun assertNoSentClaim() {
        val claim = listOf("已发送", "已经发送", "发送成功", "has been sent", "Sent to", "was sent")
        for (dir in listOf("src/main/res/values", "src/global/res/values")) {
            val root = File(dir).takeIf { it.isDirectory } ?: File("app/$dir")
            val f = File(root, "strings_widget_cards.xml")
            assertTrue("缺文件：${f.path}", f.isFile)
            val text = f.readText()
            val keys = Regex("""<string name="(annual_report_[^"]+)">(.*?)</string>""", RegexOption.DOT_MATCHES_ALL)
                .findAll(text).associate { it.groupValues[1] to it.groupValues[2] }
            assertTrue("${f.path} 里没有年报分享文案", keys.isNotEmpty())
            assertTrue("${f.path} 缺少版本对应的分享文案", keys.containsKey("annual_report_share_message"))
            val expected = if (dir.contains("global")) {
                "Hi, Familiar made a recap of my year using AI agents. Download Familiar to make your AI 2026 recap."
            } else {
                "Hi，这是familiar帮我总结的我使用agent的一年。下载familiar 来帮你总结你的AI 2026吧"
            }
            assertEquals("${f.path} 分享文案未按版本设置", expected, keys["annual_report_share_message"])
            for ((k, v) in keys) {
                val hit = claim.firstOrNull { v.contains(it, ignoreCase = true) }
                assertNull("$k 在 ${f.path} 里说「$hit」：端上不许替用户宣布发完了", hit)
            }
        }
    }
}
