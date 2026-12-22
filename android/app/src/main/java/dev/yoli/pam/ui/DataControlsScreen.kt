// 设置 > 备份与重置、报告问题（F55 + D8），同 web pages/DataControls.tsx。照 Muse（settings-re/muse-android.md §9 §10）：
// 备份与重置 = 下载你的数据（确认框 → data.export → FileTransfer 下载 → 存进“下载”）、从下载的数据恢复（选 zip → Uploads → 确认 → data.import）、
// 重置（输入助理名字，完全一致才能点 → data.reset）。恢复、重置前先弹系统验证（DataOps.verify，R3-37），过了才带 verify.device 发请求。恢复 / 重置成功后整个 App 重启，各页按新数据重拉；恢复成功先弹 RestoredDialog
// 列出哪些会接着自动跑、哪些先暂停（data.import 回的 restored），点「好」再重启。换库后失败 Core 已自动回到之前（rolled_back），原话照显示。
// 把记忆导入 Familiar：只做粘贴（复制提示词 → 粘贴别家 AI 的回答 → data.imports.paste）；ChatGPT 导出上传、已导入批次撤销、自动备份列表在 web 数据控制页。
// 报告问题 = 描述 + 附件 + 「添加记录和诊断信息」开关 → reports.create：Core 把这台手机传上去的脱敏日志（AppLog.bundle）连自己的日志一起打进
// <data_dir>/reports/<报告号>/report.zip 本地留档；只有这台 Familiar 配了上传地址（reports.config 的 upload_configured）才多出一个默认勾选的
// 「同步上传脱敏日志给 Familiar 团队排查」开关，提交后回显报告号与上传态，失败可「重试上传」（reports.upload）。没配就老实说「已脱敏保存到本机」。
package dev.yoli.pam.ui

import android.app.Activity
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.R
import dev.yoli.pam.net.FileTransfer
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.net.Uploads
import dev.yoli.pam.proto.arr
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject

private const val LONG_MS = 15 * 60_000L // 导出 / 导入 / 重置可能要几分钟
private const val IMPORT_KEY = "data-import"
private const val REPORT_KEY = "report-issue"

/** 手机落盘日志（diag/AppLog.kt 写出时已过 LogRedact，令牌 / 口令 / 加入链接都抹掉）拼成一个 txt 传到 Core
 *  （POST /v1/uploads，同附件），返回 file_id；Core 把它连自己的日志一起打进 report.zip。没有日志返回 null */
private suspend fun uploadPhoneLog(g: dev.yoli.pam.Graph): String? = kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
    val text = dev.yoli.pam.diag.AppLog.bundle(g.app).ifBlank { return@withContext null }
    val s = g.store.session() ?: return@withContext null
    val dir = java.io.File(g.app.cacheDir, "files/report").apply { deleteRecursively(); mkdirs() }
    val f = java.io.File(dir, "familiar-phone-log.txt").apply { writeText(text) }
    val uri = androidx.core.content.FileProvider.getUriForFile(g.app, "${g.app.packageName}.fileprovider", f)
    try {
        Uploads.resumable(g, uri, f.name, f.length(), "text/plain", "file", s.accessToken, dev.yoli.pam.net.AuthApi.bulkBases(s.coreUrl, f.length()), null)?.fileId
    } finally { dir.deleteRecursively() }
}

private fun restartApp(ctx: Context) = DataOps.restartApp(ctx)

@Composable
private fun DcRow(icon: ImageVector, title: String, desc: String?, color: Color = Muse.text, enabled: Boolean = true, onClick: (() -> Unit)? = null) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = 56.dp)
            .then(if (onClick == null) Modifier else Modifier.clickable(enabled = enabled, onClickLabel = title, role = Role.Button, onClick = onClick))
            .padding(horizontal = 16.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(icon, null, Modifier.size(20.dp), tint = if (color == Muse.text) Muse.textSecondary else color)
        Spacer(Modifier.size(14.dp))
        Column(Modifier.weight(1f)) {
            Text(title, style = MuseType.body.copy(color = if (enabled) color else Muse.textTertiary))
            if (desc != null) Text(desc, style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.padding(top = 2.dp))
        }
    }
}

/** data.import / data.backups.restore 回的 restored：恢复后接着自动跑的、先暂停的（标题），作废了几张审批 */
data class RestoredSummary(val auto: List<String>, val paused: List<String>, val approvalsVoided: Int) {
    companion object {
        fun from(r: JsonObject?): RestoredSummary {
            fun titles(k: String) = r?.arr(k).orEmpty().mapNotNull { (it as? JsonObject)?.str("title")?.takeIf(String::isNotBlank) }
            return RestoredSummary(titles("auto"), titles("paused"), r?.long("approvals_voided")?.toInt() ?: 0)
        }
    }
}

/** 恢复 / 重置失败时给用户的话：rolled_back 时 Core 的原话说了已回到之前、用的哪份备份；其他按 code 给固定文案 */
fun dataOpErrorText(e: Throwable, fallback: String, unsupported: String): String =
    ErrorText.raw(e) ?: ErrorText.pick((e as? RpcException)?.code, fallback, mapOf("unsupported_archive" to unsupported))

@Composable
private fun RestoredDialog(r: RestoredSummary, onDone: () -> Unit) {
    AlertDialog(
        onDismissRequest = onDone,
        title = { Text(tr(R.string.dc_restored_title), style = MuseType.cardTitle) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(tr(if (r.auto.isEmpty()) R.string.dc_restored_auto_none else R.string.dc_restored_auto), style = MuseType.body, color = Muse.textSecondary)
                r.auto.forEach { Text("· $it", style = MuseType.body, color = Muse.text) }
                if (r.paused.isNotEmpty()) {
                    Text(tr(R.string.dc_restored_paused), style = MuseType.body, color = Muse.textSecondary)
                    r.paused.forEach { Text("· $it", style = MuseType.body, color = Muse.text) }
                }
                if (r.approvalsVoided > 0) Text(tr(R.string.dc_restored_approvals), style = MuseType.caption.copy(color = Muse.textSecondary))
            }
        },
        confirmButton = { TextButton(onDone) { Text(tr(R.string.dc_restored_ok), color = Muse.accent) } },
        containerColor = Muse.surface,
    )
}

@Composable
fun DataControlsPage() {
    val g = LocalGraph.current
    val act = LocalContext.current as? Activity
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var ask by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf<String?>(null) }
    var restored by remember { mutableStateOf<RestoredSummary?>(null) }
    val drafts by Uploads.drafts.collectAsStateWithLifecycle()
    val file = drafts[IMPORT_KEY]?.lastOrNull()
    // 导入备份包：文档选择器（zip）→ 没响应降级到别的入口；都不通弹「系统文件选择器没响应」（ui/PickResilience.kt）
    val pick = rememberPicker(
        imageOnly = false, multiple = false,
        mime = arrayOf("application/zip", "application/x-zip-compressed", "application/octet-stream"),
        onPicked = { us ->
            us.firstOrNull()?.let { u ->
                Uploads.discard(IMPORT_KEY)
                Uploads.add(g, IMPORT_KEY, listOf(u)) { snack.show(it) }
                ask = "import"
            }
        },
        onNotice = { n -> n.show(snack) },
    )

    // 点「下载你的数据」就开始导出，不再弹确认框；进度写在这一行，结果用提示告知
    fun export() {
        busy = "export"
        scope.launch {
            runCatching {
                val r = g.client.request("data.export", timeoutMs = LONG_MS)
                val id = r.str("export_id")!!
                val name = r.str("name") ?: "Familiar.zip"
                FileTransfer.Info(id, name, name, "zip", "application/zip", r.long("size") ?: 0, r.str("url") ?: "/v1/exports/$id", "", null, null, null, null, downloadName = name)
            }.onSuccess { info ->
                FileTransfer.fetch(g, info, onError = { busy = null; snack.show(tr(R.string.dc_export_failed)) }) { f ->
                    scope.launch {
                        runCatching { FileTransfer.saveToDownloads(g.app, f, "application/zip") }
                            .onSuccess { snack.show(tr(R.string.dc_export_saved_fmt, it)) }.onFailure { snack.show(tr(R.string.dc_export_failed)) }
                        f.delete()
                        busy = null
                    }
                }
            }.onFailure { e -> busy = null; snack.show(dataOpErrorText(e, tr(R.string.dc_export_failed), tr(R.string.dc_export_failed))) }
        }
    }

    // 换库留下的待决恢复（data.recovery.status）：pending 非空时最显眼地摆出来 —— 用户不选，相关写入口就一直关着，
    // 所以待决期间导出 / 导入 / 重置这些入口也一起禁掉（写了也只会回 recovery_pending）
    var recoveryPending by remember { mutableStateOf(false) }
    DataRecoveryPanel { recoveryPending = it }

    // 存储（D35 §2.4）：Familiar 占用多少、Familiar 那台机器还剩多少（data.storage）；快满时标红
    val storage = rememberLoader { g.client.request("data.storage") }
    MuseCard(padding = PaddingValues(0.dp)) {
        val st = storage.data
        val low = st?.str("level") in setOf("critical", "readonly")
        val retry = storage.error != null && !storage.loading
        val summary = when {
            st != null -> tr(R.string.dc_storage_fmt, fmtSize(st.long("used") ?: 0), fmtSize(st.long("free") ?: 0))
            retry -> tr(R.string.retry)
            else -> tr(R.string.dc_storage_loading)
        }
        DcRow(FamiliarIcons.file, tr(R.string.dc_storage), summary, color = if (low) Muse.destructive else Muse.text,
            onClick = if (retry) storage::reload else null)
    }
    Spacer(Modifier.size(16.dp))
    MuseCard(padding = PaddingValues(0.dp)) {
        DcRow(FamiliarIcons.down, tr(R.string.dc_export), tr(if (busy == "export") R.string.dc_export_preparing else R.string.dc_export_body), enabled = busy == null && !recoveryPending) { export() }
        HorizontalDivider(color = Muse.divider, thickness = 1.dp)
        DcRow(FamiliarIcons.unarchive, tr(R.string.dc_import), tr(R.string.dc_import_desc), enabled = busy == null && !recoveryPending) {
            pick.launch()
        }
    }
    Spacer(Modifier.size(16.dp))
    MuseCard(padding = PaddingValues(0.dp)) {
        DcRow(FamiliarIcons.memory, tr(R.string.dc_memory_import), tr(R.string.dc_memory_import_desc), enabled = busy == null && !recoveryPending) { ask = "memory" }
    }
    Spacer(Modifier.size(16.dp))
    SharedLinksSection(enabled = busy == null && !recoveryPending)
    Spacer(Modifier.size(16.dp))
    MuseCard(padding = PaddingValues(0.dp)) {
        DcRow(FamiliarIcons.trash, tr(R.string.dc_reset), tr(R.string.dc_reset_desc), color = Muse.destructive, enabled = busy == null && !recoveryPending) { ask = "reset" }
    }

    if (ask == "import" && file != null) {
        val ready = file.status == Uploads.Status.Done && file.att != null
        val close = { if (busy == null) { Uploads.discard(IMPORT_KEY); ask = null } }
        AlertDialog(
            onDismissRequest = close,
            title = { Text(tr(R.string.dc_import_title), style = MuseType.cardTitle) },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(tr(R.string.dc_import_body_fmt, file.name), style = MuseType.body, color = Muse.textSecondary)
                    Text(tr(R.string.dc_import_body2), style = MuseType.body, color = Muse.textSecondary)
                    if (file.status != Uploads.Status.Done) Text(when (file.status) {
                        Uploads.Status.Error -> file.err ?: tr(R.string.dc_import_failed)
                        else -> tr(R.string.dc_uploading_fmt, (file.progress * 100).toInt())
                    }, style = MuseType.caption.copy(color = Muse.textSecondary))
                }
            },
            confirmButton = {
                TextButton({
                    val fid = file.att?.fileId ?: return@TextButton
                    busy = "import"
                    scope.launch {
                        if (!DataOps.verify(act)) { busy = null; snack.show(tr(R.string.dc_verify_failed)); return@launch }
                        DataOps.mine = true
                        runCatching { g.client.request("data.import", jsonOf("file_id" to fid, "confirm" to true, "verify" to jsonOf("device" to true)), timeoutMs = LONG_MS) }
                            .onSuccess { Uploads.discard(IMPORT_KEY); ask = null; restored = RestoredSummary.from(it.obj("restored")) }
                            .onFailure { e ->
                                Uploads.discard(IMPORT_KEY); ask = null; busy = null; DataOps.mine = false
                                snack.show(dataOpErrorText(e, tr(R.string.dc_import_failed), tr(R.string.dc_unsupported)))
                            }
                    }
                }, enabled = ready && busy == null) {
                    Text(tr(if (busy == "import") R.string.dc_restoring else R.string.dc_restore), color = if (ready && busy == null) Muse.destructive else Muse.textTertiary)
                }
            },
            dismissButton = { TextButton(close, enabled = busy == null) { Text(tr(R.string.cancel), color = Muse.text) } },
            containerColor = Muse.surface,
        )
    }

    restored?.let { RestoredDialog(it) { restartApp(g.app) } }
    if (ask == "reset") ResetDialog { ask = null }
    if (ask == "memory") PasteMemoryDialog { ask = null }
}

/** 照 Muse「添加记忆」：可复制的提示词 + 粘贴框；Core 一行一条记下，随后在后台整理进记忆 */
@Composable
private fun PasteMemoryDialog(onDismiss: () -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val prompt = tr(R.string.dc_memory_prompt)
    var v by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    val ok = v.isNotBlank() && !busy
    AlertDialog(
        onDismissRequest = { if (!busy) onDismiss() },
        title = { Text(tr(R.string.dc_memory_add), style = MuseType.cardTitle) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(tr(R.string.dc_memory_howto), style = MuseType.body, color = Muse.textSecondary)
                Text(prompt, style = MuseType.body, color = Muse.text)
                Row(Modifier.fillMaxWidth().clickable(role = Role.Button) {
                    (g.app.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager).setPrimaryClip(ClipData.newPlainText("Familiar", prompt))
                    snack.show(tr(R.string.dc_memory_copied))
                }.padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                    Icon(FamiliarIcons.copy, null, Modifier.size(16.dp), tint = Muse.accent)
                    Spacer(Modifier.size(8.dp))
                    Text(tr(R.string.dc_memory_copy), style = MuseType.body, color = Muse.accent)
                }
                OutlinedTextField(v, { if (it.length <= 50_000) v = it }, enabled = !busy, textStyle = MuseType.body,
                    placeholder = { Text(tr(R.string.dc_memory_paste_hint), style = MuseType.body, color = Muse.textTertiary) },
                    modifier = Modifier.fillMaxWidth().heightIn(min = 120.dp, max = 240.dp).semantics { contentDescription = tr(R.string.dc_memory_paste) })
                Text(tr(R.string.dc_memory_note), style = MuseType.caption, color = Muse.textSecondary)
            }
        },
        confirmButton = {
            TextButton({
                busy = true
                scope.launch {
                    runCatching { g.client.request("data.imports.paste", jsonOf("text" to v)) }
                        .onSuccess { r ->
                            val n = r.long("items")?.toInt() ?: 0
                            val over = r.long("over_limit")?.toInt() ?: 0
                            snack.show(when {
                                n == 0 -> tr(R.string.dc_memory_nothing)
                                over > 0 -> tr(R.string.dc_memory_over_fmt, n, over, r.long("limit")?.toInt() ?: 0)
                                else -> tr(R.string.dc_memory_added_fmt, n)
                            })
                            onDismiss()
                        }
                        .onFailure { e -> busy = false; snack.show(tr(if ((e as? RpcException)?.code == "bad_request") R.string.dc_memory_nothing else R.string.dc_memory_failed)) }
                }
            }, enabled = ok) { Text(tr(if (busy) R.string.dc_memory_adding else R.string.dc_memory_add), color = if (ok) Muse.accent else Muse.textTertiary) }
        },
        dismissButton = { TextButton(onDismiss, enabled = !busy) { Text(tr(R.string.cancel), color = Muse.text) } },
        containerColor = Muse.surface,
    )
}

/** 照 Muse ResetHatchConfirmationSheet：输入的文字和助理名字完全一致（区分大小写）「重置」才可点 */
@Composable
private fun ResetDialog(onDismiss: () -> Unit) {
    val g = LocalGraph.current
    val act = LocalContext.current as? Activity
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val info = rememberLoader { g.client.request("data.reset_info") }
    val name = info.data?.str("name") ?: ""
    var v by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    val ok = name.isNotEmpty() && v == name && !busy
    AlertDialog(
        onDismissRequest = { if (!busy) onDismiss() },
        title = { Text(tr(R.string.dc_reset_title), style = MuseType.cardTitle) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(tr(R.string.dc_reset_body), style = MuseType.body, color = Muse.textSecondary)
                Text(tr(R.string.dc_reset_keep), style = MuseType.body, color = Muse.textSecondary)
                when {
                    name.isNotBlank() -> {
                        Text(tr(R.string.dc_reset_confirm_fmt, name), style = MuseType.body, color = Muse.text)
                        OutlinedTextField(v, { v = it }, singleLine = true, enabled = !busy, textStyle = MuseType.body,
                            placeholder = { Text(name, style = MuseType.body, color = Muse.textTertiary) },
                            modifier = Modifier.fillMaxWidth().semantics { contentDescription = tr(R.string.dc_agent_name) })
                    }
                    info.loading || (info.data == null && info.error == null) -> LoadingDots()
                    else -> Placeholder(info.error ?: tr(R.string.load_failed), tr(R.string.retry), info::reload)
                }
            }
        },
        confirmButton = {
            TextButton({
                busy = true
                scope.launch {
                    if (!DataOps.verify(act)) { busy = false; snack.show(tr(R.string.dc_verify_failed)); return@launch }
                    DataOps.mine = true
                    runCatching { g.client.request("data.reset", jsonOf("confirm_name" to v, "verify" to jsonOf("device" to true)), timeoutMs = LONG_MS) }
                        .onSuccess { snack.show(tr(R.string.dc_reset_done)); delay(800); restartApp(g.app) }
                        .onFailure { e -> busy = false; DataOps.mine = false; snack.show(dataOpErrorText(e, tr(R.string.dc_reset_failed), tr(R.string.dc_reset_failed))) }
                }
            }, enabled = ok) { Text(tr(if (busy) R.string.dc_resetting else R.string.dc_reset_action), color = if (ok) Muse.destructive else Muse.textTertiary) }
        },
        dismissButton = { TextButton(onDismiss, enabled = !busy) { Text(tr(R.string.cancel), color = Muse.text) } },
        containerColor = Muse.surface,
    )
}

/** D8 新增文案（strings.xml 的键与英文由 WP-7 统一落盘，见交接清单） */
private object ReportText {
    const val UPLOAD_SWITCH = "同步上传脱敏日志给 Familiar 团队排查（不含聊天内容与密钥）"
    const val UPLOAD_DESC = "上传的是已脱敏的日志和应用版本、机型、系统信息；不含聊天内容与密钥，任何密码和令牌都已抹掉。"
    const val PRIVACY_UPLOAD = "报告含应用版本、机型和系统信息。勾了上面那项才会把脱敏日志同步给 Familiar 团队排查。"
    const val LOCAL_ONLY = "已脱敏保存到本机；这台 Familiar 没配置上传地址，不会外发。"
    const val UPLOADED = "脱敏日志已上传给 Familiar 团队。"
    const val UPLOAD_FAILED = "脱敏日志上传失败，报告已在本机留档。"
    const val NOT_UPLOADED = "这次没有上传脱敏日志，报告只存在本机。"
    const val RETRY_UPLOAD = "重试上传"
    const val RETRYING = "正在上传…"
}

/** 一次提交的结果（D8）：报告号 + 这台 Familiar 能不能上传 + 上传态（skipped / uploaded / failed） */
data class ReportResult(val id: String, val uploadConfigured: Boolean, val uploadStatus: String = "", val error: String? = null) {
    val uploadFailed get() = uploadConfigured && uploadStatus == "failed"
}

/** 上传结果那句话：没配上传地址就老实说在本机，配了就按 Core 回的上传态说 */
private fun uploadLine(r: ReportResult): String = when {
    !r.uploadConfigured -> ReportText.LOCAL_ONLY
    r.uploadStatus == "uploaded" -> ReportText.UPLOADED
    r.uploadFailed -> ReportText.UPLOAD_FAILED
    else -> ReportText.NOT_UPLOADED
}

@Composable
fun ReportIssuePage() {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var desc by remember { mutableStateOf("") }
    var logs by remember { mutableStateOf(false) }
    var upload by remember { mutableStateOf(true) }  // D8：开关出现时默认勾选（只有官方档配了上传地址才会出现）
    var busy by remember { mutableStateOf(false) }
    var retrying by remember { mutableStateOf(false) }
    var result by remember { mutableStateOf<ReportResult?>(null) }
    // 这台 Familiar 收不收外发的报告（reports.config 的 upload_configured）：开源 / 自托管默认留空，开关不出现，也不假装上传
    val configured = rememberLoader { g.client.request("reports.config").bool("upload_configured") == true }
    val canUpload = configured.data == true
    // 勾了「同步上传脱敏日志」就必须带上日志，否则没东西可传：两个开关在这里合成一个「这次带不带日志」
    val withLogs = logs || (canUpload && upload)
    val drafts by Uploads.drafts.collectAsStateWithLifecycle()
    val files = drafts[REPORT_KEY].orEmpty()
    val uploading = files.any { it.status == Uploads.Status.Uploading || it.status == Uploads.Status.Waiting || it.status == Uploads.Status.Preparing }
    val pick = rememberPicker(
        imageOnly = false, multiple = true, mime = arrayOf("*/*"),
        onPicked = { us -> if (us.isNotEmpty()) Uploads.add(g, REPORT_KEY, us) { snack.show(it) } },
        onNotice = { n -> n.show(snack) },
    )
    // 有传失败的附件不能提交：Uploads.take 现在把失败项留在草稿里，不拦就会静默漏传、还留到下一次反馈（同输入框）
    val ok = desc.isNotBlank() && !busy && !uploading && files.none { it.status == Uploads.Status.Error }
    // 上传失败重试：报告已经在本机留档，只重发那一次上传（同一个报告号）
    val retry: (ReportResult) -> Unit = { res ->
        retrying = true
        scope.launch {
            runCatching { g.client.request("reports.upload", jsonOf("report_id" to res.id), timeoutMs = 60_000) }
                .onSuccess { r -> result = res.copy(uploadStatus = r.str("upload_status") ?: "uploaded", error = r.str("error")) }
                .onFailure { snack.show(ReportText.UPLOAD_FAILED) }
            retrying = false
        }
    }

    result?.let { res ->
        MuseCard {
            Text(tr(R.string.ri_saved), style = MuseType.cardTitle)
            Text(uploadLine(res), style = MuseType.caption, color = if (res.uploadFailed) Muse.destructive else Muse.textSecondary, modifier = Modifier.padding(top = 6.dp))
            if (res.id.isNotBlank()) Text(tr(R.string.ri_help), style = MuseType.caption, modifier = Modifier.padding(top = 6.dp))
            FlowRow(Modifier.padding(top = 12.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                if (res.id.isNotBlank()) Pill(tr(R.string.ri_copy_id), {
                    val copied = runCatching { copyText(g.app, res.id) }.isSuccess
                    snack.show(tr(if (copied) R.string.copied_short else R.string.copy_failed))
                }, compact = true)
                if (res.uploadFailed) Pill(if (retrying) ReportText.RETRYING else ReportText.RETRY_UPLOAD, { retry(res) }, compact = true, enabled = !retrying)
                Pill(tr(R.string.ri_again), { result = null }, kind = PillKind.Ghost, compact = true)
            }
        }
        return
    }
    Text(tr(R.string.ri_what), style = MuseType.section, modifier = Modifier.padding(bottom = 8.dp))
    OutlinedTextField(desc, { if (it.length <= 5000) desc = it }, textStyle = MuseType.body, enabled = !busy,
        placeholder = { Text(tr(R.string.ri_placeholder), style = MuseType.body, color = Muse.textTertiary) },
        modifier = Modifier.fillMaxWidth().heightIn(min = 120.dp).semantics { contentDescription = tr(R.string.ri_what) })
    Text(tr(R.string.ri_attachments), style = MuseType.section, modifier = Modifier.padding(top = 20.dp, bottom = 8.dp))
    MuseCard(padding = PaddingValues(0.dp)) {
        files.forEach { f ->
            Row(Modifier.fillMaxWidth().heightIn(min = 56.dp).padding(start = 16.dp, end = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                Icon(if (f.kind == "image") FamiliarIcons.image else FamiliarIcons.file, null, Modifier.size(20.dp), tint = Muse.textSecondary)
                Spacer(Modifier.size(14.dp))
                Column(Modifier.weight(1f)) {
                    Text(f.name, style = MuseType.body, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Text(when (f.status) {
                        Uploads.Status.Error -> f.err ?: ""
                        Uploads.Status.Done -> android.text.format.Formatter.formatShortFileSize(g.app, f.size)
                        else -> tr(R.string.dc_uploading_fmt, (f.progress * 100).toInt())
                    }, style = MuseType.caption.copy(color = Muse.textSecondary))
                }
                IconButton({ Uploads.remove(REPORT_KEY, f.id) }, enabled = !busy) { Icon(FamiliarIcons.close, tr(R.string.ri_remove), Modifier.size(16.dp), tint = Muse.textSecondary) }
            }
            HorizontalDivider(color = Muse.divider, thickness = 1.dp)
        }
        DcRow(FamiliarIcons.clip, tr(R.string.ri_add_attachment), null, enabled = !busy) { pick.launch() }
    }
    Spacer(Modifier.size(16.dp))
    MuseCard(padding = PaddingValues(start = 16.dp, end = 16.dp, top = 4.dp, bottom = 14.dp)) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            Text(tr(R.string.ri_logs), style = MuseType.body, modifier = Modifier.weight(1f))
            // 勾了「同步上传」时日志必然带上（否则没东西可传），这时这一格显示为已勾且不可单独关掉
            Switch(withLogs, { logs = it }, enabled = !busy && !(canUpload && upload), modifier = Modifier.semantics { contentDescription = tr(R.string.ri_logs) },
                colors = SwitchDefaults.colors(checkedTrackColor = Muse.accent, checkedThumbColor = Muse.surface, uncheckedTrackColor = Muse.fill,
                    uncheckedBorderColor = Muse.divider, uncheckedThumbColor = Muse.textTertiary))
        }
        Text(tr(R.string.ri_logs_desc), style = MuseType.caption, color = Muse.textSecondary)
    }
    // D8：只有这台 Familiar 配了接收地址才出这个开关（开源 / 自托管默认没有，也就不假装能上传）
    if (canUpload) {
        Spacer(Modifier.size(12.dp))
        MuseCard(padding = PaddingValues(start = 16.dp, end = 16.dp, top = 4.dp, bottom = 14.dp)) {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Text(ReportText.UPLOAD_SWITCH, style = MuseType.body, modifier = Modifier.weight(1f))
                Switch(upload, { upload = it }, enabled = !busy, modifier = Modifier.semantics { contentDescription = ReportText.UPLOAD_SWITCH },
                    colors = SwitchDefaults.colors(checkedTrackColor = Muse.accent, checkedThumbColor = Muse.surface, uncheckedTrackColor = Muse.fill,
                        uncheckedBorderColor = Muse.divider, uncheckedThumbColor = Muse.textTertiary))
            }
            Text(ReportText.UPLOAD_DESC, style = MuseType.caption, color = Muse.textSecondary)
        }
    }
    Text(if (canUpload) ReportText.PRIVACY_UPLOAD else tr(R.string.ri_privacy), style = MuseType.caption, color = Muse.textSecondary,
        modifier = Modifier.padding(vertical = 12.dp))
    Pill(tr(if (busy) R.string.ri_saving else R.string.ri_submit), {
        busy = true
        scope.launch {
            // 勾了「添加记录和诊断信息」：这台手机的落盘日志（diag/AppLog.kt，最近 2 天 + 7 天内崩溃记录，写出时已脱敏）作为一个附件传给 Core，
            // 由 Core 连它自己的日志一起打进 report.zip 留档；传不上就不带，报告照发
            val taken = Uploads.take(REPORT_KEY)
            val mine = taken.map { it.fileId }
            val phoneLog = if (withLogs && mine.size < Uploads.MAX_COUNT) runCatching { uploadPhoneLog(g) }.getOrNull() else null
            val ids = mine + listOfNotNull(phoneLog)
            val pi = runCatching { g.app.packageManager.getPackageInfo(g.app.packageName, 0) }.getOrNull()
            // os 带上 ROM 版本号（Build.DISPLAY：MIUI / ColorOS 等的版本在这里），保活类问题最要看它
            val client = jsonOf("platform" to "android", "app_version" to (pi?.versionName ?: ""), "build" to (pi?.longVersionCode?.toString() ?: ""),
                "os" to "Android ${android.os.Build.VERSION.RELEASE} · ${android.os.Build.DISPLAY}", "device" to "${android.os.Build.MANUFACTURER} ${android.os.Build.MODEL}",
                "locale" to java.util.Locale.getDefault().toLanguageTag())
            // upload 只在新 Core 上带（旧 Core 的 reports.create 不收这个键，多带就整条被拒）
            val params = mutableListOf<Pair<String, Any?>>("description" to desc.trim(), "file_ids" to ids, "include_logs" to withLogs, "client" to client)
            if (canUpload) params += "upload" to upload
            runCatching { g.client.request("reports.create", jsonOf(*params.toTypedArray()), timeoutMs = 120_000) }
                .onSuccess { r ->
                    // 回包说没回包说的算：一台机器是不是真能上传，以 Core 这一趟的判断为准
                    result = ReportResult(r.str("report_id").orEmpty(), r.bool("upload_configured") == true,
                        r.str("upload_status") ?: "", r.str("error"))
                    desc = ""; logs = false; upload = true
                }
                .onFailure { Uploads.putBack(REPORT_KEY, taken); snack.show(tr(R.string.ri_failed)) } // 附件放回草稿，重试不会漏
            busy = false
        }
    }, kind = PillKind.Primary, enabled = ok)
}
