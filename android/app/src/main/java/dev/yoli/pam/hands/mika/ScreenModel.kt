// 出处：Mika core/src/main/kotlin/com/wangzan101/mika/core/uistate/ScreenPort.kt（Apache-2.0，commit 7172c91311b2b9142bc395b0f2af4571f4c39c51）
// 摘 normalize、UiElement、UiStates、ScreenSnapshot。改动：ScreenSnapshot 去掉网页（WebInfo）与虚拟屏挪回（OpenedElsewhere）字段，
// 加 hash（ScreenReader 的界面指纹，循环检测与动作效果用）；UiElement 去掉网页快捷键 keyShortcuts。
package dev.yoli.pam.hands.mika

import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

/** 与 tap 的换算互逆:n = round(p*999/(size-1)),夹在 0–999。 */
fun normalize(p: Int, size: Int): Int {
    if (size <= 1) return 0
    return min(999, max(0, (p * 999.0 / (size - 1)).roundToInt()))
}

/** normalize 的逆:0–999 换回像素。 */
fun denormalize(n: Int, size: Int): Int {
    if (size <= 1) return 0
    return (n.coerceIn(0, 999) * (size - 1) / 999.0).roundToInt()
}

/**
 * 屏幕上的一个元素。ref 形如 "@e3";center 为像素(端口内部用,交给模型前换成 0–999);bounds 为 [l,t,r,b],已归一到 0–999。
 * [hint]:输入框里显示的是提示语/预置词(name 就是它),不是已经输入的内容。
 * [focused]:有输入焦点(回车、空格作用在它上面)。
 * [secret]:密码框(或 hint / resourceId 像密码、验证码、卡号)。
 * [placeholder]:输入框自己的提示语;没有为 null。
 * [states]:控件此刻为真的状态([UiStates] 里的名字)。
 */
data class UiElement(
    val ref: String,
    val role: String,
    val name: String,
    val centerX: Int,
    val centerY: Int,
    val bounds: List<Int>,
    val resourceId: String?,
    val clickable: Boolean,
    val editable: Boolean,
    val scrollable: Boolean,
    val hint: Boolean = false,
    val focused: Boolean = false,
    val secret: Boolean = false,
    val placeholder: String? = null,
    val searchField: Boolean = false,
    val states: Set<String> = emptySet(),
) {
    /** 无名字且不可交互的节点对模型没有信息量。 */
    val meaningful: Boolean get() = name.isNotBlank() || clickable || editable || scrollable
}

/** 控件状态的名字。 */
object UiStates {
    const val CHECKED = "checked"
    const val SELECTED = "selected"
    const val DISABLED = "disabled"
}

/**
 * 一次读屏。[packageName] 最上面的应用窗口所在包;[hasWindow] 屏上有 App 窗口;[passwordField] 屏上有密码框;
 * [hash] 覆盖所有可见节点的文字、类型、位置与状态,判断界面变没变。
 * [emptyScreen] 在后台的副屏上做、屏上还没有任何 App 窗口(还没打开过 App,或刚打开窗口还没出来):空屏,不是读不全。
 */
/** 按节点滚（ACTION_SCROLL_FORWARD / BACKWARD）会不会滚错方向。纯 Kotlin。 */
object ScrollAxis {
    private val HORIZONTAL_CLASSES = listOf("ViewPager", "HorizontalScrollView", "TabLayout", "Gallery")

    /**
     * 想往 [direction]（up / down / left / right）滚时，这个可滚动控件能不能按节点滚：
     * 控件报了方向（[vertical] / [horizontal]）就照它报的；没报的看类名，横向翻页的控件（ViewPager、横向滚动条、标签栏）不接上下滚。
     * 不能时调用方改用手指滑，滑动的方向不会错。
     */
    fun fits(direction: String, vertical: Boolean, horizontal: Boolean, className: String?): Boolean {
        val wantVertical = direction == "up" || direction == "down"
        if (vertical || horizontal) return if (wantVertical) vertical else horizontal
        val pager = className != null && HORIZONTAL_CLASSES.any { className.contains(it) }
        return if (wantVertical) !pager else true
    }
}

data class ScreenSnapshot(
    val snapshotId: String,
    val packageName: String?,
    val elements: List<UiElement>,
    val width: Int,
    val height: Int,
    val hasWindow: Boolean = true,
    val windows: List<UiWindowTree> = emptyList(),
    val passwordField: Boolean = false,
    val hash: Long = 0L,
    val emptyScreen: Boolean = false,
) {
    fun element(ref: String): UiElement? = elements.firstOrNull { it.ref == ref }
}

