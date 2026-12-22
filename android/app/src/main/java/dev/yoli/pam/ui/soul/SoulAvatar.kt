// mili 的主头像。live 跟随当前会话，静态头像也显示今天的穿搭。
// SoulMotion 选择动作，MiliSheet 按素材帧时长播放。触摸由小窝或外层面板处理。
// 只对在线、可见的会话接收一次性反馈，静态档仍按去抖和过期时间更新状态。
package dev.yoli.pam.ui.soul

import android.os.SystemClock
import android.view.HapticFeedbackConstants
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.Crossfade
import androidx.compose.animation.core.CubicBezierEasing
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.scaleIn
import androidx.compose.animation.scaleOut
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.boundsInWindow
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.compose.currentStateAsState
import dev.yoli.pam.ui.LocalGraph
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/** 宿主接管触摸（小窝）：坐标是头像框里的 0–1（左上是 0,0）；up() 返回 true 表示这次算轻点，头像照常播点击反应、调 onTap */
interface SoulTouch { fun down(x: Float, y: Float); fun move(x: Float, y: Float); fun up(): Boolean }

private class Gesture(val name: String)

/** 只在状态即将变化时唤醒一次。即使当前图集暂停或静止，输入和任务状态也能按时结束。 */
@Composable
private fun currentView(slot: Slot?, typingUntil: Long, pol: SoulPolicy, visible: Boolean): SoulView {
    var now by remember(slot, typingUntil, pol, visible) { mutableLongStateOf(System.currentTimeMillis()) }
    val view = SoulReducer.display(slot, now, pol)
    val typing = typingUntil > now
    val until = if (typing && typingUntil != Long.MAX_VALUE) typingUntil - now else Long.MAX_VALUE
    val wake = minOf(until, view.leftMs.takeIf { it > 0 } ?: Long.MAX_VALUE)
    LaunchedEffect(slot, typingUntil, pol, now, visible) {
        if (visible && wake < Long.MAX_VALUE) {
            delay(wake)
            now = System.currentTimeMillis()
        }
    }
    return if (view.mood == "idle" && typing) view.copy(mood = "listening") else view
}

/** 所有画形象的地方的唯一入口 */
@Composable
fun SoulAvatar(size: Int, live: Boolean = false, sessionId: String? = null, onTap: (() -> Unit)? = null, modifier: Modifier = Modifier, still: Boolean = false,
    cue: String? = null, face: String? = null, lift: Offset = Offset.Zero, touch: SoulTouch? = null) {
    val ctx = LocalContext.current
    val g = LocalGraph.current
    LaunchedEffect(g, live) {
        SoulStore.loadBundled(ctx)
        if (live) SoulStore.bind(g.client, g.scope, ctx)
    }
    val pv by SoulStore.policyVer.collectAsStateWithLifecycle()
    val pol = remember(pv) { SoulStore.policy }
    val snap = if (live) SoulStore.state.collectAsStateWithLifecycle().value else null
    val outfit = rememberWardrobe().outfit
    val lifecycle by LocalLifecycleOwner.current.lifecycle.currentStateAsState()
    var inView by remember { mutableStateOf(true) }
    val visible = inView && lifecycle.isAtLeast(Lifecycle.State.STARTED)
    val offline = still || snap?.unavailable == true
    val active = live && !offline && size >= 24
    val tier = if (active && visible) playbackTier(pol) else Tier.Static
    val compact = size < pol.d("playback.compact_below", 56.0)
    val sid = SoulStore.norm(sessionId)
    val interactive = active && visible && snap?.online == true
    val view = if (active && snap?.online == true) currentView(snap.slots[sid], snap.typing[sid] ?: 0, pol, visible)
        else SoulView("idle", 0.5, null, 0)

    // 手势、气泡和对应定时器都随会话、可见状态和连接一起失效。
    var gesture by remember(interactive, sid) { mutableStateOf<Gesture?>(null) }
    val showBubble = interactive && size >= pol.d("bubble.min_avatar", 24.0)
    var bubble by remember(showBubble, sid, pol) { mutableStateOf<String?>(null) }
    var bubbleOn by remember(showBubble, sid, pol) { mutableStateOf(false) }
    LaunchedEffect(interactive, sid, pol, showBubble) {
        if (!interactive) return@LaunchedEffect
        var job: Job? = null
        SoulStore.cues.collect { c ->
            if (c.sid != sid) return@collect
            if (c.action != null && c.action !in pol.strs("action.loops")) gesture = Gesture(c.action)
            if (c.emoji != null && showBubble) {
                job?.cancel()
                job = launch {
                    delay(pol.d("bubble.debounce_ms", 700.0).toLong())
                    bubble = c.emoji
                    bubbleOn = true
                    delay(SoulReducer.bubbleHold(pol, c.ttlMs))
                    bubbleOn = false
                }
            }
        }
    }
    LaunchedEffect(gesture, pol) {
        val action = gesture ?: return@LaunchedEffect
        delay(pol.d("action.ms.${action.name}", 900.0).toLong())
        gesture = null
    }
    val motion = remember(pol, view.mood, view.loop, face, cue, gesture, offline) {
        SoulMotion.resolve(pol, SoulStore.bundled ?: pol, view.mood, face, cue, gesture?.name, view.loop, offline)
    }
    val localView = LocalView.current
    var lastHaptic by remember { mutableLongStateOf(0L) }
    val react by rememberUpdatedState<() -> Unit> {
        if (interactive) {
            gesture = Gesture(SoulMotion.tapGesture(view.mood, view.loop))
            val time = SystemClock.uptimeMillis()
            if (time - lastHaptic >= pol.d("tap.haptic_min_gap_ms", 150.0)) {
                lastHaptic = time
                localView.performHapticFeedback(HapticFeedbackConstants.CLOCK_TICK)
            }
        }
        onTap?.invoke()
    }
    val visibility = if (active) Modifier.onGloballyPositioned { inView = !it.boundsInWindow().isEmpty } else Modifier
    Box(modifier.size(size.dp).then(visibility).alpha(if (offline) pol.f("events.offline_alpha", 0.6f).coerceIn(0f, 1f) else 1f)
        .clearAndSetSemantics {}
        .then(if (live || onTap != null) Modifier.pointerInput(touch) {
            if (touch == null) detectTapGestures { react() }
            else awaitEachGesture {
                val w = this.size.width.toFloat().coerceAtLeast(1f); val h = this.size.height.toFloat().coerceAtLeast(1f)
                val d = awaitFirstDown()
                d.consume()
                touch.down(d.position.x / w, d.position.y / h)
                while (true) {
                    val ch = awaitPointerEvent().changes.firstOrNull() ?: break
                    if (!ch.pressed) break
                    touch.move(ch.position.x / w, ch.position.y / h)
                    ch.consume()
                }
                if (touch.up()) react()
            }
        } else Modifier)) {
        Box(Modifier.fillMaxSize().graphicsLayer {
            translationX = lift.x * this.size.width
            translationY = lift.y * this.size.height
        }) {
            MiliSheet(size, outfit, motion, compact, tier, visible)
        }
        if (showBubble) {
            val d = maxOf(pol.d("bubble.min_px", 16.0), size * pol.d("bubble.size_ratio", 0.42))
            val c = pol.nums("bubble.center", listOf(82.0, 18.0))
            val ease = CubicBezierEasing(.34f, 1.56f, .64f, 1f)
            val stat = tier == Tier.Static
            AnimatedVisibility(bubbleOn,
                modifier = Modifier.align(Alignment.TopStart).offset((size * c[0] / 100 - d / 2).dp, (size * c[1] / 100 - d / 2).dp),
                enter = if (stat) fadeIn(tween(0)) else scaleIn(tween(pol.d("bubble.in_ms", 220.0).toInt(), easing = ease), initialScale = 0.6f) + fadeIn(tween(pol.d("bubble.in_ms", 220.0).toInt())),
                exit = if (stat) fadeOut(tween(0)) else scaleOut(tween(pol.d("bubble.out_ms", 160.0).toInt()), targetScale = 0.8f) + fadeOut(tween(pol.d("bubble.out_ms", 160.0).toInt()))) {
                val bg = remember(pol) {
                    runCatching { Color(android.graphics.Color.parseColor(pol.s("bubble.bg_light", "#FFFFFF"))) }.getOrDefault(Color.White)
                }
                Box(Modifier.size(d.dp)) {
                    // 左下小尖角朝向头顶（5.8），画在圆底下面
                    Box(Modifier.align(Alignment.BottomStart).offset((d * 0.08).dp, (-d * 0.04).dp).size((d * 0.28).dp).rotate(45f)
                        .shadow(2.dp, RoundedCornerShape(2.dp)).background(bg, RoundedCornerShape(2.dp)))
                    Box(Modifier.fillMaxSize().shadow(3.dp, CircleShape).background(bg, CircleShape), contentAlignment = Alignment.Center) {
                        // 新 emoji 到了：交叉淡入 bubble.swap_ms，不重复入场
                        Crossfade(bubble ?: "", animationSpec = tween(if (stat) 0 else pol.d("bubble.swap_ms", 120.0).toInt()), label = "soul-bubble") { e ->
                            Text(e, fontSize = maxOf(pol.d("bubble.min_font", 11.0), d * pol.d("bubble.font_ratio", 0.62)).sp)
                        }
                    }
                }
            }
        }
    }
}
