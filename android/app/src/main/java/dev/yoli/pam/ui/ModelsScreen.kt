// 设置 › 模型（R24，launch-plan §4.3；Figma「产品化 · 设置外壳与权限」M1–M3）：交互照 Cherry Studio「模型服务」+ LobeChat 服务商页，同 web pages/Models.tsx。
// 列表 = 使用顺序（拖动手柄上下排序），正在使用的打绿标；平台模型是一行，可关。点用户来源进编辑；「添加模型来源」选服务商预设，
// 填 API 地址、key、模型名，「测试」真实跑三项（models.test），「测试并保存」先测再存（models.set，不通过不存，显示原始错误）。
// key 只发一次，之后只显示末四位（Core 不返回 key）。入口 Overlay.SettingsPage("model")，编辑 "model:<id>"，新建 "model:new"（"model:new:FAMILIAR-…" 预填共享算力链接）。属于 model_sources 模块。
// 共享算力来源（share_receive 模块，ui/ShareScreens.kt）：服务商第一项「共享算力」走算力链接兑换；列表行显示剩余额度和用完 / 被踢标记；底部「分享」分组进分享页。
package dev.yoli.pam.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectVerticalDragGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.draw.clip
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.semantics.CustomAccessibilityAction
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.customActions
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.zIndex
import dev.yoli.pam.L
import dev.yoli.pam.R
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.ownmachine.ReadyChecks
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.dbl
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject

private const val TEST_MS = 300_000L // 三项真实请求 + 引擎自检四项（quick），每项最多 90 s（Core 侧 total_timeout）
private const val FULL_MS = 600_000L // 完整测试：生成到上限、长输入实测上下文，每项最多 180 s
private val CHECKS = listOf("reply" to R.string.mdl_check_reply, "tools" to R.string.mdl_check_tools, "json_schema" to R.string.mdl_check_json, "vision" to R.string.mdl_check_vision)
// 不是必过项、没过时的说明（同 web CHECK_WARN）
private val CHECK_WARN = mapOf("json_schema" to R.string.mdl_json_fallback, "vision" to R.string.mdl_vision_fallback)
private val ROW_H = 64.dp
private const val SHARE = "share" // 服务商选项里的「共享算力」（不是 Core 的预设）
/** 服务商选项里的「本地算力」（计划 6.2：`+ 添加模型来源` 在 API 列表后必须能选到它）。也不是 Core 的预设 */
private const val LOCAL = "local"

/**
 * 「本地算力」的纯逻辑（单测 ModelsLocalComputeTest）：把 `models.engine_plan` 的回包翻成界面要的三件事。
 * 「高配机不锁死」（D5）：装得动就主推安装，但下面永远留着「用朋友的算力链接 / 填我自己的 API Key」两条路，
 * 绝不把人锁在一条路上（Web 侧 lib/engineSetup.ts 的 showInstall(plan) 同一个判据）。
 */
internal object LocalEngineLogic {
    /** 计划里“能不能装”：ok 且引擎没在跑、也没装完（同 Web engineSetup.showInstall） */
    fun canInstall(plan: JsonObject?): Boolean {
        if (plan == null) return false
        val st = plan.obj("progress")?.str("state")
        if (st == "running" || st == "failed") return true
        return plan.bool("ok") == true && plan.bool("already_running") != true && st != "done"
    }

    /** 已经在跑（装过 / 正在服务）：这时不推安装，改推「接上」 */
    fun running(plan: JsonObject?): Boolean =
        plan != null && (plan.bool("already_running") == true || plan.obj("progress")?.str("state") == "done")

    fun unavailableRes(plan: JsonObject?): Int = when (plan?.str("fail_code")) {
        "disk" -> R.string.mdl_install_disk
        "network" -> R.string.mdl_install_network
        "permission" -> R.string.mdl_install_permission
        "gpu_unsupported" -> R.string.mdl_install_gpu
        "os_version" -> R.string.mdl_install_os
        "memory" -> R.string.mdl_install_memory
        "memory_untested" -> R.string.mdl_install_untested
        "manual_model" -> R.string.mdl_install_manual
        "startup" -> R.string.mdl_install_startup
        "cancelled" -> R.string.mdl_install_cancelled
        else -> if (plan?.str("state") == "failed") R.string.mdl_install_failed else R.string.mdl_local_unavailable
    }

    fun progressText(progress: JsonObject?): String {
        val stage = when (progress?.str("stage") ?: progress?.str("step")) {
            "detect" -> R.string.mdl_stage_detect
            "plan" -> R.string.mdl_stage_plan
            "terminal", "download" -> R.string.mdl_stage_download
            "model" -> R.string.mdl_stage_model
            "unit" -> R.string.mdl_stage_unit
            "wait" -> R.string.mdl_stage_wait
            else -> null
        }
        val percent = progress?.dbl("percent")
        val done = progress?.dbl("done_gb")
        val total = progress?.dbl("total_gb")
        return listOfNotNull(
            stage?.let { tr(it) },
            if (done != null && total != null) tr(R.string.mdl_progress_gb_fmt, trimGb(done), trimGb(total)) else null,
            percent?.let { tr(R.string.mdl_rate_fmt, it) },
        ).joinToString(" · ")
    }

    /** 按钮上的那句（分钟 / 占多少 GB 都由 Core 的计划给，端上不自己算）：装失败换成「重试安装」 */
    fun title(plan: JsonObject?): String {
        if (plan == null) return tr(R.string.mdl_local_install)
        if (plan.obj("progress")?.str("state") == "failed") return tr(R.string.mdl_local_retry)
        val minutes = plan.long("minutes") ?: 0
        val gb = plan.dbl("disk_need_gb") ?: plan.dbl("download_gb") ?: 0.0
        return if (minutes > 0 && gb > 0) tr(R.string.mdl_local_install_fmt, minutes, trimGb(gb)) else tr(R.string.mdl_local_install)
    }

    /** 「3 GB」不写「3.0 GB」：整数字段去掉小数尾巴 */
    fun trimGb(gb: Double): String = if (gb % 1.0 == 0.0) gb.toLong().toString() else "%.1f".format(gb)
}

/**
 * 选服务商时「地址 / 模型」要不要跟着换（P1 复审 P1-d，与 Web 同一个 bug）：
 * 之前用 `presets.firstOrNull { it.str("id") == preset }` 当「上一个预设」，可一旦中途切到「本地算力」，
 * preset 是 `local`（不在 presets 里）→ prev 变 null → 从 OpenAI 的地址切到 DeepSeek 时字段一个都不换，
 * 默认地址 / 模型还是 OpenAI 的。这里改成「记住最后一个 API 预设」，并把判定抽成纯函数（单测 PresetPickTest）。
 */
internal object PresetPick {
    /** 一个预设的默认值（没手改过的字段才跟着换） */
    data class Defaults(val baseUrl: String, val model: String)

    /** 现在是空的、或者正好等于上一个预设的默认值 → 认为「没手改过」，跟着换成新预设的默认值 */
    fun untouched(value: String, previous: Defaults?): Boolean = value.isBlank() || value.trim() == (previous?.baseUrl ?: "") || value.trim() == (previous?.model ?: "")

    /** 切到新预设之后这两个字段的值：没手改过的换成新预设默认值，手改过的原样保留 */
    fun next(curUrl: String, curModel: String, previous: Defaults?, target: Defaults): Pair<String, String> {
        val keepUrl = if (untouched(curUrl, previous)) target.baseUrl else curUrl
        val keepModel = if (untouched(curModel, previous)) target.model else curModel
        return keepUrl to keepModel
    }
}

private fun srcName(s: JsonObject): String = when {
    s.str("kind") == "platform" -> tr(R.string.mdl_platform)
    s.str("kind") == "share" && s.bool("official") != true -> shareFrom(s.str("name"))
    else -> s.str("name")?.takeIf { it.isNotBlank() } ?: s.str("model")?.takeIf { it.isNotBlank() } ?: tr(R.string.sr_untitled)
}
/** 朋友送的共享算力：来源名是分享人的署名（没署名时中继给「共享算力」） */
internal fun shareFrom(n: String?): String =
    if (n.isNullOrBlank() || n == "共享算力" || n == "Shared compute") tr(R.string.mdl_share_friend) else tr(R.string.mdl_share_from_fmt, n)
// 平台模型的组成以 Core models.list 的 model / providers 为准，不在端上写机器名
private fun platformSub(s: JsonObject): String =
    platformSub(s.str("model"), (s["providers"] as? JsonArray)?.size ?: 0, { tr(R.string.mdl_platform_backup_fmt, it) }, tr(R.string.mdl_platform_no_paid))

internal fun platformSub(model: String?, providers: Int, backup: (Int) -> String, noPaid: String): String =
    listOfNotNull(model?.takeIf { it.isNotEmpty() }, if (providers > 1) backup(providers) else null, noPaid).joinToString(" · ")

private fun presetName(p: JsonObject): String = when (p.str("id")) {
    "custom" -> tr(R.string.mdl_preset_custom)
    "bailian" -> tr(R.string.mdl_preset_bailian)
    else -> p.str("name").orEmpty()
}

@Composable
private fun rememberModels(): Loader<JsonObject> {
    val g = LocalGraph.current
    val l = rememberLoader { g.client.request("models.list") }
    ReloadOn(l, "models.updated")
    return l
}

/** key = "model" 列表；"model:new" 新建；"model:<id>" 编辑 */
@Composable
fun ModelsPage(key: String, onOpen: (String) -> Unit, onBack: () -> Unit) {
    val sub = key.removePrefix("model").removePrefix(":")
    when {
        sub.isEmpty() -> ModelList(onOpen)
        sub.startsWith("new:") -> ModelEdit("new", onBack, onOpen, ShareCode.find(sub.removePrefix("new:")))
        else -> ModelEdit(sub, onBack, onOpen)
    }
}

/**
 * 「本地算力」面板（计划 6.2 / D5）：在这台跑 Familiar 的机器上装推理引擎，用它自己的显卡出字。
 * - 装得动（engine_plan.ok && 没在跑）→ 主推「安装推理引擎（约 N 分钟、占 X GB）」，走 models.engine_install；
 * - 已经在跑 / 装完了 → 主推「接上」：models.discover 找到的本机引擎一键 models.adopt；
 * - **高配机不锁死**：不管上面推什么，下面永远留「用朋友的算力链接 / 填我自己的 API Key」两条路（D5）。
 * 计划、进度、失败原因都由 Core（install_engine.sh）写好，端上只显示，不自己算。
 */
@Composable
private fun LocalComputePanel(onDone: () -> Unit, onPick: (String) -> Unit, shareOn: Boolean = true) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var plan by remember { mutableStateOf<JsonObject?>(null) }
    var loaded by remember { mutableStateOf(false) }
    // 安装与接入是两个动作，各自一份状态（P1 复审 #4）：共用 busy 时，接入一个已发现的引擎也会启动安装进度轮询，
    // 而上一轮进度若是 done/failed，轮询第一拍就把 busy 清掉 → adopt 还没回来就能重复提交，界面还错报「正在安装」。
    var installing by remember { mutableStateOf(false) }
    var adopting by remember { mutableStateOf(false) }
    var progress by remember { mutableStateOf<JsonObject?>(null) }
    var engines by remember { mutableStateOf<List<JsonObject>>(emptyList()) }

    LaunchedEffect(Unit) {
        runCatching { g.client.request("models.engine_plan", timeoutMs = 60_000) }
            .onSuccess { plan = it; progress = it.obj("progress") }
            .onFailure { loaded = true }
        runCatching { g.client.request("models.discover").objs("engines") }.onSuccess { engines = it }
        loaded = true
    }
    // P1-e：进面板时 Core 说这一次安装还在跑（progress.state=running，页面被切走 / 进程被杀之前开始的）：
    // 接着轮询，别只存不转 —— 否则按钮又是禁点的，用户永远看到「正在安装」，装完还可能被重复点一次。
    LaunchedEffect(progress?.str("state")) {
        if (progress?.str("state") == "running") installing = true
    }
    // 只在真安装时轮询（每 5 s，同 Web INSTALL_POLL_MS）；结束用最新 plan 重算「能不能装」并把本机引擎列出来
    LaunchedEffect(installing) {
        while (installing) {
            kotlinx.coroutines.delay(5_000)
            val fresh = runCatching { g.client.request("models.engine_progress") }.getOrNull()
            if (fresh != null) progress = fresh
            val st = (fresh ?: progress)?.str("state")
            if (st == "done" || st == "failed") {
                installing = false
                runCatching { g.client.request("models.engine_plan", timeoutMs = 60_000) }.onSuccess { plan = it; progress = it.obj("progress") ?: progress }
                runCatching { g.client.request("models.discover").objs("engines") }.onSuccess { engines = it }
            }
        }
    }

    fun adopt(e: JsonObject) {
        val url = e.str("base_url")?.takeIf { it.isNotBlank() } ?: return
        if (adopting || installing) return
        adopting = true
        scope.launch {
            runCatching {
                g.client.request("models.adopt", jsonOf("base_url" to url, "model" to e.str("model")), timeoutMs = 120_000)
            }.onSuccess { r ->
                if (ReadyChecks.adoptError(r) == null) { snack.show(tr(R.string.saved)); onDone() } else snack.show(tr(R.string.oms_adopt_failed))
            }.onFailure { snack.show(userMessage(it)) }
            adopting = false
        }
    }

    Text(tr(R.string.mdl_local_desc), style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.padding(bottom = 12.dp))
    val live = progress?.str("state")
    val runningNow = live == "running" || installing
    when {
        plan == null && !loaded -> LoadingDots()
        // 已经在跑（already_running / progress done）：不是「装不了」，是「接上就能用」——下面会列出正在跑的引擎（#3）
        LocalEngineLogic.running(plan) && !LocalEngineLogic.canInstall(plan) ->
            Text(tr(R.string.mdl_local_running), style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(bottom = 8.dp))
        LocalEngineLogic.canInstall(plan) || runningNow -> {
            if (runningNow) LocalEngineLogic.progressText(progress).takeIf { it.isNotBlank() }?.let {
                Text(it, style = MuseType.caption, color = Muse.textSecondary)
            }
            Pill(
                if (runningNow) tr(R.string.mdl_local_installing) else LocalEngineLogic.title(plan),
                {
                    if (runningNow) return@Pill
                    installing = true
                    scope.launch {
                        runCatching { g.client.request("models.engine_install", jsonOf("model" to "", "allow_untested" to false), timeoutMs = 30_000) }
                            .onFailure { snack.show(userMessage(it)); installing = false }
                    }
                },
                Modifier.fillMaxWidth().padding(top = 4.dp), kind = PillKind.Primary, large = true,
                enabled = !runningNow,
            )
            if (!runningNow && live == "failed") {
                Text(tr(LocalEngineLogic.unavailableRes(progress)), style = MuseType.caption.copy(color = Muse.warn), modifier = Modifier.padding(top = 8.dp))
            }
        }
        // 确实装不了（没显卡 / 系统太旧 / 内存不够…）才说原因
        else -> Text(
            tr(LocalEngineLogic.unavailableRes(plan)),
            style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.padding(bottom = 8.dp),
        )
    }
    // 已经在跑的本机引擎：一键接上（models.discover → models.adopt）
    engines.filter { it.str("state") == "running" && !it.str("base_url").isNullOrBlank() }.take(3).forEach { e ->
        Row(Modifier.fillMaxWidth().padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                val name = e.str("name")?.takeUnless { it.isBlank() || e.str("kind") == "strata" }
                Text(name ?: tr(R.string.mdl_local), style = MuseType.body)
                Text(e.str("model").orEmpty(), style = MuseType.caption)
            }
            Pill(tr(R.string.mdl_local_attach), { adopt(e) }, compact = true, enabled = !adopting && !runningNow)
        }
    }
    // D5：高配机不锁死 —— 不管上面推什么，这两条路一直在（共享算力模块没开时只留 API Key 那条：切过去只会落在打不开的表单上）
    Text(tr(R.string.mdl_local_alt), style = MuseType.section, modifier = Modifier.padding(top = 16.dp, bottom = 4.dp))
    if (shareOn) Text(tr(R.string.mdl_local_share), style = MuseType.body.copy(color = Muse.link),
        modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp).clickable(enabled = !adopting && !runningNow) { onPick(SHARE) }.padding(vertical = 12.dp))
    Text(tr(R.string.mdl_local_key), style = MuseType.body.copy(color = Muse.link),
        modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp).clickable(enabled = !adopting && !runningNow) { onPick("custom") }.padding(vertical = 12.dp))
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun ModelList(onOpen: (String) -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val l = rememberModels()
    var rows by remember { mutableStateOf<List<JsonObject>>(emptyList()) }
    LaunchedEffect(l.data) { l.data?.let { rows = it.objs("sources") } }
    val d = l.data
    // 「用自己的模型」关着：入口不消失，说清现在怎么样、给一步打开（G-D26-20）
    if (LocalModules.current.isOff("model_sources")) { ModelsOffCard(); return }
    if (d == null && l.error != null) { Placeholder(l.error ?: "", tr(R.string.retry), l::reload); return }

    fun save(order: List<JsonObject>, disabled: List<String>? = null) = scope.launch {
        val m = mutableListOf<Pair<String, Any?>>("order" to order.map { it.str("id") })
        if (disabled != null) m += "disabled" to disabled
        d?.long("order_rev")?.let { m += "rev" to it } // 拿到列表之后别处改过顺序 / 开关：Core 回 conflict，不整份覆盖
        runCatching { g.client.request("models.order", jsonOf(*m.toTypedArray())) }.onFailure {
            snack.show(userMessage(it)); l.data?.let { x -> rows = x.objs("sources") }
            if ((it as? RpcException)?.code == "conflict") l.reload()
        }
    }
    fun move(from: Int, to: Int) {
        if (to !in rows.indices || from == to) return
        rows = rows.toMutableList().also { it.add(to, it.removeAt(from)) }
    }

    d?.let { ModelAlertCard(it.objs("sources"), onOpen) }
    FreeComputeRow(d?.obj("free_compute"))
    Text(tr(R.string.mdl_order), style = MuseType.section, modifier = Modifier.padding(bottom = 8.dp))
    MuseCard(padding = PaddingValues(0.dp)) {
        if (d == null) Box(Modifier.fillMaxWidth().heightIn(min = ROW_H).padding(16.dp)) { LoadingDots() }
        val dividerPx = with(LocalDensity.current) { 1.dp.roundToPx() }
        val heights = remember { mutableMapOf<String, Int>() }
        var dragging by remember { mutableStateOf<String?>(null) }
        var offset by remember { mutableFloatStateOf(0f) }
        rows.forEachIndexed { i, s -> key(s.str("id")) {
            if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
            val id = s.str("id").orEmpty()
            val user = s.str("kind") != "platform"
            val share = s.str("kind") == "share"
            val enabled = s.bool("enabled") != false
            Row(
                Modifier.fillMaxWidth().heightIn(min = ROW_H).onSizeChanged { heights[id] = it.height + dividerPx }
                    .zIndex(if (dragging == id) 1f else 0f)
                    .graphicsLayer {
                        translationY = if (dragging == id) offset else 0f
                        shadowElevation = if (dragging == id) 8f else 0f
                    }
                    .background(if (dragging == id) Muse.surface else androidx.compose.ui.graphics.Color.Transparent)
                    .then(if (user) Modifier.clickable { onOpen("model:$id") } else Modifier)
                    .semantics {
                        customActions = buildList {
                            if (i > 0) add(CustomAccessibilityAction(tr(R.string.mdl_move_up)) { move(i, i - 1); save(rows); true })
                            if (i < rows.lastIndex) add(CustomAccessibilityAction(tr(R.string.mdl_move_down)) { move(i, i + 1); save(rows); true })
                        }
                    }
                    .padding(end = 12.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                // 拖动手柄与相邻行换位，松手保存。
                Box(
                    Modifier.size(48.dp, ROW_H).pointerInput(id, rows.size, dividerPx) {
                        detectVerticalDragGestures(
                            onDragStart = { dragging = id; offset = 0f },
                            onDragEnd = { dragging = null; offset = 0f; save(rows) },
                            onDragCancel = { dragging = null; offset = 0f; l.data?.let { rows = it.objs("sources") } },
                        ) { ch, dy ->
                            ch.consume(); offset += dy
                            val cur = rows.indexOfFirst { it.str("id") == id }
                            val dir = if (offset > 0f) 1 else -1
                            val next = rows.getOrNull(cur + dir)?.str("id")?.let(heights::get)
                            if (cur >= 0 && next != null && kotlin.math.abs(offset) > next / 2f) {
                                move(cur, cur + dir)
                                offset -= dir * next
                            }
                        }
                    }.semantics { contentDescription = tr(R.string.mdl_drag_fmt, srcName(s)) },
                    contentAlignment = Alignment.Center,
                ) { Icon(FamiliarIcons.grip, null, Modifier.size(20.dp), tint = Muse.textSecondary) }
                Column(Modifier.weight(1f).padding(vertical = 10.dp)) {
                    FlowRow(itemVerticalAlignment = Alignment.CenterVertically, verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Text(srcName(s), style = MuseType.list, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        if (share && s.bool("official") == true) SrcBadge(tr(R.string.mdl_official), Muse.fill, Muse.textSecondary)
                        else if (share) ShareBadges(s)
                        if (s.str("kind") == "user" && s.bool("paid") == true) SrcBadge(tr(R.string.mdl_paid), Muse.fill, Muse.textSecondary)
                        when {
                            s.bool("in_use") == true -> SrcBadge(tr(R.string.mdl_in_use), Muse.successFill, Muse.success)
                            s.bool("unreadable") == true -> SrcBadge(if (share) tr(R.string.shr_st_invalid) else tr(R.string.mdl_unreadable), Muse.destructiveFill, Muse.destructive)
                            s.bool("cooling") == true && s.str("state") == null -> CoolBadge(s.str("cool_why"))
                        }
                    }
                    val subText = when { share -> shareSub(s); user -> s.str("model").orEmpty(); else -> platformSub(s) }
                    if (subText.isNotBlank() && subText != srcName(s)) Text(subText, style = MuseType.caption, maxLines = 2, overflow = TextOverflow.Ellipsis)
                }
                FamiliarSwitch(enabled, tr(R.string.mdl_use_fmt, srcName(s)), true) { on ->
                    val disabled = rows.filter { x -> if (x.str("id") == id) !on else x.bool("enabled") == false }.mapNotNull { it.str("id") }
                    save(rows, disabled)
                }
            }
        } }
    }
    if (rows.size > 1) Text(tr(if (d?.obj("share")?.bool("available") == true) R.string.shr_hint else R.string.mdl_hint), style = MuseType.caption, modifier = Modifier.padding(top = 8.dp))
    Spacer(Modifier.size(16.dp))
    ConcMain(d, rows)
    d?.obj("paid_fallback")?.str("policy")?.let { PaidPolicyRow(it) }
    if (rows.any { it.str("kind") == "user" && it.bool("paid") == true }) ModelSourceLogic.parseBgPaid(d?.obj("bg_paid"))?.let { BgPaidRow(it) }
    MuseCard(padding = PaddingValues(0.dp)) {
        Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).clickable { onOpen("model:new") }.padding(horizontal = 16.dp), verticalAlignment = Alignment.CenterVertically) {
            Icon(FamiliarIcons.plus, null, Modifier.size(20.dp), tint = Muse.link)
            Text(tr(R.string.mdl_add), style = MuseType.list, color = Muse.link, modifier = Modifier.padding(start = 12.dp))
        }
    }
    ShareEntry(onOpen)
}

/** 列表最上面的「状态」提示：只在出问题时出现，一切正常不出声（FAMILIAR-主动性设计 §6 模型管理）；只给最要紧的一条 */
internal sealed interface ModelAlert {
    /** 没有任何启用的来源 */
    data object NoSource : ModelAlert
    /** 启用的来源里有 key / 算力链接读不出来的 */
    data class Unreadable(val src: JsonObject) : ModelAlert
    /** 排在最前的启用来源冷却中（或共享来源有状态），实际在用别的 */
    data class Fallback(val first: JsonObject, val inUse: JsonObject) : ModelAlert
}

/** Fallback 的一步修复：用户来源重新测试（进编辑页）/ 共享额度类看看额度（进共享详情）/ 平台和其他情况不给按钮 */
internal enum class AlertFix { RETEST, QUOTA, NONE }

internal object ModelAlertLogic {
    private val QUOTA_STATES = setOf("daily_limit", "device_daily_limit", "total_limit", "owner_limit")

    fun alert(sources: List<JsonObject>): ModelAlert? {
        val on = sources.filter { it.bool("enabled") != false }
        if (on.isEmpty()) return ModelAlert.NoSource
        on.firstOrNull { it.bool("unreadable") == true }?.let { return ModelAlert.Unreadable(it) }
        val first = on.first()
        val down = first.bool("cooling") == true || (first.str("kind") == "share" && !first.str("state").isNullOrBlank())
        val used = sources.firstOrNull { it.bool("in_use") == true }
        return if (down && used != null && used.str("id") != first.str("id")) ModelAlert.Fallback(first, used) else null
    }

    fun fix(s: JsonObject): AlertFix = when (s.str("kind")) {
        "user" -> AlertFix.RETEST
        "share" -> if (s.str("state") in QUOTA_STATES) AlertFix.QUOTA else AlertFix.NONE
        else -> AlertFix.NONE
    }
}

@Composable
private fun ModelAlertCard(sources: List<JsonObject>, onOpen: (String) -> Unit) {
    val a = ModelAlertLogic.alert(sources) ?: return
    val msg: Pair<String, Pair<String, () -> Unit>?> = when (a) {
        ModelAlert.NoSource -> tr(R.string.mdl_alert_none) to (tr(R.string.mdl_add) to { onOpen("model:new") })
        is ModelAlert.Unreadable -> {
            val share = a.src.str("kind") == "share"
            val id = a.src.str("id").orEmpty()
            tr(if (share) R.string.mdl_alert_code_fmt else R.string.mdl_alert_key_fmt, srcName(a.src)) to
                (tr(if (share) R.string.mdl_alert_code_go else R.string.mdl_alert_key_go) to { onOpen("model:$id") })
        }
        is ModelAlert.Fallback -> {
            val id = a.first.str("id").orEmpty()
            val base = tr(R.string.mdl_alert_fallback_fmt, srcName(a.first), srcName(a.inUse))
            val st = a.first.str("state")?.takeIf { a.first.str("kind") == "share" && it.isNotBlank() }
            val line = if (st != null) tr(R.string.mdl_alert_state_fmt, base, stateLabel(st, a.first.str("state_code"))) else base
            line to when (ModelAlertLogic.fix(a.first)) {
                AlertFix.RETEST -> tr(R.string.mdl_alert_retest) to { onOpen("model:$id") }
                AlertFix.QUOTA -> tr(R.string.mdl_alert_quota) to { onOpen("model:$id") }
                AlertFix.NONE -> null
            }
        }
    }
    val (text, button) = msg
    MuseCard(padding = PaddingValues(horizontal = 16.dp, vertical = 12.dp)) {
        Text(tr(R.string.mdl_alert_title), style = MuseType.caption.copy(color = Muse.warn))
        Text(text, style = MuseType.body, modifier = Modifier.padding(top = 2.dp))
        button?.let { (label, go) -> Pill(label, go, modifier = Modifier.padding(top = 8.dp), kind = PillKind.Primary, compact = true) }
    }
    Spacer(Modifier.size(16.dp))
}

/** 官方免费算力（CONTRACT models.free_compute）：开关开着「一键使用」走算力链接兑换同一条路；关着（默认）整行不画 */
@Composable
private fun FreeComputeRow(fc: JsonObject?) {
    val e = ModelSourceLogic.freeEntry(fc) ?: return
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var busy by remember { mutableStateOf(false) }
    val (label, sub) = when (e) {
        FreeEntry.USE -> tr(R.string.mdl_free_use) to tr(R.string.mdl_free_sub_use)
        FreeEntry.ADDED -> tr(R.string.mdl_free_added) to tr(R.string.mdl_free_sub_added)
    }
    MuseCard(padding = PaddingValues(0.dp)) {
        Row(Modifier.fillMaxWidth().heightIn(min = ROW_H).padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(fc?.str("name")?.takeIf { it.isNotEmpty() } ?: tr(R.string.mdl_free_name), style = MuseType.body)
                Text(sub, style = MuseType.caption)
            }
            Spacer(Modifier.width(12.dp))
            OutlinedButton(enabled = e == FreeEntry.USE && !busy, onClick = {
                busy = true
                scope.launch {
                    runCatching { g.client.request("models.free_compute.use", timeoutMs = 60_000) }
                        .onSuccess { r -> snack.show(if (r.bool("ok") == true) tr(R.string.mdl_free_done) else tr(R.string.mdl_paid_save_failed)) }
                        .onFailure { snack.show(userMessage(it)) }
                    busy = false
                }
            }) { Text(if (busy) tr(R.string.mdl_free_using) else label) }
        }
    }
    Spacer(Modifier.size(16.dp))
}

@Composable
private fun ModelChoice(label: String, selected: Boolean, enabled: Boolean = true, onSelect: () -> Unit) {
    Box(Modifier.clip(CircleShape).background(if (selected) Muse.accentSoft else Muse.fill)
        .selectable(selected = selected, enabled = enabled, role = Role.RadioButton) { if (!selected) onSelect() }
        .heightIn(min = 48.dp).padding(horizontal = 16.dp, vertical = 8.dp), contentAlignment = Alignment.Center) {
        Text(label, style = MuseType.list, color = if (selected) Muse.accent else Muse.text)
    }
}

/** 主力（平台 / 共享 / 本机局域网模型）不可用时，排在后面的付费 key 怎么办（CONTRACT「付费来源闸门」）；聊天里答过一次的也在这里改 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun PaidPolicyRow(policy: String) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val labels = mapOf("ask" to R.string.mdl_paid_ask, "allow" to R.string.mdl_paid_allow, "never" to R.string.mdl_paid_never)
    MuseCard(padding = PaddingValues(horizontal = 16.dp, vertical = 12.dp)) {
        Text(tr(R.string.mdl_paid_title), style = MuseType.body)
        Text(tr(R.string.mdl_paid_sub), style = MuseType.caption)
        FlowRow(Modifier.padding(top = 8.dp).selectableGroup(), horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            ModelSourceLogic.POLICIES.forEach { p ->
                val on = p == policy
                ModelChoice(tr(labels.getValue(p)), on) {
                    scope.launch { runCatching { g.client.request("models.paid_fallback.set", jsonOf("policy" to p)) }.onFailure { snack.show(userMessage(it)) } }
                }
            }
        }
    }
    Spacer(Modifier.size(16.dp))
}

/** 后台也用付费 key（T-066，同 web BgPaidRow）：默认关；开着时给每日上限（同「后台在做什么」那一行）和今天已用多少（约多少钱） */
@Composable
private fun BgPaidRow(v: BgPaid) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var busy by remember { mutableStateOf(false) }
    var open by remember { mutableStateOf(false) }
    val en = L.locale().language == "en"
    fun set(vararg p: Pair<String, Any?>) {
        busy = true
        scope.launch { runCatching { g.client.request("models.bg_paid.set", jsonOf(*p)) }.onFailure { snack.show(userMessage(it)) }; busy = false }
    }
    val tok = { n: Long -> tr(R.string.lp_quota_fmt, LoopText.count(n)) }
    val label = { n: Long ->
        (if (n == 0L) tr(R.string.lp_cap_off) else tok(n)) + (if (n != 0L && n == v.cap) ModelSourceLogic.moneyText(v.capCost, en)?.let { if (en) " ($it)" else "（$it）" } ?: "" else "") +
            (if (n == v.capDefault) tr(R.string.lp_cap_default) else "")
    }
    MuseCard(padding = PaddingValues(horizontal = 16.dp, vertical = 12.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(tr(R.string.mdl_bg_title), style = MuseType.body)
                Text(tr(R.string.mdl_bg_sub), style = MuseType.caption)
            }
            Spacer(Modifier.width(12.dp))
            FamiliarSwitch(v.on, tr(R.string.mdl_bg_title), !busy) { set("on" to it) }
        }
        if (v.on) {
            HorizontalDivider(Modifier.padding(vertical = 8.dp), color = Muse.divider)
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(tr(R.string.mdl_bg_cap), style = MuseType.body)
                    val cost = ModelSourceLogic.moneyText(v.cost, en)
                    Text(if (cost != null) tr(R.string.mdl_bg_today_cost_fmt, tok(v.today), cost) else tr(R.string.lp_cap_used_fmt, tok(v.today)), style = MuseType.caption)
                    if (v.held == "cap") Text(tr(R.string.mdl_bg_held), style = MuseType.caption.copy(color = Muse.warn))
                }
                Box {
                    TextButton({ open = true }, enabled = !busy) { Text(label(v.cap), color = Muse.accent) }
                    androidx.compose.material3.DropdownMenu(open, { open = false }, containerColor = Muse.surface) {
                        LoopLogic.capOptions(v.cap).forEach { n ->
                            androidx.compose.material3.DropdownMenuItem(text = { Text(label(n), style = MuseType.body) },
                                onClick = { open = false; set("cap" to (if (n == v.capDefault) null else n)) })
                        }
                    }
                }
            }
        }
    }
    Spacer(Modifier.size(16.dp))
}

/** 列表页：这台机器的模型（聊天顺序里第一个自己的后端）那一行的「同时能处理几个请求」（同 web ConcMain）；旧 Core、只用付费 / 朋友分享时不画 */
@Composable
private fun ConcMain(view: JsonObject?, rows: List<JsonObject>) {
    val d = ConcurrencyLogic.derived(view) ?: return
    val s = rows.firstOrNull { it.str("id") == d.main } ?: return
    if (ConcurrencyLogic.parse(s) == null) return
    Text(srcName(s), style = MuseType.section, modifier = Modifier.padding(bottom = 8.dp))
    ConcRows(s, d)
    Text(tr(R.string.conc_goals), style = MuseType.caption, modifier = Modifier.padding(top = 8.dp, bottom = 16.dp))
}

private fun ConcLine.text(): String = if (arg != null) tr(res, arg) else tr(res)

/** 「同时能处理几个请求」(1–16)：存进这个后端、立即生效；降下来时下面多一句；d 给了就把跟着变的两件事也列出来（同 web ConcRows） */
@Composable
private fun ConcRows(src: JsonObject, d: ConcDerived?) {
    val k = ConcurrencyLogic.parse(src) ?: return
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var busy by remember { mutableStateOf(false) }
    var open by remember { mutableStateOf(false) }
    fun put(p: Pair<String, Int?>) {
        busy = true
        scope.launch { runCatching { g.client.request("models.prefs.set", jsonOf("id" to src.str("id"), p)) }.onFailure { snack.show(userMessage(it)) }; busy = false }
    }
    fun set(n: Int?) = put("concurrency" to n)
    MuseCard(modifier = Modifier.padding(top = if (d == null) 16.dp else 0.dp), padding = PaddingValues(horizontal = 16.dp, vertical = 12.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(tr(R.string.conc_title), style = MuseType.body)
                Text(tr(R.string.conc_intro), style = MuseType.caption)
                Text(tr(R.string.conc_higher), style = MuseType.caption, modifier = Modifier.padding(top = 4.dp))
                ConcurrencyLogic.defaultLine(k)?.let { Text(it.text(), style = MuseType.caption, modifier = Modifier.padding(top = 4.dp)) }
                if (k.value != null) Text(tr(R.string.conc_reset), style = MuseType.caption.copy(color = Muse.link),
                    modifier = Modifier.clickable(enabled = !busy) { set(null) }.padding(vertical = 4.dp))
                ConcurrencyLogic.downLine(k)?.let { Text(it.text(), style = MuseType.caption.copy(color = Muse.warn), modifier = Modifier.padding(top = 4.dp)) }
            }
            Spacer(Modifier.width(12.dp))
            Box {
                TextButton({ open = true }, enabled = !busy, modifier = Modifier.semantics { contentDescription = tr(R.string.conc_title) + " " + (k.value ?: k.set) }) {
                    Text((k.value ?: k.set).toString(), color = Muse.accent)
                }
                androidx.compose.material3.DropdownMenu(open, { open = false }, containerColor = Muse.surface) {
                    ConcurrencyLogic.options(k).forEach { n ->
                        androidx.compose.material3.DropdownMenuItem(text = { Text(n.toString(), style = MuseType.body) }, onClick = { open = false; if (n != (k.value ?: k.set)) set(n) })
                    }
                }
            }
        }
        if (d != null) ConcurrencyLogic.rows(d).forEach { r ->
            HorizontalDivider(Modifier.padding(vertical = 8.dp), color = Muse.divider)
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(tr(r.label), style = MuseType.body)
                    Text(r.sub.text(), style = MuseType.caption)
                    if (r.fixed && r.editable) Text(tr(R.string.conc_follow), style = MuseType.caption.copy(color = Muse.link),
                        modifier = Modifier.clickable(enabled = !busy) { put(r.key to null) }.padding(vertical = 4.dp))
                }
                Spacer(Modifier.width(12.dp))
                if (r.editable) ConcPick(r.value.text(), r.n, ConcurrencyLogic.derivedOptions(d, r.n), tr(r.label), !busy) { put(r.key to it) }
                else Text(r.value.text(), style = MuseType.body)
            }
        }
    }
}

/** 一个数的下拉：按钮上是现在的字（「4 件」「不分」），点开列 options */
@Composable
private fun ConcPick(label: String, n: Int?, options: List<Int>, desc: String, enabled: Boolean, onPick: (Int) -> Unit) {
    var open by remember { mutableStateOf(false) }
    Box {
        TextButton({ open = true }, enabled = enabled, modifier = Modifier.semantics { contentDescription = "$desc $label" }) {
            Text(label, color = Muse.accent)
        }
        androidx.compose.material3.DropdownMenu(open, { open = false }, containerColor = Muse.surface) {
            options.forEach { v ->
                androidx.compose.material3.DropdownMenuItem(text = { Text(v.toString(), style = MuseType.body) }, onClick = { open = false; if (v != n) onPick(v) })
            }
        }
    }
}

/** 「思考模式」「识图」两个开关（design-trace，同 web PrefRows）：存进这个来源、立即生效，不用再测试保存；旧 Core 不带这两项时不画 */
@Composable
private fun PrefRows(src: JsonObject) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var busy by remember { mutableStateOf(false) }
    val th = ModelPrefs.thinking(src)
    val vi = ModelPrefs.vision(src)
    if (th == null && vi == null) return
    fun set(vararg p: Pair<String, Any?>) {
        busy = true
        scope.launch { runCatching { g.client.request("models.prefs.set", jsonOf("id" to src.str("id"), *p)) }.onFailure { snack.show(userMessage(it)) }; busy = false }
    }
    MuseCard(modifier = Modifier.padding(top = 16.dp), padding = PaddingValues(horizontal = 16.dp, vertical = 12.dp)) {
        if (th != null) Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(tr(R.string.mdl_think), style = MuseType.body.copy(color = if (th.enabled) Muse.text else Muse.textSecondary))
                Text(tr(th.sub), style = MuseType.caption)
            }
            Spacer(Modifier.width(12.dp))
            FamiliarSwitch(th.checked, tr(R.string.mdl_think), !busy && th.enabled) { set("thinking" to it) }
        }
        if (th != null && vi != null) HorizontalDivider(Modifier.padding(vertical = 8.dp), color = Muse.divider)
        if (vi != null) Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(tr(R.string.mdl_vision), style = MuseType.body)
                Text(tr(vi.sub), style = MuseType.caption)
                if (vi.manual) Text(tr(R.string.mdl_vision_auto), style = MuseType.caption.copy(color = Muse.link),
                    modifier = Modifier.clickable(enabled = !busy) { set("vision" to null) }.padding(vertical = 4.dp))
            }
            Spacer(Modifier.width(12.dp))
            FamiliarSwitch(vi.checked, tr(R.string.mdl_vision), !busy) { set("vision" to it) }
        }
    }
}

/** 冷却中的来源为什么用不了：key 不对 / 服务商拒绝 / 额度用完 / 被限流；原因不明写「暂时连不上」 */
@Composable
private fun CoolBadge(why: String?) = when (why) {
    "auth" -> SrcBadge(tr(R.string.mdl_cool_auth), Muse.destructiveFill, Muse.destructive)
    "quota" -> SrcBadge(tr(R.string.mdl_cool_quota), Muse.destructiveFill, Muse.destructive)
    "forbidden" -> SrcBadge(tr(R.string.mdl_cool_forbidden), Muse.warnFill, Muse.warn)
    "rate" -> SrcBadge(tr(R.string.mdl_cool_rate), Muse.warnFill, Muse.warn)
    else -> SrcBadge(tr(R.string.mdl_cooling), Muse.warnFill, Muse.warn)
}

@Composable
private fun ModelsOffCard() {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    MuseCard {
        Text(tr(R.string.mdl_module_off), style = MuseType.body)
        TextButton({ scope.launch { runCatching { g.client.request("modules.set", jsonOf("id" to "model_sources", "enabled" to true)) }.onFailure { snack.show(userMessage(it)) } } }) {
            Text(tr(R.string.mdl_module_on), color = Muse.accent)
        }
    }
}

@Composable
private fun SrcBadge(text: String, bg: androidx.compose.ui.graphics.Color, fg: androidx.compose.ui.graphics.Color) {
    Spacer(Modifier.width(6.dp))
    Text(text, style = MuseType.caption.copy(color = fg), modifier = Modifier.background(bg, RoundedCornerShape(8.dp)).padding(horizontal = 8.dp, vertical = 1.dp))
}

/** 两种文案都参与测量，避免测试时相邻操作被挤到下一行。 */
@Composable
private fun ModelActionLabel(label: String, busy: Boolean) {
    val testing = tr(R.string.mdl_testing)
    Box(contentAlignment = Alignment.Center) {
        Text(if (busy) testing else label)
        Text(if (busy) label else testing, modifier = Modifier.clearAndSetSemantics {}, color = androidx.compose.ui.graphics.Color.Transparent)
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun ModelEdit(id: String, onBack: () -> Unit, onOpen: (String) -> Unit, shareCode: String? = null) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val uri = LocalUriHandler.current
    val l = rememberModels()
    val isNew = id == "new"
    val presets = l.data?.objs("presets").orEmpty()
    val any = l.data?.objs("sources")?.firstOrNull { it.str("id") == id }
    if (any?.str("kind") == "share") { ShareDetail(any, onReenter = { onOpen("model:new") }, onBack = onBack); return }
    val cur = any?.takeIf { it.str("kind") == "user" }
    val shareInfo = l.data?.obj("share")
    val shareOn = (shareInfo?.bool("enabled") ?: shareInfo?.bool("available")) == true // 模块开着就给「共享算力」，没配中继时表单里引导去设
    var preset by remember { mutableStateOf("custom") }
    var name by remember { mutableStateOf("") }
    var url by remember { mutableStateOf("") }
    var key by remember { mutableStateOf("") }
    var model by remember { mutableStateOf("") }
    var res by remember { mutableStateOf<JsonObject?>(null) }
    var busy by remember { mutableStateOf<String?>(null) }
    var inited by remember { mutableStateOf(false) }
    var baseRev by remember { mutableStateOf<Long?>(null) } // 打开编辑页那一刻的版本：之后列表重拉到的新版本不能顶替它，否则 conflict 保护失效
    var askRemove by remember { mutableStateOf(false) }
    // 最后一个 API 预设（跳过「本地算力 / 共享算力」这两个非 API 选项）：切回 API 预设时要按它的默认值重算，
    // 否则中途切过「本地算力」再切 DeepSeek，默认地址 / 模型还留着 OpenAI 的（P1-d）。
    var lastApi by remember { mutableStateOf("") }
    fun pick(p: JsonObject) {
        val prevId = lastApi.ifBlank { preset }
        val prev = presets.firstOrNull { it.str("id") == prevId }?.let { PresetPick.Defaults(it.str("base_url").orEmpty(), it.str("model").orEmpty()) }
        val target = PresetPick.Defaults(p.str("base_url").orEmpty(), p.str("model").orEmpty())
        val (u, m) = PresetPick.next(url, model, prev, target)
        url = u; model = m
        val id = p.str("id") ?: "custom"
        lastApi = id
        preset = id; res = null
    }
    /** 切到非 API 选项（本地算力 / 共享算力）：把「没手改过」的地址与模型清空，回到 API 时才好重算默认值 */
    fun pickNonApi(id: String) {
        val prev = presets.firstOrNull { it.str("id") == lastApi }?.let { PresetPick.Defaults(it.str("base_url").orEmpty(), it.str("model").orEmpty()) }
        if (PresetPick.untouched(url, prev)) url = ""
        if (PresetPick.untouched(model, prev)) model = ""
        preset = id; res = null
    }
    LaunchedEffect(l.data) {
        val data = l.data ?: return@LaunchedEffect
        if (!isNew && cur == null) { onBack(); return@LaunchedEffect }
        if (inited) return@LaunchedEffect
        if (isNew && (shareOn || shareCode != null)) { preset = SHARE; inited = true; return@LaunchedEffect }
        if (cur != null) {
            baseRev = cur.long("rev")
            preset = cur.str("preset") ?: "custom"; name = cur.str("name").orEmpty(); url = cur.str("base_url").orEmpty(); model = cur.str("model").orEmpty()
            if (cur.objs("checks").isNotEmpty()) res = jsonOf("checks" to kotlinx.serialization.json.JsonArray(cur.objs("checks")), "ok" to true)
        } else data.objs("presets").let { ps -> (ps.firstOrNull { it.str("id") == "openai" } ?: ps.firstOrNull())?.let(::pick) }
        inited = true
    }
    val pre = presets.firstOrNull { it.str("id") == preset }
    // 已存的 key 只发往存它时的地址：改了地址就要重填（Core 也会拒）
    val moved = cur != null && cur.bool("has_key") == true && url.trim().trimEnd('/') != cur.str("base_url").orEmpty()
    val ready = url.isNotBlank() && model.isNotBlank() && ((isNew && preset != "custom") || moved).let { !it || key.isNotBlank() }
    var plainAsk by remember { mutableStateOf<String?>(null) }
    var bgAsk by remember { mutableStateOf(false) } // 只有付费 key、第一次配好：问一次后台也用不用（models.set 回 ask_bg_paid）
    fun answerBg(on: Boolean) = scope.launch {
        bgAsk = false
        runCatching { g.client.request("models.bg_paid.set", jsonOf("on" to on)) }.onFailure { snack.show(userMessage(it)) }
        onBack()
    }
    fun params(plain: Boolean): JsonObject {
        val m = mutableListOf<Pair<String, Any?>>("preset" to preset, "base_url" to url.trim(), "model" to model.trim())
        if (!isNew) { m += "id" to id; ModelEditRev.pick(inited, baseRev, cur?.long("rev"))?.let { m += "rev" to it } } // 版本：编辑期间别处改过就回 conflict，不覆盖
        if (name.isNotBlank()) m += "name" to name.trim()
        if (key.isNotBlank()) m += "key" to key.trim()
        if (plain) m += "plain_ok" to true
        return jsonOf(*m.toTypedArray())
    }
    fun call(kind: String, plain: Boolean = false) = scope.launch {
        busy = kind; res = null
        val p = if (kind == "full") JsonObject(params(plain) + ("level" to kotlinx.serialization.json.JsonPrimitive("full"))) else params(plain)
        runCatching { g.client.request(if (kind == "save") "models.set" else "models.test", p, timeoutMs = if (kind == "full") FULL_MS else TEST_MS) }
            .onSuccess { r ->
                if (r.str("needs_confirm") == "plain_http") plainAsk = kind
                else { res = r; if (kind == "save" && r.bool("saved") == true) { snack.show(tr(R.string.saved)); if (r.bool("ask_bg_paid") == true) bgAsk = true else onBack() } }
            }
            .onFailure { snack.show(userMessage(it)) }
        busy = null
    }

    // models.list 没回来前服务商一排是空的，下面的通用 API 表单也不对（S19）：先只写「加载中」
    if (l.data == null) {
        val error = l.error
        if (error == null) LoadingDots() else Placeholder(error, tr(R.string.retry), l::reload)
        return
    }
    if (isNew) {
        Text(tr(R.string.mdl_provider), style = MuseType.section, modifier = Modifier.padding(bottom = 8.dp))
        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp), modifier = Modifier.padding(bottom = 16.dp).selectableGroup()) {
            if (shareOn) {
                val on = preset == SHARE
                ModelChoice(tr(R.string.shr_shared), on, busy == null) { preset = SHARE; res = null }
            }
            presets.forEach { p ->
                val on = p.str("id") == preset
                ModelChoice(presetName(p), on, busy == null) { pick(p) }
            }
            // 6.2：API 服务商列表之后就是「本地算力」（Web pages/Models.tsx 的 mdl-presets 同一位置）
            ModelChoice(tr(R.string.mdl_local), preset == LOCAL, busy == null) { pickNonApi(LOCAL) }
        }
    }
    if (isNew && preset == SHARE) { ShareRedeemForm(shareCode, onBack, ready = shareInfo?.bool("available") == true, myId = shareInfo?.str("my_id")); return }
    // 本地算力：装推理引擎 / 接上已有引擎；下面永远留着算力链接与 API Key 两条路（D5 高配机不锁死）
    // 面板下面那两条路（BUG-46）：走同一个 pick()，切过去时地址与模型按预设默认值重算；共享算力没开时那一行不画（不让人切到打不开的表单上）
    if (isNew && preset == LOCAL) {
        LocalComputePanel(onDone = onBack, shareOn = shareOn, onPick = { id ->
            if (id == SHARE) pickNonApi(SHARE)
            else pick(presets.firstOrNull { it.str("id") == id } ?: jsonOf("id" to "custom"))
        })
        return
    }
    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Field(tr(R.string.mdl_name), name, { name = it }, readOnly = busy != null, placeholder = pre?.takeIf { it.str("id") != "custom" }?.let(::presetName) ?: tr(R.string.mdl_optional))
        Field(tr(R.string.mdl_url), url, { url = it; res = null }, readOnly = busy != null, placeholder = "https://…/v1", keyboard = KeyboardType.Uri)
        Field(tr(R.string.mdl_key), key, { key = it; res = null }, readOnly = busy != null, secret = true,
            placeholder = if (moved) tr(R.string.mdl_key_moved) else cur?.str("key_hint")?.takeIf { it.isNotEmpty() }?.let { tr(R.string.mdl_key_saved_fmt, it) } ?: "sk-…")
        pre?.str("key_url")?.takeIf { it.isNotEmpty() }?.let { u ->
            Text(tr(R.string.mdl_get_key_fmt, presetName(pre)), style = MuseType.caption.copy(color = Muse.link), modifier = Modifier.clickable { runCatching { uri.openUri(u) } })
        }
        Field(tr(R.string.mdl_model), model, { model = it; res = null }, readOnly = busy != null, placeholder = "gpt-5.5")
    }
    if (cur != null) PrefRows(cur)
    if (cur != null) ConcRows(cur, ConcurrencyLogic.derived(l.data)?.takeIf { it.main == cur.str("id") })
    val r = res
    if (busy != null || r != null) {
        Text(tr(R.string.mdl_results), style = MuseType.section, modifier = Modifier.padding(top = 16.dp, bottom = 8.dp))
        MuseCard(padding = PaddingValues(0.dp)) {
            CHECKS.forEachIndexed { i, (cid, label) ->
                if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
                val ck = r?.objs("checks")?.firstOrNull { it.str("id") == cid }
                val st = when { r == null -> "run"; ck == null || ck.str("state") == "skipped" -> "skip"; ck.bool("ok") == true -> "ok"; ck.bool("required") == false -> "warn"; else -> "bad" }
                Row(Modifier.fillMaxWidth().heightIn(min = 48.dp).padding(horizontal = 16.dp), verticalAlignment = Alignment.CenterVertically) {
                    val (mark, color) = when (st) { "ok" -> "✓" to Muse.success; "bad" -> "✕" to Muse.destructive; "warn" -> "!" to Muse.warn; else -> "–" to Muse.textTertiary }
                    Text(mark, style = MuseType.cardTitle.copy(color = color), modifier = Modifier.width(24.dp))
                    Column(Modifier.weight(1f)) {
                        Text(tr(label), style = MuseType.body)
                        if (st == "warn") CHECK_WARN[cid]?.let { Text(tr(it), style = MuseType.caption) }
                    }
                    Text(when (st) { "run" -> tr(R.string.mdl_testing); "skip" -> tr(R.string.mdl_not_run); else -> "%.1f s".format((ck?.long("ms") ?: 0) / 1000.0) }, style = MuseType.caption)
                }
            }
        }
        val engine = r?.objs("checks")?.filter { c -> EngineChecks.IDS.any { it.first == c.str("id") } }.orEmpty()
        if (busy == "test" || busy == "full" || engine.isNotEmpty()) {
            // 检查结果按本包语言展示，未通过的可选项不挡保存。
            Text(tr(R.string.mdl_eng_title), style = MuseType.section, modifier = Modifier.padding(top = 16.dp, bottom = 8.dp))
            MuseCard(padding = PaddingValues(0.dp)) {
                EngineChecks.IDS.forEachIndexed { i, (cid, label) ->
                    if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
                    val ck = engine.firstOrNull { it.str("id") == cid }
                    val st = if (ck == null) null else EngineChecks.state(ck.str("state"), ck.bool("ok"))
                    Row(Modifier.fillMaxWidth().heightIn(min = 48.dp).padding(horizontal = 16.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                        val color = when (st) { "pass" -> Muse.success; "fail" -> Muse.warn; else -> Muse.textTertiary }
                        Text(if (st == null) "–" else EngineChecks.mark(st), style = MuseType.cardTitle.copy(color = color), modifier = Modifier.width(24.dp))
                        Column(Modifier.weight(1f)) {
                            Text(tr(label), style = MuseType.body)
                            ck?.let(EngineChecks::summary)?.let { Text(it, style = MuseType.caption) }
                        }
                        Text(when {
                            ck == null -> if (r == null) tr(R.string.mdl_testing) else tr(R.string.mdl_not_run)
                            st == "na" -> tr(R.string.mdl_eng_na)
                            st == "unknown" -> tr(R.string.mdl_eng_unknown)
                            (ck.long("ms") ?: 0) > 0 -> "%.1f s".format((ck.long("ms") ?: 0) / 1000.0)
                            else -> ""
                        }, style = MuseType.caption, modifier = Modifier.padding(start = 8.dp))
                    }
                }
            }
        }
        if (r?.bool("ok") == false) {
            val failure = r.objs("checks").firstOrNull { it.bool("ok") == false && it.bool("required") != false && it.str("state") != "skipped" }
            MuseCard(modifier = Modifier.padding(top = 10.dp)) {
                Text(tr(EngineChecks.errorRes(r.str("error_kind") ?: failure?.str("error_kind"))), style = MuseType.body.copy(color = Muse.destructive))
            }
        }
    }
    FlowRow(Modifier.fillMaxWidth().padding(top = 16.dp), horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        OutlinedButton({ call("test") }, enabled = ready && busy == null, modifier = Modifier.heightIn(min = 48.dp)) { ModelActionLabel(tr(R.string.mdl_test), busy == "test") }
        OutlinedButton({ call("full") }, enabled = ready && busy == null, modifier = Modifier.heightIn(min = 48.dp)) { ModelActionLabel(tr(R.string.mdl_test_full), busy == "full") }
        Button({ call("save") }, enabled = ready && busy == null, modifier = Modifier.heightIn(min = 48.dp), colors = ButtonDefaults.buttonColors(containerColor = Muse.text, contentColor = Muse.bg)) {
            ModelActionLabel(tr(R.string.mdl_test_save), busy == "save")
        }
    }
    if (!isNew && cur != null) {
        MuseCard(modifier = Modifier.padding(top = 16.dp), padding = PaddingValues(0.dp)) {
            Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).clickable(enabled = busy == null, role = Role.Button) { askRemove = true }.padding(horizontal = 16.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(tr(R.string.mdl_remove), style = MuseType.body.copy(color = Muse.destructive))
            }
        }
    }
    plainAsk?.let { kind ->
        AlertDialog(
            onDismissRequest = { plainAsk = null },
            title = { Text(tr(R.string.mdl_plain_title)) },
            text = { Text(tr(R.string.mdl_plain_body), modifier = Modifier.verticalScroll(rememberScrollState())) },
            dismissButton = { TextButton({ plainAsk = null }) { Text(tr(R.string.cancel)) } },
            confirmButton = { TextButton({ plainAsk = null; call(kind, plain = true) }) { Text(tr(R.string.mdl_plain_go), color = Muse.destructive) } },
        )
    }
    if (bgAsk) AlertDialog(
        onDismissRequest = { answerBg(false) },
        title = { Text(tr(R.string.mdl_bg_title)) },
        text = { Text(tr(R.string.mdl_bg_ask), modifier = Modifier.verticalScroll(rememberScrollState())) },
        dismissButton = { TextButton({ answerBg(false) }) { Text(tr(R.string.mdl_bg_ask_no)) } },
        confirmButton = { TextButton({ answerBg(true) }) { Text(tr(R.string.mdl_bg_ask_yes), color = Muse.accent) } },
    )
    if (askRemove) AlertDialog(
        onDismissRequest = { askRemove = false },
        title = { Text(tr(R.string.mdl_remove_title_fmt, cur?.str("name").orEmpty()), maxLines = 2, overflow = TextOverflow.Ellipsis) },
        text = { Text(tr(R.string.mdl_remove_body), modifier = Modifier.verticalScroll(rememberScrollState())) },
        dismissButton = { TextButton({ askRemove = false }) { Text(tr(R.string.cancel)) } },
        confirmButton = {
            TextButton({
                askRemove = false
                scope.launch {
                    runCatching { g.client.request("models.remove", jsonOf("id" to id)) }
                        .onSuccess { v -> if (v.bool("usable") == false) snack.show(tr(R.string.mdl_none_left)); onBack() }
                        .onFailure { snack.show(userMessage(it)) }
                }
            }) { Text(tr(R.string.mdl_delete), color = Muse.destructive) }
        },
    )
}

@Composable
private fun Field(label: String, value: String, onChange: (String) -> Unit, readOnly: Boolean, placeholder: String = "", secret: Boolean = false, keyboard: KeyboardType = KeyboardType.Text) {
    OutlinedTextField(value, onChange, readOnly = readOnly, modifier = Modifier.fillMaxWidth(), shape = RoundedCornerShape(MuseRadius.r12), singleLine = true,
        label = { Text(label) }, placeholder = { Text(placeholder, color = Muse.textTertiary) },
        visualTransformation = if (secret) PasswordVisualTransformation() else androidx.compose.ui.text.input.VisualTransformation.None,
        keyboardOptions = KeyboardOptions(keyboardType = if (secret) KeyboardType.Password else keyboard, autoCorrectEnabled = false))
}

/** 编辑页提交带哪个 rev：已初始化就只用打开时记下的（别处改过 → Core 回 conflict）；还没初始化才退而用现在列表里的 */
internal object ModelEditRev {
    fun pick(inited: Boolean, opened: Long?, live: Long?): Long? = if (inited) opened else live
}
