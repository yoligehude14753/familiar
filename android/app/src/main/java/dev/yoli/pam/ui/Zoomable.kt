// 看图缩放（media-images M2 M4）：双指以中点缩放 1–5×、放大后拖动不拖出画布、双击 适应 / 2×（以点击处为准）。
// 照 ArtifactPreview.kt 的 zoomPan / zoomable 改成共用版；未放大时单指拖动不吃事件，让外层 HorizontalPager 能左右滑。
// 用法：Modifier.pinchZoom(scale, offset)；scale / offset 是调用方的 MutableState。
package dev.yoli.pam.ui

import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.calculateCentroid
import androidx.compose.foundation.gestures.calculatePan
import androidx.compose.foundation.gestures.calculateZoom
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.runtime.MutableState
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.input.pointer.positionChanged
import androidx.compose.ui.unit.IntSize

/** 缩放（以画布中心为原点）后的平移：保持 point 在屏幕上不动；再限制在放大后的内容不露出画布边缘的范围里 */
internal fun clampZoomPan(size: IntSize, old: Float, new: Float, pan: Offset, point: Offset, drag: Offset = Offset.Zero): Offset {
    if (new <= 1f) return Offset.Zero
    val c = Offset(size.width / 2f, size.height / 2f)
    val p = (pan - (point - c)) * (new / old) + (point - c) + drag
    val mx = size.width * (new - 1f) / 2f
    val my = size.height * (new - 1f) / 2f
    return Offset(p.x.coerceIn(-mx, mx), p.y.coerceIn(-my, my))
}

internal fun Modifier.pinchZoom(scale: MutableState<Float>, offset: MutableState<Offset>): Modifier = this
    .pointerInput(Unit) {
        awaitEachGesture {
            awaitFirstDown(requireUnconsumed = false)
            do {
                val e = awaitPointerEvent()
                val multi = e.changes.count { it.pressed } > 1
                if (multi || scale.value > 1f) {
                    val old = scale.value
                    scale.value = (old * e.calculateZoom()).coerceIn(1f, 5f)
                    val c = e.calculateCentroid(useCurrent = true)
                    offset.value = clampZoomPan(size, old, scale.value, offset.value, if (c == Offset.Unspecified) Offset(size.width / 2f, size.height / 2f) else c, e.calculatePan())
                    e.changes.forEach { if (it.positionChanged()) it.consume() }
                }
            } while (e.changes.any { it.pressed })
        }
    }
    .pointerInput(Unit) {
        detectTapGestures(onDoubleTap = { at ->
            if (scale.value > 1f) { scale.value = 1f; offset.value = Offset.Zero }
            else { offset.value = clampZoomPan(size, 1f, 2f, Offset.Zero, at); scale.value = 2f }
        })
    }
    .graphicsLayer { scaleX = scale.value; scaleY = scale.value; translationX = offset.value.x; translationY = offset.value.y }
