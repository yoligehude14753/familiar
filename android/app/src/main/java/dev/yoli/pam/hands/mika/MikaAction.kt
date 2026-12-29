// 节点树引擎每一步的动作：模型回一个 JSON 对象（{"thought": …, "action": "tap", "ref": "@e3", …}），这里解析成 MikaAction。
// 动作集合按 Mika 手机工具（core/src/main/resources/prompts/tools/{tap,type_text,scroll,swipe,phone_back,press_key,phone_launch_app,wait,ask_user,hand_to_user}.md，
// Apache-2.0，commit 7172c913）收窄而来：Mika 用原生工具调用，Core 的 llm.proxy 只回文字，所以改成一步一个 JSON 动作。纯 Kotlin，单测直接跑。
package dev.yoli.pam.hands.mika

import dev.yoli.pam.R
import dev.yoli.pam.hands.phoneText
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.intOrNull

sealed class MikaAction {
    /** 给循环检测和 trace 用的一句话，同一动作同一写法。 */
    abstract fun describe(): String

    /** 给用户看的说法（任务卡、结果里）：不带元素编号、坐标和 up / down 这类内部写法。 */
    fun said(): String = when (this) {
        is Tap -> if (label.isBlank()) phoneText(if (long) R.string.phone_step_hold_screen else R.string.phone_step_tap_screen)
            else phoneText(if (long) R.string.phone_step_hold else R.string.phone_step_tap, label.take(20))
        is Type -> phoneText(R.string.phone_step_type)
        is Clear -> phoneText(R.string.phone_step_clear)
        Enter -> phoneText(R.string.phone_step_enter)
        is Scroll -> phoneText(when (direction) {
            "up" -> R.string.phone_step_up
            "left" -> R.string.phone_step_left
            "right" -> R.string.phone_step_right
            else -> R.string.phone_step_down
        })
        is Swipe -> phoneText(R.string.phone_step_swipe)
        Back -> phoneText(R.string.phone_step_back)
        Home -> phoneText(R.string.phone_step_home)
        is OpenApp -> phoneText(R.string.phone_step_open_app)
        is OpenLink -> phoneText(R.string.phone_step_open_link)
        is Wait -> phoneText(R.string.phone_step_wait)
        is Done -> phoneText(R.string.phone_step_done)
        is AskUser -> phoneText(R.string.phone_step_ask)
        is HandToUser -> phoneText(R.string.phone_step_handover)
        is Infeasible -> phoneText(R.string.phone_step_infeasible)
        is Steps -> phoneText(R.string.phone_step_steps, steps.size)
        is Look -> phoneText(R.string.phone_step_look)
    }

    /** 点 [ref]（最近一屏的 @eN）或 0–999 坐标 [x],[y]；[label] 是模型说它要点的按钮文字（双证据审批用）。
     *  [risk]：模型报的这一下点下去的风险（money / outbound / destructive / none，小写原样）；没报为 null，由 PhoneGuard.checkMika 当作要审批。 */
    data class Tap(val ref: String?, val x: Int?, val y: Int?, val label: String, val long: Boolean = false, val risk: String? = null) : MikaAction() {
        override fun describe() = (if (long) "长按 " else "点 ") + (ref ?: "($x,$y)") + (if (label.isNotBlank()) " 「$label」" else "")
    }
    /** 往 [ref]（不给就是当前有输入焦点的框；给了 0–999 坐标 [x],[y] 就先点那个框）里整段写入 [text]；[enter] 写完按回车。
     *  坐标用于节点树里看不到的框（内嵌网页、自绘输入框）：先点中再经内置助手打字。 */
    data class Type(val ref: String?, val text: String, val enter: Boolean, val x: Int? = null, val y: Int? = null) : MikaAction() {
        override fun describe() = "输入 ${ref ?: if (x != null && y != null) "($x,$y)" else "焦点框"} 「${text.take(40)}」" + if (enter) " 回车" else ""
    }
    data class Clear(val ref: String?) : MikaAction() {
        override fun describe() = "清空 ${ref ?: "焦点框"}"
    }
    data object Enter : MikaAction() {
        override fun describe() = "回车"
    }
    /** [direction] 是想看的内容在哪边：down 看下面的。 */
    data class Scroll(val direction: String, val ref: String?) : MikaAction() {
        override fun describe() = "滚动 $direction" + (ref?.let { " $it" } ?: "")
    }
    data class Swipe(val x1: Int, val y1: Int, val x2: Int, val y2: Int) : MikaAction() {
        override fun describe() = "滑动 ($x1,$y1)→($x2,$y2)"
    }
    data object Back : MikaAction() {
        override fun describe() = "返回"
    }
    data object Home : MikaAction() {
        override fun describe() = "回桌面"
    }
    data class OpenApp(val app: String) : MikaAction() {
        override fun describe() = "打开 App 「$app」"
    }
    /** 直达某个页面的链接（App 使用知识里列出的那几条，Core 随任务发来的单子之外的打不开）；[pkg] 指定由哪个 App 打开。 */
    data class OpenLink(val uri: String, val pkg: String?) : MikaAction() {
        override fun describe() = "打开链接 「${uri.take(60)}」"
    }
    data class Wait(val ms: Long) : MikaAction() {
        override fun describe() = "等 ${ms} ms"
    }
    data class Done(val answer: String) : MikaAction() {
        override fun describe() = "完成"
    }
    /** 需要用户回答才能继续（缺信息、要选择）。[options]：2–5 个时出成一点就选的按钮（Mika ask_user 的 options）。 */
    data class AskUser(val question: String, val options: List<String> = emptyList()) : MikaAction() {
        override fun describe() = "问用户"
    }
    /** 这一步要用户亲手做（登录、验证码、人机验证），把手机交给用户。 */
    data class HandToUser(val reason: String) : MikaAction() {
        override fun describe() = "交给用户"
    }
    data class Infeasible(val reason: String) : MikaAction() {
        override fun describe() = "做不到"
    }
    /**
     * 一次回复连做几步（Mika do_steps）。每步的 [Step.action] 是普通动作；按文字点的那步 action 是没有 ref / 坐标的 Tap，
     * 由循环在做之前对着当时的那一屏按 [Step.text] 找到元素再换成 ref。
     */
    data class Steps(val steps: List<Step>) : MikaAction() {
        override fun describe() = "连做 ${steps.size} 步"
    }

    /** [expect] 做完后要等它出现的字、[expectGone] 要等它消失的字，最多等 [timeoutMs]。 */
    data class Step(val action: MikaAction, val text: String? = null, val expect: String? = null, val expectGone: String? = null, val timeoutMs: Long = DEFAULT_WAIT_MS) {
        fun describe(): String = if (text != null && action is Tap && action.ref == null) "点「$text」" else action.describe()
    }

    /** 元素表里找不到要操作的目标（自绘页面、网页、游戏）：要看截图。只在这次有截图模式时才写进提示。 */
    data class Look(val reason: String) : MikaAction() {
        override fun describe() = "要看截图"
    }

    val terminal: Boolean get() = this is Done || this is AskUser || this is HandToUser || this is Infeasible

    companion object {
        private val json = Json { ignoreUnknownKeys = true; isLenient = true }
        private val DIRECTIONS = setOf("up", "down", "left", "right")
        const val DEFAULT_WAIT_MS = 8_000L
        const val MAX_WAIT_MS = 20_000L
        /** steps 里能放的：都是在同一个 App 里点、输、滚，做完能当场核对的 */
        private val IN_STEPS = setOf("tap", "click", "long_press", "type", "type_text", "input", "clear", "clear_text", "enter", "press_enter", "scroll", "swipe", "back", "wait")

        /** 模型说的这一屏是哪一页（进展里给用户看）；没写为 null。 */
        fun page(text: String): String? = firstObject(text)?.s("page")?.trim()?.take(20)

        /** 模型回复里第一个 JSON 对象（允许套 ```json 代码块、前后有话）。解析不了或参数不合法返回 null。 */
        fun parse(text: String): MikaAction? {
            val obj = firstObject(text) ?: return null
            return runCatching { of(obj) }.getOrNull()
        }

        fun firstObject(text: String): JsonObject? {
            var start = text.indexOf('{')
            while (start >= 0) {
                var depth = 0
                var inStr = false
                var esc = false
                for (i in start until text.length) {
                    val c = text[i]
                    if (inStr) {
                        if (esc) esc = false else if (c == '\\') esc = true else if (c == '"') inStr = false
                        continue
                    }
                    when (c) {
                        '"' -> inStr = true
                        '{' -> depth++
                        '}' -> if (--depth == 0) {
                            val o = runCatching { json.parseToJsonElement(text.substring(start, i + 1)) as? JsonObject }.getOrNull()
                            if (o != null) return o
                            break
                        }
                    }
                }
                start = text.indexOf('{', start + 1)
            }
            return null
        }

        private fun JsonObject.s(k: String): String? = (this[k] as? JsonPrimitive)?.contentOrNull?.takeIf { it.isNotBlank() }
        private fun JsonObject.i(k: String): Int? = (this[k] as? JsonPrimitive)?.let { it.intOrNull ?: it.contentOrNull?.toDoubleOrNull()?.toInt() }
        private fun JsonObject.b(k: String): Boolean = (this[k] as? JsonPrimitive)?.booleanOrNull ?: false
        private fun coord(v: Int?): Int? = v?.takeIf { it in 0..999 }

        /** 2–5 个不重复的选项，少于 2 个就当没给（自由回答）。 */
        private fun options(o: JsonObject): List<String> {
            val all = (o["options"] as? kotlinx.serialization.json.JsonArray)?.mapNotNull { (it as? JsonPrimitive)?.contentOrNull?.trim()?.take(40)?.takeIf(String::isNotEmpty) }
                ?.distinct().orEmpty().take(MAX_OPTIONS)
            return if (all.size >= 2) all else emptyList()
        }

        const val MAX_OPTIONS = 5

        /** 模型在 tap 上报的 risk：只做原样取出（小写、去空白）；认不认得由 PhoneGuard 裁决，不认得的按没报算。 */
        private fun risk(o: JsonObject): String? = o.s("risk")?.trim()?.lowercase()

        private fun ref(o: JsonObject): String? = o.s("ref")?.let { r -> if (r.startsWith("@")) r else "@$r" }

        private fun of(o: JsonObject): MikaAction? = when (o.s("action")?.lowercase()) {
            "tap", "click", "long_press" -> {
                val r = ref(o)
                val x = coord(o.i("x"))
                val y = coord(o.i("y"))
                if (r == null && (x == null || y == null)) null
                else Tap(r, if (r == null) x else null, if (r == null) y else null, o.s("label").orEmpty(), long = o.s("action") == "long_press" || o.b("long"), risk = risk(o))
            }
            "type", "type_text", "input" -> o.s("text")?.let {
                val r = ref(o)
                val x = coord(o.i("x")).takeIf { r == null }
                val y = coord(o.i("y")).takeIf { r == null }
                Type(r, (o["text"] as JsonPrimitive).content, o.b("enter"), x?.takeIf { y != null }, y?.takeIf { x != null })
            }
            "clear", "clear_text" -> Clear(ref(o))
            "enter", "press_enter" -> Enter
            "scroll" -> (o.s("direction")?.lowercase() ?: "down").takeIf { it in DIRECTIONS }?.let { Scroll(it, ref(o)) }
            "swipe" -> {
                val c = listOf("x1", "y1", "x2", "y2").map { coord(o.i(it)) }
                if (c.any { it == null }) null else Swipe(c[0]!!, c[1]!!, c[2]!!, c[3]!!)
            }
            "back" -> Back
            "home" -> Home
            "open_app", "launch_app" -> (o.s("app") ?: o.s("package"))?.let { OpenApp(it) }
            "open_link" -> (o.s("uri") ?: o.s("url"))?.let { OpenLink(it.trim(), o.s("package")) }
            "wait" -> Wait(((o.i("ms") ?: ((o.i("seconds") ?: 1) * 1000))).toLong().coerceIn(200, 5_000))
            "done", "finish" -> Done(o.s("answer") ?: o.s("result") ?: "")
            "ask_user" -> o.s("question")?.let { AskUser(it, options(o)) }
            "hand_to_user", "handoff" -> HandToUser(o.s("reason") ?: phoneText(R.string.phone_step_credential_app))
            "infeasible" -> Infeasible(o.s("reason") ?: "")
            "look", "screenshot", "need_screenshot" -> Look(o.s("reason") ?: "")
            "steps", "do_steps" -> steps(o["steps"] as? JsonArray)
            else -> null
        }

        private fun steps(arr: JsonArray?): Steps? {
            val items = arr?.map { it as? JsonObject ?: return null } ?: return null
            if (items.isEmpty() || items.size > MAX_STEPS) return null
            return Steps(items.map { o ->
                val name = o.s("action")?.lowercase() ?: return null
                if (name !in IN_STEPS) return null
                val text = o.s("text")?.trim()
                val byText = name in setOf("tap", "click", "long_press") && o.s("ref") == null && o.i("x") == null && text != null
                val a = if (byText) Tap(null, null, null, text!!, long = name == "long_press", risk = risk(o)) else of(o) ?: return null
                val timeout = (o.i("timeout_s")?.toLong()?.times(1000) ?: DEFAULT_WAIT_MS).coerceIn(1_000, MAX_WAIT_MS)
                Step(a, text = if (byText) text else null, expect = o.s("expect"), expectGone = o.s("expect_gone"), timeoutMs = timeout)
            })
        }

        /** 一次最多连做几步（Mika BatchRunner.MAX_STEPS：只限单次调用的资源，不是任务规则） */
        const val MAX_STEPS = 20
    }
}
