// 心情徽标（B:react-ui RU-E4 RU-E5 RU-E6）：挂在气泡右下角往下 20dp
// interactive=true：Familiar 气泡上我点的，点了撤销；false：用户气泡上 Familiar 回的，只读（TalkBack 读「Familiar 的心情：…」）
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.slideOutVertically
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.launch
import kotlin.math.cos
import kotlin.math.sin

@Composable
fun ReactionBadge(emoji: String, interactive: Boolean, live: Long, modifier: Modifier = Modifier, tone: String? = null, onRemove: () -> Unit = {}) {
    val reduce = LocalReduceMotion.current
    val name = assistantName()
    // 落地动画只在实时到达（1.5 秒内）时播一次；加载历史、减弱动效不播
    val fresh = remember(live) { live > 0 && System.currentTimeMillis() - live < 1500 && !reduce }
    // 进场 150ms（MuseDuration.fast）：opacity 0→1、scale 0.5→1、y −4→0；接着落地 1→1.25→1（300ms）。与 web .react-badge.pop 同（RU-E6）
    val scale = remember(live) { Animatable(if (fresh) 0.5f else 1f) }
    val enter = remember(live) { Animatable(if (fresh) 0f else 1f) }
    val burst = remember(live) { Animatable(0f) }
    LaunchedEffect(live) {
        if (!fresh) return@LaunchedEffect
        launch { enter.animateTo(1f, tween(MuseDuration.fast)) }
        scale.animateTo(1f, tween(MuseDuration.fast)); scale.animateTo(1.25f, tween(MuseDuration.fast)); scale.animateTo(1f, tween(MuseDuration.fast))
    }
    LaunchedEffect(live) { if (fresh) { kotlinx.coroutines.delay(MuseDuration.fast.toLong()); burst.animateTo(1f, tween(MuseDuration.slow)) } }
    val desc = if (interactive) tr(R.string.remove_reaction, emoji) else tr(R.string.assistant_reaction, name, emoji)
    val toneColor = when (Reactions.burstColor(tone)) { 0 -> Color(0xFFF0446A); 1 -> Color(0xFFF5B301); 2 -> Color(0xFF3B9CFF); else -> Muse.accent }
    Box(
        modifier.graphicsLayer { scaleX = scale.value; scaleY = scale.value; alpha = enter.value; translationY = (enter.value - 1f) * 4.dp.toPx() }
            .height(28.dp).defaultMinSize(minWidth = 38.dp)
            .background(Muse.agentBubble, CircleShape).border(2.dp, Muse.bg, CircleShape)
            .then(if (interactive) Modifier.clickable(onClickLabel = desc, onClick = onRemove) else Modifier)
            .semantics { contentDescription = desc; if (!interactive) role = Role.Image }
            .padding(horizontal = 8.5.dp),
        contentAlignment = Alignment.Center,
    ) {
        if (fresh && burst.value < 1f) Canvas(Modifier.matchParentSize()) {
            val r = (size.minDimension / 2) + 22.dp.toPx() * burst.value
            for (i in 0 until 6) {
                val a = Math.toRadians(i * 60.0 - 90)
                drawCircle(toneColor.copy(alpha = 1f - burst.value), 2.5.dp.toPx(), center + Offset((cos(a) * r).toFloat(), (sin(a) * r).toFloat()))
            }
        }
        // 换 emoji：旧的往上退、新的从下进（MuseDuration.fast）
        AnimatedContent(emoji, transitionSpec = {
            if (reduce) fadeIn(tween(0)) togetherWith fadeOut(tween(0))
            else (slideInVertically(tween(MuseDuration.fast)) { it / 2 } + fadeIn(tween(MuseDuration.fast))) togetherWith (slideOutVertically(tween(MuseDuration.fast)) { -it / 2 } + fadeOut(tween(MuseDuration.fast)))
        }, label = "rb") { e -> Text(e, fontSize = 16.sp) }
    }
}
