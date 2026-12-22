// 系统授权什么时候要、要几次。每一项全程只主动问一次，升级后不再因为版本号变了重复要
// （用户 2026-11-11：「你还是在反复去要权限，为什么不能像 mika 一样直接获取」——问过/跳过的项以后不再弹，只在 设置 › 权限 显示状态和「去开启」）。
// 受限模式（默认，SystemGrantPolicy.userOnlySystemGrants；用户 2026-11-30：「首开就两个，其他都是用到的时候再要」）：
// A. 首次打开只要两项：通知（FIRST_RUN_DIRECT，弹系统框）和后台运行（FIRST_RUN_SETTINGS：电池不优化，小米 / HyperOS 另加自启动）。
//    不推无线调试配对，日历、通讯录、照片、定位、短信、通知使用权、无障碍等一项都不在首启要。
// B. 其余运行时权限在节点命令第一次用到时才问（NodeCtx.need → askOnce）：App 在前台、没被应用锁挡着就弹系统框；否则发一条
//    「Familiar 想用<功能>，点这里允许」通知（点了进 App 弹框），命令回 permission_denied 并说明已发通知。
// C. 每项只问这一次：框真的弹出来、或通知真的发出去，才记 guided_v.<项>；记了以后命令只回 permission_denied、让用户去 设置 › 权限 开，
//    不再弹框也不再发通知。没问到（通知被关、框没弹出来）不记，下次用到再问。和首启、设置页共用同一份记录，旧版首启问过的项这里也不再问。
// 无限制模式（appMayChangeSystemGrants）保留下面的旧流程，用到时不临时问（NodeCtx.need 直接回 permission_denied）：
// 0. Android 12+ 主路径只有一步「开启无线调试并配对」（oneStep）：配对后 Familiar 用 shell 自己开齐，跑完只对确实没开成的走下面两步；不愿意配对的直接走下面两步。
// 1. DIRECT 能弹系统框的，一次 requestPermissions 批量申请；系统不再弹框（被拒两次）的，引导页多一项 APP_PERMS 去应用权限页开；
// 2. SETTINGS 要去系统设置开的，紧接着一页式引导逐项跳转，回来自动跳下一项（ui/PermGuideHost.kt）；Android 12+ 多一项「无线调试配对」（PHONE_SHELL）；小米 / HyperOS 多一项
//    「小米专有权限」（通知类短信、后台弹出界面、锁屏显示在同一页，一次开齐）+ 自启动。小米的「锁屏通知」「悬浮通知」不进引导，只在 设置 › 权限 列一行（见 MIUI_NOTIF）。
// 申请过、跳转过、或在引导页点了跳过 / 完成，就记 guided_v.<项>：这一项以后（含升级后）都不再自动弹，只有用户在 设置 › 权限 点「去开启」才再走。
// 这版升级后仍要的只有「还从没引导过的新项」（比如某版新增的权限），不会把老用户已处理过或明确跳过的项再抛一遍
// （推翻 bugs-0.3.9.2 P1 的「升级后对还缺的再问一轮」：那条导致了用户看到的反复要权限；现在缺的项改为只在权限页被动显示）。
// 项名同权限页系统授权那一行的 key（SysPerms）。
// 规则部分是纯逻辑，测试：android/app/src/test/java/dev/yoli/pam/node/PermGuideTest.kt
package dev.yoli.pam.node

import android.app.AppOpsManager
import android.content.Context
import android.content.pm.PackageInstaller
import android.os.Build
import android.os.Process
import android.provider.Settings

object PermGuide {
    /** 能直接弹系统框的项，按这个顺序一起申请（系统依次弹框） */
    val DIRECT = listOf("notifications", "sms", "sms_send", "contacts", "calendar", "call_log", "phone_call", "photos", "location", "microphone")
    const val NOTIF_ACCESS = "notifications_access"
    const val USAGE = "usage_access"
    const val BATTERY = "background"
    const val A11Y = "accessibility"
    /** 小米 / HyperOS 的「通知类短信」（SmsAccess）：只在小米手机上列，跳安全中心的应用权限页 */
    const val MIUI_SMS = "miui_notif_sms"
    /** 小米 / HyperOS 默认关着的「锁屏通知」「悬浮通知」（bugs-0.3.9.1 N6、N7）：只在小米手机的 设置 › 权限 列一行，点了跳本应用的通知设置；不进首次引导。
     *  这两个开关存在系统界面（com.android.systemui）自己的 app_notification 偏好里，读写都只能走 content://statusbar.notification，
     *  要 com.android.systemui.permission.NOTIFICATION（signature|privileged）——Familiar 读不到，shell（uid 2000）也没有这项授权、替用户开不了
     *  （2026-11-11 真机实测 SecurityException，见 status/batch-release/perm-zero-touch.md）。既然 Familiar 自己开不了，就不拿它拦首屏 */
    const val MIUI_NOTIF = "miui_notif_lock"
    /** 小米 / HyperOS 的「后台弹出界面」+「自启动」（MiuiPerms）；别的手机不列。引导页里这一项同时管通知类短信和锁屏显示（同一页） */
    const val MIUI_POPUP = "miui_background_popup"
    /** 小米 / HyperOS 的「锁屏显示」（MiuiPerms.OP_LOCKSCREEN）：只在权限页单列一行，引导页并在 MIUI_POPUP 里 */
    const val MIUI_LOCKSCREEN = "miui_lockscreen"
    /** 「无线调试配对」（hands/shell/ShellChannel，Android 12+）：配对一次后手机操作走 shell 通道的副屏，不占用户屏幕；配对后无障碍由 Familiar 自己打开，所以排在无障碍前面 */
    const val PHONE_SHELL = "phone_shell"
    /** 批量申请时系统没弹框就直接拒了的（被拒过两次）：去应用权限页开。只在这一轮有这种项时列 */
    const val APP_PERMS = "app_permissions"
    /** 只能去系统设置开的，引导页按这个顺序逐项跳 */
    val SETTINGS = listOf(APP_PERMS, NOTIF_ACCESS, USAGE, BATTERY, PHONE_SHELL, A11Y, MIUI_POPUP)
    /** 小米 / HyperOS 的「自启动」：没开的话 Familiar 被清掉后不会再起来。系统不给读开关，只能跳过去一次 */
    const val MIUI_AUTOSTART = "miui_autostart"
    /** 受限模式首次打开能弹系统框的项：只有通知 */
    val FIRST_RUN_DIRECT = listOf("notifications")
    /** 受限模式首次打开要去系统设置开的项：只留保证后台不被杀所必需的（小米「后台弹出界面」不是必需的，不放这里） */
    val FIRST_RUN_SETTINGS = listOf(BATTERY, MIUI_AUTOSTART)

    /** 旧版引导里自启动并在「小米专有权限」那一项里：那一项走过的老用户，升级后不再单独问一次自启动 */
    private fun firstRunGuided(item: String, io: Io): Boolean =
        io.guided(item) || (item == MIUI_AUTOSTART && io.guided(MIUI_POPUP))

    /** 受限模式首次打开要弹框的项 */
    fun firstRunDirect(applicable: (String) -> Boolean, granted: (String) -> Boolean, io: Io): List<String> =
        FIRST_RUN_DIRECT.filter { applicable(it) && !granted(it) && !firstRunGuided(it, io) }

    /** 受限模式首次打开引导页要列的项；空 = 不显示引导页 */
    fun firstRunSettings(applicable: (String) -> Boolean, granted: (String) -> Boolean, io: Io): List<String> =
        FIRST_RUN_SETTINGS.filter { applicable(it) && !granted(it) && !firstRunGuided(it, io) }

    /** 受限模式下节点命令缺权限、要问用户时能做的几件事（NodeCtx.need 接上真的系统框和通知；测试里换成假的） */
    interface Asker {
        /** 现在能直接弹系统框：App 在前台、没被应用锁挡着 */
        fun foreground(): Boolean
        /** 弹系统授权框并等结果；框真的弹出来那一刻调 [onShown] */
        suspend fun dialog(onShown: () -> Unit): PermissionBroker.Outcome
        /** 这一项的系统框还开着、用户还没点（上一条命令没等到结果就回去了） */
        fun dialogOpen(): Boolean
        /** 授权通知发得出去（通知权限、渠道、Core 的站外通知设置都没关） */
        fun canNotify(): Boolean
        fun notifyUser()
        /** 权限页那一行的权限给齐了没有 */
        fun granted(item: String): Boolean
    }

    /** 系统框是同一个（同一权限组）的项：读日历的框被拒过，就不再为改日历弹同一个框 */
    private val SAME_DIALOG = listOf(setOf("calendar", "calendar_write"), setOf("sms", "sms_send"))

    /** 这一条命令怎么回 */
    enum class Reply {
        /** 权限有了，照常执行 */
        Proceed,
        /** 这次发了授权通知：回 permission_denied，说明已发通知 */
        NotificationSent,
        /** 系统框开着、用户还没点：回 permission_denied，让用户看一下手机 */
        AwaitingAnswer,
        /** 问过了（或这次没问到）：回 permission_denied，让用户去 设置 › 权限 开 */
        Denied,
    }

    /** 用到时问一次。「问过」只在框真的弹出来、或通知要发出去时才记：没问到就不占掉这唯一的一次 */
    suspend fun askOnce(item: String, io: Io, asker: Asker): Reply {
        // 同组的另一项问过、用户没给，也算这一项问过；那一项给了的话系统会直接把这一项一起给、不弹框，照常申请
        val asked = io.guided(item) || SAME_DIALOG.filter { item in it }.flatten().any { it != item && io.guided(it) && !asker.granted(it) }
        if (asked) return if (asker.dialogOpen()) Reply.AwaitingAnswer else Reply.Denied
        if (asker.foreground()) when (asker.dialog { io.markGuided(item) }) {
            PermissionBroker.Outcome.Granted -> return Reply.Proceed
            PermissionBroker.Outcome.Refused -> return Reply.Denied
            PermissionBroker.Outcome.NoAnswer -> return Reply.AwaitingAnswer
            PermissionBroker.Outcome.NotShown -> Unit // 刚好退到后台、被应用锁或前一个框挡住：改发通知
        }
        if (!asker.canNotify()) return Reply.Denied
        io.markGuided(item) // 先记再发：记完进程被杀最多是少问一次，反过来会把划掉的通知再发一遍
        asker.notifyUser()
        return Reply.NotificationSent
    }

    /** 批量申请多快回来算系统没弹框（人看一眼框再点至少要这么久） */
    const val AUTO_DENY_MS = 700L

    /** 这一项引导过没有：有任何引导记录（这版的 guided_v.<项> = versionCode，或旧版的 Boolean true）就算引导过，之后（含升级后）都不再自动弹。
     *  [build] 不再参与判断，只保留参数签名——升级不改变「引导过」的结论（用户要求：别再因为换了版本号反复要权限）。 */
    @Suppress("UNUSED_PARAMETER")
    fun guidedNow(item: String, stored: Any?, build: Long): Boolean = stored != null && stored != false

    /** 批量申请回来后，系统根本没弹框就拒了的项（回来得太快、一项也没给）；用户在框里点了拒绝的不算 */
    fun autoDenied(asks: List<String>, granted: (String) -> Boolean, elapsedMs: Long): List<String> {
        val missing = asks.filterNot(granted)
        return if (elapsedMs < AUTO_DENY_MS && missing.size == asks.size) missing else emptyList()
    }

    /** 小米专有权限一项开齐了没有：后台弹出界面、锁屏显示都允许，通知类短信没被明确拒（读不到算过） */
    fun miuiExtrasOn(popup: Boolean?, lockscreen: Boolean?, notifSms: Boolean?): Boolean =
        popup == true && lockscreen == true && notifSms != false

    /** 引导页一行的开关状态。Unknown = 系统不给 Familiar 读这个开关：不能写「没开」（bugs-0.3.9.3 A2：用户开了也变不成「已开」） */
    enum class State { On, Off, Unknown }

    /** 小米「锁屏通知」「悬浮通知」：HyperOS 把应用级这两个开关存在系统界面自己的库里，渠道字段（重要程度、锁屏可见性）不跟着变，
     *  应用读不到。读得到的只有：应用通知总开关、「到点提醒」「审批请求」两个渠道够不够悬浮（重要程度「紧急」）、系统「锁屏显示通知」总开关。
     *  其中任何一项关着就确定是 Off；都开着也只能算 Unknown */
    fun notifLockState(appNotif: Boolean, keyChannelsHeadsUp: Boolean, lockscreenGlobal: Boolean?): State =
        if (!appNotif || !keyChannelsHeadsUp || lockscreenGlobal == false) State.Off else State.Unknown

    /** 引导页「小米专有权限」一行：三项（通知类短信、锁屏显示、后台弹出界面）都读得到且都开 = On；有一项明确关着 = Off；其余 Unknown */
    fun miuiExtrasState(popup: Boolean?, lockscreen: Boolean?, notifSms: Boolean?): State {
        val all = listOf(popup, lockscreen, notifSms)
        return when {
            all.any { it == false } -> State.Off
            all.all { it == true } -> State.On
            else -> State.Unknown
        }
    }

    /** 引导页每行右边的字：On「已开启」；没去过「去开启」；去过但确定没开「没开」；去过但读不到「已去看过」 */
    enum class RowStatus { TurnOn, On, NotOn, Seen }

    fun rowStatus(state: State, visited: Boolean): RowStatus = when {
        state == State.On -> RowStatus.On
        !visited -> RowStatus.TurnOn
        state == State.Unknown -> RowStatus.Seen
        else -> RowStatus.NotOn
    }

    /** 引导页开头那句：这一轮真的弹过系统授权框才说「除了刚才弹出的授权框」（bugs-0.3.9.3 A4：一个框都没弹也这么写）。
     *  asked = 这一轮批量申请了几项；autoDenied = 其中系统没弹框就直接拒了的 */
    fun promptsShown(asked: Int, autoDenied: Int): Boolean = asked > 0 && autoDenied < asked
    /** Familiar 自己的无障碍服务（读屏、点按、打开 App 的手机操作器）；系统里登记为「<applicationId>/<这个类名>」，cn 包是
     *  dev.yoli.pam/dev.yoli.pam.accessibility.PamAccessibilityService，global 包是 dev.yoli.pam.global/同一类名 */
    const val A11Y_SERVICE = "dev.yoli.pam.accessibility.PamAccessibilityService"

    fun a11yComponent(pkg: String) = "$pkg/$A11Y_SERVICE"

    /** ENABLED_ACCESSIBILITY_SERVICES（「包名/类名」用冒号连起来，类名可能写成以 . 开头的短名）里有没有 Familiar 自己的服务 */
    fun a11yOn(enabled: String?, pkg: String): Boolean = enabled.orEmpty().split(':').map { it.trim() }.any {
        it.equals(a11yComponent(pkg), ignoreCase = true) || it.equals("$pkg/.accessibility.PamAccessibilityService", ignoreCase = true)
    }

    /** 报给 Core 的 permissions.accessibility：服务连上了才是 granted；系统设置里开着、服务却没连上（被系统杀了 / 出了故障）也报 denied——
     *  只看设置会和实际对不上：11-12 K20 报已开，派过去一步没做就「无障碍服务没开」，白等 54 秒才换手机。
     *  「开着但没连上」不另起取值：旧 Core 的 node.register 不认就整份拒收；细分由 phone.task.status 的 a11y 报。 */
    fun a11yWire(enabled: Boolean, connected: Boolean): String = if (connected) "granted" else "denied"

    /** 首次打开的引导走哪条路。主路径只有一步：开启无线调试并配对，配对后 Familiar 用 shell 自己把权限开齐（hands/shell/ShellGrants.kt，照 Mika）；
     *  不愿意配对（点过「逐项手动开」）、系统低于 Android 12、或者什么都不缺时，走原来的逐项引导 */
    fun oneStep(supported: Boolean, shellRunning: Boolean, declinedPairing: Boolean, missingAny: Boolean): Boolean =
        supported && !shellRunning && !declinedPairing && missingAny

    /** shell 开权限这一轮跑完后去哪：有被小米「USB 调试（安全设置）」挡住的 → 先提示开那个开关再试一次；否则进逐项引导（只会列出确实没开成的） */
    enum class AfterGrant { RetryMiuiSecurity, Manual }

    fun afterGrant(blockedByMiuiSecurity: Boolean, alreadyRetried: Boolean): AfterGrant =
        if (blockedByMiuiSecurity && !alreadyRetried) AfterGrant.RetryMiuiSecurity else AfterGrant.Manual

    /** 「开启无线调试并配对」那一页的四步（系统本身要求的顺序）：连点版本号 → 连上 Wi-Fi → 打开无线调试 → 用配对码配对（含填码）。 */
    enum class PairStep { Dev, Wifi, Wireless, Pair }

    /** 页面上的五行：「配对」和「填码」是同一步里先后做的两句话，一起打勾 */
    enum class PairLine { Dev, Wifi, Wireless, Pair, Code }

    enum class Mark { Done, Current, Todo }

    /**
     * 每步现在做完没有，页面每秒读一次系统开关自动打勾：
     * 配上了（[paired]）或助手已在跑（[running]）= 全做完；否则按顺序，第一个没做完的是当前步，之后都是待做。
     * 做没做完 = 系统读到了 || 用户点了「我已经打开了」（[manualDone]，系统读不准的手机上的逃生口）。
     * 开发者选项关着时无线调试的值作废（关掉它系统会把无线调试一起关）；Wi-Fi 要连着才能开无线调试。
     */
    fun pairMarks(devOptions: Boolean, wifi: Boolean, wirelessDebugging: Boolean, paired: Boolean, running: Boolean,
                  manualDone: Set<PairStep> = emptySet()): Map<PairStep, Mark> {
        if (paired || running) return PairStep.entries.associateWith { Mark.Done }
        val done = mapOf(
            PairStep.Dev to (devOptions || PairStep.Dev in manualDone),
            PairStep.Wifi to (wifi || PairStep.Wifi in manualDone),
            PairStep.Wireless to ((devOptions && wirelessDebugging) || PairStep.Wireless in manualDone),
            PairStep.Pair to false,
        )
        val current = PairStep.entries.first { done.getValue(it).not() }
        return PairStep.entries.associateWith { if (done.getValue(it)) Mark.Done else if (it == current) Mark.Current else Mark.Todo }
    }

    /** 页面上要列的行和各自的状态；[devShown]、[wifiShown]：进这一页时这一步本来就做完了的不列（只有刚才才做完的才留着打勾） */
    fun pairLines(devShown: Boolean, wifiShown: Boolean, marks: Map<PairStep, Mark>): List<Pair<PairLine, Mark>> = listOfNotNull(
        (PairLine.Dev to marks.getValue(PairStep.Dev)).takeIf { devShown },
        (PairLine.Wifi to marks.getValue(PairStep.Wifi)).takeIf { wifiShown },
        PairLine.Wireless to marks.getValue(PairStep.Wireless),
        PairLine.Pair to marks.getValue(PairStep.Pair),
        PairLine.Code to marks.getValue(PairStep.Pair),
    )

    /** 助手没起来时，最可能卡在哪一步（页面上点出来）：无线调试被关 / 没 Wi-Fi；配对没成或失效 → 配对；其它（连接中）不下结论 */
    fun stuckAt(wirelessOff: Boolean, failed: Boolean, wifi: Boolean): PairStep? = when {
        wirelessOff -> if (wifi) PairStep.Wireless else PairStep.Wifi
        failed -> PairStep.Pair
        else -> null
    }

    /** 无障碍这一行：出现、默认可跳过（不点也往下走，配对后 Familiar 自己会开），开了就打勾；永远不是「当前步」 */
    fun a11yMark(on: Boolean): Mark = if (on) Mark.Done else Mark.Todo

    interface Io {
        fun guided(item: String): Boolean
        fun markGuided(item: String)
    }

    /** 这次要批量申请的项：这台手机上用得上（applicable）、系统没给、没申请过 */
    fun directAsks(applicable: (String) -> Boolean, granted: (String) -> Boolean, io: Io): List<String> =
        DIRECT.filter { applicable(it) && !granted(it) && !io.guided(it) }

    /** 引导页要列的项；空 = 不显示引导页 */
    fun settingsTodo(applicable: (String) -> Boolean, granted: (String) -> Boolean, io: Io): List<String> =
        SETTINGS.filter { applicable(it) && !granted(it) && !io.guided(it) }

    /** 引导页下一项：列表里还没跳过去、也还没开的第一个；null = 都走完了 */
    fun nextStep(todo: List<String>, visited: Set<String>, granted: (String) -> Boolean): String? =
        todo.firstOrNull { it !in visited && !granted(it) }

    /** 「受限制的设置」：Android 13 起，从浏览器 / 文件管理器装的应用，通知使用权和无障碍开关是灰的，要先在应用信息里解锁。
     *  source 是 InstallSourceInfo.packageSource；读不到（null）按可能受限处理，多给一段说明不碍事 */
    fun restricted(sdk: Int, source: Int?): Boolean = sdk >= 33 && when (source) {
        null, PackageInstaller.PACKAGE_SOURCE_DOWNLOADED_FILE, PackageInstaller.PACKAGE_SOURCE_LOCAL_FILE, PackageInstaller.PACKAGE_SOURCE_UNSPECIFIED -> true
        else -> false
    }

    /** 「受限制的设置」锁着没有：系统记的操作模式不是允许就是锁着（API 33+）；读不到这个操作时按安装来源猜 */
    fun restrictedLocked(sdk: Int, opMode: Int?, source: Int?): Boolean = when {
        sdk < 33 -> false
        opMode != null -> opMode != AppOpsManager.MODE_ALLOWED
        else -> restricted(sdk, source)
    }

    fun restrictedLocked(ctx: Context): Boolean {
        val ops = ctx.getSystemService(Context.APP_OPS_SERVICE) as AppOpsManager
        val mode = runCatching { ops.unsafeCheckOpNoThrow("android:access_restricted_settings", Process.myUid(), ctx.packageName) }.getOrNull()
        val source = if (Build.VERSION.SDK_INT >= 33) runCatching { ctx.packageManager.getInstallSourceInfo(ctx.packageName).packageSource }.getOrNull() else null
        return restrictedLocked(Build.VERSION.SDK_INT, mode, source)
    }

    private const val PREFS = "pam_perm_guide"

    fun io(ctx: Context): Io = object : Io {
        private val sp = ctx.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        private val build = runCatching { ctx.packageManager.getPackageInfo(ctx.packageName, 0).longVersionCode }.getOrDefault(0L)
        // 版本号另存 guided_v.<项>：旧键 guided.<项> 是 Boolean，同名改存 Long 的话装回旧版读它会抛 ClassCastException
        override fun guided(item: String) = guidedNow(item, sp.all["guided_v.$item"] ?: sp.all["guided.$item"], build)
        override fun markGuided(item: String) = sp.edit().putLong("guided_v.$item", build).apply()
    }

    /** Familiar 自己的无障碍服务开没开 */
    fun a11yEnabled(ctx: Context): Boolean =
        a11yOn(Settings.Secure.getString(ctx.contentResolver, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES), ctx.packageName)

    fun usageGranted(ctx: Context): Boolean {
        val ops = ctx.getSystemService(Context.APP_OPS_SERVICE) as AppOpsManager
        return ops.unsafeCheckOpNoThrow(AppOpsManager.OPSTR_GET_USAGE_STATS, Process.myUid(), ctx.packageName) == AppOpsManager.MODE_ALLOWED
    }

    fun restricted(ctx: Context, pkg: String): Boolean {
        val source = if (Build.VERSION.SDK_INT >= 33) runCatching { ctx.packageManager.getInstallSourceInfo(pkg).packageSource }.getOrNull() else null
        return restricted(Build.VERSION.SDK_INT, source)
    }
}
