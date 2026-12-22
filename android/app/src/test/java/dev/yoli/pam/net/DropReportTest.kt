// net/DropReport.kt：断开分层日志——谁先断的、多久没收到字节、当时有没有大传输，复现时一行就能分层。
package dev.yoli.pam.net

import dev.yoli.pam.net.DropReport.Who
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class DropReportTest {
    private fun facts(who: Who = Who.Local, detail: String = "d", up: Long = 61_000, quiet: Long = 12_300, ctrl: Long = 0, bulk: Long = 0, streams: Int = 0, uploading: Boolean = false) =
        DropReport.Facts(who, detail, up, quiet, ctrl, bulk, streams, uploading, "边缘")

    @Test fun localDropDuringUploadShowsEverything() {
        val l = DropReport.line(facts(detail = "5.0 s 内没有任何入站字节", bulk = 300 * 1024, ctrl = 64 * 1024, streams = 1, uploading = true))
        assertTrue(l, l.startsWith("断开：本端主动断开（5.0 s 内没有任何入站字节）"))
        assertTrue(l, "连了 61 s" in l && "最近入站字节在 12 s 前" in l)
        assertTrue(l, "大传输：有（正在上传）" in l && "在途流 1 条" in l && "上传排队 300 KB" in l && "发送队列 64 KB" in l)
        assertTrue(l.endsWith("入口 边缘"))
    }

    @Test fun quietConnectionSaysNoBulk() {
        val f = facts(who = Who.Remote, detail = "closed 1001 going away", up = 3_400, quiet = 800)
        assertFalse(DropReport.bulkActive(f))
        val l = DropReport.line(f)
        assertTrue(l, "对端关闭（closed 1001 going away）" in l && "连了 3.4 s" in l && "大传输：无，发送队列 0 B" in l)
    }

    @Test fun unknownQuietIsQuestionMark() {
        val l = DropReport.line(facts(who = Who.Network, detail = "", quiet = -1))
        assertTrue(l, "网络出错（-）" in l && "最近入站字节在 ? 前" in l)
        assertEquals(Who.Unknown.label, "原因不明")
    }

    @Test fun downloadStreamAloneCountsAsBulk() = assertTrue(DropReport.bulkActive(facts(streams = 2)))

    @Test fun closeSourceCodeGenerationAndProbeEvidenceStayDistinct() {
        val f = DropReport.Facts(Who.Remote, "收到对端关闭帧 code=1000", upMs = 1_000, rxQuietMs = 240, controlBacklog = 0, bulkQueued = 0, streams = 0,
            uploading = false, route = "边缘", source = "peer_close", closeCode = 1000, generation = 7,
            firstResponseSeen = true, lastResponseQuietMs = 420, probeId = 12, probeReasons = "Idle,RpcTimeout")
        val l = DropReport.line(f)
        assertTrue(l, "关闭来源 peer_close" in l && "关闭码 1000" in l && "连接代次 7" in l)
        assertTrue(l, "业务响应=有" in l && "最近响应在 0.4 s 前" in l && "探测 #12" in l && "Idle,RpcTimeout" in l)
        assertTrue(l, l.endsWith("入口 边缘"))
    }
}