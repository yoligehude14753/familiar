// 设备杂项命令（照 Muse battery.get / network.state，muse-android 逆向 §1.3；dev-contract-v1 §3 clipboard）：电量、网络、剪贴板读写、弹本地通知。
// 用法：NodeExecutor.modules 里的 DeviceCommands()；都不进三档、不要运行时权限，timeout 10 s。旧名 device.battery / device.network 由 NodeExecutor.legacy 映射过来。
// 剪贴板：Android 10+ 只有前台应用能读，后台读直接回 foreground_required；写不受限，前后台都直接写。battery() 也给 BatteryWatcher 主动上报用。
package dev.yoli.pam.node

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.BatteryManager
import android.os.PowerManager
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.str
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonObject

class DeviceCommands : CommandModule {
    override val specs = listOf(
        CommandSpec(
            "battery.get",
            "读手机电量。结果：level 电量百分比（0-100，读不到时为 null）、charging 是否在充电（充满也算）、plugged 接的电源 ac / usb / wireless / dock / none、" +
                "power_save 是否开了省电模式、temperature_c 电池温度（摄氏度）、timestamp_local 读取时刻（手机本地时间）。不需要参数。",
        ),
        CommandSpec(
            "network.state",
            "读手机当前网络。结果：online 是否真能上网（系统验证过）、type 当前网络类型 wifi / cellular / ethernet / vpn / other / none（走 VPN 时是 vpn）、" +
                "wifi / cellular 是否用着该通道、metered 是否计费网络（流量网络、热点；大文件传输前看这个）。不需要参数。",
        ),
        CommandSpec(
            "clipboard.get",
            "读手机剪贴板里的文本。Android 只允许前台应用读剪贴板：Familiar 不在前台时回 foreground_required，这时请用户打开 Familiar 后再试，不要反复重试。" +
                "结果：text（没有内容时为空字符串）、has_clip 是否有内容、label 复制来源给的标签（可能为空）。剪贴板可能有密码等敏感内容，只在用户要求时读，不要原样复述给第三方。",
        ),
        CommandSpec(
            "clipboard.set",
            "把文本写进手机剪贴板，用户随后可以在任意 App 里粘贴。参数 text 是要写入的文本（必填，最多 100000 字）。前后台都能写。" +
                "结果：ok、length 写入字数。会覆盖用户原来复制的内容。",
            required = mapOf("text" to str("要写进剪贴板的文本")),
        ),
        CommandSpec(
            "notify",
            "在手机上弹一条本地通知（通知栏里显示，点开进入 Familiar）。参数 title 标题（必填）、body 正文（可选）。" +
                "结果：posted 是否发出；用户关了 Familiar 的通知权限时 posted=false，用户看不到，不要重复发。",
            required = mapOf("title" to str("通知标题")),
            optional = mapOf("body" to str("通知正文")),
        ),
    )

    override suspend fun run(command: String, p: JsonObject, x: NodeCtx): JsonObject = when (command) {
        "battery.get" -> battery(x.ctx)
        "network.state" -> network(x.ctx)
        "clipboard.get" -> clipboardGet(x)
        "clipboard.set" -> clipboardSet(p, x)
        "notify" -> {
            val title = p.str("title")?.takeIf { it.isNotBlank() } ?: invalid("缺少 title")
            x.notifier.nodeNotify(title, p.str("body") ?: "")
            jsonOf("posted" to x.notifier.canNode())
        }
        else -> invalid("不支持的命令：$command")
    }

    private fun network(ctx: Context): JsonObject {
        val cm = ctx.getSystemService(ConnectivityManager::class.java)
        val caps = cm?.activeNetwork?.let { cm.getNetworkCapabilities(it) }
        val type = when {
            caps == null -> "none"
            caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN) -> "vpn"
            caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) -> "wifi"
            caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) -> "cellular"
            caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) -> "ethernet"
            else -> "other"
        }
        return jsonOf(
            "online" to (caps?.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED) ?: false),
            "type" to type,
            "metered" to (cm?.isActiveNetworkMetered ?: false),
            "wifi" to (caps?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) ?: false),
            "cellular" to (caps?.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) ?: false),
        )
    }

    private suspend fun clipboardGet(x: NodeCtx): JsonObject = withContext(Dispatchers.Main) {
        if (!x.isForeground() || android.view.inspector.WindowInspector.getGlobalWindowViews().none { it.hasWindowFocus() }) {
            fail("foreground_required", "Android 只允许前台应用读剪贴板：请用户先打开 Familiar，再重试一次。")
        }
        val cm = x.ctx.getSystemService(ClipboardManager::class.java)
        val clip = cm?.primaryClip
        val text = if (clip != null && clip.itemCount > 0) clip.getItemAt(0).coerceToText(x.ctx)?.toString() else null
        jsonOf("text" to (text ?: ""), "has_clip" to (text != null), "label" to clip?.description?.label?.toString())
    }

    private suspend fun clipboardSet(p: JsonObject, x: NodeCtx): JsonObject {
        val text = p.str("text") ?: invalid("缺少 text")
        if (text.length > MAX_CLIP) invalid("text 太长（${text.length} 字），最多 $MAX_CLIP 字")
        return withContext(Dispatchers.Main) {
            val cm = x.ctx.getSystemService(ClipboardManager::class.java) ?: fail("unavailable", "手机没有剪贴板服务。")
            runCatching { cm.setPrimaryClip(ClipData.newPlainText("Familiar", text)) }
                .onFailure { fail("clipboard_failed", "写剪贴板失败：${it.message}") }
            jsonOf("ok" to true, "length" to text.length)
        }
    }

    companion object {
        private const val MAX_CLIP = 100_000
        /** BatteryManager.BATTERY_PLUGGED_DOCK（API 33 才有常量，值固定是 8） */
        private const val PLUGGED_DOCK = 8

        /** 电量快照。i 是 ACTION_BATTERY_CHANGED 广播（BatteryWatcher 收到的那条）；null 时读粘性广播 */
        fun battery(ctx: Context, i: Intent? = null): JsonObject {
            val b = i ?: ctx.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
            val level = b?.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) ?: -1
            val scale = b?.getIntExtra(BatteryManager.EXTRA_SCALE, 100) ?: 100
            val status = b?.getIntExtra(BatteryManager.EXTRA_STATUS, -1) ?: -1
            val plugged = b?.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) ?: 0
            val temp = b?.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, 0) ?: 0
            val pm = ctx.getSystemService(PowerManager::class.java)
            return jsonOf(
                "level" to if (level >= 0 && scale > 0) level * 100 / scale else null,
                "charging" to (status == BatteryManager.BATTERY_STATUS_CHARGING || status == BatteryManager.BATTERY_STATUS_FULL),
                "plugged" to when (plugged) {
                    BatteryManager.BATTERY_PLUGGED_AC -> "ac"; BatteryManager.BATTERY_PLUGGED_USB -> "usb"
                    BatteryManager.BATTERY_PLUGGED_WIRELESS -> "wireless"; PLUGGED_DOCK -> "dock"; else -> "none"
                },
                "power_save" to (pm?.isPowerSaveMode ?: false),
                "temperature_c" to temp / 10.0,
                "timestamp_local" to NodeExecutor.iso(System.currentTimeMillis()),
            )
        }
    }
}
