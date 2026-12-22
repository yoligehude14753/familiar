// 向用户要一项系统授权的唯一协调者：弹框还是发通知、两份「问过」的记账、授权变了以后刷新状态并报给 Core，都只在这里决定。
// 以前这几件事散在 NodeCtx.need、ui/PhoneModuleAsk、node/MediaReask、权限页「去开启」、首启引导、点授权通知回 App 弹框各自一份，
// 删掉一处公共逻辑（PR #1 删了 MainActivity 里统一的 markAskedPerms）就漏一处：模块申请没记系统层「问过」、照片补问在前台也只发通知且通知发不出也记了问过、
// 健康授权完没刷新缓存就上报。
//
// 两份记录各管一件事，必须一起记：
// - guided_v.<项>（PermGuide.io）：Familiar 自己「这一项已经主动问过一次」，之后用到时不再弹框、不再发通知（用户：别反复要权限）。
// - asked.<项>（SysPerms.markAsked）：系统层「这一项的系统框弹过」。Android 只有配合它才能把「从没问过」和「拒绝且不再询问」分开
//   （shouldShowRequestPermissionRationale 两种情况都是 false）；不记的话权限页一直当没问过，系统早已不弹框还在 requestPermissions，「去开启」点了没反应。
// 系统框真弹出来才记这两份；发了授权通知只记 guided_v（系统框还没弹过）；框没弹出来、通知也发不出去，什么都不记，不占掉那唯一的一次。
//
// 对外入口：
// - askOnDemand：节点命令第一次用到（NodeCtx.need / 照片补问 MediaReask）：前台弹框、后台发通知，每项只问一次（PermGuide.askOnce 的规则）。
// - turnOnRoute：用户在 设置 › 权限 点「去开启」、或在本机打开高敏模块（ui/PhoneModuleAsk）时，这一项是弹系统框还是去系统设置页。
// - dialogShown / recordSystemDialog / settingsVisited：自己持有系统框启动器的界面（权限页、首启引导、口述）弹框或跳设置时记账。
// - refreshAfterChange / refreshNow：授权可能变了（系统框回来、从设置页回来、健康授权完）：先刷新健康缓存，再报权限与能力给 Core、重挂采集器。
// 无限制模式（SystemGrantPolicy.appMayChangeSystemGrants）不走按需询问：NodeCtx.need 直接回 permission_denied，照片补问保留原流程。
// 规则部分是纯逻辑，测试：android/app/src/test/java/dev/yoli/pam/node/PermissionAsksTest.kt
package dev.yoli.pam.node

import android.content.Context
import dev.yoli.pam.App
import dev.yoli.pam.AppLock
import dev.yoli.pam.service.Notifier
import dev.yoli.pam.ui.SysPerms
import kotlinx.coroutines.launch

object PermissionAsks {
    /** 两份「问过」记录；测试里换成内存里的 */
    interface Ledger {
        fun guided(item: String): Boolean
        fun markGuided(item: String)
        fun markSystemAsked(item: String)
    }

    /** 授权变了以后要做的两件事：健康是异步查的缓存，必须先刷新再上报，否则报上去的还是授权前的旧值 */
    interface Refresher {
        suspend fun refreshHealth()
        fun reportToCore()
    }

    /** 用到时问一次（规则见 PermGuide.askOnce），另外在系统框真弹出来时记系统层「问过」 */
    suspend fun askOnce(item: String, ledger: Ledger, asker: PermGuide.Asker): PermGuide.Reply {
        val guideRecords = object : PermGuide.Io {
            override fun guided(item: String) = ledger.guided(item)
            override fun markGuided(item: String) = ledger.markGuided(item)
        }
        val recordingAsker = object : PermGuide.Asker by asker {
            override suspend fun dialog(onShown: () -> Unit) = asker.dialog { onShown(); ledger.markSystemAsked(item) }
        }
        return PermGuide.askOnce(item, guideRecords, recordingAsker)
    }

    /** 系统框弹出来了：两份记录一起记 */
    fun recordDialogShown(items: Collection<String>, ledger: Ledger) = items.forEach { item ->
        ledger.markGuided(item)
        ledger.markSystemAsked(item)
    }

    suspend fun refresh(refresher: Refresher) {
        runCatching { refresher.refreshHealth() }
        refresher.reportToCore()
    }

    /** 「去开启」这一项怎么开 */
    sealed interface TurnOn {
        /** 弹系统授权框；[item] 可能和点的那一行不同（后台定位要先有前台定位） */
        data class Dialog(val item: String) : TurnOn
        /** 系统不再弹框（拒绝过且不再询问）或系统本来就不给弹：去应用权限页 */
        data object AppDetails : TurnOn
        /** 通知被拒过或关了：去本应用的通知设置 */
        data object NotificationSettings : TurnOn
    }

    /** 运行时权限那几行点「去开启」时走哪条路。[foregroundLocation] 只在问后台定位时有意义：前台定位还没问过就先问前台定位 */
    fun turnOnRoute(item: String, state: SysPerms.State, sdk: Int, foregroundLocation: SysPerms.State? = null): TurnOn = when (item) {
        "notifications" -> if (state == SysPerms.State.NotDetermined) TurnOn.Dialog(item) else TurnOn.NotificationSettings
        // Android 11+ 系统不为后台定位弹框，只能去设置里选「始终允许」
        "location_always" -> when {
            foregroundLocation == SysPerms.State.NotDetermined -> TurnOn.Dialog("location")
            sdk >= 30 || state != SysPerms.State.NotDetermined -> TurnOn.AppDetails
            else -> TurnOn.Dialog(item)
        }
        // 部分开启（只选了部分照片 / 只给了图片）再点会补问
        "photos" -> if (state == SysPerms.State.NotDetermined || state == SysPerms.State.Approximate) TurnOn.Dialog(item) else TurnOn.AppDetails
        else -> if (state == SysPerms.State.NotDetermined) TurnOn.Dialog(item) else TurnOn.AppDetails
    }

    /** 打开模块时这一项能不能直接弹框（否则走去设置那一步）：有运行时权限、没被拒到系统不再弹（要靠 asked.<项> 才判得出）；
     *  后台定位 Android 11+ 系统不弹框，只能去设置选「始终允许」 */
    fun byDialog(item: String, state: SysPerms.State, sdk: Int, hasRuntimePermissions: Boolean): Boolean =
        hasRuntimePermissions && !(item == "location_always" && sdk >= 30) && state != SysPerms.State.Denied

    // ---------------- 接到真的系统 ----------------

    /** 等系统框的时间按 Core 剩下的预算给，留这么多回传结果 */
    private const val DIALOG_RESULT_MARGIN_MS = 2_000L

    fun ledger(ctx: Context): Ledger = object : Ledger {
        private val guideRecords = PermGuide.io(ctx)
        private val app = ctx.applicationContext
        override fun guided(item: String) = guideRecords.guided(item)
        override fun markGuided(item: String) = guideRecords.markGuided(item)
        override fun markSystemAsked(item: String) = SysPerms.markAsked(app, item)
    }

    suspend fun askOnDemand(
        ctx: Context, ledger: Ledger, broker: PermissionBroker, notifier: Notifier,
        item: String, label: String, perms: List<String>, anyOf: Boolean, remainingMs: suspend () -> Long,
    ): PermGuide.Reply = askOnce(item, ledger, systemAsker(broker, notifier, item, label, perms, anyOf, remainingMs))

    private fun systemAsker(
        broker: PermissionBroker, notifier: Notifier, item: String, label: String,
        perms: List<String>, anyOf: Boolean, remainingMs: suspend () -> Long,
    ) = object : PermGuide.Asker {
        // 全都要的那几类（通讯录读写、短信收读）按权限页那一行的整组申请：还是同一个系统框，给了以后权限页那一行和报给 Core 的状态才是「已开」。
        // 任一即可的（定位、照片）调用方自己列的就是整组
        private val wanted = if (anyOf) perms else (perms + SysPerms.runtimePerms(item)).distinct()
        override fun foreground() = broker.uiAttached && !AppLock.locked.value
        override suspend fun dialog(onShown: () -> Unit) = broker.ensure(wanted, anyOf, remainingMs() - DIALOG_RESULT_MARGIN_MS, onShown)
        override fun dialogOpen() = broker.dialogOpen(wanted)
        override fun canNotify() = notifier.canAsk()
        override fun notifyUser() = notifier.permissionAsk(label, item, wanted.toTypedArray(), anyOf)
        override fun granted(item: String) = SysPerms.runtimePerms(item).all(broker::granted)
    }

    /** 自己持有系统框启动器的界面：框要弹出来了 */
    fun dialogShown(ctx: Context, items: Collection<String>) = recordDialogShown(items, ledger(ctx))

    /** 系统框结果回来了、只知道系统权限名时：按权限名反查是哪几行，记系统层「问过」 */
    fun recordSystemDialog(ctx: Context, systemPermissions: Array<String>) = SysPerms.markAskedPerms(ctx.applicationContext, systemPermissions)

    /** 把用户带去系统设置页开这一项：算主动问过 */
    fun settingsVisited(ctx: Context, item: String) = PermGuide.io(ctx).markGuided(item)

    private fun androidRefresher(app: Context, graph: dev.yoli.pam.Graph) = object : Refresher {
        override suspend fun refreshHealth() = SysPerms.refreshHealth(app)
        override fun reportToCore() {
            graph.reportPermissions(); graph.reportCapabilities()
            DataSourceWatchers.syncLater(app)
        }
    }

    /** 在调用方的协程里刷新（之后要按新状态接着走的界面用这个） */
    suspend fun refreshNow(ctx: Context) {
        val graph = App.graphIfBuilt() ?: return
        refresh(androidRefresher(ctx.applicationContext, graph))
    }

    /** 主线程回调里用：后台刷新 */
    fun refreshAfterChange(ctx: Context) {
        val graph = App.graphIfBuilt() ?: return
        val app = ctx.applicationContext
        graph.scope.launch { refresh(androidRefresher(app, graph)) }
    }
}
