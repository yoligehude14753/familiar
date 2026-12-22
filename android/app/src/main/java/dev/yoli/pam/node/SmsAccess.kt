// 短信读得全不全（A14）：MIUI / HyperOS 在 READ_SMS 之外另有「读取通知类短信」（AppOps 私有 op 10018），没给时查询 content://sms
// 只返回人发的短信，快递、验证码、推销这类全被滤掉，而且 adb pm grant 授不到，只能用户在小米的应用权限页手动开。
// 用法：DataBackfill 回填读到底时问 partialReason，非 null 就不标完成；fingerprint 变了（READ_SMS 给了、通知类短信开了）就从头再回填一次。
// 判定部分是纯逻辑，测试：android/app/src/test/java/dev/yoli/pam/node/SmsAccessTest.kt
package dev.yoli.pam.node

import android.Manifest
import android.app.AppOpsManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Process
import android.provider.Settings
import android.provider.Telephony
import androidx.core.content.ContextCompat

object SmsAccess {
    const val MIUI_OP_NOTIF_SMS = 10018
    /** 系统明确说没给「通知类短信」 */
    const val PARTIAL_HIDDEN = "notification_sms_hidden"
    /** 读不到开关状态，但读到的行数远少于 _ID 跨度：多半也是被滤掉了 */
    const val PARTIAL_SPARSE = "sms_rows_missing"
    /** _ID 跨度够大才看比例（新手机只有几条短信时不判） */
    const val SPARSE_MIN_SPAN = 200L

    fun isMiui(): Boolean = prop("ro.miui.ui.version.name").isNotEmpty() || prop("ro.mi.os.version.name").isNotEmpty()

    private fun prop(k: String): String = runCatching {
        Class.forName("android.os.SystemProperties").getMethod("get", String::class.java).invoke(null, k) as? String
    }.getOrNull().orEmpty()

    /** 小米的「通知类短信」给了没有；不是小米或读不到（隐藏接口被拦）是 null */
    fun miuiNotifSmsAllowed(ctx: Context): Boolean? {
        if (!isMiui()) return null
        return runCatching {
            val ops = ctx.getSystemService(AppOpsManager::class.java)
            val m = AppOpsManager::class.java.getMethod("checkOpNoThrow", Int::class.javaPrimitiveType, Int::class.javaPrimitiveType, String::class.java)
            (m.invoke(ops, MIUI_OP_NOTIF_SMS, Process.myUid(), ctx.packageName) as Int) == AppOpsManager.MODE_ALLOWED
        }.getOrNull()
    }

    /** 能读到的短信行数和 _ID 跨度（最大 - 最小 + 1）；没权限或读不了是 0 to 0 */
    fun visible(ctx: Context): Pair<Long, Long> = runCatching {
        ctx.contentResolver.query(Telephony.Sms.CONTENT_URI, arrayOf(Telephony.Sms._ID), null, null, "${Telephony.Sms._ID} ASC")?.use { c ->
            if (!c.moveToFirst()) return@use (0L to 0L)
            val lo = c.getLong(0)
            c.moveToLast()
            c.count.toLong() to (c.getLong(0) - lo + 1)
        } ?: (0L to 0L)
    }.getOrDefault(0L to 0L)

    /** 这次回填算不算没读全：返回原因，读全了是 null */
    fun partialReason(miui: Boolean, allowed: Boolean?, visible: Long, span: Long): String? = when {
        allowed == false -> PARTIAL_HIDDEN
        allowed == null && miui && span >= SPARSE_MIN_SPAN && visible * 4 < span -> PARTIAL_SPARSE
        else -> null
    }

    /** message.search 结果上的「没读全」说明（T-346）：小米没开「通知类短信」时快递、验证码、银行这类通知短信查不到，不能说没有 */
    fun searchNote(reason: String?): String? = when (reason) {
        null -> null
        PARTIAL_HIDDEN -> "没读全：这台小米手机没给 Familiar 开「通知类短信」，快递、验证码、银行这类通知短信查不到。没查到不代表没有，" +
            "不要说没有这类短信；请用户在 设置 › 应用 › Familiar › 权限 里打开「通知类短信」后再查"
        else -> "可能没读全：这台小米手机能读到的短信比实际少很多，多半是没开「通知类短信」，快递、验证码这类通知短信可能查不到。没查到不代表没有，" +
            "不要说没有这类短信；请用户在 设置 › 应用 › Familiar › 权限 里看「通知类短信」开了没有"
    }

    /** 读短信的范围：变了说明能读到的不一样了。读不到开关状态的小米机带上可见比例（十分位），开了通知类短信后比例会跳上去 */
    fun fingerprint(granted: Boolean, miui: Boolean, allowed: Boolean?, visible: Long, span: Long): String {
        val ratio = if (allowed == null && miui && span > 0) (visible * 10 / span).coerceIn(0, 10).toString() else "-"
        return "sms:${if (granted) 1 else 0}:${allowed?.let { if (it) 1 else 0 } ?: "-"}:$ratio"
    }

    fun granted(ctx: Context) = ContextCompat.checkSelfPermission(ctx, Manifest.permission.READ_SMS) == PackageManager.PERMISSION_GRANTED

    fun fingerprint(ctx: Context): String {
        val g = granted(ctx)
        val miui = isMiui()
        val allowed = if (g) miuiNotifSmsAllowed(ctx) else null
        val (v, span) = if (g && miui && allowed == null) visible(ctx) else 0L to 0L
        return fingerprint(g, miui, allowed, v, span)
    }

    fun partialReason(ctx: Context): String? {
        if (!granted(ctx)) return null
        val miui = isMiui()
        val allowed = miuiNotifSmsAllowed(ctx)
        val (v, span) = if (miui && allowed == null) visible(ctx) else 0L to 0L
        return partialReason(miui, allowed, v, span)
    }

    /** 小米的应用权限页（安全中心）：能直接看到「通知类短信」那一项；ROM 不认就退回系统应用信息页 */
    fun openMiuiPermissions(ctx: Context) {
        val pkg = ctx.packageName
        val tries = listOf(
            Intent("miui.intent.action.APP_PERM_EDITOR").setClassName("com.miui.securitycenter", "com.miui.permcenter.permissions.PermissionsEditorActivity").putExtra("extra_pkgname", pkg),
            Intent("miui.intent.action.APP_PERM_EDITOR").setClassName("com.miui.securitycenter", "com.miui.permcenter.permissions.AppPermissionsEditorActivity").putExtra("extra_pkgname", pkg),
            Intent("miui.intent.action.APP_PERM_EDITOR").putExtra("extra_pkgname", pkg),
            Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$pkg")),
        )
        for (i in tries) if (runCatching { ctx.startActivity(i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }.isSuccess) return
    }
}
