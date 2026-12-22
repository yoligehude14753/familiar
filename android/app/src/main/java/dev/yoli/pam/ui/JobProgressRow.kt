// 长任务分阶段进度行：阶段名 · 第几步/共几步 · 预计剩余 + 线性进度条（job.progress，见 net/Jobs.kt），代替只有转圈。
// 文案走 strings.xml（cn / global 两包，同 web JobProgress.tsx）；阶段名 label 由 Core 按语言下发
package dev.yoli.pam.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.net.JobProgress
import dev.yoli.pam.tr

private fun etaText(ms: Long?) = when {
    ms == null -> ""
    ms < 5_000 -> tr(R.string.job_eta_soon)
    ms < 60_000 -> tr(R.string.job_eta_seconds, (ms / 1000).toInt())
    else -> tr(R.string.job_eta_minutes, ((ms + 30_000) / 60_000).toInt())
}

fun jobText(j: JobProgress): String =
    if (j.status == "failed") j.error?.takeIf { it.isNotBlank() }?.let { tr(R.string.job_failed_reason, it) } ?: tr(R.string.job_failed)
    else if (j.status == "running") listOf(j.label, "${j.done}/${j.total}", etaText(j.etaMs)).filter { it.isNotBlank() }.joinToString(" · ")
    else j.label

/** 当前 workflow 的进度；没有进行中的任务返回 null */
@Composable
fun rememberJob(workflow: String): JobProgress? {
    val g = LocalGraph.current
    val m by g.jobs.jobs.collectAsState()
    return dev.yoli.pam.net.Jobs.latestOf(m, workflow)
}

@Composable
fun JobProgressRow(j: JobProgress, modifier: Modifier = Modifier) {
    val text = jobText(j)
    Column(modifier.fillMaxWidth().padding(horizontal = 20.dp, vertical = 6.dp).semantics { contentDescription = text }) {
        Text(text, style = MaterialTheme.typography.bodySmall, color = if (j.status == "failed") Muse.destructive else Muse.textSecondary)
        val frac = if (j.status == "done") 1f else if (j.total > 0) (j.done.toFloat() / j.total).coerceIn(0f, 1f) else 0f
        LinearProgressIndicator(progress = { frac }, modifier = Modifier.fillMaxWidth().padding(top = 6.dp), color = Muse.accent)
    }
}
