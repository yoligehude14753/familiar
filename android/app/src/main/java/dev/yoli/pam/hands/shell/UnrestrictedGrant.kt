// 无限制模式开关的开 / 关在手机上要做的事（用户 11-30：「打开无限制模式，就一次性开全」；12-01：「关掉时收回 Familiar 自己替你开的，你手动开的不动」）。
// 唯一来源是 ClientConfig 里 Core 下发的 edition.unrestricted（SystemGrantPolicy 读的也是它）：hello_ok、config.updated、edition.updated 都会更新它，
// 别的设备（网页）改的、手机离线时改的，下次连上拿到新值时照样处理一次。处理过的值存本机，App 重启、重连、Core 重推同一个值都不会重放。
// 第一次读到明确的值只当基线、不动作：升级上来本来就开着无限制模式的，原有「shell 连上就补齐」照旧，不再额外弹配对、发结果。
// 打开：有 shell 就马上自授（无障碍、修改安全设置）并把 ShellGrants 清单全做一遍；没有 shell 就进无线调试配对引导（App 不在前台发通知），配好后由
// ShellChannel 连上时的那一轮开齐，再出结果。结果按系统此刻的实际状态回读，不按命令成没成。
// 关掉：只收回 Familiar 自己替用户开的，按授权单元算（ShellGrants.ledger + 这里记的自授两项，都只在「开之前是关的、这次开成了」时才记）：
// 用户原来只给了图片、Familiar 补了视频，只收视频。收不回的（没 shell、系统不让、不确定是不是 Familiar 开的）列给用户自己去关，不打断流程。
// 收回是多步的，`pm revoke` 运行时权限时系统还会当场杀掉 Familiar 进程：整份计划先写进持久日志（RevokeJournal），每步做完更新，
// 被杀了下次启动接着做，最后出完整的「还要你自己关」清单，做完才删日志。
// 纯逻辑的测试：UnrestrictedGrantTest.kt、GrantLedgerTest.kt、RevokeJournalTest.kt（android/app/src/test/java/dev/yoli/pam/hands/shell/）
package dev.yoli.pam.hands.shell

import android.content.Context
import android.util.Log
import dev.yoli.pam.R
import dev.yoli.pam.accessibility.A11yGrant
import dev.yoli.pam.net.ClientConfig
import dev.yoli.pam.node.MiuiPerms
import dev.yoli.pam.node.PermGuide
import dev.yoli.pam.shell.IPamShell
import dev.yoli.pam.tr
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

object UnrestrictedGrant {
    private const val TAG = "PamUnrestricted"
    private const val PREFS = "unrestricted_grant"
    private const val KEY_HANDLED = "handled"
    private const val KEY_AWAIT_PAIR = "await_pair"
    private const val KEY_SELF_GRANTED = "self_granted"
    /** 旧版只存批量收回的行名；新版改存 [KEY_JOURNAL]，旧值升级后回读一次就删 */
    private const val KEY_VERIFY_REVOKED = "verify_revoked"
    /** 收回流程的持久日志（RevokeJournal.kt） */
    private const val KEY_JOURNAL = "revoke_journal"

    /** 清单外、由 ShellChannel.grantSelf 自授的「修改系统安全设置」（WRITE_SECURE_SETTINGS）；无障碍用权限页的行名 [PermGuide.A11Y] */
    const val WRITE_SECURE = "write_secure"

    /** grantSelf 开的两项：确认框、结果、收回都要算上它们 */
    val SELF_KEYS = listOf(PermGuide.A11Y, WRITE_SECURE)

    /** 不是权限、关模式时不收回也不提示的：小米后台冻结豁免只是让系统别冻住 Familiar（GrantLedger.reverseCommand 也不给它反向命令） */
    val KEPT_ON_OFF = setOf(ShellGrants.MIUI_NO_FREEZE)

    /** 通知点开后要做的事（MainScaffold 按它路由）：进配对引导 */
    const val TAB_PAIR = "unrestricted:pair"

    enum class Change { None, TurnedOn, TurnedOff }

    /** 开关这一次的值 [now] 相对上次处理过的值 [handled] 算不算变化。读不到（null：没连过、旧 Core、坏数据）不算；
     *  从没处理过（handled 为 null）的第一次明确值只当基线 */
    fun change(handled: Boolean?, now: Boolean?): Change = when {
        now == null || now == handled || handled == null -> Change.None
        now -> Change.TurnedOn
        else -> Change.TurnedOff
    }

    /** 处理完之后要存的值：读不到时留着原来的，不把「不知道」记成「关」 */
    fun nextHandled(handled: Boolean?, now: Boolean?): Boolean? = now ?: handled

    /** 确认框和结果列的项，和开齐那一轮做的是同一张清单（[planKeys] = ShellGrants.plan 的行名）再加自授两项；
     *  按权限页的显示顺序（[rowOrder]）排，权限页没有的行接在后面、保持清单顺序 */
    fun confirmationKeys(planKeys: List<String>, rowOrder: List<String>): List<String> {
        val all = (planKeys + SELF_KEYS).distinct()
        return rowOrder.filter { it in all } + all.filter { it !in rowOrder }
    }

    /** 开齐之后的结果，全按系统此刻回读：[turnedOn] 确实开着；[notOn] 确实没开；[unknown] 读不到、没法确认（如没装健康连接）；
     *  [systemOnly] 系统根本不让 Familiar 替开的（小米的锁屏通知、悬浮通知），要用户自己去开 */
    data class Granted(val turnedOn: List<String>, val notOn: List<String>, val unknown: List<String>, val systemOnly: List<String>) {
        val needsYou: List<String> get() = notOn + unknown + systemOnly
    }

    fun classify(keys: List<String>, onNow: Map<String, Boolean?>, systemRefuses: List<String> = emptyList()): Granted {
        val rest = keys.filter { it !in systemRefuses }
        return Granted(rest.filter { onNow[it] == true }, rest.filter { onNow[it] == false }, rest.filter { onNow[it] == null }, systemRefuses.distinct())
    }

    /** grantSelf 记下的自授项（行名）换成授权单元：两项各只有一个单元，开之前读过状态（之前关、之后开才记），记成确定 */
    fun selfUnits(selfGranted: Set<String>, pkg: String): List<LedgerEntry> = SELF_KEYS.filter { it in selfGranted }.map { key ->
        val grant = if (key == WRITE_SECURE) ShellChannel.grantCommand(pkg) else GrantLedger.A11Y_ENABLE
        LedgerEntry(GrantUnit(key, grant), certain = true)
    }

    /** 给界面的一条：开齐的结果，或关模式后要用户自己去关的项 */
    sealed interface Notice {
        data class GrantResult(val result: Granted) : Notice
        data class RevokeLeftovers(val keys: List<String>) : Notice
    }

    private val _notice = MutableStateFlow<Notice?>(null)
    /** 等界面显示的那一条；界面看完调 [dismiss] */
    val notice: StateFlow<Notice?> = _notice.asStateFlow()

    fun dismiss() { _notice.value = null }

    private val lock = Mutex()
    private fun prefs(ctx: Context) = ctx.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    private fun handled(ctx: Context): Boolean? = prefs(ctx).getString(KEY_HANDLED, null)?.toBooleanStrictOrNull()

    /** App 启动时调一次：先回读上次关模式时没来得及确认的收回项，再跟着 ClientConfig 里开关的值走，值变了才处理 */
    fun start(ctx: Context, scope: CoroutineScope) {
        val app = ctx.applicationContext
        scope.launch {
            runCatching { lock.withLock { verifyLegacyRevoked(app); resumeJournal(app) } }.onFailure { Log.w(TAG, "revoke resume failed", it) }
            ClientConfig.values.map { ClientConfig.unrestrictedOrNull() }.distinctUntilChanged().collect { now ->
                runCatching { onValue(app, now) }.onFailure { Log.w(TAG, "unrestricted change failed", it) }
            }
        }
    }

    private suspend fun onValue(app: Context, now: Boolean?) = lock.withLock {
        val before = handled(app)
        val change = change(before, now)
        // 先记下再做：做到一半进程被杀（收回运行时权限时一定会）也不会在下次启动时整轮重放
        nextHandled(before, now)?.let { if (it != before) prefs(app).edit().putString(KEY_HANDLED, it.toString()).commit() }
        when (change) {
            Change.TurnedOn -> turnedOn(app)
            Change.TurnedOff -> turnedOff(app)
            Change.None -> Unit
        }
    }

    private suspend fun turnedOn(app: Context) {
        Log.i(TAG, "unrestricted on: granting everything")
        val sh = ShellChannel.shellOrNull() ?: runCatching { ShellChannel.ensure(app) }.getOrNull()
        if (sh != null) {
            ShellChannel.grantAll(app, sh, everything = true)
            publishResult(app, sh)
            return
        }
        prefs(app).edit().putBoolean(KEY_AWAIT_PAIR, true).apply()
        if (isForeground()) PairingFlow.start(app)
        else notify(app, tr(R.string.ug_pair_title), tr(R.string.ug_pair_body), TAB_PAIR)
    }

    /** 打开了无限制模式、当时没 shell、还在等配对：ShellChannel 连上时这一轮要全做 */
    fun awaitingPair(ctx: Context): Boolean = prefs(ctx).getBoolean(KEY_AWAIT_PAIR, false)

    /** ShellChannel 连上、开齐那一轮跑完后调：是打开无限制模式时没 shell、等着配对的，这时出结果 */
    suspend fun onShellGranted(ctx: Context, sh: IPamShell) {
        val app = ctx.applicationContext
        if (!prefs(app).getBoolean(KEY_AWAIT_PAIR, false)) return
        prefs(app).edit().remove(KEY_AWAIT_PAIR).apply()
        if (!ClientConfig.unrestricted()) return
        publishResult(app, sh)
    }

    /** 确认框列的项：和开齐那一轮同一张清单 */
    fun confirmationKeys(ctx: Context): List<String> =
        confirmationKeys(ShellGrants.plan(ctx).map { it.key }, dev.yoli.pam.ui.SYS_ROW_KEYS)

    /** 系统不让 Familiar 替开、确认框和结果里单列的项 */
    fun systemOnlyKeys(): List<String> = if (MiuiPerms.isMiui()) listOf(PermGuide.MIUI_NOTIF) else emptyList()

    private suspend fun publishResult(app: Context, sh: IPamShell?) {
        val keys = confirmationKeys(app)
        val onNow = keys.associateWith { stateOf(app, it, sh) }
        val result = classify(keys, onNow, systemOnlyKeys())
        Log.i(TAG, "grant result on=${result.turnedOn} not_on=${result.notOn} unknown=${result.unknown} system_only=${result.systemOnly}")
        _notice.value = Notice.GrantResult(result)
        if (!isForeground()) notify(app, tr(R.string.ug_result_notif_title), tr(R.string.ug_result_notif_fmt, result.turnedOn.size, result.needsYou.size), null)
    }

    private suspend fun turnedOff(app: Context) {
        prefs(app).edit().remove(KEY_AWAIT_PAIR).apply()
        // 上一次关模式的收回还没做完（理论上启动时已经续完；保险起见先把它做完，不让新计划覆盖它）
        resumeJournal(app)
        val selfGranted = prefs(app).getStringSet(KEY_SELF_GRANTED, emptySet()).orEmpty()
        val entries = selfUnits(selfGranted, app.packageName) + ShellGrants.ledger(app)
        Log.i(TAG, "unrestricted off: familiar-granted units=${entries.map { "${it.unit.item}:${it.unit.grant.substringAfterLast(' ')}${if (it.certain) "" else "?"}" }}")
        if (entries.isEmpty()) return
        val sh = ShellChannel.shellOrNull() ?: runCatching { ShellChannel.ensure(app) }.getOrNull()
        // 先让助手不再替 Familiar 写回无障碍（开关已经是关，助手只留「被杀后拉起」），再收，免得刚摘掉又被写回去
        runCatching { ShellChannel.sendRestoreWish(app) }
        val onNow = entries.associate { it.unit to unitState(app, it.unit, sh) }
        val journal = RevokeJournal.plan(entries, onNow, sh != null, KEPT_ON_OFF)
        // 整份计划先落盘、再清账：之后哪一步进程被杀，下次启动都从日志接着做，账也不会被重放
        saveJournal(app, journal, extra = { it.remove(KEY_SELF_GRANTED) })
        ShellGrants.forgetUnits(app, entries.map { it.unit }.toSet())
        runJournal(app, journal, sh)
    }

    /** 按日志一步步做，每步做完落盘；做完删日志，出完整的「还要你自己关」清单 */
    private suspend fun runJournal(app: Context, start: RevokeJournal, sh: IPamShell?) {
        var journal = if (sh == null) start.withoutShell() else start
        while (true) {
            when (val action = journal.next()) {
                is RevokeJournal.Action.RunStep -> {
                    val done = sh != null && runCatching { revokeStep(app, journal.steps[action.index], sh) }.getOrDefault(false)
                    journal = journal.withStatus(action.index, done)
                    saveJournal(app, journal)
                }
                is RevokeJournal.Action.RunBatch -> {
                    // 会杀进程的那一条：先记「跑过了」再跑，重启后只回读、不重跑；被杀之前先把已知要用户关的亮出来
                    journal = journal.withBatchStarted()
                    saveJournal(app, journal)
                    journal.leftovers().takeIf { it.isNotEmpty() }?.let { showLeftovers(app, it) }
                    if (sh != null) runCatching { sh.runCommand(action.command) }.onFailure { Log.w(TAG, "revoke batch: ${it.message}") }
                }
                is RevokeJournal.Action.ReadbackBatch -> {
                    for (index in action.indices) journal = journal.withStatus(index, unitState(app, journal.steps[index].unit, null) == false)
                    saveJournal(app, journal)
                }
                is RevokeJournal.Action.Finish -> {
                    prefs(app).edit().remove(KEY_JOURNAL).commit()
                    Log.i(TAG, "revoke done: steps=${journal.steps.map { "${it.unit.item}:${it.status}" }} left_to_user=${action.leftovers}")
                    if (action.leftovers.isNotEmpty()) showLeftovers(app, action.leftovers)
                    return
                }
            }
        }
    }

    /** 启动时（或下一次关模式前）：上次收回做到一半进程被杀了，对一遍系统此刻的状态再接着做 */
    private suspend fun resumeJournal(app: Context) {
        val raw = prefs(app).getString(KEY_JOURNAL, null) ?: return
        val stored = RevokeJournal.decode(raw)
        if (stored == null) {
            Log.w(TAG, "unreadable revoke journal dropped")
            prefs(app).edit().remove(KEY_JOURNAL).commit()
            return
        }
        val sh = ShellChannel.shellOrNull()
        val pendingStates = stored.steps.filter { it.status == RevokeJournal.Status.Pending }
            .associate { it.unit to runCatching { unitState(app, it.unit, sh) }.getOrNull() }
        val journal = stored.resumed { unit -> pendingStates[unit] }
        val needsShell = journal.next().let { it is RevokeJournal.Action.RunStep || it is RevokeJournal.Action.RunBatch }
        val shell = sh ?: if (needsShell) runCatching { ShellChannel.ensure(app) }.getOrNull() else null
        Log.i(TAG, "resume revoke journal: next=${journal.next()} shell=${shell != null}")
        saveJournal(app, journal)
        runJournal(app, journal, shell)
    }

    /** 旧版只把批量收回的行名存在 KEY_VERIFY_REVOKED：升级前做到一半被杀的，按行回读一次，还开着的列给用户 */
    private suspend fun verifyLegacyRevoked(app: Context) {
        val keys = prefs(app).getStringSet(KEY_VERIFY_REVOKED, null)?.toList() ?: return
        prefs(app).edit().remove(KEY_VERIFY_REVOKED).commit()
        val stillOn = keys.filter { stateOf(app, it, null) != false }
        Log.i(TAG, "legacy revoke readback: still_on=$stillOn of $keys")
        if (stillOn.isNotEmpty()) showLeftovers(app, stillOn)
    }

    private fun saveJournal(app: Context, journal: RevokeJournal, extra: (android.content.SharedPreferences.Editor) -> Unit = {}) {
        prefs(app).edit().putString(KEY_JOURNAL, journal.encode()).also(extra).commit()
    }

    private fun showLeftovers(app: Context, keys: List<String>) {
        _notice.value = Notice.RevokeLeftovers(keys)
        if (!isForeground()) notify(app, tr(R.string.ug_revoke_title), tr(R.string.ug_revoke_notif_fmt, keys.size), null)
    }

    /** 收回一个单元，回读确实关了才算。无障碍用 shell 从系统列表里摘掉 Familiar；其余跑这个单元自己的反向命令 */
    private suspend fun revokeStep(app: Context, step: RevokeJournal.Step, sh: IPamShell): Boolean {
        if (step.command == GrantLedger.A11Y_DROP) {
            val raw = sh.runCommand("settings get secure enabled_accessibility_services").getString("output")?.trim()
            ShellChannel.dropShortcutCommand("enabled_accessibility_services", raw, app.packageName)?.let { sh.runCommand(it) }
            return !PermGuide.a11yEnabled(app)
        }
        val exitOk = sh.runCommand(step.command).getInt("exitCode", -1) == 0
        return exitOk && unitState(app, step.unit, sh) != true
    }

    /** 一个授权单元此刻开没开；读不到为 null */
    private suspend fun unitState(app: Context, unit: GrantUnit, sh: IPamShell?): Boolean? = when (unit.item) {
        PermGuide.A11Y, WRITE_SECURE -> stateOf(app, unit.item, sh)
        else -> ShellGrants.unitOn(app, unit, sh)
    }

    /** ShellChannel.grantSelf 把这一项从关开成了开：记下是 Familiar 开的，关模式时收回 */
    fun noteSelfGranted(ctx: Context, key: String) {
        val now = prefs(ctx).getStringSet(KEY_SELF_GRANTED, emptySet()).orEmpty()
        if (key !in now) prefs(ctx).edit().putStringSet(KEY_SELF_GRANTED, now + key).apply()
    }

    /** 系统此刻这一项开没开；读不到为 null */
    private suspend fun stateOf(app: Context, key: String, sh: IPamShell?): Boolean? = when (key) {
        PermGuide.A11Y -> PermGuide.a11yEnabled(app)
        WRITE_SECURE -> A11yGrant.canWriteSecure(app)
        else -> ShellGrants.on(app, key, sh)
    }

    private fun isForeground(): Boolean = runCatching { dev.yoli.pam.App.graphIfBuilt()?.isForeground() == true }.getOrDefault(false)

    private fun notify(app: Context, title: String, text: String, tab: String?) {
        runCatching { dev.yoli.pam.App.graphIfBuilt()?.notifier?.unrestrictedGrant(title, text, tab) }
            .onFailure { Log.w(TAG, "cannot post unrestricted notice: ${it.message}") }
    }
}
