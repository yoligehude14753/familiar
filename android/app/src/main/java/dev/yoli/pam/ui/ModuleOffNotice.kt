// 呈现规则：被功能开关关着的能力，在「找授权」的页面上**不列它的授权项**（docs/design/modules.md「高敏手机模块」最小权限：
// 模块关着时不问它要的系统授权、不催用户去开），但**必须留一个看得见、找得到的出口**——
// 一条「N 项能力被功能开关关着」的汇总，每项写模块名（Core 下发的 name，没有就用本机兜底名），点了进这个功能的详情页（feature:<模块>）。
//
// 为什么是汇总而不是「整行灰掉」：权限页的行右边就是「去开启」，灰掉的授权行仍然像一条能点的授权项，而最小权限要求
// 模块关着时**不出现授权项本身**（也不替它弹系统框，见 PermissionsPage 的 focus 处理）；汇总只说「哪个功能没开」，不说「哪项权限没开」，
// 两条都不破。同一个汇总也放在首次引导和一键开齐清单里：这两处以前是静默少几项（w18 的入口设计缺陷），
// 用户会以为清单已经列全了。
//
// 门控语义一处都不在这里：判定仍然只问 node/PhoneModules（permissionItemAllowed / sourceAllowed），
// 这里只把被它挡掉的那些**数出来、说出来**，不放过任何一个，也不放宽任何一个。新加一个渲染路径上被门控的行时，
// 调 ModuleOff.hiddenModules(...) + ModuleOffNotice(...) 就够了，不要各页面再写各的提示。
// 纯逻辑（哪些模块被挡着）和界面分开，测试：app/src/test/java/dev/yoli/pam/ui/ModuleOffNoticeTest.kt
package dev.yoli.pam.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.node.PhoneModules
import dev.yoli.pam.tr

internal object ModuleOff {
    /** 这些授权项（SysPerms / PermGuide 的 key）和主动上报源（DataSources.Source.id）里，被功能开关关着的是哪几个模块。
     *  按 [PhoneModules.ALL] 的顺序（注册表顺序）给，去掉重复；只被一个模块管的项才会计入。 */
    fun hiddenModules(items: List<String>, sources: List<String>, sw: PhoneModules.Switches): List<String> =
        PhoneModules.ALL.filter { module ->
            items.any { !sw.permissionItemAllowed(it) && PhoneModules.moduleOfPermissionItem(it) == module } ||
                sources.any { !sw.sourceAllowed(it) && PhoneModules.moduleOfSource(it) == module }
        }
}

/** 一条汇总：`N 项能力被功能开关关着` + 每个模块一行。模块关着时权限页/引导页/清单靠它给出出口。
 *  [onOpen] 为 null 只读（首次引导里是 Dialog，点一下换页会把「引导过」的记录一次标完，不带跳转）；
 *  给 lambda 时每行可点，参数是模块 id，由调用方决定去哪个页面（权限页是 `feature:<id>`）。 */
@Composable
internal fun ModuleOffNotice(modules: List<String>, modifier: Modifier = Modifier, onOpen: ((String) -> Unit)? = null) {
    if (modules.isEmpty()) return
    Column(modifier.padding(bottom = 12.dp)) {
        Text(tr(R.string.nps_module_off_title_fmt, modules.size), style = MuseType.section, modifier = Modifier.padding(bottom = 2.dp))
        Text(tr(R.string.nps_module_off_desc), style = MuseType.caption, modifier = Modifier.padding(bottom = 8.dp))
        MuseCard(padding = PaddingValues(0.dp)) {
            modules.forEachIndexed { i, id ->
                if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
                val name = PhoneModules.displayName(id)
                Row(
                    Modifier.fillMaxWidth().heightIn(min = 48.dp)
                        .then(if (onOpen == null) Modifier else Modifier.clickable(role = Role.Button, onClickLabel = name) { onOpen(id) })
                        .padding(horizontal = 16.dp, vertical = 10.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(name, style = MuseType.body, modifier = Modifier.weight(1f))
                    if (onOpen != null) {
                        Spacer(Modifier.size(8.dp))
                        Icon(FamiliarIcons.chev, null, Modifier.size(20.dp), tint = Muse.textTertiary)
                    }
                }
            }
        }
    }
}
