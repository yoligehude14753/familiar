// 清空对话（chat.clear，docs/design/chat-clear.md，同 web lib/chat.ts）：分界点之后的消息、排最上的「清空前还没办完的事」、
// 往前翻页的游标、审批卡过滤、分隔行位置、顶部撤销行。纯逻辑，单测见 ChatClearTest。
package dev.yoli.pam.ui

object ChatClear {
    /** 「清空前还没办完的事」排最上，其余先后不变 */
    fun keptFirst(msgs: List<ChatMsg>): List<ChatMsg> = if (msgs.none { it.kept }) msgs else msgs.filter { it.kept } + msgs.filterNot { it.kept }

    private fun base(id: String) = id.removeSuffix(":tools")

    /** 清空（本端的返回、任一端的 chat.cleared、重连后拉到的历史）：去掉分界点之前的，本机还在发的、没办完的事留着并排最上 */
    fun apply(msgs: List<ChatMsg>, at: Long, kept: Set<String>): List<ChatMsg> = keptFirst(
        msgs.filter { it.local || (Reactions.epochMs(it.createdAt) ?: 0L) > at || base(it.id) in kept }
            .map { if (base(it.id) in kept) it.copy(cleared = true, kept = true) else it })

    /** 往前翻页的游标：最早一条不是「没办完的事」的 Core 消息（那几条排最上，但时间在分界点之前） */
    fun oldestId(msgs: List<ChatMsg>): String? = msgs.firstOrNull { !it.local && !it.kept }?.id ?: ChatLogic.oldestId(msgs)

    /** 清空后还画不画这张审批卡：等批的照画，清空前已决定的不画；clearedAt 为空（没清空过 / 正在看清空前的）全画 */
    fun showApproval(status: String, createdAt: Long, clearedAt: Long?): Boolean {
        if (clearedAt == null || status == "pending") return true
        val ms = if (createdAt in 1 until 1_000_000_000_000L) createdAt * 1000 else createdAt
        return ms > clearedAt
    }

    /** 分隔行「以上是清空前的对话」画在哪条后面：最后一条后面跟着的不是清空前的那条 */
    fun lastCleared(visible: List<ChatMsg>): String? =
        visible.indices.lastOrNull { visible[it].cleared && visible.getOrNull(it + 1)?.cleared != true }?.let { visible[it].id }

    /** 清空后对话顶部那行「已清空 · 撤销」：还在撤销时间内、没在看清空前的、清空后用户还没发过消息（没办完的事不算）时给 clear_id，否则 null */
    fun undoRow(clearId: String?, undoUntil: Long, wide: Boolean, msgs: List<ChatMsg>, now: Long = System.currentTimeMillis()): String? {
        if (clearId == null || wide || undoUntil <= now) return null
        return if (msgs.any { it.role == "user" && !it.kept }) null else clearId
    }
}
