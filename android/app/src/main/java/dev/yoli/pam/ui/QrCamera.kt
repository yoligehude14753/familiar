// 扫码加入的相机：Camera2 实时预览 + 每帧取亮度平面连续认二维码（认到就回调，不需要用户点「拍照」）。
// 不引入 CameraX / mlkit-barcode（包体和构建缓存不变量）：Camera2 是系统自带，解码用已有的 zxing core。
// 持续自动对焦（CONTINUOUS_PICTURE）、点按对焦（AF_REGIONS + 触发）、手电筒（FLASH_MODE_TORCH）都在这里；
// 一次扫码会话的帧数 / 平均解码耗时 / 结果写 AppLog（以前解码失败一行日志都没有，出问题无法取证）。
// 认帧不阻塞相机线程：分析线程一次只处理一帧，忙的时候来的帧直接丢。
package dev.yoli.pam.ui

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.ImageFormat
import android.graphics.Matrix
import android.graphics.SurfaceTexture
import android.hardware.camera2.CameraAccessException
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CaptureRequest
import android.hardware.camera2.params.MeteringRectangle
import android.media.ImageReader
import android.os.Handler
import android.os.HandlerThread
import android.util.Size
import android.view.Surface
import android.view.TextureView
import android.view.WindowManager
import dev.yoli.pam.diag.AppLog
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

class QrCamera(
    private val ctx: Context,
    private val view: TextureView,
    /** 认到二维码内容（分析线程回调）；返回 true = 到此为止（已交给加入流程），false = 继续扫 */
    private val onText: (String) -> Boolean,
    private val onFailed: (String) -> Unit,
    private val onTorchAvailable: (Boolean) -> Unit,
) {
    private val mgr = ctx.getSystemService(Context.CAMERA_SERVICE) as CameraManager
    @Volatile private var thread: HandlerThread? = null   // 也是「第几次 open」的记号：晚到的相机回调发现线程换了就只收尾
    private var handler: Handler? = null
    private var analyzer = Executors.newSingleThreadExecutor()   // 每次 open 新建、close 关掉：预览面销毁后同一个取景视图还会再 open（App 切后台再回来）
    @Volatile private var camera: CameraDevice? = null    // 相机线程写、主线程 close 读
    private var session: CameraCaptureSession? = null
    private var reader: ImageReader? = null
    private var surface: Surface? = null
    /** 这次打开用的预览面：同一个面重复 open 什么也不做，换了面才重开（取景视图重建时旧会话绑着已释放的面，画面是黑的） */
    @Volatile private var texRef: SurfaceTexture? = null
    private var chars: CameraCharacteristics? = null
    private var afContinuous = false
    @Volatile private var torch = false
    private val closed = AtomicBoolean(true)
    // openCamera 已发出、onOpened / onError / onDisconnected 还没到：这时 close 不能停相机线程，否则回调被丢、打开的相机没人关（一直占着）
    private val deviceLock = Any()
    private var openPending = false
    private val busy = AtomicBoolean(false)
    private var frameNo = 0
    @Volatile private var frames = 0
    /** 第一帧画面的时刻（0 = 还没有）：首帧看门狗据此判「相机会话到底出没出画面」 */
    @Volatile private var firstFrameAt = 0L
    @Volatile private var decodeMs = 0L
    @Volatile private var done = false
    @Volatile private var relRotation = 90
    @Volatile private var scale = floatArrayOf(1f, 1f)
    private var sensorDeg = 90
    private var previewSize: Size? = null

    private companion object {
        /** 首帧看门狗等多久（秒级）：正常手机打开相机到第一帧 200–800 ms，5 秒还没画面就是打不开 */
        const val FIRST_FRAME_TIMEOUT_MS = 5_000L
    }

    /** 识别用的 YUV 帧：长边 ≤1920 的 16:9 / 4:3 里最大的一档（二维码有 80+ 个模块，要足够像素，又不能大到每帧解码太慢） */
    private fun pickSize(sizes: Array<out Size>): Size? =
        sizes.filter { maxOf(it.width, it.height) <= 1920 && (it.width * 9 == it.height * 16 || it.width * 16 == it.height * 9 || it.width * 3 == it.height * 4 || it.width * 4 == it.height * 3) }
            .maxByOrNull { it.width * it.height }
            ?: sizes.minByOrNull { Math.abs(maxOf(it.width, it.height) - 1280) }

    @SuppressLint("MissingPermission")
    fun open(tex: SurfaceTexture) {
        // 同一个预览面、相机已经开着：重复调用什么都不做（onSurfaceTextureAvailable / ON_START / AndroidView 都会来一次）
        if (!closed.get() && texRef === tex) return
        // 换了预览面：旧会话还绑着已经释放的那个面，取景框永远是黑的，先收掉这次会话再按新的面重开
        if (!closed.get()) close()
        if (!closed.compareAndSet(true, false)) return
        texRef = tex
        done = false; frames = 0; decodeMs = 0; frameNo = 0; firstFrameAt = 0L; busy.set(false)
        if (analyzer.isShutdown) analyzer = Executors.newSingleThreadExecutor()
        val t = HandlerThread("qr-camera").also { it.start() }; thread = t
        val h = Handler(t.looper); handler = h
        try {
            val id = mgr.cameraIdList.firstOrNull { mgr.getCameraCharacteristics(it).get(CameraCharacteristics.LENS_FACING) == CameraCharacteristics.LENS_FACING_BACK }
                ?: mgr.cameraIdList.firstOrNull() ?: return fail("没有可用的相机")
            val c = mgr.getCameraCharacteristics(id); chars = c
            val map = c.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP) ?: return fail("相机不报告尺寸")
            val size = pickSize(map.getOutputSizes(ImageFormat.YUV_420_888).orEmpty()) ?: return fail("相机没有可用的取景尺寸")
            val sensor = c.get(CameraCharacteristics.SENSOR_ORIENTATION) ?: 90
            val disp = displayDeg()
            sensorDeg = sensor; previewSize = size
            afContinuous = c.get(CameraCharacteristics.CONTROL_AF_AVAILABLE_MODES)?.contains(CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_PICTURE) == true
            val flash = c.get(CameraCharacteristics.FLASH_INFO_AVAILABLE) == true
            view.post { onTorchAvailable(flash) }
            tex.setDefaultBufferSize(size.width, size.height)
            applyTransform()
            val s = Surface(tex); surface = s
            val r = ImageReader.newInstance(size.width, size.height, ImageFormat.YUV_420_888, 2); reader = r
            r.setOnImageAvailableListener({ rd -> onImage(rd) }, h)
            AppLog.i("Scan", "打开相机 id=$id 帧=${size.width}x${size.height} 传感器朝向=$sensor 屏幕旋转=$disp 连续对焦=$afContinuous 手电=$flash")
            synchronized(deviceLock) { openPending = true }
            mgr.openCamera(id, object : CameraDevice.StateCallback() {
                // thread !== t：这次 open 已经被 close（并可能又 open 了一次），这个回调是上一次的：只关掉自己的相机、停掉自己的线程，不碰现在的状态、不报失败
                override fun onOpened(d: CameraDevice) {
                    synchronized(deviceLock) {
                        if (thread === t) openPending = false
                        if (thread !== t || closed.get()) { d.close(); t.quitSafely(); return }
                        camera = d
                    }
                    startSession(d, s, r, h)
                }
                override fun onDisconnected(d: CameraDevice) { if (settleFailedDevice(d, t)) fail("相机被占用或断开") }
                override fun onError(d: CameraDevice, e: Int) { if (settleFailedDevice(d, t)) fail("相机打不开（$e）") }
            }, h)
            armFirstFrameWatchdog(t)
        } catch (e: SecurityException) { abandonPendingOpen(); fail("没有相机权限") } catch (e: CameraAccessException) { abandonPendingOpen(); fail("相机打不开：${e.reason}") } catch (e: Exception) { abandonPendingOpen(); fail("相机出错：${e.javaClass.simpleName}") }
    }

    /** 首帧看门狗（BUG-20）：打开相机后 [FIRST_FRAME_TIMEOUT_MS] 内一帧画面都没来（预览面没就绪 / 会话没配上 / 相机被别的 App 占着），
     *  按「打不开」报一次失败，界面退回「从相册选 / 粘贴链接 / 拍照识别」的退路；不能让用户对着黑屏一直等，看着就是点了没反应。
     *  已经被 close 或又 open 过（线程换了）的这次不再报。 */
    private fun armFirstFrameWatchdog(t: HandlerThread) {
        val h = handler ?: return
        h.postDelayed({
            if (thread !== t || closed.get()) return@postDelayed
            if (firstFrameAt == 0L) {
                AppLog.w("Scan", "打开相机 ${FIRST_FRAME_TIMEOUT_MS / 1000} 秒没有第一帧画面，按打不开处理")
                fail("相机没有画面")
            }
        }, FIRST_FRAME_TIMEOUT_MS)
    }

    /** openCamera 自己抛了异常：不会再有回调，相机线程交给 close 来停 */
    private fun abandonPendingOpen() { synchronized(deviceLock) { openPending = false } }

    /** 相机报错 / 断开：关掉它；这次 open 已经被 close 过就顺手停掉它的线程。返回 true = 还是当前这次，要报失败 */
    private fun settleFailedDevice(d: CameraDevice, t: HandlerThread): Boolean = synchronized(deviceLock) {
        if (thread === t) openPending = false
        runCatching { d.close() }
        val current = thread === t && !closed.get()
        if (thread !== t) t.quitSafely()
        current
    }

    private fun fail(msg: String) {
        if (closed.get()) return   // 已经关了（用户取消 / 切到后台）：晚到的失败不再翻到「相机没能打开」
        AppLog.w("Scan", "扫码相机失败：$msg")
        view.post { if (!closed.get()) onFailed(msg) }
    }

    @Suppress("DEPRECATION")
    private fun startSession(d: CameraDevice, s: Surface, r: ImageReader, h: Handler) {
        runCatching {
            d.createCaptureSession(listOf(s, r.surface), object : CameraCaptureSession.StateCallback() {
                override fun onConfigured(cs: CameraCaptureSession) {
                    if (closed.get()) { cs.close(); return }
                    session = cs
                    AppLog.i("Scan", "预览会话就绪，开始逐帧识别")
                    repeat()
                }
                override fun onConfigureFailed(cs: CameraCaptureSession) { fail("相机预览配置失败") }
            }, h)
        }.onFailure { fail("相机预览出错：${it.javaClass.simpleName}") }
    }

    private fun builder(): CaptureRequest.Builder? {
        val d = camera ?: return null; val s = surface ?: return null; val r = reader ?: return null
        return d.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW).apply {
            addTarget(s); addTarget(r.surface)
            set(CaptureRequest.CONTROL_MODE, CaptureRequest.CONTROL_MODE_AUTO)
            set(CaptureRequest.CONTROL_AF_MODE, if (afContinuous) CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_PICTURE else CaptureRequest.CONTROL_AF_MODE_AUTO)
            set(CaptureRequest.FLASH_MODE, if (torch) CaptureRequest.FLASH_MODE_TORCH else CaptureRequest.FLASH_MODE_OFF)
        }
    }

    private fun repeat() {
        val cs = session ?: return
        // 重复请求发不出去 = 预览和取帧都不会再走：必须报失败让界面换退路，只写一行日志等于把用户留在黑屏上
        runCatching { cs.setRepeatingRequest(builder()?.build() ?: return, null, handler) }.onFailure {
            AppLog.w("Scan", "预览请求失败：${it.javaClass.simpleName}")
            fail("相机预览出错（${it.javaClass.simpleName}）")
        }
    }

    fun setTorch(on: Boolean) { torch = on; handler?.post { if (!closed.get()) repeat() } }

    /** 点按对焦：(u, v) = 点在取景框里的相对位置（0..1，左上为原点） */
    fun focusAt(u: Float, v: Float) {
        handler?.post {
            val cs = session ?: return@post; val c = chars ?: return@post
            val active = c.get(CameraCharacteristics.SENSOR_INFO_ACTIVE_ARRAY_SIZE) ?: return@post
            if ((c.get(CameraCharacteristics.CONTROL_MAX_REGIONS_AF) ?: 0) <= 0) return@post
            // 预览铺满取景框时裁掉了一部分，把点在视图里的位置还原成点在画面里的位置
            val cu = 0.5f + (u - 0.5f) / scale[0]; val cv = 0.5f + (v - 0.5f) / scale[1]
            val p = FocusMath.toSensor(cu, cv, relRotation, active.width(), active.height())
            val half = minOf(active.width(), active.height()) / 10
            val rect = MeteringRectangle((p[0] - half).coerceAtLeast(0), (p[1] - half).coerceAtLeast(0), half * 2, half * 2, MeteringRectangle.METERING_WEIGHT_MAX - 1)
            runCatching {
                val b = builder() ?: return@runCatching
                b.set(CaptureRequest.CONTROL_AF_REGIONS, arrayOf(rect)); b.set(CaptureRequest.CONTROL_AE_REGIONS, arrayOf(rect))
                b.set(CaptureRequest.CONTROL_AF_MODE, CaptureRequest.CONTROL_AF_MODE_AUTO)
                cs.stopRepeating()
                b.set(CaptureRequest.CONTROL_AF_TRIGGER, CaptureRequest.CONTROL_AF_TRIGGER_CANCEL); cs.capture(b.build(), null, handler)
                b.set(CaptureRequest.CONTROL_AF_TRIGGER, CaptureRequest.CONTROL_AF_TRIGGER_START); cs.capture(b.build(), null, handler)
                repeat() // 回到连续对焦（点按的区域留给下一次点按覆盖）
            }.onFailure { AppLog.w("Scan", "点按对焦失败：${it.javaClass.simpleName}"); repeat() }
        }
    }

    @Suppress("DEPRECATION")
    private fun displayDeg(): Int = (ctx.getSystemService(Context.WINDOW_SERVICE) as WindowManager).defaultDisplay.rotation * 90

    /** 按当前屏幕方向把预览摆正并铺满取景框；打开相机时、取景框大小变了（转屏）时都要重算 */
    private fun applyTransform() {
        val size = previewSize ?: return
        view.post {
            val disp = displayDeg()
            relRotation = ((sensorDeg - disp) % 360 + 360) % 360
            val t = PreviewMath.transform(size.width, size.height, sensorDeg, disp, view.width.toFloat(), view.height.toFloat())
            scale = floatArrayOf(t[3], t[4])
            val cx = view.width / 2f; val cy = view.height / 2f
            view.setTransform(Matrix().apply { setScale(t[0], t[1], cx, cy); postRotate(t[2], cx, cy) })
        }
    }

    /** 取景框大小变了（转屏，Activity 不重建、相机也不重开）：预览要按新的屏幕方向重新摆正，否则画面是歪的、被拉伸的 */
    fun onViewResized() { if (!closed.get()) applyTransform() }

    private fun onImage(rd: ImageReader) {
        val img = runCatching { rd.acquireLatestImage() }.getOrNull() ?: return
        if (firstFrameAt == 0L) firstFrameAt = android.os.SystemClock.elapsedRealtime()   // 首帧到了：看门狗不再报
        if (done || !busy.compareAndSet(false, true)) { img.close(); return }
        val w = img.width; val h = img.height
        val data: ByteArray; val stride: Int
        try {
            val plane = img.planes[0]; stride = plane.rowStride
            val buf = plane.buffer
            data = ByteArray(stride * h)
            buf.rewind(); buf.get(data, 0, minOf(data.size, buf.remaining()))
        } catch (e: Exception) { busy.set(false); return } finally { img.close() }
        val region = frameNo++ % QrFrame.REGIONS
        val queued = runCatching { analyzer.execute {
            try {
                val t0 = System.nanoTime()
                val text = QrFrame.decode(data, stride, w, h, region)
                frames++; decodeMs += (System.nanoTime() - t0) / 1_000_000
                if (text != null && !done && !closed.get()) {   // 关掉之后才解完的那一帧不再交出去（用户已经点了取消）
                    val stop = onText(text)
                    AppLog.i("Scan", "认到二维码（${text.length} 字符，第 $frames 帧，${if (region == 0) "取景区" else "整帧"}）${if (stop) "→ 交给加入流程" else "但不是加入链接，继续扫"}")
                    if (stop) done = true
                }
            } finally { busy.set(false) }
        } }.isSuccess
        if (!queued) busy.set(false)
    }

    fun close() {
        if (!closed.compareAndSet(false, true)) return
        AppLog.i("Scan", "关闭相机：共解码 $frames 帧，平均 ${if (frames > 0) decodeMs / frames else 0} ms/帧，${if (done) "已认到" else "没认到"}")
        // 和相机回调在同一把锁里交接：要么回调已经到了（camera 已记下，这里关），要么还没到（thread 置空后回调自己关相机、停线程）
        val (cameraThread, openedCamera, stillOpening) = synchronized(deviceLock) {
            val handoff = Triple(thread, camera, openPending)
            thread = null; camera = null; openPending = false
            handoff
        }
        runCatching { session?.stopRepeating() }; runCatching { session?.close() }; runCatching { openedCamera?.close() }
        // 帧在相机线程上读：onImage 正在拷亮度平面时从别的线程把 ImageReader 关掉，拷的那块缓冲可能已经被释放。放到同一个线程上关，排在正在读的那一帧后面
        val r = reader
        if (r != null && handler?.post { runCatching { r.close() } } != true) runCatching { r.close() }
        runCatching { surface?.release() }
        session = null; reader = null; surface = null; previewSize = null; handler = null
        texRef = null
        if (!stillOpening) cameraThread?.quitSafely()   // quitSafely 会先跑完已经排上的（含上面那个关 ImageReader 的）
        analyzer.shutdown()
    }
}
