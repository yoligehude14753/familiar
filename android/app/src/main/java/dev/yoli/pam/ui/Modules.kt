// 功能模块（docs/design/modules.md、proto/CONTRACT.md「功能模块」）：hello_ok.modules 读一次，modules.updated 整体替换；表已知时表里没有的 id 当开着。
// 页面只用 LocalModules.current.isOn(id) / isOff(id) 判断，不自己读 core.status；关着的模块入口隐藏，深链进来显示 ModuleOffScreen。
// 本机缓存上一次的表（冷启动 hello_ok 到之前入口不闪）；没缓存、服务端还没回（known=false）时入口先不显示、也不显示「已关闭」，不先出后消失。
package dev.yoli.pam.ui

import android.content.Context
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.setValue
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.R
import dev.yoli.pam.tr
import dev.yoli.pam.proto.FrameCodec
import dev.yoli.pam.proto.arr
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.str
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonPrimitive

@Immutable
data class ModuleInfo(val id: String, val enabled: Boolean, val core: Boolean, val name: String, val summary: String, val requires: List<String>, val cards: List<String>,
                      val group: String = ModuleGroups.OTHER, val sensitive: Boolean = false,
                      /** 没做完且关着：Core 只下发 {enabled:false, hidden:true}，判开关照常读它（关着），管理页不列（r2 S21-F1） */
                      val hidden: Boolean = false)

@Immutable
data class Modules(val table: Map<String, ModuleInfo> = emptyMap(), val known: Boolean = false) {
    /** 三态：null = 表还不知道（无缓存且服务端没回）；表已知时不认识的 id 当开着（旧 Core 没有模块表、新模块还没登记） */
    fun state(id: String): Boolean? = if (!known) null else table[id]?.enabled != false
    /** 入口显示用：只有确定开着才 true（未知先不显示） */
    fun isOn(id: String): Boolean = state(id) == true
    /** 「此功能已关闭」页 / 过滤服务端结果用：只有确定关着才 true（未知不显示关闭页） */
    fun isOff(id: String): Boolean = state(id) == false
    /** 灵感库入口与请求：只在确定开着时出现 */
    val inspirationOn: Boolean get() = isOn("inspiration")
    /** 关着的模块拥有的聊天卡片类型（client.cards）不画 */
    fun cardOff(kind: String): Boolean = table.values.any { !it.enabled && kind in it.cards }
    /** 可开关的模块，按注册表顺序 */
    val switchable: List<ModuleInfo> get() = table.values.filter { !it.core && !it.hidden }
    fun names(ids: List<String>, sep: String): String = ids.joinToString(sep) { table[it]?.name ?: it }

    companion object {
        fun parse(o: JsonObject?): Modules? {
            o ?: return null
            val t = LinkedHashMap<String, ModuleInfo>()
            for ((id, v) in o) {
                val m = v as? JsonObject ?: continue
                val client = m["client"] as? JsonObject
                t[id] = ModuleInfo(id, m.bool("enabled") ?: true, m.bool("core") ?: false, m.str("name") ?: id, m.str("summary") ?: "",
                    m.arr("requires").mapNotNull { it.jsonPrimitive.contentOrNull },
                    client?.arr("cards")?.mapNotNull { it.jsonPrimitive.contentOrNull } ?: emptyList(),
                    ModuleGroups.groupOf(m.str("group"), m.bool("experimental"), m.bool("default"), m.bool("sensitive") ?: false),
                    m.bool("sensitive") ?: false, m.bool("hidden") ?: false)
            }
            return Modules(t, known = true)
        }
    }
}

/** 功能开关的分组（T-524，同 web lib/moduleGroups.ts）：用途组只放默认开的，默认关的都在折叠的「实验」组，打开实验项先确认。
 *  用途组用用户 11-12 定的 B 方案，和设置根页（Core settings.rows，SettingsRows.kt）同一套；组名端上按 Core 给的 group id 显示。
 *  旧 Core 不带 group 时默认关的归实验、其余归「外观与人格」；旧组 id（data / goals / act / model / other）换成新组。
 *  子功能（CHILD_OF）不在管理页列，在所属功能的详情页（FeatureDetailScreen.kt）里开关。单测 UiEntryTest / FeatureDetailTest */
object ModuleGroups {
    const val EXPERIMENT = "experiment"
    const val OTHER = "appearance"
    val ORDER = listOf("main", "assistant", "background", "sources", "models", "security", OTHER)
    private val LEGACY = mapOf("data" to "sources", "goals" to "background", "act" to "assistant", "model" to "models", "other" to OTHER)
    /** 子功能 -> 所属功能（同 web CHILD_OF）；所属功能可以是基础功能（记忆、产物），它们在管理页只有「›」没有开关 */
    val CHILD_OF = mapOf("feed_stream" to "feed", "ideas" to "goals", "trash" to "artifacts", "relationships" to "memory", "im_patrol" to "proactive",
        "agent_ingest" to "ingest", "share_receive" to "model_sources", "pupu_persona" to "soul", "pupu_avatar" to "soul", "groups" to "bots",
        "inspiration_demo_run" to "inspiration")
    /** 只有行名的子功能（同 web PLAIN_CHILD）：行名就是界面文字、不写说明；默认关但不弹「实验」确认；所属功能关着时整行不出现；放在详情页「设置」那组里 */
    val PLAIN_CHILD = setOf("inspiration_demo_run")
    fun childrenOf(id: String): List<String> = CHILD_OF.filterValues { it == id }.keys.toList()
    /** 有详情页的基础功能（不能关） */
    val CORE_WITH_DETAIL = listOf("memory", "artifacts")
    /** 不给开关的（用户 11-12 Q7：搜索不给关）；万一已经关着，仍列出来让人能打开 */
    val NO_SWITCH = setOf("search")

    /** sensitive（短信、通话、操作手机这类高敏手机能力，用户 11-30 定）：默认关但不是实验，留在用途组里正常显示、打开不弹实验确认。
     *  实验入口只在开发者模式下出现，放进实验组普通用户就找不到开关；Core 没给用途组时按 OTHER 放 */
    fun groupOf(group: String?, experimental: Boolean?, default: Boolean?, sensitive: Boolean = false): String = when {
        sensitive -> when {
            group != null && group in ORDER -> group
            group != null && group in LEGACY -> LEGACY.getValue(group)
            else -> OTHER
        }
        experimental == true || group == EXPERIMENT -> EXPERIMENT
        group != null && group in ORDER -> group
        group != null && group in LEGACY -> LEGACY.getValue(group)
        default == false -> EXPERIMENT
        else -> OTHER
    }

    /** 管理页列哪些：去掉子功能和开着的搜索，主功能组前面加记忆、产物（只给「›」） */
    fun adminRows(mods: Modules): Pair<List<Pair<String, List<ModuleInfo>>>, List<ModuleInfo>> {
        val (groups, exp) = split(mods.switchable.filter { it.id !in CHILD_OF && !(it.id in NO_SWITCH && it.enabled) })
        val cores = CORE_WITH_DETAIL.mapNotNull { mods.table[it] }
        if (cores.isEmpty()) return groups to exp
        val withMain = if (groups.any { it.first == "main" }) groups else listOf("main" to emptyList<ModuleInfo>()) + groups
        return withMain.map { (g, r) -> g to if (g == "main") cores + r else r } to exp
    }

    /** 按用途组排好（组内保持注册表顺序，空组不出），实验项单独一份 */
    fun split(rows: List<ModuleInfo>): Pair<List<Pair<String, List<ModuleInfo>>>, List<ModuleInfo>> {
        val by = rows.groupBy { it.group }
        return ORDER.mapNotNull { g -> by[g]?.takeIf { it.isNotEmpty() }?.let { g to it } } to (by[EXPERIMENT] ?: emptyList())
    }

    /** 打开实验项时一并打开的：它需要、现在还关着的 */
    fun offDeps(mods: Modules, id: String): List<String> = mods.table[id]?.requires.orEmpty().filter { mods.table[it]?.enabled == false }

    fun label(g: String): Int = when (g) {
        "main" -> R.string.mg_main; "assistant" -> R.string.mg_assistant; "background" -> R.string.mg_background; "sources" -> R.string.mg_sources
        "models" -> R.string.mg_models; "security" -> R.string.mg_security; EXPERIMENT -> R.string.mg_experiment; else -> R.string.mg_appearance
    }
}

/** 本机明文小缓存（SharedPreferences pam_plain）的读写接口：单测注入内存实现，不需要 Robolectric */
interface PlainKv {
    fun get(key: String): String?
    fun put(key: String, value: String)
    companion object {
        const val FILE = "pam_plain"
        fun of(c: Context): PlainKv = object : PlainKv {
            private val sp = c.applicationContext.getSharedPreferences(FILE, Context.MODE_PRIVATE)
            override fun get(key: String) = sp.getString(key, null)
            override fun put(key: String, value: String) { sp.edit().putString(key, value).apply() }
        }
    }
}

/** 进程内唯一的模块表：CoreClient 在 hello_ok / modules.updated 时 replace；Graph 启动时 load 本机缓存。
 *  known：表是否已知（读到缓存、服务端下发过表、或旧 Core 的 hello_ok 明确没带表），用它区分「不知道」和「旧 Core」 */
object ModuleStore {
    const val KEY = "modules_table"
    private val _state = MutableStateFlow(Modules())
    val state: StateFlow<Modules> = _state
    private val _known = MutableStateFlow(false)
    val known: StateFlow<Boolean> = _known
    private var kv: PlainKv? = null

    fun load(c: Context) = loadFrom(PlainKv.of(c))

    fun loadFrom(store: PlainKv) {
        kv = store
        val raw = runCatching { store.get(KEY) }.getOrNull() ?: return
        runCatching { FrameCodec.json.parseToJsonElement(raw) as? JsonObject }.getOrNull()?.let { Modules.parse(it) }?.let { _state.value = it; _known.value = true }
    }

    fun replace(o: JsonObject?) {
        val m = Modules.parse(o) ?: return
        _state.value = m
        _known.value = true
        kv?.put(KEY, o.toString())
    }

    /** hello_ok 没带 modules（旧 Core 没有模块表）：沿用缓存，但表的状态算已知 */
    fun markKnown() { _state.value = _state.value.copy(known = true); _known.value = true }

    /** 测试用：清空 */
    fun resetForTest(store: PlainKv?) { kv = store; _state.value = Modules(); _known.value = false }
}

val LocalModules = staticCompositionLocalOf { Modules() }

/** 深链 / 旧入口进了关着的功能模块：同空态，一行说明 */
@Composable
fun ModuleOffScreen(onBack: (() -> Unit)? = null) {
    Column(Modifier.fillMaxSize()) {
        if (onBack != null) SubHead("", onBack)
        // 整页状态：SubHead 下的剩余高度里居中（形象静帧 → 标题 → 4 → 说明）
        Box(Modifier.weight(1f).fillMaxWidth()) { PageState(PageKind.Info, tr(R.string.module_off_title), tr(R.string.module_off_body)) }
    }
}

/** 设置 › 管理 › 功能开关：按用途分组，每个可开关的模块一行（名字 + 一句说明 + 开关 + 「›」进详情页 onOpen("feature:<id>")）；关掉不再确认（数据保留，再开就回来），关完提示一起关掉了哪些并给「撤销」。
 *  默认关的都在折叠的「实验」组（T-524）：底部「实验 ›」进 ExperimentsPage（onOpen("experiments")）。名字、说明、组由 Core 按实例语言下发。
 *  子功能和细项（Bot 合并显示、语音识别模型）都在详情页，不在这里（设置 IA 第 3 步） */
@Composable
fun ModulesPage(onOpen: (String) -> Unit = {}) {
    val sw = rememberModuleSwitcher()
    val mods = LocalModules.current
    // 模块表还没到（冷启动、本机没缓存）：一行都列不出来，说一句在读取。权限页那条「N 项能力被功能开关关着」的汇总会把人送到这里，
    // 不给这句就是一片空白、又一个死路（同 FeatureDetailScreen 对 m == null 的处理）。
    if (!mods.known) { Text(tr(R.string.nm_loading), style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.padding(start = 4.dp, top = 12.dp)); return }
    val (groups, experiments) = ModuleGroups.adminRows(mods)
    groups.forEach { (gid, rows) ->
        Text(tr(ModuleGroups.label(gid)), style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.padding(start = 4.dp, top = 12.dp, bottom = 6.dp))
        ModuleRows(rows, sw, onOpen) { m, v -> sw.flip(m.id, v) }
    }
    if (experiments.isNotEmpty()) {
        androidx.compose.foundation.layout.Spacer(Modifier.padding(top = 12.dp))
        MuseCard(padding = androidx.compose.foundation.layout.PaddingValues(0.dp)) {
            androidx.compose.foundation.layout.Row(Modifier.fillMaxWidth().heightIn(min = 60.dp)
                .clickable(role = androidx.compose.ui.semantics.Role.Button) { onOpen("experiments") }.padding(horizontal = 16.dp, vertical = 10.dp),
                verticalAlignment = androidx.compose.ui.Alignment.CenterVertically, horizontalArrangement = androidx.compose.foundation.layout.Arrangement.spacedBy(12.dp)) {
                Column(Modifier.weight(1f)) {
                    Text(tr(R.string.mg_experiment), style = MuseType.body)
                    Text(tr(R.string.mg_experiment_note), style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.padding(top = 2.dp))
                }
                androidx.compose.material3.Icon(FamiliarIcons.chev, null, tint = Muse.textTertiary)
            }
        }
    }
}

/** 开关一个模块（功能开关页和实验页共用）：成功后整体替换模块表；关掉后提示一起关掉了哪些并给「撤销」 */
class ModuleSwitcher(val busy: String?, val flip: (String, Boolean) -> Unit)

@Composable
fun rememberModuleSwitcher(): ModuleSwitcher {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = androidx.compose.runtime.rememberCoroutineScope()
    var busy by androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf<String?>(null) }
    val sep = tr(R.string.list_sep)
    suspend fun set(id: String, on: Boolean): JsonObject? =
        // 表只认 hello_ok 和 modules.updated（事件流按 seq 有序）；回包不再整表替换，迟到的旧回包盖不掉新事件（r2 S21-F3）
        runCatching { g.client.request("modules.set", dev.yoli.pam.proto.jsonOf("id" to id, "enabled" to on)) }
            .onFailure { snack.show(tr(R.string.modules_failed)) }.getOrNull()
    fun flip(id: String, on: Boolean) {
        busy = id
        scope.launch {
            val r = set(id, on)
            busy = null
            if (r == null) return@launch
            val now = ModuleStore.state.value
            if (on) {
                val up = r.arr("requirements_enabled").mapNotNull { it.jsonPrimitive.contentOrNull }
                // 在本机打开的高敏手机模块：当场问它还缺的系统授权（别处打开的不走这里，不弹）
                PhoneModuleAsk.request(listOf(id) + up)
                if (up.isNotEmpty()) snack.show(tr(R.string.modules_also_on_fmt, now.names(up, sep)))
                return@launch
            }
            // 关掉不再先确认：数据都保留，再打开就回来。提示里写明一起关掉了哪些，「撤销」把它们都打开
            val down = r.arr("dependents_disabled").mapNotNull { it.jsonPrimitive.contentOrNull }
            val name = now.table[id]?.name ?: id
            snack.show(if (down.isEmpty()) tr(R.string.modules_off_done_fmt, name) else tr(R.string.modules_off_done_deps_fmt, name, now.names(down, sep)), tr(R.string.undo)) {
                scope.launch { (listOf(id) + down).forEach { set(it, true) } }
            }
        }
    }
    return ModuleSwitcher(busy, ::flip)
}

@Composable
internal fun ModuleRows(rows: List<ModuleInfo>, sw: ModuleSwitcher, onOpen: ((String) -> Unit)?, onFlip: (ModuleInfo, Boolean) -> Unit) {
    val mods = LocalModules.current
    val sep = tr(R.string.list_sep)
    MuseCard(padding = androidx.compose.foundation.layout.PaddingValues(0.dp)) {
        rows.forEachIndexed { i, m ->
            if (i > 0) androidx.compose.material3.HorizontalDivider(color = Muse.divider, thickness = 1.dp)
            val open = onOpen?.let { f -> Modifier.clickable(role = androidx.compose.ui.semantics.Role.Button) { f("feature:${m.id}") } } ?: Modifier
            androidx.compose.foundation.layout.Row(Modifier.fillMaxWidth().heightIn(min = 60.dp).then(open).padding(start = 16.dp, end = if (onOpen != null) 8.dp else 16.dp, top = 10.dp, bottom = 10.dp),
                verticalAlignment = androidx.compose.ui.Alignment.CenterVertically, horizontalArrangement = androidx.compose.foundation.layout.Arrangement.spacedBy(12.dp)) {
                Column(Modifier.weight(1f)) {
                    Text(m.name, style = MuseType.body)
                    val need = if (m.requires.isNotEmpty()) " · " + tr(R.string.modules_needs_fmt, mods.names(m.requires, sep)) else ""
                    Text((if (m.core) tr(R.string.fd_core) else m.summary) + need, style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.padding(top = 2.dp))
                }
                if (!m.core) FamiliarSwitch(m.enabled, m.name, sw.busy != m.id) { v -> onFlip(m, v) }
                if (onOpen != null) androidx.compose.material3.Icon(FamiliarIcons.chev, tr(R.string.fd_open_fmt, m.name), tint = Muse.textTertiary)
            }
        }
    }
}

/** 设置 › 管理 › 功能开关 › 实验（同 web Experiments）：默认关的功能，打开前先确认（只开这一项和它需要的），关掉直接关 */
@Composable
fun ExperimentsPage(onOpen: (String) -> Unit = {}) {
    val sw = rememberModuleSwitcher()
    val mods = LocalModules.current
    val sep = tr(R.string.list_sep)
    val rows = ModuleGroups.adminRows(mods).second
    var ask by androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf<ModuleInfo?>(null) }
    Text(tr(R.string.mg_experiment_page_note), style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.padding(start = 4.dp, bottom = 10.dp))
    if (rows.isEmpty()) Text(tr(R.string.nm_loading), style = MuseType.caption.copy(color = Muse.textSecondary))
    else ModuleRows(rows, sw, onOpen) { m, v -> if (v) ask = m else sw.flip(m.id, false) }
    val a = ask ?: return
    ExperimentAskDialog(a, onYes = { val id = a.id; ask = null; sw.flip(id, true) }, onNo = { ask = null })
}

/** 打开实验项前的确认（管理 › 实验、功能详情页里的实验子功能共用） */
@Composable
internal fun ExperimentAskDialog(a: ModuleInfo, onYes: () -> Unit, onNo: () -> Unit) {
    val mods = LocalModules.current
    val sep = tr(R.string.list_sep)
    val deps = ModuleGroups.offDeps(mods, a.id).let { mods.names(it, sep) }
    androidx.compose.material3.AlertDialog(
        onDismissRequest = onNo,
        title = { Text(tr(R.string.mg_ask_title_fmt, a.name), style = MuseType.caption.copy(color = Muse.textSecondary)) },
        text = {
            Column(verticalArrangement = androidx.compose.foundation.layout.Arrangement.spacedBy(12.dp)) {
                if (a.summary.isNotBlank()) Text(a.summary, style = MuseType.cardTitle)
                if (deps.isNotEmpty()) Text(tr(R.string.mg_ask_also_fmt, deps), style = MuseType.body)
                Text(tr(R.string.mg_ask_note), style = MuseType.body)
                Text(if (deps.isNotEmpty()) tr(R.string.mg_ask_scope_deps_fmt, a.name, deps) else tr(R.string.mg_ask_scope_fmt, a.name),
                    style = MuseType.caption.copy(color = Muse.textSecondary))
            }
        },
        confirmButton = {
            Column(Modifier.fillMaxWidth(), verticalArrangement = androidx.compose.foundation.layout.Arrangement.spacedBy(8.dp)) {
                Pill(tr(R.string.mg_ask_open), onYes, Modifier.fillMaxWidth(), kind = PillKind.Primary, large = true)
                Pill(tr(R.string.mg_ask_not_now), onNo, Modifier.fillMaxWidth(), kind = PillKind.Ghost, large = true)
            }
        },
        containerColor = Muse.surface,
    )
}

/** 语音输入的自带识别模型：本机有下好或下了一半的才显示，可删除（docs/design/voice-input.md）；在 管理 › 语音输入 › 详情页 */
@Composable
internal fun VoiceModelRow() {
    if (!LocalModules.current.isOn(dev.yoli.pam.voice.VoiceInput.MODULE)) return
    val g = LocalGraph.current
    val st by dev.yoli.pam.voice.AsrModel.state.collectAsStateWithLifecycle()
    val dir = androidx.compose.runtime.remember { dev.yoli.pam.voice.AsrModel.dir(g) }
    var bytes by androidx.compose.runtime.remember { androidx.compose.runtime.mutableLongStateOf(0L) }
    androidx.compose.runtime.LaunchedEffect(st) {
        bytes = kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) { dev.yoli.pam.voice.AsrModel.onDisk(dir) }
        if (st == dev.yoli.pam.voice.AsrModel.State.Unknown && bytes > 0) dev.yoli.pam.voice.AsrModel.refresh(g)
    }
    if (bytes <= 0) return
    var ask by androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf(false) }
    val mb = dev.yoli.pam.voice.AsrModel::mb
    val total = when (val s = st) {
        is dev.yoli.pam.voice.AsrModel.State.Ready -> null
        is dev.yoli.pam.voice.AsrModel.State.Available -> s.manifest.size
        is dev.yoli.pam.voice.AsrModel.State.Downloading -> s.manifest.size
        is dev.yoli.pam.voice.AsrModel.State.Failed -> s.manifest.size
        else -> null
    }
    androidx.compose.foundation.layout.Spacer(Modifier.padding(top = 16.dp))
    MuseCard(padding = androidx.compose.foundation.layout.PaddingValues(0.dp)) {
        androidx.compose.foundation.layout.Row(Modifier.fillMaxWidth().heightIn(min = 60.dp).padding(start = 16.dp, end = 8.dp, top = 10.dp, bottom = 10.dp),
            verticalAlignment = androidx.compose.ui.Alignment.CenterVertically, horizontalArrangement = androidx.compose.foundation.layout.Arrangement.spacedBy(12.dp)) {
            Column(Modifier.weight(1f)) {
                Text(tr(R.string.vm_title), style = MuseType.body)
                val serverOnly = dev.yoli.pam.voice.AsrRoute.mode.collectAsStateWithLifecycle().value == dev.yoli.pam.voice.AsrRoute.Mode.Server
                Text(when {
                    serverOnly -> tr(R.string.vm_server_only, mb(bytes)) // 只用服务器时用不到：提示可以删掉腾空间
                    total == null -> tr(R.string.vm_desc, mb(bytes))
                    else -> tr(R.string.vm_partial, mb(bytes), mb(total))
                }, style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.padding(top = 2.dp))
            }
            androidx.compose.material3.TextButton({ ask = true }) { Text(tr(R.string.vm_delete), style = MuseType.body, color = Muse.destructive) }
        }
    }
    if (ask) androidx.compose.material3.AlertDialog(
        onDismissRequest = { ask = false },
        title = { Text(tr(R.string.vm_delete_title), style = MuseType.cardTitle) },
        text = { Text(tr(R.string.vm_delete_body, mb(total ?: bytes)), style = MuseType.body, color = Muse.textSecondary) },
        confirmButton = { androidx.compose.material3.TextButton({ ask = false; dev.yoli.pam.voice.AsrModel.delete(g); bytes = 0 }) { Text(tr(R.string.vm_delete), color = Muse.destructive) } },
        dismissButton = { androidx.compose.material3.TextButton({ ask = false }) { Text(tr(R.string.cancel), color = Muse.text) } },
        containerColor = Muse.surface,
    )
}
