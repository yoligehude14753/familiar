// 首次打开引导的状态（docs/design/first-run-guide.md §3，v2 起 3 步）：状态存在 Core，跨端一致、换设备不重复问。
// 契约只给两个方法 + 一个投影，所以「答完一步立刻落状态」走 onboarding.state 的 step 参数（写读合一，回包仍是整份投影）：
//   onboarding.state {version:2}             → {version:2, answered:[…], completed, completed_at}（四键，一条不多）
//   onboarding.state {version:2, step:"…"}   → 把这一步记进 answered，回包同上
//   onboarding.complete {version:2}          → 记 completed=true（不删 answered）
//   onboarding.reopen {version:2}            → completed 置回 false、completed_at 清掉、answered 原样保留（设置里「重新看一遍」）
//   onboarding.updated 事件                   → 另一台设备答完 / 完成，payload 就是整份投影（也认 {state:{…}} 这种包一层）
// v2（CONTRACT-1plusn §3.2）：VERSION = 2，STEPS = ("data_sources", "goals", "chat")，严格 3 步（没有 feed / naming / connect / model / permissions / try）；
// answered 里只会出现 data_sources / goals —— chat 是最后一步，走完直接 onboarding.complete，不写 answered。
// 老用户迁移（v1 已有 completed_at 或已有历史聊天）由 Core 侧判成 completed=true，端上只认回包。
// 旧 Core / 还没装 onboarding 模块的 Core：state() 抛 RpcException（unknown_method 之类），调用方 [dev.yoli.pam.ui.FirstRunGuide]
// 按「不认识」处理——不出引导，也不写设备本地真相（本地只做缓存，Core 是真相，§7）。
// 与既有 Net/API 类同一种写法：薄薄一层 request + 纯数据解析，不新造调用栈。
package dev.yoli.pam.net

import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.str
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.filter
import kotlinx.coroutines.flow.mapNotNull
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

/** onboarding.state / onboarding.updated 的投影（version 2）。answered 是「答过哪几步」，completed 之后 answered 保留 */
data class OnboardingState(
    val answered: List<String> = emptyList(),
    val completed: Boolean = false,
    val completedAt: String? = null,
    /** 回包里的 version：Core 还是 v1 时这里是 1，端上必须静默不挂导览（lead 裁决 §7.3） */
    val version: Int = VERSION,
) {
    fun isAnswered(step: String): Boolean = step in answered

    companion object {
        /** 投影版本：不兼容地改字段时 +1（和 Web lib/onboarding.ts 的 STATE_VERSION 同一个号，跨端必须一致） */
        const val VERSION = 2

        /** 严格 3 步（CONTRACT-1plusn §3.2）。别的端将来加的步名留着不动，端上只按这三个判定 */
        val KNOWN = listOf("data_sources", "goals", "chat")

        /** 会写进 answered 的两步：chat 不写（回包四键语义不变） */
        val ANSWERED = listOf("data_sources", "goals")

        fun of(o: JsonObject): OnboardingState = OnboardingState(
            answered = (o["answered"] as? kotlinx.serialization.json.JsonArray).orEmpty()
                .mapNotNull { (it as? JsonPrimitive)?.takeIf { p -> p.isString }?.content?.takeIf(String::isNotBlank) },
            completed = o.bool("completed") == true,
            completedAt = o.str("completed_at")?.takeIf(String::isNotBlank),
            version = (o["version"] as? JsonPrimitive)?.content?.toIntOrNull() ?: VERSION,
        )

        /** 事件 payload：整份投影，或 {state:{…}} / {onboarding:{…}} 包一层 */
        fun fromEvent(payload: JsonObject): OnboardingState? {
            val inner = payload.obj("state") ?: payload.obj("onboarding")
            val o = inner ?: payload
            return if (inner != null || "answered" in o || "completed" in o) of(o) else null
        }
    }
}

/**
 * 首次打开引导的 RPC（两个方法 + 一个事件）。只做网络这一层，判定表在 ui/FirstRunGuide.kt 的 [dev.yoli.pam.ui.Guide]。
 * 一句话：state() 读、answered(step) 写一格、complete() 收尾、updates() 订阅别的端的进度。
 */
class OnboardingApi(private val client: CoreClient) {
    /** 读投影：没答过任何一屏、没完成时是 answered=[]、completed=false */
    suspend fun state(): OnboardingState =
        OnboardingState.of(client.request(STATE, jsonOf("version" to OnboardingState.VERSION)))

    /** 这一步答完了：立刻落状态（§3 规则 2），不等最后一步。回包是落完之后的整份投影 */
    suspend fun answered(step: String): OnboardingState =
        OnboardingState.of(client.request(STATE, jsonOf("version" to OnboardingState.VERSION, "step" to step)))

    /**
     * 完成引导（第 3 步走完、点了「跳过」、或按返回键 / 手势退出）：completed=true，answered 不动（§3 规则 4）。
     * 回包可能只带 completed（老 Core 只回一句 ok），所以返回 Boolean，本地按「收到就收」处理。
     */
    suspend fun complete(): Boolean {
        val r: JsonElement = client.request(COMPLETE, jsonOf("version" to OnboardingState.VERSION))
        val o = r as? JsonObject ?: return true
        return o.bool("completed") ?: true
    }

    /**
     * 设置里点「重新看一遍引导」（§3 规则 3）：Core 把 completed 置回 false、completed_at 清掉、**answered 原样保留**，
     * 并发一次 onboarding.updated(change="reopened")。就是 onboarding.complete 的反向语义。
     * **有副作用**，不进 [CoreClient.resendSafe] 的白名单（换路补发就是重复写）；回包是整份投影。
     * 旧 Core 没有这个方法 → 抛 RpcException(unknown_method)，调用方按 [dev.yoli.pam.ui.Guide.quiet] 走本地降级。
     */
    suspend fun reopen(): OnboardingState =
        OnboardingState.of(client.request(REOPEN, jsonOf("version" to OnboardingState.VERSION)))

    /** onboarding.updated：另一台设备答完 / 完成（§3 规则 5，以 completed_at 最早的为准，端上收到就自行收起） */
    fun updates(): Flow<OnboardingState> = client.events
        .filter { it.event == UPDATED }
        .mapNotNull { e -> OnboardingState.fromEvent(e.payload) }

    companion object {
        const val STATE = "onboarding.state"
        const val COMPLETE = "onboarding.complete"
        const val REOPEN = "onboarding.reopen"
        const val UPDATED = "onboarding.updated"
    }
}
