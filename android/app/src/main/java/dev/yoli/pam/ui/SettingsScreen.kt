// 设置（specs/settings-structure.md）：根页 = 分组卡片（图标、名称、右箭头），5 组由 Core settings.rows 给（SettingsRows.kt：main / models /
//   preferences / security / about，组名端上映射）。顶部假账号卡已去掉（D7）：「称呼」进「提醒与偏好」组，名字与头像仍在记忆页里改。
// 子页 Overlay.SettingsPage(key)：permissions / devices / notifications / appearance / app-lock / about / developer / naming / data-sources；
//   default-assistant 走 Overlay.DefaultAssistant。钱包、安全凭证存储库这一期不做，不在这里出现。
// 「主栏与功能（admin）」整页已删（D7，主栏锁死聊天 / 动态 / 目标三项）：功能开关留在开发者选项「功能模块」，「无限制模式」移进「权限」页。
package dev.yoli.pam.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.material3.TextButton
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.BuildConfig
import dev.yoli.pam.diag.shareLogs
import dev.yoli.pam.R
import dev.yoli.pam.ota.Updater
import dev.yoli.pam.proto.str
import dev.yoli.pam.service.CoreService
import dev.yoli.pam.tr
import kotlinx.coroutines.launch
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.JsonElement

/** 行 key → 行名和图标（界面固定文字和图形，留在端上；有哪些行、分组、所属模块由 Core 的 settings.rows 给，见 SettingsRows）。
 *  顺序随意；图标按 Muse 语义。「关于」是自定：Muse Android 根页没有关于行，只在 App Manager 安装时有「应用更新」行；这里照 Muse 桌面 About 放版本与检查更新。
 *  每个功能的细项在 设置 › 功能详情 ›（FeatureDetailScreen.kt，「管理」整页已删）。云主机、声音和虚拟形象两个占位行已删，旧 key 进 SettingsPage 回设置根页（DROPPED_KEYS）。
 *  「主栏与功能（admin）」「日记（diaries）」「密码（vault）」三行按 D7 一并去掉：主栏锁死聊天 / 动态 / 目标，产物移进设置（SettingsRows.kt 契约 1）。 */
private val ROW_TEXT: Map<String, Pair<Int, ImageVector>> = mapOf(
    "memory" to (R.string.mem_title to FamiliarIcons.memory),
    "skills" to (R.string.sk_title to FamiliarIcons.tool),
    "feed" to (R.string.tab_feed to FamiliarIcons.feed),
    "goals" to (R.string.tab_goals to FamiliarIcons.goal),
    "artifacts" to (R.string.tab_artifacts to FamiliarIcons.artifact),
    "workflows" to (R.string.wf_title to FamiliarIcons.list),
    "devices" to (R.string.devices to FamiliarIcons.deviceGlasses),
    "connectors" to (R.string.row_connectors to FamiliarIcons.plug),
    "bots" to (R.string.row_bots to FamiliarIcons.assistant),
    "default-assistant" to (R.string.da_title to FamiliarIcons.phoneBadge),
    "naming" to (R.string.nm_settings to FamiliarIcons.user), // 契约 1：naming 用唯一图标 user（同 Web settingsRegistry.ts）
    "proactive" to (R.string.pro_title to FamiliarIcons.sparkle),
    "notifications" to (R.string.row_notifications to FamiliarIcons.bell),
    "data-sources" to (R.string.ds_title to FamiliarIcons.eye),
    "model" to (R.string.row_model to FamiliarIcons.cpu),
    "own-machine" to (R.string.row_own_machine to FamiliarIcons.monitor),
    "permissions" to (R.string.row_permissions to FamiliarIcons.hand),
    "app-lock" to (R.string.row_app_lock to FamiliarIcons.houseKeyhole),
    "data-controls" to (R.string.row_data_controls_backup to FamiliarIcons.database),
    "appearance" to (R.string.row_reply_prefs to FamiliarIcons.reply),
    "report-issue" to (R.string.row_report_issue to FamiliarIcons.flag),
    "about" to (R.string.row_about to FamiliarIcons.info),
)

/** 删掉的占位行：旧 key（debug:page:、旧路由）进来回设置根页 */
private val DROPPED_KEYS = setOf("cloud-host", "voice-avatar", "admin") // admin：「主栏与功能」整页已删（D7），旧深链回设置根页

private const val PREFS = "pam_plain"
private const val KEY_DEV = "settings_dev"
internal fun developerOptionsEnabled(ctx: android.content.Context) =
    ctx.getSharedPreferences(PREFS, android.content.Context.MODE_PRIVATE).getBoolean(KEY_DEV, false)
private const val TAP_GAP_MS = 2000L // 连点版本：两次点击间隔超过这个就重新计数

/** 能移出主栏的功能的行（Core 在 settings.rows 里标 own_page）：功能在主栏里时不显示（同一个功能不常驻两个入口），移出去才出现；
 *  技能、服务是设置自己的入口，照旧常驻。首屏用 SettingsRows.DEFAULT_OWN_PAGE，不空（B06-001） */
internal val BAR_ROWS: Set<String> get() = SettingsRows.ownPage

fun settingsTitle(key: String): String = when (key) {
    "developer" -> tr(R.string.dev_options)
    "modules" -> tr(R.string.modules_title)
    "inspiration-visibility" -> tr(R.string.insp_vis_title)
    "experiments" -> tr(R.string.mg_experiment)
    "model:new" -> tr(R.string.mdl_add_title)
    "share" -> tr(R.string.shr_title)
    "share:new" -> tr(R.string.shr_gen)
    "naming" -> tr(R.string.nm_settings)
    else -> if (key.startsWith("share:")) tr(R.string.shr_detail) else if (key.startsWith("model:new:")) tr(R.string.mdl_add_title) else if (key.startsWith("model:")) tr(R.string.mdl_edit_title) else if (key.startsWith("feature:")) key.removePrefix("feature:").let { ModuleStore.state.value.table[it]?.name?.takeIf(String::isNotBlank) ?: tr(R.string.modules_title) } else ROW_TEXT[key]?.let { tr(it.first) } ?: tr(R.string.settings)
}

/** 设置目录与详情共用固定页头，长列表滚到底仍可返回。 */
@Composable
fun SettingsShell(title: String, onBack: () -> Unit, content: @Composable () -> Unit) =
    CenteredSettingsShell(title, onBack, content = content)

@Composable
fun SettingsScreen(onBack: () -> Unit, onOpen: (String) -> Unit) {
    val ctx = LocalContext.current
    val ota by Updater.state.collectAsStateWithLifecycle()
    // 回前台重读：从系统设置改完默认助手 / 录完指纹回来，行文字和显示马上跟上
    var daHeld by remember { mutableStateOf(DefaultAssistant.held(ctx)) }
    var lockShown by remember { mutableStateOf(appLockShown(ctx)) }
    LifecycleResumeEffect(Unit) { daHeld = DefaultAssistant.held(ctx); lockShown = appLockShown(ctx); onPauseOrDispose {} }
    // 默认助手：不是默认就直接弹系统角色框 / 跳系统设置，已是默认才进子页（muse-android.md §5）
    val openDa = rememberDefaultAssistantOpener { onOpen("default-assistant") }
    val mods = LocalModules.current
    // 应用锁一行：模块关着时只在这台手机的锁还开着时显示（进去解锁后自己关，AppLock.rowShown）
    val saved = TabOrder.state.collectAsStateWithLifecycle().value
    val inBar = remember(saved, mods) { TabOrder.bar(saved) { t -> t.module?.let(mods::isOff) != true }.bar.map { it.id }.toSet() }
    val rowsG = LocalGraph.current
    val defs = rememberLoader(Unit, cache = SettingsRows.cache) { SettingsRows.parse(rowsG.client.request("settings.rows", buildJsonObject { })) }
    val groups = SettingsRows.effective(defs.data).map { g -> g.id to g.rows.filter { it.key in ROW_TEXT && !(it.ownPage && it.key in inBar) && (if (it.key == "app-lock") dev.yoli.pam.AppLock.rowShown(dev.yoli.pam.AppLock.configured, mods) && lockShown else it.module?.let(mods::isOn) ?: true) } }.filter { it.second.isNotEmpty() }
    SettingsShell(tr(R.string.settings), onBack) {
        // 行清单这次没拿到（中继慢 / 超时）：照内置清单画出所有行，只在最上面说一声并给重试，不默默缺行
        if (defs.data == null && defs.error != null) {
            Row(Modifier.fillMaxWidth().padding(bottom = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(tr(R.string.set_rows_failed), style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.weight(1f))
                TextButton(defs::reload) { Text(tr(R.string.retry), color = Muse.accent) }
            }
        }
        // 称呼在「提醒与偏好」组里（契约 1 的 naming 行）：这里只把它的当前值取回来给那一行写摘要（ui/NamingSettings.kt）
        val gr = LocalGraph.current
        val nm = rememberLoader(Unit) { loadNaming(gr) }
        ReloadOn(nm, "identity.updated", "memory.files.updated")
        // 团队项目（入口表由 ui/GroupFeature.entries 给：无 Group 版为空，整块不画，不留一张空卡）
        val teamEntries = GroupFeature.entries()
        if (teamEntries.isNotEmpty()) {
            Spacer(Modifier.size(16.dp))
            SetGroup {
                teamEntries.forEachIndexed { i, key ->
                    if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
                    NavRow(FamiliarIcons.people, tr(R.string.tp_title), { onOpen(key) })
                }
            }
        }
        groups.forEach { (gid, g) ->
            // 5 组的组名按契约 1 定死（SettingsRows.sectionTitle）；端上不认识的组（新 Core 加的）回退到模块组名
            Text(SettingsRows.sectionTitle(gid) ?: tr(ModuleGroups.label(gid)), style = MuseType.section,
                modifier = Modifier.fillMaxWidth().semantics { heading() }.padding(top = 24.dp, bottom = 8.dp))
            SetGroup {
                g.forEachIndexed { i, r ->
                    if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
                    val (labelRes, icon) = ROW_TEXT.getValue(r.key)
                    val label = when {
                        r.key == "default-assistant" && daHeld -> tr(R.string.da_title_held)
                        else -> tr(labelRes)
                    }
                    NavRow(icon, label, { when (r.key) { "default-assistant" -> openDa(); else -> onOpen(r.key) } }) {
                        if (r.key == "about" && ota is Updater.State.Ready) {
                            Box(Modifier.size(7.dp).background(Muse.accent, CircleShape))
                            Text(tr(R.string.ota_ready), style = MuseType.caption.copy(color = Muse.accent), modifier = Modifier.padding(start = 6.dp))
                        } else if (r.key == "naming") Text(namingSummary(nm.data), style = MuseType.caption, color = Muse.textSecondary, maxLines = 1,
                            overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(start = 8.dp))
                    }
                }
            }
        }
    }
}

/** 照 Muse（muse-android.md §1 #11）：生物识别可用或只是没录入时才显示「应用锁」行；已开着的照样显示，方便关掉 */
private fun appLockShown(ctx: android.content.Context): Boolean {
    if (dev.yoli.pam.AppLock.configured) return true
    val bm = ctx.getSystemService(android.hardware.biometrics.BiometricManager::class.java) ?: return false
    val r = if (android.os.Build.VERSION.SDK_INT >= 30) bm.canAuthenticate(android.hardware.biometrics.BiometricManager.Authenticators.BIOMETRIC_WEAK)
        else @Suppress("DEPRECATION") bm.canAuthenticate()
    return r == android.hardware.biometrics.BiometricManager.BIOMETRIC_SUCCESS || r == android.hardware.biometrics.BiometricManager.BIOMETRIC_ERROR_NONE_ENROLLED
}

@Composable
private fun SetGroup(content: @Composable () -> Unit) {
    MuseCard(padding = PaddingValues(0.dp)) { content() }
}

@Composable
private fun NavRow(icon: ImageVector?, label: String, onClick: (() -> Unit)?, trailing: @Composable () -> Unit = {}) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = 56.dp)
            .then(if (onClick != null) Modifier.clickable(onClickLabel = label, role = Role.Button, onClick = onClick) else Modifier)
            .padding(horizontal = 16.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (icon != null) { Icon(icon, null, Modifier.size(20.dp), tint = Muse.textSecondary); Spacer(Modifier.size(12.dp)) }
        Text(label, style = MuseType.list, modifier = Modifier.weight(1f))
        Row(Modifier.widthIn(max = 128.dp), verticalAlignment = Alignment.CenterVertically) { trailing() }
        if (onClick != null) Spacer(Modifier.size(8.dp)) // trailing 文字不贴 chevron
        if (onClick != null) Icon(FamiliarIcons.chev, null, Modifier.size(20.dp), tint = Muse.textTertiary)
    }
}

@Composable
private fun ValueRow(label: String, value: String, valueColor: androidx.compose.ui.graphics.Color = Muse.textSecondary, onClick: (() -> Unit)? = null) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = 56.dp)
            .then(if (onClick != null) Modifier.clickable(onClickLabel = label, role = Role.Button, onClick = onClick) else Modifier)
            .padding(horizontal = 16.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(label, style = MuseType.body, modifier = Modifier.weight(1f).widthIn(min = 72.dp))
        if (value.isNotBlank()) {
            Spacer(Modifier.size(12.dp))
            // 长值（base URL、node_id）单行省略，操作文案允许换行。
            Text(value, style = MuseType.body.copy(color = valueColor), maxLines = if (onClick == null) 1 else Int.MAX_VALUE,
                overflow = TextOverflow.Ellipsis, textAlign = TextAlign.End, modifier = Modifier.weight(1f))
        }
    }
}

/** 子页；onOpen 去下一级：keepalive（后台保活）、proactive、developer */
@Composable
fun SettingsPage(key: String, onBack: () -> Unit, onOpen: (String) -> Unit) {
    // 已删的占位行：parent() 对未知 key 回 Overlay.Settings，即设置根页
    if (key in DROPPED_KEYS) { LaunchedEffect(key) { onBack() }; return }
    // 路由表按构建期开关挂：GroupFeature.enabled=false 时团队页不挂，任何指向团队的路由都落 NoGroupScreen 固定屏
    when (GroupFeature.page(key)) {
        GroupPage.Team -> return TeamProjectsPage(onBack, onOpen)
        GroupPage.NoGroup -> return NoGroupScreen(onBack)
        GroupPage.NotGroup -> {}
    }
    // 设备详情：标题是设备名称（settings-devices §5.1），自带外壳
    if (key.startsWith("device:")) return DeviceDetailPage(key.removePrefix("device:"), onBack, onOpen)
    // 通知、回复偏好自带外壳（settings-notify-appearance）；其余子页走 SettingsShell，共用 SubHead
    if (key == "notifications") return NotificationsPage(onBack, onBackground = { onOpen("keepalive") })
    if (key == "appearance") return ReplyPreferencesPage(onBack)
    if (key.startsWith("model:")) return SettingsShell(settingsTitle(key), onBack) { ModelsPage(key, onOpen, onBack) }
    if (key == "share" || key.startsWith("share:")) return SettingsShell(settingsTitle(key), onBack) { SharePage(key, onOpen, onBack) } // 分享我的算力（ui/ShareScreens.kt）
    if (key.startsWith("feature:")) return SettingsShell(settingsTitle(key), onBack) { FeatureDetailPage(key.removePrefix("feature:"), onOpen) } // 管理 › 某个功能 ›（FeatureDetailScreen.kt）
    if (key == "own-machine") return OwnMachinePage(onBack, onModelSetup = { onOpen("model:new") }) // 用我自己的机器（OwnMachineScreen.kt）
    SettingsShell(settingsTitle(key), onBack) {
        when (key) {
            "permissions" -> PermissionsPage(onOpen)
            "devices" -> DevicesPage(onOpen) // settings-devices（ui/DevicesScreen.kt）
            "model" -> ModelsPage(key, onOpen, onBack) // 设置 › 模型（R24，ui/ModelsScreen.kt）
            "about" -> AboutPage(onOpen)
            "app-lock" -> AppLockPage()
            "data-controls" -> DataControlsPage()
            "report-issue" -> ReportIssuePage()
            "developer" -> DeveloperPage(onBack, onOpen)
            "modules" -> ModulesPage(onOpen)
            "inspiration-visibility" -> InspirationVisibilityPage() // 灵感 › 显示哪些（InspirationVisibility.kt），从灵感页右上角进
            "experiments" -> ExperimentsPage(onOpen) // 功能开关 › 实验（T-524，Modules.kt）
            "naming" -> NamingSettingsPage()
            "data-sources" -> DataSourcesPage() // ingest 模块关着时外壳先给 ModuleOffScreen（MainScaffold Overlay.module）
        }
    }
}

// ---- 关于（§6）：版本（构建号）+ 检查更新；连点版本 7 次打开开发者选项
@Composable
private fun AboutPage(onOpen: (String) -> Unit) {
    val g = LocalGraph.current
    val ctx = LocalContext.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val prefs = remember { g.app.getSharedPreferences(PREFS, android.content.Context.MODE_PRIVATE) }
    val info = remember { runCatching { g.app.packageManager.getPackageInfo(g.app.packageName, 0) }.getOrNull() }
    val version = (info?.versionName ?: "").substringBefore('+')
    val build = info?.longVersionCode?.takeIf { it > 0 }?.toString()
    val ota by Updater.state.collectAsStateWithLifecycle()
    val chk by Updater.checkState.collectAsStateWithLifecycle()
    var dev by remember { mutableStateOf(developerOptionsEnabled(ctx)) }
    var taps by remember { mutableIntStateOf(0) }
    var tapAt by remember { mutableStateOf(0L) }
    // 照 Muse 桌面 About（settings-re/muse-desktop.md §2）：一行「版本 x（build）」+ 右侧文字按钮；有待装版本时变「安装更新（x）」
    val check: () -> Unit = { scope.launch { Updater.check(g) } }
    val (text, action) = when {
        ota is Updater.State.Ready -> tr(R.string.ota_install_fmt, (ota as Updater.State.Ready).rel.version.substringBefore('+')) to { (ctx as? android.app.Activity)?.let(Updater::install); Unit }
        chk is Updater.Check.Checking -> tr(R.string.update_checking) to null
        chk is Updater.Check.Downloading -> (chk as Updater.Check.Downloading).let { d ->
            when {
                d.resuming -> d.percent?.let { tr(R.string.update_resuming_pct_fmt, it) } ?: tr(R.string.update_resuming)
                d.percent != null -> tr(R.string.update_downloading_pct_fmt, d.version, d.percent)
                else -> tr(R.string.update_downloading_fmt, d.version)
            }
        } to null
        chk is Updater.Check.Latest -> tr(R.string.update_latest) to check
        chk is Updater.Check.NewerInstalled -> tr(R.string.update_cant_upgrade) to null
        chk is Updater.Check.InstallFailed -> if ((chk as Updater.Check.InstallFailed).reason.retryable) tr(R.string.update_install_failed) to check
            else tr(R.string.update_cant_upgrade) to null
        chk is Updater.Check.Failed -> tr(R.string.update_failed) to check
        chk is Updater.Check.DownloadFailed -> tr(R.string.update_download_failed) to check
        chk is Updater.Check.WaitingWifi -> tr(R.string.update_download_now) to { scope.launch { Updater.check(g, allowMetered = true) }; Unit }
        else -> tr(R.string.update_check) to check
    }
    val incomingRel by Updater.incoming.collectAsStateWithLifecycle()
    SetGroup {
        Row(Modifier.fillMaxWidth().heightIn(min = 56.dp).padding(start = 16.dp, end = 8.dp), verticalAlignment = Alignment.CenterVertically) {
            // 连点版本文字 7 次开开发者选项（不给读屏当按钮）
            val diagnostics = if (dev) (build?.let { " ($it)" } ?: "") + (BuildConfig.GIT_SHA.takeIf { it.isNotEmpty() }?.let { " · $it" } ?: "") else ""
            Text(tr(R.string.about_version_fmt, version) + diagnostics, style = MuseType.body,
                modifier = Modifier.weight(1f).clickable(indication = null, interactionSource = remember { androidx.compose.foundation.interaction.MutableInteractionSource() }) {
                    val now = android.os.SystemClock.elapsedRealtime()
                    taps = if (now - tapAt > TAP_GAP_MS) 1 else taps + 1
                    tapAt = now
                    if (!dev && taps >= 7) { prefs.edit().putBoolean(KEY_DEV, true).apply(); dev = true; snack.show(tr(R.string.dev_enabled)) }
                }.padding(vertical = 10.dp))
            Box(Modifier.weight(1f), contentAlignment = Alignment.CenterEnd) {
                Text(text, style = MuseType.body.copy(color = if (action != null) Muse.accent else Muse.textSecondary), textAlign = TextAlign.End,
                    modifier = (if (action != null) Modifier.clip(RoundedCornerShape(12.dp)).clickable(onClickLabel = text, role = Role.Button, onClick = action) else Modifier)
                        .padding(horizontal = 8.dp, vertical = 12.dp))
            }
        }
        // 不能直接升级时说清楚原因（手机上是开发版 / 更新的版本），而不是让系统安装器报失败
        val explain = when (val c = chk) {
            is Updater.Check.NewerInstalled ->
                tr(if (Updater.isDevName(c.installed)) R.string.update_newer_dev_fmt else R.string.update_newer_fmt, c.installed, c.latest)
            is Updater.Check.InstallFailed -> tr(Updater.installErrorRes(c.reason))
            // 版本落后看得见（ota-sync.md）：有比这台新的版本时，在关于页说一句，用流量时另说会等 Wi-Fi
            is Updater.Check.WaitingWifi -> if (c.size > 0) tr(R.string.update_wait_wifi_fmt, c.version, android.text.format.Formatter.formatShortFileSize(ctx, c.size))
                else tr(R.string.update_wait_wifi_nosize_fmt, c.version)
            else -> (incomingRel ?: (ota as? Updater.State.Ready)?.rel)?.version?.substringBefore('+')
                ?.takeIf { it.isNotEmpty() && it != version }?.let { tr(R.string.update_behind_fmt, it) }
        }
        if (explain != null) Text(explain, style = MuseType.caption, color = Muse.textSecondary,
            modifier = Modifier.padding(start = 16.dp, end = 16.dp, bottom = 12.dp))
        // 这台手机的系统安装器拒过会话（MIUI 12.5 等）或连 ACTION_VIEW 也打不开：说清楚，给浏览器下载（Updater.onSessionResult）
        val rejected by Updater.rejected.collectAsStateWithLifecycle()
        val viewOnly by Updater.viewOnly.collectAsStateWithLifecycle()
        val readyRel = (ota as? Updater.State.Ready)?.rel
        if (readyRel != null && (viewOnly || rejected == readyRel.build) && Updater.browserUrlOf(readyRel) != null) {
            Text(tr(if (rejected == readyRel.build) R.string.ota_rejected_body else R.string.ota_view_hint), style = MuseType.caption, color = Muse.textSecondary,
                modifier = Modifier.padding(start = 16.dp, end = 16.dp, bottom = 4.dp))
            Text(tr(R.string.ota_open_browser), style = MuseType.body.copy(color = Muse.accent),
                modifier = Modifier.padding(start = 8.dp, bottom = 8.dp).clip(CircleShape)
                    .clickable(role = Role.Button) { Updater.openInBrowser(ctx, readyRel) }.padding(horizontal = 8.dp, vertical = 10.dp))
        }
    }
    // 服务版本（core.status 的 core_version / web_version）：只改了 core / web 的发版 App 版本不变，用户看这里知道服务端已更新
    val svc = rememberLoader { g.client.request("core.status") }
    val svcRows = listOf(R.string.about_core_version to "core_version", R.string.about_web_version to "web_version").mapNotNull { (label, key) ->
        val o = svc.data?.get(key) as? kotlinx.serialization.json.JsonObject ?: return@mapNotNull null
        serviceVersion(o.str("version"), if (dev) o.str("sha") else null)?.let { label to it }
    }
    if (svcRows.isNotEmpty()) {
        Spacer(Modifier.size(16.dp))
        SetGroup {
            svcRows.forEachIndexed { i, (label, v) ->
                if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
                ValueRow(tr(label), v)
            }
        }
    }
    // 自己装的服务器有新版时的「更新 Core」（docs/design/self-update.md）：只在有新版 / 正在更新 / 没更新成时出现
    val cu = rememberLoader { g.client.request("update.core.status") }
    val cuState = cu.data?.str("state")
    LaunchedEffect(cuState) {
        while (cu.data?.str("state") == "updating") {
            kotlinx.coroutines.delay(5000)
            if (!cu.loading) cu.reload()
        }
    }
    if (cuState in setOf("available", "updating", "failed")) {
        val ver = ((cu.data?.get("available") as? kotlinx.serialization.json.JsonObject)?.str("version") ?: "").substringBefore('+')
        val canApply = (cu.data?.get("can_apply") as? kotlinx.serialization.json.JsonPrimitive)?.content == "true"
        Spacer(Modifier.size(16.dp))
        SetGroup {
            when (cuState) {
                "available" -> ValueRow(tr(R.string.core_update_available_fmt, ver), if (canApply) tr(R.string.core_update_apply) else "", Muse.accent,
                    onClick = if (canApply) ({ scope.launch { runCatching { g.client.request("update.core.apply") }.onFailure { snack.show(userMessage(it)) }; cu.reload() } }) else null)
                "updating" -> ValueRow(tr(R.string.core_update_running_fmt, ver), "")
                else -> ValueRow(tr(R.string.core_update_failed), tr(R.string.update_check), Muse.accent,
                    onClick = { scope.launch { runCatching { g.client.request("update.core.check") }; cu.reload() } })
            }
            if (cuState == "available" && !canApply) cu.data?.str("command")?.let {
                Text(tr(R.string.core_update_manual_fmt, it), style = MuseType.caption, color = Muse.textSecondary,
                    modifier = Modifier.padding(start = 16.dp, end = 16.dp, bottom = 12.dp))
            }
        }
    }
    // 更新说明：正在下载 / 待安装的新版（manifest notes）在前，已装这一版（发版时打进 BuildConfig.RELEASE_NOTES）在后，「；」分隔或按行的「- 」列表都认（Updater.noteItems）；本地构建没有就不显示
    val incoming by Updater.incoming.collectAsStateWithLifecycle()
    val sections = remember(incoming, version) { Updater.aboutNotes(version, BuildConfig.RELEASE_NOTES, incoming) }
    val both = sections.any { it.incoming }
    sections.forEach { sec ->
        Spacer(Modifier.size(16.dp))
        SetGroup {
            Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp)) {
                val title = when {
                    sec.incoming -> tr(R.string.about_notes_incoming_fmt, sec.version)
                    both -> tr(R.string.about_notes_current_fmt, sec.version)
                    else -> tr(R.string.about_notes)
                }
                Text(title, style = MuseType.caption, color = Muse.textSecondary)
                sec.items.forEach { Text("• $it", style = MuseType.body, color = Muse.text, modifier = Modifier.padding(top = 6.dp)) }
            }
        }
    }
    // 首次打开引导（docs/design/first-run-guide.md §3 规则 3）：completed 之后不再自己出现，这里给一个主动重看的入口。
    // 语义就是 onboarding.complete 的反向：completed 置回 false、answered 保留；v2 不续播 —— 重看从第一步重新走一遍
    // （answered 只作记录，不拿来缩短屏数，见 Core onboarding.state 的 step_list）。
    // 先让 Core 走真契约 onboarding.reopen（有副作用：completed 归 false、answered 原样保留、发一次 onboarding.updated），
    // 成功后再本地重播；旧 Core 回 unknown_method 时 GuideReplay 自己保留本地降级并 warn 一次。
    Spacer(Modifier.size(16.dp))
    SetGroup {
        NavRow(FamiliarIcons.idea, tr(R.string.guide_replay), {
            scope.launch { GuideReplay.request(ctx, g.client) }
            snack.show(tr(R.string.guide_replay_hint))
        })
    }
    // 导出这台手机的日志（不经 Core）：连不上、或报告问题那一行没出现时也能把日志发给帮你排查的人
    Spacer(Modifier.size(16.dp))
    SetGroup { NavRow(FamiliarIcons.file, tr(R.string.log_export), { shareLogs(ctx, tr(R.string.log_export)) }) }
    Text(tr(R.string.log_export_desc), style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(start = 16.dp, end = 16.dp, top = 6.dp))
    if (dev) {
        Spacer(Modifier.size(16.dp))
        SetGroup { NavRow(FamiliarIcons.tool, tr(R.string.dev_options), { onOpen("developer") }) }
    }
}

/** 「0.3.2 · ab12cd34」；两项都空返回 null（旧 Core 不报这两项时不显示） */
private fun serviceVersion(version: String?, sha: String?): String? =
    listOfNotNull(version?.takeIf { it.isNotBlank() }, sha?.takeIf { it.isNotBlank() }).joinToString(" · ").ifBlank { null }

// ---- 开发者选项（§8.2）：从普通界面拿掉的连接 / Core 状态 / 生效的参数覆盖 / design.list，只读；字段名照原样（给开发者看）
private val pretty = Json { prettyPrint = true }

@Composable
private fun DeveloperPage(onBack: () -> Unit, onOpen: (String) -> Unit) {
    val g = LocalGraph.current
    val conn by g.client.state.collectAsStateWithLifecycle()
    SetGroup { NavRow(null, tr(R.string.modules_title), { onOpen("modules") }) } // 功能模块开关（ModulesPage）
    Spacer(Modifier.size(20.dp))
    val status = rememberLoader { g.client.request("core.status") }
    val design = rememberLoader { g.client.request("design.list") }
    val overrides = rememberLoader { g.client.request("config.overrides") } // 热配置（hotcfg §3）：哪些参数被覆盖、Core 吃没吃上、哪些后台功能被关了
    SetGroup {
        ValueRow("conn", CoreService.describe(conn))
        HorizontalDivider(color = Muse.divider, thickness = 1.dp)
        ValueRow("base", g.store.session()?.coreUrl ?: "-")
        HorizontalDivider(color = Muse.divider, thickness = 1.dp)
        ValueRow("node_id", g.nodeId)
    }
    listOf("config.overrides" to overrides, "core.status" to status, "design.list" to design).forEach { (t, l) ->
        Text(t, style = MuseType.section, modifier = Modifier.padding(top = 20.dp, bottom = 8.dp))
        MuseCard(padding = PaddingValues(12.dp)) {
            SelectionContainer {
                Text(l.error ?: l.data?.let { pretty.encodeToString(JsonElement.serializer(), it) } ?: "…",
                    style = MuseType.caption.copy(fontFamily = FontFamily.Monospace, color = Muse.textSecondary))
            }
        }
    }
    // 形象状态记录：soul.state 最近几条（B:soul-avatar E1），reason 只在这里出现；排版同 web SoulLog（每条一行：mood · 动作 emoji / 会话 · 来源 · 原因，右侧时间）
    if (LocalModules.current.isOn("soul")) SoulLogSection()
    // 关掉开发者选项：清掉开关，回到关于页（关于页里那一行随之消失）
    val snack = LocalSnack.current
    val prefs = remember { g.app.getSharedPreferences(PREFS, android.content.Context.MODE_PRIVATE) }
    Spacer(Modifier.size(20.dp))
    SetGroup { NavRow(null, tr(R.string.dev_disable), { prefs.edit().putBoolean(KEY_DEV, false).apply(); snack.show(tr(R.string.dev_disabled)); onBack() }) }
}

@Composable
private fun SoulLogSection() {
    val soulVer by dev.yoli.pam.ui.soul.SoulStore.state.collectAsStateWithLifecycle()
    val soulLog = remember(soulVer.ver) { dev.yoli.pam.ui.soul.SoulStore.reasonLog.reversed() }
    val mono = MuseType.caption.copy(fontFamily = FontFamily.Monospace)
    Text(tr(R.string.dev_soul_log), style = MuseType.section, modifier = Modifier.padding(top = 20.dp, bottom = 8.dp))
    MuseCard(padding = PaddingValues(12.dp)) {
        SelectionContainer {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                if (soulLog.isEmpty()) Text("-", style = mono.copy(color = Muse.textSecondary))
                soulLog.forEach { r ->
                    Row(verticalAlignment = Alignment.Top) {
                        Column(Modifier.weight(1f)) {
                            Text(r.mood + (r.action?.let { " · $it" } ?: "") + (r.emoji?.let { " $it" } ?: ""), style = mono.copy(color = Muse.text))
                            Text(listOfNotNull(r.sessionId, r.source, r.reason).joinToString(" · "), style = MuseType.caption.copy(color = Muse.textSecondary))
                        }
                        Text(remember(r.at) { java.text.DateFormat.getTimeInstance(java.text.DateFormat.MEDIUM).format(java.util.Date(r.at)) }, style = mono.copy(color = Muse.textSecondary))
                    }
                }
            }
        }
    }
}
