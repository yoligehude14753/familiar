package dev.yoli.pam.ui

import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.jsonOf
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

/** 卡「⋯」菜单里的一项（Core card_menu 声明，docs/design/unified-card-shell.md §2.2）：文字、危险色、确认框文案、点了要调的现有 RPC 都来自 Core，端上不再自己判断「能不能删 / 有没有不再提醒」 */
data class CardMenuItem(
    val id: String, val label: String, val method: String, val params: JsonObject,
    val danger: Boolean = false, val done: Boolean = false,
    val confirmTitle: String? = null, val confirmBody: String? = null,
) {
    val hasConfirm get() = confirmTitle != null || confirmBody != null
    /** 删除的是整条消息（没带 presentation_id）：确认框里再问一次 Core「还有什么在做」 */
    val deletesWholeMessage get() = method == "messages.delete" && params["presentation_id"] == null
}

/** 菜单项的纯逻辑：解析 Core 的 `menu`、`call` 白名单、旧 Core（没有 menu 字段）的回退、点击的发法。无 Android 依赖，单测直接跑。 */
object CardMenuLogic {
    /** 固定词表；copy / details 预留，Core 现在不发，发了也先不画（没有对应的端上实现） */
    val IDS = setOf("delete", "mute")

    /** `call.method` 白名单：只允许已有的这四个，Core 误给别的方法端上不调（同 core card_menu.CALLS） */
    val CALLS = setOf("approvals.delete", "proactive.card.act", "proactive.mute", "messages.delete")

    /** Core 给的 `menu`：没有这个字段（老 Core）或形状不对 = null，调用方回退到旧规则；是数组（哪怕空）= 以 Core 为准，不再回退 */
    fun parse(e: JsonElement?): List<CardMenuItem>? {
        val a = e as? JsonArray ?: return null
        return a.mapNotNull { x -> (x as? JsonObject)?.let(::item) }
    }

    private fun item(o: JsonObject): CardMenuItem? {
        val id = (o["id"] as? JsonPrimitive)?.takeIf { it.isString }?.content ?: return null
        if (id !in IDS) return null
        val label = (o["label"] as? JsonPrimitive)?.takeIf { it.isString }?.content?.trim()?.takeIf { it.isNotEmpty() } ?: return null
        val call = o["call"] as? JsonObject ?: return null
        val method = (call["method"] as? JsonPrimitive)?.takeIf { it.isString }?.content ?: return null
        if (method !in CALLS) return null
        val params = call["params"] as? JsonObject ?: JsonObject(emptyMap())
        val confirm = o["confirm"] as? JsonObject
        fun s(k: String) = (confirm?.get(k) as? JsonPrimitive)?.takeIf { it.isString }?.content?.takeIf { it.isNotBlank() }
        return CardMenuItem(id, label, method, params, danger = (o["danger"] as? JsonPrimitive)?.content == "true",
            done = (o["done"] as? JsonPrimitive)?.content == "true", confirmTitle = s("title"), confirmBody = s("body"))
    }

    /** 点之前再校一遍白名单（构造出来的项也不放过） */
    fun allowed(i: CardMenuItem): Boolean = i.id in IDS && i.method in CALLS

    /** 有 Core 声明就用 Core 的（过一遍白名单）；没有（老 Core）才用 fallback 现算的旧规则 */
    fun resolve(declared: List<CardMenuItem>?, fallback: () -> List<CardMenuItem>): List<CardMenuItem> =
        (declared ?: fallback()).filter(::allowed)

    /** 旧 Core 的回退文字：端上自己的界面文案（有 Core 声明时一个字也不用） */
    data class FallbackText(val delete: String, val mute: String, val cardTitle: String, val cardBody: String, val msgTitle: String, val msgBody: String)

    /** 聊天里一张 presentations 卡：旧规则 = canDeleteCard（删这一张）+ muteOnCard（label.mute，proactive.mute 记这条消息） */
    fun fallbackCard(hostId: String, pid: String?, canDeleteCard: Boolean, muteLabel: String?, muteDone: Boolean, t: FallbackText): List<CardMenuItem> = buildList {
        if (muteLabel != null) add(CardMenuItem("mute", muteLabel, "proactive.mute", jsonOf("message_id" to hostId), done = muteDone))
        if (canDeleteCard && pid != null) add(CardMenuItem("delete", t.delete, "messages.delete", jsonOf("message_id" to hostId, "presentation_id" to pid), danger = true, confirmTitle = t.cardTitle, confirmBody = t.cardBody))
    }

    /** 审批卡（付款 / 定时任务确认 / 危险命令…）：旧规则 = 已结束的才能删（canDeleteApproval）；待批的没有任何项 */
    fun fallbackApproval(approvalId: String, status: String, t: FallbackText): List<CardMenuItem> =
        if (status == "pending") emptyList()
        else listOf(CardMenuItem("delete", t.delete, "approvals.delete", jsonOf("approval_id" to approvalId), danger = true, confirmTitle = t.cardTitle, confirmBody = t.cardBody))

    /** 发现 / 目标页列表里的一条：旧 Core 只给 item.mute{label}（旧的「不再提醒」按钮），回退成菜单里这一项；旧 Core 没有「删除」 */
    fun fallbackItem(itemId: String, muteLabel: String?): List<CardMenuItem> =
        if (muteLabel == null) emptyList() else listOf(CardMenuItem("mute", muteLabel, "proactive.card.act", jsonOf("item_id" to itemId, "action" to "mute")))

    /** 点了以后：线路断了 / 没等到回包补发一次（同 bb129a6db sendMuteMessage；Core 对同一条再点是幂等的），别的错原样抛出 */
    suspend fun <T> send(request: suspend () -> T): T = try {
        request()
    } catch (e: RpcException) {
        if (e.code != "disconnected" && e.code != "timeout") throw e
        request()
    }

    /** 失败一句话用哪条文案 */
    fun errorRes(method: String, code: String?): Int = when (method) {
        "approvals.delete" -> ChatLogic.approvalDeleteError(code)
        "messages.delete" -> ChatLogic.deleteError(code)
        else -> DiscoveryLogic.errorRes(code)
    }

    /** 删除类的调用回 not_found = Core 说它已经不在了：本地也拿掉（这是 Core 的事实，不是先收起） */
    fun goneOnNotFound(i: CardMenuItem, code: String?): Boolean = code == "not_found" && i.id == "delete" && i.method != "proactive.card.act"

}
