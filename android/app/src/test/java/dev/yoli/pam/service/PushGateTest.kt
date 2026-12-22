// 站外通知由 Core 判（事件里的 push 戳），端上只多管一件事：Familiar 在前台就不弹（docs/design/push.md）
package dev.yoli.pam.service

import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class PushGateTest {
    private fun push(cls: String, alert: Boolean? = null, key: String? = null) = JsonObject(mapOf("push" to JsonObject(buildMap {
        put("cls", JsonPrimitive(cls)); if (alert != null) put("alert", JsonPrimitive(alert)); if (key != null) put("key", JsonPrimitive(key))
    })))

    @Test fun stampFromCore() {
        assertEquals(PushGate.Stamp.Legacy, PushGate.stamp(JsonObject(emptyMap())))
        assertEquals(PushGate.Stamp.Off, PushGate.stamp(JsonObject(mapOf("push" to JsonNull))))
        assertEquals(PushGate.Stamp.On(PushGate.Push("blocked", true)), PushGate.stamp(push("blocked")))
        assertEquals(PushGate.Stamp.On(PushGate.Push("urgent", false)), PushGate.stamp(push("urgent", false)))
        assertEquals(PushGate.Stamp.On(PushGate.Push("asked", true, "asked:run:r1")), PushGate.stamp(push("asked", key = "asked:run:r1")))
    }

    @Test fun longOfflineReplayOnlyShowsBlocked() {
        val hello = 50L
        val long = PushGate.LONG_OFFLINE_MS + 1
        // 离线超过 10 分钟，seq 不大于 hello_ok.seq（连上之前产生的）：只弹卡在你身上的
        assertFalse(PushGate.replaySkips(40, hello, long, "blocked"))
        assertTrue(PushGate.replaySkips(40, hello, long, "asked"))
        assertTrue(PushGate.replaySkips(50, hello, long, "urgent"))
        // 连上之后才产生的、离线不到 10 分钟的、不带 seq 的：照常
        assertFalse(PushGate.replaySkips(51, hello, long, "asked"))
        assertFalse(PushGate.replaySkips(40, hello, PushGate.LONG_OFFLINE_MS, "asked"))
        assertFalse(PushGate.replaySkips(null, hello, long, "asked"))
    }

    /** 共享用例 proto/vectors/notify_replay.json（同 web notifyRoute.test.ts、macOS PushGateTests）：补推判定和新鲜度边界三端一致（r2 S20-F1 / F2） */
    @Test fun sharedVectorsMatch() {
        val f = listOf("../../proto/vectors/notify_replay.json", "../proto/vectors/notify_replay.json").map(::File).first { it.isFile }
        val cases = (kotlinx.serialization.json.Json.parseToJsonElement(f.readText()) as JsonObject)["cases"] as kotlinx.serialization.json.JsonArray
        val now = 1_800_000_000_000L
        dev.yoli.pam.net.CoreClock.note(now, now)
        for (c in cases) {
            val o = c as JsonObject
            val i = o["input"] as JsonObject
            fun l(k: String) = (i[k] as JsonPrimitive).content.toLong()
            val got = if ((i["kind"] as JsonPrimitive).content == "replay")
                PushGate.replaySkips(l("seq").takeIf { it > 0 }, l("hello_seq"), l("offline_ms"), (i["cls"] as JsonPrimitive).content)
            else dev.yoli.pam.net.CoreClock.fresh(now - l("age_ms"), now)
            assertEquals((o["name"] as JsonPrimitive).content, (o["expect"] as JsonPrimitive).content.toBoolean(), got)
        }
    }

    @Test fun levelFollowsClassSourceOnlyTitles() {
        assertEquals(Notifier.Kind.Blocked, Notifier.Kind.forLevel("blocked", Notifier.Kind.Other))
        assertEquals(Notifier.CH_APPROVAL, Notifier.Kind.forLevel("blocked", Notifier.Kind.Task).channel)
        assertEquals(Notifier.Kind.Reminder, Notifier.Kind.forLevel("asked", Notifier.Kind.Reminder))
        assertEquals(Notifier.Kind.Asked, Notifier.Kind.forLevel("asked", Notifier.Kind.Other))
        assertEquals(Notifier.CH_REMINDER, Notifier.Kind.forLevel("asked", Notifier.Kind.Other).channel)
        assertEquals(Notifier.Kind.Proactive, Notifier.Kind.forLevel("urgent", Notifier.Kind.Proactive))
        assertEquals(Notifier.Kind.Other, Notifier.Kind.forLevel(null, Notifier.Kind.Other))
    }

    @Test fun foregroundSuppressesExceptAskedOutsideSession() {
        val blocked = PushGate.Push("blocked", true)
        val asked = PushGate.Push("asked", true)
        assertTrue(PushGate.showNow(blocked, foreground = false, viewingSession = false))
        assertFalse(PushGate.showNow(blocked, foreground = true, viewingSession = false))
        assertTrue(PushGate.showNow(asked, foreground = true, viewingSession = false))
        assertFalse(PushGate.showNow(asked, foreground = true, viewingSession = true))
    }

    @Test fun securityNoticeAlwaysShownAndReplayed() {
        val sec = PushGate.Push("security", true, "sec:7")
        assertEquals(PushGate.Stamp.On(sec), PushGate.stamp(push("security", key = "sec:7")))
        // 登录安全通知：Familiar 在前台也弹，离线很久重连后补推的也弹
        assertTrue(PushGate.showNow(sec, foreground = true, viewingSession = true))
        assertFalse(PushGate.replaySkips(1L, 100L, PushGate.LONG_OFFLINE_MS + 1, "security"))
        assertTrue(PushGate.replaySkips(1L, 100L, PushGate.LONG_OFFLINE_MS + 1, "urgent"))
        // 它不是「推到系统通知的事」里的一档：设置里关档不影响它
        assertEquals(PushGate.ALL.toSet(), PushGate.parseClasses(null))
        assertFalse("security" in PushGate.ALL)
    }

    @Test fun classesFromSettings() {
        assertEquals(PushGate.ALL.toSet(), PushGate.parseClasses(null))
        assertEquals(emptySet<String>(), PushGate.parseClasses(""))
        assertEquals(setOf("blocked"), PushGate.parseClasses("blocked,bogus"))
    }
}
