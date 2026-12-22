// 顶部栏右侧「页面 ⋯」插槽（A:shell SH-06 / §6.2）：各 Screen 用 PageMenu(items) 往当前 tab 注册菜单项，MainScaffold 把它交给 TopBar。
// 当前 tab 没注册任何项时不显示 ⋯。项类型：action（可红字）、toggle（勾选）、radio（单选组，带组标题）、divider。
// 用法：在 Screen 里调用 PageMenu(listOf(PageMenuItem.Toggle(...), ...))；离开组合时自动清掉。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.asPaddingValues
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.compositionLocalOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.unit.dp

sealed interface PageMenuItem {
    data class Action(val label: String, val danger: Boolean = false, val onSelect: () -> Unit) : PageMenuItem
    data class Toggle(val label: String, val checked: Boolean, val onChange: (Boolean) -> Unit) : PageMenuItem
    /** 同一 group 的相邻 radio 项是一组；组的第一项上方画组标题 group */
    data class Radio(val group: String, val label: String, val checked: Boolean, val onSelect: () -> Unit) : PageMenuItem
    data object Divider : PageMenuItem
}

/** 一次 PageMenu 调用的注册实例。items 可观察，只在看得见的内容（类型、文字、勾选）变了才换，lambda 每次重组都新建也不会让顶栏跟着重组；
 *  latest 每次重组都更新，点击时按位置从它取回调，保证用的是最新的 lambda */
class PageMenuHolder {
    var items by mutableStateOf<List<PageMenuItem>>(emptyList())
    var latest: List<PageMenuItem> = emptyList()
    fun update(next: List<PageMenuItem>) { latest = next; if (sig(next) != sig(items)) items = next }
    private fun sig(l: List<PageMenuItem>) = l.map { when (it) {
        is PageMenuItem.Action -> "a|${it.label}|${it.danger}"
        is PageMenuItem.Toggle -> "t|${it.label}|${it.checked}"
        is PageMenuItem.Radio -> "r|${it.group}|${it.label}|${it.checked}"
        PageMenuItem.Divider -> "-"
    } }
}

/** 注册入口：MainScaffold 按 tab 提供；detach 只在 map 里还是自己时才清（tab 来回切换时旧实例晚 dispose 不会删掉新实例的项） */
class PageMenuReg(val attach: (PageMenuHolder) -> Unit, val detach: (PageMenuHolder) -> Unit)
val LocalPageMenu = compositionLocalOf { PageMenuReg({}, {}) }

/** 在 Screen 里调用：每次重组更新菜单项（勾选状态跟着变），离开组合时清掉自己那份 */
@Composable
fun PageMenu(items: List<PageMenuItem>) {
    val reg = LocalPageMenu.current
    val h = remember { PageMenuHolder() }
    SideEffect { h.update(items) }
    DisposableEffect(reg) { reg.attach(h); onDispose { reg.detach(h) } }
}

/** 顶部栏右侧圆钮 + 弹出菜单；items 为空时调用方不渲染 */
@Composable
internal fun PageMenuButton(menu: PageMenuHolder) {
    val items = menu.items
    fun <T : PageMenuItem> now(i: Int, shown: T): T = (menu.latest.getOrNull(i) as? T)?.takeIf { it::class == shown::class } ?: shown
    var open by remember(menu) { mutableStateOf(false) }
    // 留出顶栏按钮和底部间距，短屏上的长菜单由 DropdownMenu 自带的滚动容器承接。
    val insets = WindowInsets.safeDrawing.asPaddingValues()
    val usableHeight = LocalConfiguration.current.screenHeightDp.dp - insets.calculateTopPadding() - insets.calculateBottomPadding()
    val menuHeight = (usableHeight - 96.dp).coerceAtLeast(48.dp)
    Box {
        RoundButton(FamiliarIcons.more, tr(R.string.more), Modifier) { open = true }
        DropdownMenu(open, { open = false }, modifier = Modifier.heightIn(max = menuHeight),
            shape = RoundedCornerShape(16.dp), containerColor = Muse.elevated) {
            items.forEachIndexed { i, it ->
                when (it) {
                    PageMenuItem.Divider -> HorizontalDivider(Modifier.padding(vertical = 4.dp), color = Muse.divider)
                    is PageMenuItem.Action -> DropdownMenuItem(
                        text = { Text(it.label, style = MuseType.body, color = if (it.danger) Muse.destructive else Muse.text) },
                        onClick = { open = false; now(i, it).onSelect() },
                    )
                    is PageMenuItem.Toggle -> {
                        val sd = tr(if (it.checked) R.string.menu_on else R.string.menu_off)
                        CheckRow(it.label, it.checked, Modifier.semantics { stateDescription = sd }) { open = false; now(i, it).onChange(!it.checked) }
                    }
                    is PageMenuItem.Radio -> {
                        val prev = items.getOrNull(i - 1)
                        if (prev !is PageMenuItem.Radio || prev.group != it.group) Text(it.group, style = MuseType.caption, color = Muse.textSecondary,
                            modifier = Modifier.padding(start = 48.dp, end = 16.dp, top = 6.dp, bottom = 2.dp))
                        val cd = it.group + tr(R.string.colon_sep) + it.label
                        val sd = tr(if (it.checked) R.string.menu_selected else R.string.menu_unselected)
                        CheckRow(it.label, it.checked, Modifier.semantics { contentDescription = cd; stateDescription = sd }) { open = false; now(i, it).onSelect() }
                    }
                }
            }
        }
    }
}

@Composable
private fun CheckRow(label: String, checked: Boolean, modifier: Modifier, onClick: () -> Unit) {
    DropdownMenuItem(
        text = { Text(label, style = MuseType.list, color = if (checked) Muse.accent else Muse.text) }, onClick = onClick, modifier = modifier,
        leadingIcon = { Box(Modifier.size(20.dp)) { if (checked) Icon(FamiliarIcons.check, null, tint = Muse.accent, modifier = Modifier.size(20.dp)) } },
    )
}
