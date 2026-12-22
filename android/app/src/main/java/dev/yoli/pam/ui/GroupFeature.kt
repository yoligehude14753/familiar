// 团队功能（Group）的单点分叉：构建期开关 BuildConfig.GROUP_ENABLED ← Gradle 属性 -PpamGroup（默认 true）。
// 这里只有编译期常量与纯函数，没有运行期配置读取：
//   GroupFeature.enabled —— 设置行、设置子页路由、邀请覆盖页、深链行为都只读它；
//   GroupFeature.entries —— 设置/导航里挂的团队入口 key（关掉时为空表：单测能直接查的证据）；
//   GroupFeature.page    —— 设置子页 key → 画哪一屏（关掉时团队页不挂，落 NoGroupScreen 固定屏）；
//   NO_GROUP_PAGE        —— 关掉时团队邀请深链（invite）与残留下的团队路由打开的那一屏。
// 范围（与其它端的变体契约一致）：团队、项目、迭代、检视屏幕与入口（ui/TeamProjects.kt 那几个页面 + 设置里那一行）；
// 聊天、记忆、设置其余项、引导 onboarding、以及**设备配对**（`<scheme>://join#…`，属 core 模块、不是 Group）都不受影响。
// 物理裁剪：TeamProjects.kt 的页面类仍参与编译（SettingsPage 的分支引用它，R8 只删「没人引用」的代码），
// 所以无 Group 包里这些类还在、入口与路由不可达；要连类一起裁掉得按渠道加 sourceSet 排除（新 variant 维度），本轮不做。
package dev.yoli.pam.ui

/** 无 Group 版打开的那一屏（设置覆盖页 key；团队邀请深链也落到它） */
internal const val NO_GROUP_PAGE = "no-group"

/** 设置子页路由的三种落点：团队页 / 无 Group 固定屏 / 与团队无关（走原来那套） */
enum class GroupPage { Team, NoGroup, NotGroup }

object GroupFeature {
    /** 构建期常量：`-PpamGroup=false` → false。不要改成运行期读配置（变体契约要求构建期定死）。 */
    val enabled: Boolean = dev.yoli.pam.BuildConfig.GROUP_ENABLED

    /** 挂出来的团队入口（设置根页的行 / 邀请覆盖页）。关掉时一条都没有。 */
    fun entries(enabled: Boolean = GroupFeature.enabled): List<String> =
        if (enabled) listOf(TEAM_PROJECTS_PAGE) else emptyList()

    /** 设置子页该画哪一屏：团队页只在开着的档里挂；关着的档不许进 TeamProjectsPage。 */
    fun page(key: String, enabled: Boolean = GroupFeature.enabled): GroupPage = when {
        key == NO_GROUP_PAGE -> GroupPage.NoGroup
        key == TEAM_PROJECTS_PAGE -> if (enabled) GroupPage.Team else GroupPage.NoGroup
        else -> GroupPage.NotGroup
    }
}
