// 崩溃频发安全模式页（diag/CrashGuard.kt）：主界面只显示这一页，不碰 Graph。
// 「分享崩溃记录」把崩溃记录和最近两天的日志拼成一个 txt 交给系统分享（shareLogs，「关于」和连不上时的「导出日志」也用它）；「继续打开」清掉这批崩溃的计数，重建界面正常启动。
package dev.yoli.pam.diag

import android.content.ClipData
import android.content.Context
import android.content.Intent
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.core.content.FileProvider
import dev.yoli.pam.R
import dev.yoli.pam.tr
import dev.yoli.pam.ui.Muse
import dev.yoli.pam.ui.MuseType
import dev.yoli.pam.ui.Pill
import dev.yoli.pam.ui.PillKind
import java.io.File

@Composable
fun SafeModeScreen(onShare: () -> Unit, onContinue: () -> Unit, reason: String? = null) {
    Column(Modifier.fillMaxSize().background(Muse.bg).safeDrawingPadding().padding(horizontal = 28.dp),
        verticalArrangement = Arrangement.Center, horizontalAlignment = Alignment.CenterHorizontally) {
        Text(tr(R.string.crash_safe_title), style = MuseType.pageTitle, color = Muse.text)
        Spacer(Modifier.size(12.dp))
        Text(tr(R.string.crash_safe_body), style = MuseType.body, color = Muse.textSecondary)
        if (!reason.isNullOrBlank()) {  // 点通知进来要能看到原因
            Spacer(Modifier.size(12.dp))
            Text(tr(R.string.crash_safe_reason, reason), style = MuseType.body, color = Muse.textSecondary)
        }
        Spacer(Modifier.size(28.dp))
        Pill(tr(R.string.crash_safe_continue), onContinue, Modifier.fillMaxWidth(), kind = PillKind.Primary, large = true)
        Spacer(Modifier.size(12.dp))
        Pill(tr(R.string.crash_safe_share), onShare, Modifier.fillMaxWidth(), kind = PillKind.Secondary, large = true)
    }
}

/** 拼一份记录（AppLog.bundle）到 cache/files/logs/，经自家 FileProvider 交给系统分享；不连 Core，连不上时也能用 */
fun shareLogs(ctx: Context, title: String) {
    runCatching {
        val dir = File(ctx.cacheDir, "files/logs").apply { deleteRecursively(); mkdirs() }
        val stamp = java.text.SimpleDateFormat("yyyyMMdd-HHmm", java.util.Locale.US).format(java.util.Date())
        val f = File(dir, "familiar-logs-$stamp.txt").apply { writeText(AppLog.bundle(ctx)) }
        val u = FileProvider.getUriForFile(ctx, "${ctx.packageName}.fileprovider", f)
        val send = Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_STREAM, u)
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION).also { it.clipData = ClipData.newRawUri(f.name, u) }
        ctx.startActivity(Intent.createChooser(send, title).apply { if (ctx !is android.app.Activity) addFlags(Intent.FLAG_ACTIVITY_NEW_TASK) })
    }.onFailure { AppLog.w("App", "导出日志失败", it) }
}
