// 交互基础件：全局 Snackbar（LocalSnack）、按压反馈、骨架屏、统一空状态 / 错误态。
// 动效都经 LocalReduceMotion：系统关闭动画时直接显示终态。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.interaction.InteractionSource
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.SnackbarDuration
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.SnackbarResult
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.composed
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

/** 全 App 一个 Snackbar 出口；show 立即返回，onAction 在用户点按钮时回调，onTimeout 在没点就消失时回调。 */
class Snack(val host: SnackbarHostState, private val scope: CoroutineScope) {
    fun show(text: String, action: String? = null, long: Boolean = false, onTimeout: () -> Unit = {}, onAction: () -> Unit = {}) {
        scope.launch {
            host.currentSnackbarData?.dismiss()
            val r = host.showSnackbar(text, action, withDismissAction = action == null && long,
                duration = if (long || action != null) SnackbarDuration.Long else SnackbarDuration.Short)
            if (r == SnackbarResult.ActionPerformed) onAction() else onTimeout()
        }
    }
}

val LocalSnack = staticCompositionLocalOf<Snack> { error("no snack host") }

/**
 * 给主框架之外的整屏页面（首次打开分流页等）提供 [LocalSnack] 并在底部画出提示条。
 * 这些页面里会复用设置页的子页（如「我更想自己在服务器上运行」），那些子页读 LocalSnack.current；
 * 没有提供者会闪退「no snack host」，所以主框架之外的每个整屏入口都要包这一层。
 */
@Composable
fun ProvideSnack(modifier: Modifier = Modifier, content: @Composable () -> Unit) {
    val host = remember { SnackbarHostState() }
    val scope = androidx.compose.runtime.rememberCoroutineScope()
    val snack = remember { Snack(host, scope) }
    Box(modifier) {
        androidx.compose.runtime.CompositionLocalProvider(LocalSnack provides snack) { content() }
        androidx.compose.material3.SnackbarHost(host, Modifier.align(Alignment.BottomCenter).navigationBarsPadding().imePadding()) { d ->
            androidx.compose.material3.Snackbar(d, shape = RoundedCornerShape(16.dp), containerColor = Muse.text, contentColor = Muse.bg, actionColor = Muse.accentSoft)
        }
    }
}

/** 沿用卡片调用方的按压强度参数，仅改变透明度，不改变位置和大小。 */
fun Modifier.pressScale(source: InteractionSource, to: Float = 0.92f, ms: Int = MuseDuration.fast): Modifier = composed {
    val pressed by source.collectIsPressedAsState()
    val opacity by animateFloatAsState(if (pressed) to else 1f, motion(ms), label = "press")
    graphicsLayer { alpha = opacity }
}

/** 列表由导航容器统一切换，卡片挂载时立即可见。 */
@Suppress("UNUSED_PARAMETER")
fun Modifier.appear(index: Int = 0): Modifier = this

/** 骨架条：呼吸式明暗。 */
@Composable
fun SkeletonBar(width: Float = 1f, height: Dp = 14.dp, modifier: Modifier = Modifier) {
    val reduce = LocalReduceMotion.current
    val alpha = if (reduce) 0.7f else {
        val tr = rememberInfiniteTransition(label = "sk")
        tr.animateFloat(0.45f, 1f, infiniteRepeatable(tween(800), RepeatMode.Reverse), label = "ska").value
    }
    Box(modifier.fillMaxWidth(width).height(height).graphicsLayer { this.alpha = alpha }.clip(RoundedCornerShape(6.dp)).background(Muse.skeleton))
}

/** 卡片骨架：n 张占位卡（动态生成中、首屏加载时用）。 */
@Composable
fun SkeletonCards(n: Int = 3, label: String = tr(R.string.loading)) {
    Column(Modifier.semantics { liveRegion = LiveRegionMode.Polite; contentDescription = label }) {
        repeat(n) {
            MuseCard(Modifier.padding(horizontal = 16.dp, vertical = 8.dp)) {
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) { SkeletonBar(0.18f, 18.dp); SkeletonBar(0.22f, 18.dp) }
                SkeletonBar(0.8f, 18.dp, Modifier.padding(top = 12.dp))
                SkeletonBar(1f, modifier = Modifier.padding(top = 10.dp))
                SkeletonBar(0.92f, modifier = Modifier.padding(top = 6.dp))
                SkeletonBar(0.6f, modifier = Modifier.padding(top = 6.dp))
            }
        }
    }
}

/** 分区空态：可选图标与标题同一行，说明使用次级正文。 */
@Composable
fun EmptyState(icon: ImageVector? = null, title: String, body: String? = null, inset: Dp = 20.dp, actions: @Composable () -> Unit = {}) {
    // inset：左右边距；父容器已有页边距（如 LazyColumn contentPadding）时传 0.dp
    Column(
        Modifier.fillMaxWidth().padding(horizontal = inset, vertical = 16.dp),
        horizontalAlignment = Alignment.Start, verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (icon != null) androidx.compose.material3.Icon(icon, null, Modifier.size(20.dp), tint = Muse.textSecondary)
            Text(title, style = MuseType.cardTitle, modifier = Modifier.semantics { heading() })
        }
        if (!body.isNullOrBlank() && body != title) Text(body, style = MuseType.bodyCompact, color = Muse.textSecondary)
        Column(Modifier.padding(top = 4.dp), horizontalAlignment = Alignment.Start, verticalArrangement = Arrangement.spacedBy(8.dp)) { actions() }
    }
}

/** 统一错误态（整页「没加载出来」）：居中 PageState(LoadFailed)；message 是用户文案（不传 Core 原文，用 userMessage(e)），空时用通用一句。
 *  调用方要放在有剩余高度的容器里（Column 里 weight(1f)、LazyColumn 里 fillParentMaxSize），否则只是水平居中。 */
@Composable
fun ErrorState(message: String, onRetry: () -> Unit) {
    PageState(PageKind.LoadFailed, body = message.ifBlank { null }, onAction = onRetry)
}

/** 整页 / 整个内容区状态的种类（三端统一规范，用户 11-03：一律水平垂直居中）。分区内、列表内的小空态仍用 EmptyState / Placeholder 居左。 */
enum class PageKind { Connecting, Unreachable, Offline, LoadFailed, Info }

/**
 * 整页状态（连接中 / 连不上 / 离线 / 页面加载失败 / 其他说明如已删除、已关闭）：填满父区域居中，内容列最宽 320、文字居中。
 * 形象 72（连接中 idle 循环 + 下方三点脉冲；其余停 idle 静帧、半透明）→ 16 → 标题 cardTitle → 4 → 说明 body 次要色 → 16 → 按钮（Secondary）。
 * title / body / action 不传时按 kind 取规范文案；Connecting、Offline 没有按钮，Unreachable 只有传了 onAction 才有「立即重试」。
 * 首帧直接展示，状态变化时仅做原地渐变。
 * 读屏：连接中 / 说明 polite，失败类 assertive（= role alert）；形象不进读屏。extra 放在说明和按钮之间（如确认码）。
 */
@Composable
fun PageState(
    kind: PageKind,
    title: String? = null,
    body: String? = null,
    action: String? = null,
    onAction: (() -> Unit)? = null,
    modifier: Modifier = Modifier,
    enter: Boolean = true,
    actionKind: PillKind = PillKind.Secondary,
    actionEnabled: Boolean = true,
    extra: (@Composable () -> Unit)? = null,
) {
    val c = PageContent(
        kind,
        title ?: when (kind) {
            PageKind.Connecting -> tr(R.string.connecting)
            PageKind.Unreachable -> tr(R.string.cb_unreachable)
            PageKind.Offline -> tr(R.string.cb_offline)
            PageKind.LoadFailed -> tr(R.string.load_failed)
            PageKind.Info -> ""
        },
        body ?: if (kind == PageKind.LoadFailed) tr(R.string.err_generic) else null,
        if (onAction == null || kind == PageKind.Connecting || kind == PageKind.Offline) null else action ?: when (kind) {
            PageKind.Unreachable -> tr(R.string.cb_retry_now)
            else -> tr(R.string.ap_retry)
        },
    )
    val act by androidx.compose.runtime.rememberUpdatedState(onAction)
    val alert = kind == PageKind.Unreachable || kind == PageKind.Offline || kind == PageKind.LoadFailed
    Box(
        modifier.fillMaxSize()
            .semantics { liveRegion = if (alert) LiveRegionMode.Assertive else LiveRegionMode.Polite },
        contentAlignment = Alignment.Center,
    ) {
        val reduce = LocalReduceMotion.current
        androidx.compose.animation.Crossfade(c, animationSpec = if (reduce || !enter) androidx.compose.animation.core.snap() else tween(MuseDuration.standard), label = "page-state") { s ->
            Column(Modifier.widthIn(max = 320.dp).padding(horizontal = 24.dp, vertical = 24.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                // 连接中：idle 正常循环；其余停 idle 静帧（offline_alpha）
                dev.yoli.pam.ui.soul.SoulAvatar(72, live = s.kind == PageKind.Connecting, still = s.kind != PageKind.Connecting)
                if (s.kind == PageKind.Connecting) { Spacer(Modifier.height(12.dp)); PulseDots() }
                Spacer(Modifier.height(16.dp))
                if (s.title.isNotEmpty()) CenteredText(s.title, MuseType.cardTitle, Muse.text, Modifier.semantics { heading() })
                if (!s.body.isNullOrBlank() && s.body != s.title) { Spacer(Modifier.height(4.dp)); CenteredText(s.body, MuseType.bodyCompact, Muse.textSecondary) }
                if (extra != null) extra()
                if (s.action != null) {
                    Spacer(Modifier.height(16.dp))
                    Pill(s.action, { act?.invoke() }, Modifier.widthIn(min = 96.dp), kind = actionKind, enabled = actionEnabled)
                }
            }
        }
    }
}

/**
 * 居中多行文字：一行放不下时在最靠中间的句读（，。, . ）后换行，不让最后一行只剩一两个字（「…自动重新连 / 接。」），也不把词拆开。
 * 第一帧按原文排版量出行数，超过一行才换成断好的文字。读屏读原文。
 */
@Composable
private fun CenteredText(text: String, style: androidx.compose.ui.text.TextStyle, color: androidx.compose.ui.graphics.Color, modifier: Modifier = Modifier) {
    var split by remember(text) { mutableStateOf(false) }
    val shown = if (split) splitAtMiddlePunct(text) ?: text else text
    Text(shown, style = style, color = color, textAlign = TextAlign.Center,
        modifier = modifier.semantics { contentDescription = text },
        onTextLayout = { if (!split && it.lineCount > 1 && splitAtMiddlePunct(text) != null) split = true })
}

/** 在最靠中间、且不在末尾的句读后插入换行；没有可用的句读返回 null。 */
internal fun splitAtMiddlePunct(text: String): String? {
    val cuts = text.indices.filter { i ->
        val c = text[i]
        i < text.length - 1 && (c == '，' || c == '。' || c == '；' || ((c == ',' || c == '.') && text[i + 1] == ' '))
    }
    val mid = text.length / 2.0
    val at = cuts.minByOrNull { kotlin.math.abs(it + 1 - mid) } ?: return null
    return text.substring(0, at + 1) + "\n" + text.substring(at + 1).trimStart()
}

private data class PageContent(val kind: PageKind, val title: String, val body: String?, val action: String?)

/** 连接中三点脉冲（照 Muse hatch-dot-pulse）：3 个 6dp 圆点，周期 1.2s，依次错开 150ms，opacity .3→1→.3；减弱动态时静态点。 */
@Composable
fun PulseDots(modifier: Modifier = Modifier) {
    val reduce = LocalReduceMotion.current
    val p = if (reduce) null else rememberInfiniteTransition(label = "dots")
        .animateFloat(0f, 1200f, infiniteRepeatable(tween(1200, easing = androidx.compose.animation.core.LinearEasing)), label = "dots-t")
    Row(modifier.clearAndSetSemantics {}, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        repeat(3) { i ->
            Box(Modifier.size(6.dp).graphicsLayer {
                alpha = p?.let { t ->
                    val ph = (((t.value - i * 150f) % 1200f) + 1200f) % 1200f / 1200f
                    .3f + .7f * (1f - kotlin.math.abs(ph * 2f - 1f))
                } ?: .6f
            }.clip(CircleShape).background(Muse.textTertiary))
        }
    }
}

/** 行内加载（同 web ui.tsx Loading 的三点）：列表、弹窗、分页尾部用；按钮内或有进度的场景仍可用转圈。读屏读 label。 */
@Composable
fun LoadingDots(modifier: Modifier = Modifier, label: String = tr(R.string.loading), alignment: Alignment = Alignment.CenterStart) {
    Box(
        modifier.fillMaxWidth().semantics { liveRegion = LiveRegionMode.Polite; contentDescription = label },
        contentAlignment = alignment,
    ) { PulseDots() }
}

/** 二级页头先测量返回和右侧操作，长标题只占剩余空间。 */
@Composable
fun SubHead(title: String, onBack: () -> Unit, right: (@Composable () -> Unit)? = null) {
    Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 8.dp).heightIn(min = 48.dp),
        verticalAlignment = Alignment.CenterVertically) {
        RoundButton(FamiliarIcons.back, tr(R.string.back), Modifier, onBack)
        Text(title, style = MuseType.groupTitle, maxLines = 1, overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f).padding(horizontal = 8.dp).semantics { heading() })
        if (right != null) Box { right() }
    }
}

/**
 * 超椭圆圆角（chat-messages E04，对齐 web `.bubble` / `.sq` 的 `corner-shape: squircle`）：每个角是 |x|^4 + |y|^4 = 1 的四分之一，
 * 角区边长 = 名义圆角 × 1.6（同 web `border-radius: calc(var(--R) * 1.6)`），视觉圆度接近同名义值的圆弧、但过渡没有折点。
 * 四个角各自给值（分组角帽 22 / 6 照样能用）；start / end 随布局方向镜像，同 RoundedCornerShape。角区超过短边一半时按比例缩小。
 */
class SquircleShape(
    private val topStart: Dp, private val topEnd: Dp = topStart,
    private val bottomEnd: Dp = topStart, private val bottomStart: Dp = topStart,
) : androidx.compose.ui.graphics.Shape {
    override fun createOutline(size: androidx.compose.ui.geometry.Size, layoutDirection: androidx.compose.ui.unit.LayoutDirection, density: androidx.compose.ui.unit.Density): androidx.compose.ui.graphics.Outline {
        val ltr = layoutDirection == androidx.compose.ui.unit.LayoutDirection.Ltr
        fun px(d: Dp) = with(density) { d.toPx() } * SQUIRCLE_SCALE
        var tl = px(if (ltr) topStart else topEnd); var tr = px(if (ltr) topEnd else topStart)
        var br = px(if (ltr) bottomEnd else bottomStart); var bl = px(if (ltr) bottomStart else bottomEnd)
        val k = minOf(1f, size.width / maxOf(tl + tr, bl + br, 1e-3f), size.height / maxOf(tl + bl, tr + br, 1e-3f))
        tl *= k; tr *= k; br *= k; bl *= k
        val w = size.width; val h = size.height
        val p = androidx.compose.ui.graphics.Path()
        // 角：中心 (cx, cy)，从一条边上的切点走到另一条边上的切点；(sx, sy) 是离开中心的方向
        fun corner(r: Float, cx: Float, cy: Float, sx: Float, sy: Float, fromVertical: Boolean) {
            for (i in 0..SQUIRCLE_STEPS) {
                val t = (i.toFloat() / SQUIRCLE_STEPS) * (Math.PI.toFloat() / 2)
                val a = if (fromVertical) t else Math.PI.toFloat() / 2 - t
                val ux = Math.sqrt(Math.cos(a.toDouble()).coerceAtLeast(0.0)).toFloat()   // |cos|^(2/4)
                val uy = Math.sqrt(Math.sin(a.toDouble()).coerceAtLeast(0.0)).toFloat()
                p.lineTo(cx + sx * r * ux, cy + sy * r * uy)
            }
        }
        p.moveTo(tl, 0f)
        p.lineTo(w - tr, 0f); corner(tr, w - tr, tr, 1f, -1f, false)
        p.lineTo(w, h - br); corner(br, w - br, h - br, 1f, 1f, true)
        p.lineTo(bl, h); corner(bl, bl, h - bl, -1f, 1f, false)
        p.lineTo(0f, tl); corner(tl, tl, tl, -1f, -1f, true)
        p.close()
        return androidx.compose.ui.graphics.Outline.Generic(p)
    }
    override fun equals(other: Any?) = other is SquircleShape && other.topStart == topStart && other.topEnd == topEnd && other.bottomEnd == bottomEnd && other.bottomStart == bottomStart
    override fun hashCode() = listOf(topStart, topEnd, bottomEnd, bottomStart).hashCode()
}
private const val SQUIRCLE_SCALE = 1.6f
private const val SQUIRCLE_STEPS = 16
