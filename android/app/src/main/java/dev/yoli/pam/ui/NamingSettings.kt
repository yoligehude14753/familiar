// 称呼（Core naming.get / naming.set，proto/CONTRACT.md）：设置 › 称呼 只保留两栏「怎么称呼你 / 怎么称呼我」。
// 原来的开屏称呼引导页（25 控件问卷 / 两组多选 + 「下面哪些说的是你」/「想先把哪些事交给我」）已整体删除：
// 握手后由 [NamingSilent] 在后台静默调一次 naming.set（只带 lang + device）把「问过了」标掉，之后各端都不再拦开屏。
// 名字写进 USER.md「称呼」、IDENTITY.md「名字」，顶栏、通知跟着 identity.updated 变。
// Android 拿不到系统账户名，「怎么称呼你」默认「你」（不写称呼）。
package dev.yoli.pam.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.unit.dp
import dev.yoli.pam.L
import dev.yoli.pam.R
import dev.yoli.pam.proto.arr
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.obj
import dev.yoli.pam.net.OnboardingApi
import dev.yoli.pam.net.OnboardingState
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

/** naming.get / naming.set 用到的称呼：问过没有、当前两个名字、默认值、随机候选 */
data class Naming(
    val asked: Boolean, val userName: String, val assistantName: String,
    val defUser: String, val defAssistant: String, val sugUser: List<String>, val sugAssistant: List<String>,
) {
    companion object {
        fun of(o: JsonObject): Naming {
            val d = o.obj("defaults"); val s = o.obj("suggestions")
            fun list(k: String) = s?.arr(k)?.mapNotNull { (it as? JsonPrimitive)?.content?.takeIf(String::isNotBlank) }.orEmpty()
            return Naming(o.bool("asked") == true, o.str("user_name").orEmpty(), o.str("assistant_name")?.ifBlank { null } ?: dev.yoli.pam.IdentityCache.DEFAULT_NAME,
                d?.str("user").orEmpty(), d?.str("assistant")?.ifBlank { null } ?: dev.yoli.pam.IdentityCache.DEFAULT_NAME, list("user"), list("assistant"))
        }
    }
}

object NamingLogic {
    const val MAX = 20

    /** 下一个随机候选：不重复当前值和最近给过的，轮完再从头 */
    fun nextPick(list: List<String>, current: String, used: List<String>, rnd: kotlin.random.Random = kotlin.random.Random): String {
        val pool = list.filter { it != current && it !in used }.ifEmpty { list.filter { it != current } }
        return if (pool.isEmpty()) current else pool[rnd.nextInt(pool.size)]
    }

    /** 一行名字：去换行和尖括号，最多 20 字（Core 也会再清一遍） */
    fun clean(s: String): String = s.replace(Regex("[\\u0000-\\u001f\\u007f<>]"), "").take(MAX)

    /** 机型：厂商 + 型号；型号已经带厂商名（「Xiaomi 14」）就不重复 */
    fun deviceModel(manufacturer: String?, model: String?): String {
        val m = manufacturer.orEmpty().trim(); val d = model.orEmpty().trim()
        return when { d.isEmpty() -> m; m.isEmpty() || d.startsWith(m, ignoreCase = true) -> d; else -> "$m $d" }
    }

    /** naming.set 的 device：不用问就知道的 */
    fun device(timezone: String, locale: String, model: String): JsonObject =
        jsonOf("timezone" to timezone, "locale" to locale, "platform" to "android", "model" to model)
}

/** 这台手机的 device：时区、语言、机型（App 列表随问卷一起删了，不再上报） */
private suspend fun deviceInfo(ctx: android.content.Context): JsonObject = withContext(Dispatchers.IO) {
    NamingLogic.device(java.util.TimeZone.getDefault().id, java.util.Locale.getDefault().toLanguageTag(),
        NamingLogic.deviceModel(android.os.Build.MANUFACTURER, android.os.Build.MODEL))
}

private fun langParam() = if (L.locale().language == "en") "en" else "zh"

suspend fun loadNaming(g: dev.yoli.pam.Graph): Naming = Naming.of(g.client.request("naming.get", jsonOf("lang" to langParam())))

/** 握手后静默把「问过了」标掉（一次运行只发一次）；失败不重试也不打扰用户，下次连上 Core 还会问一遍 naming.get */
object NamingSilent {
    @Volatile private var sent = false

    /**
     * 这一趟能不能静默标「问过了」（纯逻辑，单测直接调）。
     * - 读不到 onboarding 状态（旧 Core 没这个方法 / 这次没连上）→ 照旧标，不改变旧 Core 的行为；
     * - 读到了、但**首次引导还没收尾**（completed=false）→ 不标。
     *
     * 为什么：以前握手就无条件 naming.set，`naming_asked` 在引导读状态之前就被标成 true，端上再读 onboarding 时
     * 引导已经被判成「没什么可问」而收起（wave12 真机：全新核上引导一屏不出）。
     * v2 的 3 步导览本身不问称呼（data_sources → goals → chat），但「等引导收尾再静默标」这条仍然成立：
     * 引导在读状态、在挂载门禁上判，任何一次提前写 naming_asked 都会让首启流程看到不一致的投影。
     * 所以照旧：completed 之后（或旧 Core）才补这一笔。
     */
    fun shouldMark(state: OnboardingState?): Boolean =
        state == null || state.completed

    fun maybe(g: dev.yoli.pam.Graph) {
        if (sent) return
        sent = true
        if (g.client.namingAsked == true) return // 别的端已经问过：不用发
        g.scope.launch {
            val st = runCatching { OnboardingApi(g.client).state() }.getOrNull()
            if (!shouldMark(st)) {
                dev.yoli.pam.diag.AppLog.i("guide", "首次引导还没走完：这次不静默标 naming_asked（等导览收尾再补）")
                return@launch
            }
            runCatching {
                g.client.request("naming.set", JsonObject(mapOf(
                    "lang" to JsonPrimitive(langParam()),
                    "device" to deviceInfo(g.app),
                )))
            }
        }
    }
}

@Composable
private fun NameField(label: String, value: String, fallback: String, onChange: (String) -> Unit, ime: ImeAction, onIme: () -> Unit, readOnly: Boolean, focus: FocusRequester? = null) {
    Column(Modifier.fillMaxWidth().padding(bottom = 12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text(label, style = MuseType.caption, color = Muse.textSecondary)
        OutlinedTextField(
            value = value, onValueChange = { onChange(NamingLogic.clean(it)) }, readOnly = readOnly, singleLine = true, textStyle = MuseType.body,
            placeholder = { Text(fallback, style = MuseType.body, color = Muse.textTertiary) },
            keyboardOptions = KeyboardOptions(imeAction = ime), keyboardActions = KeyboardActions(onAny = { onIme() }),
            shape = RoundedCornerShape(16.dp),
            colors = OutlinedTextFieldDefaults.colors(focusedBorderColor = Muse.accent, unfocusedBorderColor = Muse.divider),
            modifier = Modifier.fillMaxWidth().semantics { contentDescription = label }.let { m -> focus?.let { m.focusRequester(it) } ?: m },
        )
    }
}

/** 设置 › 称呼 */
@OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)
@Composable
fun NamingSettingsPage() {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val names = rememberLoader { loadNaming(g) }
    val cur = names.data
    if (cur == null) {
        val error = names.error
        if (error == null) LoadingDots() else Placeholder(error, tr(R.string.retry), names::reload)
        return
    }

    val scope = rememberCoroutineScope()
    val youDefault = cur.defUser.ifBlank { tr(R.string.nm_you_ph) }
    var user by remember(cur) { mutableStateOf(cur.userName) }
    var me by remember(cur) { mutableStateOf(if (cur.assistantName != cur.defAssistant) cur.assistantName else "") }
    var busy by remember { mutableStateOf(false) }
    var usedU by remember { mutableStateOf(listOf<String>()) }
    var usedM by remember { mutableStateOf(listOf<String>()) }
    val second = remember { FocusRequester() }
    val userVal = user.trim().ifEmpty { cur.defUser }
    val meVal = me.trim().ifEmpty { cur.defAssistant }
    val changed = userVal != (cur.userName.ifBlank { cur.defUser }) || meVal != cur.assistantName.ifBlank { cur.defAssistant }

    fun save() {
        if (busy || !changed) return
        busy = true
        scope.launch {
            runCatching { g.client.request("naming.set", jsonOf("lang" to langParam(), "user_name" to userVal, "assistant_name" to (if (meVal == cur.defAssistant) "" else meVal))) }
                .onSuccess { names.data = Naming.of(it); snack.show(tr(R.string.nm_saved)) }
                .onFailure { snack.show(userMessage(it)) }
            busy = false
        }
    }

    NameField(tr(R.string.nm_you_q), user, youDefault, { user = it }, ImeAction.Next, { second.requestFocus() }, busy)
    NameField(tr(R.string.nm_me_q), me, cur.defAssistant, { me = it }, ImeAction.Done, { save() }, busy, second)
    FlowRow(Modifier.fillMaxWidth(), itemVerticalAlignment = Alignment.CenterVertically) {
        TextButton({
            val u = NamingLogic.nextPick(cur.sugUser, userVal, usedU); val m = NamingLogic.nextPick(cur.sugAssistant, meVal, usedM)
            usedU = (usedU + u).takeLast(maxOf(1, cur.sugUser.size - 1)); usedM = (usedM + m).takeLast(maxOf(1, cur.sugAssistant.size - 1))
            if (u.isNotEmpty()) user = u
            if (m.isNotEmpty()) me = m
        }, enabled = !busy && (cur.sugUser.isNotEmpty() || cur.sugAssistant.isNotEmpty())) { Text(tr(R.string.nm_random_names)) }
        TextButton({ user = ""; me = "" }, enabled = !busy && (user.isNotEmpty() || me.isNotEmpty())) { Text(tr(R.string.nm_reset)) }
    }
    if (changed) Text(
        if (userVal.isNotEmpty()) tr(R.string.nm_preview_fmt, userVal, meVal) else tr(R.string.nm_preview_noname_fmt, meVal),
        style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.fillMaxWidth().padding(bottom = 8.dp),
    )
    Spacer(Modifier.height(12.dp))
    Column(Modifier.fillMaxWidth().widthIn(max = 560.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Pill(tr(R.string.nm_save), { save() }, Modifier.fillMaxWidth(), kind = PillKind.Primary, enabled = !busy && changed, large = true)
    }
}

/** 设置根页那一行的说明：我叫你「…」，你叫我「…」 */
fun namingSummary(d: Naming?): String = when {
    d == null -> ""
    d.userName.isNotBlank() -> tr(R.string.nm_summary_fmt, d.userName, d.assistantName)
    else -> tr(R.string.nm_summary_noname_fmt, d.assistantName)
}
