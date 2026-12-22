package dev.yoli.pam.node

/**
 * 「要不要把用户送去某个系统设置页」的唯一规则（纯逻辑）。所有权限引导（无障碍、通知使用权、使用情况、电池白名单、无线调试……）跳设置页之前都先问它：
 * 1. 已经开着 → 不跳（只刷新状态）；
 * 2. 能由 Familiar 直接办（持有 WRITE_SECURE_SETTINGS 可自己写无障碍 / 开发者选项 / 无线调试；shell 通道在线可 pm grant / appops）→ 直接办，办不成再跳；
 * 3. 办不了才跳，而且跳到真正缺的那一页。
 * 背景：2026-11-19 配对引导不看手机状态就把用户送去 Wi‑Fi 页（见 hands/shell/PairPlan.kt）；同类入口一律走这条规则，由 SettingsJumpTest 和各入口的接线测试守住。
 */
object SettingsJump {
    enum class Act { AlreadyOn, Direct, Jump }

    fun decide(alreadyOn: Boolean, canDoItself: Boolean): Act = when {
        alreadyOn -> Act.AlreadyOn
        canDoItself -> Act.Direct
        else -> Act.Jump
    }
}
