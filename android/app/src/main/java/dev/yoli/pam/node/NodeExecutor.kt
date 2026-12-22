// 手机节点命令（照 Muse device_commands，muse-android 逆向 §1.3；dev-contract-v1 §4 Android 一行）：声明给 node.register，并执行 Core 发来的 invoke。
// 每个领域一个 CommandModule（同目录 *Commands.kt）；这里只做：汇总 specs、按默认助手过滤、三档门控（CommandSpec.hitl）、按 Core 预算计时、分发。
// timeout 规则照搬 Muse NodeCommandTimeouts：有三档组或要系统权限的 120 s，其余 10 s。旧命令名（device.battery 等）收到照常执行，不再上报。
package dev.yoli.pam.node

import android.content.Context
import dev.yoli.pam.R
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.Frame
import dev.yoli.pam.proto.str
import dev.yoli.pam.service.Notifier
import dev.yoli.pam.hands.PhoneTaskRunner
import dev.yoli.pam.tr
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonObject
import java.time.Instant
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneId
import kotlin.coroutines.AbstractCoroutineContextElement
import kotlin.coroutines.CoroutineContext
import kotlin.coroutines.coroutineContext

/** 这次 invoke 的截止时刻（elapsedRealtime）：三档询问和系统授权框共用 Core 的同一份预算（注册的 timeout_ms），
 *  不各等 120 s 叠到 Core 放弃之后。按协程上下文传，并发的两次 invoke 各算各的 */
private class InvokeDeadline(val at: Long) : AbstractCoroutineContextElement(Key) { companion object Key : CoroutineContext.Key<InvokeDeadline> }

/** 留 5 s 给回传结果和 Core 那边的计时误差 */
private const val DEADLINE_MARGIN_MS = 5_000L
private const val ASK_MAX_MS = 115_000L

private suspend fun remainingMs(): Long =
    coroutineContext[InvokeDeadline]?.let { it.at - android.os.SystemClock.elapsedRealtime() } ?: 120_000L

class NodeExecutor(
    private val ctx: Context,
    private val perms: PermissionBroker,
    private val notifier: Notifier,
    private val isForeground: () -> Boolean,
    private val policy: NodePolicy,
) {
    private val x = NodeCtx(ctx, notifier, isForeground, perms, ::remainingMs)

    val modules: List<CommandModule> = commandModules()

    private val byName: Map<String, Pair<CommandSpec, CommandModule>> =
        modules.flatMap { m -> m.specs.map { it.name to (it to m) } }.toMap()

    /** 旧名 → 新名（Familiar 早期命令名，Core 里旧记录 / 旧 skill 可能还在用） */
    private val legacy = mapOf(
        "device.battery" to "battery.get", "device.network" to "network.state",
        "calendar.list" to "calendar.search", "sms.draft" to "message.draft",
    )

    /** 全部命令（权限页、测试用） */
    val allSpecs: List<CommandSpec> get() = byName.values.map { it.first }

    /** 上报给 Core 的：message.send 这类只在本 App 是默认助手时上报（Muse getEnabledCommandSpecs(isDefaultAssistant)） */
    fun specs(defaultAssistant: Boolean): List<CommandSpec> = PhoneModules.reportableSpecs(allSpecs, defaultAssistant)

    suspend fun execute(f: Frame.Invoke): JsonObject {
        val name = legacy[f.command] ?: f.command
        val (spec, mod) = byName[name] ?: throw RpcException("unknown_command", "不支持的命令：${f.command}", "手机不支持命令 ${f.command}")
        // 命令表是连上时报的，模块随后关掉、或 Core 用旧表派来的：执行前按模块表兜底。三档询问和系统授权框都可能等很久，
        // 所以不止进门查一次：等的工夫里被关就撤掉询问、回 module_disabled；审批之后、调命令之前再判一次（ModuleGuard.kt）
        val watch = PhoneModules.moduleOfCommand(name)?.let(::moduleWatch)
        watch?.requireOn()
        if (spec.defaultAssistantOnly && !dev.yoli.pam.ui.DefaultAssistant.held(ctx))
            throw RpcException("unavailable", "not default assistant", tr(R.string.npg_need_default_assistant))
        val budget = spec.timeoutMs - DEADLINE_MARGIN_MS
        val deadline = InvokeDeadline(android.os.SystemClock.elapsedRealtime() + budget)
        return withContext(if (watch != null) deadline + watch else deadline) {
            spec.hitl?.let { gate(it) }
            if (watch == null) {
                mod.run(name, f.params, x)
            } else {
                watch.requireOn()
                watch.running(stopOnModuleOff(name, f.params, watch.moduleId)) { mod.run(name, f.params, x) }
            }
        }
    }

    /** 原文留空，回给 Core 的就是给用户看的那句（同 denied） */
    private fun moduleWatch(moduleId: String) = ModuleWatch(
        moduleId,
        PhoneModules.switchesFlow.map { it.isOn(moduleId) },
        offError = { RpcException(PhoneModules.ERROR_CODE, shown = PhoneModules.offMessage(moduleId)) },
    )

    /** 已经在跑的长任务：模块被关时请求它在当前动作后停下（Core 关模块时也会发 phone.task.cancel，这里兜住 Core 连不上手机的情况） */
    private fun stopOnModuleOff(command: String, params: JsonObject, moduleId: String): (() -> Unit)? = when (command) {
        "phone.task" -> params.str("run_id")?.let { runId -> { PhoneTaskRunner.cancel(runId, PhoneModules.offMessage(moduleId)); Unit } }
        else -> null
    }

    /** 三档（settings-permissions 4.6）：始终拒绝回 denied；每次询问 前台弹框 / 后台发通知，预算内没回应回 no_answer */
    private suspend fun gate(g: NodePolicy.Group) {
        val what = tr(g.cap)
        when (policy.effective(g)) {
            NodePolicy.Mode.Allow -> return
            NodePolicy.Mode.Deny -> throw RpcException("denied", "", tr(R.string.np_denied_fmt, what))
            NodePolicy.Mode.Ask -> {
                val title = tr(g.ask)
                // 系统授权框还要留时间：询问最多用到剩余预算减 15 s（授权已开时这 15 s 用不上）；手机任务预算几十分钟，询问本身仍只等 115 s
                val needsSystem = g.sysPerms.any { !perms.granted(it) }
                val wait = minOf(remainingMs(), ASK_MAX_MS) - if (needsSystem) 15_000L else 0L
                // ModuleGuard.waiting：等的工夫里模块被关，取消 ask（finally 把框撤出队列、收掉通知），不等用户点
                val answer = ModuleGuard.waiting {
                    policy.ask(g, perms.uiAttached, wait, onBackground = { notifier.nodeAsk(it.id, title) }, onDone = { notifier.cancelNodeAsk(it.id) })
                }
                when (answer) {
                    NodePolicy.Answer.Allowed -> return
                    NodePolicy.Answer.Denied -> throw RpcException("denied", "", tr(R.string.np_denied_fmt, what))
                    // 没人回应 / 根本没问到：不是拒绝，不能说成"你设置了不允许"（CONTRACT：no_answer）
                    NodePolicy.Answer.Unanswered -> throw RpcException("no_answer", "", tr(R.string.np_ask_no_answer))
                    NodePolicy.Answer.Unreachable -> throw RpcException("no_answer", "", tr(R.string.np_ask_unreachable))
                }
            }
        }
    }

    companion object {
        /** 全部命令模块。不依赖 Context：单测据此拿到真实注册的命令名，和 PhoneModules 的命令表逐个对 */
        fun commandModules(): List<CommandModule> = listOf(
            DeviceCommands(),
            ContactsCommands(),
            CalendarCommands(),
            MessageCommands(),
            CallLogCommands(),
            PhotosCommands(),
            MediaCommands(), // 录音取回（D14）：media.list / media.fetch
            LocationCommands(),
            AlarmCommands(),
            ReminderCommands(),
            NotificationCommands(),
            HealthCommands(),
            dev.yoli.pam.hands.PhoneTaskCommands(),
            UiCommands(),
            LocalBrowserCommands(),
            SummaryCommands(),
            DataSourceCommands(),
        )

        fun parseTime(s: String?, endOfDay: Boolean = false): Long? {
            if (s.isNullOrBlank()) return null
            s.toLongOrNull()?.let { return if (it < 10_000_000_000) it * 1000 else it }
            val z = ZoneId.systemDefault()
            return runCatching { OffsetDateTime.parse(s).toInstant().toEpochMilli() }.getOrNull()
                ?: runCatching { Instant.parse(s).toEpochMilli() }.getOrNull()
                ?: runCatching { LocalDateTime.parse(s).atZone(z).toInstant().toEpochMilli() }.getOrNull()
                ?: runCatching {
                    val d = LocalDate.parse(s)
                    (if (endOfDay) d.plusDays(1).atStartOfDay(z) else d.atStartOfDay(z)).toInstant().toEpochMilli()
                }.getOrNull()
        }

        /** 本地时区的 ISO 时间（带偏移），给模型按 timestamp_local 报时间 */
        fun iso(ms: Long): String = Instant.ofEpochMilli(ms).atZone(ZoneId.systemDefault()).toOffsetDateTime().toString()
    }
}
