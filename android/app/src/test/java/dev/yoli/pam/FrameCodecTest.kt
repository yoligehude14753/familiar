package dev.yoli.pam

import dev.yoli.pam.net.AuthApi
import dev.yoli.pam.node.NodeExecutor
import dev.yoli.pam.proto.AgentStatus
import dev.yoli.pam.proto.Backoff
import dev.yoli.pam.proto.Frame
import dev.yoli.pam.proto.FrameCodec
import dev.yoli.pam.voice.AsrRoute
import dev.yoli.pam.proto.RpcError
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class FrameCodecTest {
    private fun parse(s: String) = FrameCodec.json.parseToJsonElement(s) as JsonObject

    @Test fun helloEncodesContractFields() {
        val o = parse(FrameCodec.hello("tok", "node-1", 42))
        assertEquals("hello", o.str("type"))
        assertEquals("tok", o.str("access_token"))
        assertEquals("node-1", o.str("node_id"))
        assertEquals("android", o.str("platform"))
        assertEquals(42L, o.long("last_seq"))
    }

    @Test fun streamV2CapabilityAndTemporaryFrames() {
        val hello = parse(FrameCodec.hello("tok", "node", 0))
        assertEquals("[\"v2\"]", hello["stream_modes"].toString())
        assertEquals("reader", hello.str("connection_role"))
        val frame = FrameCodec.decode("""{"type":"stream.frame","session_id":"s","message_id":"m","text":"你","start":0,"end":3}""") as Frame.Event
        assertEquals("stream.frame", frame.event)
        assertNull(frame.seq)
        assertEquals("你", frame.payload.str("text"))
        val snapshot = FrameCodec.decode("""{"type":"stream.snapshot","request_id":"r","state":"streaming","channels":{}}""") as Frame.Event
        assertEquals("stream.snapshot", snapshot.event)
        assertNull(snapshot.seq)
    }

    @Test fun helloBuildRouteOptional() {
        val o = parse(FrameCodec.hello("tok", "node-1", 0, build = "520301", route = "cf"))
        assertEquals("520301", o.str("build"))
        assertEquals("cf", o.str("route"))
        val old = parse(FrameCodec.hello("tok", "node-1", 0))
        assertEquals(null, old["build"])
        assertEquals(null, old["route"])
        assertEquals(null, old["tz"])
    }

    @Test fun helloCarriesDeviceTimezone() {
        assertEquals("Asia/Tokyo", parse(FrameCodec.hello("tok", "node-1", 0, tz = "Asia/Tokyo")).str("tz"))
        assertEquals(null, parse(FrameCodec.hello("tok", "node-1", 0, tz = ""))["tz"])
    }

    /** T-174：Core 停止对话时发 invoke.cancel，手机按 id 取消那条还在跑的调用 */
    @Test fun decodesInvokeCancel() {
        assertEquals(Frame.InvokeCancel("inv-7"), FrameCodec.decode("""{"type":"invoke.cancel","id":"inv-7"}"""))
        assertTrue(FrameCodec.decode("""{"type":"invoke.cancel"}""") is Frame.Unknown)
    }

    @Test fun decodesHelloOk() {
        assertEquals(Frame.HelloOk("heyi", 123), FrameCodec.decode("""{"type":"hello_ok","core_id":"heyi","seq":123}"""))
        assertEquals(Frame.HelloOk("daheng", 40, reset = true), FrameCodec.decode("""{"type":"hello_ok","core_id":"daheng","seq":40,"reset":true}"""))
        // 首次引导：握手回包带 naming_asked；旧 Core 不带时为 null（端上再问 naming.get）
        fun asked(raw: String) = (FrameCodec.decode(raw) as Frame.HelloOk).namingAsked
        assertEquals(null, asked("""{"type":"hello_ok","core_id":"heyi","seq":1}"""))
        assertEquals(false, asked("""{"type":"hello_ok","core_id":"heyi","seq":1,"naming_asked":false}"""))
        assertEquals(true, asked("""{"type":"hello_ok","core_id":"heyi","seq":1,"naming_asked":true}"""))
        // 聊天打码开关：关着时输入框改提醒「聊天里别发密码」；旧 Core 不带为 null（按会隐去）
        fun masking(raw: String) = (FrameCodec.decode(raw) as Frame.HelloOk).credentialMasking
        assertEquals(null, masking("""{"type":"hello_ok","core_id":"heyi","seq":1}"""))
        assertEquals(false, masking("""{"type":"hello_ok","core_id":"heyi","seq":1,"credential_masking":false}"""))
        // hello_ok.now_ms：Core 的钟（G-C8-07）；旧 Core 不带时为 null
        assertEquals(1_800_000_000_000L, (FrameCodec.decode("""{"type":"hello_ok","core_id":"x","seq":1,"now_ms":1800000000000}""") as Frame.HelloOk).nowMs)
        assertEquals(null, (FrameCodec.decode("""{"type":"hello_ok","core_id":"x","seq":1}""") as Frame.HelloOk).nowMs)
        // hello_ok.voice.asr_models：没带 = null，空表 = voice_input 关着；每项是完整清单（id / version / kind / size / files[role, name, size, sha256, urls]）
        fun hello(raw: String) = FrameCodec.decode(raw) as Frame.HelloOk
        val sha = "a".repeat(64)
        fun file(role: String, name: String, urls: String = """["/v1/app/asr-models/$name","https://mirror.example/$name"]""") =
            """{"role":"$role","name":"$name","size":100,"sha256":"$sha","urls":$urls}"""
        val full = """{"id":"zh-multi-int8","version":"v1","kind":"transducer","size":400,"files":[${file("encoder", "enc-aaaa.onnx")},${file("decoder", "dec-aaaa.onnx")},""" +
            """${file("joiner", "join-aaaa.onnx")},${file("tokens", "tokens-aaaa.txt", """["https://mirror.example/tokens-aaaa.txt"]""")}]}"""
        assertEquals(null, hello("""{"type":"hello_ok","core_id":"x","seq":1,"voice":{"server":{"available":false}}}""").asrModels)
        assertEquals(emptyList<Any>(), hello("""{"type":"hello_ok","core_id":"x","seq":1,"voice":{"asr_models":[]}}""").asrModels)
        val models = hello("""{"type":"hello_ok","core_id":"x","seq":1,"voice":{"asr_models":[$full,{"id":"bad"},3]}}""").asrModels!!
        assertEquals(1, models.size) // 不合格的项丢掉
        val m = models[0]
        assertEquals("zh-multi-int8", m.id); assertEquals("v1", m.version); assertEquals("transducer", m.kind)
        assertEquals(listOf("encoder", "decoder", "joiner", "tokens"), m.files.map { it.role })
        assertEquals(400L, m.size)
        assertEquals(listOf("/v1/app/asr-models/enc-aaaa.onnx", "https://mirror.example/enc-aaaa.onnx"), m.urls["enc-aaaa.onnx"]) // Core 自己在前、镜像在后
        assertEquals(listOf("https://mirror.example/tokens-aaaa.txt"), m.urls["tokens-aaaa.txt"]) // Core 没有这份模型：只列镜像
        // 没有 dictation、asr_digests 字段（不兼容旧端）
        assertTrue(Frame.HelloOk::class.java.declaredFields.none { it.name == "dictation" || it.name == "asrDigests" })
        // hello_ok.voice.server / client：reason 可为 null、model 状态；端上切换阈值
        assertEquals(null, hello("""{"type":"hello_ok","core_id":"x","seq":1}""").voiceClient)
        val ready = hello("""{"type":"hello_ok","core_id":"x","seq":1,"voice":{"server":{"available":true,"reason":null,"sample_rate_hz":16000,"max_streams":2,"model":{"state":"ready","have":400,"size":400}},"client":{"slow_rtf":1.0}}}""")
        assertEquals(Frame.VoiceServer(true, null, AsrRoute.CoreModel("ready", 400, 400)), ready.voiceServer)
        assertEquals("1.0", ready.voiceClient!!["slow_rtf"].toString())
        val dl = hello("""{"type":"hello_ok","core_id":"x","seq":1,"voice":{"server":{"available":false,"reason":"no_model","model":{"state":"downloading","have":10,"size":400}}}}""")
        assertEquals(Frame.VoiceServer(false, "no_model", AsrRoute.CoreModel("downloading", 10, 400)), dl.voiceServer)
        val failed = hello("""{"type":"hello_ok","core_id":"x","seq":1,"voice":{"server":{"available":false,"reason":"no_model","model":{"state":"missing","have":0,"size":400,"error":"network"}}}}""")
        assertEquals(AsrRoute.CoreModel("missing", 0, 400, "network"), failed.voiceServer!!.model)
        assertEquals(Frame.VoiceServer(false, "off"), hello("""{"type":"hello_ok","core_id":"x","seq":1,"voice":{"server":{"available":false,"reason":"off"}}}""").voiceServer)
    }

    /** voice.dictation.start 回 not_available 带 model；错误帧只有 code */
    @Test fun notAvailableCarriesModel() {
        val r = FrameCodec.decode("""{"type":"res","id":"1","ok":false,"error":{"code":"not_available","model":{"state":"downloading","have":5,"size":50}}}""") as Frame.Res
        assertEquals("not_available", r.error!!.code)
        assertEquals(AsrRoute.CoreModel("downloading", 5, 50), AsrRoute.CoreModel.of(r.error!!.model))
        val plain = FrameCodec.decode("""{"type":"res","id":"1","ok":false,"error":{"code":"busy"}}""") as Frame.Res
        assertEquals(null, plain.error!!.model)
    }

    /** 服务器识别推的 voice.transcript / voice.error 也是非控制顶层帧：统一走透明 Event 通道（payload 是原帧，seq 不进游标） */
    @Test fun decodesVoiceFrames() {
        val t = FrameCodec.decode("""{"type":"voice.transcript","id":"d1","role":"user","status":"partial","text":"你好","endpoint":true}""") as Frame.Event
        assertEquals("voice.transcript", t.event); assertNull(t.seq)
        assertEquals("d1", t.payload.str("id")); assertEquals("你好", t.payload.str("text"))
        val e = FrameCodec.decode("""{"type":"voice.error","id":"d1","error":{"code":"not_available"}}""") as Frame.Event
        assertEquals("voice.error", e.event); assertNull(e.seq)
        assertEquals("not_available", e.payload.obj("error")!!.str("code"))
        // 缺 id 也属于带非空 type 的非控制帧：照样透明转发，只是原生听写引擎不认领
        val noId = FrameCodec.decode("""{"type":"voice.transcript","text":"x"}""") as Frame.Event
        assertEquals("voice.transcript", noId.event)
        assertNull(noId.payload.str("id"))
    }

    /** 任意非控制顶层帧（含未来新增 type）原样放进 payload，seq 固定 null（不推进 lastSeq） */
    @Test fun arbitraryNonControlTopLevelFramesPassThrough() {
        val f = FrameCodec.decode("""{"type":"future.push","payload":{"nested":{"k":"v"},"list":[1,2]},"seq":999999}""") as Frame.Event
        assertEquals("future.push", f.event)
        assertNull("顶层业务帧不得把自身 seq 当持久游标", f.seq)
        assertEquals("future.push", f.payload.str("type"))
        assertEquals(999999L, f.payload.long("seq"))
        assertEquals("v", f.payload.obj("payload")!!.obj("nested")!!.str("k"))
        // 显式控制帧与空 / 非字符串 type 不按业务推送处理
        assertTrue(FrameCodec.decode("""{"type":""}""") is Frame.Unknown)
        assertTrue(FrameCodec.decode("""{"type":"   "}""") is Frame.Unknown)
        assertTrue(FrameCodec.decode("""{"type":5}""") is Frame.Unknown)
        assertTrue(FrameCodec.decode("""{}""") is Frame.Unknown)
        assertTrue(FrameCodec.decode("""{"type":"ping"}""") is Frame.Ping)
        assertTrue(FrameCodec.decode("""{"type":"pong"}""") is Frame.Pong)
    }

    @Test fun decodesResOkAndError() {
        val ok = FrameCodec.decode("""{"type":"res","id":"r1","ok":true,"result":{"message_id":"m1","session_id":"s1"}}""") as Frame.Res
        assertTrue(ok.ok); assertEquals("m1", ok.result!!.str("message_id")); assertNull(ok.error)
        val err = FrameCodec.decode("""{"type":"res","id":"r2","ok":false,"error":{"code":"not_found","message":"无"}}""") as Frame.Res
        assertFalse(err.ok); assertEquals(RpcError("not_found", "无"), err.error)
    }

    @Test fun resWithNonObjectResultIsWrapped() {
        val r = FrameCodec.decode("""{"type":"res","id":"r3","ok":true,"result":5}""") as Frame.Res
        assertEquals("5", r.result!!.str("value"))
        val n = FrameCodec.decode("""{"type":"res","id":"r4","ok":true,"result":null}""") as Frame.Res
        assertNull(n.result)
    }

    @Test fun decodesEvent() {
        val e = FrameCodec.decode("""{"type":"event","event":"delta.message_done","payload":{"session_id":"s","message_id":"m","text":"你好"},"seq":123,"ts_ms":1793090501000}""") as Frame.Event
        assertEquals("delta.message_done", e.event)
        assertEquals("你好", e.payload.str("text"))
        assertEquals(123L, e.seq); assertEquals(1793090501000L, e.tsMs)
    }

    @Test fun decodesInvoke() {
        val i = FrameCodec.decode("""{"type":"invoke","id":"inv_1","command":"device.battery","params":{},"timeout_ms":10000}""") as Frame.Invoke
        assertEquals(Frame.Invoke("inv_1", "device.battery", JsonObject(emptyMap()), 10000), i)
    }

    @Test fun pingPongAndGarbage() {
        assertEquals(Frame.Pong(), FrameCodec.decode("""{"type":"pong"}"""))
        assertEquals(Frame.Pong(42L), FrameCodec.decode("""{"type":"pong","probe_id":42}"""))
        assertNull((FrameCodec.decode("""{"type":"pong","probe_id":"42"}""") as Frame.Pong).probeId)
        assertNull((FrameCodec.decode("""{"type":"pong","probe_id":-1}""") as Frame.Pong).probeId)
        assertEquals(Frame.Ping, FrameCodec.decode("""{"type":"ping"}"""))
        assertEquals("""{"type":"ping","probe_id":7}""", FrameCodec.ping(7L))
        assertEquals("""{"type":"ping"}""", FrameCodec.ping())
        assertEquals("""{"type":"pong","probe_id":7}""", FrameCodec.pong(7L))
        assertTrue(FrameCodec.decode("not json") is Frame.Unknown)
        assertTrue(FrameCodec.decode("[1,2]") is Frame.Unknown)
        assertTrue(FrameCodec.decode("""{"type":"res"}""") is Frame.Unknown) // 缺 id
        assertEquals("wat", (FrameCodec.decode("""{"type":"wat"}""") as Frame.Event).event)
        assertEquals("ping", parse(FrameCodec.ping()).str("type"))
    }

    @Test fun reqAndInvokeResult() {
        val r = parse(FrameCodec.req("a1", "chat.stream", jsonOf("text" to "你好", "session_id" to null)))
        assertEquals("req", r.str("type")); assertEquals("a1", r.str("id")); assertEquals("chat.stream", r.str("method"))
        assertEquals("你好", r.obj("params")!!.str("text"))
        val ok = FrameCodec.invokeResultParams("inv_1", true, jsonOf("level" to 80), null)
        assertEquals("inv_1", ok.str("invoke_id")); assertTrue(ok["ok"]!!.jsonPrimitive.boolean); assertEquals(80L, ok.obj("result")!!.long("level"))
        val bad = FrameCodec.invokeResultParams("inv_2", false, null, RpcError("permission_denied", "x"))
        assertFalse(bad["ok"]!!.jsonPrimitive.boolean); assertEquals("permission_denied", bad.obj("error")!!.str("code")); assertNull(bad["result"])
    }

    @Test fun errorFrame() {
        val e = FrameCodec.decode("""{"type":"error","error":{"code":"unauthorized","message":"bad token"}}""") as Frame.Error
        assertEquals("unauthorized", e.error.code)
    }

    @Test fun agentStatusCarriesQueueNote() {
        val a = AgentStatus.of(parse("""{"session_id":"main","activity":"working","background":0,"note":"朋友的共享正忙，前面还有 1 人，稍等…"}"""))!!
        assertEquals("朋友的共享正忙，前面还有 1 人，稍等…", a.note)
        assertNull(AgentStatus.of(parse("""{"session_id":"main","activity":"working"}"""))!!.note)
        assertNull(AgentStatus.of(parse("""{"session_id":"main","activity":"working","note":""}"""))!!.note)
    }
}

class BackoffTest {
    @Test fun immediateThenDoublesFromHalfSecondCappedAt15sAndStaysThere() {
        val b = Backoff()
        val seq = (1..14).map { b.nextDelayMs() }
        // 封顶 15 s 后一直是 15 s：不再退到 60 s 一次（2026-11-16：连续失败 10 次后分钟级重试，中继恢复后最多再等一分钟）
        assertEquals(listOf(0L, 500, 1_000, 2_000, 4_000, 8_000, 15_000, 15_000, 15_000, 15_000, 15_000, 15_000, 15_000, 15_000), seq)
        assertEquals(15_000L, (1..5_000).maxOf { b.nextDelayMs() }) // attempt 很大也不溢出、不超过上限
    }

    @Test fun jitterOnlyShortensWithinTheConfiguredFraction() {
        val lo = Backoff(jitter = 0.25, random = { 1.0 }) // 抖到最短：d × 0.75
        assertEquals(listOf(0L, 375, 750, 1_500, 3_000, 6_000, 11_250, 11_250), (1..8).map { lo.nextDelayMs() })
        val hi = Backoff(jitter = 0.25, random = { 0.0 }) // 不抖：原值
        assertEquals(listOf(0L, 500, 1_000, 2_000, 4_000, 8_000, 15_000, 15_000), (1..8).map { hi.nextDelayMs() })
        val r = java.util.Random(7)
        val rnd = Backoff(jitter = 0.25, random = { r.nextDouble() })
        val ds = (1..60).map { rnd.nextDelayMs() }
        assertTrue(ds.drop(7).all { it in 11_250L..15_000L }) // 到顶后每次落在 [0.75 × 15 s, 15 s]
        assertTrue(ds.drop(7).distinct().size > 20) // 真的错开了，不是同一个节拍
    }

    @Test fun resetStartsOver() {
        val b = Backoff()
        repeat(5) { b.nextDelayMs() }
        b.reset()
        assertEquals(0, b.attempt)
        assertEquals(0L, b.nextDelayMs())
        assertEquals(500L, b.nextDelayMs())
    }
}

class UrlAndTimeTest {
    @Test fun normalizeCoreUrl() {
        assertEquals("http://10.0.2.2:18810", AuthApi.normalize(" 10.0.2.2:18810/ "))
        assertEquals("http://h:1", AuthApi.normalize("ws://h:1/v1/ws"))
        assertEquals("https://h", AuthApi.normalize("wss://h"))
        assertEquals("ws://10.0.2.2:18810/v1/ws", AuthApi.wsUrl("10.0.2.2:18810"))
        assertEquals("wss://core.ts.net/v1/ws", AuthApi.wsUrl("https://core.ts.net/"))
    }

    @Test fun parseTimeForms() {
        assertEquals(1_700_000_000_000L, NodeExecutor.parseTime("1700000000"))
        assertEquals(1_700_000_000_000L, NodeExecutor.parseTime("1700000000000"))
        assertEquals(1_793_090_501_000L, NodeExecutor.parseTime("2026-10-27T08:41:41Z"))
        assertEquals(1_793_090_501_000L, NodeExecutor.parseTime("2026-10-27T16:41:41+08:00"))
        assertNull(NodeExecutor.parseTime("tomorrow"))
        val d0 = NodeExecutor.parseTime("2026-10-27")!!
        val d1 = NodeExecutor.parseTime("2026-10-27", endOfDay = true)!!
        assertEquals(86_400_000L, d1 - d0)
    }
}
