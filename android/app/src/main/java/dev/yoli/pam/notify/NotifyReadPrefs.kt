// 「设备通知」设置页管的两件事：读通知前用户有没有同意、读哪些 App 的通知。通知读取（主动消息的通知来源、notifications.get / action）只认这里。
// 存储沿用原来的 SharedPreferences 文件和键名（pam_channels：flag_consent / tier / app_scope / blocked_apps），已经同意过、选过 App 的用户不用重新设；
// 只是换了读写它的类。不存任何通知正文。默认开：系统授权后没表过态就视为同意（见 consent / enabled）。
package dev.yoli.pam.notify

import android.content.Context
import android.content.SharedPreferences
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow

class NotifyReadPrefs internal constructor(private val sp: SharedPreferences, private val systemGranted: () -> Boolean) {
    // 默认开（0.4.0.1）：系统「通知使用权」已授予、且用户没在这里表过态（键不存在）时，同意和开关都视为开着——
    // 新装、从没有这道闸门的版本（461071 等）升级的用户都不用再点一遍。系统授权仍是前提（没授权 = 默认关，走同意流程）。
    // 用户表过态就以他为准：「断开连接」存 tier=off、显式记过 consent=false，都保持关，默认值不覆盖。
    // 这一版取代 0e1ba3ebb 的「升级时一次性补写」：补写只覆盖升级瞬间已授权的人，默认值还覆盖「先升级、后授权」；表态与否仍由键是否存在区分。
    // 不再写任何迁移标记：「没表态」就是键不存在，不需要额外状态。

    private val _version = MutableStateFlow(0)
    val version: StateFlow<Int> = _version
    private fun touch() { _version.value++ }

    /** 读通知的同意：显式存过的值优先；从没表过态时跟系统通知使用权走（默认开） */
    var consent: Boolean
        get() = if (sp.contains(CONSENT)) sp.getBoolean(CONSENT, false) else systemGranted()
        set(v) { sp.edit().putBoolean(CONSENT, v).apply(); touch() }

    /** 读通知是开着的：同意过之后连接上了；点「断开连接」后关闭（旧版本存的 read / read_and_reply 都算开着） */
    var enabled: Boolean
        get() = sp.getString(TIER, null)?.let { it != OFF } ?: systemGranted()
        set(v) { sp.edit().putString(TIER, if (v) ON else OFF).apply(); touch() }

    /** false = 所有 App；true = 指定的 App（所有 App 减去排除名单） */
    var selectedOnly: Boolean
        get() = sp.getString(SCOPE, null) == SELECTED
        set(v) { sp.edit().putString(SCOPE, if (v) SELECTED else ALL).apply(); touch() }

    var blockedApps: Set<String>
        get() = sp.getStringSet(BLOCKED, null)?.toSet() ?: emptySet()
        set(v) { sp.edit().putStringSet(BLOCKED, v).apply(); touch() }

    /** 设置页的「已连接」= 同意过且开着 */
    val connected: Boolean get() = consent && enabled

    /** 读通知被挡住的原因：null=没挡；"consent"=没同意过；"disconnected"=同意过但在设备通知页断开了。用于日志、heal、设置页提示 */
    fun blockReason(): String? = blockReason(consent, enabled)

    /** 这个包的通知能不能读（通知读取的唯一判断入口） */
    fun allows(pkg: String): Boolean = allows(consent, enabled, selectedOnly, blockedApps, pkg)

    companion object {
        const val FILE = "pam_channels"
        private const val CONSENT = "flag_consent"
        private const val TIER = "tier"
        private const val SCOPE = "app_scope"
        private const val BLOCKED = "blocked_apps"
        private const val OFF = "off"
        private const val ON = "read_and_reply"
        private const val ALL = "all"
        private const val SELECTED = "selected"

        @Volatile private var inst: NotifyReadPrefs? = null
        fun get(ctx: Context): NotifyReadPrefs = inst ?: synchronized(this) { inst ?: create(ctx.applicationContext).also { inst = it } }

        private fun create(app: Context) = NotifyReadPrefs(
            app.getSharedPreferences(FILE, Context.MODE_PRIVATE),
            { runCatching { SystemPerms.isListenerGranted(app) }.getOrDefault(false) },
        )

        fun blockReason(consent: Boolean, enabled: Boolean): String? = when {
            !consent -> "consent"
            !enabled -> "disconnected"
            else -> null
        }

        /** 纯规则：没同意、没开（含断开后）一律不读；开着时「所有 App」都读，「指定的 App」只排除名单里的 */
        fun allows(consent: Boolean, enabled: Boolean, selectedOnly: Boolean, blocked: Set<String>, pkg: String): Boolean =
            consent && enabled && (!selectedOnly || pkg !in blocked)
    }
}
