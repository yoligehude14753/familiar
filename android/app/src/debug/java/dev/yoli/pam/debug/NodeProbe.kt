// 只进 debug 包的真机探针（bugs-0.3.9.3 A13 / A14）：不连 Core，直接在手机上跑节点命令、读当前屏幕，结果写 files/probe/node.json。
// 跑：adb shell am broadcast -n dev.yoli.pam/.debug.NodeProbe --es mode photos   相册：photos.search media=video / all、photos.meta_summary
//     adb shell am broadcast -n dev.yoli.pam/.debug.NodeProbe --es mode checkout 付款审批要送给 Core 的整页文字（PhoneGuard.checkoutDetail），只读、不点任何东西
// 看结果：adb shell run-as dev.yoli.pam cat files/probe/node.json（看完删掉）。相册探针按「App 在后台」跑：缺权限时只发补开通知，不弹系统授权框。
package dev.yoli.pam.debug

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.util.Log
import dev.yoli.pam.App
import dev.yoli.pam.hands.PhoneGuard
import dev.yoli.pam.hands.mika.MikaScreen
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.node.NodeCtx
import dev.yoli.pam.node.PermissionBroker
import dev.yoli.pam.node.PhotosCommands
import dev.yoli.pam.node.SummaryCommands
import dev.yoli.pam.proto.jsonOf
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject
import org.json.JSONObject
import java.io.File

class NodeProbe : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val ctx = context.applicationContext
        val mode = intent.getStringExtra("mode") ?: "photos"
        val pending = goAsync()
        scope.launch {
            try { run(ctx, mode) } finally { pending.finish() }
        }
    }

    private suspend fun run(ctx: Context, mode: String) {
        val dir = File(ctx.filesDir, "probe").apply { mkdirs() }
        val out = JSONObject().put("mode", mode)
        try {
            if (mode == "checkout") {
                val s = MikaScreen(ctx).observe()
                out.put("package", s.packageName).put("detail", PhoneGuard.checkoutDetail(s))
            } else {
                val x = NodeCtx(ctx, App.graph.notifier, { false }, PermissionBroker(ctx), { 60_000L })
                suspend fun call(name: String, block: suspend () -> JsonObject) {
                    out.put(name, runCatching { JSONObject(block().toString()) }.getOrElse { e ->
                        JSONObject().put("error_code", (e as? RpcException)?.code ?: e.javaClass.simpleName).put("message", e.message)
                    })
                }
                call("search_video") { PhotosCommands().run("photos.search", jsonOf("media" to "video", "limit" to 3), x) }
                call("search_all") { PhotosCommands().run("photos.search", jsonOf("limit" to 3), x) }
                call("meta_summary") { SummaryCommands().run("photos.meta_summary", jsonOf(), x) }
            }
        } catch (e: Exception) {
            out.put("error", e.toString())
        }
        File(dir, "node.json").writeText(out.toString(1))
        Log.i(TAG, "node probe $mode done")
    }

    companion object {
        private const val TAG = "PamProbe"
        private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    }
}
