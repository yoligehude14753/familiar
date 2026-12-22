// 「去开」某一项时跳哪个系统页：每一项是一串由近到远的备选（先直达 Familiar 那一项，系统不认再退到列表页，最后应用信息页），
// 第一个打得开的就停。这里只写「跳哪个」（纯数据，单元测试能断言），Intent 在 [toIntent] 里才拼。
// 电池白名单、使用情况访问、通知使用权三项以前各写各的（SysPerms 等），现在都从这里取；
// 无障碍走 accessibility/A11ySettings，小米专有权限走 MiuiPerms.openPopupSettings，各自已有测试。
// 测试：android/app/src/test/java/dev/yoli/pam/node/PermLinksTest.kt
package dev.yoli.pam.node

import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.provider.Settings

object PermLinks {
    /**
     * 一个备选跳转。[action] 是 Intent 动作；[data] 是 Intent 数据 Uri 的文字（`package:<包名>` 之类）；
     * [fragmentArgsKey] 非空时带上设置页认的 `:settings:fragment_args_key`，让列表页高亮 Familiar 那一行（不认的 ROM 忽略它）；
     * [componentExtra] 非空时用这个键放 Familiar 组件名（通知使用权详情页）。
     */
    data class Link(
        val action: String,
        val data: String? = null,
        val fragmentArgsKey: String? = null,
        val componentExtra: String? = null,
    )

    const val EXTRA_FRAGMENT_ARGS_KEY = ":settings:fragment_args_key"
    const val EXTRA_SHOW_FRAGMENT_ARGS = ":settings:show_fragment_args"
    /** Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS 等的字面量，单元测试里没有 android.provider.Settings 的常量值 */
    const val ACTION_BATTERY_REQUEST = "android.settings.REQUEST_IGNORE_BATTERY_OPTIMIZATIONS"
    const val ACTION_BATTERY_LIST = "android.settings.IGNORE_BATTERY_OPTIMIZATION_SETTINGS"
    const val ACTION_USAGE = "android.settings.USAGE_ACCESS_SETTINGS"
    const val ACTION_LISTENER_LIST = "android.settings.ACTION_NOTIFICATION_LISTENER_SETTINGS"
    const val ACTION_LISTENER_DETAIL = "android.settings.NOTIFICATION_LISTENER_DETAIL_SETTINGS"
    const val ACTION_APP_INFO = "android.settings.APPLICATION_DETAILS_SETTINGS"

    private fun pkgUri(pkg: String) = "package:$pkg"

    fun appInfo(pkg: String) = Link(ACTION_APP_INFO, pkgUri(pkg))

    /** 忽略电池优化：直接弹「允许 Familiar 一直在后台运行？」的确认框；不行退到系统的电池优化名单页，再不行应用信息 */
    fun battery(pkg: String): List<Link> = listOf(Link(ACTION_BATTERY_REQUEST, pkgUri(pkg)), Link(ACTION_BATTERY_LIST), appInfo(pkg))

    /** 使用情况访问：先带包名直达 Familiar 那一项（部分 ROM 不认包名，会退到列表），再列表，再应用信息 */
    fun usage(pkg: String): List<Link> = listOf(Link(ACTION_USAGE, pkgUri(pkg)), Link(ACTION_USAGE), appInfo(pkg))

    /** 通知使用权：Android 11+ 有 Familiar 自己的详情页（用组件名），低版本在列表页高亮 Familiar；都不行列表页，最后应用信息。
     *  [component] 是 `包名/类名` 的完整写法（ComponentName.flattenToString） */
    fun notifAccess(pkg: String, component: String, sdk: Int): List<Link> = listOfNotNull(
        if (sdk >= 30) Link(ACTION_LISTENER_DETAIL, componentExtra = component) else Link(ACTION_LISTENER_LIST, fragmentArgsKey = component),
        Link(ACTION_LISTENER_LIST),
        appInfo(pkg),
    )

    /** 备选链接拼成 Intent；调用方 startActivity，失败就试下一个 */
    fun toIntent(l: Link): Intent {
        val i = Intent(l.action)
        l.data?.let { i.data = Uri.parse(it) }
        l.componentExtra?.let { i.putExtra(Settings.EXTRA_NOTIFICATION_LISTENER_COMPONENT_NAME, it) }
        l.fragmentArgsKey?.let {
            i.putExtra(EXTRA_FRAGMENT_ARGS_KEY, it)
            i.putExtra(EXTRA_SHOW_FRAGMENT_ARGS, Bundle().apply { putString(EXTRA_FRAGMENT_ARGS_KEY, it) })
        }
        return i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
    }

    /** 顺序试 [links]，第一个 [start] 没抛异常的就停（ROM 没有这个页时 startActivity 会抛）；返回有没有打开 */
    fun open(links: List<Link>, start: (Link) -> Unit): Boolean = links.any { runCatching { start(it) }.isSuccess }

    /** 拼成 Intent 去启动：各处「去开」直接用它 */
    fun launch(ctx: android.content.Context, links: List<Link>): Boolean = open(links) { ctx.startActivity(toIntent(it)) }
}
