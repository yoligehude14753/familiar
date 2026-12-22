// 手机「操作」三档（settings-permissions 4.6，照 Muse NodeHitlCatalog / NodeHitlMode）：每组 每次询问 / 始终允许 / 始终拒绝；
// 所有组默认始终允许，包括代表用户对外发出的组（发短信、拨打电话、回复通知）：这三件事 Core 在发送前已经用审批卡问过用户一次
// （design.md §6.5 同意原则），手机上不再问第二遍；想让手机再把一道关的在权限页改成每次询问 / 始终拒绝。没设过的按默认算、不写入，
// 所以用户自己设过的档位（含旧版本里显式选过的每次询问）原样保留；
// 「每次都先问我」打开后始终允许按每次询问处理（ALWAYS_ASK 基线），默认关。
// 命令属于哪一组由 CommandSpec.hitl 给。存本地，键名不跟版本走（contacts、calendar 沿用旧键），OTA 覆盖安装后还在。
// 每次询问：待答的询问排成队（queue），App 在前台时应用内对话框依次显示队首（MainActivity 顶层的 NodeAskHost，引导页上也能答）；
// 在后台时另发带 允许一次 / 拒绝 的通知，点正文回到 App 看到同一个对话框。总时限由调用方给（NodeExecutor 按 Core 的预算扣），到点不执行、回 no_answer（不是拒绝）。
package dev.yoli.pam.node

import android.Manifest
import android.content.Context
import dev.yoli.pam.R
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.withTimeoutOrNull
import java.util.concurrent.ConcurrentHashMap

class NodePolicy(ctx: Context) {
    enum class Mode(val key: String) { Ask("ask"), Allow("allow"), Deny("deny") }

    /**
     * 进三档的组（权限页「操作」一行一组）。
     * write：写类；label/desc：权限页那一行；ask：询问对话框标题；cap：拒绝时的说法（「你设置了不允许 Familiar %s」）；
     * sys：系统授权那一行的 key（SysPerms），始终允许但系统没开时提示；sysPerms：判断要不要先弹系统授权框（空 = 不是运行时权限）
     */
    enum class Group(
        val key: String, val write: Boolean, val label: Int, val desc: Int, val ask: Int, val cap: Int,
        val sys: String, val sysPerms: List<String>,
    ) {
        Contacts("contacts", false, R.string.np_contacts, R.string.np_contacts_desc, R.string.np_ask_contacts, R.string.np_cap_contacts,
            "contacts", listOf(Manifest.permission.READ_CONTACTS)),
        ContactsWrite("contacts_write", true, R.string.npg_contacts_write, R.string.npg_contacts_write_desc, R.string.npg_ask_contacts_write, R.string.npg_cap_contacts_write,
            "contacts", listOf(Manifest.permission.READ_CONTACTS, Manifest.permission.WRITE_CONTACTS)),
        Calendar("calendar", false, R.string.np_calendar, R.string.np_calendar_desc, R.string.np_ask_calendar, R.string.np_cap_calendar,
            "calendar", listOf(Manifest.permission.READ_CALENDAR)),
        CalendarWrite("calendar_write", true, R.string.npg_calendar_write, R.string.npg_calendar_write_desc, R.string.npg_ask_calendar_write, R.string.npg_cap_calendar_write,
            "calendar_write", listOf(Manifest.permission.READ_CALENDAR, Manifest.permission.WRITE_CALENDAR)),
        Sms("sms", false, R.string.npg_sms, R.string.npg_sms_desc, R.string.npg_ask_sms, R.string.npg_cap_sms,
            "sms", listOf(Manifest.permission.READ_SMS)),
        SmsSend("sms_send", true, R.string.npg_sms_send, R.string.npg_sms_send_desc, R.string.npg_ask_sms_send, R.string.npg_cap_sms_send,
            "sms_send", listOf(Manifest.permission.SEND_SMS)),
        CallLog("call_log", false, R.string.npg_call_log, R.string.npg_call_log_desc, R.string.npg_ask_call_log, R.string.npg_cap_call_log,
            "call_log", listOf(Manifest.permission.READ_CALL_LOG)),
        PhoneCall("phone_call", true, R.string.npg_phone_call, R.string.npg_phone_call_desc, R.string.npg_ask_phone_call, R.string.npg_cap_phone_call,
            "phone_call", listOf(Manifest.permission.CALL_PHONE)),
        Photos("photos", false, R.string.npg_photos, R.string.npg_photos_desc, R.string.npg_ask_photos, R.string.npg_cap_photos,
            "photos", listOf(if (android.os.Build.VERSION.SDK_INT >= 33) Manifest.permission.READ_MEDIA_IMAGES else Manifest.permission.READ_EXTERNAL_STORAGE)),
        Notifications("notifications", false, R.string.npg_notifications, R.string.npg_notifications_desc, R.string.npg_ask_notifications, R.string.npg_cap_notifications,
            "notifications_access", emptyList()),
        NotificationsAction("notifications_action", true, R.string.npg_notifications_action, R.string.npg_notifications_action_desc, R.string.npg_ask_notifications_action, R.string.npg_cap_notifications_action,
            "notifications_access", emptyList()),
        Health("health", false, R.string.npg_health, R.string.npg_health_desc, R.string.npg_ask_health, R.string.npg_cap_health,
            "health", emptyList()),
        // 位置：location.get 与 geofence.*；sys 沿用系统授权页的 "location"（ShellGrants 里 location / location_always 两行不变，后台定位仍由 geofence.set 自己申请）
        Location("location", false, R.string.npg_location, R.string.npg_location_desc, R.string.npg_ask_location, R.string.npg_cap_location,
            "location", listOf(Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION)),
        Browser("browser", true, R.string.npg_browser, R.string.npg_browser_desc, R.string.npg_ask_browser, R.string.npg_cap_browser,
            "", emptyList()),
        // 读屏 / 操作屏（无障碍）：同其它本机能力默认始终允许；付款、对外发送、删除类点按由 Core 的 phone.task.approve 逐笔审批
        ScreenRead("screen_read", false, R.string.npg_screen_read, R.string.npg_screen_read_desc, R.string.npg_ask_screen_read, R.string.npg_cap_screen_read,
            "accessibility", emptyList()),
        ScreenControl("screen_control", true, R.string.npg_screen_control, R.string.npg_screen_control_desc, R.string.npg_ask_screen_control, R.string.npg_cap_screen_control,
            "accessibility", emptyList());

        val defaultMode: Mode get() = Mode.Allow

        companion object {
            /** 代表用户对外发出、撤不回：message.send / phone.dial / notifications.action 回复在 Core 下发前都出审批卡（nodes.OUTWARD、sentinel），
             *  这里默认不再问第二遍；Core 不审批的命令不要放进来 */
            val OUTWARD = setOf(SmsSend, PhoneCall, NotificationsAction)
        }
    }

    /** 询问：前台对话框 / 后台通知都通过 decide(id, …) 回结果 */
    class Ask(val id: String, val group: Group, val result: CompletableDeferred<String>)

    private val sp = ctx.getSharedPreferences("pam_node_perm", Context.MODE_PRIVATE)
    private val _version = MutableStateFlow(0)
    /** 档位变了 +1（权限页、对话框选「始终」时刷新） */
    val version: StateFlow<Int> = _version

    fun mode(g: Group): Mode = Mode.entries.firstOrNull { it.key == sp.getString("mode.${g.key}", null) } ?: g.defaultMode
    fun setMode(g: Group, m: Mode) { sp.edit().putString("mode.${g.key}", m.key).apply(); _version.value++ }

    var alwaysAsk: Boolean
        get() = sp.getBoolean("always_ask", false)
        set(v) { sp.edit().putBoolean("always_ask", v).apply(); _version.value++ }

    /** 实际生效的档：始终拒绝不受开关影响；其余在「每次都先问我」打开时按每次询问 */
    fun effective(g: Group): Mode = mode(g).let { if (it == Mode.Deny) it else if (alwaysAsk) Mode.Ask else it }

    private val _queue = MutableStateFlow<List<Ask>>(emptyList())
    /** 待答的询问，先来的在前；对话框只显示队首，答完一个再显示下一个，不互相覆盖 */
    val queue: StateFlow<List<Ask>> = _queue
    private val pending = ConcurrentHashMap<String, Ask>()

    /** Unanswered：到点没人点；Unreachable：后台且通知发不出，用户根本没看到询问。这两种都不是拒绝 */
    enum class Answer { Allowed, Denied, Unanswered, Unreachable }

    /** foreground=false 时由 onBackground 发通知（通知发不出时它返回 false，本次直接不执行，不白等）。
     *  timeoutMs：最多等多久，调用方按 Core 的预算给 */
    suspend fun ask(g: Group, foreground: Boolean, timeoutMs: Long, onBackground: (Ask) -> Boolean, onDone: (Ask) -> Unit = {}): Answer {
        val a = Ask("ask_" + System.nanoTime().toString(36), g, CompletableDeferred())
        pending[a.id] = a
        _queue.update { it + a }
        try {
            if (!foreground && !onBackground(a)) return Answer.Unreachable
            val d = withTimeoutOrNull(timeoutMs.coerceAtLeast(0)) { a.result.await() }
            when (d) {
                "allow_always" -> setMode(g, Mode.Allow)
                "deny_always" -> setMode(g, Mode.Deny)
            }
            return answerOf(d)
        } finally {
            pending.remove(a.id)
            _queue.update { q -> q.filterNot { it.id == a.id } }
            onDone(a)
        }
    }

    fun decide(id: String, decision: String) { pending[id]?.result?.complete(decision) }

    companion object {
        /** null = 到点没人点 */
        fun answerOf(decision: String?): Answer = when (decision) {
            null -> Answer.Unanswered
            "allow_once", "allow_always" -> Answer.Allowed
            else -> Answer.Denied
        }
    }
}
