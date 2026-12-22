// 出处：nanoMuse android/src/android/app/src/main/java/com/openminis/app/accessibility/MinisAccessibilityService.kt（GPL-3.0-or-later，commit f86708a）
// 用户通过 Android 无障碍设置开启服务。
package dev.yoli.pam.accessibility

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.graphics.Bitmap
import android.graphics.ColorSpace
import android.graphics.Path
import android.hardware.HardwareBuffer
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.view.Display
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import android.view.accessibility.AccessibilityWindowInfo
import androidx.annotation.RequiresApi
import dev.yoli.pam.BuildConfig
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference

class PamAccessibilityService : AccessibilityService() {

    companion object {
        private const val TAG = "PamA11y"
        val SERVICE_ID = "${BuildConfig.APPLICATION_ID}/dev.yoli.pam.accessibility.PamAccessibilityService"
        private const val EVENT_RING_CAP = 1024

        @Volatile
        private var instance: PamAccessibilityService? = null

        fun get(): PamAccessibilityService? = instance
    }

    data class RecordedEvent(val type: String, val packageName: String?, val className: String?, val text: String?, val timestamp: Long, val displayId: Int = 0)

    private val eventRing = ConcurrentLinkedQueue<RecordedEvent>()
    private val eventListeners = CopyOnWriteArrayList<(RecordedEvent) -> Unit>()

    val nodeRegistry = NodeRegistry()

    override fun onCreate() {
        super.onCreate()
        instance = this
    }

    override fun onServiceConnected() {
        super.onServiceConnected()
        instance = this
        Log.i(TAG, "service connected (manufacturer=${Build.MANUFACTURER})")
        // 只有用户真授权过才会走到这里：记下来，之后服务不见了才能认出是被吊销而不是从没开过
        runCatching { AccessibilityRecovery.markGranted(this) }.onFailure { Log.w(TAG, "markGranted failed: ${it.message}") }
        runCatching { dev.yoli.pam.hands.shell.ShellChannel.sendRestoreWish(this) } // 无障碍开着了：助手拉 Familiar 起来前要把它写回
        KeepDot.sync(this) // 屏上留一个小点：小米不冻屏上有窗口的应用（KeepDot.kt）
        reportToCore()
    }

    /** 开 / 关无障碍后重报 node.register 的 permissions.accessibility，Core 据此决定派不派 phone.use */
    private fun reportToCore() {
        runCatching { dev.yoli.pam.App.graphIfBuilt()?.reportPermissions() }
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        if (event == null) return
        val rec = RecordedEvent(
            type = AccessibilityEvent.eventTypeToString(event.eventType),
            packageName = event.packageName?.toString(),
            className = event.className?.toString(),
            text = event.text?.joinToString(" ") { it?.toString() ?: "" }?.takeIf { it.isNotBlank() },
            timestamp = System.currentTimeMillis(),
            displayId = dev.yoli.pam.hands.MainShare.displayOf(event),
        )
        eventRing.offer(rec)
        while (eventRing.size > EVENT_RING_CAP) eventRing.poll()
        dev.yoli.pam.hands.MainShare.onEvent(rec)
        for (listener in eventListeners) runCatching { listener(rec) }
    }

    override fun onInterrupt() {}

    // 系统设置里关掉开关时进程还活着、会走到这里；强行停止是直接杀进程，不走。记下来，启动时不再替用户打开（A11yGrant）
    override fun onUnbind(intent: android.content.Intent?): Boolean {
        KeepDot.detach(this)
        runCatching { A11yGrant.markDeclined(this) }
        return super.onUnbind(intent)
    }

    override fun onDestroy() {
        super.onDestroy()
        KeepDot.detach(this)
        if (instance === this) instance = null
        eventRing.clear()
        nodeRegistry.clear()
        eventListeners.clear()
        reportToCore()
    }

    fun snapshotEvents(): List<RecordedEvent> = eventRing.toList()
    fun addEventListener(listener: (RecordedEvent) -> Unit) { eventListeners.add(listener) }
    fun removeEventListener(listener: (RecordedEvent) -> Unit) { eventListeners.remove(listener) }

    fun rootNodes(): List<AccessibilityNodeInfo> {
        val out = ArrayList<AccessibilityNodeInfo>()
        runCatching { for (w in windows ?: emptyList()) w.root?.let { out.add(it) } }
        if (out.isEmpty()) runCatching { rootInActiveWindow?.let { out.add(it) } }
        return out
    }

    fun windowInfos(): List<Map<String, Any?>> {
        val out = ArrayList<Map<String, Any?>>()
        runCatching {
            for (w in windows ?: emptyList()) {
                out.add(mapOf(
                    "window_id" to w.id,
                    "type" to when (w.type) {
                        AccessibilityWindowInfo.TYPE_APPLICATION -> "application"
                        AccessibilityWindowInfo.TYPE_SYSTEM -> "system"
                        AccessibilityWindowInfo.TYPE_INPUT_METHOD -> "input_method"
                        AccessibilityWindowInfo.TYPE_ACCESSIBILITY_OVERLAY -> "overlay"
                        else -> "other"
                    },
                    "title" to (w.title?.toString() ?: ""),
                    "focused" to w.isFocused,
                    "active" to w.isActive,
                ))
            }
        }
        return out
    }

    fun foregroundPackage(): Pair<String?, String?> = try {
        val r = rootInActiveWindow
        r?.packageName?.toString() to r?.className?.toString()
    } catch (_: Throwable) { null to null }

    fun dispatchSimpleGesture(path: Path, startTime: Long, durationMs: Long, timeoutMs: Long = 5000): Boolean {
        val gesture = GestureDescription.Builder().addStroke(GestureDescription.StrokeDescription(path, startTime, durationMs)).build()
        return dispatchAndWait(gesture, timeoutMs)
    }

    /** 在 [displayId] 那块屏上点一下、按住 [pressMs]（API 30+ 的 GestureDescription.setDisplayId；更早的系统只能点主屏，返回 false）。 */
    fun dispatchTapOn(displayId: Int, x: Int, y: Int, pressMs: Long, timeoutMs: Long = 3000): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) return false
        val path = Path().apply { moveTo(x.toFloat(), y.toFloat()) }
        val gesture = GestureDescription.Builder().setDisplayId(displayId)
            .addStroke(GestureDescription.StrokeDescription(path, 0, pressMs.coerceAtLeast(1))).build()
        return dispatchAndWait(gesture, timeoutMs)
    }

    /** 在 [displayId] 那块屏上划一笔：从 (x1,y1) 划到 (x2,y2)，用 [ms] 毫秒（API 30+）。和 [dispatchTapOn] 一样走系统的手势通道，内嵌网页（UC 内核）认它。 */
    fun dispatchSwipeOn(displayId: Int, x1: Int, y1: Int, x2: Int, y2: Int, ms: Long, timeoutMs: Long = 4000): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) return false
        val path = Path().apply { moveTo(x1.toFloat(), y1.toFloat()); lineTo(x2.toFloat(), y2.toFloat()) }
        val gesture = GestureDescription.Builder().setDisplayId(displayId)
            .addStroke(GestureDescription.StrokeDescription(path, 0, ms.coerceAtLeast(1))).build()
        return dispatchAndWait(gesture, timeoutMs)
    }

    fun dispatchPinch(cx: Float, cy: Float, scale: Float, durationMs: Long): Boolean {
        val initialOffset = 200f
        val finalOffset = (initialOffset * scale).coerceAtLeast(20f)
        val (s0, e0) = if (scale > 1f) (cx - finalOffset to cy) to (cx - initialOffset to cy) else (cx - initialOffset to cy) to (cx - finalOffset to cy)
        val (s1, e1) = if (scale > 1f) (cx + finalOffset to cy) to (cx + initialOffset to cy) else (cx + initialOffset to cy) to (cx + finalOffset to cy)
        val p0 = Path().apply { moveTo(s0.first, s0.second); lineTo(e0.first, e0.second) }
        val p1 = Path().apply { moveTo(s1.first, s1.second); lineTo(e1.first, e1.second) }
        val gesture = GestureDescription.Builder()
            .addStroke(GestureDescription.StrokeDescription(p0, 0, durationMs))
            .addStroke(GestureDescription.StrokeDescription(p1, 0, durationMs))
            .build()
        return dispatchAndWait(gesture, durationMs + 2000)
    }

    fun dispatchStrokes(strokes: List<GestureDescription.StrokeDescription>, timeoutMs: Long): Boolean {
        val b = GestureDescription.Builder()
        strokes.forEach { b.addStroke(it) }
        return dispatchAndWait(b.build(), timeoutMs)
    }

    private fun dispatchAndWait(gesture: GestureDescription, timeoutMs: Long): Boolean {
        val main = Handler(Looper.getMainLooper())
        // 已派、没等到回执也算送到：调用方（AgentScreen.firstDelivered）不能再换一条通道补点一下；要区分的读 GestureWait.lastOutcome()
        return GestureWait.await({ main.post(it) }, timeoutMs) { onDone ->
            dispatchGesture(gesture, object : GestureResultCallback() {
                override fun onCompleted(g: GestureDescription?) = onDone(true)
                override fun onCancelled(g: GestureDescription?) = onDone(false)
            }, null)
        }.delivered
    }

    /** 截屏结果；成功时 [bitmap] 非空，调用方负责 recycle。 */
    data class ShotResult(val bitmap: Bitmap?, val errorCode: String? = null, val errorMessage: String? = null, val capturedAtUptimeMs: Long = 0)

    /** 同步截全屏（AccessibilityService.takeScreenshot，API 30+），阻塞调用线程最多 [timeoutMs]。 */
    @RequiresApi(Build.VERSION_CODES.R)
    fun captureScreenshot(displayId: Int = Display.DEFAULT_DISPLAY, timeoutMs: Long = 5_000): ShotResult {
        val done = CountDownLatch(1)
        val ref = AtomicReference(ShotResult(null, "TIMEOUT", "takeScreenshot timed out"))
        val executor = Executors.newSingleThreadExecutor()
        try {
            takeScreenshot(displayId, executor, object : TakeScreenshotCallback {
                override fun onSuccess(screenshot: ScreenshotResult) {
                    try {
                        val hw: HardwareBuffer = screenshot.hardwareBuffer
                        val cs: ColorSpace? = screenshot.colorSpace
                        val bmp = Bitmap.wrapHardwareBuffer(hw, cs)
                        runCatching { hw.close() }
                        if (bmp == null) {
                            ref.set(ShotResult(null, "DECODE_FAILED", "wrapHardwareBuffer returned null"))
                        } else {
                            val sw = bmp.copy(Bitmap.Config.ARGB_8888, false)
                            bmp.recycle()
                            ref.set(ShotResult(sw, capturedAtUptimeMs = screenshot.timestamp))
                        }
                    } catch (t: Throwable) {
                        ref.set(ShotResult(null, "DECODE_FAILED", "${t.javaClass.simpleName}: ${t.message ?: ""}"))
                    } finally {
                        done.countDown()
                    }
                }

                override fun onFailure(errorCode: Int) {
                    ref.set(ShotResult(null, "TAKE_SCREENSHOT_FAILED", "takeScreenshot error code=$errorCode"))
                    done.countDown()
                }
            })
            if (!done.await(timeoutMs, TimeUnit.MILLISECONDS)) Log.w(TAG, "takeScreenshot timed out after ${timeoutMs}ms")
        } catch (t: Throwable) {
            ref.set(ShotResult(null, "INTERNAL", "${t.javaClass.simpleName}: ${t.message ?: ""}"))
        } finally {
            executor.shutdown()
        }
        return ref.get()
    }

    fun setNodeText(node: AccessibilityNodeInfo, text: String): Boolean {
        val args = Bundle().apply { putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text) }
        return node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)
    }
}
