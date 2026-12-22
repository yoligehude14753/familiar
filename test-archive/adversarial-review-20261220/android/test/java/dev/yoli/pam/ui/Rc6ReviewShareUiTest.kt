// RC6 第二轮 W29：Android 年报卡旧版本冲突与分享列表空地址的纯逻辑回归（不依赖 Activity / 剪贴板 / Gradle UI 测试）。
package dev.yoli.pam.ui

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class Rc6ReviewShareUiTest {
    private fun parse(s: String) = Json.parseToJsonElement(s) as JsonObject

    private val url = "https://familiar.example/annual-report-viewer.html#relay=relay&token=tok"

    @Test fun staleOrConflictNeverBecomesReadyEvenWhenResponseCarriesLinks() {
        val publishStale = parse(
            """{"ok":false,"error":"stale","code":"stale","stale":true,"conflict":true,
               "artifact_id":"a1","presentation_id":"p1","shared":true,"available":false,
               "copyable":false,"visitor_url":null,"app_url_available":false,"unavailable":"stale",
               "share_url":"$url","annual_view_url":"$url","message":"请打开最新报告"}"""
        )
        assertEquals(AnnualReportShare.LinkState.STALE to null, AnnualReportShare.resolve(publishStale))
        assertEquals(AnnualReportShare.LinkState.STALE to null,
            AnnualReportShare.resolve(parse("""{"ok":false,"error":"conflict","share_url":"$url"}""")))
        assertEquals(AnnualReportShare.LinkState.STALE to null,
            AnnualReportShare.resolve(parse("""{"ok":true,"conflict":true,"share_url":"$url"}""")))
        assertEquals(AnnualReportShare.LinkState.STALE to null, AnnualReportShare.resolve(null, "conflict"))
        assertEquals(AnnualReportShare.LinkState.STALE to null, AnnualReportShare.resolve(null, "stale"))
    }

    @Test fun nonOkOrMissingValidHttpUrlIsNeverReady() {
        assertEquals(AnnualReportShare.LinkState.FAILED to null,
            AnnualReportShare.resolve(parse("""{"ok":false,"error":"offline","share_url":"$url"}""")))
        assertEquals(AnnualReportShare.LinkState.UNAVAILABLE to null,
            AnnualReportShare.resolve(parse("""{"ok":false,"error":"no_public_base","share_url":"$url"}""")))
        assertEquals(AnnualReportShare.LinkState.UNAVAILABLE to null,
            AnnualReportShare.resolve(parse("""{"ok":true,"unavailable":"no_public_base","share_url":"$url"}""")))
        assertEquals(AnnualReportShare.LinkState.FAILED to null,
            AnnualReportShare.resolve(parse("""{"ok":true,"share_url":"/v1/shared/raw"}""")))
        assertEquals(AnnualReportShare.LinkState.FAILED to null,
            AnnualReportShare.resolve(parse("""{"ok":true,"share_url":""}""")))
        assertEquals(AnnualReportShare.LinkState.FAILED to null,
            AnnualReportShare.resolve(parse("""{"ok":true,"visitor_url":"/v1/shared/raw","share_url":null}""")))
        assertEquals(AnnualReportShare.LinkState.READY to url,
            AnnualReportShare.resolve(parse("""{"ok":true,"share_url":"  $url  ","available":true,"copyable":true}""")))
        assertEquals(AnnualReportShare.LinkState.READY to url,
            AnnualReportShare.resolve(parse("""{"ok":true,"visitor_url":"$url","share_url":null,"available":true,"copyable":true}""")))
        assertEquals(AnnualReportShare.LinkState.FAILED to null,
            AnnualReportShare.resolve(parse("""{"ok":true,"share_url":"$url","copyable":false}""")))
    }

    @Test fun onlyNonEmptyAbsoluteHttpUrlsCanBeCopied() {
        val valid = "  $url  "
        assertEquals(url, AnnualReportShare.usableUrl(valid))
        assertEquals(url, ArtifactShare.usableLink(valid))
        for (bad in listOf(null, "", "   ", "undefined", "null", "/v1/shared/raw", "javascript:alert(1)", "file:///etc/passwd", "https://")) {
            assertNull(AnnualReportShare.usableUrl(bad))
            assertFalse(AnnualReportShare.shareable(bad))
            assertNull(ArtifactShare.usableLink(bad))
            assertNull(ArtifactShare.copyValue(bad, enabled = true))
        }
        assertNull(ArtifactShare.copyValue(url, enabled = false))
        assertEquals(url, ArtifactShare.copyValue(url, enabled = true))
        assertEquals(url, ArtifactShare.rowUrl(url, null, available = true, copyable = true))
        assertEquals(url, ArtifactShare.rowUrl(null, url, available = true, copyable = true))
        assertNull(ArtifactShare.rowUrl(url, null, available = false, copyable = true))
        assertNull(ArtifactShare.rowUrl(url, null, available = true, copyable = false))
        assertNull(ArtifactShare.rowUrl("", null, available = null, copyable = null))
        assertTrue(AnnualReportShare.shareable(url))
        assertNotNull(ArtifactShare.copyValue(valid, enabled = true))
    }

    @Test fun staleAndUnavailableCopyAreLocalizedWithoutSuccessClaims() {
        val english = listOf(
            AnnualReportShare.staleTitle(true),
            AnnualReportShare.staleHint(true),
            AnnualReportShare.openLatestLabel(true),
            ArtifactShare.unavailableNote(true),
        )
        val chinese = listOf(
            AnnualReportShare.staleTitle(false),
            AnnualReportShare.staleHint(false),
            AnnualReportShare.openLatestLabel(false),
            ArtifactShare.unavailableNote(false),
        )
        val cjk = Regex("[\\u4e00-\\u9fff]")
        for (line in english) {
            assertTrue(line.isNotBlank())
            assertFalse("英文文案不应露中文：$line", cjk.containsMatchIn(line))
            assertFalse(Regex("sent successfully|already sent", RegexOption.IGNORE_CASE).containsMatchIn(line))
        }
        for (line in chinese) {
            assertTrue("中文文案不应为空", line.isNotBlank())
            assertTrue("中文文案应保留中文：$line", cjk.containsMatchIn(line))
            assertFalse(Regex("已发送|发送成功").containsMatchIn(line))
        }
        assertTrue(AnnualReportShare.staleHint(false).contains("最新报告"))
        assertTrue(AnnualReportShare.staleHint(true).contains("latest report", ignoreCase = true))
        assertTrue(ArtifactShare.unavailableNote(false).contains("停止分享"))
        assertTrue(ArtifactShare.unavailableNote(true).contains("stop sharing", ignoreCase = true))
    }
}
