// 数据操作中断后的恢复（CONTRACT data.recovery.status / data.recovery.decide，同 web pages/DataControls.tsx RecoveryPanel）：
// 上次操作没走完（旧版本写的没有格式版本的 data-op.json，或回退失败），Core 不自动猜方向——自动回退会把「取消之后又收下的新消息」
// 一起丢掉。所以在数据控制页摆一块明显的面板：为什么会有它 + 能回到的备份 + 两条路（保留现在的数据 / 用这份备份恢复）+ 二次确认。
// 待决期间写入口是关着的（recovery_pending），用户不选就一直关，这块在选好之前把其他数据操作也禁掉。
// 解析和「哪几条路 / 确认框说什么」都是纯函数（单测直接喂 JSON）。
package dev.yoli.pam.ui

import android.app.Activity
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

private const val RECOVERY_TIMEOUT_MS = 15 * 60_000L // 用备份恢复要替换整份数据，可能几分钟

/** data.recovery.status.pending：哪一次操作留下的、走到哪一步、为什么停下、用哪份备份（backup_id 空 = 只能保留现在的数据）。
 *  legacy = 记录是旧版本写的、Core 不自动回退；why 是 Core 的稳定码（legacy_ambiguous / rollback_failed），不是给用户看的话 */
data class RecoveryPending(val legacy: Boolean, val op: String, val phase: String, val why: String, val backupId: String)

/** data.recovery.status.backup：残留里记下的那份备份（名字 / 大小 / 什么时候打的） */
data class RecoveryBackup(val backupId: String, val name: String, val size: Long?, val createdAt: Long?) {
    val whenText get() = createdAt?.takeIf { it > 0 }?.let { TaskLogic.whenLabel(it.toString()) }.orEmpty()
}

/** 整个 data.recovery.status：pending 空 = 没有待决；held = 现在还关着的写入口（资源 → 谁占着，只用来判「还关着」） */
data class RecoveryState(val pending: RecoveryPending?, val held: List<Pair<String, String>>, val backup: RecoveryBackup?)

/** 二次确认框：标题 + 几段说明 + 确认按钮的字（确认按钮和路径同名，不会一点就覆盖数据） */
data class RecoveryConfirm(val title: Txt, val body: List<Txt>, val ok: Txt)

/** 顶上那句话：资源 id + 可能带一个阶段名（阶段名要在界面语言里取，所以先留资源 id） */
data class RecoveryWhat(val res: Int, val phaseRes: Int? = null) {
    fun text(): String = if (phaseRes != null) Txt(res, listOf(tr(phaseRes))).text() else Txt(res).text()
}

object RecoveryCopy {
    const val KEEP = "keep_current"
    const val RESTORE = "restore_backup"

    fun of(r: JsonObject): RecoveryState {
        val p = r.obj("pending")
        val held = r.obj("held")?.entries.orEmpty().map { (k, v) -> k to ((v as? JsonPrimitive)?.content ?: v.toString()) }
        val b = r.obj("backup")
        return RecoveryState(
            pending = p?.let {
                RecoveryPending(it.bool("legacy") == true, it.str("op").orEmpty(), it.str("phase").orEmpty(),
                    it.str("why")?.trim().orEmpty(), it.str("backup_id").orEmpty())
            },
            held = held,
            backup = b?.let { RecoveryBackup(it.str("backup_id").orEmpty(), it.str("name").orEmpty(), it.long("size"), it.long("created_at")) },
        )
    }

    /** 两条路的名字（与 Core 的 CONTRACT 同口径：保留现在的数据 / 用这份备份恢复） */
    fun choiceLabel(choice: String): Txt = Txt(if (choice == RESTORE) R.string.rcv_restore else R.string.rcv_keep)

    /** 恢复停在哪个阶段（Core 的 phase 词，端上不显示内部词）；认不出 → null */
    fun phaseLabel(phase: String): Int? = when (phase) {
        "prepared" -> R.string.rcv_phase_prepared
        "applying" -> R.string.rcv_phase_applying
        "committed" -> R.string.rcv_phase_committed
        "rolled_back" -> R.string.rcv_phase_rolled_back
        else -> null
    }

    /** 面板顶上那句话：为什么会有它、Core 为什么不自己决定（旧记录证明不了当时有没有替换数据） */
    fun what(pend: RecoveryPending): RecoveryWhat {
        val phase = phaseLabel(pend.phase)
        return when {
            pend.legacy -> RecoveryWhat(R.string.rcv_what_legacy)
            pend.why == "rollback_failed" && phase != null -> RecoveryWhat(R.string.rcv_what_rollback_phase_fmt, phase)
            pend.why == "rollback_failed" -> RecoveryWhat(R.string.rcv_what_rollback)
            phase != null -> RecoveryWhat(R.string.rcv_what_phase_fmt, phase)
            else -> RecoveryWhat(R.string.rcv_what_any)
        }
    }

    /** 待决期间写入口关着：只说用户看得到的影响，不摆 Core 内部的资源名 */
    fun heldLine(st: RecoveryState): Txt? = if (st.held.isEmpty()) null else Txt(R.string.rcv_held)

    /** 只有备份编号时仍可选择恢复，不能把缺失的时间和大小显示成 1970 年和 0 B。 */
    fun backupLine(st: RecoveryState): Txt {
        val details = listOfNotNull(st.backup?.whenText?.takeIf { it.isNotBlank() }, st.backup?.size?.let(::fmtSize))
        return when (details.size) {
            2 -> Txt(R.string.rcv_backup_fmt, details)
            1 -> Txt(R.string.rcv_backup_details_fmt, details)
            else -> Txt(if (RESTORE in actions(st)) R.string.rcv_backup_unknown else R.string.rcv_backup_none)
        }
    }

    /** 能选的那几条路：备份还在就有「用这份备份恢复」；没有备份时只能保留现在的数据 */
    fun actions(st: RecoveryState): List<String> =
        if (st.backup != null || st.pending?.backupId?.isNotBlank() == true) listOf(KEEP, RESTORE) else listOf(KEEP)

    /** 二次确认框：说清这条路的后果 */
    fun confirm(st: RecoveryState, choice: String): RecoveryConfirm = if (choice == KEEP) RecoveryConfirm(
        Txt(R.string.rcv_confirm_keep_title), listOf(Txt(R.string.rcv_confirm_keep_1), Txt(R.string.rcv_confirm_keep_2)), Txt(R.string.rcv_keep),
    ) else {
        val whenText = st.backup?.whenText.orEmpty()
        RecoveryConfirm(
            Txt(R.string.rcv_confirm_restore_title),
            listOf(
                if (whenText.isNotBlank()) Txt(R.string.rcv_confirm_restore_fmt, listOf(whenText)) else Txt(R.string.rcv_confirm_restore_any),
                Txt(R.string.rcv_confirm_restore_2),
            ),
            Txt(R.string.rcv_restore),
        )
    }

    /** data.recovery.decide 的参数：必须带 confirm（Core 拒不带 confirm 的），verify 是这台手机上过的系统验证 */
    fun decidePayload(choice: String): JsonObject = jsonOf("confirm" to true, "choice" to choice, "verify" to jsonOf("device" to true))
}

/** 待决恢复面板：pending 非空才出现。选一条 → 二次确认 → 系统验证 → data.recovery.decide；成功后整页重载。
 *  onPending：把「现在有残留」告诉数据控制页，好把导出 / 导入 / 重置这些入口一起禁掉（待决期间写了也是 recovery_pending）。 */
@Composable
fun DataRecoveryPanel(onPending: (Boolean) -> Unit = {}) {
    val g = LocalGraph.current
    val act = LocalContext.current as? Activity
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var st by remember { mutableStateOf<RecoveryState?>(null) }
    var tick by remember { mutableStateOf(0) }
    var ask by remember { mutableStateOf<String?>(null) } // 二次确认：要提交哪一条
    var busy by remember { mutableStateOf(false) }
    LaunchedEffect(tick) {
        runCatching { g.client.request("data.recovery.status") }.onSuccess {
            val s = RecoveryCopy.of(it)
            st = s
            onPending(s.pending != null)
        }
    }
    val state = st ?: return
    val pend = state.pending ?: return
    fun submit(choice: String) {
        busy = true
        scope.launch {
            // 两条路径都要过系统验证（Core 对两条路都要求 verify）
            if (!DataOps.verify(act)) { busy = false; ask = null; snack.show(tr(R.string.dc_verify_failed)); return@launch }
            DataOps.mine = true // 这台自己发起：data.replaced 不让别的页面逻辑再重启一次
            runCatching { g.client.request("data.recovery.decide", RecoveryCopy.decidePayload(choice), timeoutMs = RECOVERY_TIMEOUT_MS) }
                .onSuccess {
                    ask = null; busy = false
                    snack.show(tr(if (choice == RecoveryCopy.RESTORE) R.string.rcv_done_restore else R.string.rcv_done_keep))
                    // 换了一代（keep_current 也换）：照 web 的做法整页重载，各页按新数据重拉
                    delay(800); DataOps.restartApp(g.app)
                }
                .onFailure { e ->
                    ask = null; busy = false; DataOps.mine = false
                    snack.show(tr(dataOpError(e, R.string.rcv_failed))); tick++
                }
        }
    }
    Text(tr(R.string.rcv_title), style = MuseType.section, modifier = Modifier.padding(bottom = 8.dp).semantics { heading() })
    MuseCard(padding = PaddingValues(12.dp)) {
        Row(verticalAlignment = Alignment.Top) {
            Icon(FamiliarIcons.warn, null, Modifier.size(20.dp), tint = Muse.warn)
            Column(Modifier.padding(start = 12.dp).weight(1f)) {
                Text(RecoveryCopy.what(pend).text(), style = MaterialTheme.typography.bodyMedium, color = Muse.text)
                RecoveryCopy.heldLine(state)?.let {
                    Text(it.text(), style = MaterialTheme.typography.bodySmall, color = Muse.destructive, modifier = Modifier.padding(top = 4.dp)
                        .semantics { liveRegion = LiveRegionMode.Polite })
                }
                Text(RecoveryCopy.backupLine(state).text(), style = MaterialTheme.typography.bodySmall, color = Muse.textTertiary, modifier = Modifier.padding(top = 6.dp))
            }
        }
        Row(Modifier.padding(top = 12.dp).fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            RecoveryCopy.actions(state).forEach { ch ->
                Pill(RecoveryCopy.choiceLabel(ch).text(), { ask = ch }, Modifier.weight(1f),
                    kind = if (ch == RecoveryCopy.KEEP) PillKind.Primary else PillKind.Destructive, enabled = !busy)
            }
        }
    }
    Spacer(Modifier.size(16.dp))

    val choice = ask
    if (choice != null) {
        val ui = RecoveryCopy.confirm(state, choice)
        AlertDialog(
            onDismissRequest = { if (!busy) ask = null },
            title = { Text(ui.title.text(), style = MuseType.cardTitle) },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    ui.body.forEach { Text(it.text(), style = MuseType.body, color = Muse.textSecondary) }
                }
            },
            confirmButton = {
                TextButton({ submit(choice) }, enabled = !busy) {
                    Text(if (busy) tr(R.string.apr_working) else ui.ok.text(), color = if (choice == RecoveryCopy.KEEP) Muse.accent else Muse.destructive)
                }
            },
            dismissButton = { TextButton({ ask = null }, enabled = !busy) { Text(tr(R.string.cancel), color = Muse.text) } },
            containerColor = Muse.surface,
        )
    }
}
