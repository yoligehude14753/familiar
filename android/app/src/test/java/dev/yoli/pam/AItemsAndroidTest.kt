// A 类待修清单 A-1…A-18 的回归测试（Android 侧）。
// 纯逻辑直接测函数，上传错误用假 HTTP 服务；UI 生命周期不以源码文本代替行为测试。
// 单测工作目录是 android/app（Gradle 默认）。
package dev.yoli.pam

import dev.yoli.pam.net.BulkBase
import dev.yoli.pam.net.Uploads
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.ui.AgentPanelLogic
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.node.AlarmVia
import dev.yoli.pam.node.CalendarBatch
import dev.yoli.pam.ui.Connector
import dev.yoli.pam.ui.IdeaStart
import dev.yoli.pam.ui.LatestToken
import dev.yoli.pam.ui.LinkedLoad
import dev.yoli.pam.ui.ModelEditRev
import dev.yoli.pam.ui.PrefRecon
import dev.yoli.pam.ui.ShareDefaults
import dev.yoli.pam.ui.discardQrPhoto
import dev.yoli.pam.ui.withConnector
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.assertThrows
import org.junit.Test
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.w3c.dom.Element
import javax.xml.parsers.DocumentBuilderFactory
import java.util.concurrent.TimeUnit
import java.io.File

class AItemsAndroidTest {
    // A-1 模型来源编辑页：打开时记下 rev，之后列表重拉到的新 rev 不能顶替它
    @Test fun a1_editKeepsRevFromOpening() {
        assertEquals(5L, ModelEditRev.pick(inited = true, opened = 5L, live = 9L))
        assertEquals(9L, ModelEditRev.pick(inited = false, opened = null, live = 9L))
        assertNull(ModelEditRev.pick(inited = true, opened = null, live = 9L)) // 打开时就没有 rev：不能偷换成后来的
    }

    // A-2 状态面板：没有有效 job_id 的任务不占用前三条展示名额
    @Test fun a2_agentPanelOmitsTasksWithoutJobId() {
        val valid = (1..4).map { jsonOf("job_id" to "job-$it", "enabled" to true) }
        val invalid = listOf(jsonOf("enabled" to true), jsonOf("job_id" to null), jsonOf("job_id" to ""), jsonOf("job_id" to " "))
        assertEquals(valid.take(3), AgentPanelLogic.upNext(invalid + valid))
    }

    // A-3 扫码加入：取消 / 关对话框 / 认完都删二维码照片
    @Test fun a3_qrPhotoDiscarded() {
        val f = File.createTempFile("join-qr", ".jpg").apply { writeText("x") }
        discardQrPhoto(f); assertFalse(f.exists())
        discardQrPhoto(f) // 不存在也不报错
    }

    // A-4 日历主动上报：超出一批的不能随快照整体推进而丢
    @Test fun a4_calendarDeferredStayPending() {
        val old = mapOf(1L to 10, 2L to 20)
        val snap = mapOf(1L to 11, 2L to 20, 3L to 30) // 1 变了、3 新增
        val m = CalendarBatch.nextSnapshot(old, snap, deferred = setOf(1L, 3L))
        assertEquals(10, m[1L])      // 退回上次的样子，下一轮仍有差
        assertFalse(3L in m)         // 新增没报：不记，下一轮仍算新增
        assertEquals(20, m[2L])
        assertEquals(snap, CalendarBatch.nextSnapshot(old, snap, emptySet()))
        // 没报的删除：快照里留着它
        assertEquals(20, CalendarBatch.nextSnapshot(old, mapOf(1L to 10), setOf(2L))[2L])
        assertEquals(7L, CalendarBatch.cursorBefore(8L, 3L))
        assertEquals(3L, CalendarBatch.cursorBefore(3L, 3L)) // 不倒退到上次水位之下
    }

    // A-5 闹钟：只发了通知时时钟里没变，登记不能先改 / 删
    @Test fun a5_alarmRegistryOnlyWhenClockTouched() {
        assertTrue(AlarmVia.applied("opened_clock_app")); assertTrue(AlarmVia.applied("unchanged"))
        assertFalse(AlarmVia.applied("notification"))
    }

    // A-6 Bot 列表：先发的重拉后回来不能盖掉新数据
    @Test fun a6_latestTokenDropsStale() {
        val t = LatestToken()
        val a = t.next(); val b = t.next()
        assertFalse(t.isCurrent(a)); assertTrue(t.isCurrent(b))
    }

    // A-9 点子卡：成功但没 session_id 不能永久「正在做…」
    @Test fun a9_ideaStartWithoutSession() {
        assertEquals(IdeaStart.Next.Session("s1"), IdeaStart.after("s1"))
        assertEquals(IdeaStart.Next.Detail, IdeaStart.after(null))
        assertEquals(IdeaStart.Next.Detail, IdeaStart.after(" "))
    }

    // A-10 连接器开关：回写时用现读的列表，并发的别的开关不被旧快照盖掉
    @Test fun a10_connectorWriteBackKeepsOthers() {
        fun c(id: String, st: String) = Connector(id, id, "", "i", st)
        val latest = listOf(c("a", "connected"), c("b", "not_configured")) // a 在 b 回写前已被另一个开关改成 connected
        val out = latest.withConnector(c("b", "connected"))
        assertEquals(listOf("connected", "connected"), out.map { it.status })
    }

    // A-11 关联会话：失败有重试，不留空白
    @Test fun a11_linkedFailureHasRetry() {
        assertTrue(LinkedLoad.failed(null)); assertFalse(LinkedLoad.failed(emptyList()))
    }

    // A-13 撤销 / 忘掉超时：不本地回滚，以 Core 为准
    @Test fun a13_revokeTimeoutReloads() {
        assertEquals(PrefRecon.Revoke.Done, PrefRecon.revokeOutcome(RpcException("not_found", shown = "x", remote = true)))
        assertEquals(PrefRecon.Revoke.Reload, PrefRecon.revokeOutcome(RpcException("timeout", shown = "x"))) // 本地等超时
        assertEquals(PrefRecon.Revoke.Reload, PrefRecon.revokeOutcome(java.io.IOException("offline")))
        assertEquals(PrefRecon.Revoke.Rollback, PrefRecon.revokeOutcome(RpcException("bad_request", shown = "x", remote = true)))
    }

    // A-15 生成算力链接：share.list 晚回来不盖掉用户选的并发
    @Test fun a15_pickedConcurrencyKept() {
        assertEquals(2, ShareDefaults.concAfterList(picked = true, current = 2, mode = "quota", cap = 8))
        assertEquals(3, ShareDefaults.concAfterList(picked = false, current = 1, mode = "quota", cap = 8))
        assertEquals(1, ShareDefaults.concAfterList(picked = false, current = 5, mode = "unlimited", cap = 8))
    }

    // A-17 英文资源中的分隔符 / 位置格式不能带全角中文标点（不覆盖 Compose 渲染）
    @Test fun a17_englishPunctuationResources() {
        fun strings(channel: String): Map<String, String> {
            val nodes = DocumentBuilderFactory.newInstance().newDocumentBuilder()
                .parse(File("src/$channel/res/values/strings.xml")).getElementsByTagName("string")
            return (0 until nodes.length).associate { i ->
                val node = nodes.item(i) as Element
                node.getAttribute("name") to node.textContent
            }
        }
        val en = strings("global"); val zh = strings("main")
        for (key in listOf("wf_apr_arg_sep", "np_tg_where_fmt")) {
            assertTrue(key, zh.getValue(key).isNotBlank())
            val value = en.getValue(key)
            assertTrue(key, value.isNotBlank())
            assertFalse(key, Regex("[，。：；（）、]").containsMatchIn(value))
        }
    }

    // A-18 / S07-F1：PUT 回 429 too_many_uploads 是「同时写块的太多」：等 Retry-After 原地重试同一块，不换路、不算失败，最后照常传完
    @Test fun a18_uploadBusyHandled() {
        MockWebServer().use { server ->
            server.enqueue(MockResponse().setResponseCode(200).setBody("{\"upload_id\":\"ups_1\",\"offset\":0,\"chunk_size\":8}"))
            server.enqueue(MockResponse().setResponseCode(429).setHeader("Retry-After", "1").setBody("{\"error\":{\"code\":\"too_many_uploads\"}}"))
            server.enqueue(MockResponse().setResponseCode(200).setBody(
                "{\"upload_id\":\"ups_1\",\"offset\":1,\"size\":1,\"file\":{\"file_id\":\"upl_1\",\"name\":\"test.txt\",\"size\":1,\"kind\":\"file\",\"url\":\"/v1/files/upl_1\"}}"))
            server.start()
            val client = OkHttpClient()
            try {
                val att = Uploads.resumable(client, { "x".byteInputStream() }, "test.txt", 1L, "text/plain", "file", "test-token",
                    listOf(BulkBase(server.url("/").toString().trimEnd('/'), direct = false)), null)
                assertEquals("upl_1", att?.fileId)
                assertEquals("POST", server.takeRequest(1, TimeUnit.SECONDS)!!.method)
                val busy = server.takeRequest(1, TimeUnit.SECONDS)!!
                val retried = server.takeRequest(1, TimeUnit.SECONDS)!!
                assertEquals("/v1/uploads/ups_1?offset=0", busy.path)
                assertEquals(busy.path, retried.path) // 同一个地址、同一块原地重试
                assertEquals(3, server.requestCount)
            } finally {
                client.connectionPool.evictAll()
                client.dispatcher.executorService.shutdown()
            }
        }
    }
}
