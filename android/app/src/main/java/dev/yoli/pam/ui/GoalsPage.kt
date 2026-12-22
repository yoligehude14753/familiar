// 目标页的页面层级：一级页 / 二级分栏页（追踪、目标、主动发现……）/ 详情（定时任务的运行记录）。返回只作用于最上面那一层。纯 Kotlin，单测：GoalsPageTest。
package dev.yoli.pam.ui

sealed class GoalsPage {
    data object Home : GoalsPage()
    data class Section(val view: String) : GoalsPage()
    /** 详情盖在 [under] 上面；返回由详情自己收起，底下那一页不处理。 */
    data class Detail(val under: GoalsPage) : GoalsPage()

    /** 返回键交给目标页自己处理（收起二级页）；在一级页交还给外层，详情开着时交给详情。 */
    val pageHandlesBack: Boolean get() = this is Section

    /** 按一次返回之后在哪一页。 */
    fun back(): GoalsPage = when (this) {
        Home -> Home
        is Section -> Home
        is Detail -> under
    }

    companion object {
        fun of(view: String?, detailOpen: Boolean): GoalsPage {
            val base = view?.let { Section(it) } ?: Home
            return if (detailOpen) Detail(base) else base
        }
    }
}
