// 节点命令的公共结构（照 Muse device_commands，muse-android 逆向 §1.1–1.3）：每个领域一个 CommandModule，声明 specs 并执行。
// 用法：在 NodeExecutor.modules 里加一个 CommandModule；spec.hitl 给出三档组（NodePolicy.Group），默认始终允许（对外发出类 NodePolicy.Group.OUTWARD 也是：Core 发送前已经问过，手机不问第二遍）；
// spec.permissions 是 Muse 的 permission tag（contacts / sms / photos …），有 hitl 或 permissions 的命令 timeout 120 s，否则 10 s。
package dev.yoli.pam.node

import android.content.Context
import dev.yoli.pam.AppLock
import dev.yoli.pam.R
import dev.yoli.pam.SystemGrantPolicy
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.service.Notifier
import dev.yoli.pam.tr
import dev.yoli.pam.ui.SysPerms
import kotlinx.serialization.json.JsonObject
import java.util.concurrent.ConcurrentHashMap

/** 一个参数：type 是 JSON Schema 类型（string / integer / number / boolean / array / object） */
data class Arg(val type: String, val description: String)

fun str(d: String) = Arg("string", d)
fun int(d: String) = Arg("integer", d)
fun num(d: String) = Arg("number", d)
fun bool(d: String) = Arg("boolean", d)
fun arr(d: String) = Arg("array", d)

data class CommandSpec(
    val name: String,
    val description: String,
    val required: Map<String, Arg> = emptyMap(),
    val optional: Map<String, Arg> = emptyMap(),
    /** Muse permission tag：contacts、calendar、sms、sms_send、call_log、photos、location、location_always、notifications、health */
    val permissions: List<String> = emptyList(),
    /** 三档组；null = 不进三档（Muse：location、alarm、reminder、message.draft、battery 等） */
    val hitl: NodePolicy.Group? = null,
    /** 只在本 App 是系统默认助手时上报（Muse message.send） */
    val defaultAssistantOnly: Boolean = false,
    /** 长任务（phone.task 最长跑 30 分钟）自己给总时限；null 按上面的 120 s / 10 s */
    val timeoutOverrideMs: Long? = null,
    /** 有对外副作用、断线也要跑完并在重连后补交结果的命令：CoreClient 放在连接之外跑；上报 durable=true，Core 据此等手机重连（S12-F1）。名单只此一处 */
    val durable: Boolean = false,
) {
    val timeoutMs: Long get() = timeoutOverrideMs ?: if (permissions.isNotEmpty() || hitl != null) 120_000 else 10_000

    fun toJson(): JsonObject {
        fun props(m: Map<String, Arg>) = m.mapValues { (_, a) -> jsonOf("type" to a.type, "description" to a.description) }
        return jsonOf(
            "name" to name,
            "description" to description,
            "params_schema" to jsonOf(
                "type" to "object",
                "properties" to JsonObject(props(required) + props(optional)),
                "required" to required.keys.toList(),
            ),
            "timeout_ms" to timeoutMs,
            "permission_required" to permissions,
            "supports_background_execution" to true,
        ).let { if (durable) JsonObject(it + ("durable" to kotlinx.serialization.json.JsonPrimitive(true))) else it }
    }
}

/** 执行时能用到的东西。need() 缺系统权限时：受限模式第一次用到时问一次（PermGuide.askOnce：前台弹系统框，不在前台发授权通知），
 *  问过以后只回 permission_denied、让用户去 设置 › 权限 开；无限制模式照旧直接回 permission_denied（权限由首启引导和 shell 开齐） */
class NodeCtx(
    val ctx: Context,
    val notifier: Notifier,
    val isForeground: () -> Boolean,
    private val perms: PermissionBroker,
    private val remaining: suspend () -> Long,
) {
    private val askLedger by lazy { PermissionAsks.ledger(ctx) }
    /** 正在问的项：同一项的另一条并发命令不再排第二个框 */
    private val asking: MutableSet<String> = ConcurrentHashMap.newKeySet()

    /** item：权限页系统授权那一行的 key（SysPerms：contacts、calendar、sms、call_log、photos、location、location_always、notifications_access、health） */
    suspend fun need(list: List<String>, label: String, item: String, anyOf: Boolean = false) {
        if (list.isEmpty()) return
        fun satisfied() = if (anyOf) list.any(perms::granted) else list.all(perms::granted)
        if (satisfied()) return
        fun denied(text: Int): Nothing = throw RpcException("permission_denied", tr(text, label))
        if (SystemGrantPolicy.appMayChangeSystemGrants) denied(R.string.perm_denied_fmt)
        val reply = askOnce(item, label, list, anyOf) ?: denied(R.string.perm_ask_waiting_fmt)
        if (satisfied()) return
        when (reply) {
            PermGuide.Reply.NotificationSent -> denied(R.string.perm_ask_sent_fmt)
            PermGuide.Reply.AwaitingAnswer -> denied(R.string.perm_ask_waiting_fmt)
            PermGuide.Reply.Proceed, PermGuide.Reply.Denied -> denied(R.string.perm_denied_fmt)
        }
    }

    /** 受限模式下按需问一次（PermissionAsks.askOnDemand）；null = 同一项正在被另一条命令问 */
    suspend fun askOnce(item: String, label: String, list: List<String>, anyOf: Boolean): PermGuide.Reply? {
        if (!asking.add(item)) return null
        return try {
            PermissionAsks.askOnDemand(ctx, askLedger, perms, notifier, item, label, list, anyOf, remaining)
        } finally { asking.remove(item) }
    }

    suspend fun remainingMs(): Long = remaining()

    fun granted(p: String) = perms.granted(p)
}

interface CommandModule {
    val specs: List<CommandSpec>
    /** 只会收到自己 specs 里的命令名；参数错抛 RpcException("invalid_params", …)，结果给模型看 */
    suspend fun run(command: String, p: JsonObject, x: NodeCtx): JsonObject
}

fun invalid(msg: String): Nothing = throw RpcException("invalid_params", msg, msg)
fun fail(code: String, msg: String): Nothing = throw RpcException(code, msg, msg)
