// 验证 mili 图集、动作与策略的对应关系，以及 soul.state 的校验和归并。
// 纯 JVM 测试，使用构建前置任务 syncMiliAssets 打包的图集。
// 运行 testCnDebugUnitTest --tests dev.yoli.pam.SoulAvatarTest。
package dev.yoli.pam

import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.ui.soul.MILI_OUTFITS
import dev.yoli.pam.ui.soul.MOODS
import dev.yoli.pam.ui.soul.SoulMotion
import dev.yoli.pam.ui.soul.SoulPolicy
import dev.yoli.pam.ui.soul.SoulReducer
import dev.yoli.pam.ui.soul.SoulStore
import dev.yoli.pam.ui.soul.Tier
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class SoulAvatarTest {
    private val pol: SoulPolicy = SoulPolicy.parse(
        listOf("src/main/assets/soul_avatar.json", "app/src/main/assets/soul_avatar.json").map(::File).first { it.exists() }.readText()
    )


    @Test fun moodsCuesAndGesturesCoverEveryAction() {
        assertEquals(MOODS.toSet(), pol.obj("mili.moods").keys)
        val moods = MOODS.map { SoulMotion.resolve(pol, pol, it).action }
        val cues = listOf("waiting", "done").map { SoulMotion.resolve(pol, pol, "idle", cue = it).action }
        assertEquals(listOf("06-remind", "04-done"), cues)
        assertEquals(pol.obj("mili.states").keys, (moods + cues).toSet())
        assertEquals(10, pol.obj("mili.states").size)
        val gestures = pol.obj("action.ms").keys + pol.strs("action.loops")
        assertEquals(pol.obj("mili.gestures").keys, gestures)
        for (gesture in gestures) {
            assertEquals(pol.s("mili.gestures.$gesture", ""), SoulMotion.resolve(pol, pol, "idle", gesture = gesture).action)
        }
        assertEquals("03-work", SoulMotion.resolve(pol, pol, "idle", loop = "type").action)
        assertEquals("07-rest", SoulMotion.resolve(pol, pol, "idle", loop = "sleep").action)
    }

    @Test fun offlineDenTaskAndTapPriority() {
        fun action(offline: Boolean = false, face: String? = null, cue: String? = null) =
            SoulMotion.resolve(pol, pol, "thinking", face, cue, "bounce", "type", offline).action
        assertEquals("00-idle", action(offline = true, face = "playful", cue = "waiting"))
        assertEquals("09-drool", action(face = "playful", cue = "waiting"))
        assertEquals("06-remind", action(cue = "waiting"))
        assertEquals("08-happy", action())
        assertEquals("bounce", SoulMotion.tapGesture("idle", null))
        assertEquals("startle", SoulMotion.tapGesture("idle", "sleep"))
        assertEquals("startle", SoulMotion.tapGesture("sleepy", null))
        assertEquals("glance", SoulMotion.tapGesture("working", null))
        assertEquals("glance", SoulMotion.tapGesture("sad", null))
    }

    @Test fun everyBundledSheetMatchesMotionData() {
        val assets = listOf("build/generated/miliAssets", "app/build/generated/miliAssets").map(::File).first { it.isDirectory }
        val manifest = SoulPolicy.parse(assets.resolve("mili/motion.json").readText())
        assertEquals(MILI_OUTFITS.toSet(), manifest.obj("outfits").keys)
        assertEquals(manifest.obj("outfits"), pol.obj("mili.outfits"))
        assertEquals(manifest.obj("states"), pol.obj("mili.states"))
        val clips = MOODS.map { SoulMotion.resolve(pol, pol, it) } + SoulMotion.resolve(pol, pol, "idle", cue = "waiting")
        for (clip in clips.distinct()) {
            assertTrue(clip.still in clip.frames)
            for (id in MILI_OUTFITS) {
                val path = clip.sheet(id)
                assertEquals("mili/$id/${clip.action}.webp", path)
                assertTrue(path, assets.resolve(path).length() > 0)
                assertTrue(id, assets.resolve("mili/swatch/$id.webp").length() > 0)
            }
        }
    }

    @Test fun playbackUsesFrameIndexForHoldTimeAndPreservesRepresentativeFrames() {
        val motion = SoulMotion.resolve(pol, pol, "thinking")
        assertEquals(listOf(0, 1, 2, 3, 4, 3, 2, 1), motion.frames)
        assertEquals(listOf(220L, 140L, 150L, 160L, 600L, 160L, 150L, 140L), motion.frames.indices.map(motion::delayAt))
        assertEquals(4, motion.still)
        assertTrue(motion.animates(Tier.Lite))
        assertTrue(!motion.animates(Tier.Static))
        val idle = SoulMotion.resolve(pol, pol, "idle")
        assertTrue(idle.animates(Tier.Full))
        assertTrue(!idle.animates(Tier.Lite))
    }

    @Test fun badPolicyAndUnknownPathsFallBackToBundledMotion() {
        val idle = SoulMotion.resolve(pol, pol, "idle")
        assertEquals(idle, SoulMotion.resolve(pol, pol, "unknown"))
        assertEquals("mili/00-white/00-idle.webp", idle.sheet("../other"))
        val bad = pol.merged(jsonOf("mili" to jsonOf(
            "moods" to jsonOf("happy" to "../other"),
            "states" to jsonOf("../other" to jsonOf(), "00-idle" to jsonOf("frames" to listOf(7))),
            "stills" to jsonOf("00-idle" to 7),
        )))
        assertEquals(idle, SoulMotion.resolve(bad, pol, "happy"))
        val invalid = pol.merged(jsonOf("mili" to jsonOf("states" to jsonOf("00-idle" to jsonOf("msByFrame" to listOf(1, 2, 3, 4, 0))))))
        assertEquals(idle, SoulMotion.resolve(invalid, pol, "idle"))
        val custom = pol.merged(jsonOf("mili" to jsonOf("states" to jsonOf("00-idle" to jsonOf("msByFrame" to listOf(550, 2, 3, 4, 5))))))
        assertEquals(550L, SoulMotion.resolve(custom, pol, "idle").delayAt(0))
        val old = pol.merged(jsonOf("head" to jsonOf("palette" to "legacy"), "face" to jsonOf("idle" to "legacy")))
        assertEquals(idle, SoulMotion.resolve(old, pol, "idle"))
    }

    @Test fun validateRules() {
        val v = SoulReducer.validate(pol, jsonOf("mood" to "angry", "intensity" to 5, "emoji" to "hello", "action" to "dance"))
        assertEquals("idle", v.mood); assertEquals(1.0, v.intensity, 0.0); assertNull(v.emoji); assertNull(v.action)
        val e = SoulReducer.validate(pol, jsonOf("mood" to "excited", "emoji" to "🎉", "action" to "bounce", "ttl_ms" to 100))
        assertEquals("🎉", e.emoji); assertEquals("bounce", e.action); assertEquals(1200L, e.ttlMs)   // 情绪类 ttl 夹到下限
        assertEquals(4000L, SoulReducer.validate(pol, jsonOf("mood" to "happy")).ttlMs)              // 没给 ttl 用默认
        assertEquals(0.6, SoulReducer.validate(pol, jsonOf("mood" to "happy", "intensity" to "x")).intensity, 0.0)
        assertEquals(0L, SoulReducer.validate(pol, jsonOf("mood" to "working", "ttl_ms" to 0)).ttlMs)
    }

    @Test fun displayTtlAndDebounce() {
        val ex = SoulReducer.apply(null, SoulReducer.validate(pol, jsonOf("mood" to "excited", "ttl_ms" to 4000, "next" to "idle")), 0, pol)
        assertEquals("excited", SoulReducer.display(ex, 3999, pol).mood)
        assertEquals("idle", SoulReducer.display(ex, 4000, pol).mood)
        val th = SoulReducer.apply(null, SoulReducer.validate(pol, jsonOf("mood" to "thinking")), 0, pol)
        val wk = SoulReducer.apply(th, SoulReducer.validate(pol, jsonOf("mood" to "working", "action" to "type")), 1000, pol)
        assertEquals("thinking", SoulReducer.display(wk, 1200, pol).mood)    // 底色之间去抖 300 ms
        val v = SoulReducer.display(wk, 1300, pol)
        assertEquals("working", v.mood); assertEquals("type", v.loop)
    }

    @Test fun replayAndStaleDoNotCue() {
        SoulStore.resetForTest(pol)
        SoulStore.setHelloSeqForTest(100)
        assertNull(SoulStore.onEvent("soul.state", jsonOf("mood" to "happy", "action" to "nod", "emoji" to "💗"), 90, 1_000, 1_000))
        assertNotEquals(null, SoulStore.onEvent("soul.state", jsonOf("mood" to "happy", "action" to "nod"), 101, 2_000, 2_000))
        assertNull(SoulStore.onEvent("soul.state", jsonOf("mood" to "happy", "emoji" to "💗"), 102, 3_000, 6_000))   // 收到时已过 3 s
        assertEquals("happy", SoulReducer.display(SoulStore.state.value.slots["main"], 6_000, pol).mood)
    }

    @Test fun replayStaleAndSnapshotAreQuiet() {
        SoulStore.resetForTest(pol)
        SoulStore.setHelloSeqForTest(100)
        SoulStore.onEvent("soul.state", jsonOf("mood" to "excited"), 90, 1_000, 1_000)
        assertTrue(SoulStore.state.value.slots["main"]!!.quiet)                       // 补推：只恢复，不播入场
        SoulStore.onEvent("soul.state", jsonOf("mood" to "sad"), 101, 2_000, 2_000)
        assertTrue(!SoulStore.state.value.slots["main"]!!.quiet)                      // 实时
        SoulStore.onEvent("soul.state", jsonOf("mood" to "proud"), 102, 3_000, 6_000)
        assertTrue(SoulStore.state.value.slots["main"]!!.quiet)                       // 过期
        assertTrue(SoulReducer.fromSnapshot(pol, jsonOf("mood" to "excited", "ttl_ms" to 3000), 0).quiet)
    }

    @Test fun reconnectWithoutSoulClearsSlots() {
        SoulStore.resetForTest(pol)
        SoulStore.onEvent("soul.state", jsonOf("mood" to "working"), null, null, 1_000)
        SoulStore.onHello(null)
        assertNull(SoulStore.state.value.slots["main"])
    }
}
