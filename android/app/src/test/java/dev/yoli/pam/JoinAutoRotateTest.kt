// 首开卡死（wave12 node_taken）的回归守卫：
//   重装 App / pm clear 之后 node_id 又从 ANDROID_ID 派生出来（data/SecureStore.nodeId），跟上次安装一模一样，
//   第一次加入必被 Core 判 node_taken（core/src/pam/identity/auth.py::_require_joinable）。以前端上只把「用新设备标识重试」
//   摆给用户，用户不点就永远卡在首屏（K20 真机 fo_02/fo_03、两台模拟器各自独立复现）。
//   现在：node_taken → 自动换一次设备标识、拿**同一条**链接（Core 在冲突分支不消费一次性令牌）静默重放；
//   第二次还被拒才说话，且文案里不再出现 node_taken 这种内部码。
// 纯逻辑 + 静态守卫两条都测：纯逻辑盯「自动换几次」，静态守卫盯「这条自动路真的接在 JoinRejected 上、文案真的换了」。
package dev.yoli.pam

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class JoinAutoRotateTest {
    private fun src(rel: String): String =
        (File("src/$rel").takeIf { it.exists() } ?: File("app/src/$rel")).readText()

    private val link = "familiar://join#eyJ2IjoxLCJ0IjoicHB0X3l5eXkifQ"

    // ── 纯逻辑：什么时候自动换标识 ──

    @Test fun autoRotatesOnceForNodeTakenOnly() {
        // 第一次 node_taken：这条链接还没自动换过 → 自动换标识 + 重放
        assertTrue(shouldAutoRotateOnTaken(JOIN_NODE_TAKEN, link, null))
        // 同一条链接第二次还是 node_taken：不再换（否则会一条接一条地换下去，在核上堆僵尸设备行）
        assertFalse(shouldAutoRotateOnTaken(JOIN_NODE_TAKEN, link, link))
        // 换了一条链接（重新扫码 / 粘贴）：那是另一份令牌，可以再自动换一次
        assertTrue(shouldAutoRotateOnTaken(JOIN_NODE_TAKEN, link + "2", link))
    }

    @Test fun otherCodesNeverRotate() {
        // 链接失效 / 已用过 / 连不上 / 整屏类终态：换设备标识一点用都没有，别拿用户的设备标识乱换
        for (code in listOf(null, "", "unauthorized", "invalid_token", "device_removed", "wrong_core", "client_too_old")) {
            assertFalse("$code 不该触发自动换标识", shouldAutoRotateOnTaken(code, link, null))
        }
    }

    @Test fun noLinkMeansNothingToReplay() {
        // 没有可重放的链接（还没扫过 / 已经加进去了）：不换标识
        assertFalse(shouldAutoRotateOnTaken(JOIN_NODE_TAKEN, null, null))
        assertFalse(shouldAutoRotateOnTaken(JOIN_NODE_TAKEN, "", null))
    }

    // ── 静态守卫：自动路真的接在「Core 终态拒绝」那一条 collect 上 ──

    @Test fun joinRejectedCollectAutoRotatesBeforeFailing() {
        val app = src("main/java/dev/yoli/pam/App.kt")
        val at = app.indexOf("JoinRejected) return@collect")
        assertTrue("App.kt 里找不到 JoinRejected 的那条 collect", at >= 0)
        // 从这条 collect 往后 1200 字：自动换标识必须出现在 failJoin 之前（不然用户先看到的还是红卡）
        val window = app.substring(at, minOf(app.length, at + 1200))
        val rotateAt = window.indexOf("shouldAutoRotateOnTaken(")
        val failAt = window.indexOf("failJoin(st.code)")
        assertTrue("JoinRejected 分支里要先调 shouldAutoRotateOnTaken", rotateAt >= 0)
        assertTrue("自动换标识之后才 failJoin", failAt > rotateAt)
        assertTrue("自动换标识要用 retryJoinWithNewNode 重放同一条链接，并保留原操作窗口", "retryJoinWithNewNode(preserveWindow = true)" in window)
        assertTrue("要记「已自动换标识重放」的日志", "自动换标识重放" in window)
    }

    @Test fun successAfterAutoRotateIsLogged() {
        val app = src("main/java/dev/yoli/pam/App.kt")
        assertTrue("加入成功后要留一行「已用新设备标识重新加入」的日志", "已用新设备标识重新加入" in app)
        // 日志之后必须清掉 autoRotatedLink，否则下次普通登录还会再写一遍
        val onAuth = app.substring(app.indexOf("c.onAuth = {"), app.indexOf("c.onRoster"))
        assertTrue("autoRotatedLink 用完要清", "autoRotatedLink = null" in onAuth)
    }

    // ── 文案：用户看得见的两档资源里都不能出现内部码 ──

    @Test fun userFacingTextHasNoInternalCode() {
        for (rel in listOf("main/res/values/strings.xml", "global/res/values/strings.xml")) {
            val xml = src(rel)
            val line = xml.lines().first { "name=\"join_node_taken\"" in it }
            // 只看标签里的正文：资源名本身就叫 join_node_taken，不能把它算成「文案里出现了内部码」
            val text = line.substringAfter('>').substringBeforeLast("</string>")
            assertFalse("$rel 的 join_node_taken 文案里不能再出现 node_taken：$text", "node_taken" in text)
            assertTrue("$rel 的 join_node_taken 要讲清「已经自动换过一次设备标识」", "自动换过" in text || "already switched" in text)
        }
    }
}
