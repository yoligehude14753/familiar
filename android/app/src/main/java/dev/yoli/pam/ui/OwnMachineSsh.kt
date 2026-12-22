// 设置 › 用我自己的机器 › 手机代装（同 web pages/AddServer.tsx、Mac InstallProgressView / ReadyView）：
// 表单（「服务器」一格 + 密码：`ssh user@host -p 2222` / `user@host:2222` / `host` 都认，没写用户按 root、没写端口按 22，解析在 ownmachine/SshTarget.kt）
// → 进度（固定 6 步，每步预计用时，当前步假进度条，完成打勾、自动前进；失败给原因 + 重试）→ 就绪页。表单下方另有「已经在服务器上装好了？扫终端里的二维码」（复用 JoinScan）和「复制给 AI 助手，让它帮我装好」（AgentPrompt.kt）。
// 不出现终端命令；除服务器这一格外不要求填地址 / 模型名 / 协议 / 端口。密码只在这一页的内存里（不进 saved state、不存盘），重试回表单时还在。
// 安装本身跑在 ownmachine/OwnMachineSetup（进程级），离开页面不打断；就绪页四行：模型、执行环境（云电脑）、独立数据空间、主动产出。
// 模型一行（docs/design/onboarding.md §3.1）：引擎由 Core 自己探测登记，刚装完可能还没好——调一次 models.autosetup 并等 models.list 变可用（最多 60 秒）；
// choose 时列候选、点「接上」→ models.adopt；none / failed / 超时显示原因，留「填 API key」并加「让 Familiar 帮我配」（autosetup {lan:true}）。旧 Core 没有这些方法：同以前。
package dev.yoli.pam.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableDoubleStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.R
import dev.yoli.pam.net.AuthApi
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.ownmachine.AutoSetup
import dev.yoli.pam.ownmachine.EngineChoice
import dev.yoli.pam.ownmachine.InstallProgress
import dev.yoli.pam.ownmachine.InstallSteps
import dev.yoli.pam.ownmachine.OwnMachineSetup
import dev.yoli.pam.ownmachine.ReadyChecks
import dev.yoli.pam.ownmachine.ReadyLine
import dev.yoli.pam.ownmachine.SshTarget
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.tr
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import okhttp3.Request
import java.util.concurrent.TimeUnit

/** 就绪页等模型：每 3 秒重读一次 models.list，最多等 60 秒 */
private const val READY_POLL_MS = 3_000L
private const val READY_WAIT_NS = 60_000_000_000L

@Composable
fun SshInstallFlow(onBack: () -> Unit, onManual: () -> Unit, onAdopted: (() -> Unit)?, onModelSetup: (() -> Unit)?) {
    val g = LocalGraph.current
    val st by OwnMachineSetup.state.collectAsStateWithLifecycle()
    var server by rememberSaveable { mutableStateOf("") }
    var password by remember { mutableStateOf("") }
    when (st.phase) {
        OwnMachineSetup.Phase.IDLE -> SettingsShell(tr(R.string.oms_form_title), onBack) {
            // 上次装到一半 App 被关掉 / 断网：预填地址，提示填密码接着装（install_core.sh 按检查点续，装好的部分不重装）
            var pending by remember { mutableStateOf(OwnMachineSetup.pending(g)) }
            pending?.let { pd ->
                LaunchedEffect(pd) { if (server.isBlank()) server = OwnMachineSetup.serverText(pd) }
                Text(tr(R.string.oms_resume_fmt, tr(InstallSteps.LABELS[pd.step.coerceIn(0, InstallSteps.COUNT - 1)])),
                    style = MuseType.body, color = Muse.text, modifier = Modifier.padding(bottom = 4.dp))
                TextButton(onClick = { OwnMachineSetup.forgetPending(g); pending = null; server = "" }) { Text(tr(R.string.oms_resume_forget)) }
            }
            SshForm(server, password, { server = it }, { password = it },
                onStart = { t -> OwnMachineSetup.start(g, t.host, t.port, t.user, password) },
                onManual = onManual)
        }
        OwnMachineSetup.Phase.RUNNING, OwnMachineSetup.Phase.FAILED -> SettingsShell(tr(R.string.oms_progress_title), onBack) {
            SshProgress(st.progress, failed = st.phase == OwnMachineSetup.Phase.FAILED, onRetry = { OwnMachineSetup.reset() },
                onTrustNewKey = if (st.hostKeyChanged) { { OwnMachineSetup.trustNewHostKey() } } else null)
        }
        OwnMachineSetup.Phase.READY -> SettingsShell(tr(R.string.oms_ready_title), { OwnMachineSetup.reset(); onBack() }) {
            SshReady(onStart = { OwnMachineSetup.reset(); (onAdopted ?: onBack)() },
                onModelSetup = onModelSetup?.let { f -> { OwnMachineSetup.reset(); f() } })
        }
    }
}

@Composable
private fun SshForm(
    server: String, password: String, setServer: (String) -> Unit, setPassword: (String) -> Unit,
    onStart: (SshTarget) -> Unit, onManual: () -> Unit,
) {
    // 「服务器」一格：ssh user@host -p 2222 / user@host:2222 / host 都认（ownmachine/SshTarget.kt）；认得出且密码非空才能开始
    val target = remember(server) { SshTarget.parse(server) }
    val colors = OutlinedTextFieldDefaults.colors(focusedBorderColor = Muse.accent, focusedLabelColor = Muse.accent)
    Text(tr(R.string.oms_form_desc), style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(bottom = 16.dp))
    OutlinedTextField(server, setServer, Modifier.fillMaxWidth(), singleLine = true, colors = colors,
        label = { Text(tr(R.string.oms_host)) }, placeholder = { Text(tr(R.string.oms_host_ph)) },
        supportingText = { Text(tr(R.string.oms_host_hint)) },
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, autoCorrectEnabled = false))
    Spacer(Modifier.size(10.dp))
    OutlinedTextField(password, setPassword, Modifier.fillMaxWidth(), singleLine = true, colors = colors,
        label = { Text(tr(R.string.oms_password)) }, visualTransformation = PasswordVisualTransformation(),
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password, autoCorrectEnabled = false))
    Spacer(Modifier.size(16.dp))
    Button(onClick = { target?.let(onStart) }, enabled = target != null && password.isNotEmpty(), modifier = Modifier.fillMaxWidth(),
        colors = ButtonDefaults.buttonColors(containerColor = Muse.accent, contentColor = Muse.surface)) { Text(tr(R.string.oms_start)) }
    TextButton(onClick = onManual, modifier = Modifier.padding(top = 4.dp)) {
        Text(tr(R.string.oms_manual_link), style = MuseType.caption, color = Muse.textSecondary)
    }
    ScanInstalledEntry()
    AgentInstallBlock(AgentPrompt.Kind.SERVER, Modifier.padding(top = 12.dp))
}

/** 次要入口：服务器上已经装好（不带参数的安装命令跑完，终端里打印了二维码和 familiar://join#… 链接）→ 复用扫码加入（JoinScan.kt）。
 * 去向同「我没有服务器」那一页：Graph.join 按链接去连，首次打开页连上后自己进主界面；失败在这里显示一行。
 * 本机已有登录会话时不显示：有会话时连接只认会话（Graph.resolveCredentials），扫来的链接不会生效 */
@Composable
private fun ScanInstalledEntry() {
    val g = LocalGraph.current
    if (remember { g.store.session() != null }) return
    val err by g.joinError.collectAsStateWithLifecycle()
    var open by remember { mutableStateOf(false) }
    TextButton(onClick = { open = true }) {
        Text(tr(R.string.oms_scan_link), style = MuseType.caption, color = Muse.textSecondary)
    }
    err?.let { Text(it, style = MuseType.caption, color = Muse.destructive) }
    if (open) JoinDialog(body = tr(R.string.oms_scan_body)) { open = false }
}

/** 当前该显示成「进行中」的步：上一步刚 done 时就把下一步当当前步（自动前进，等中继 / 首次登录时也有进度条在走） */
internal fun displayStep(p: InstallProgress?): Int {
    val s = p?.step ?: 0
    return if (p?.state == "done" && s < InstallSteps.COUNT - 1) s + 1 else s
}

@Composable
private fun SshProgress(p: InstallProgress?, failed: Boolean, onRetry: () -> Unit, onTrustNewKey: (() -> Unit)? = null) {
    androidx.compose.runtime.DisposableEffect(Unit) { OwnMachineSetup.watching = true; onDispose { OwnMachineSetup.watching = false } }
    val cur = displayStep(p)
    val allDone = p?.state == "done" && p.step == InstallSteps.COUNT - 1
    // 当前步计时：换步时重置
    var elapsed by remember { mutableDoubleStateOf(0.0) }
    LaunchedEffect(cur, failed) {
        val t0 = System.nanoTime(); elapsed = 0.0
        while (!failed) { delay(100); elapsed = (System.nanoTime() - t0) / 1e9 }
    }
    OmGroup {
        for (i in 0 until InstallSteps.COUNT) {
            if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
            val isCur = i == cur
            val bad = isCur && failed
            val done = i < cur || (isCur && allDone)
            val label = tr(InstallSteps.LABELS[i])
            val a11y = tr(when { bad -> R.string.oms_a11y_failed; done -> R.string.oms_a11y_done; isCur -> R.string.oms_a11y_running; else -> R.string.oms_a11y_todo })
            Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp).semantics(mergeDescendants = true) { stateDescription = a11y }) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    when {
                        bad -> MarkBox(OmMark.BAD)
                        done -> MarkBox(OmMark.OK)
                        isCur -> CircularProgressIndicator(Modifier.size(22.dp), color = Muse.accent, strokeWidth = 2.dp)
                        else -> MarkBox(OmMark.UNKNOWN)
                    }
                    Spacer(Modifier.size(12.dp))
                    Text(label, style = if (isCur) MuseType.cardTitle else MuseType.body,
                        color = if (i <= cur) Muse.text else Muse.textSecondary, modifier = Modifier.weight(1f))
                    if (!done && !bad) Text(tr(InstallSteps.ESTIMATES[i]), style = MuseType.caption, color = Muse.textSecondary)
                }
                if (isCur && !bad && !done) {
                    val v = InstallSteps.fakeProgress(elapsed, false).toFloat()
                    LinearProgressIndicator(progress = { v }, color = Muse.accent, trackColor = Muse.fill,
                        modifier = Modifier.fillMaxWidth().padding(start = 34.dp, top = 8.dp).semantics { contentDescription = label })
                }
            }
        }
    }
    if (failed) {
        val msg = InstallSteps.errorTextRes(p?.code)?.let { tr(it) } ?: p?.error.orEmpty()
        Text(msg, style = MuseType.body, color = Muse.destructive, modifier = Modifier.padding(top = 14.dp))
        // 短说明之外，脚本 / 安装器给的具体原因也列出来（比如 commandFailed 时就是脚本的中文原因，上面已经是它，不重复）
        val detail = p?.error?.takeIf { it.isNotBlank() && it != msg }
        if (detail != null) Text(detail, style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(top = 6.dp))
        if (onTrustNewKey != null) {
            // 指纹变了：说清两种可能，用户确认是自己重装的才继续（原则 10：交给用户，确认后从原地接着做）
            Text(tr(R.string.oms_fp_explain), style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(top = 6.dp))
            Button(onClick = onTrustNewKey, modifier = Modifier.padding(top = 12.dp),
                colors = ButtonDefaults.buttonColors(containerColor = Muse.accent, contentColor = Muse.surface)) { Text(tr(R.string.oms_fp_continue)) }
            TextButton(onClick = onRetry) { Text(tr(R.string.oms_fp_back)) }
        } else Button(onClick = onRetry, modifier = Modifier.padding(top = 12.dp),
            colors = ButtonDefaults.buttonColors(containerColor = Muse.accent, contentColor = Muse.surface)) { Text(tr(R.string.oms_retry)) }
    } else {
        Text(tr(if (p?.reconnecting == true) R.string.oms_reconnecting else R.string.oms_keep_hint), style = MuseType.caption,
            color = if (p?.reconnecting == true) Muse.text else Muse.textSecondary, modifier = Modifier.padding(top = 12.dp))
    }
}

private data class RowVal(val mark: OmMark, val text: String)

private fun lineVal(l: ReadyLine, okText: String): RowVal = when (l) {
    ReadyLine.Checking -> RowVal(OmMark.RUN, tr(R.string.oms_val_checking))
    ReadyLine.Ok -> RowVal(OmMark.OK, okText)
    is ReadyLine.Failed -> RowVal(OmMark.BAD, l.reason)
    is ReadyLine.Unverified -> RowVal(OmMark.UNKNOWN, tr(R.string.oms_val_unverified_fmt, l.reason))
}

@Composable
private fun SshReady(onStart: () -> Unit, onModelSetup: (() -> Unit)?) {
    val g = LocalGraph.current
    val conn by g.client.state.collectAsStateWithLifecycle()
    val online = conn is ConnState.Connected
    var model by remember { mutableStateOf<Pair<Boolean, Boolean>?>(null) } // (有可用来源, 共享算力链接能用)
    var browser by remember { mutableStateOf<ReadyLine>(ReadyLine.Checking) }
    var proactive by remember { mutableStateOf<Boolean?>(null) }
    var checked by remember { mutableStateOf(false) }
    // 模型一行还没好时：引擎由 Core 自己探测、登记、自检（models.autosetup / models.adopt），这里只显示结果
    val scope = rememberCoroutineScope()
    var linking by remember { mutableStateOf(false) }           // 正在接：autosetup 在跑，或在等 models.list 变可用
    var auto by remember { mutableStateOf<AutoSetup?>(null) }   // 最近一次 autosetup 的结果
    var canAuto by remember { mutableStateOf(true) }            // 旧 Core 没有 models.autosetup：界面同以前
    var timedOut by remember { mutableStateOf(false) }
    var adopting by remember { mutableStateOf<String?>(null) }  // 正在接的候选（base_url）
    var adoptErr by remember { mutableStateOf<String?>(null) }
    var tried by remember { mutableStateOf(false) }

    suspend fun readModels(): Boolean {
        runCatching { ReadyChecks.models(g.client.request("models.list")) }.getOrNull()?.let { model = it }
        return model?.first == true
    }

    /** 调一次 models.autosetup（最长 120 秒），同时每 3 秒重读 models.list：Core 启动后自己也在探测登记，可能先一步变可用。
     * choose / none / failed 就是答案；说接上了（或调用没回来）而 models.list 还没变，等到开始后 60 秒为止 */
    suspend fun link(lan: Boolean) {
        if (linking) return
        linking = true; auto = null; timedOut = false; adoptErr = null
        try {
            coroutineScope {
                val end = System.nanoTime() + READY_WAIT_NS
                val call = async { runCatching { g.client.request("models.autosetup", if (lan) jsonOf("lan" to true) else JsonObject(emptyMap()), timeoutMs = 120_000) } }
                var res: AutoSetup? = null
                var answered = false
                while (!readModels()) {
                    if (!answered && call.isCompleted) {
                        answered = true
                        val r = call.await()
                        res = r.getOrNull()?.let(ReadyChecks::autosetup)
                        // 旧 Core 没有这个方法（unknown_method），或回包不认识：当作没有这个能力
                        if ((r.exceptionOrNull() as? RpcException)?.code == "unknown_method" || (r.isSuccess && res == null)) { canAuto = false; break }
                        if (res?.connected == false) break
                        continue // 说接上了：马上重读一次
                    }
                    if (answered && System.nanoTime() >= end) break
                    if (answered) delay(READY_POLL_MS) else withTimeoutOrNull(READY_POLL_MS) { call.join() }
                }
                call.cancel()
                auto = res
                timedOut = model?.first != true && canAuto && res?.connected != false
            }
        } finally { linking = false }
    }

    suspend fun adopt(c: EngineChoice) {
        adopting = c.baseUrl; adoptErr = null
        try {
            val r = runCatching {
                g.client.request("models.adopt", buildJsonObject { put("base_url", c.baseUrl); c.model?.let { put("model", it) } }, timeoutMs = 120_000)
            }
            val err = r.fold({ ReadyChecks.adoptError(it) }, { userMessage(it) })
            if (err == null) { auto = null; timedOut = false; readModels() } else adoptErr = err.ifBlank { tr(R.string.oms_adopt_failed) }
        } finally { adopting = null }
    }

    LaunchedEffect(online) {
        if (!online && checked) return@LaunchedEffect
        readModels()
        // 刚装完时 Core 可能还在探测登记：模型不可用就接一次（只自动一次，跑在页面作用域里，连接抖一下不打断）
        if (model?.first == false && !tried) { tried = true; scope.launch { link(lan = false) } }
        proactive = runCatching { g.client.request("proactive.settings").bool("enabled") ?: true }.getOrNull() ?: proactive
        browser = browserCheck(g)
        checked = true
    }
    val entry = g.store.customEntry()?.url
    val onEntry = online && entry != null && g.store.session()?.coreUrl?.trimEnd('/') == entry.trimEnd('/')
    val choices = auto?.takeIf { it.status == "choose" && model?.first == false && !linking }?.candidates.orEmpty()
    val rows = listOf(
        R.string.oms_row_model to when (val m = model) {
            null -> if (checked) RowVal(OmMark.UNKNOWN, tr(R.string.oms_val_unverified_fmt, tr(R.string.oms_reason_offline))) else RowVal(OmMark.RUN, tr(R.string.oms_val_checking))
            else -> if (m.first) RowVal(OmMark.OK, tr(R.string.oms_val_ok)) else if (linking) RowVal(OmMark.RUN, tr(R.string.oms_val_linking)) else RowVal(OmMark.BAD, tr(R.string.oms_val_none))
        },
        R.string.oms_row_exec to lineVal(browser, tr(R.string.oms_val_ok)),
        R.string.oms_row_data to (if (onEntry) RowVal(OmMark.OK, tr(R.string.oms_val_data))
            else if (checked) RowVal(OmMark.UNKNOWN, tr(R.string.oms_val_unverified_fmt, tr(R.string.oms_reason_offline))) else RowVal(OmMark.RUN, tr(R.string.oms_val_checking))),
        R.string.oms_row_proactive to when (proactive) {
            true -> RowVal(OmMark.OK, tr(R.string.oms_val_on))
            false -> RowVal(OmMark.UNKNOWN, tr(R.string.oms_val_off))
            null -> if (checked) RowVal(OmMark.UNKNOWN, tr(R.string.oms_val_unverified_fmt, tr(R.string.oms_reason_offline))) else RowVal(OmMark.RUN, tr(R.string.oms_val_checking))
        },
    )
    Text(tr(R.string.oms_ready_desc), style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.padding(bottom = 12.dp))
    OmGroup {
        rows.forEachIndexed { i, (label, v) ->
            if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
            Row(Modifier.fillMaxWidth().padding(16.dp).semantics(mergeDescendants = true) {}, verticalAlignment = Alignment.CenterVertically) {
                MarkBox(v.mark)
                Spacer(Modifier.size(12.dp))
                Text(tr(label), style = MuseType.body, modifier = Modifier.weight(1f))
                Spacer(Modifier.size(8.dp))
                Text(v.text, style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.weight(1f, fill = false))
            }
            // 模型一行下面：局域网里找到的候选，点「接上」才登记（models.adopt）
            if (i == 0) for (c in choices) {
                Row(Modifier.fillMaxWidth().padding(start = 50.dp, end = 16.dp, bottom = 12.dp), verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text(c.label, style = MuseType.body)
                        c.model?.let { Text(it, style = MuseType.caption, color = Muse.textSecondary) }
                    }
                    Spacer(Modifier.size(8.dp))
                    Pill(tr(if (adopting == c.baseUrl) R.string.oms_adopting else R.string.oms_adopt), { scope.launch { adopt(c) } },
                        enabled = adopting == null, compact = true)
                }
            }
        }
    }
    val m = model
    if (m != null && !m.first && !linking) {
        // 一句话：接候选失败的原因 / autosetup 给的原因 / 等超时；都没有时是原来的说明
        val why = adoptErr ?: auto?.reason?.takeIf { it.isNotBlank() } ?: if (timedOut) tr(R.string.oms_model_timeout) else null
        Text(why ?: tr(if (m.second) R.string.oms_no_model_share else R.string.oms_no_model), style = MuseType.body,
            color = if (adoptErr != null) Muse.destructive else Muse.textSecondary, modifier = Modifier.padding(top = 14.dp))
        val fill = ButtonDefaults.buttonColors(containerColor = Muse.fill, contentColor = Muse.text)
        if (onModelSetup != null) Button(onClick = onModelSetup, modifier = Modifier.padding(top = 8.dp), colors = fill) {
            Text(tr(if (m.second) R.string.oms_setup_share else R.string.oms_setup))
        }
        // 把局域网也找一遍（models.autosetup {lan:true}），结果同上面的方式显示
        if (canAuto) Button(onClick = { scope.launch { link(lan = true) } }, enabled = adopting == null, modifier = Modifier.padding(top = 8.dp), colors = fill) {
            Text(tr(R.string.oms_auto))
        }
    }
    Spacer(Modifier.size(16.dp))
    Button(onClick = onStart, modifier = Modifier.fillMaxWidth(),
        colors = ButtonDefaults.buttonColors(containerColor = Muse.accent, contentColor = Muse.surface)) { Text(tr(R.string.oms_start_using)) }
}

/** GET /v1/browser/selfcheck（Noise 连着时 Tunnel 走加密通道），10 秒总超时；出错一律未验证 */
private suspend fun browserCheck(g: dev.yoli.pam.Graph): ReadyLine = withContext(Dispatchers.IO) {
    val s = g.store.session() ?: return@withContext ReadyLine.Unverified(tr(R.string.oms_reason_offline))
    runCatching {
        val req = Request.Builder().url(AuthApi.httpBase(s.coreUrl) + "/v1/browser/selfcheck")
            .header("Authorization", "Bearer ${s.accessToken}").header("Accept", "application/json").build()
        g.http.newBuilder().callTimeout(10, TimeUnit.SECONDS).build().newCall(req).execute().use { r ->
            ReadyChecks.browser(r.code, r.body?.string().orEmpty(), tr(R.string.oms_reason_unparsed), tr(R.string.oms_reason_failed))
        }
    }.getOrElse { ReadyLine.Unverified(it.message ?: tr(R.string.oms_reason_unparsed)) }
}
