// WS 帧编解码：按 proto/CONTRACT.md 的 hello / req / res / event / invoke / ping / pong。
// 纯 Kotlin（kotlinx.serialization.json 动态树），无 Android 依赖，单元测试直接覆盖。
package dev.yoli.pam.proto

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put

/** [model]：not_available 带的 Core 识别模型状态（voice.dictation.start，CONTRACT「语音」）；其余错误为 null */
data class RpcError(val code: String, val message: String, val model: JsonObject? = null)

/** 会话工作状态（agent.status / hello_ok.status）：activity = idle | working | needs_approval；background = 还在跑的子 agent 与后台命令数；
 *  note = 在忙但模型来源在排队时 Core 给的一句话（「朋友的共享正忙，前面还有 1 人，稍等…」），状态行用它代替「努力工作中」；
 *  turn = 这一轮此刻在做什么（{phase, text, since, tool_call_id?}，CONTRACT「思考过程与步骤」），activity≠idle 时才有；旧 Core 没有时为 null。 */
data class AgentStatus(val sessionId: String, val activity: String, val background: Int, val note: String? = null, val turn: JsonObject? = null) {
    val busy get() = activity != "idle"
    companion object {
        fun of(o: JsonObject): AgentStatus? = o.str("session_id")?.let { AgentStatus(it, o.str("activity") ?: "idle", o.long("background")?.toInt() ?: 0, o.str("note")?.takeIf { n -> n.isNotBlank() }, o.obj("turn")) }
    }
}

sealed interface Frame {
    /** typingPingMs：hello_ok.soul.typing_ping_ms（soul.typing 节流间隔，B:soul-engine）；旧 Core 没有时为默认 3000。
     *  status：hello_ok.status 会话工作状态快照（A:chat-status S02）；旧 Core 没有时为 null。
     *  soul：hello_ok.soul 整份（states + seq，B:soul-engine 快照）；旧 Core 没有时为 null，SoulStore 退回 soul.get。
     *  asrModels：hello_ok.voice.asr_models（识别模型清单，每个文件带 urls，voice/AsrModel）；没带这个字段时为 null，voice_input 关着时为空表。
     *  auth：hello 带 pairing_token（扫码加入）时 Core 随 hello_ok 签发的令牌（同 login 响应，CONTRACT「扫码加入」）；普通连接为 null。
     *  roster：Core 按本端平台给的名册（同 login 响应的 roster）；旧 Core 没有时为 null（沿用存着的）。
     *  namingAsked：hello_ok.naming_asked（这台 Core 问过称呼没有，首次引导那一屏要不要出）；旧 Core 没有时为 null（去问 naming.get）。
     *  disk：hello_ok.disk.level（磁盘低水位档 ok / low / critical / readonly，docs/design/storage.md）；旧 Core 没有时为 null。
     *  depsOk：hello_ok.deps.ok（本机核这一版依赖装没装上，docs/design/deps-mirror.md）；只有明确 false 才算没装上，旧 Core 没有时为 true。
     *  credentialMasking：hello_ok.credential_masking（聊天里的密码 / 验证码会不会被隐去，输入框提醒按它选说法）；旧 Core 没有时为 null（按会隐去）。
     *  clientConfig：hello_ok.client_config（{values, rev}，Core 下发的链接、阈值、文案，net/ClientConfig）；旧 Core 没有时为 null。
     *  restarting：hello_ok.restarting（Core 准备计划内重启，顶部提示「服务即将重启…」，proto/CONTRACT.md「计划内重启」）。
     *  nowMs：hello_ok.now_ms（Core 的钟，net/CoreClock）；旧 Core 没有时为 null。
     *  epoch：Core 的数据纪元（别的设备重置 / 导入数据后会变），下次 hello 带上；proto：Core 的协议版本（老 Core 不带为 null，按 0 算，见 [Proto]）；
     *  startedAt：Core 进程启动时刻（ms），重连后变了就是 Core 重启过；resetReason：reset 时为什么（gap 落后超过补推上限 / epoch / seq）。 */
    data class HelloOk(val coreId: String, val seq: Long, val typingPingMs: Long = 3000, val status: Map<String, AgentStatus>? = null,
                       val soul: JsonObject? = null, val modules: JsonObject? = null, val reset: Boolean = false,
                       val asrModels: List<dev.yoli.pam.voice.AsrModel.Manifest>? = null, val auth: JsonObject? = null, val roster: JsonArray? = null, val namingAsked: Boolean? = null,
                       val credentialMasking: Boolean? = null,
                       val disk: String? = null, val clientConfig: JsonObject? = null,
                       /** hello_ok.voice.server：服务器流式识别可不可用（available、reason 可为 null、model 状态）；没带时为 null（按不可用） */
                       val voiceServer: VoiceServer? = null,
                       /** hello_ok.voice.client：端上自动切换识别方式的阈值（voice/AsrRoute.Policy）；旧 Core 没有时为 null */
                       val voiceClient: JsonObject? = null, val depsOk: Boolean = true,
                       val restarting: Boolean = false,
                       val nowMs: Long? = null,
                       val epoch: String? = null, val proto: Int? = null, val startedAt: Long? = null, val resetReason: String? = null,
                       /** hello_ok.host_id：这台 Familiar 的身份；设备绑定核对用。老 Core 没有就是 null */
                       val hostId: String? = null) : Frame {
        /** 原始 hello_ok 对象（含 client_config/disk/deps/voice/soul/modules/status/roster/proto/epoch 等透传字段）；
         *  放在主构造外，不改变 data class 相等语义。原生传输桥 transport.hello 按合约整份交给页面。 */
        var raw: JsonObject? = null
    }
    data class VoiceServer(val available: Boolean, val reason: String?, val model: dev.yoli.pam.voice.AsrRoute.CoreModel? = null)
    /** Core 推的 voice.* 帧（voice.transcript / voice.error 等，CONTRACT「语音」）：[id] 是 dictation_id / call_id / tts_id */
    data class Voice(val type: String, val id: String, val obj: JsonObject) : Frame
    data class Res(val id: String, val ok: Boolean, val result: JsonObject?, val error: RpcError?) : Frame
    data class Event(val event: String, val payload: JsonObject, val seq: Long?, val tsMs: Long?) : Frame
    data class Invoke(val id: String, val command: String, val params: JsonObject, val timeoutMs: Long?) : Frame
    /** Core 叫停一条还在跑的 invoke（这一轮被停 / 超时，T-174）；旧 Core 不发 */
    data class InvokeCancel(val id: String) : Frame
    data class Error(val error: RpcError) : Frame
    /** [probeId]：新 Core 回显本次应用层 ping 的可选标识；旧 Core 不带，按普通入站活动处理。 */
    data class Pong(val probeId: Long? = null) : Frame
    data object Ping : Frame
    /** Core 要停了（停服 / 重启）：接下来的断开和探测不通不记成入口坏了 */
    data object Bye : Frame
    data class Unknown(val raw: String) : Frame
}

/** 握手的协议版本（proto/CONTRACT.md「协议版本」，同 web net.ts PROTO）：不兼容地改帧或握手时加 1；端能连的最低 Core 协议是 [MIN_CORE] */
object Proto {
    const val VERSION = 1
    private val HOST_ID = Regex("[a-z2-7]{16}")
    /** 设备绑定的 host_id 和对端报的对不上：两边都是真 host_id（16 位小写 base32）且不同才算；任何一边没有 / 形状不对不拦（老 Core、没绑定）。同 Core auth.check_bound / web lib/binding.ts / macOS LocalBinding.swift */
    fun wrongCore(bound: String?, got: String?): Boolean {
        val b = bound?.lowercase().orEmpty(); val g = got?.lowercase().orEmpty()
        return HOST_ID.matches(b) && HOST_ID.matches(g) && b != g
    }
    const val MIN_CORE = 0
    /** 哪一端该升级：Core 回 client_too_old → "client"；Core 的 hello_ok.proto（老 Core 不带算 0）低于 [minCore] → "core"；能连 → null */
    fun issue(errorCode: String? = null, coreProto: Int? = null, minCore: Int = MIN_CORE): String? = when {
        errorCode == "client_too_old" -> "client"
        errorCode != null -> null
        (coreProto ?: 0) < minCore -> "core"
        else -> null
    }
}

object FrameCodec {
    val json = Json { ignoreUnknownKeys = true; encodeDefaults = true; explicitNulls = false }
    /** 显式控制帧；其余任意带非空 type 字符串的顶层服务端帧都按透明业务推送交给页面。 */
    val CONTROL_TYPES: Set<String> = setOf("hello_ok", "res", "event", "invoke", "invoke.cancel", "error", "ping", "pong", "bye")

    fun decode(text: String): Frame {
        val obj = try {
            json.parseToJsonElement(text) as? JsonObject
        } catch (_: Exception) {
            null
        } ?: return Frame.Unknown(text)
        val type = (obj["type"] as? JsonPrimitive)?.takeIf { it.isString }?.content
        return when (type) {
            "hello_ok" -> Frame.HelloOk(obj.str("core_id") ?: "", obj.long("seq") ?: 0,
                (obj["soul"] as? JsonObject)?.long("typing_ping_ms")?.takeIf { it > 0 } ?: 3000,
                if (obj["status"] == null) null else obj.objs("status").mapNotNull { AgentStatus.of(it) }.associateBy { it.sessionId },
                obj["soul"] as? JsonObject, obj["modules"] as? JsonObject,
                (obj["reset"] as? JsonPrimitive)?.booleanOrNull == true,
                ((obj["voice"] as? JsonObject)?.get("asr_models") as? JsonArray)?.mapNotNull { (it as? JsonObject)?.let { o -> dev.yoli.pam.voice.AsrModel.parse(o) } },
                obj["auth"] as? JsonObject, obj["roster"] as? JsonArray, (obj["naming_asked"] as? JsonPrimitive)?.booleanOrNull,
                (obj["credential_masking"] as? JsonPrimitive)?.booleanOrNull,
                (obj["disk"] as? JsonObject)?.str("level"), obj["client_config"] as? JsonObject,
                ((obj["voice"] as? JsonObject)?.get("server") as? JsonObject)?.let { v -> Frame.VoiceServer(v.bool("available") == true, v.str("reason"), dev.yoli.pam.voice.AsrRoute.CoreModel.of(v.obj("model"))) },
                (obj["voice"] as? JsonObject)?.get("client") as? JsonObject,
                dev.yoli.pam.net.depsOkOf(obj["deps"] as? JsonObject),
                obj["restarting"] is JsonObject,
                obj.long("now_ms"),
                obj.str("epoch")?.takeIf { it.isNotBlank() }, obj.long("proto")?.toInt(), obj.long("started_at"), obj.str("reset_reason"), obj.str("host_id")).also { it.raw = obj }
            "res" -> {
                val id = obj.str("id") ?: return Frame.Unknown(text)
                val ok = obj["ok"]?.jsonPrimitive?.booleanOrNull ?: false
                val result = when (val r = obj["result"]) {
                    null, JsonNull -> null
                    is JsonObject -> r
                    else -> buildJsonObject { put("value", r) }
                }
                Frame.Res(id, ok, result, if (ok) null else parseError(obj["error"]))
            }
            "event" -> Frame.Event(
                obj.str("event") ?: "",
                obj.obj("payload") ?: JsonObject(emptyMap()),
                obj.long("seq"),
                obj.long("ts_ms"),
            )
            "invoke" -> {
                val id = obj.str("id") ?: return Frame.Unknown(text)
                Frame.Invoke(id, obj.str("command") ?: "", obj.obj("params") ?: JsonObject(emptyMap()), obj.long("timeout_ms"))
            }
            "invoke.cancel" -> Frame.InvokeCancel(obj.str("id") ?: return Frame.Unknown(text))
            "error" -> Frame.Error(parseError(obj["error"]) ?: RpcError(obj.str("code") ?: "error", obj.str("message") ?: ""))
            "pong" -> {
                val raw = obj["probe_id"] as? JsonPrimitive
                val id = raw?.takeIf { !it.isString }?.longOrNull?.takeIf { it > 0 && it <= MAX_PROBE_ID }
                Frame.Pong(id)
            }
            "ping" -> Frame.Ping
            "bye" -> Frame.Bye
            else -> if (type != null && type.isNotBlank()) {
                // 协议无关透传：stream.frame / stream.snapshot / voice.* / future.push 等所有非控制顶层帧
                // 原样作为 payload，seq 固定为空（不推进持久游标 lastSeq），由传输桥统一以 {event, payload, seq:0} 交给页面。
                Frame.Event(type, obj, null, null)
            } else Frame.Unknown(text)
        }
    }

    private fun parseError(e: JsonElement?): RpcError? {
        val o = e as? JsonObject ?: return if (e is JsonPrimitive) RpcError("error", e.contentOrNull ?: "") else null
        return RpcError(o.str("code") ?: "error", o.str("message") ?: "", o.obj("model"))
    }

    /** build / route / tz：客户端构建号、这次连上的路线和设备时区（proto/CONTRACT.md「WebSocket 帧」）；为空不带，老 Core 忽略。
     *  pairingToken（扫码加入）：hello 不带 access_token、改带 pairing_token + display_name + device_family，Core 校验后随 hello_ok 签发令牌（CONTRACT「扫码加入」）
     *  epoch：上次 hello_ok 的数据纪元，对不上 Core 回 reset、端全量重拉；proto 总是带 */
    fun hello(accessToken: String, nodeId: String, lastSeq: Long, platform: String = "android", build: String? = null, route: String? = null,
              pairingToken: String? = null, displayName: String? = null, tz: String? = null, epoch: String? = null, bound: String? = null): String =
        buildJsonObject {
            put("type", "hello")
            if (pairingToken != null) {
                put("pairing_token", pairingToken)
                if (!displayName.isNullOrBlank()) put("display_name", displayName)
                put("device_family", "phone")
            } else put("access_token", accessToken)
            put("node_id", nodeId)
            put("platform", platform)
            put("last_seq", lastSeq)
            put("stream_modes", JsonArray(listOf(JsonPrimitive("v2"))))
            put("connection_role", "reader")
            if (!epoch.isNullOrBlank()) put("epoch", epoch)
            if (!bound.isNullOrBlank() && pairingToken == null) put("bound", bound) // 设备加入的那台 Familiar：不是这台 Core 回 wrong_core（4412）；扫码加入是明确加入，不带
            put("proto", Proto.VERSION)
            if (!build.isNullOrBlank()) put("build", build)
            if (!route.isNullOrBlank()) put("route", route)
            if (!tz.isNullOrBlank()) put("tz", tz) // 设备时区：Core 按它判所在地，手机在线时以手机为准（CONTRACT「WebSocket 帧」hello.tz）
        }.toString()

    fun req(id: String, method: String, params: JsonObject): String =
        buildJsonObject {
            put("type", "req")
            put("id", id)
            put("method", method)
            put("params", params)
        }.toString()

    /** probe_id 只在本次连接内有效；非正整数 / 超长值由 Core 按普通 ping 忽略，客户端也只收安全范围内的整数。 */
    private const val MAX_PROBE_ID = 9_007_199_254_740_991L
    fun ping(probeId: Long? = null): String =
        if (probeId == null) """{"type":"ping"}""" else """{"type":"ping","probe_id":$probeId}"""
    fun pong(probeId: Long? = null): String =
        if (probeId == null) """{"type":"pong"}""" else """{"type":"pong","probe_id":$probeId}"""

    /** client.invoke.result 的 params。 */
    fun invokeResultParams(invokeId: String, ok: Boolean, result: JsonObject?, error: RpcError?): JsonObject =
        buildJsonObject {
            put("invoke_id", invokeId)
            put("ok", ok)
            if (ok) put("result", result ?: JsonObject(emptyMap()))
            else put("error", buildJsonObject {
                put("code", error?.code ?: "error")
                put("message", error?.message ?: "")
            })
        }
}

// ---- JsonObject 取值小工具（全 App 共用） ----
fun JsonObject.str(key: String): String? = (this[key] as? JsonPrimitive)?.takeIf { it.isString || it.contentOrNull != null }?.contentOrNull
fun JsonObject.long(key: String): Long? = (this[key] as? JsonPrimitive)?.let { it.longOrNull ?: it.contentOrNull?.toDoubleOrNull()?.toLong() }
fun JsonObject.dbl(key: String): Double? = (this[key] as? JsonPrimitive)?.contentOrNull?.toDoubleOrNull()
fun JsonObject.bool(key: String): Boolean? = (this[key] as? JsonPrimitive)?.let { runCatching { it.boolean }.getOrNull() }
fun JsonObject.obj(key: String): JsonObject? = this[key] as? JsonObject
fun JsonObject.arr(key: String): List<JsonElement> = (this[key] as? kotlinx.serialization.json.JsonArray) ?: emptyList()
fun JsonObject.objs(key: String): List<JsonObject> = arr(key).mapNotNull { it as? JsonObject }
fun JsonElement.asObj(): JsonObject? = this as? JsonObject
fun JsonElement.text(): String = when (this) {
    is JsonPrimitive -> contentOrNull ?: ""
    is JsonObject -> str("text") ?: str("title") ?: str("summary") ?: toString()
    else -> toString()
}
fun jsonOf(vararg pairs: Pair<String, Any?>): JsonObject = buildJsonObject {
    for ((k, v) in pairs) when (v) {
        null -> put(k, JsonNull)
        is String -> put(k, v)
        is Number -> put(k, v)
        is Boolean -> put(k, v)
        is JsonElement -> put(k, v)
        is List<*> -> put(k, kotlinx.serialization.json.JsonArray(v.map { e ->
            when (e) {
                is JsonElement -> e
                is String -> JsonPrimitive(e)
                is Number -> JsonPrimitive(e)
                is Boolean -> JsonPrimitive(e)
                else -> JsonPrimitive(e?.toString())
            }
        }))
        else -> put(k, v.toString())
    }
}
