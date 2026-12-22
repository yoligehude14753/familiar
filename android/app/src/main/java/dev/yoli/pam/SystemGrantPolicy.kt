// 系统授权由谁来开：只由无限制模式开关决定（Core 下发的 client_config.edition.unrestricted，ClientConfig 缓存在本机，没连过 Core 时按关）。
// 默认（正式版行为，下称受限模式）只由用户在系统界面里开：Familiar 不自授 WRITE_SECURE_SETTINGS、不经 shell 助手替开、不在启动或恢复时补回。
// 系统授权框不成批弹：首次打开只要通知和后台运行，其余每项在第一次用到时问一次，之后不再主动问（node/PermGuide.kt）。
// 无限制模式（原日常版）保留这些自动流程，引导文案换成「Familiar 替你开」那一套（res 里同键加 _unrestricted 后缀）。
// 清单里始终声明 WRITE_SECURE_SETTINGS（development 级，用户不在电脑上授予就拿不到），用不用由这里决定。
// 单测里直接改 userOnlySystemGrants 固定一种行为，测完设回 null（回到读开关）。
package dev.yoli.pam

import dev.yoli.pam.net.ClientConfig

object SystemGrantPolicy {
    @Volatile
    private var fixedForTest: Boolean? = null

    var userOnlySystemGrants: Boolean
        get() = fixedForTest ?: !ClientConfig.unrestricted()
        set(value) { fixedForTest = value }

    val appMayChangeSystemGrants: Boolean get() = !userOnlySystemGrants

    /** 测试用：不再固定，回到读无限制模式开关 */
    fun resetForTest() { fixedForTest = null }

    private val unrestrictedText: Map<Int, Int> = mapOf(
        R.string.pg_title to R.string.pg_title_unrestricted,
        R.string.pg_body to R.string.pg_body_unrestricted,
        R.string.pg_body_after_prompts to R.string.pg_body_after_prompts_unrestricted,
        R.string.pg_why_phone_shell to R.string.pg_why_phone_shell_unrestricted,
        R.string.pg1_tip to R.string.pg1_tip_unrestricted,
        R.string.pg1_step_wireless to R.string.pg1_step_wireless_unrestricted,
        R.string.pair_why_dev_off to R.string.pair_why_dev_off_unrestricted,
        R.string.pair_why_wifi_radio_off to R.string.pair_why_wifi_radio_off_unrestricted,
        R.string.pair_why_wifi_not_connected to R.string.pair_why_wifi_not_connected_unrestricted,
        R.string.pair_why_wireless_no_perm to R.string.pair_why_wireless_no_perm_unrestricted,
        R.string.pcl_title to R.string.pcl_title_unrestricted,
        R.string.pcl_runtime to R.string.pcl_runtime_unrestricted,
        R.string.pcl_how_runtime to R.string.pcl_how_runtime_unrestricted,
        R.string.pg1_auto_body to R.string.pg1_auto_body_unrestricted,
        R.string.pg1_unlock_auto to R.string.pg1_unlock_auto_unrestricted,
    )

    /** 授权引导文案：无限制模式下换成「Familiar 替你开」的同键文案，其余原样 */
    fun grantText(stringId: Int): Int = if (appMayChangeSystemGrants) unrestrictedText[stringId] ?: stringId else stringId

    /** 单测核对两种语言资源齐全用 */
    val unrestrictedTextIds: Map<Int, Int> get() = unrestrictedText
}
