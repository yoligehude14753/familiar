// 小窝的本机状态和手势判定（docs/design/pet/README.md）。纯 Kotlin：不碰 Compose、不画东西，时钟、定时器、存储都能注入，单测见 DenTest。
// 小窝里的角色就是 mili（ui/soul/SoulAvatar）：这里只决定「现在临时换哪张脸、冒哪句话、被拎到哪」，画由 SoulAvatar 做。
// 互动：轻点（冒一句话）、点脸蛋（怕痒）、3 秒内连点 3 下（开心）、连点 6 下（吓一跳）、来回摸（摸头，开心）、按住不动 0.35 秒（拎起来，跟着手指走）。
// 和 web/src/components/den/den.ts 同一套规则、同一组常量。熟悉度只存在本机，不发给 Core。
package dev.yoli.pam.ui.den

import kotlin.math.hypot

/** 熟悉度 0–1：摸头、轻点慢慢涨，本地存（App 里是 SharedPreferences，见 MiliDen.kt） */
interface Bond {
    var v: Double
    /** 一次互动（手指抬起、小窝离开）结束时调：落盘放在这里，摸头时每个触点都改值，不能每次都写盘 */
    fun flush() {}
}

/** face：临时换的脸（mood 名），null = 不换；line：这次冒的话（lineN 每次加一，同一句连着冒也能重播）；liftX / liftY：被拎起时的位移，单位是头像边长 */
data class DenOut(val face: String? = null, val line: String? = null, val lineN: Int = 0, val liftX: Float = 0f, val liftY: Float = 0f)

enum class Gesture { Tap, Pet, Lift }

/** lines：气泡台词，键 tap 轻点 / tapShy 怕生 / tickle 怕痒 / pet 摸头 / dizzy 连点 / lifted 拎起 / land 放下 / heart 连点 3 下；App 里从 strings_mili.xml 读（随渠道语言）。
 *  setTimer(ms, f) 返回的句柄交给 clearTimer 取消。 */
class Den(private val bond: Bond, private val lines: () -> Map<String, List<String>>, private val now: () -> Double = { System.nanoTime() / 1e9 },
    private val rng: () -> Double = Math::random, private val setTimer: (Long, () -> Unit) -> Any?, private val clearTimer: (Any?) -> Unit, private val onChange: (DenOut) -> Unit) {
    companion object {
        const val HOLD_S = 0.35      // 按住不动这么久算拎起
        const val STILL = 0.05       // 「不动」：手指走过的路不超过头像边长的 5%
        const val STROKE = 0.085     // 走过这么远算在摸
        const val TAP_WINDOW_S = 3.0
        /** 腮红在头像框里的位置（全身原画在正方形头像框中居中，坐标归一化）：点在它附近算点脸蛋 */
        private val CHEEKS = listOf(0.35 to 0.40, 0.65 to 0.40)
        fun zoneOf(x: Double, y: Double): String = if (CHEEKS.any { (cx, cy) -> hypot(x - cx, y - cy) < 0.10 }) "cheek" else "face"
        /** 熟悉度分三档（阈值和旧小窝一样） */
        fun bondLevel(b: Double): String = if (b < 0.3) "new" else if (b < 0.7) "friend" else "close"
    }
    private class Down(val at: Double, val x: Double, val y: Double, var lx: Double, var ly: Double, var path: Double, var mode: String)

    var out = DenOut(); private set
    private var down: Down? = null
    private val taps = ArrayList<Double>()
    private var lastLine = ""
    private var faceT: Any? = null
    private var holdT: Any? = null

    private fun emit() = onChange(out)
    private fun add(d: Double) { bond.v = (bond.v + d).coerceIn(0.0, 1.0) }
    private fun say(key: String) {
        val all = lines()[key].orEmpty()
        val pool = if (all.size > 1) all.filter { it != lastLine } else all   // 同一句不连着说
        val s = pool.getOrNull((rng() * pool.size).toInt()) ?: all.firstOrNull() ?: return
        lastLine = s
        out = out.copy(line = s, lineN = out.lineN + 1)
    }
    /** 临时换脸；secs > 0 到点换回去，0 = 一直到下次改 */
    private fun face(name: String?, secs: Double = 0.0) {
        clearTimer(faceT); faceT = null
        out = out.copy(face = name)
        if (name != null && secs > 0) faceT = setTimer((secs * 1000).toLong()) { out = out.copy(face = null); emit() }
    }

    /** 坐标都是头像框里的 0–1（左上是 0,0） */
    fun pointerDown(x: Double, y: Double) {
        down = Down(now(), x, y, x, y, 0.0, "press")
        clearTimer(holdT)
        holdT = setTimer((HOLD_S * 1000).toLong()) {
            val d = down
            if (d != null && d.mode == "press" && d.path <= STILL) { d.mode = "lift"; face("surprised"); say("lifted"); emit() }
        }
    }
    fun pointerMove(x: Double, y: Double) {
        val d = down ?: return
        val step = hypot(x - d.lx, y - d.ly)
        d.path += step; d.lx = x; d.ly = y
        when {
            d.mode == "press" && d.path > STROKE -> { d.mode = "pet"; face("happy"); say("pet"); emit() }
            d.mode == "pet" -> add(step * 0.0024)
            d.mode == "lift" -> { out = out.copy(liftX = (x - d.x).coerceIn(-0.25, 0.25).toFloat(), liftY = (y - d.y).coerceIn(-0.33, 0.03).toFloat()); emit() }
        }
    }
    /** 返回这次是什么手势；只有 Tap 时头像才再做一次点击反应 */
    fun pointerUp(): Gesture? {
        val d = down
        down = null
        clearTimer(holdT); holdT = null
        if (d == null) return null
        try {
            if (d.mode == "pet") { face("happy", 4.0); emit(); return Gesture.Pet }
            if (d.mode == "lift") { out = out.copy(liftX = 0f, liftY = 0f); face(null); say("land"); emit(); return Gesture.Lift }
            if (now() - d.at >= HOLD_S) return null   // 按久了又没算拎起（中途挪了一点）：什么也不做
            tap(zoneOf(d.x, d.y))
            return Gesture.Tap
        } finally { bond.flush() }
    }
    private fun tap(zone: String) {
        val t0 = now()
        taps.removeAll { t0 - it >= TAP_WINDOW_S }; taps.add(t0)
        val n = taps.size
        when {
            n >= 6 -> { face("surprised", 2.4 + (n - 6) * 0.6); say("dizzy") }
            n == 3 -> { face("happy", 2.0); say("heart"); add(0.01) }
            zone == "cheek" -> { face("playful", 0.9); say("tickle"); add(0.004) }
            else -> { say(if (bond.v < 0.3 && rng() < 0.5) "tapShy" else "tap"); add(0.003) }   // 不熟时一半概率怕生
        }
        emit()
    }
    fun dispose() { clearTimer(faceT); clearTimer(holdT); faceT = null; holdT = null; down = null; bond.flush() }
}
