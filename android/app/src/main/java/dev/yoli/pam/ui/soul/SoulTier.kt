// 降级档判定（B:soul-avatar §5.9）：static = 系统关了动画（ValueAnimator.areAnimatorsEnabled 为 false，API 33+ 监听 duration scale）；
// lite = 省电模式（监听 ACTION_POWER_SAVE_MODE_CHANGED）、isLowRamDevice、总内存 < tier.lite_ram_mb；运行时帧间隔 p90 连续超标再降一档，只降不升。
// 判定思路改编自 OpenClaw WearTalkAvatar.kt（MIT，commit c8a27378，Copyright (c) 2026 OpenClaw Foundation）。
package dev.yoli.pam.ui.soul

import android.animation.ValueAnimator
import android.app.ActivityManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.Build
import android.os.PowerManager
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.withFrameMillis
import androidx.compose.ui.platform.LocalContext
import androidx.core.content.ContextCompat

object SoulTier {
    @Volatile var probed: Tier? = null   // 运行时探测降过的档，一次运行内只降不升

    fun detect(ctx: Context, p: SoulPolicy): Tier {
        if (!ValueAnimator.areAnimatorsEnabled()) return Tier.Static
        val pm = ctx.getSystemService(Context.POWER_SERVICE) as? PowerManager
        val am = ctx.getSystemService(Context.ACTIVITY_SERVICE) as? ActivityManager
        val mem = ActivityManager.MemoryInfo().also { am?.getMemoryInfo(it) }
        val lite = pm?.isPowerSaveMode == true || am?.isLowRamDevice == true || (mem.totalMem > 0 && mem.totalMem / (1024 * 1024) < p.d("tier.lite_ram_mb", 3072.0))
        return worse(if (lite) Tier.Lite else Tier.Full, probed ?: Tier.Full)
    }

    fun worse(a: Tier, b: Tier) = if (a.ordinal >= b.ordinal) a else b
    fun down(t: Tier) = if (t == Tier.Full) Tier.Lite else Tier.Static

    /** 帧间隔窗口：p90 > slow_frame_ms 返回 true */
    fun slow(gapsMs: List<Long>, p: SoulPolicy): Boolean {
        if (gapsMs.size < 10) return false
        val s = gapsMs.sorted()
        return s[(s.size * 0.9).toInt().coerceAtMost(s.size - 1)] > p.d("playback.slow_frame_ms", 34.0)
    }
}

@Composable
fun rememberSoulTier(p: SoulPolicy): Tier {
    val ctx = LocalContext.current
    var tier by remember(ctx, p) { mutableStateOf(SoulTier.detect(ctx, p)) }
    DisposableEffect(ctx, p) {
        val rx = object : BroadcastReceiver() { override fun onReceive(c: Context?, i: Intent?) { tier = SoulTier.detect(ctx, p) } }
        ContextCompat.registerReceiver(ctx, rx, IntentFilter(PowerManager.ACTION_POWER_SAVE_MODE_CHANGED), ContextCompat.RECEIVER_NOT_EXPORTED)
        val l = if (Build.VERSION.SDK_INT >= 33) ValueAnimator.DurationScaleChangeListener { tier = SoulTier.detect(ctx, p) }.also { ValueAnimator.registerDurationScaleChangeListener(it) } else null
        onDispose {
            runCatching { ctx.unregisterReceiver(rx) }
            if (Build.VERSION.SDK_INT >= 33 && l != null) ValueAnimator.unregisterDurationScaleChangeListener(l)
        }
    }
    return tier
}

/** 只探测开头的一至两个窗口。实际播放按原画帧的时长唤醒，无需长期开着 vsync。 */
@Composable
internal fun playbackTier(p: SoulPolicy): Tier {
    val system = rememberSoulTier(p)
    var tier by remember { mutableStateOf(SoulTier.probed ?: Tier.Full) }
    val effective = SoulTier.worse(tier, system)
    LaunchedEffect(effective, p) {
        if (effective == Tier.Static) return@LaunchedEffect
        val gaps = ArrayList<Long>()
        repeat(p.d("playback.slow_windows", 2.0).toInt().coerceIn(1, 8)) {
            gaps.clear()
            val start = withFrameMillis { it }
            var last = start
            while (last - start < p.d("playback.probe_ms", 2000.0).coerceIn(100.0, 10_000.0)) {
                val now = withFrameMillis { it }
                gaps.add(now - last)
                last = now
            }
            if (!SoulTier.slow(gaps, p)) return@LaunchedEffect
        }
        tier = SoulTier.down(effective)
        SoulTier.probed = tier
    }
    return effective
}
