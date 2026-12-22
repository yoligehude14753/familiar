// 助手面板里的小窝由 pupu_avatar 模块控制。蛋壳衣橱在小窝关闭时也可用。
// Den.kt 负责手势判定，SoulAvatar 播放对应的动作。这里展示对话气泡和熟悉度。
// 熟悉度只存在本机，保留已有设备的 SharedPreferences 键。
package dev.yoli.pam.ui.den

import android.content.Context
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.animateOffsetAsState
import androidx.compose.animation.core.snap
import androidx.compose.animation.core.spring
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.scaleIn
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableDoubleStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.onClick
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.tr
import dev.yoli.pam.ui.LocalReduceMotion
import dev.yoli.pam.ui.ModuleStore
import dev.yoli.pam.ui.Muse
import dev.yoli.pam.ui.MuseType
import dev.yoli.pam.ui.assistantName
import dev.yoli.pam.ui.soul.SoulAvatar
import dev.yoli.pam.ui.soul.SoulTouch
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

internal class PrefsBond(ctx: Context) : Bond {
    private val sp = ctx.getSharedPreferences("pupu", Context.MODE_PRIVATE)
    private var cur = 0.0   // 摸头时每个触点都改值：先改内存，手指抬起（flush）才落盘；没改动时仍直接读 SharedPreferences（小窝页另有一个实例在读）
    private var dirty = false
    override var v: Double
        get() = if (dirty) cur else sp.getFloat("bond", 0.15f).toDouble()
        set(x) { if (x != v) { cur = x; dirty = true } }
    override fun flush() { if (dirty) { dirty = false; sp.edit().putFloat("bond", cur.toFloat()).apply() } }
}

/** 小窝开没开：只看功能模块表里这一项确实开着。
 *  表还不知道、旧 Core 的表里没有这一项都当关着（这个模块默认关；Modules.isOn 对不认识的 id 当开着，这里不能用）。
 *  直接收 ModuleStore（不经 LocalModules），没套 MainActivity 的地方也对 */
@Composable
fun denOn(): Boolean = denOn(ModuleStore.state.collectAsState().value)
fun denOn(mods: dev.yoli.pam.ui.Modules): Boolean = mods.known && mods.table["pupu_avatar"]?.enabled == true

/** 小窝里的头像：和顶栏那个同一套 mood，另外能摸头、点脸蛋、连点、拎起；互动时临时换表情、冒一句话 */
@Composable
fun DenAvatar(size: Int = 128, cue: String? = null, soulSession: String? = null) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var out by remember { mutableStateOf(DenOut()) }
    val den = remember {
        val r = ctx.resources
        // 台词每次现取：跟着渠道语言走
        val lines = {
            mapOf("tap" to R.array.mili_say_tap, "tapShy" to R.array.mili_say_tap_shy, "tickle" to R.array.mili_say_tickle, "pet" to R.array.mili_say_pet,
                "dizzy" to R.array.mili_say_dizzy, "lifted" to R.array.mili_say_lifted, "land" to R.array.mili_say_land).mapValues { (_, id) -> r.getStringArray(id).toList() } + ("heart" to listOf("♥"))
        }
        Den(PrefsBond(ctx), lines, setTimer = { ms, f -> scope.launch { delay(ms); f() } }, clearTimer = { (it as? Job)?.cancel() }) { out = it }
    }
    DisposableEffect(den) { onDispose { den.dispose() } }
    val touch = remember(den) {
        object : SoulTouch {
            override fun down(x: Float, y: Float) = den.pointerDown(x.toDouble(), y.toDouble())
            override fun move(x: Float, y: Float) = den.pointerMove(x.toDouble(), y.toDouble())
            override fun up(): Boolean = den.pointerUp() == Gesture.Tap
        }
    }
    val reduced = LocalReduceMotion.current
    val lifted = out.liftX != 0f || out.liftY != 0f
    // 拎着时跟手，放下时弹回原位
    val lift by animateOffsetAsState(Offset(out.liftX, out.liftY), if (lifted || reduced) snap<Offset>() else spring<Offset>(dampingRatio = 0.55f, stiffness = 380f), label = "den-lift")
    var bubble by remember { mutableStateOf(false) }
    LaunchedEffect(out.lineN) { if (out.lineN > 0) { bubble = true; delay(1400); bubble = false } }
    val name = assistantName()
    Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.TopCenter) {
        Box(Modifier.size(size.dp).semantics {
            contentDescription = name
            role = Role.Button
            onClick { den.pointerDown(0.5, 0.5); den.pointerUp(); true }
        }) {
            SoulAvatar(size, live = true, sessionId = soulSession, cue = cue, face = out.face, lift = lift, touch = touch)
        }
        AnimatedVisibility(bubble, modifier = Modifier.offset(y = (-36).dp).padding(horizontal = if (size < 128) 4.dp else 48.dp),
            enter = if (reduced) fadeIn(snap()) else scaleIn(initialScale = 0.92f) + fadeIn(),
            exit = if (reduced) fadeOut(snap()) else fadeOut()) {
            val shape = RoundedCornerShape(12.dp)
            Text(out.line.orEmpty(), style = MuseType.list, maxLines = 1, overflow = TextOverflow.Ellipsis,
                modifier = Modifier.shadow(2.dp, shape).background(Muse.elevated, shape).padding(horizontal = 12.dp, vertical = 4.dp)
                    .semantics { liveRegion = LiveRegionMode.Polite })
        }
    }
}

@Composable
fun MiliDen() {
    val ctx = LocalContext.current
    val bond = remember { PrefsBond(ctx) }
    var b by remember { mutableDoubleStateOf(bond.v) }
    LaunchedEffect(Unit) { while (true) { b = bond.v; delay(800) } }
    val level = tr(when (Den.bondLevel(b)) { "new" -> R.string.mili_bond_new; "friend" -> R.string.mili_bond_mid; else -> R.string.mili_bond_close })
    Column(Modifier.widthIn(max = 200.dp).fillMaxWidth().padding(top = 12.dp), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Text("${tr(R.string.mili_bond)} · $level", style = MuseType.caption, textAlign = TextAlign.Center)
        Box(Modifier.fillMaxWidth().height(6.dp).background(Muse.divider, RoundedCornerShape(3.dp))) {
            Box(Modifier.fillMaxWidth(b.toFloat().coerceIn(0.02f, 1f)).fillMaxHeight().background(Muse.honey, RoundedCornerShape(3.dp)))
        }
    }
}
