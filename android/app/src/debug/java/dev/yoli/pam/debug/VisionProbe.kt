// 只进 debug 包的截图模式真机探针：用真的 VisionLoop + AndroidVisionPort（takeScreenshot、无障碍手势），模型这一步经文件中转——
// 每步把截图和观察写成 files/probe-vision/ask-N.json，等电脑端把 phone.vision.step 同样的处理结果写回 reply-N.json（adb run-as 推入）。
// 不连 Core；任何要审批的动作一律拒绝，系统授权框交给用户。
// 跑：adb shell am broadcast -n dev.yoli.pam/.debug.VisionProbe [--es goal …] [--es app 包名] [--ei max 12]；结果 files/probe-vision/result.json，logcat 标签 PamVisionProbe。
package dev.yoli.pam.debug

import dev.yoli.pam.hands.NO_SESSION

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.util.Log
import dev.yoli.pam.hands.PhoneApproval
import dev.yoli.pam.hands.PhoneEngines
import dev.yoli.pam.hands.PhoneTaskRequest
import dev.yoli.pam.hands.PhoneTaskRunner
import dev.yoli.pam.hands.StopSignal
import dev.yoli.pam.hands.vision.AndroidVisionPort
import dev.yoli.pam.hands.vision.VisionAsk
import dev.yoli.pam.hands.vision.VisionBrain
import dev.yoli.pam.hands.vision.VisionLoop
import dev.yoli.pam.hands.vision.VisionReply
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

class VisionProbe : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val ctx = context.applicationContext
        val goal = intent.getStringExtra("goal") ?: "打开拼多多，进「个人中心」→「待收货」，读出每一单的状态（只读，不付款、不下单、不发消息）"
        val app = intent.getStringExtra("app") ?: PhoneProbe.PDD
        val max = intent.getIntExtra("max", 12)
        scope.launch { run(ctx, goal, app, max) }
    }

    private suspend fun run(ctx: Context, goal: String, app: String, max: Int) {
        val dir = File(ctx.filesDir, "probe-vision").apply { deleteRecursively(); mkdirs() }
        val runId = "vprobe-${System.currentTimeMillis()}"
        val cur = PhoneTaskRunner.Current(runId, PhoneEngines.S1, System.currentTimeMillis(), StopSignal())
        if (!PhoneTaskRunner.claim(cur)) { Log.w(TAG, "busy"); return }
        val denied = mutableListOf<String>()
        try {
            val req = PhoneTaskRequest(goal = goal, runId = runId, appHint = app, constraints = listOf("只读：不付款、不下单、不发送、不提交评价"), maxSteps = max, sessionId = NO_SESSION)
            val loop = VisionLoop(AndroidVisionPort(ctx), Relay(dir), approve = { risk, label, _, _, _, _ ->
                denied += "$risk:$label"
                PhoneApproval(false, "探针不批准任何风险动作")
            }, progress = { s, t -> Log.i(TAG, "progress $s $t") })
            val r = loop.run(req, cur.stop)
            val out = JSONObject().put("outcome", r.outcome).put("engine", r.engine).put("steps", r.steps).put("answer", r.answer)
                .put("question", r.question).put("message", r.message).put("log", JSONArray(r.log)).put("denied", JSONArray(denied))
            File(dir, "result.json").writeText(out.toString(1))
            Log.i(TAG, "result ${out.toString().take(800)}")
        } catch (e: Exception) {
            Log.e(TAG, "probe failed", e)
            File(dir, "result.json").writeText(JSONObject().put("error", e.toString()).toString())
        } finally {
            PhoneTaskRunner.release(cur)
        }
    }

    /** 写 ask-N.json，等 reply-N.json（最多 3 分钟）；字段同 phone.vision.step。 */
    private class Relay(private val dir: File) : VisionBrain {
        private var n = 0
        override suspend fun step(req: PhoneTaskRequest, ask: VisionAsk): VisionReply {
            n++
            val p = JSONObject().put("step", ask.step).put("max_steps", ask.maxSteps).put("image_b64", ask.shot.b64)
                .put("image_w", ask.shot.imageW).put("image_h", ask.shot.imageH).put("screen_w", ask.shot.screenW).put("screen_h", ask.shot.screenH)
                .put("package", ask.packageName).put("nodes", ask.nodes).put("history", JSONArray(ask.history.takeLast(12)))
                .put("feedback", ask.feedback).put("wrap_up", ask.wrapUp).put("wrap_reason", ask.wrapReason).put("notes", JSONArray(ask.notes))
                .put("goal", req.goal).put("constraints", JSONArray(req.constraints)).put("app_hint", req.appHint)
            File(dir, "ask-$n.json.tmp").apply { writeText(p.toString()); renameTo(File(dir, "ask-$n.json")) }
            val reply = File(dir, "reply-$n.json")
            repeat(360) {
                if (reply.exists() && reply.length() > 0) {
                    val o = JSONObject(reply.readText())
                    fun opt(k: String) = if (o.isNull(k)) null else o.optString(k).ifBlank { null }
                    return VisionReply(o.optJSONObject("action")?.toString(), opt("thought").orEmpty(), opt("risk"), opt("error"), opt("note"))
                }
                delay(500)
            }
            throw IllegalStateException("电脑端 3 分钟没回 reply-$n.json")
        }
    }

    companion object {
        private const val TAG = "PamVisionProbe"
        private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    }
}
