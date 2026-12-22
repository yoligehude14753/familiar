// 设计令牌：圆角、间距、阴影统一定义
// 数值与 web styles.css 和 DESIGN_SYSTEM.md 保持一致
package dev.yoli.pam.ui

import androidx.compose.ui.unit.dp

object MuseRadius {
    val r8 = 8.dp
    val r12 = 12.dp
    val r16 = 16.dp
    val r20 = 20.dp
    val r22 = 22.dp
    val r24 = 24.dp
    val r32 = 32.dp
    val pill = 999.dp
}

object MuseSpacing {
    /** 基础单位 4dp */
    val base = 4.dp

    /** 常用间距 */
    val xs = 4.dp      // base × 1
    val sm = 8.dp      // base × 2
    val md = 12.dp     // base × 3
    val lg = 16.dp     // base × 4
    val xl = 20.dp     // base × 5
    val xxl = 24.dp    // base × 6
}

object MuseDuration {
    /** 标准动效时长 */
    const val standard = 120
    const val fast = 150
    const val slow = 420
}
