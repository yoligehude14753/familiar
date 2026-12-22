// 共用组件：Muse 头像胶囊、药丸按钮（主/次/危险）、卡片、加载器 Loadable、小标签、时间格式。
package dev.yoli.pam.ui


import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsFocusedAsState
import androidx.compose.foundation.interaction.collectIsHoveredAsState
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.heading
import androidx.compose.material3.minimumInteractiveComponentSize
import androidx.compose.ui.semantics.semantics
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.compositionLocalOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.foundation.layout.widthIn
import dev.yoli.pam.Graph
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch
import java.time.Instant
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter

val LocalGraph = compositionLocalOf<Graph> { error("no graph") }

/** 助理当前名字（IDENTITY.md，改名后跟着变）：努力工作中、空态、读屏前缀等文案用 */
@Composable
fun assistantName(): String = LocalGraph.current.assistantName.collectAsStateWithLifecycle().value

val Squircle16 = RoundedCornerShape(16.dp)
val Squircle24 = RoundedCornerShape(24.dp)

/** 顶部 soul 形象（B:soul-avatar），A4:shell 顶栏挂载点经 MuseNamePill 用它；签名不变；live 的那一个跟着 soul.state 动。 */
@Composable
fun MuseAvatar(size: Int = 44, live: Boolean = false, sessionId: String? = null, onTap: (() -> Unit)? = null, cue: String? = null) {
    // 形象与情绪模块关着（docs/design/modules.md）：停成静帧，点头像照样开面板。cue："waiting" = 旁边写着「等你确认」时换成等待的脸
    dev.yoli.pam.ui.soul.SoulAvatar(size, live = live && LocalModules.current.isOn("soul"), sessionId = sessionId, onTap = onTap, cue = cue)
}

@Composable
fun MuseNamePill(name: String = dev.yoli.pam.IdentityCache.DEFAULT_NAME, status: String? = null, onClick: (() -> Unit)? = null, soulSession: String? = null, live: Boolean = true, namePending: Boolean = false,
                 compact: Boolean = false, cue: String? = null) {
    val click = if (onClick != null) Modifier.clickable(role = Role.Button, onClick = onClick) else Modifier
    val avatar = if (compact) COMPACT_AVATAR else 80
    val face: @Composable () -> Unit = {
        Box(Modifier.size(avatar.dp).clearAndSetSemantics {}) {
            MuseAvatar(avatar, live = live, sessionId = soulSession, onTap = onClick, cue = cue)
        }
    }
    val lines: @Composable () -> Unit = {
        Column(Modifier.widthIn(max = 240.dp), horizontalAlignment = if (compact) Alignment.Start else Alignment.CenterHorizontally) {
            Text(name, style = MuseType.list, color = if (namePending) Color.Transparent else Muse.text,
                maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = if (namePending) Modifier.clearAndSetSemantics {} else Modifier)
            if (status != null) Text(status, style = MuseType.caption, color = Muse.textSecondary, maxLines = 1,
                overflow = TextOverflow.Ellipsis, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
        }
    }
    if (compact) {
        Row(click.heightIn(min = 46.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            face(); lines()
        }
    } else {
        Column(click, horizontalAlignment = Alignment.CenterHorizontally) { face(); lines() }
    }
}

/** 紧凑顶栏头像与同排的菜单按钮等高。 */
const val COMPACT_AVATAR = 46

enum class PillKind { Primary, Secondary, Destructive, Ghost }

@Composable
fun Pill(
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    kind: PillKind = PillKind.Secondary,
    enabled: Boolean = true,
    compact: Boolean = false,
    /** 48dp 大按钮，给页面主操作 */
    large: Boolean = false,
) {
    val source = remember { MutableInteractionSource() }
    val pressed by source.collectIsPressedAsState()
    val hovered by source.collectIsHoveredAsState()
    val focused by source.collectIsFocusedAsState()
    val background = when (kind) {
        PillKind.Primary -> when {
            enabled && pressed -> Muse.primaryPressed
            enabled && hovered -> Muse.primaryHover
            else -> Muse.primary
        }
        PillKind.Destructive -> when {
            enabled && pressed -> Color(0xFF7C1728)
            enabled && hovered -> Color(0xFF961C31)
            else -> Color(0xFFB4233B)
        }
        else -> when {
            enabled && pressed -> Muse.pressed
            enabled && hovered -> Muse.accentSoft
            kind == PillKind.Ghost -> Color.Transparent
            else -> Muse.surface
        }
    }
    val fill by androidx.compose.animation.animateColorAsState(background, motion(MuseDuration.fast), label = "pill")
    val fg = if (kind == PillKind.Primary || kind == PillKind.Destructive) Muse.onAccent else Muse.text
    val border = when {
        enabled && focused -> Modifier.border(2.dp, Muse.brand, CircleShape)
        kind == PillKind.Secondary -> Modifier.border(1.dp, if (hovered) Muse.accentBorder else Muse.divider, CircleShape)
        else -> Modifier
    }
    Box(
        modifier.minimumInteractiveComponentSize().alpha(if (enabled) 1f else 0.45f)
            .clip(CircleShape).background(fill).then(border)
            .clickable(interactionSource = source, indication = null, enabled = enabled, role = Role.Button, onClick = onClick)
            .heightIn(min = if (large) 48.dp else 44.dp)
            .padding(horizontal = when { large -> 24.dp; compact -> 12.dp; else -> 16.dp }, vertical = 8.dp),
        contentAlignment = Alignment.Center,
    ) {
        Text(text, color = fg, style = if (large) MuseType.cardTitle else MuseType.list, textAlign = TextAlign.Center)
    }
}

@Composable
fun MuseCard(modifier: Modifier = Modifier, padding: PaddingValues = PaddingValues(16.dp), elevated: Boolean = false, content: @Composable ColumnScope.() -> Unit) {
    val shape = if (elevated) RoundedCornerShape(MuseRadius.r20) else Squircle16
    Column(
        modifier.fillMaxWidth()
            .then(if (elevated) Modifier.shadow(10.dp, shape, ambientColor = Muse.floatShadow, spotColor = Muse.floatShadow) else Modifier)
            .clip(shape).background(Muse.surface).border(1.dp, Muse.divider, shape).padding(padding),
        content = content,
    )
}

@Composable
fun Chip(text: String, color: Color = Muse.textSecondary, bg: Color = Muse.fill) {
    Text(
        text, style = MaterialTheme.typography.labelSmall, color = color,
        modifier = Modifier.background(bg, RoundedCornerShape(50)).padding(horizontal = 8.dp, vertical = 3.dp),
    )
}

@Composable
fun SectionTitle(text: String, modifier: Modifier = Modifier, trailing: @Composable RowScope.() -> Unit = {}) {
    Row(modifier.fillMaxWidth().padding(start = 20.dp, end = 8.dp, top = MuseType.PAGE_TITLE_TOP, bottom = 16.dp)
        .heightIn(min = 48.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(text, style = MuseType.pageTitle, maxLines = 1, overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f).semantics { heading() })
        trailing()
    }
}

/** 统一的"加载 → 内容/错误"容器；reload 计数变化就重新加载。 */
class Loader<T>(initial: T?) {
    var data by mutableStateOf(initial)
    var error by mutableStateOf<String?>(null)
    var loading by mutableStateOf(false)
    var tick by mutableIntStateOf(0)
    fun reload() { tick++ }
    /** data 是按哪一组 key 拉到的；null = 还没拉成功过（初值 / 首屏缓存） */
    internal var dataKeys: List<Any?>? = null

    companion object {
        /** 新一轮拉取失败后，手上的 data 还能不能留着：只有它就是按当前这组 key 拉到的（或只是首屏缓存）才留；
         *  换了 key（换了查询词、换了对象）再失败，旧 key 的内容不能挂在新 key 的名下继续显示。 */
        fun keepAfterFailure(dataKeys: List<Any?>?, keys: List<Any?>): Boolean = dataKeys == null || dataKeys == keys
    }
}

/** rememberLoader 的首屏缓存（net/ViewCache.kt）：有就先用上次的画第一帧，拉到新的再换；encode / decode 是 JSON 往返。
 *  decode 对「空」返回 null：缓存里的空列表不当内容画，免得先闪一下「还没有」再变成有。 */
class LoaderCache<T>(val key: String, val encode: (T) -> kotlinx.serialization.json.JsonElement, val decode: (kotlinx.serialization.json.JsonElement) -> T?) {
    companion object {
        /** 一组 JSON 对象（goals.list / tasks.list 这类） */
        fun objs(key: String) = LoaderCache<List<kotlinx.serialization.json.JsonObject>>(
            key,
            { l -> kotlinx.serialization.json.JsonArray(l) },
            { e -> (e as? kotlinx.serialization.json.JsonArray)?.mapNotNull { it as? kotlinx.serialization.json.JsonObject }?.takeIf { it.isNotEmpty() } },
        )
    }
}

@Composable
fun <T> rememberLoader(vararg keys: Any?, cache: LoaderCache<T>? = null, load: suspend () -> T): Loader<T> {
    val g = if (cache != null) LocalGraph.current else null
    val l = remember {
        Loader<T>(cache?.let { c ->
            g?.viewCache?.get(c.key)?.let { s -> runCatching { c.decode(kotlinx.serialization.json.Json.parseToJsonElement(s)) }.getOrNull() }
        })
    }
    LaunchedEffect(l.tick, *keys) {
        l.loading = true
        try {
            val d = load()
            l.data = d; l.error = null; l.dataKeys = keys.toList()
            if (cache != null) g?.viewCache?.put(cache.key, cache.encode(d).toString())
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            if (!Loader.keepAfterFailure(l.dataKeys, keys.toList())) { l.data = null; l.dataKeys = null }
            l.error = userMessage(e) // 只给用户文案（ui/UserMessage.kt），不显示原文和异常类名
        } finally {
            l.loading = false
        }
    }
    return l
}

@Composable
fun <T> LoaderBox(
    l: Loader<T>, empty: String, isEmpty: (T) -> Boolean, skeleton: Int = 0,
    emptyContent: (@Composable () -> Unit)? = null, content: @Composable (T) -> Unit,
) {
    val d = l.data
    when {
        d != null && !isEmpty(d) -> content(d)
        l.loading -> if (skeleton > 0) SkeletonCards(skeleton) else Box(Modifier.fillMaxWidth().padding(horizontal = 20.dp, vertical = 16.dp), contentAlignment = Alignment.CenterStart) {
            LoadingDots()
        }
        l.error != null -> ErrorState(l.error ?: "", l::reload)
        else -> if (emptyContent != null) emptyContent() else Placeholder(empty)
    }
}

@Composable
fun Placeholder(text: String, action: String? = null, onAction: () -> Unit = {}) {
    // 空态一行（onboarding-empty §6.1）：居左，和 SectionTitle 同 20dp 左边距
    Column(Modifier.fillMaxWidth().padding(horizontal = 20.dp, vertical = 16.dp), horizontalAlignment = Alignment.Start, verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(text, color = Muse.textSecondary, style = MuseType.body)
        if (action != null) Pill(action, onAction, compact = true)
    }
}

@Composable
fun FullScreenCenter(content: @Composable () -> Unit) {
    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) { content() }
}

/** 调 Core 方法，失败弹 Snackbar。 */
@Composable
fun rememberAction(): (suspend () -> Unit) -> Unit {
    val snack = LocalSnack.current
    val scope: CoroutineScope = rememberCoroutineScope()
    return { block ->
        scope.launch {
            try { block() } catch (e: CancellationException) { throw e } catch (e: Exception) {
                snack.show(userMessage(e))
            }
        }
    }
}

/** 按本渠道语言（cn 中文 / global 英文）：中文 "M月d日 HH:mm"，其他 "MMM d, HH:mm"（月份名本地化）。 */
private fun fmtDay(): DateTimeFormatter {
    val loc = dev.yoli.pam.L.locale()
    return DateTimeFormatter.ofPattern(if (loc.language == "zh") "M月d日 HH:mm" else "MMM d, HH:mm", loc)
}

/** Core 的时间可能是 ISO 串、秒或毫秒。 */
fun fmtTime(v: String?): String {
    if (v.isNullOrBlank()) return ""
    val z = ZoneId.systemDefault()
    val inst = v.toDoubleOrNull()?.let { n -> Instant.ofEpochMilli(if (n < 1e11) (n * 1000).toLong() else n.toLong()) }
        ?: runCatching { OffsetDateTime.parse(v).toInstant() }.getOrNull()
        ?: runCatching { Instant.parse(v) }.getOrNull()
        ?: runCatching { java.time.LocalDateTime.parse(v).atZone(z).toInstant() }.getOrNull()
        ?: return v
    return inst.atZone(z).format(fmtDay())
}

/** 收到列出的事件之一就 reload；每次重新连上也 reload（断线期间漏的事件可能超过补推上限、有的改动不发事件，只靠补推会一直显示旧内容）。 */
@Composable
fun ReloadOn(loader: Loader<*>, vararg events: String) {
    val g = LocalGraph.current
    LaunchedEffect(Unit) { g.client.events.collect { if (it.event in events) loader.reload() } }
    OnReconnect { loader.reload() }
}

/** 断开后又连上（不含进页面时已经连着的那次）就调 [block]：「事件来了重拉 + 连上重拉」里的后一半，各页共用 */
@Composable
fun OnReconnect(block: () -> Unit) {
    val g = LocalGraph.current
    val cb by rememberUpdatedState(block)
    LaunchedEffect(Unit) {
        var up = g.client.state.value is dev.yoli.pam.net.ConnState.Connected
        g.client.state.collect { st -> if (ReconnectEdge.of(up, st)) cb(); up = st is dev.yoli.pam.net.ConnState.Connected }
    }
}

object ReconnectEdge {
    /** 纯逻辑：上一刻没连着、这一刻连上了 */
    fun of(wasUp: Boolean, now: dev.yoli.pam.net.ConnState): Boolean = !wasUp && now is dev.yoli.pam.net.ConnState.Connected
}
