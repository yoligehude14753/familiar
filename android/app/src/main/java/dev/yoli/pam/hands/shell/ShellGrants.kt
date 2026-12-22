// 拿到 shell（无线调试配对过，或电脑 adb 起了助手）后，Familiar 用 shell 一次把自己要的系统授权开齐，用户零点击。
// 做法照 Mika core/shell/RecoveryPermissions.kt（Apache-2.0，commit 7172c91）：命令是原版 `pm grant` / `cmd deviceidle whitelist +包名` /
// `settings put`；「已替用户开过」（applied）和系统里此刻开没开分开记，连接一可用就把还没开过的补上（applyPending），
// 开过之后又关着的是用户自己关的，不再自动打开（升级后也不补）——用户在权限页点那一行才再开；只有系统因长期不用收回的
// （dumpsys 里带 AUTO_REVOKED）照常补回。Mika 只有 4 项能力，这里换成 Familiar 清单里的全部：
// 运行时权限（pm grant）、通知使用权（cmd notification allow_listener）、使用情况访问 / 安装未知应用（appops）、电池白名单、
// 小米 / HyperOS 的私有 appop（通知类短信 10018、锁屏显示 10020、后台弹出界面 10021、读取应用列表 10022、自启动 10008）、
// 小米后台冻结的豁免名单（MIUI_NO_FREEZE）。
// 无障碍和 WRITE_SECURE_SETTINGS 仍在 ShellChannel.grantSelf。每项记成功 / 失败（系统回的第一行），失败的留给权限页那一行手动开。
// 清单和判定是纯逻辑，测试：android/app/src/test/java/dev/yoli/pam/hands/shell/ShellGrantsTest.kt
package dev.yoli.pam.hands.shell

import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import android.os.SystemClock
import android.provider.Settings
import android.util.Log
import kotlinx.coroutines.delay
import dev.yoli.pam.node.HealthPermissions
import dev.yoli.pam.node.MiuiPerms
import dev.yoli.pam.shell.IPamShell
import dev.yoli.pam.ui.ModuleStore
import dev.yoli.pam.ui.SysPerms
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

object ShellGrants {
    private const val TAG = "PamShellGrants"
    private const val PREFS = "shell_grants"
    private const val P = "android.permission."

    /** 权限页没有对应行的两项：安装未知应用（App 内升级不再弹「允许此来源」）、小米的读取应用列表 */
    const val INSTALL = "install_packages"
    const val MIUI_APPS = "miui_installed_apps"
    const val AUTOSTART = "autostart"

    /** 小米 / HyperOS 的后台冻结豁免名单（权限页没有对应行）：把 Familiar 加进去，系统在别的 App 启动时就不再把它整个进程冻住。
     *  机制、名单格式和命令在 [FreezeGuard]（HelperRestore.kt）；助手那边还有一个看守兜底（HelperProcess） */
    const val MIUI_NO_FREEZE = "miui_no_freeze"

    /** 开过也要盯着的项：不在名单里不是用户关的（小米的电量管理在用户改任何应用的省电策略、或重启时会把名单整张重写），
     *  连接可用时发现不在就再加回去 */
    val STICKY = setOf(MIUI_NO_FREEZE)

    /** 一项 = 权限页的一行（[key] 同 SysPerms 的行名）；[commands] 逐条跑，全成才算成 */
    data class Item(val key: String, val commands: List<String>)

    /** [ran] = 这次真的跑了命令（已经开着的不跑）；[note] 是失败时系统回的第一行 */
    data class Result(val key: String, val ok: Boolean, val note: String? = null, val ran: Boolean = true)

    /** 「正在帮你开齐权限… done/total」；[running] 为 false 时 [results] 是这一轮的全部结果 */
    data class Progress(val done: Int, val total: Int, val running: Boolean, val results: List<Result>, val round: Int = 0) {
        val failed: List<Result> get() = results.filterNot { it.ok }
    }

    /** 每行各自要的运行时权限，按这个顺序授（后台定位要排在前台定位后面） */
    private val RUNTIME: List<Pair<String, List<String>>> = listOf(
        "notifications" to listOf("POST_NOTIFICATIONS"),
        "microphone" to listOf("RECORD_AUDIO"),
        "location" to listOf("ACCESS_FINE_LOCATION", "ACCESS_COARSE_LOCATION"),
        "location_always" to listOf("ACCESS_BACKGROUND_LOCATION"),
        "calendar" to listOf("READ_CALENDAR"),
        "calendar_write" to listOf("WRITE_CALENDAR"),
        "contacts" to listOf("READ_CONTACTS", "WRITE_CONTACTS"),
        "sms" to listOf("READ_SMS", "RECEIVE_SMS", "RECEIVE_MMS"),
        "sms_send" to listOf("SEND_SMS"),
        "call_log" to listOf("READ_CALL_LOG"),
        "phone_call" to listOf("CALL_PHONE"),
        "photos" to listOf("READ_MEDIA_IMAGES", "READ_MEDIA_VIDEO", "READ_MEDIA_AUDIO", "READ_EXTERNAL_STORAGE", "ACCESS_MEDIA_LOCATION"),
    )

    /** 这个系统版本上有没有这条权限（没有的不授，免得白记一条失败） */
    private fun exists(perm: String, sdk: Int): Boolean = when (perm.removePrefix(P)) {
        "POST_NOTIFICATIONS", "READ_MEDIA_IMAGES", "READ_MEDIA_VIDEO", "READ_MEDIA_AUDIO" -> sdk >= 33
        "READ_EXTERNAL_STORAGE" -> sdk < 33
        "ACCESS_BACKGROUND_LOCATION", "ACCESS_MEDIA_LOCATION" -> sdk >= 29
        else -> true
    }

    /** 写日历、写通讯录归「邮件、日历和联系人」（accounts，默认关）：模块没确定开着时自动开齐不碰它们（T-107） */
    val ACCOUNTS_WRITES = setOf("WRITE_CALENDAR", "WRITE_CONTACTS")

    /**
     * 这台手机上要开的全部项。[declared] 是清单里声明的权限（没声明的 pm grant 一定失败，不列）；
     * [listener] 是通知使用权服务的完整组件名（包名/类名）；[writes] 为 false 时不列 [ACCOUNTS_WRITES]。
     */
    fun plan(pkg: String, sdk: Int, miui: Boolean, declared: Set<String>, listener: String, writes: Boolean = true): List<Item> {
        fun grant(perm: String) = "pm grant $pkg $perm"
        val runtime = RUNTIME.map { (key, perms) ->
            Item(key, perms.filter { writes || it !in ACCOUNTS_WRITES }.map { P + it }.filter { it in declared && exists(it, sdk) }.map(::grant))
        }
        val health = Item("health", declared.filter { it.startsWith("${P}health.") }.sorted().map(::grant))
        val special = listOf(
            Item("notifications_access", listOf("cmd notification allow_listener $listener")),
            Item("usage_access", listOf("appops set $pkg GET_USAGE_STATS allow")),
            Item("background", listOf("cmd deviceidle whitelist +$pkg")),
            Item(INSTALL, if ("${P}REQUEST_INSTALL_PACKAGES" in declared) listOf("appops set $pkg REQUEST_INSTALL_PACKAGES allow") else emptyList()),
        )
        val xiaomi = if (!miui) emptyList() else listOf(
            Item("miui_notif_sms", listOf(miuiOp(pkg, 10018))),
            Item("miui_lockscreen", listOf(miuiOp(pkg, MiuiPerms.OP_LOCKSCREEN))),
            Item("miui_background_popup", listOf(miuiOp(pkg, MiuiPerms.OP_BACKGROUND_START_ACTIVITY))),
            Item(MIUI_APPS, listOf(miuiOp(pkg, 10022))),
            Item(AUTOSTART, listOf(miuiOp(pkg, 10008))),
            Item(MIUI_NO_FREEZE, listOf(FreezeGuard.listCommand(pkg))),
        )
        return (runtime + health + special + xiaomi).filter { it.commands.isNotEmpty() }
    }

    private fun miuiOp(pkg: String, op: Int) = "appops set $pkg $op allow"

    /** 连接可用时要补的：清单里还没替用户开过的（Mika RecoveryConsent.pending）。开过的不再碰：现在关着就是用户自己关的 */
    fun pending(plan: List<Item>, applied: Set<String>): List<Item> = plan.filter { it.key !in applied }

    /** 连接可用时这一轮要做的：还没替用户开过的，加上开过、此刻确定关着（[offNow]）而且不是用户关的——
     *  系统「长期不用自动收回权限」收回的（[revoked]）和盯着的项（STICKY）。升级不再是补开的理由：开过又关着的其余项都是用户自己关的 */
    fun autoTodo(plan: List<Item>, applied: Set<String>, offNow: Set<String>, revoked: Set<String> = emptySet(), broken: Set<String> = emptySet()): List<Item> =
        plan.filter { it.key !in applied || it.key in broken || (it.key in offNow && (it.key in revoked || it.key in STICKY)) }

    /** 开过、此刻关着、又不是系统收回的：用户自己关的，Familiar 不会再开（权限页那一行写明） */
    fun userOff(applied: Set<String>, offNow: Set<String>, revoked: Set<String>): Set<String> =
        (applied intersect offNow) - revoked - STICKY

    /** `dumpsys package <包>` 里 granted=false 且带 AUTO_REVOKED 标记的权限名（去掉前缀）：系统因长期不用收回的。
     *  用户在设置里关的只带 USER_SET / USER_FIXED，不带这个标记 */
    fun autoRevokedPerms(dumpsys: String?): Set<String> = dumpsys.orEmpty().lineSequence()
        .map { it.trim() }
        .filter { it.startsWith(P) && it.contains("granted=false") && it.contains("AUTO_REVOKED") }
        .map { it.substringBefore(':').removePrefix(P) }.toSet()

    /** 一行里任一条权限被系统收回，这一行就算系统收回的 */
    fun revokedKeys(plan: List<Item>, perms: Set<String>): Set<String> = RUNTIME.filter { (key, ps) ->
        plan.any { it.key == key } && ps.any { it in perms }
    }.map { it.first }.toSet()

    /**
     * 一行运行时权限是不是处在用户在系统界面里选不出来的半开状态（[granted]：这一行各权限去掉前缀后给没给）——那不是用户关的，
     * 每次连上都补：位置只有精确没有大致（只开大致是用户的选择，不算）；通讯录、短信这类同组的几项只给了一部分。
     * 照片除外：只给图片、只选部分照片都是用户能选的。
     */
    fun brokenGrant(key: String, granted: Map<String, Boolean>): Boolean = when (key) {
        "photos" -> false
        "location" -> granted["ACCESS_FINE_LOCATION"] == true && granted["ACCESS_COARSE_LOCATION"] == false
        else -> granted.size > 1 && granted.values.any { it } && granted.values.any { !it }
    }

    private fun brokenNow(ctx: Context, plan: List<Item>): Set<String> {
        val keys = plan.map { it.key }.toSet()
        return RUNTIME.filter { (key, _) -> key in keys }.mapNotNull { (key, perms) ->
            val declared = plan.first { it.key == key }.commands.map { it.substringAfterLast(' ').removePrefix(P) }.toSet()
            val granted = perms.filter { it in declared }.associateWith { ctx.checkSelfPermission(P + it) == PackageManager.PERMISSION_GRANTED }
            key.takeIf { brokenGrant(key, granted) }
        }.toSet()
    }

    /** `appops get <包> <op>` 的输出里这个 op 是不是 allow；看不出来为 null */
    fun appOpAllowed(output: String?, op: Int): Boolean? {
        val line = output?.lineSequence()?.firstOrNull { it.contains("($op)") || it.trimStart().startsWith("$op:") } ?: return null
        val mode = line.substringAfter(':').trim().substringBefore(';').trim()
        return when (mode) { "allow" -> true; "ignore", "deny", "default", "foreground" -> false; else -> null }
    }

    /** 一项的结论：命令全成、而且读得到状态时确实开了（[on] 为 null = 读不到，只看命令）。`appops set` 写不进去时也回 0，所以要回读 */
    fun verdict(exitOk: Boolean, on: Boolean?): Boolean = exitOk && on != false

    /** 命令成功后回读的一次判定：true = 已开（收工）；false = 命令没成功（收工，失败）；null = 命令成功但这一项还没见到开（设置可能还没落盘，继续轮询）。
     *  读不到状态（on==null，如小米自启动 / 读应用列表）只认命令成功，直接算开。 */
    fun readbackDone(exitOk: Boolean, on: Boolean?): Boolean? = when {
        !exitOk -> false
        on == true || on == null -> true
        else -> null
    }

    /** reconcile 要不要纠正这一项：系统此刻确实开着（onNow==true），而之前没记成开过、或还留着失败记录 */
    fun needsReconcile(onNow: Boolean?, applied: Boolean, hasFail: Boolean): Boolean = onNow == true && (!applied || hasFail)

    /** 命令成功后回读的总时长、每次间隔：`cmd notification allow_listener` 等命令返回时系统设置可能还没落盘，
     *  立刻回读会读到旧值误判失败，轮询到 [READBACK_MS] 为止 */
    const val READBACK_MS = 2_500L
    private const val READBACK_POLL_MS = 300L

    /** 系统回的话里取第一行非空的，最多 200 字 */
    fun firstLine(output: String?): String? = output?.lineSequence()?.map { it.trim() }?.firstOrNull { it.isNotEmpty() }?.take(200)

    /** 小米 / HyperOS 没开「USB 调试（安全设置）」时 shell 授权会被拒（SecurityException）：权限页提示先去开它 */
    fun needsMiuiSecurity(note: String?): Boolean =
        note != null && (note.contains("SecurityException") || note.contains("GRANT_RUNTIME_PERMISSIONS") || note.contains("MANAGE_APP_OPS_MODES"))

    private val lock = Mutex()
    private val _progress = MutableStateFlow<Progress?>(null)
    /** 最近一轮的进度和结果；还没跑过为 null */
    val progress: StateFlow<Progress?> = _progress.asStateFlow()

    private fun prefs(ctx: Context) = ctx.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    fun applied(ctx: Context): Set<String> = prefs(ctx).getStringSet("applied", emptySet()).orEmpty().toSet()

    /** 上次没开成的项和原因（权限页那一行下面说一句）；之后开成了就去掉 */
    fun failures(ctx: Context): Map<String, String> =
        prefs(ctx).all.filterKeys { it.startsWith("fail.") }.mapKeys { it.key.removePrefix("fail.") }.mapValues { it.value.toString() }

    /** 上一轮认定是用户自己关的项（开过、关着、不是系统收回的）；之后再开着了就去掉 */
    fun userOff(ctx: Context): Set<String> = prefs(ctx).getStringSet("user_off", emptySet()).orEmpty().toSet()

    /** 逐单元的账（GrantLedger.kt）存在这里；旧版按行名记的 auto_opened 第一次读时迁移过来、随即删掉 */
    private const val KEY_LEDGER = "ledger"
    private const val KEY_LEGACY_AUTO_OPENED = "auto_opened"
    private val ledgerLock = Any()

    /** Familiar 替用户开过的授权单元（关无限制模式时据此逐单元收回） */
    fun ledger(ctx: Context): Set<LedgerEntry> = synchronized(ledgerLock) {
        val p = prefs(ctx)
        val legacy = p.getStringSet(KEY_LEGACY_AUTO_OPENED, null)
        val stored = p.getStringSet(KEY_LEDGER, emptySet()).orEmpty().mapNotNull(GrantLedger::decode).toSet()
        if (legacy == null) return stored
        val migrated = stored + GrantLedger.migrateLegacy(legacy.toSet(), plan(ctx))
        p.edit().putStringSet(KEY_LEDGER, migrated.map(GrantLedger::encode).toSet()).remove(KEY_LEGACY_AUTO_OPENED).commit()
        Log.i(TAG, "ledger migrated from rows=$legacy to ${migrated.size} units (${migrated.count { !it.certain }} uncertain)")
        migrated
    }

    private fun updateLedger(ctx: Context, change: (Set<LedgerEntry>) -> Set<LedgerEntry>) = synchronized(ledgerLock) {
        val now = ledger(ctx)
        val next = change(now)
        if (next != now) prefs(ctx).edit().putStringSet(KEY_LEDGER, next.map(GrantLedger::encode).toSet()).commit()
    }

    /** 配对后 Familiar 自动替用户开过的行（权限页「配对后自动开启的」列它们，用户逐项可关）：账上有这一行的单元就算 */
    fun autoOpened(ctx: Context): Set<String> = GrantLedger.items(ledger(ctx)).toSet()

    /** 关掉无限制模式收回之后：这些单元不再算 Familiar 开的（收回了的、本来就关着的、要用户自己去关的都一样），下次关模式不再碰 */
    fun forgetUnits(ctx: Context, units: Set<GrantUnit>) = updateLedger(ctx) { entries -> entries.filterNot { it.unit in units }.toSet() }

    /** 一个授权单元现在开没开；读不到为 null。运行时权限逐条读（健康连接问 Health Connect）；一行只有一条命令的（appop、通知使用权、电池白名单…）行就是单元，读整行 */
    internal suspend fun unitOn(ctx: Context, unit: GrantUnit, sh: IPamShell? = null): Boolean? {
        if (unit.grant.startsWith(GrantLedger.LEGACY_PREFIX)) return null
        val perm = GrantLedger.runtimePermission(unit.grant)
        return when {
            perm == null -> on(ctx, unit.item, sh)
            perm.startsWith("${P}health.") -> if (!SysPerms.healthAvailable(ctx)) null
                else runCatching { perm in HealthPermissions.client(ctx).permissionController.getGrantedPermissions() }.getOrNull()
            else -> ctx.checkSelfPermission(perm) == PackageManager.PERMISSION_GRANTED
        }
    }

    private fun record(ctx: Context, r: Result) {
        val p = prefs(ctx)
        val e = p.edit()
        if (r.ok) e.putStringSet("applied", applied(ctx) + r.key).putStringSet("user_off", userOff(ctx) - r.key).remove("fail.${r.key}")
        else e.putString("fail.${r.key}", r.note ?: "")
        e.apply()
    }

    fun plan(ctx: Context, writes: Boolean = true): List<Item> {
        val declared = runCatching {
            ctx.packageManager.getPackageInfo(ctx.packageName, PackageManager.GET_PERMISSIONS).requestedPermissions?.toSet()
        }.getOrNull().orEmpty()
        val listener = dev.yoli.pam.notify.SystemPerms.listenerComponent(ctx).flattenToString()
        return plan(ctx.packageName, Build.VERSION.SDK_INT, MiuiPerms.isMiui(), declared, listener, writes)
    }

    /** 小米私有 appop 里 Familiar 自己读不到的两项，有 shell 时用 `appops get` 读 */
    private val SHELL_READ_OPS = mapOf(MIUI_APPS to 10022, AUTOSTART to 10008)

    /** 这一项现在开没开；读不到为 null。[sh] 在时小米自启动 / 读应用列表也读得到 */
    internal suspend fun on(ctx: Context, key: String, sh: IPamShell? = null): Boolean? = when (key) {
        "health" -> if (!SysPerms.healthAvailable(ctx)) null else runCatching { HealthPermissions.granted(ctx).containsAll(HealthPermissions.ALL) }.getOrNull()
        INSTALL -> runCatching { ctx.packageManager.canRequestPackageInstalls() }.getOrNull()
        MIUI_APPS, AUTOSTART -> sh?.let { s ->
            val op = SHELL_READ_OPS.getValue(key)
            runCatching { appOpAllowed(s.runCommand("appops get ${ctx.packageName} $op").getString("output"), op) }.getOrNull()
        }
        MIUI_NO_FREEZE -> runCatching { FreezeGuard.listed(Settings.System.getString(ctx.contentResolver, FreezeGuard.LIST_KEY), ctx.packageName) }.getOrNull()
        else -> stateOn(key, SysPerms.state(ctx, key))
    }

    /** 权限页的状态折成「开没开」：只给大致位置是用户的选择，算开、不再补精确；「只开了图片」仍算没开齐，接着授 */
    fun stateOn(key: String, st: SysPerms.State): Boolean? = when (st) {
        SysPerms.State.Granted -> true
        SysPerms.State.Unknown -> null
        SysPerms.State.Approximate -> key == "location"
        else -> false
    }

    /**
     * 跑一轮。[only] 为 null：连接刚可用时自动补，只做还没替用户开过的；非 null：只做这些行，不管以前开没开过。
     * [auto]：这一轮算不算 Familiar 自己替用户开（记进 [autoOpened]，关无限制模式时据此收回）——用户在权限页点的行不算，打开无限制模式时一次开全（UnrestrictedGrant）算。
     * 已经开着的不跑命令、直接记成开过。一项失败不挡后面的。
     */
    suspend fun run(ctx: Context, sh: IPamShell, only: Set<String>? = null, auto: Boolean = only == null): List<Result> = lock.withLock {
        if (dev.yoli.pam.SystemGrantPolicy.userOnlySystemGrants) return@withLock emptyList()
        val app = ctx.applicationContext
        val all = plan(app, writes = only != null || ModuleStore.state.value.isOn("accounts")) // 用户在权限页点的照开
        val todo = if (only != null) all.filter { it.key in only } else {
            val appliedNow = applied(app)
            val offNow = all.map { it.key }.filter { it in appliedNow && on(app, it, sh) == false }.toSet()
            val revoked = if (offNow.isEmpty()) emptySet()
            else revokedKeys(all, autoRevokedPerms(runCatching { sh.runCommand("dumpsys package ${app.packageName} | grep 'granted=false'").getString("output") }.getOrNull()))
            prefs(app).edit().putStringSet("user_off", userOff(appliedNow, offNow, revoked)).apply()
            autoTodo(all, appliedNow, offNow, revoked, brokenNow(app, all))
        }
        val round = (_progress.value?.round ?: 0) + 1 // 每跑一轮 +1：引导页据此认出「这一轮跑完了」，不把上一轮的结果当成这一轮的
        if (todo.isEmpty()) {
            _progress.value = Progress(0, 0, false, emptyList(), round) // 没有要补的：也算跑完了一轮
            return@withLock emptyList()
        }
        val results = mutableListOf<Result>()
        _progress.value = Progress(0, todo.size, true, emptyList(), round)
        for (item in todo) {
            var outcomes = emptyList<UnitOutcome>()
            val r = if (on(app, item.key, sh) == true) Result(item.key, ok = true, ran = false) else {
                var note: String? = null
                // 每条命令跑之前先读它那个单元：已经开着的（用户自己给的，如照片里的图片）不跑、不进账
                val before = item.commands.associateWith { unitOn(app, GrantUnit(item.key, it), sh) }
                val commandOk = item.commands.associateWith { cmd ->
                    if (before[cmd] == true) return@associateWith true
                    val b = runCatching { sh.runCommand(cmd) }.getOrNull()
                    (b?.getInt("exitCode", -1) == 0).also { ok -> if (!ok && note == null) note = firstLine(b?.getString("output")) ?: "命令没跑成" }
                }
                val ok = confirmOn(app, item.key, commandOk.values.all { it }, sh)
                outcomes = item.commands.map { cmd ->
                    UnitOutcome(cmd, before[cmd], unitOn(app, GrantUnit(item.key, cmd), sh), ran = before[cmd] != true, commandOk = commandOk.getValue(cmd))
                }
                Result(item.key, ok, if (ok) null else note ?: "命令跑了，系统没改")
            }
            record(app, r)
            updateLedger(app) { GrantLedger.ledgerAfter(it, item.key, outcomes, auto) }
            results += r
            _progress.value = Progress(results.size, todo.size, true, results.toList(), round)
        }
        _progress.value = Progress(results.size, todo.size, false, results.toList(), round)
        Log.i(TAG, "granted ${results.count { it.ok && it.ran }} already_on ${results.count { !it.ran }} failed ${results.filterNot { it.ok }.joinToString { "${it.key}(${it.note})" }}")
        results
    }

    /** 命令跑完后确认这一项真的开了：命令没成直接失败；成功但还没读到开（设置没落盘）就轮询到 [READBACK_MS] 为止。 */
    private suspend fun confirmOn(ctx: Context, key: String, exitOk: Boolean, sh: IPamShell): Boolean {
        readbackDone(exitOk, on(ctx, key, sh))?.let { return it }
        val deadline = SystemClock.elapsedRealtime() + READBACK_MS
        while (SystemClock.elapsedRealtime() < deadline) {
            delay(READBACK_POLL_MS)
            readbackDone(exitOk, on(ctx, key, sh))?.let { return it }
        }
        return false
    }

    /** 以系统此刻的实际状态为准纠正账本：清单里现在确实开着的项，不管 fail. 里记了什么都记成开过、清掉失败记录。
     *  回读有时序（配对刚开完、cmd 刚返回设置还没落盘，或用户后来自己在系统里开了），用户看权限页 / 引导页时据此纠正，不再把已开的项当没开反复要。 */
    suspend fun reconcile(ctx: Context) {
        val app = ctx.applicationContext
        val appliedNow = applied(app)
        val fails = prefs(app).all.keys.filter { it.startsWith("fail.") }.map { it.removePrefix("fail.") }.toSet()
        for (item in plan(app)) {
            if (needsReconcile(on(app, item.key), item.key in appliedNow, item.key in fails))
                record(app, Result(item.key, ok = true, ran = false))
        }
    }

    /** 权限页「配对后自动开启的」关掉一行：只收这一行里账上确定是 Familiar 开的单元（用户自己给的，如照片里的图片，不动），
     *  每条回读确实关了才从账里去掉（「开过」的记录留着：开过又关着是用户自己关的，之后不会再自动开）。
     *  全收掉、账上这一行没有剩下的才返回 true；没有 shell、有收不掉的、有不确定是谁开的单元返回 false，调用方带用户去系统设置 */
    suspend fun turnOff(ctx: Context, key: String): Boolean {
        val app = ctx.applicationContext
        val sh = ShellChannel.shellOrNull() ?: return false
        val entries = ledger(app).filter { it.unit.item == key }
        val revocable = entries.filter { it.certain && it.unit.revoke != null }
        if (revocable.isEmpty()) return false
        val revoked = revocable.filter { entry ->
            runCatching { sh.runCommand(entry.unit.revoke!!) }.getOrNull()?.getInt("exitCode", -1) == 0 && unitOn(app, entry.unit, sh) != true
        }.map { it.unit }.toSet()
        forgetUnits(app, revoked)
        return revoked.size == entries.size
    }

    /** 权限页点了一行：有 shell 就直接开这一项。返回 true = 开成了；没有 shell、这一项不在清单里、没开成都是 false（调用方去系统设置） */
    suspend fun grantOne(ctx: Context, key: String): Boolean {
        if (dev.yoli.pam.SystemGrantPolicy.userOnlySystemGrants) return false
        val sh = ShellChannel.shellOrNull() ?: return false
        return run(ctx, sh, setOf(key)).firstOrNull()?.ok == true
    }
}
