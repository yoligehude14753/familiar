// 语音输入走本机还是服务器（自带模型为主，卡时交给 Core；系统本机识别不参与）（voice/AsrRoute，docs/design/voice-input.md「本地和服务器自动切换」）：三种识别方式、每种切换理由、
// 阈值下发与默认值、跟不上的判定、中途不换、后台下载的网络条件。时间都是传进去的数，不看真时钟。
package dev.yoli.pam

import dev.yoli.pam.proto.FrameCodec
import dev.yoli.pam.voice.AsrRoute
import dev.yoli.pam.voice.AsrRoute.Because
import dev.yoli.pam.voice.AsrRoute.Decision
import dev.yoli.pam.voice.AsrRoute.Health
import dev.yoli.pam.voice.AsrRoute.Mode
import dev.yoli.pam.voice.AsrRoute.Policy
import dev.yoli.pam.voice.AsrRoute.CoreModel
import dev.yoli.pam.voice.AsrRoute.Server
import dev.yoli.pam.voice.VoiceInput.Why
import dev.yoli.pam.voice.AsrRoute.Use
import dev.yoli.pam.voice.VoiceInput.Engine
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class AsrRouteTest {
    private val up = Server(true)
    private val off = Server(false, "off")
    private val p = Policy()
    private val now = 10_000_000L
    private fun auto(local: Engine, server: Server = up, low: Boolean = false, h: Health = Health(), t: Long = now) =
        AsrRoute.decide(Mode.Auto, local, server, low, h, t, p)

    // ---- 自动 ----
    @Test fun autoUsesLocalWhenHealthy() {
        assertEquals(Decision(Use.Local, Because.Ready), auto(Engine.Sherpa))
    }

    @Test fun autoGoesServerWhileModelNotDownloaded() {
        assertEquals(Decision(Use.Server, Because.ModelNotReady), auto(Engine.Offer))
        assertEquals(Decision(Use.Server, Because.ModelNotReady), auto(Engine.Pending))
    }

    @Test fun autoGoesServerWhenNoLocalEngine() {
        assertEquals(Decision(Use.Server, Because.LocalNone), auto(Engine.None))
    }

    @Test fun autoGoesServerAfterLocalFailedToStartUntilRetryWindowPasses() {
        val h = Health(failedAt = now)
        assertEquals(Decision(Use.Server, Because.LocalFailed), auto(Engine.Sherpa, h = h, t = now + 1_000))
        assertEquals(Decision(Use.Server, Because.LocalFailed), auto(Engine.Sherpa, h = h, t = now + p.retryLocalAfterS * 1000 - 1))
        assertEquals(Decision(Use.Local, Because.Ready), auto(Engine.Sherpa, h = h, t = now + p.retryLocalAfterS * 1000))
    }

    @Test fun autoGoesServerOnLowMemory() {
        assertEquals(Decision(Use.Server, Because.LowMemory), auto(Engine.Sherpa, low = true))
    }

    @Test fun autoGoesServerWhenLocalCouldNotKeepUp() {
        val h = Health(slowAt = now)
        assertEquals(Decision(Use.Server, Because.Slow), auto(Engine.Sherpa, h = h, t = now + 60_000))
        assertEquals(Decision(Use.Local, Because.Ready), auto(Engine.Sherpa, h = h, t = now + p.retryLocalAfterS * 1000))
    }

    @Test fun autoStaysLocalWhenServerUnavailable() {
        for (s in listOf(Server.OFFLINE, off, Server(false, "no_engine"), Server(false, "engine_failed"))) {
            assertEquals(Decision(Use.Local, Because.Ready, s.reason!!), auto(Engine.Sherpa, server = s, low = true))
            assertEquals(Decision(Use.Local, Because.Ready, s.reason!!), auto(Engine.Sherpa, server = s, h = Health(failedAt = now)))
        }
    }

    // Core 的模型还没下好（no_model）不算不可用：可以去请求（Core 由此开始下）
    @Test fun noModelOnCoreIsStillRequestable() {
        val down = Server(false, "no_model", CoreModel("downloading", 10, 100))
        val missing = Server(false, "no_model", CoreModel("missing", 0, 100))
        assertTrue(down.usable && missing.usable && up.usable)
        assertFalse(off.usable || Server.OFFLINE.usable || Server(false, "engine_failed").usable || Server(false, "no_engine").usable)
        // 自带模型没好 / 内存低 / 跟不上 → 交给 Core，Core 没模型也发请求
        assertEquals(Decision(Use.Server, Because.ModelNotReady, "no_model"), auto(Engine.Offer, server = down))
        assertEquals(Decision(Use.Server, Because.LowMemory, "no_model"), auto(Engine.Sherpa, server = missing, low = true))
        assertEquals(Decision(Use.Server, Because.ServerOnly, "no_model"), AsrRoute.decide(Mode.Server, Engine.Sherpa, down, false, Health(), now, p))
        // 本机失败后回落也发请求
        assertEquals(Use.Server, AsrRoute.fallback(Mode.Auto, Use.Local, Why.ModelCorrupt, false, Engine.Offer, down))
    }

    @Test fun autoBothUnavailableCarriesBothReasons() {
        assertEquals(Decision(Use.None, Because.ModelNotReady, "offline"), auto(Engine.Offer, server = Server.OFFLINE))
        assertEquals(Decision(Use.None, Because.LocalNone, "off"), auto(Engine.None, server = off))
    }

    // voice.model 事件：下好后可用；下载中 / 失败只更新进度；别的不可用原因不被改写
    @Test fun voiceModelEventUpdatesServer() {
        val s0 = Server(false, "no_model", CoreModel("downloading", 10, 100))
        assertEquals(Server(false, "no_model", CoreModel("downloading", 60, 100)), s0.after(CoreModel("downloading", 60, 100)))
        assertEquals(Server(true, null, CoreModel("ready", 100, 100)), s0.after(CoreModel("ready", 100, 100)))
        assertEquals(Server(false, "no_model", CoreModel("missing", 0, 100, "network")), s0.after(CoreModel("missing", 0, 100, "network")))
        assertEquals(off.copy(model = CoreModel("ready", 1, 1)), off.after(CoreModel("ready", 1, 1)))
        assertEquals(s0, s0.after(null))
    }

    // 等 Core 下模型时收到的状态：继续等 / 下好了 / 带 error（按服务器出错）
    @Test fun waitingForCoreModel() {
        assertEquals(AsrRoute.CoreWait.Keep, AsrRoute.coreWait(CoreModel("downloading", 1, 10)))
        assertEquals(AsrRoute.CoreWait.Keep, AsrRoute.coreWait(CoreModel("missing", 0, 10)))
        assertEquals(AsrRoute.CoreWait.Ready, AsrRoute.coreWait(CoreModel("ready", 10, 10)))
        assertEquals(AsrRoute.CoreWait.Failed, AsrRoute.coreWait(CoreModel("missing", 0, 10, "network")))
    }

    // ---- 只用这台手机 ----
    @Test fun localOnlyNeverUsesServer() {
        fun local(e: Engine, low: Boolean = false, h: Health = Health()) = AsrRoute.decide(Mode.Local, e, up, low, h, now, p)
        assertEquals(Decision(Use.Local, Because.Ready), local(Engine.Sherpa))
        assertEquals(Decision(Use.Local, Because.Ready), local(Engine.Sherpa, low = true, h = Health(failedAt = now, slowAt = now)))
        assertEquals(Decision(Use.None, Because.ModelNotReady), local(Engine.Offer))
        assertEquals(Decision(Use.None, Because.LocalNone), local(Engine.None))
    }

    // ---- 只用服务器 ----
    @Test fun serverOnlyNeverUsesLocal() {
        fun server(e: Engine, s: Server) = AsrRoute.decide(Mode.Server, e, s, false, Health(), now, p)
        assertEquals(Decision(Use.Server, Because.ServerOnly), server(Engine.Sherpa, up))
        assertEquals(Decision(Use.Server, Because.ServerOnly), server(Engine.Offer, up)) // 不用下模型
        assertEquals(Decision(Use.None, Because.ServerOnly, "offline"), server(Engine.Sherpa, Server.OFFLINE))
        assertEquals(Decision(Use.None, Because.ServerOnly, "no_engine"), server(Engine.Sherpa, Server(false, "no_engine")))
    }

    // ---- 开始就失败时换另一边；认出字以后不换；引擎不可用类才换，用户或硬件类不换 ----
    @Test fun fallbackOnlyInAutoAndBeforeAnyText() {
        assertEquals(Use.Server, AsrRoute.fallback(Mode.Auto, Use.Local, Why.EngineFailed, false, Engine.Sherpa, up))
        assertEquals(Use.Local, AsrRoute.fallback(Mode.Auto, Use.Server, Why.ServerDown, false, Engine.Sherpa, up))
        assertEquals(Use.Local, AsrRoute.fallback(Mode.Auto, Use.Server, Why.ServerBusy, false, Engine.Sherpa, up))
        assertNull(AsrRoute.fallback(Mode.Auto, Use.Local, Why.EngineFailed, true, Engine.Sherpa, up)) // 中途不换
        assertNull(AsrRoute.fallback(Mode.Auto, Use.Server, Why.ServerDown, true, Engine.Sherpa, up))
        assertNull(AsrRoute.fallback(Mode.Auto, Use.Local, Why.EngineFailed, false, Engine.Sherpa, Server.OFFLINE))
        assertNull(AsrRoute.fallback(Mode.Auto, Use.Server, Why.ServerDown, false, Engine.Offer, up))
        assertNull(AsrRoute.fallback(Mode.Local, Use.Local, Why.EngineFailed, false, Engine.Sherpa, up))
        assertNull(AsrRoute.fallback(Mode.Server, Use.Server, Why.ServerDown, false, Engine.Sherpa, up))
    }

    @Test fun engineFailedAndModelCorruptFallBackToCore() {
        for (why in listOf(Why.EngineFailed, Why.ModelCorrupt)) {
            assertTrue(AsrRoute.engineFault(Use.Local, why))
            assertEquals(Use.Server, AsrRoute.fallback(Mode.Auto, Use.Local, why, false, Engine.Sherpa, up))
        }
    }

    @Test fun permissionAndMicBusyDoNotFallBack() {
        for (why in listOf(Why.NoPermission, Why.MicBusy, Why.NoSpeech)) {
            assertFalse(AsrRoute.engineFault(Use.Local, why))
            assertFalse(AsrRoute.engineFault(Use.Server, why))
            assertNull(AsrRoute.fallback(Mode.Auto, Use.Local, why, false, Engine.Sherpa, up))
            assertNull(AsrRoute.fallback(Mode.Auto, Use.Server, why, false, Engine.Sherpa, up))
        }
    }

    // ---- 跟不上：处理耗时持续超过音频时长 ----
    @Test fun slowMeterNeedsSustainedOverrun() {
        val m = AsrRoute.SlowMeter(p) // RTF 1.0，持续 3 秒
        repeat(29) { assertFalse(m.add(100.0, 150.0)) }
        assertTrue(m.add(100.0, 150.0))
        assertTrue(m.add(100.0, 10.0)) // 判过就记着
        val n = AsrRoute.SlowMeter(p)
        repeat(20) { n.add(100.0, 150.0) }
        n.add(100.0, 50.0) // 中间跟上一块：重新算
        repeat(20) { assertFalse(n.add(100.0, 150.0)) }
        assertFalse(AsrRoute.SlowMeter(p).add(0.0, 999.0))
        val strict = AsrRoute.SlowMeter(Policy(slowRtf = 0.5, slowWindowS = 0.2))
        assertFalse(strict.add(100.0, 60.0)); assertTrue(strict.add(100.0, 60.0))
    }

    // ---- 阈值随 hello_ok.voice.client 下发，读不到用默认 ----
    @Test fun policyFromHelloWithDefaults() {
        assertEquals(Policy(400, 1.0, 3.0, 1800, "unmetered"), Policy.from(null))
        assertEquals(Policy(), Policy.from(JsonObject(emptyMap())))
        val o = FrameCodec.json.parseToJsonElement(
            """{"min_avail_mem_mb":600,"slow_rtf":0.8,"slow_window_s":5,"retry_local_after_s":60,"model_auto_download":"always"}""") as JsonObject
        assertEquals(Policy(600, 0.8, 5.0, 60, "always"), Policy.from(o))
        val bad = FrameCodec.json.parseToJsonElement(
            """{"min_avail_mem_mb":"x","slow_rtf":-1,"slow_window_s":{},"model_auto_download":"sometimes"}""") as JsonObject
        assertEquals(Policy(), Policy.from(bad))
    }

    // ---- 「自动」后台下模型：按 policy 看网络；另两种不自动下 ----
    @Test fun autoDownloadFollowsModeAndNetwork() {
        assertTrue(AsrRoute.autoDownload(Mode.Auto, p, metered = false))
        assertFalse(AsrRoute.autoDownload(Mode.Auto, p, metered = true))
        assertTrue(AsrRoute.autoDownload(Mode.Auto, Policy(autoDownload = "always"), metered = true))
        assertFalse(AsrRoute.autoDownload(Mode.Auto, Policy(autoDownload = "never"), metered = false))
        assertFalse(AsrRoute.autoDownload(Mode.Local, p, metered = false))
        assertFalse(AsrRoute.autoDownload(Mode.Server, p, metered = false))
    }

    @Test fun modeKeysRoundTripAndDefaultToAuto() {
        for (m in Mode.entries) assertEquals(m, Mode.of(m.key))
        assertEquals(Mode.Auto, Mode.of(null))
        assertEquals(Mode.Auto, Mode.of("cloud"))
    }
}
