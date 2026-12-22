// 设置 › 数据源和记忆页「正在读」的纯逻辑（ui/DataSources.kt，docs/design/portrait.md §D.1 / §D.3）：解析、状态、进度文案选择、「正在读」筛选、按平台分组。
// 单测里读不到资源值，只比资源 id 和参数。
package dev.yoli.pam

import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.ui.DataSource
import dev.yoli.pam.ui.DataSourcesLogic
import dev.yoli.pam.ui.SourceProgress
import dev.yoli.pam.ui.SourceStatus
import dev.yoli.pam.ui.SrcLine
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class DataSourcesTest {
    private fun src(id: String = "mac.safari_history", platform: String = "macos", state: String = "idle", permission: String = "granted", read: Boolean = true, last: Long? = 1,
                    obs: Long = 12, pending: Long = 0, items: Long = 12, label: String = "Safari 浏览记录", progress: SourceProgress? = null) =
        DataSource(id, platform, "browser:$id", label, state, permission, read, last, items, obs, pending, progress)
    private fun img(done: Long = 120, total: Long = 300, skipped: Long = 0, state: String = "reading", wait: String? = null, read: Boolean = true, permission: String = "granted") =
        src("android.screenshots", "android", read = read, permission = permission, obs = done, label = "截图", progress = SourceProgress(done, total, skipped, state, wait))

    @Test fun sameSourceOnTwoDevicesGetsOneRowEach() {
        val r = Json.parseToJsonElement("""{"sources":[
            {"source":"agent.claude_code","platform":"macos","label":"Claude Code 会话","read_enabled":true,"progress_text":"已读 5 个会话","devices":[
              {"device_id":"mac-1","name":"MacBook","observations":3,"read_enabled":true,"progress_text":"已读 3 个会话"},
              {"device_id":"mac-2","name":"","observations":2,"read_enabled":true},
              {"device_id":"mac-3","name":"iMac","observations":0,"read_enabled":false}]},
            {"source":"android.sms","platform":"android","label":"短信","read_enabled":true,"devices":[{"device_id":"p1","name":"Pixel","observations":9,"read_enabled":true}]}]}""").jsonObject
        val (agent, sms) = DataSourcesLogic.parseList(r)
        val rows = DataSourcesLogic.deviceRows(agent)
        assertEquals(listOf("MacBook", "mac-2", "iMac"), rows.map { it.first.name })
        assertEquals(listOf(SrcLine(0, raw = "已读 3 个会话"), SrcLine(R.string.ds_obs_fmt, listOf(2L)), SrcLine(R.string.ds_device_off)), rows.map { it.second })
        assertFalse(rows[2].first.readEnabled)
        assertTrue(DataSourcesLogic.deviceRows(sms).isEmpty()) // 只有一台：大行就是它
    }

    @Test fun parsesSourceWithLabelAndProgress() {
        val r = Json.parseToJsonElement("""{"sources":[
            {"source":"android.screenshots","platform":"android","origin":"image:android.screenshots","label":"截图","state":"idle","permission":"granted","read_enabled":true,"sync_enabled":true,
             "last_synced_at":1700000000000,"items_count":40,"observations":38,"pending":3,"error":null,"can_sync":true,
             "progress":{"done":120,"total":300,"skipped":4,"oldest_at":1690000000000,"state":"waiting","wait":"wifi"}},
            {"source":"mac.safari_history","platform":"macos","origin":"browser:mac.safari_history","state":"syncing","permission":"not_required","read_enabled":false,"progress":null},
            {"platform":"macos"}, 7]}""").jsonObject
        val list = DataSourcesLogic.parseList(r)
        assertEquals(2, list.size)
        val a = list[0]
        assertEquals("截图", DataSourcesLogic.name(a))
        assertEquals(SourceProgress(120, 300, 4, "waiting", "wifi"), a.progress)
        assertEquals(1700000000000L, a.lastSyncedAt); assertEquals(38L, a.observations); assertEquals(3L, a.pending); assertTrue(a.readEnabled)
        // 旧 Core 没有 label：用 source id；progress 为 null：不是图片源的进度
        assertEquals("mac.safari_history", DataSourcesLogic.name(list[1]))
        assertNull(list[1].progress); assertFalse(list[1].readEnabled); assertNull(list[1].lastSyncedAt)
        assertTrue(DataSourcesLogic.parseList(jsonOf()).isEmpty())
    }

    @Test fun statusPicksTheMostImportantThing() {
        assertEquals(SourceStatus.Idle, DataSourcesLogic.status(src()))
        assertEquals(SourceStatus.Reading, DataSourcesLogic.status(src(state = "syncing")))
        assertEquals(SourceStatus.Error, DataSourcesLogic.status(src(state = "error")))
        assertEquals(SourceStatus.NeedPermission, DataSourcesLogic.status(src(permission = "denied")))
        assertEquals(SourceStatus.NeedPermission, DataSourcesLogic.status(src(permission = "not_determined", state = "syncing")))
        assertEquals(SourceStatus.Restricted, DataSourcesLogic.status(src(permission = "restricted")))
        // 读取关着比没授权先说；这台设备没有这个来源最先说
        assertEquals(SourceStatus.ReadOff, DataSourcesLogic.status(src(read = false, permission = "denied")))
        assertEquals(SourceStatus.Unavailable, DataSourcesLogic.status(src(state = "unavailable", read = false)))
        assertNull(DataSourcesLogic.statusRes(SourceStatus.Idle))
        assertEquals(R.string.ds_st_read_off, DataSourcesLogic.statusRes(SourceStatus.ReadOff))
        assertEquals(R.string.ds_st_perm, DataSourcesLogic.statusRes(SourceStatus.NeedPermission))
        assertEquals(R.string.ds_st_reading, DataSourcesLogic.statusRes(SourceStatus.Reading))
        assertTrue(DataSourcesLogic.canGrantHere(img())); assertFalse(DataSourcesLogic.canGrantHere(src()))
    }

    @Test fun progressForOtherSources() {
        assertEquals(listOf(SrcLine(R.string.ds_obs_fmt, listOf(12L))), DataSourcesLogic.progress(src()))
        assertEquals(listOf(SrcLine(R.string.ds_obs_fmt, listOf(12L)), SrcLine(R.string.ds_pending_fmt, listOf(5L))), DataSourcesLogic.progress(src(pending = 5)))
        assertEquals(listOf(SrcLine(R.string.ds_none)), DataSourcesLogic.progress(src(obs = 0, items = 0)))
    }

    @Test fun progressTextFromCoreShownAsIs() {
        val r = Json.parseToJsonElement("""{"sources":[{"source":"agent.codex","platform":"macos","read_enabled":true,"observations":9,
            "progress_text":"已读 1,204 个会话，最早到 2025年3月2日"},{"source":"agent.cursor","platform":"macos","progress_text":"  "}]}""").jsonObject
        val (a, b) = DataSourcesLogic.parseList(r)
        assertEquals(listOf(SrcLine(0, raw = "已读 1,204 个会话，最早到 2025年3月2日")), DataSourcesLogic.progress(a))
        assertNull(b.progressText)
        assertEquals(listOf(SrcLine(R.string.ds_none)), DataSourcesLogic.progress(b))
    }

    @Test fun notesFromCoreParsed() {
        val r = Json.parseToJsonElement("""{"sources":[{"source":"android.notifications","platform":"android","notes":["微信 的通知不显示消息内容：去打开", " ", 3]},
            {"source":"android.app_watch","platform":"android"}]}""").jsonObject
        val (a, b) = DataSourcesLogic.parseList(r)
        assertEquals(listOf("微信 的通知不显示消息内容：去打开"), a.notes)
        assertEquals(emptyList<String>(), b.notes)
    }

    @Test fun progressForImageSources() {
        assertEquals(listOf(SrcLine(R.string.ds_img_read_fmt, listOf(120L, 300L))), DataSourcesLogic.progress(img()))
        assertEquals(listOf(SrcLine(R.string.ds_img_read_fmt, listOf(120L, 300L)), SrcLine(R.string.ds_img_skipped_fmt, listOf(4L)), SrcLine(R.string.ds_wait_wifi)),
            DataSourcesLogic.progress(img(skipped = 4, state = "waiting", wait = "wifi")))
        assertEquals(R.string.ds_wait_charging, DataSourcesLogic.progress(img(state = "waiting", wait = "charging")).last().res)
        assertEquals(R.string.ds_wait_permission, DataSourcesLogic.progress(img(state = "waiting", wait = "permission")).last().res)
        // 读到底了也只说在跟新增
        assertEquals(R.string.ds_img_done, DataSourcesLogic.progress(img(done = 300, state = "done")).last().res)
        // 等的原因不认识：只写读了多少
        assertEquals(listOf(SrcLine(R.string.ds_img_read_fmt, listOf(120L, 300L))), DataSourcesLogic.progress(img(state = "waiting", wait = "moon")))
        // 设备还没数出总数：只写读了几张；一张没读、总数也没有：还没读到内容
        assertEquals(listOf(SrcLine(R.string.ds_img_read_n_fmt, listOf(7L))), DataSourcesLogic.progress(img(done = 7, total = 0)))
        assertEquals(listOf(SrcLine(R.string.ds_none)), DataSourcesLogic.progress(img(done = 0, total = 0)))
        // 读取关着、还没授权：只留读了多少，不写「在等什么 / 读到底了」
        assertEquals(listOf(SrcLine(R.string.ds_img_read_fmt, listOf(120L, 300L))), DataSourcesLogic.progress(img(state = "waiting", wait = "wifi", read = false)))
        assertEquals(listOf(SrcLine(R.string.ds_img_read_fmt, listOf(300L, 300L))), DataSourcesLogic.progress(img(done = 300, state = "done", permission = "denied")))
    }


    @Test fun groupsByPlatformThisDeviceFirstUnknownLast() {
        val g = DataSourcesLogic.group(listOf(src("z.x", "zzz"), src("core.files", "core"), src("mac.b", label = "B"), src("mac.a", label = "A"), img(), src("win.fs", "windows")))
        assertEquals(listOf("android", "macos", "windows", "core", "zzz"), g.map { it.first })
        assertEquals(listOf("mac.a", "mac.b"), g[1].second.map { it.source })
        assertEquals(R.string.ds_pf_android, DataSourcesLogic.platformRes("android"))
        assertEquals(R.string.ds_pf_other, DataSourcesLogic.platformRes("zzz"))
    }
}
