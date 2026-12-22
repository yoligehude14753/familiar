// 产物「转发」与「停止分享」（T-144，DEC-30 / DEC-111），同 web lib/artifactShare.ts + components/SharedLinks.tsx：
// 转发直接生成只读链接（artifacts.share link=true，不另外确认）交给系统分享；已分享的菜单里显示「已分享 · 停止分享」（artifacts.unshare）；
// 设置 › 数据控制「分享出去的链接」列出全部（artifacts.shares），每条能复制、能停止分享。「复制链接」仍是应用内地址，给自己别的设备用。
package dev.yoli.pam.ui

import android.content.Context
import android.content.Intent
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.yoli.pam.Graph
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.R
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

object ArtifactShare {
    private val linkShape = Regex("""^https?://\S+$""")

    /** 列表复制只接受明确非空、绝对 http(s) 的访客地址；空串 / unavailable / 裸路径 / 其它 scheme 都不算。 */
    fun usableLink(raw: String?): String? = raw?.trim()?.takeIf { linkShape.matches(it) }

    fun copyValue(raw: String?, enabled: Boolean): String? = if (enabled) usableLink(raw) else null

    /** artifacts.shares 行：优先 share_url，兼容 visitor_url；不可用或 copyable=false 时一律不给可复制值。 */
    fun rowUrl(shareUrl: String?, visitorUrl: String?, available: Boolean?, copyable: Boolean?): String? {
        if (available == false || copyable == false) return null
        return usableLink(shareUrl) ?: usableLink(visitorUrl)
    }

    fun unavailableNote(english: Boolean): String = if (english) {
        "No external link can be copied right now. You can still stop sharing."
    } else {
        "暂时没有可复制的外部链接，仍可停止分享。"
    }

    /** 只读分享链接：没分享过就生成一个，分享过给同一个；年代版本绑定必传 presentation_id / expected_sha256。 */
    suspend fun link(g: Graph, id: String, presentationId: String? = null, expectedSha256: String? = null): String {
        val raw = g.client.request("artifacts.share", jsonOf(*listOfNotNull(
            "artifact_id" to id, "link" to true,
            presentationId?.let { "presentation_id" to it }, expectedSha256?.let { "expected_sha256" to it },
        ).toTypedArray())).str("share_url")
        return usableLink(raw) ?: error("no share_url")
    }

    /** 动作前向 Core 重新核对可见版本；旧卡 / 已重做 / 已撤销统一返回 STALE，不拿回包夹带的任何地址。 */
    suspend fun checkLink(g: Graph, id: String, presentationId: String? = null, expectedSha256: String? = null, create: Boolean = true): Pair<AnnualReportShare.LinkState, String?> {
        val res = try {
            g.client.request("artifacts.share", jsonOf(*listOfNotNull(
                "artifact_id" to id, "link" to create,
                presentationId?.let { "presentation_id" to it }, expectedSha256?.let { "expected_sha256" to it },
            ).toTypedArray()))
        } catch (e: CancellationException) { throw e } catch (e: RpcException) {
            val code = e.code
            return when {
                AnnualReportShare.isStaleCode(code) -> AnnualReportShare.LinkState.STALE to null
                code == AnnualReportShare.NO_PUBLIC_BASE -> AnnualReportShare.LinkState.UNAVAILABLE to null
                code == "not_found" -> AnnualReportShare.LinkState.FAILED to null
                else -> AnnualReportShare.LinkState.FAILED to null
            }
        }
        return AnnualReportShare.resolve(res, res.str("error"))
    }

    /** 分享列表复制前复取权威列表；失效 / 不可复制 / 空地址返回 null，不沿用旧缓存。 */
    suspend fun freshSharedLink(g: Graph, artifactId: String): String? {
        val r = try { g.client.request("artifacts.shares", jsonOf()) } catch (e: CancellationException) { throw e } catch (_: Exception) { return null }
        val row = r.objs("shares").firstOrNull { it.str("artifact_id") == artifactId } ?: return null
        return rowUrl(row.str("share_url"), row.str("visitor_url"), row.bool("available"), row.bool("copyable"))
    }

    fun send(ctx: Context, title: String, url: String) {
        val i = Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_SUBJECT, title).putExtra(Intent.EXTRA_TEXT, url)
        runCatching { ctx.startActivity(Intent.createChooser(i, tr(R.string.shl_forward)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
    }

    suspend fun stop(g: Graph, id: String): Boolean = try {
        g.client.request("artifacts.unshare", jsonOf("artifact_id" to id)); true
    } catch (e: CancellationException) { throw e } catch (_: Exception) { false }
}

@Composable
fun SharedLinksSection(enabled: Boolean = true) {
    val g = LocalGraph.current
    val ctx = LocalContext.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val open = LocalOpenArtifact.current
    val l = rememberLoader("artifacts.shares") { g.client.request("artifacts.shares", jsonOf()) }
    ReloadOn(l, "artifacts.updated", "network.updated")
    val list = l.data?.objs("shares").orEmpty()
    val english = tr(R.string.lang_code).startsWith("en")
    Text(tr(R.string.shl_title), style = MuseType.section, modifier = Modifier.padding(start = 4.dp, top = 8.dp, bottom = 8.dp).semantics { heading() })
    MuseCard(padding = PaddingValues(0.dp)) {
        if (list.isEmpty()) Text(tr(when { l.data == null && l.error == null -> R.string.loading; l.data == null -> R.string.shl_load_failed; else -> R.string.shl_empty }),
            style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.padding(horizontal = 16.dp, vertical = 14.dp))
        list.forEachIndexed { i, s ->
            if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
            val aid = s.str("artifact_id") ?: return@forEachIndexed
            val rawUrl = ArtifactShare.rowUrl(s.str("share_url"), s.str("visitor_url"), s.bool("available"), s.bool("copyable"))
            val url = rawUrl
            val copyUrl = ArtifactShare.copyValue(rawUrl, enabled)
            val time = ScreenLogic.artifactTime(s.long("shared_at") ?: 0L, yesterday = { tr(R.string.art_yesterday_fmt, it) },
                locale = ScreenLogic.channelLocale(tr(R.string.lang_code)))
            Row(Modifier.fillMaxWidth().heightIn(min = 56.dp).padding(start = 16.dp, end = 8.dp, top = 8.dp, bottom = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                Icon(FamiliarIcons.share, null, Modifier.size(20.dp), tint = Muse.textSecondary)
                Spacer(Modifier.size(14.dp))
                Column(Modifier.weight(1f).clickable { open(aid) }, verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    Text(s.str("title") ?: "", style = MuseType.body, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Text(
                        if (url != null) tr(R.string.shl_row_fmt, time) else "$time · ${ArtifactShare.unavailableNote(english)}",
                        style = MuseType.caption.copy(color = Muse.textSecondary),
                    )
                }
                IconButton({
                    if (copyUrl != null) scope.launch {
                        val safe = ArtifactShare.freshSharedLink(g, aid)
                        if (safe != null) {
                            copyText(ctx, safe)
                            snack.show(tr(R.string.cp_link_copied))
                        } else {
                            snack.show(ArtifactShare.unavailableNote(english))
                            l.reload()
                        }
                    }
                }, enabled = copyUrl != null) {
                    Icon(FamiliarIcons.copy, tr(R.string.art_copy_link), Modifier.size(18.dp), tint = Muse.textSecondary)
                }
                Pill(tr(R.string.shl_stop), {
                    scope.launch { val ok = ArtifactShare.stop(g, aid); snack.show(tr(if (ok) R.string.shl_stopped else R.string.shl_stop_failed)); l.reload() }
                }, compact = true, enabled = enabled)
            }
        }
    }
}
