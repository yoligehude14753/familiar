// Familiar 的 Compose 颜色、字阶和控件形状，与 Web 共享暖色视觉规范。
// 窗口创建时调用 enableWarmSystemBars，Compose 根节点使用 PamTheme。
// LocalReduceMotion 跟随系统的动画时长设置。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import android.app.UiModeManager
import android.content.Context
import android.os.Build
import android.provider.Settings
import androidx.compose.animation.core.FiniteAnimationSpec
import androidx.compose.animation.core.snap
import androidx.compose.animation.core.tween
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Typography
import androidx.compose.material3.Shapes
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.enableEdgeToEdge
import android.graphics.Color as AndroidColor
import androidx.compose.runtime.remember
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

object Muse {
    val bg = Color(0xFFFFFAF2)
    val surface = Color.White
    val elevated = surface
    val fill = Color(0xFFF9F1E5)
    val divider = Color(0xFFEDDFCD)
    val text = Color(0xFF49250F)
    val textSecondary = Color(0xFF70513E)
    val textTertiary = Color(0xFF80624E)

    // 蜂蜜橙用于点缀。小字、焦点与开关使用对比度更高的棕橙色。
    val honey = Color(0xFFF49224)
    val primary = Color(0xFF532B13)
    val primaryHover = Color(0xFF6C391A)
    val primaryPressed = Color(0xFF3F1E0A)
    val brand = Color(0xFFAC560F)
    val accent = Color(0xFF98460B)
    val accentSoft = Color(0xFFFFE8BD)
    val accentTint = Color(0x12F49224)
    val accentBorder = Color(0xFFD89A4D)
    val accentHover = Color(0xFF753100)
    val accentBadge = accent
    val pressed = Color(0xFFFBD9A3)
    val link = accent
    val agentBubble = surface
    val userBubble = Color(0xFFFFE8B7)
    val userText = text
    val userLink = Color(0xFF873B04)
    val fileBg = Color(0xFFFBF3E7)
    val fileInk = Color(0xFF845123)
    val fileBorder = divider
    val destructive = Color(0xFFB4233B)
    val destructiveFill = Color(0xFFFFF0F2)
    val success = Color(0xFF1B7040)
    val successFill = Color(0xFFEAF6EE)
    val warn = Color(0xFF89510C)
    val warnFill = Color(0xFFFFF4DE)
    val highlight = Color(0x4DF49224)
    val skeleton = divider
    val composerShadow = Color(0x0C49250F)
    val floatShadow = Color(0x1A49250F)
    val onAccent = Color.White
    val primaryGradient = SolidColor(primary)

    /** momentum_status → (文字, 前景, 背景) */
    fun momentum(s: String?): Triple<String, Color, Color>? = when (s) {
        "on_track" -> Triple(tr(R.string.mom_on_track), success, successFill)
        "at_risk" -> Triple(tr(R.string.mom_at_risk), warn, warnFill)
        "behind" -> Triple(tr(R.string.mom_behind), destructive, destructiveFill)
        else -> null
    }
}

// Material 组件和自绘组件共用一张字阶表。
private fun type(size: Int, line: Int, weight: FontWeight = FontWeight.Normal) =
    TextStyle(fontSize = size.sp, lineHeight = line.sp, fontWeight = weight, letterSpacing = 0.sp)

private val typography = Typography(
    headlineLarge = type(24, 32, FontWeight.SemiBold),
    headlineSmall = type(18, 26, FontWeight.SemiBold), // AlertDialog
    titleLarge = type(18, 26, FontWeight.SemiBold),
    titleMedium = type(15, 22, FontWeight.SemiBold),
    titleSmall = type(14, 20, FontWeight.SemiBold),
    bodyLarge = type(15, 24),
    bodyMedium = type(14, 21),
    bodySmall = type(12, 17),
    labelLarge = type(14, 20, FontWeight.Medium),
    labelMedium = type(13, 18, FontWeight.Medium),
    labelSmall = type(12, 16, FontWeight.Medium),
)

private val shapes = Shapes(
    extraSmall = RoundedCornerShape(MuseRadius.r12),
    small = RoundedCornerShape(MuseRadius.r12),
    medium = RoundedCornerShape(MuseRadius.r16),
    large = RoundedCornerShape(MuseRadius.r16),
    extraLarge = RoundedCornerShape(MuseRadius.r20),
)

object MuseType {
    val pageTitle get() = typography.headlineLarge.copy(color = Muse.text)
    val groupTitle get() = typography.titleLarge.copy(color = Muse.text)
    val cardTitle get() = typography.titleMedium.copy(color = Muse.text)
    val body get() = typography.bodyLarge.copy(color = Muse.text)
    val bodyCompact get() = typography.bodyMedium.copy(color = Muse.text)
    val list get() = typography.labelLarge.copy(color = Muse.text)
    val section get() = typography.labelMedium.copy(color = Muse.textSecondary)
    val caption get() = typography.bodySmall.copy(color = Muse.textTertiary)
    const val CONTENT_MAX_DP = 760
    val PAGE_TITLE_TOP = MuseSpacing.xxl
}

val LocalReduceMotion = staticCompositionLocalOf { false }

/** 动效时长：减弱动效时直接跳到终点。 */
@Composable
fun <T> motion(ms: Int = MuseDuration.standard, delay: Int = 0): FiniteAnimationSpec<T> = if (LocalReduceMotion.current) snap() else tween(ms, delay)

// 在首帧前固定深色图标，避免系统夜间模式下先出现白色图标。
internal fun ComponentActivity.enableWarmSystemBars() {
    val prefs = getSharedPreferences("pam_plain", Context.MODE_PRIVATE)
    if (prefs.contains("theme")) {
        // 旧版可能已将应用级夜间模式写入系统。升级时一并清理。
        if (Build.VERSION.SDK_INT >= 31) {
            getSystemService(UiModeManager::class.java)?.setApplicationNightMode(UiModeManager.MODE_NIGHT_NO)
        }
        prefs.edit().remove("theme").apply()
    }
    enableEdgeToEdge(
        statusBarStyle = SystemBarStyle.light(AndroidColor.TRANSPARENT, AndroidColor.TRANSPARENT),
        navigationBarStyle = SystemBarStyle.light(AndroidColor.argb(0xe6, 0xff, 0xfa, 0xf2), AndroidColor.TRANSPARENT),
    )
}

private val scheme = lightColorScheme(
    primary = Muse.accent, onPrimary = Muse.onAccent, primaryContainer = Muse.accentSoft, onPrimaryContainer = Muse.text,
    secondary = Muse.textSecondary, onSecondary = Muse.onAccent, secondaryContainer = Muse.accentSoft, onSecondaryContainer = Muse.accent,
    tertiary = Muse.brand, onTertiary = Muse.onAccent, tertiaryContainer = Muse.warnFill, onTertiaryContainer = Muse.warn,
    background = Muse.bg, onBackground = Muse.text, surface = Muse.surface, onSurface = Muse.text,
    surfaceVariant = Muse.fill, onSurfaceVariant = Muse.textSecondary, surfaceTint = Color.Transparent,
    surfaceBright = Muse.surface, surfaceDim = Muse.divider, surfaceContainerLowest = Muse.surface,
    surfaceContainerLow = Muse.bg, surfaceContainer = Muse.elevated, surfaceContainerHigh = Muse.elevated,
    surfaceContainerHighest = Muse.fill, outline = Muse.textTertiary, outlineVariant = Muse.divider,
    error = Muse.destructive, onError = Muse.onAccent, errorContainer = Muse.destructiveFill, onErrorContainer = Muse.destructive,
    inverseSurface = Muse.text, inverseOnSurface = Muse.surface, inversePrimary = Muse.accentSoft, scrim = Muse.text,
    primaryFixed = Muse.accentSoft, primaryFixedDim = Muse.pressed, onPrimaryFixed = Muse.text, onPrimaryFixedVariant = Muse.accent,
    secondaryFixed = Muse.fill, secondaryFixedDim = Muse.divider, onSecondaryFixed = Muse.text, onSecondaryFixedVariant = Muse.textSecondary,
    tertiaryFixed = Muse.warnFill, tertiaryFixedDim = Muse.accentSoft, onTertiaryFixed = Muse.text, onTertiaryFixedVariant = Muse.warn,
)

@Composable
fun PamTheme(content: @Composable () -> Unit) {
    val ctx = LocalContext.current
    val reduce = remember(ctx) {
        runCatching { Settings.Global.getFloat(ctx.contentResolver, Settings.Global.ANIMATOR_DURATION_SCALE, 1f) == 0f }.getOrDefault(false)
    }
    CompositionLocalProvider(LocalReduceMotion provides reduce) {
        MaterialTheme(colorScheme = scheme, typography = typography, shapes = shapes, content = content)
    }
}
