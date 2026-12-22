// 只进 debug 包的真机探针：不连 Core、不连模型，用规则规划器驱动真的 MikaEngine（Familiar 自己的无障碍服务）走「打开拼多多 → 个人中心 →
// 待收货 → 往下翻一页 → 读出来」，验证读屏、打开 App、翻页读订单列表三件事。任何要审批的动作一律拒绝；规划器只点白名单里的标签。
// 有 shell 通道时（hands/shell/ShellChannel）和正式的 phone.task 一样在副屏上做：result.json 的 channel=display，每步把副屏的画面存成 frame-N.jpg，
// 并记下每步用户主屏最上面的包（main_top，验证主屏没被占）。--es taps "正则;正则" 换要依次点的标签（默认 个人中心 → 待收货）。
// 跑：adb shell am broadcast -n dev.yoli.pam/.debug.PhoneProbe [--es app 包名] [--es taps …]（global 包换包名）；
//     结果在 files/probe/result.json 与每步观察 files/probe/obs-N.txt（adb shell run-as <包名> cat …，看完删掉），logcat 标签 PamProbe。
package dev.yoli.pam.debug

import dev.yoli.pam.hands.NO_SESSION

import dev.yoli.pam.hands.NO_CONSTRAINTS

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Build
import android.util.Log
import dev.yoli.pam.hands.MikaEngine
import dev.yoli.pam.hands.PhoneApproval
import dev.yoli.pam.hands.PhoneCoreLink
import dev.yoli.pam.hands.PhoneEngines
import dev.yoli.pam.hands.PhoneTaskRequest
import dev.yoli.pam.hands.PhoneTaskRunner
import dev.yoli.pam.hands.PhoneTrace
import dev.yoli.pam.hands.StopSignal
import dev.yoli.pam.accessibility.PamAccessibilityService
import dev.yoli.pam.hands.display.AgentScreen
import dev.yoli.pam.hands.shell.ShellChannel
import dev.yoli.pam.node.hands.RiskClass
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

class PhoneProbe : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val ctx = context.applicationContext
        val pkg = intent.getStringExtra("app") ?: PDD
        val taps = intent.getStringExtra("taps")?.split(';')?.filter { it.isNotBlank() }?.map(::Regex) ?: listOf(TAB_ME, TO_RECEIVE)
        scope.launch { run(ctx, pkg, taps) }
    }

    private suspend fun run(ctx: Context, app: String, tapSeq: List<Regex>) {
        val dir = File(ctx.filesDir, "probe").apply { deleteRecursively(); mkdirs() }
        val runId = "probe-${System.currentTimeMillis()}"
        val cur = PhoneTaskRunner.Current(runId, PhoneEngines.MIKA, System.currentTimeMillis(), StopSignal())
        if (!PhoneTaskRunner.claim(cur)) { Log.w(TAG, "busy"); return }
        val screen = AgentScreen.open(ctx)
        val planner = Planner(app, dir, tapSeq) {
            screen?.jpeg()?.let { jpg -> File(dir, "frame-$it.jpg").writeBytes(jpg) }
            PamAccessibilityService.get()?.let { svc -> dev.yoli.pam.hands.mika.ScreenReader.topPackage(svc.windows ?: emptyList()) }
        }
        try {
            val link = object : PhoneCoreLink {
                override suspend fun model(system: String, messages: List<Pair<String, String>>): String =
                    planner.next(messages.lastOrNull { it.first == "user" }?.second.orEmpty()).toString()
                override suspend fun approve(risk: RiskClass, label: String, app: String?, reason: String, detail: String?): PhoneApproval {
                    planner.denied += "$risk:$label"
                    return PhoneApproval(false, "探针不批准任何风险动作")
                }
                override suspend fun progress(step: Int, text: String) { Log.i(TAG, "progress $step $text") }
            }
            val req = PhoneTaskRequest(goal = "看看拼多多里待收货的订单（只读，不付款、不下单、不发消息）", runId = runId, appHint = app, maxSteps = 20, constraints = NO_CONSTRAINTS, sessionId = NO_SESSION)
            val engine = MikaEngine(ctx, PhoneTrace(ctx, runId), screen = screen)
            val r = engine.unavailable(Build.VERSION.SDK_INT)?.let { null to it } ?: (engine.run(req, link, cur.stop) to null)
            val out = JSONObject()
                .put("unavailable", r.second)
                .put("channel", if (screen != null) "display" else "foreground").put("display_id", screen?.displayId)
                .put("shell", ShellChannel.status.value.toString()).put("grant", ShellChannel.grant.value?.toString())
                .put("main_top", JSONArray(planner.mainTop))
                .put("outcome", r.first?.outcome).put("steps", r.first?.steps).put("answer", r.first?.answer)
                .put("message", r.first?.message).put("pages_read", planner.pages.size)
                .put("pages", JSONArray(planner.pages.map { JSONObject().put("lines", it.size).put("order_like", it.count(::orderLike)) }))
                .put("taps", JSONArray(planner.taps)).put("denied", JSONArray(planner.denied))
            File(dir, "result.json").writeText(out.toString(1))
            Log.i(TAG, "result ${out.toString().take(800)}")
        } catch (e: Exception) {
            Log.e(TAG, "probe failed", e)
            File(dir, "result.json").writeText(JSONObject().put("error", e.toString()).toString())
        } finally {
            screen?.close()
            PhoneTaskRunner.release(cur)
        }
    }

    /** [each]：每步调一次（存副屏画面），返回这时用户主屏最上面的包 */
    private class Planner(val app: String, val dir: File, val tapSeq: List<Regex>, val each: (Int) -> String?) {
        var stage = 0 // 0..tapSeq.size-1 依次找要点的标签；之后读第一页、翻一页、读第二页
        val mainTop = mutableListOf<String>()
        var waits = 0
        var opens = 0
        var n = 0
        val taps = mutableListOf<String>()
        val denied = mutableListOf<String>()
        val pages = mutableListOf<List<String>>()

        fun next(obs: String): JSONObject {
            n++
            File(dir, "obs-$n.txt").writeText(obs)
            mainTop += each(n) ?: "?"
            val fg = Regex("前台：(\\S+)").find(obs)?.groupValues?.get(1).orEmpty()
            val els = obs.lines().mapNotNull { LINE.matchEntire(it.trim()) }.map { El(it.groupValues[1], it.groupValues[2], it.groupValues[3]) }
            fun named(rx: Regex) = els.firstOrNull { it.name.isNotBlank() && rx.matches(it.name) }
            fun tap(e: El): JSONObject { taps += e.name; return act("tap").put("ref", e.ref).put("label", e.name) }
            if (fg == "com.miui.securitycenter" && waits++ < 10) return act("wait").put("seconds", 3) // 系统确认弹窗：等用户点
            if (fg != app && stage == 0 && opens++ < 2) return act("open_app").put("app", app)
            val read = stage - tapSeq.size
            when {
                stage < tapSeq.size -> named(tapSeq[stage])?.let { stage++; return tap(it) }
                read == 0 -> { pages += els.map { it.name }.filter { it.isNotBlank() }; stage++; return act("scroll").put("direction", "down") }
                else -> {
                    pages += els.map { it.name }.filter { it.isNotBlank() }
                    val orders = pages.flatten().filter(::orderLike).distinct()
                    return act("done").put("answer", "读了 ${pages.size} 页，像订单状态的行 ${orders.size} 条；最后在 $fg")
                }
            }
            named(DISMISS)?.let { return tap(it) }
            waits++
            return if (waits > 6) act("infeasible").put("reason", "第 $stage 阶段一直没找到要点的标签") else act("wait").put("seconds", 2)
        }

        private fun act(a: String) = JSONObject().put("thought", "probe").put("action", a)
    }

    private data class El(val ref: String, val role: String, val name: String)

    companion object {
        private const val TAG = "PamProbe"
        const val PDD = "com.xunmeng.pinduoduo"
        private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
        private val LINE = Regex("^(@e\\d+) (\\S+)(?: \"(.*?)\")?(?: hint)? \\((\\d+),(\\d+)\\)$")
        private val TAB_ME = Regex("^(个人中心|我的)$")
        private val TO_RECEIVE = Regex("^待收货(\\s*\\d+)?$")
        private val DISMISS = Regex("^(关闭|跳过|以后再说|我知道了|知道了|暂不|取消)$")
        private val ORDER = Regex("运输中|派送中|已发货|待收货|快递|物流|已签收|揽收|待取件|配送")
        fun orderLike(s: String) = ORDER.containsMatchIn(s)
    }
}
