// 首屏（L1 极简 + 失败可见，P0-3 / P0-8）：首屏里怎么分派粘贴进来的那串文字、错误态怎么呈现、
// 「粘贴」与「扫码」两条路对同一条链接必须给出同一个结论（以前同一个码粘贴能过、扫码判 Foreign）。
// 静态守卫部分直接读源码断言：这一屏绝不再出现相册入口、不再平铺大输入框 + 连接 + 粘贴三件套。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.net.JoinLink
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.util.Base64

class FirstOpenScreenTest {
    /** 和真实加入链接同形态的假链接（不含真令牌） */
    private fun fakeLink(scheme: String = JoinLink.SCHEME): String {
        fun b64(b: ByteArray) = Base64.getUrlEncoder().withoutPadding().encodeToString(b)
        val json = """{"v":1,"t":"ppt_${"y".repeat(32)}","r":[{"url":"http://192.168.199.118:18810","kind":"lan"}],""" +
            """"k":"${b64(ByteArray(32) { (it * 3).toByte() })}","h":"0123456789abcdef"}"""
        return "$scheme://join#" + b64(json.toByteArray())
    }

    private fun webLink(payload: String) = "https://familiar.example.test/#join=" + payload.substringAfter("join#")

    private fun src(rel: String): String =
        (File("src/main/$rel").takeIf { it.exists() } ?: File("app/src/main/$rel")).readText()

    // ── 粘贴 / 扫码对同一条链接的判定必须一致（P0-2 的分裂 Bug 回归守卫） ──

    @Test fun pasteAndScanAgreeOnJoinLinks() {
        val cases = listOf(
            fakeLink(),                                   // 本档 scheme
            fakeLink("familiar-gov"),                     // 同族 scheme（历史 / 别的渠道）
            fakeLink("familiar-official"),
            webLink(fakeLink()),                          // 网页写法 <https>#join=
            "看看这个：" + fakeLink() + " 谢了",           // 夹在一段文字里
            fakeLink().dropLast(40),                      // 截断：两条路都判「不是加入链接」
            "https://example.com/shop?id=1",              // 别人的二维码
        )
        for (t in cases) {
            val scan = ScanPolicy.classify(t) is ScanPolicy.Hit.Join
            val paste = joinLinkIn(t) != null
            assertEquals("扫码与粘贴对同一段文字结论必须一致：$t", paste, scan)
        }
    }

    @Test fun pasteKindDispatchesTheThreeLinkKinds() {
        assertEquals(PasteKind.Join, pasteKind(fakeLink()))
        assertEquals(PasteKind.Compute, pasteKind("https://familiar.yoliyoli.uk/s#FAMILIAR-AB12-CD34-EF56-GH78"))
        assertEquals(PasteKind.Entry, pasteKind("http://192.168.1.23:18810"))
        assertEquals(PasteKind.Bad, pasteKind("随便一句话"))
        assertEquals(PasteKind.Bad, pasteKind(""))
        assertEquals(PasteKind.Bad, pasteKind(null))
    }

    // ── 错误态：渲染 joinError、node_taken 有自己的脱困按钮（静态守卫，编译期能看到文案与按钮都在） ──

    @Test fun firstOpenRendersJoinErrorWithRetryAndNewNode() {
        val s = src("java/dev/yoli/pam/ui/FirstOpenScreen.kt")
        assertTrue("首屏必须渲染 joinError", "joinError" in s)
        assertTrue("首屏必须读 joinErrorCode 区分原因", "joinErrorCode" in s)
        assertTrue("node_taken 要给「用新设备标识重试」", "fo_join_new_node" in s && "retryJoinWithNewNode" in s)
        assertTrue("网络不通要给「再试一次」", "fo_join_retry" in s && "retryJoin()" in s)
        assertTrue("逐条线路原因要列出来", "joinDiag" in s && "routeLine(" in s)
        assertTrue("错误卡要说清是这次试过的线路", "fo_join_diag_title" in s)
        assertTrue("红色错误卡（destructive）", "Muse.destructive" in s)
    }

    @Test fun firstOpenIsMinimalAndHasNoAlbumEntry() {
        val s = src("java/dev/yoli/pam/ui/FirstOpenScreen.kt")
        // L1 只有：主按钮 [扫码加入] + 轻量「粘贴加入链接」+ 底部极弱化「部署到远程 / 云端主机」
        assertTrue("主按钮是扫码加入", "R.string.fo_scan_btn" in s)
        assertTrue("次级是轻量文字操作", "R.string.fo_paste_join" in s)
        assertTrue("底部保留极低调的云主机部署入口", "R.string.fo_deploy_remote" in s)
        // 术语对齐 1 + N：旧的「我有服务器」入口物理删除（计划 D1 / WP-5 第 1 条；连文案键一起删）
        assertFalse("旧入口的文案键不许再出现", "fo_own_server" in s)
        assertTrue("首屏说的是 Agent Computer（1 + N）", "R.string.fo_welcome_title" in s)
        // 相册不在一级菜单：首屏里不许出现相册入口
        assertFalse("首屏不许出现相册入口", "join_album" in s)
        // 不再平铺「输入框 + 连接 + 粘贴」三件套：输入框只在点了粘贴之后才展开
        assertTrue("输入框由 entryOpen 控制展开", "if (entryOpen)" in s)
        assertFalse("首屏不再有单独的「粘贴」按钮（三件套拆掉）", "R.string.fo_entry_paste" in s)
        // 不暴露中继术语
        assertFalse("首屏不出现「中继」字样", "中继" in s)
    }

    @Test fun nodeTakenCopyIsNotTheGenericFailure() {
        // 两句文案必须是两条不同的资源：node_taken 不是「链接已失效或已用过」
        assertNotEquals(R.string.join_node_taken, R.string.join_failed)
        val app = src("java/dev/yoli/pam/App.kt")
        assertTrue("JOIN_NODE_TAKEN 要映射到专属文案", "JOIN_NODE_TAKEN -> tr(R.string.join_node_taken)" in app)
        assertTrue("换新设备标识会落盘新 node_id", "node_device_id" in app)
        assertTrue("同一条链接可重放（retryJoin / retryJoinWithNewNode）", "fun retryJoin()" in app && "fun retryJoinWithNewNode(preserveWindow: Boolean = false): Boolean" in app)
    }

    @Test fun joinDiagIsBuiltFromProbeReasons() {
        val app = src("java/dev/yoli/pam/App.kt")
        assertTrue("全失败时要汇总每条线路的 probeReason", "probeReason" in app && "joinDiagOf(cands, j.kinds)" in app)
        assertTrue("joinDiag 是状态流", "val joinDiag = MutableStateFlow<List<RouteTry>>" in app)
        assertTrue("换新链接 / 连上时清掉上一轮 diag", "joinDiag.value = emptyList()" in app)
    }

    @Test fun parseEntryInputStillAcceptsDirectAddresses() {
        assertNull(parseEntryInput("不是地址"))
        assertNull(parseEntryInput("ftp://192.168.1.2:1"))
        assertEquals("http://192.168.1.23:18810", parseEntryInput("http://192.168.1.23:18810/")?.url)
        assertEquals("abcdefghijklmnop", parseEntryInput("https://relay.example.test/h/abcdefghijklmnop")?.hostId)
    }

    // ── D1：手机拿到算力链接时的双出口（一键复制下载页 + 算力链接发给电脑 / 部署云主机） ──

    @Test fun computeLinkGetsTheTwoExits() {
        val s = src("java/dev/yoli/pam/ui/FirstOpenScreen.kt")
        // 粘进算力链接 → 留在双出口卡上，不再只说一句「回电脑上打开」
        assertTrue("算力链接留在 computeLink 上（粘贴与扫码两条路都落在 computeLink）", "computeLink = link" in s && "computeLink = code" in s)
        assertTrue("双出口卡在首屏里", "ComputeHandoffCard(" in s)
        assertTrue("出口①：一键复制下载页 + 算力链接发给电脑", "R.string.fo_compute_share" in s && "ACTION_SEND" in s)
        assertTrue("出口②：部署到远程 / 云端主机（复用 OwnMachinePage）", "R.string.fo_deploy_remote" in s && "OwnMachinePage(" in s)
        assertTrue("卡上写明手机不兑换", "R.string.fo_compute_body" in s)
        // 手机端仍然不消费、不暂存算力链接（只把「待兑换」留给电脑）
        assertFalse("首屏不许把算力链接塞进暂存", "pendingShareCode" in s || "sharePrompt" in s)
        assertFalse("首屏不弹算力确认框", "ShareAutoRedeemDialog" in s)
    }

    @Test fun handoffMessageCarriesTheDownloadPageAndTheCode() {
        val msg = ComputeHandoff.message("https://familiar.yoliyoli.uk/s#FAMILIAR-AB12-CD34-EF56-GH78", "https://familiar.yoliyoli.uk/download")
        assertEquals(
            "下载页在前、算力链接在后，各一行（电脑端粘到首屏就能认出来）",
            "https://familiar.yoliyoli.uk/download\nhttps://familiar.yoliyoli.uk/s#FAMILIAR-AB12-CD34-EF56-GH78",
            msg,
        )
        // 电脑端拿到这段文字照样认得出算力链接（同一套 ShareCode.find）
        assertEquals("FAMILIAR-AB12-CD34-EF56-GH78", ShareCode.find(msg))
    }
}
