// join / invite 深链的唯一判定（纯函数，单测 app/src/test/.../GroupLinksTest.kt）。
// 现状（收口前）：MainActivity.handleIntent 里两段各写一遍——`host == "join"` 交给 Graph.join，`host == "invite"` 记成
// PendingTeamInvite；形状判定（scheme ∈ JoinLink.ACCEPTED_SCHEMES + host）也在两处重复。所以判定收在这里，MainActivity 只按结果执行。
//
// ★ 两者的归属不一样（产品口径，2026-12-14 纠正）：
//   * `host == "join"` 是**把设备加入一台 Core 的配对链接**（名册 / claim / 设备令牌，全在 core 模块），**不属于 Group**：
//     无 Group 版必须照样能用 → 两档行为完全一致（JoinLink.deepLinkAction / Graph.join，不吞、不改道）。
//   * `host == "invite"` 才是团队邀请（Group）。无 Group 版（GroupFeature.enabled=false）的统一定义行为：
//       - 不解析载荷（不看 # 后面是什么，残缺也一样）；
//       - 不调用任何邀请 RPC（不写 PendingTeamInvite、不 member.join）；
//       - 不写失败日志、不弹 toast、不写 linkNotice；
//       - 一律打开 NoGroupScreen 固定屏（标题 / 说明 / 返回首页，key：group_disabled_*）。
package dev.yoli.pam.ui

import dev.yoli.pam.net.JoinLink

/** invite 深链落不下去的两种原因（文案：team_invite_incomplete / team_invite_pair_first） */
enum class InviteIssue { Incomplete, PairFirst }

/** 一次 join / invite 深链该做什么 */
sealed interface GroupLink {
    /** 不是 join / invite 深链：交给后面的分支（算力链接等），行为不变 */
    data object NotGroup : GroupLink
    /** 无 Group 版收到团队邀请（host=="invite"）：进 NoGroupScreen，不发 RPC、不提示 */
    data object NoGroup : GroupLink
    /** join（配对链接，与 Group 无关）：照原来那套（已在用 / 该加入 / 链接不对）交给 Graph.join，两档一致 */
    data class Join(val action: JoinLink.DeepLink) : GroupLink
    /** invite：issue == null 表示记成待确认邀请（PendingTeamInvite = link） */
    data class Invite(val link: String?, val issue: InviteIssue?) : GroupLink
}

object GroupLinks {
    /** 深链的 host 里属于团队 / 加入的那两种 */
    val HOSTS: Set<String> = setOf("join", "invite")

    /** 是不是 join / invite 深链：scheme 必须是本档 + 同族 + 历史别名之一（同 JoinLink.ACCEPTED_SCHEMES），host 是 join / invite。 */
    fun isGroupLink(scheme: String?, host: String?): Boolean =
        scheme != null && host != null && host in HOSTS && scheme in JoinLink.ACCEPTED_SCHEMES

    /**
     * 深链 → 动作。判据顺序：先认形状（不是 join / invite 就是 NotGroup，别的链接一点不受影响）；
     * join 一律走原来的配对分支（**不看构建期开关**）；invite 才看开关：关掉回 NoGroup（连载荷都不解析）。
     * @param fragment uri 的 `#…` 段（invite 必须有载荷才算完整邀请）
     */
    fun resolve(
        scheme: String?,
        host: String?,
        hasSession: Boolean,
        removed: Boolean,
        link: String?,
        fragment: String?,
        enabled: Boolean = GroupFeature.enabled,
    ): GroupLink {
        if (!isGroupLink(scheme, host)) return GroupLink.NotGroup
        return when (host) {
            // 配对链接：无 Group 版照样能加入设备（不能吞、不能改道）
            "join" -> GroupLink.Join(JoinLink.deepLinkAction(hasSession, removed, link))
            // 团队邀请：无 Group 版只有这一条变 NoGroup
            else -> if (!enabled) GroupLink.NoGroup else GroupLink.Invite(
                    link = link.takeIf { !fragment.isNullOrBlank() },
                    issue = when {
                        link == null || fragment.isNullOrBlank() -> InviteIssue.Incomplete
                        !hasSession || removed -> InviteIssue.PairFirst
                        else -> null
                    },
                )
        }
    }
}
