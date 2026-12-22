// 正式版最小权限（用户 2026-11-30 定的 A+B 方案）：高敏手机能力拆成独立功能模块，默认关。模块关着时不上报对应命令、执行兜底回 module_disabled、
// 权限页不列对应授权项、对应数据源停采；用户在这台手机的设置里打开模块时才问它要的系统授权（ui/PhoneModuleAsk.kt）。
// 模块表由 Core 下发（core/src/pam/modules/REGISTRY.toml，id 与这里一一对应），客户端经 ModuleStore 读开关。无限制模式打开时 Core 把这些模块一并打开（edition.set）。
// 这里是 Android 端唯一的映射表：命令名 → 模块、权限页项名 → 模块、主动上报源 → 模块。
// 开关怎么算（Switches.isOn）：
//   模块表还不知道（没连过 Core、也没缓存）→ 关：正式版宁可少给；
//   表里有这个模块 → 照 Core 给的 enabled；
//   表已知却没有这个 id（Core 比 App 旧，还不认识这八个模块）→ 跟无限制模式走。无限制开着照旧全开：旧 Core 上没处打开这些模块，
//   按关的话无限制用户的短信、手机操作会无声消失；受限模式按关（和正式版配套的 Core 一定带这八个模块，走不到这里）。
// 单测 PhoneModulesTest
package dev.yoli.pam.node

import dev.yoli.pam.net.ClientConfig
import dev.yoli.pam.ui.ModuleStore
import dev.yoli.pam.ui.Modules
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged

object PhoneModules {
    const val SMS = "phone_sms"
    const val CALLS = "phone_calls"
    const val CALENDAR_WRITE = "phone_calendar_write"
    const val GEOFENCE = "phone_geofence"
    const val NOTIFICATIONS = "phone_notifications"
    const val USAGE = "phone_usage"
    const val HEALTH = "phone_health"
    const val CONTROL = "phone_control"

    val ALL: List<String> = listOf(SMS, CALLS, CALENDAR_WRITE, GEOFENCE, NOTIFICATIONS, USAGE, HEALTH, CONTROL)

    /** 执行时的兜底错误码（CONTRACT「功能模块」：所属的功能模块已关闭） */
    const val ERROR_CODE = "module_disabled"

    private val commandModules: Map<String, String> = mapOf(
        "message.search" to SMS,
        "message.attachment.get" to SMS,
        "message.draft" to SMS,
        "message.send" to SMS,
        "call_log.search" to CALLS,
        "phone.dial" to CALLS,
        "calendar.events.create" to CALENDAR_WRITE,
        "calendar.events.update" to CALENDAR_WRITE,
        "calendar.events.delete" to CALENDAR_WRITE,
        "calendar.reminders.set" to CALENDAR_WRITE,
        "calendar.reminders.remove" to CALENDAR_WRITE,
        "geofence.set" to GEOFENCE,
        "geofence.remove" to GEOFENCE,
        "geofence.list" to GEOFENCE,
        "notifications.get" to NOTIFICATIONS,
        "notifications.action" to NOTIFICATIONS,
        "usage.summary" to USAGE,
        "apps.list" to USAGE,
        "health.read" to HEALTH,
        // phone.task.status / cancel / pause / resume / attach 不受管：模块中途关掉时 Core 仍要能查到、停下、收回已经在跑的那件
        // （Core 关模块时自己停掉在跑的任务；和 Core REGISTRY phone_control 的注释逐条一致，不按 phone.task. 前缀管）
        "phone.task" to CONTROL,
        "phone.observe" to CONTROL,
    )

    /** 模块 → 它管的权限页项名（SysPerms、PermGuide 的 key），按打开模块时问的顺序；不在表里的项不受模块管。
     *  无线调试配对排在无障碍前面（同 PermGuide：配对后无障碍可以由 Familiar 自己开） */
    private val modulePermissionItems: Map<String, List<String>> = mapOf(
        SMS to listOf("sms", "sms_send", PermGuide.MIUI_SMS),
        CALLS to listOf("call_log", "phone_call"),
        CALENDAR_WRITE to listOf("calendar_write"),
        GEOFENCE to listOf("location_always"),
        NOTIFICATIONS to listOf(PermGuide.NOTIF_ACCESS),
        USAGE to listOf(PermGuide.USAGE),
        HEALTH to listOf("health"),
        CONTROL to listOf(PermGuide.PHONE_SHELL, PermGuide.A11Y),
    )

    private val permissionItemModules: Map<String, String> =
        modulePermissionItems.flatMap { (moduleId, items) -> items.map { it to moduleId } }.toMap()

    /** 主动上报源（DataSources.Source.id）→ 模块；不在表里的源不受模块管 */
    private val sourceModules: Map<String, String> = mapOf(
        "sms" to SMS,
        "call_log" to CALLS,
        "geofences" to GEOFENCE,
        "notifications" to NOTIFICATIONS,
        "health" to HEALTH,
        "screen" to CONTROL,
        "app_watch" to CONTROL,
    )

    /** 三张表的键（单测拿它们和真实注册的命令、权限页的行、数据源逐个对） */
    val managedCommands: Set<String> get() = commandModules.keys
    val managedPermissionItems: Set<String> get() = permissionItemModules.keys
    val managedSources: Set<String> get() = sourceModules.keys

    fun moduleOfCommand(command: String): String? = commandModules[command]

    fun moduleOfPermissionItem(item: String): String? = permissionItemModules[item]

    fun moduleOfSource(sourceId: String): String? = sourceModules[sourceId]

    /** 打开这个模块时要问的授权项，按问的顺序。到某地提醒先要前台定位：它不归这个模块管（查当前位置也用），但没有它系统给不了后台定位 */
    fun askItems(moduleId: String): List<String> =
        (if (moduleId == GEOFENCE) listOf("location") else emptyList()) + modulePermissionItems[moduleId].orEmpty()

    /** 判断开关要的两样：Core 的模块表，和无限制模式开没开（只在旧 Core 的表里没有这些模块时用得上，规则见文件头） */
    data class Switches(val modules: Modules, val unrestricted: Boolean) {
        fun isOn(moduleId: String): Boolean = modules.known && (modules.table[moduleId]?.enabled ?: unrestricted)

        fun commandAllowed(command: String): Boolean = moduleOfCommand(command)?.let(::isOn) ?: true

        fun permissionItemAllowed(item: String): Boolean = moduleOfPermissionItem(item)?.let(::isOn) ?: true

        fun sourceAllowed(sourceId: String): Boolean = moduleOfSource(sourceId)?.let(::isOn) ?: true

        /** 八个模块各自开没开（开关变化时比对用：只有这几个变了才重报命令、重挂采集器） */
        fun snapshot(): Map<String, Boolean> = ALL.associateWith(::isOn)
    }

    /** 此刻的开关 */
    fun switches(): Switches = Switches(ModuleStore.state.value, ClientConfig.unrestricted())

    /** 开关的变化：模块表或下发配置（无限制模式在里面）任一变了重算；Compose 页面和后台监听都收它 */
    val switchesFlow: Flow<Switches> =
        combine(ModuleStore.state, ClientConfig.values) { modules, _ -> Switches(modules, ClientConfig.unrestricted()) }.distinctUntilChanged()

    fun isOn(moduleId: String): Boolean = switches().isOn(moduleId)

    fun commandAllowed(command: String): Boolean = switches().commandAllowed(command)

    fun permissionItemAllowed(item: String): Boolean = switches().permissionItemAllowed(item)

    fun sourceAllowed(sourceId: String): Boolean = switches().sourceAllowed(sourceId)

    /** 本机兜底的模块名（Core 还没下发模块表、或表里没有这个模块时用） */
    fun fallbackNameRes(moduleId: String): Int? = when (moduleId) {
        SMS -> dev.yoli.pam.R.string.pm_name_sms
        CALLS -> dev.yoli.pam.R.string.pm_name_calls
        CALENDAR_WRITE -> dev.yoli.pam.R.string.pm_name_calendar_write
        GEOFENCE -> dev.yoli.pam.R.string.pm_name_geofence
        NOTIFICATIONS -> dev.yoli.pam.R.string.pm_name_notifications
        USAGE -> dev.yoli.pam.R.string.pm_name_usage
        HEALTH -> dev.yoli.pam.R.string.pm_name_health
        CONTROL -> dev.yoli.pam.R.string.pm_name_control
        else -> null
    }

    /** 给用户看的模块名：优先 Core 按实例语言下发的 name，其次本机兜底 */
    fun displayName(moduleId: String): String {
        val fromCore = ModuleStore.state.value.table[moduleId]?.name?.takeIf { it.isNotBlank() && it != moduleId }
        return fromCore ?: fallbackNameRes(moduleId)?.let { dev.yoli.pam.tr(it) } ?: moduleId
    }

    /** 模块关着时回给 Core 的那句（Core 原样交给模型转告用户）：写模块名和去哪里开，不带命令名 */
    fun offMessage(moduleId: String): String = dev.yoli.pam.tr(dev.yoli.pam.R.string.pm_module_off_fmt, displayName(moduleId))

    /** 上报给 Core 的命令：默认助手才有的（message.send）只在是默认助手时报；属于关着模块的不报 */
    fun reportableSpecs(
        specs: List<CommandSpec>,
        defaultAssistant: Boolean,
        moduleOn: (String) -> Boolean = switches()::isOn,
    ): List<CommandSpec> = specs.filter { spec ->
        val assistantOk = !spec.defaultAssistantOnly || defaultAssistant
        val moduleOk = moduleOfCommand(spec.name)?.let(moduleOn) ?: true
        assistantOk && moduleOk
    }
}
