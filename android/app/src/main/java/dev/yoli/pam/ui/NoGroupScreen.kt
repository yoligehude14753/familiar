// 无 Group 版（BuildConfig.GROUP_ENABLED=false）的固定屏：团队邀请深链（<scheme>://invite#…）、设置里残留下的团队路由都落这里。
// 注意：设备配对链接（<scheme>://join#…）不属于 Group，两档都照原样走 Graph.join，**不会**落到这一屏。
// 文案 key 与 web / windows / core 共用一份（values/strings_group_disabled.xml，global 渠道英文同步）：
//   group_disabled_title —— 这个 Familiar 版本没有团队功能
//   group_disabled_body  —— 当前版本只做个人使用；如需团队协作，请安装团队版
//   group_disabled_back  —— 返回首页
// 屏上没有任何 RPC：不调 team / project / iteration / review / member.join，也不写日志、不弹 toast。
package dev.yoli.pam.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import dev.yoli.pam.R
import dev.yoli.pam.tr

@Composable
fun NoGroupScreen(onBack: () -> Unit) {
    // 返回键等同「返回首页」：这一屏是终点，没有上一级团队页可回
    BackHandler(onBack = onBack)
    // 必须自己铺不透明底：这一屏可能盖在聊天/主界面之上（深链随时到达），透明会和下层叠字
    Column(Modifier.fillMaxSize().background(MaterialTheme.colorScheme.background)) {
        SubHead("", onBack)
        PageState(
            PageKind.Info,
            title = tr(R.string.group_disabled_title),
            body = tr(R.string.group_disabled_body),
            action = tr(R.string.group_disabled_back),
            onAction = onBack,
            actionKind = PillKind.Primary,
            modifier = Modifier.weight(1f),
        )
    }
}
