// 记忆和动态的原生卡片共用间距与字号。列表卡与普通卡的文字起点一致。
package dev.yoli.pam.ui

import androidx.compose.ui.text.TextStyle

object PageCard {
    /** 卡片内边距 */
    val PAD = MuseSpacing.lg
    /** 卡片和设置式列表行排在同一页时（记忆页）用这个内边距：卡片里的字和列表行的字左缘对在一条线上 */
    val PAD_LIST = PAD
    /** 卡片之间的间距 */
    val GAP = MuseSpacing.lg
    /** 卡片标题：最多 2 行 */
    val title: TextStyle get() = MuseType.cardTitle
    /** 卡片上给用户看的那一两句 */
    val body: TextStyle get() = MuseType.body.copy(color = Muse.textSecondary)
    /** 卡片里的小字（来源、日期、进度） */
    val sub: TextStyle get() = MuseType.caption
}
