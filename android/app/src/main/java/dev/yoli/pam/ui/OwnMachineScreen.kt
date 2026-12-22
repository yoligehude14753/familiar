// 设置 › 用我自己的机器 = 「运行主机（Agent Computer）」页（Android）。默认走「手机代装」（ui/OwnMachineSsh.kt：填「服务器」一格
// （ssh user@host 这类写法）和密码，手机经 SSH 跑安装脚本，同 Mac；表单下方有扫服务器终端二维码的入口）；
// 本文件是已登记入口的管理页 + 两条不靠官方中继的路（D4 + D11）：
//   1) 粘贴已装好主机的加入链接（服务器上跑完安装命令打出来的 familiar://join#… 或电脑「添加设备」给的一次性链接）→ Graph.join 直接去连；
//   2) 折叠的「复制给 AI / 自己在服务器上跑一行命令」（生成接入码 → 一行命令 → 长轮询等机器经中继报到 → 存成自选入口、立刻重连 → 就绪清单）。
// 换主机时默认「自动带走当前记忆与聊天」：HostHandoff 先在旧主机静默 data.export 落到本机缓存 → 切到新主机 → 等 hello_ok（连上、
//   会话已换）之前绝不覆写旧会话 → 只有新主机还是空白库（core.status is_empty）才分块上传 data.import；失败保留缓存，界面给「重试」。
// 这四个阶段是**串行**的（CarryFlow）：导出（旧 Core 在线）→ 断开 → 等**新的** Connected → 导入（新 Core 在线）。以前是「切完再去请求」，
//   而 Graph.join 里的 forceReconnect 正好在同一拍掐掉旧连接，request 撞上去抛 RpcException 一路穿到 main，真机 2/2 被杀（P0）。
//   现在每一步之间都等状态就绪，任何一步失败（RpcException / 超时 / 上传失败）都落成 CarryResult + OM_CARRY_FAILED，不抛给调用方。
// 中继端点（relay/worker.js）：POST /join（X-Platform-Token）→ {code, expires_in}；GET /wait?code= 最长挂 25 s →
//   {status:'ready', host_id, core_pub?} | {status:'pending'} | 404 {status:'not_found'}。
// 安装命令（proto/CONTRACT.md「一键安装」）：bash -c "$(curl -fsSL <INSTALL_URL>)" -- --join <code>
// 入口 Overlay.SettingsPage("own-machine")：D7 起不再占设置根页的一行，「设置 › 设备」顶部「运行主机（Agent Computer）」卡片的「切换主机 ›」进来。
package dev.yoli.pam.ui

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.os.SystemClock
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.FileProvider
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.Graph
import dev.yoli.pam.R
import dev.yoli.pam.diag.AppLog
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.FileTransfer
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.net.Uploads
import dev.yoli.pam.ownmachine.ClaimLogin
import dev.yoli.pam.ownmachine.InstallFailure
import dev.yoli.pam.ownmachine.OwnMachineInstaller
import dev.yoli.pam.ownmachine.Pairing
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import java.io.File
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody

// 中继和安装脚本的地址（同 web/src/lib/ownMachine.ts；来源 Endpoints.kt：只有构建时注入）
private val RELAY_URL get() = dev.yoli.pam.Endpoints.relayUrl()
private val PLATFORM_TOKEN get() = dev.yoli.pam.Endpoints.joinToken()
private val INSTALL_URL get() = dev.yoli.pam.Endpoints.siteUrl("/install")
private const val HOST_ID_RE = "[a-z2-7]{16}"
private val EMPTY_BODY = "".toRequestBody(null)

// 界面状态（同 web 的 Phase）
private sealed interface OmPhase {
    data object Idle : OmPhase
    data object Joining : OmPhase
    data class Waiting(val code: String, val claim: String, val expiresAt: Long, val startedAt: Long) : OmPhase {
        override fun toString() = "Waiting($code)" // claim 不进日志
    }
    data object Expired : OmPhase
    data class Error(val msg: String) : OmPhase
    data class InstallError(val reason: String) : OmPhase
    data class Done(val url: String, val hostId: String) : OmPhase
}

// 就绪检查每项状态（同 web readiness 的 Mark）
internal enum class OmMark { OK, BAD, UNKNOWN, RUN }
private data class Readiness(val online: OmMark, val connected: OmMark, val models: OmMark, val computer: OmMark)

// 安装命令（proto/CONTRACT.md「一键安装」）：不能用 `curl … | bash -s`，脚本要读 stdin；带一次性 claim，装好后用它第一次登录
private fun installCmd(code: String, claim: String) = OwnMachineInstaller.manualCommand(INSTALL_URL, code, claim)

// 等待阶段提示（同 web WAIT_HINT，按已等时间估）
private fun waitHint(elapsedS: Long): String = when {
    elapsedS < 60 -> tr(R.string.om_hint_start)
    elapsedS < 300 -> tr(R.string.om_hint_installing)
    elapsedS < 900 -> tr(R.string.om_hint_slow)
    else -> tr(R.string.om_hint_stuck)
}

private fun fmtElapsed(s: Long): String =
    if (s < 60) "${s}s" else "${s / 60}m${(s % 60).toString().padStart(2, '0')}s"

// ---- 中继 HTTP 调用 ----

/** 同 web join()：POST /join → {code, expires_in}；429 抛 rate_limited。响应一律读完或关掉：非 2xx 不读包体也要关，否则连接一直占在池里。 */
internal suspend fun relayJoin(http: okhttp3.OkHttpClient, base: String = RELAY_URL): Pair<String, Long> = withContext(Dispatchers.IO) {
    http.newCall(
        Request.Builder().url("$base/join")
            .post(EMPTY_BODY).addHeader("X-Platform-Token", PLATFORM_TOKEN).build()
    ).execute().use { r ->
        when {
            r.code == 429 -> throw IllegalStateException("rate_limited")
            !r.isSuccessful -> throw IllegalStateException("join ${r.code}")
            else -> {
                val body = r.body?.string() ?: throw IllegalStateException("join_bad_reply")
                val o = runCatching { Json.parseToJsonElement(body).jsonObject }.getOrNull()
                    ?: throw IllegalStateException("join_bad_reply")
                val code = o["code"]?.jsonPrimitive?.content?.takeIf { it.isNotBlank() }
                    ?: throw IllegalStateException("join_bad_reply")
                val exp = o["expires_in"]?.jsonPrimitive?.content?.toLongOrNull() ?: 0L
                code to exp
            }
        }
    }
}

/** 同 web waitOnce()：一次长轮询。返回 ready / pending / notFound / installError。 */
internal sealed interface OmWait {
    data object Pending : OmWait
    data object NotFound : OmWait
    data class Ready(val hostId: String, val corePub: String) : OmWait
    data class InstallError(val reason: String) : OmWait
}

internal suspend fun relayWait(http: okhttp3.OkHttpClient, code: String, base: String = RELAY_URL): OmWait = withContext(Dispatchers.IO) {
    val enc = java.net.URLEncoder.encode(code, "UTF-8")
    http.newCall(Request.Builder().url("$base/wait?code=$enc").build()).execute().use { r ->
        if (r.code == 404) return@use OmWait.NotFound
        if (!r.isSuccessful) throw IllegalStateException("wait ${r.code}")
        val body = r.body?.string() ?: return@use OmWait.Pending
        val o = runCatching { Json.parseToJsonElement(body).jsonObject }.getOrNull() ?: return@use OmWait.Pending
        val status = o["status"]?.jsonPrimitive?.content
        if (status == "ready") {
            val hostId = o["host_id"]?.jsonPrimitive?.content?.takeIf { it.matches(Regex(HOST_ID_RE)) }
                ?: return@use OmWait.Pending
            val pub = listOf("core_pub", "pubkey").firstNotNullOfOrNull {
                o[it]?.jsonPrimitive?.content?.takeIf { v -> v.isNotBlank() }
            } ?: ""
            return@use OmWait.Ready(hostId, pub)
        }
        if (status == "error") {
            val reason = o["reason"]?.jsonPrimitive?.content ?: tr(R.string.om_install_failed)
            return@use OmWait.InstallError(reason)
        }
        OmWait.Pending
    }
}

// ---- 就绪检查 ----

private suspend fun computeReadiness(g: Graph, url: String, conn: ConnState): Readiness =
    withContext(Dispatchers.IO) {
        val online = probeHealth(g.http, url)
        val connected = if (conn is ConnState.Connected) OmMark.OK else OmMark.BAD
        if (connected != OmMark.OK) return@withContext Readiness(online, connected, OmMark.UNKNOWN, OmMark.UNKNOWN)
        val models = runCatching {
            val o: JsonObject = g.client.request("core.status")
            if (o.bool("relay_ok") == true) OmMark.OK else OmMark.BAD
        }.getOrNull() ?: OmMark.UNKNOWN
        val computer = runCatching {
            val o: JsonObject = g.client.request("desktop.status")
            if (o.bool("enabled") == true && o.bool("connected") == true) OmMark.OK else OmMark.BAD
        }.getOrNull() ?: OmMark.UNKNOWN
        Readiness(online, connected, models, computer)
    }

/** 入口在不在线：GET /v1/health，只看状态码，响应关掉；连不上是 UNKNOWN */
internal fun probeHealth(http: okhttp3.OkHttpClient, url: String): OmMark = runCatching {
    http.newCall(Request.Builder().url("$url/v1/health").build()).execute().use { r -> if (r.code == 200) OmMark.OK else OmMark.BAD }
}.getOrNull() ?: OmMark.UNKNOWN

// ---- 状态机：join → wait loop → adopt ----

/** 同 web start()：发 join、长轮询等 ready / not_found / 过期；ready 时 adoptOwnMachine。 */
private suspend fun startJoin(g: Graph, setPhase: (OmPhase) -> Unit) {
    setPhase(OmPhase.Joining)
    val code: String; val expiresIn: Long
    try {
        val (c, e) = relayJoin(g.http); code = c; expiresIn = e
    } catch (e: Exception) {
        setPhase(OmPhase.Error(if (e.message == "rate_limited") tr(R.string.om_rate_limited) else tr(R.string.om_join_error)))
        return
    }
    val expiresAt = System.currentTimeMillis() + expiresIn * 1000L
    val startedAt = SystemClock.elapsedRealtime()
    val claim = OwnMachineInstaller.makeClaim()
    setPhase(OmPhase.Waiting(code, claim, expiresAt, startedAt))
    while (true) {
        if (System.currentTimeMillis() > expiresAt) { setPhase(OmPhase.Expired); return }
        try {
            when (val w = relayWait(g.http, code)) {
                is OmWait.Ready -> {
                    // claim 第一次登录；失败照实说（claim 错 / 过期 / 机器对不上），不当成装好了
                    try { ClaimLogin.adopt(g, Pairing(w.hostId, w.corePub, RELAY_URL, claim)) }
                    catch (e: InstallFailure.Claim) { setPhase(OmPhase.Error(e.text)); return }
                    setPhase(OmPhase.Done("$RELAY_URL/h/${w.hostId}", w.hostId))
                    return
                }
                OmWait.NotFound -> { setPhase(OmPhase.Expired); return }
                is OmWait.InstallError -> { setPhase(OmPhase.InstallError(w.reason)); return }
                OmWait.Pending -> Unit // 立刻再挂一次
            }
        } catch (_: Exception) { delay(3000) } // 网络断了隔 3 秒再来
    }
}

// ---- UI ----

/** 设置 › 用我自己的机器。入口 Overlay.SettingsPage("own-machine") 和首次打开分流页「接上我的服务器」。
 * 没登记过入口、或代装正在跑 / 刚装完：手机代装（SshInstallFlow）；已登记入口：管理页（就绪清单、换一台、不再使用），也可点链接自己跑命令。
 * [onAdopted]：从首次打开分流页进入时传入，装好后「开始使用」回调；设置里调用时传 null。[onModelSetup]：就绪页没有模型时打开 设置 › 模型 › 添加来源。 */
@Composable
fun OwnMachinePage(onBack: () -> Unit, onAdopted: (() -> Unit)? = null, onModelSetup: (() -> Unit)? = null) {
    val g = LocalGraph.current
    val setup by dev.yoli.pam.ownmachine.OwnMachineSetup.state.collectAsStateWithLifecycle()
    var manual by remember { mutableStateOf(g.store.customEntry() != null) }
    if (!manual || setup.phase != dev.yoli.pam.ownmachine.OwnMachineSetup.Phase.IDLE) {
        SshInstallFlow(onBack, onManual = { manual = true }, onAdopted = onAdopted, onModelSetup = onModelSetup)
        return
    }
    ManualOwnMachinePage(onBack, onAdopted, onSsh = { manual = false })
}

/** 次要路径：复制命令自己在服务器上跑；已登记入口时是管理页 */
@Composable
private fun ManualOwnMachinePage(onBack: () -> Unit, onAdopted: (() -> Unit)?, onSsh: () -> Unit) {
    val g = LocalGraph.current
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val snack = LocalSnack.current
    var phase by remember {
        mutableStateOf<OmPhase>(
            g.store.customEntry()?.let { OmPhase.Done(it.url, it.hostId) } ?: OmPhase.Idle
        )
    }
    // 等待阶段每秒刷新（已等时间 / 接入码剩余分钟）
    var nowMono by remember { mutableLongStateOf(SystemClock.elapsedRealtime()) }
    LaunchedEffect(phase) {
        if (phase is OmPhase.Waiting) while (phase is OmPhase.Waiting) { delay(1000); nowMono = SystemClock.elapsedRealtime() }
    }
    // 就绪页：连接状态变化时重新计算就绪项
    val conn by g.client.state.collectAsStateWithLifecycle()
    var ready by remember { mutableStateOf<Readiness?>(null) }
    LaunchedEffect(phase, conn) {
        val p = phase; if (p is OmPhase.Done) ready = computeReadiness(g, p.url, conn)
    }
    // 折叠的「复制给 AI / 一行命令」（D11）：默认收着，只有用户主动展开才显示
    var advanced by remember { mutableStateOf(false) }

    SettingsShell(tr(R.string.om_title), onBack) {
        Text(tr(R.string.om_desc), style = MuseType.caption, color = Muse.textSecondary,
            modifier = Modifier.padding(bottom = 16.dp))

        // ① 换主机时默认带走当前记忆与聊天（D11）
        HandoffCard(busy = phase is OmPhase.Joining)
        // ② 已经装好一台：粘贴加入链接直接换过去（不走官方中继）
        Spacer(Modifier.size(16.dp))
        PasteHostCard(onSwitched = { phase = OmPhase.Idle; ready = null })

        when (val p = phase) {
            is OmPhase.Idle, is OmPhase.Expired, is OmPhase.Error, is OmPhase.InstallError -> {
                if (p is OmPhase.Expired)
                    Text(tr(R.string.om_expired), style = MuseType.caption, color = Muse.textSecondary,
                        modifier = Modifier.padding(top = 16.dp, bottom = 10.dp))
                if (p is OmPhase.Error)
                    Text(p.msg, style = MuseType.caption, color = Muse.destructive,
                        modifier = Modifier.padding(top = 16.dp, bottom = 10.dp))
                if (p is OmPhase.InstallError)
                    Text(tr(R.string.om_install_failed) + ": " + p.reason, style = MuseType.caption, color = Muse.destructive,
                        modifier = Modifier.padding(top = 16.dp, bottom = 10.dp))
                // ③ 折叠的高级路径：交给别的 AI / 自己在服务器上跑一行命令（D11：主推之外收起来，默认只露上面两条）
                Spacer(Modifier.size(16.dp))
                TextButton({ advanced = !advanced }, modifier = Modifier.padding(bottom = 4.dp)) {
                    Text(if (advanced) OM_ADVANCED_HIDE else OM_ADVANCED, style = MuseType.caption, color = Muse.textSecondary)
                }
                if (advanced) {
                    Button(onClick = { scope.launch { startJoin(g) { phase = it } } },
                        colors = ButtonDefaults.buttonColors(containerColor = Muse.accent, contentColor = Muse.surface)) {
                        Text(tr(R.string.om_gen_command))
                    }
                    AgentInstallBlock(AgentPrompt.Kind.SERVER, Modifier.padding(top = 8.dp))
                    TextButton(onClick = onSsh, modifier = Modifier.padding(top = 4.dp)) {
                        Text(tr(R.string.oms_ssh_link), style = MuseType.caption, color = Muse.accent)
                    }
                }
            }
            is OmPhase.Joining ->
                Text(tr(R.string.om_joining), style = MuseType.caption, color = Muse.textSecondary)
            is OmPhase.Waiting ->
                WaitingView(p, nowMono,
                    onCopy = { copyCmdToClipboard(ctx, it) },
                    onRegen = { scope.launch { startJoin(g) { phase = it } } })
            is OmPhase.Done ->
                DoneView(p, ready,
                    onChange = onSsh,
                    onRemove = { g.clearOwnMachine(); phase = OmPhase.Idle; ready = null },
                    onUninstall = { name, done ->
                        // 「从服务器上卸载 Familiar」（DEC-100）：Core 删数据、解除中继认领、停服务；成功后再删本机入口
                        scope.launch {
                            val r = runCatching { g.client.request("machine.uninstall", jsonOf("confirm" to "uninstall", "confirm_name" to name), timeoutMs = 30_000) }
                            done()
                            r.onSuccess { o ->
                                val relay = o.str("relay").orEmpty()
                                snack.show(if (relay == "released" || relay == "none" || relay.isEmpty()) tr(R.string.om_uninstall_done) else tr(R.string.om_uninstall_done_but_fmt, relay))
                                g.clearOwnMachine(); phase = OmPhase.Idle; ready = null
                            }.onFailure { e -> snack.show(tr(R.string.om_uninstall_failed_fmt, e.message ?: e.javaClass.simpleName)) }
                        }
                    },
                    onAdopted = onAdopted)
        }
    }
}

@Composable
private fun WaitingView(p: OmPhase.Waiting, nowMono: Long, onCopy: (String) -> Unit, onRegen: () -> Unit) {
    val elapsedS = ((nowMono - p.startedAt) / 1000).coerceAtLeast(0)
    val leftMin = ((p.expiresAt - System.currentTimeMillis()) / 60000L).coerceAtLeast(0)
    val cmd = installCmd(p.code, p.claim)
    Text(tr(R.string.om_command_section), style = MuseType.section, modifier = Modifier.padding(bottom = 8.dp))
    Text(tr(R.string.om_command_hint), style = MuseType.caption, color = Muse.textSecondary,
        modifier = Modifier.padding(bottom = 12.dp))
    OmGroup {
        Row(Modifier.fillMaxWidth().padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
            SelectionContainer(modifier = Modifier.weight(1f)) {
                Text(cmd, style = MuseType.caption.copy(fontFamily = FontFamily.Monospace),
                    modifier = Modifier.widthIn(max = 240.dp))
            }
            Spacer(Modifier.size(8.dp))
            Button(onClick = { onCopy(cmd) },
                colors = ButtonDefaults.buttonColors(containerColor = Muse.fill, contentColor = Muse.text)) {
                Text(tr(R.string.om_copy))
            }
        }
        HorizontalDivider(color = Muse.divider, thickness = 1.dp)
        Row(Modifier.fillMaxWidth().padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(tr(R.string.om_code_fmt, p.code), style = MuseType.body, modifier = Modifier.weight(1f))
            Text(tr(R.string.om_valid_fmt, leftMin), style = MuseType.caption, color = Muse.textSecondary)
        }
    }
    Spacer(Modifier.size(16.dp))
    Text(tr(R.string.om_wait_section), style = MuseType.section, modifier = Modifier.padding(bottom = 8.dp))
    OmGroup {
        Row(Modifier.fillMaxWidth().padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(tr(R.string.om_waiting), style = MuseType.body, modifier = Modifier.weight(1f))
            Text(tr(R.string.om_elapsed_fmt, fmtElapsed(elapsedS)), style = MuseType.caption, color = Muse.textSecondary)
        }
    }
    Text(waitHint(elapsedS), style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(top = 8.dp))
    if (elapsedS >= 900) {
        Spacer(Modifier.size(12.dp))
        Button(onClick = onRegen,
            colors = ButtonDefaults.buttonColors(containerColor = Muse.fill, contentColor = Muse.text)) {
            Text(tr(R.string.om_regen))
        }
    }
}

/** 入口一行写连接状态，不写地址（A17） */
private fun entryStatus(connected: OmMark?): Int = when (connected) {
    OmMark.OK -> R.string.om_entry_connected
    OmMark.BAD -> R.string.om_entry_not_connected
    else -> R.string.om_entry_connecting
}

@Composable
private fun DoneView(p: OmPhase.Done, ready: Readiness?, onChange: () -> Unit, onRemove: () -> Unit, onUninstall: (name: String, done: () -> Unit) -> Unit, onAdopted: (() -> Unit)? = null) {
    var ask by remember { mutableStateOf<String?>(null) } // "change" / "uninstall"
    var busy by remember { mutableStateOf(false) }
    Text(tr(R.string.om_readiness_section), style = MuseType.section, modifier = Modifier.padding(bottom = 8.dp))
    OmGroup {
        // 普通用户看不懂入口地址（bugs-0.3.9.3 A17）：先写连没连上，地址收进「详情」，点开才显示、可复制
        var details by remember { mutableStateOf(false) }
        Row(Modifier.fillMaxWidth().clickable(role = Role.Button) { details = !details }.padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(tr(entryStatus(ready?.connected)), style = MuseType.body, modifier = Modifier.weight(1f))
            Spacer(Modifier.size(12.dp))
            Text(tr(if (details) R.string.om_entry_hide else R.string.om_entry_details), style = MuseType.caption, color = Muse.accent)
        }
        if (details) Row(Modifier.fillMaxWidth().padding(start = 16.dp, end = 16.dp, bottom = 16.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(tr(R.string.om_entry_label), style = MuseType.caption, color = Muse.textSecondary)
            Spacer(Modifier.size(12.dp))
            SelectionContainer(modifier = Modifier.weight(1f)) {
                Text(p.url, style = MuseType.caption.copy(fontFamily = FontFamily.Monospace),
                    maxLines = 2, overflow = TextOverflow.Ellipsis)
            }
        }
        val rows = listOf(
            R.string.om_ready_online to (ready?.online ?: OmMark.RUN),
            R.string.om_ready_connected to (ready?.connected ?: OmMark.RUN),
            R.string.om_ready_models to (ready?.models ?: OmMark.RUN),
            R.string.om_ready_computer to (ready?.computer ?: OmMark.RUN),
        )
        rows.forEach { (label, mark) ->
            HorizontalDivider(color = Muse.divider, thickness = 1.dp)
            ReadinessRow(label, mark)
        }
    }
    Spacer(Modifier.size(16.dp))
    Button(onClick = { ask = "change" },
        colors = ButtonDefaults.buttonColors(containerColor = Muse.fill, contentColor = Muse.text)) {
        Text(tr(R.string.om_change_machine))
    }
    // 「不再使用这台机器」分两项（DEC-100，同 web OwnMachine.tsx）
    Text(tr(R.string.om_remove), style = MuseType.section, modifier = Modifier.padding(top = 20.dp, bottom = 8.dp))
    OmGroup {
        Column(Modifier.fillMaxWidth().clickable(role = Role.Button, onClick = onRemove).padding(16.dp)) {
            Text(tr(R.string.om_disconnect_only), style = MuseType.body)
            Text(tr(R.string.om_disconnect_only_sub), style = MuseType.caption, color = Muse.textSecondary)
        }
        HorizontalDivider(color = Muse.divider, thickness = 1.dp)
        val canUninstall = ready?.connected == OmMark.OK && !busy
        Column(Modifier.fillMaxWidth().clickable(enabled = canUninstall, role = Role.Button) { ask = "uninstall" }.padding(16.dp)) {
            Text(tr(R.string.om_uninstall), style = MuseType.body, color = if (canUninstall) Muse.destructive else Muse.textTertiary)
            Text(tr(if (busy) R.string.om_uninstalling else if (ready?.connected == OmMark.OK) R.string.om_uninstall_sub else R.string.om_uninstall_need_conn),
                style = MuseType.caption, color = Muse.textSecondary)
        }
    }
    if (ask == "change") AlertDialog(
        onDismissRequest = { ask = null },
        title = { Text(tr(R.string.om_change_title), style = MuseType.cardTitle) },
        text = { Text(tr(R.string.om_change_body), style = MuseType.body, color = Muse.textSecondary) },
        confirmButton = { TextButton({ ask = null; onChange() }) { Text(tr(R.string.om_change_continue)) } },
        dismissButton = { TextButton({ ask = null }) { Text(tr(R.string.cancel)) } },
    )
    if (ask == "uninstall") UninstallDialog(onDismiss = { ask = null }) { name -> ask = null; busy = true; onUninstall(name) { busy = false } }
    // 从首次打开分流页进入时：就绪后显示「开始使用 Familiar」主按钮
    if (onAdopted != null) {
        Spacer(Modifier.size(12.dp))
        Button(onClick = onAdopted, modifier = Modifier.fillMaxWidth(),
            colors = ButtonDefaults.buttonColors(containerColor = Muse.accent, contentColor = Muse.surface)) {
            Text(tr(R.string.fo_start_using))
        }
    }
}

@Composable
private fun ReadinessRow(label: Int, m: OmMark) {
    Row(Modifier.fillMaxWidth().padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
        MarkBox(m)
        Spacer(Modifier.size(12.dp))
        Text(tr(label), style = MuseType.body, modifier = Modifier.weight(1f))
        Text(
            when (m) {
                OmMark.OK -> tr(R.string.om_ready_ok)
                OmMark.BAD -> tr(R.string.om_ready_bad)
                OmMark.UNKNOWN -> tr(R.string.om_ready_unknown)
                OmMark.RUN -> tr(R.string.om_ready_checking)
            },
            style = MuseType.caption, color = Muse.textSecondary,
        )
    }
}

@Composable
internal fun MarkBox(m: OmMark) {
    val bg = when (m) { OmMark.OK -> Muse.success; OmMark.BAD -> Muse.destructive; else -> Muse.fill }
    val text = when (m) { OmMark.OK -> "✓"; OmMark.BAD -> "✕"; else -> "–" }
    Box(Modifier.size(22.dp).clip(CircleShape).background(bg), contentAlignment = Alignment.Center) {
        Text(text, color = if (m == OmMark.UNKNOWN || m == OmMark.RUN) Muse.textSecondary else Muse.surface,
            style = MuseType.caption.copy(fontSize = 13.sp))
    }
}

@Composable
internal fun OmGroup(content: @Composable () -> Unit) { MuseCard(padding = PaddingValues(0.dp)) { content() } }

private fun copyCmdToClipboard(ctx: Context, s: String) {
    val cm = ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
    cm.setPrimaryClip(ClipData.newPlainText("familiar", s))
}

/** ①「自动带走当前记忆与聊天」（D11，默认勾选）：换主机前先在旧主机静默导出，新主机还是空白库时自动导入。
 *  带过的备份还在这台手机上（导出成功但没导成）时，这里给一行「在新主机上导入」——新主机变成空白库后能接着搬，缓存不会白丢。
 *  [busy]：正在生成接入码 / 等中继时不让人再点，免得导出和加入撞在一起。 */
@Composable
private fun HandoffCard(busy: Boolean) {
    val g = LocalGraph.current
    val ctx = LocalContext.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var auto by remember { mutableStateOf(HostHandoff.autoCarry(ctx)) }
    var working by remember { mutableStateOf(false) }
    // 每次重组都 stat 一次缓存（一次文件长度）：自动带走 / 手动导入刚结束，「在新主机上导入」这一行要立刻出现或消失。
    // 原来是 remember 的初值 + 手动刷新——自动路径失败后缓存明明还在，这一行却要等卡片重建才出来，用户没有手动入口。
    val pending = HostHandoff.cached(ctx)?.length() ?: 0L
    OmGroup {
        Row(Modifier.fillMaxWidth().heightIn(min = 64.dp).padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f).padding(end = 12.dp)) {
                Text(OM_CARRY_TITLE, style = MuseType.cardTitle)
                Text(OM_CARRY_DESC, style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(top = 2.dp))
            }
            FamiliarSwitch(auto, OM_CARRY_TITLE, !busy && !working) { v -> auto = v; HostHandoff.setAutoCarry(ctx, v) }
        }
        if (pending > 0) {
            HorizontalDivider(color = Muse.divider, thickness = 1.dp)
            Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(OM_CARRY_PENDING_FMT.format(fmtSize(pending)), style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.weight(1f))
                Spacer(Modifier.size(8.dp))
                TextButton(enabled = !working && !busy, onClick = {
                    working = true
                    scope.launch {
                        // 只有新主机是空白库才真导入（内部自己判 is_empty，不是空白库一个字节都不写）。
                        // RpcException / 超时 / 上传失败都在这里收口：穿出这个 scope 就是 main 上的一次 FATAL
                        val ok = runCatching { HostHandoff.importIfEmpty(g) }
                            .onFailure { AppLog.w("Handoff", "手动导入没成：${it.javaClass.simpleName} ${it.message}") }
                            .getOrDefault(false)
                        working = false
                        snack.show(if (ok) OM_CARRY_DONE else OM_CARRY_FAILED)
                    }
                }) { Text(if (working) OM_CARRY_IMPORTING else OM_CARRY_GO, color = if (working) Muse.textTertiary else Muse.accent) }
            }
        }
    }
}

/** ②「已经装好了？粘贴加入链接」（D11 主推的第二条路：手机 SSH 代装之外的「我自己的机器已经装好」，不依赖官方中继）：
 *  服务器终端里打印的 familiar://join#… 或电脑「添加设备」给的一次性链接，粘进来就按链接去连（Graph.join 认链接里的名册和公钥）。
 *  勾了「自动带走」就按 HostHandoff.switchTo 的阶段走：导出（旧 Core 在线）→ 断开 → 等新主机连上 → 导入（新 Core 在线）。
 *  整条链不抛异常：失败只落一层文案（OM_CARRY_FAILED）+ 保留手动「在新主机上导入」。
 *  [onSwitched]：切过去了（连上就不再是旧入口，父页据此把「生成接入码」那套状态归零）。 */
@Composable
private fun PasteHostCard(onSwitched: () -> Unit) {
    val g = LocalGraph.current
    val ctx = LocalContext.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var link by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    val ok = link.isNotBlank() && !busy
    OmGroup {
        Column(Modifier.fillMaxWidth().padding(16.dp)) {
            Text(OM_PASTE_TITLE, style = MuseType.cardTitle)
            Text(OM_PASTE_DESC, style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(top = 2.dp, bottom = 10.dp))
            OutlinedTextField(link, { link = it }, Modifier.fillMaxWidth(), singleLine = true, textStyle = MuseType.body,
                enabled = !busy, placeholder = { Text(OM_PASTE_HINT, style = MuseType.body, color = Muse.textTertiary) })
            Spacer(Modifier.size(10.dp))
            Button(enabled = ok, onClick = {
                val target = link.trim()
                busy = true
                scope.launch {
                    // 整条链交给 HostHandoff.switchTo（阶段化：导出 → 断开 → 等新主机连上 → 导入）。
                    // 它**不抛**：以前第 3 步 deliver() 里那条 request 正好撞上「切主机 = 先断开旧 Core」那一拍，
                    // RpcException 一路穿出这个 scope 打到 main，真机 2/2 被杀（P0）。
                    val carry = HostHandoff.autoCarry(ctx)
                    val r = HostHandoff.switchTo(g, carry, target)
                    busy = false
                    if (r == CarryResult.NotSwitched) { snack.show(OM_PASTE_BAD); return@launch }
                    // 切过去了（连上就不再是旧入口）：父页把「生成接入码」那套状态归零
                    link = ""
                    onSwitched()
                    when (r) {
                        CarryResult.Moved -> snack.show(OM_CARRY_DONE)
                        // 没搬成 / 新主机不是空白库：备份留着，上面的卡片里有「在新主机上导入」
                        is CarryResult.Kept -> snack.show(OM_CARRY_FAILED)
                        else -> Unit // Skip：没勾自动带走，只切主机
                    }
                }
            }, modifier = Modifier.fillMaxWidth(),
                colors = ButtonDefaults.buttonColors(containerColor = Muse.accent, contentColor = Muse.surface)) {
                Text(if (busy) OM_CARRY_IMPORTING else OM_PASTE_GO)
            }
        }
    }
}

// ---- 换运行主机时自动带走当前记忆与聊天（D4 + D11）----

// 新增文案（不进 strings.xml：五路并发禁改 res/values*，键与中英文交 WP-7 统一落盘）：
// om_carry_title → 自动带走当前记忆与聊天 / Bring my memories and chats along；om_carry_desc → 换主机前先在现在这台静默导出，新主机还是空白时自动导进去 / …；
// om_carry_pending_fmt → 上次导出的备份还在这台手机上（%1$s），新主机是空白库时会自动导入 / …；om_carry_importing → 正在把记忆与聊天搬到新主机… / …；
// om_carry_done → 已经搬到新主机 / Moved to the new host；om_carry_go → 在新主机上导入 / Import on the new host；om_carry_failed → 没搬过去；备份还留着，新主机变成空白库后可以再来一次 / …；
// om_paste_title → 已经装好了？粘贴加入链接 / Already installed? Paste the join link；om_paste_desc → 服务器终端里打印的 familiar://join#… 或电脑「添加设备」给的一次性链接，不走官方中继 / …；
// om_paste_hint → familiar://join#… / Paste the join link；om_paste_go → 连上这台主机 / Connect to this host；om_paste_bad → 这不像是加入链接 / …；
// om_advanced → 交给别的 AI，或自己在服务器上跑一行命令 / …；om_advanced_hide → 收起 / Hide。
private const val OM_CARRY_TITLE = "自动带走当前记忆与聊天"
private const val OM_CARRY_DESC = "换主机前先在现在这台静默导出，新主机还是空白时自动导进去"
private const val OM_CARRY_PENDING_FMT = "上次导出的备份还在这台手机上（%1\$s），新主机是空白库时会自动导入"
private const val OM_CARRY_GO = "在新主机上导入"
private const val OM_CARRY_IMPORTING = "正在把记忆与聊天搬到新主机…"
private const val OM_CARRY_DONE = "已经搬到新主机"
private const val OM_CARRY_FAILED = "没搬过去；备份还留着，新主机变成空白库后可以再来一次"
private const val OM_PASTE_TITLE = "已经装好了？粘贴加入链接"
private const val OM_PASTE_DESC = "服务器终端里打印的 familiar://join#… 或电脑「添加设备」给的一次性链接，不走官方中继"
private const val OM_PASTE_HINT = "familiar://join#…"
private const val OM_PASTE_GO = "连上这台主机"
private const val OM_PASTE_BAD = "这不像是加入链接（要 familiar://join#… 或带令牌的加入地址）"
private const val OM_ADVANCED = "交给别的 AI，或自己在服务器上跑一行命令"
private const val OM_ADVANCED_HIDE = "收起"

// ---- 自动带走的阶段化执行器（P0：真机 2/2 崩在「自动带走」和「切主机要先断开旧 Core」撞在同一拍）----

/** 自动带走的阶段。界面只按它说一句文案，回归时按它定位坏在哪一步。 */
internal enum class CarryStage {
    /** 1) 旧 Core 在线时静默导出到本机缓存 */
    EXPORT,
    /** 3) 等**新**主机 hello_ok（连上、会话已换） */
    WAIT,
    /** 4) 在新主机上导入 */
    IMPORT,
}

/** 自动带走的结论：**任何一步失败都不抛给调用方**（以前 RpcException 从 deliver() 里穿到 main，进程被杀）。 */
internal sealed interface CarryResult {
    /** 搬到新主机了（缓存已删） */
    data object Moved : CarryResult
    /** 链接不对 / 没切过去：界面说「这不像是加入链接」，缓存原样留着 */
    data object NotSwitched : CarryResult
    /** 切过去了但没搬成（[stage] = 断在哪一步）：缓存留着，界面给「在新主机上导入」 */
    data class Kept(val stage: CarryStage, val why: String? = null) : CarryResult
    /** 没勾「自动带走」：只切主机 */
    data object Skip : CarryResult
}

/** 3) 等新主机连上的上限（同原来 deliver() 的 180 s） */
internal const val HANDOFF_CONNECT_WAIT_MS = 180_000L

/** 2→3 之间等旧连接离开 Connected 的上限：切换就是 forceReconnect 掐断旧连接，正常是几毫秒到几秒 */
internal const val HANDOFF_LEAVE_WAIT_MS = 30_000L

/** 连不上就是不会连了（被拒 / 版本不对 / 连错机器 / 设备被移除）：不用等满超时，立刻落失败态 */
internal fun ConnState.gaveUp(): Boolean =
    this is ConnState.AuthFailed || this is ConnState.Removed || this is ConnState.Outdated ||
        this is ConnState.WrongCore || this is ConnState.JoinRejected

/**
 * 「自动带走」的分阶段执行器：不碰网络、不碰 Compose，只按状态流 + 三个动作推进，所以单测能直接把
 * 「切主机那一拍旧 Core 断开」这一拍造出来（见 OwnMachineHandoffTest）。
 *
 * 阶段是串行的，不是并发的：
 *   1. [export]（旧 Core 在线）——失败只记一句，照常往下切（切主机才是用户真正要的事）；
 *   2. [confirmJoin]（Graph.join：内部 forceReconnect 会掐掉旧连接）；
 *   3. 等新主机连上：先用 [leaveWaitMs] 看到旧连接**离开** Connected，再用 [connectWaitMs] 等**新的** Connected。
 *      两个都得过——原来 deliver() 只轮询 `state.value is Connected`，切换那一拍命中的可能是还没断开的旧连接，
 *      那样导入会写进旧 Core，比崩溃更糟；
 *   4. [importNow]（新 Core 在线）。
 * 任一阶段失败 → [CarryResult.Kept]（缓存留着、界面给手动导入）；异常在这里收口，
 * CancellationException 除外（结构化并发要能被取消）。
 */
internal class CarryFlow(
    private val state: StateFlow<ConnState>,
    /** 1) 导出到本机缓存；false = 没有可用备份。抛异常 = 这一步失败 */
    private val export: suspend () -> Boolean,
    /** 2) 切到新主机；false = 链接不对，压根没切 */
    private val confirmJoin: suspend () -> Boolean,
    /** 4) 新主机在线时导入；true = 真导进去了（缓存已删），false = 没导（新主机不是空白库 / 没缓存） */
    private val importNow: suspend () -> Boolean,
    private val connectWaitMs: Long = HANDOFF_CONNECT_WAIT_MS,
    private val leaveWaitMs: Long = HANDOFF_LEAVE_WAIT_MS,
) {
    suspend fun run(carry: Boolean): CarryResult {
        // 切换**之前**那一拍的状态：还连着旧 Core 时，之后必须看到它断开，否则一个字节都不许写
        val before = state.value
        var backup = false
        var failed: CarryResult.Kept? = null
        if (carry) {
            try {
                backup = export()
            } catch (e: CancellationException) {
                throw e
            } catch (e: Throwable) {
                failed = CarryResult.Kept(CarryStage.EXPORT, why(e))
            }
        }
        val joined = try {
            confirmJoin()
        } catch (e: CancellationException) {
            throw e
        } catch (e: Throwable) {
            false
        }
        if (!joined) return CarryResult.NotSwitched
        if (!carry) return CarryResult.Skip
        failed?.let { return it } // 导不出也照常切了：切换成功，但没东西可带
        if (!backup) return CarryResult.Kept(CarryStage.EXPORT, null)
        if (!awaitNewCore(before)) return CarryResult.Kept(CarryStage.WAIT, null)
        return try {
            if (importNow()) CarryResult.Moved else CarryResult.Kept(CarryStage.IMPORT, null)
        } catch (e: CancellationException) {
            throw e
        } catch (e: Throwable) {
            CarryResult.Kept(CarryStage.IMPORT, why(e))
        }
    }

    /** 3) 等**新**主机连上（hello_ok 已回、会话已换）。 */
    private suspend fun awaitNewCore(before: ConnState): Boolean {
        if (before is ConnState.Connected) {
            // 先看到旧连接离开 Connected。看不到（还挂在旧 Core 上）= 没切过去，宁可判失败也不拿旧 Core 当新主机
            val left = withTimeoutOrNull(leaveWaitMs) { state.first { it !is ConnState.Connected } }
            if (left == null) return false
        }
        val hit = withTimeoutOrNull(connectWaitMs) { state.first { it is ConnState.Connected || it.gaveUp() } }
            ?: return false
        return hit is ConnState.Connected
    }

    /** 失败原因只进日志 / 报告，不上屏（界面统一说 OM_CARRY_FAILED） */
    private fun why(e: Throwable): String = (e as? RpcException)?.code ?: e.javaClass.simpleName
}

/**
 * 换运行主机时「自动带走当前记忆与聊天」（D11）。顺序是锁死的，任何一步失败都不往下走、也绝不覆写：
 *   1. 旧主机静默 `data.export` → 落到本机缓存（不弹文件选择器、不写「下载」目录）；
 *   2. 切主机（Graph.join / Graph.adoptOwnMachine / Graph.switchHere 由调用方做）；
 *   3. 等新主机连上（ConnState.Connected = hello_ok 已回、会话已换）——**在这之前一个字节都不写，旧会话原样留着**；
 *   4. 只有新主机还是空白库（`core.status is_empty`，契约 3）才分块上传 `data.import`（confirm 必填；空白库 + owner 设备时 Core 跳过破坏性口令校验）；
 *   5. 导入成功才删缓存；失败（或新主机不是空白库）保留缓存，界面给「在新主机上导入」重试。
 */
internal object HostHandoff {
    /** 缓存位置：cacheDir/files/handoff（FileProvider 只暴露 cacheDir 下的 ota/ 与 files/，上传要拿 content:// 才流式读，见 res/xml/ota_paths.xml） */
    private const val DIR = "files/handoff"
    private const val ZIP = "familiar-handoff.zip"
    private const val KEY_AUTO = "handoff_auto"
    private const val LONG_MS = 15 * 60_000L

    private fun dir(ctx: Context): File = File(ctx.cacheDir, DIR).apply { mkdirs() }

    /** 上次导出的备份（没导进新主机前一直留着）；没有 = null */
    fun cached(ctx: Context): File? = File(dir(ctx), ZIP).takeIf { it.isFile && it.length() > 0 }

    /** 默认带走（D11：默认勾选）；用户在本机关掉过就记在本机 pam_plain 里 */
    fun autoCarry(ctx: Context): Boolean =
        ctx.getSharedPreferences("pam_plain", Context.MODE_PRIVATE).getBoolean(KEY_AUTO, true)

    fun setAutoCarry(ctx: Context, on: Boolean) {
        ctx.getSharedPreferences("pam_plain", Context.MODE_PRIVATE).edit().putBoolean(KEY_AUTO, on).apply()
    }

    /** 1) 旧主机静默导出到本机缓存。抛异常 = 没导出成功（界面一句话，不当成「带走了」） */
    suspend fun export(g: Graph): File = withContext(Dispatchers.IO) {
        val r = g.client.request("data.export", timeoutMs = LONG_MS)
        val id = r.str("export_id") ?: throw IllegalStateException("export_id")
        val name = r.str("name") ?: ZIP
        val info = FileTransfer.Info(id, name, name, "zip", "application/zip", r.long("size") ?: 0,
            r.str("url") ?: "/v1/exports/$id", "", null, null, null, null, downloadName = name)
        // 和产物下载共用单飞 + 断点续传；缓存里那份不删（别处可能还在用），另存一份到 handoff/
        val src = FileTransfer.fetchNow(g, info)
        val dst = File(dir(g.app), ZIP)
        src.copyTo(dst, overwrite = true)
        dst
    }

    /** 3+4) 新主机连上之后：只有空白库才导入。返回 true = 已导入并清掉缓存 */
    suspend fun importIfEmpty(g: Graph): Boolean = withContext(Dispatchers.IO) {
        val f = cached(g.app) ?: return@withContext false
        // 不是空白库就一个字节都不写：新主机上已经有东西（自己先用过 / 导过一次），绝不覆写
        if (g.client.request("core.status").bool("is_empty") != true) return@withContext false
        val s = g.store.session() ?: return@withContext false
        val uri = androidx.core.content.FileProvider.getUriForFile(g.app, "${g.app.packageName}.fileprovider", f)
        // 分块上传（8 MB 一块，和聊天附件同一套续传协议）：中途失败只是这一次没传完，缓存文件留着，下次重试整份再传（不重复导入）
        val att = Uploads.resumable(g, uri, f.name, f.length(), "application/zip", "file", s.accessToken,
            dev.yoli.pam.net.AuthApi.bulkBases(s.coreUrl, f.length()), null)
            ?: return@withContext false
        g.client.request("data.import", jsonOf("file_id" to att.fileId, "confirm" to true), timeoutMs = LONG_MS)
        f.delete()
        true
    }

    /** 换到 [link]：勾了自动带走就按「导出（旧 Core 在线）→ 断开 → 等新主机连上 → 导入（新 Core 在线）」分阶段走。
     *  **不抛**（CancellationException 除外）：失败落成 [CarryResult]，界面落 OM_CARRY_FAILED 并保留手动「在新主机上导入」。
     *  换成状态机以前是 `deliver()` 先 join 再轮询 `state.value is Connected`——切换那一拍可能命中的还是旧连接（导入写进旧库），
     *  并且 importIfEmpty 里的 request 撞上 forceReconnect 抛的 RpcException 没有人接，一路打到 main 把进程带走（P0，真机 2/2）。 */
    suspend fun switchTo(g: Graph, carry: Boolean, link: String): CarryResult {
        val r = CarryFlow(
            state = g.client.state,
            export = { export(g); cached(g.app) != null },
            confirmJoin = { g.join(link) },
            importNow = { importIfEmpty(g) },
        ).run(carry)
        AppLog.w("Handoff", "自动带走：carry=$carry 结果=$r")
        return r
    }
}

/** 同重置（DataControlsScreen ResetDialog）：照着输入服务器名称（machine.uninstall_info，完全一致、区分大小写）「卸载」才可点 */
@Composable
private fun UninstallDialog(onDismiss: () -> Unit, onConfirm: (String) -> Unit) {
    val g = LocalGraph.current
    val info = rememberLoader { g.client.request("machine.uninstall_info") }
    val name = info.data?.str("name") ?: ""
    var v by remember { mutableStateOf("") }
    val ok = uninstallConfirmed(v, name)
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(tr(R.string.om_uninstall_title), style = MuseType.cardTitle) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(tr(R.string.om_uninstall_body), style = MuseType.body, color = Muse.textSecondary)
                Text(tr(R.string.om_uninstall_new_machine), style = MuseType.body, color = Muse.textSecondary)
                Text(tr(R.string.om_uninstall_confirm_fmt, name), style = MuseType.body, color = Muse.text)
                OutlinedTextField(v, { v = it }, singleLine = true, textStyle = MuseType.body,
                    placeholder = { Text(name, style = MuseType.body, color = Muse.textTertiary) },
                    modifier = Modifier.fillMaxWidth().semantics { contentDescription = tr(R.string.om_server_name) })
            }
        },
        confirmButton = { TextButton({ onConfirm(v) }, enabled = ok) { Text(tr(R.string.om_uninstall_confirm), color = if (ok) Muse.destructive else Muse.textTertiary) } },
        dismissButton = { TextButton(onDismiss) { Text(tr(R.string.cancel)) } },
        containerColor = Muse.surface,
    )
}

/** 卸载确认：输入和服务器名称完全一致（区分大小写、不去空格，同重置）才算；名称还没读到时不算（同 web lib/ownMachine uninstallConfirmed） */
internal fun uninstallConfirmed(typed: String, name: String) = name.isNotEmpty() && typed == name
